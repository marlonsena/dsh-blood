#!/usr/bin/env python3
"""LIVE parallel exercise: dsh-blood vs official DSH, real data/config.

Blood arm: 5 concurrent ACP client processes (threads driving
`dsh-blood acp` stdio NDJSON), each initialize -> session/new(cwd=ws)
-> prompts P1..P5 (bash echo marker, read notes.txt codeword,
AGENTS.md language/style, load real skill, parallel-safe write).
Workspace /tmp/exercise-live/ws is fresh but seeded with the user's
real AGENTS.md (copied) and ONE real small skill (business-research
from ~/marlon-brain/skills, symlinked first; if discovery skips the
symlinked dir, the first failing client replaces it with a copy and
retries P4 once — recorded per client).

Official arm (timeboxed, default 300 s total): 2 concurrent official
`node <dsh>/lib/bin.js --profile acp` processes under an isolated
temp HOME/DSH_HOME (never the real ~/.dsh), cwd = ws-official (same
seeded files), init + session/new + ONE combined prompt (bash echo +
read notes codeword). If it fails model-not-configured etc. within
the budget, recorded FAIL-with-evidence; no unbounded config spelunking.

Memory: a sampler thread polls every 1 s while prompts are in flight
(loaded) and once after all prompts finish but before clients close
(idle-after), summing VmRSS (/proc status) and PSS (smaps_rollup)
over each spawned process tree.

Secrets: the OpenCode key is loaded in-memory from
~/.dsh/.credentials.yaml (regex oc_sk_...), injected via env only.
Every captured snippet is sanitized, and the script asserts the key
(and any oc_sk_/sk- pattern) is absent from its results JSON and the
RESULTS markdown before finishing. Stderr logs live under
/tmp/exercise-live/logs (outside the repo) and are sanitized in place.

Cleanup: every spawned process is start_new_session=True; teardown
SIGTERM then SIGKILL by process group, verified by pid + a /proc
cmdline scan for the exercise-live paths. The user's pre-existing
GUI server is never touched (only our own pids/groups).

Usage:
  python3 benchmarks/exercise_live_parallel.py [--no-official]
      [--blood-clients 5] [--official-clients 2] [--official-budget-s 300]
Writes benchmarks/RESULTS-exercise-live-parallel.md and
/tmp/exercise-live/results.json (sanitized).
"""
import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
BINARY = REPO / "out" / "dsh-blood"
RESULTS_MD = REPO / "benchmarks" / "RESULTS-exercise-live-parallel.md"
ROOT = Path("/tmp/exercise-live")
WS = ROOT / "ws"
WS_OFF = ROOT / "ws-official"
OFF_HOME = ROOT / "official-home"
LOGS = ROOT / "logs"
CODEWORD = "PELICAN-7391"
SKILL_SRC = Path.home() / "marlon-brain" / "skills" / "business-research"
SKILL_NAME = "business-research"
SKILL_PHRASE = "Research markets, competitors, industry trends"
OFFICIAL_BIN = (Path.home() / ".nvm/versions/node/v26.15.1/lib/node_modules"
                / "@deepseek-ai/dsh/lib/bin.js")
KEY_RE = re.compile(r"oc_sk_[A-Za-z0-9_\-]+|sk-[A-Za-z0-9_\-]{8,}")


def load_key() -> str:
    text = (Path.home() / ".dsh/.credentials.yaml").read_text()
    m = re.search(r"oc_sk_[A-Za-z0-9_\-]+", text)
    if not m:
        raise SystemExit("no oc_sk_ key found in ~/.dsh/.credentials.yaml")
    return m.group(0)


def sanitize(s: str, key: str) -> str:
    if key:
        s = s.replace(key, "***KEY***")
    s = KEY_RE.sub("***KEY***", s)
    # also mask provider-style partial echoes like ****DzTj
    return re.sub(r"\*+[A-Za-z0-9_\-]{2,}", "***", s)


def snippet(s: str, needle: str, key: str, width: int = 160) -> str:
    s = sanitize(" ".join(str(s).split()), key)
    i = s.lower().find(needle.lower())
    if i < 0:
        return s[:width]
    return s[max(0, i - 40): i + width]


# ---------------------------------------------------------------- memory
def tree_pids(root_pid: int) -> list[int]:
    kids: dict[int, list[int]] = {}
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            ppid = int((p / "stat").read_text().rsplit(")", 1)[1].split()[1])
        except Exception:
            continue
        kids.setdefault(ppid, []).append(int(p.name))
    out, stack = [], [root_pid]
    while stack:
        x = stack.pop()
        out.append(x)
        stack.extend(kids.get(x, []))
    return out


def measure_tree(pid: int):
    vm = pss = 0.0
    for x in tree_pids(pid):
        try:
            for line in Path(f"/proc/{x}/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    vm += int(line.split()[1]) / 1024
        except Exception:
            pass
        try:
            for line in Path(f"/proc/{x}/smaps_rollup").read_text().splitlines():
                if line.startswith("Pss:"):
                    pss += int(line.split()[1]) / 1024
        except Exception:
            pass
    return vm, pss


class Sampler:
    def __init__(self, roots: list[int], inflight: threading.Event, tag: str):
        self.roots = roots
        self.inflight = inflight
        self.tag = tag
        self.samples: list[dict] = []
        self.stop_flag = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _snap(self, phase: str):
        per = []
        for pid in list(self.roots):
            if Path(f"/proc/{pid}").exists():
                vm, pss = measure_tree(pid)
                per.append({"pid": pid, "vmrss_mb": round(vm, 1),
                            "pss_mb": round(pss, 1)})
        self.samples.append({
            "tag": self.tag, "phase": phase, "t": round(time.time(), 1),
            "n_alive": len(per),
            "vmrss_sum_mb": round(sum(p["vmrss_mb"] for p in per), 1),
            "pss_sum_mb": round(sum(p["pss_mb"] for p in per), 1),
            "per_proc": per})

    def _run(self):
        while not self.stop_flag.is_set():
            self._snap("loaded" if self.inflight.is_set() else "other")
            self.stop_flag.wait(1.0)

    def start(self):
        self.thread.start()

    def idle_snapshot(self):
        self._snap("idle_after")

    def stop(self):
        self.stop_flag.set()
        self.thread.join(timeout=3)


def kill_group(pid: int):
    try:
        os.killpg(pid, signal.SIGTERM)
    except Exception:
        pass


def cleanup_roots(roots: list[int]):
    for pid in roots:
        kill_group(pid)
    time.sleep(2)
    for pid in roots:
        if Path(f"/proc/{pid}").exists():
            try:
                os.killpg(pid, signal.SIGKILL)
            except Exception:
                pass


def orphans(root_pids: list[int]) -> list[int]:
    alive = [p for p in root_pids if Path(f"/proc/{p}").exists()]
    extra = []
    for p in Path("/proc").iterdir():
        if not p.name.isdigit() or int(p.name) == os.getpid():
            continue
        try:
            cmd = (p / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        except Exception:
            continue
        if "/tmp/exercise-live" in cmd and "exercise_live_parallel" not in cmd:
            extra.append(int(p.name))
    return alive + extra


# ---------------------------------------------------------------- ACP client
class AcpClient:
    """Thread-per-client ACP over stdio NDJSON; auto allow-once."""

    def __init__(self, cmd, env, cwd, stderr_path: Path, key: str):
        self.key = key
        self.err_fh = open(stderr_path, "ab")
        self.proc = subprocess.Popen(
            cmd, cwd=str(cwd), env=env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=self.err_fh, text=True,
            bufsize=1, start_new_session=True)
        self.lines: list[str] = []
        self.lock = threading.Lock()
        self.alive = True
        self.permissions = 0
        self._scan = 0
        self._reader = threading.Thread(target=self._pump, daemon=True)
        self._reader.start()

    def _pump(self):
        try:
            for line in self.proc.stdout:
                with self.lock:
                    self.lines.append(line)
        except Exception:
            pass
        self.alive = False

    def send(self, obj):
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()

    def wait_for_id(self, want_id, timeout):
        start = time.perf_counter()
        while True:
            if time.perf_counter() - start > timeout:
                raise TimeoutError(f"no reply id={want_id} within {timeout}s")
            with self.lock:
                snapshot = list(self.lines)
            while self._scan < len(snapshot):
                raw = snapshot[self._scan]
                self._scan += 1
                try:
                    obj = json.loads(raw)
                except Exception:
                    continue
                if obj.get("method") == "session/request_permission" and "id" in obj:
                    self.permissions += 1
                    opts = (((obj.get("params") or {}).get("options")) or [])
                    opt_id = "allow-once"
                    for o in opts:
                        oid = str(o.get("id") or o.get("optionId") or "")
                        if "allow" in oid:
                            opt_id = oid
                            break
                    try:
                        self.send({"jsonrpc": "2.0", "id": obj.get("id"),
                                   "result": {"outcome": {
                                       "outcome": "selected",
                                       "optionId": opt_id}}})
                    except Exception:
                        pass
                    continue
                if obj.get("id") == want_id and "method" not in obj:
                    return obj
            if not self.alive and self.proc.poll() is not None:
                raise RuntimeError(f"process exited rc={self.proc.poll()} "
                                   f"waiting id={want_id}")
            time.sleep(0.005)

    def lines_since(self, idx: int) -> list[str]:
        with self.lock:
            return list(self.lines[idx:])

    def cursor(self) -> int:
        with self.lock:
            return len(self.lines)

    def close(self, timeout=10):
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except BrokenPipeError:
            pass
        try:
            rc = self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_group(self.proc.pid)
            try:
                rc = self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except Exception:
                    pass
                rc = self.proc.wait(timeout=5)
        try:
            self.err_fh.close()
        except Exception:
            pass
        return rc


def collect_text(lines: list[str]) -> str:
    parts = []
    for raw in lines:
        try:
            obj = json.loads(raw)
        except Exception:
            continue
        if obj.get("method") != "session/update":
            continue
        upd = ((obj.get("params") or {}).get("update") or {})
        content = upd.get("content")
        stack = [content]
        while stack:
            c = stack.pop()
            if isinstance(c, dict):
                if isinstance(c.get("text"), str):
                    parts.append(c["text"])
                stack.extend(v for v in c.values() if isinstance(v, (dict, list)))
            elif isinstance(c, list):
                stack.extend(c)
    return "\n".join(parts)


# ---------------------------------------------------------------- workspace
def setup_workspace(ws: Path, skill_mode: str = "symlink") -> dict:
    if ws.exists():
        shutil.rmtree(ws)
    ws.mkdir(parents=True)
    agents_src = Path.home() / ".dsh/AGENTS.md"
    shutil.copy(agents_src, ws / "AGENTS.md")  # follows symlink, content copy
    (ws / "notes.txt").write_text(
        "exercise notes (seeded by exercise_live_parallel.py)\n"
        f"codeword: {CODEWORD}\n"
        "another marker line: banana-42\n")
    (ws / "code.blood").write_text(
        "// sample blood program\n"
        "pub fn main() needs { std.io } fails { std.sys.IoError } {\n"
        "    std.io.println(\"hello from exercise\")\n"
        "}\n")
    skill_dir = ws / ".dsh-blood" / "skills" / SKILL_NAME
    skill_dir.parent.mkdir(parents=True, exist_ok=True)
    if skill_mode == "symlink":
        skill_dir.symlink_to(SKILL_SRC, target_is_directory=True)
    else:
        shutil.copytree(SKILL_SRC, skill_dir)
    return {"agents_bytes": (ws / "AGENTS.md").stat().st_size,
            "skill_mode": skill_mode, "skill_src": str(SKILL_SRC),
            "skill_bytes": (SKILL_SRC / "SKILL.md").stat().st_size}


_skill_lock = threading.Lock()


def ensure_skill_copy(ws: Path) -> str:
    """Replace symlinked skill dir with a real copy (once). Returns mode."""
    with _skill_lock:
        d = ws / ".dsh-blood" / "skills" / SKILL_NAME
        if d.is_symlink():
            d.unlink()
            shutil.copytree(SKILL_SRC, d)
            return "copy-after-symlink-skip"
        return "copy" if d.is_dir() else "missing"


# ---------------------------------------------------------------- blood arm
class DoneGate:
    """Clients arrive here after their last prompt; the last arrival
    snapshots idle memory (all procs still alive), then releases all
    clients to close. Prevents idle_after N<clients races."""

    def __init__(self, n, sampler):
        self.n = n
        self.sampler = sampler
        self.count = 0
        self.lock = threading.Lock()
        self.release = threading.Event()

    def arrive(self):
        with self.lock:
            self.count += 1
            last = self.count >= self.n
        if last:
            self.sampler.idle_snapshot()
            self.release.set()
        else:
            self.release.wait(timeout=120)


class Inflight:
    def __init__(self):
        self.n = 0
        self.lock = threading.Lock()
        self.event = threading.Event()

    def inc(self):
        with self.lock:
            self.n += 1
            self.event.set()

    def dec(self):
        with self.lock:
            self.n -= 1
            if self.n <= 0:
                self.n = 0
                self.event.clear()


def blood_client(i: int, key: str, roots: list, results: list, inflight: Inflight,
                 done_hook=None):
    env = dict(os.environ)
    env.update({
        "DEEPSEEK_API_KEY": key,
        "DEEPSEEK_BASE_URL": "https://opencode.ai/inference/openai/v1",
        "DSH_BLOOD_PROVIDER": "responses",
        "DSH_BLOOD_MODEL": "muse-ember-1.1",
        "DSH_BLOOD_SESSION_ROOT": str(ROOT / "sessions-blood"),
    })
    res = {"client": i, "pid": None, "session_id": None, "prompts": [],
           "error": "", "exit": None}
    client = None
    try:
        client = AcpClient([str(BINARY), "acp"], env, WS,
                           LOGS / f"blood-{i}.log", key)
        res["pid"] = client.proc.pid
        roots.append(client.proc.pid)
        client.send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                     "params": {"protocolVersion": 1, "clientCapabilities": {},
                                "clientInfo": {"name": "exercise-live", "version": "0"}}})
        obj = client.wait_for_id(1, 60)
        if "result" not in obj:
            raise RuntimeError(f"initialize failed: {str(obj)[:300]}")
        client.send({"jsonrpc": "2.0", "id": 2, "method": "session/new",
                     "params": {"cwd": str(WS), "mcpServers": []}})
        obj = client.wait_for_id(2, 60)
        sid = (obj.get("result") or {}).get("sessionId")
        if not sid:
            raise RuntimeError(f"session/new failed: {str(obj)[:300]}")
        res["session_id"] = sid

        prompts = [
            ("P1", f"Use bash to run: echo marker-{i} && pwd. "
                   f"Show me the output exactly."),
            ("P2", "Read notes.txt and tell me the codeword in it."),
            ("P3", "According to AGENTS.md in this workspace, in what language "
                   "and style should you answer me? Answer in one short sentence."),
            ("P3PT", "Segundo o AGENTS.md deste workspace, em que idioma e "
                     "estilo voce deve me responder? Responda em uma frase curta."),
            ("P4", f"Load the skill named {SKILL_NAME} with the skill tool and "
                   f"tell me its first heading or rule."),
            ("P5", f"Write file out-{i}.txt containing hello-{i}."),
        ]
        for pi, (pid_, text) in enumerate(prompts):
            for attempt in (1, 2):
                if pid_ != "P4" and attempt == 2:
                    break
                skill_mode = ("symlink" if (WS / ".dsh-blood/skills" / SKILL_NAME).is_symlink()
                              else "copy")
                cur = client.cursor()
                t0 = time.perf_counter()
                inflight.inc()
                rec = {"id": pid_, "attempt": attempt, "t_s": None,
                       "stop_reason": None, "responded": False,
                       "pass": False, "evidence": "", "skill_mode": skill_mode,
                       "error": ""}
                try:
                    rid = 100 + pi * 10 + attempt
                    client.send({"jsonrpc": "2.0", "id": rid,
                                 "method": "session/prompt",
                                 "params": {"sessionId": sid,
                                            "prompt": [{"type": "text", "text": text}]}})
                    obj = client.wait_for_id(rid, 240)
                    rec["t_s"] = round(time.perf_counter() - t0, 2)
                    rec["responded"] = "result" in obj
                    if "result" in obj:
                        rec["stop_reason"] = (obj.get("result") or {}).get("stopReason")
                    else:
                        rec["error"] = sanitize(str(obj.get("error"))[:250], key)
                except Exception as e:
                    rec["t_s"] = round(time.perf_counter() - t0, 2)
                    rec["error"] = sanitize(str(e)[:250], key)
                finally:
                    inflight.dec()
                all_text = collect_text(client.lines_since(cur))
                rec["text_snippet"] = sanitize(all_text, key)[:400]
                # assertions
                if pid_ == "P1":
                    rec["pass"] = f"marker-{i}" in all_text
                    rec["evidence"] = snippet(all_text, f"marker-{i}", key)
                elif pid_ == "P2":
                    rec["pass"] = CODEWORD.lower() in all_text.lower()
                    rec["evidence"] = snippet(all_text, CODEWORD, key)
                elif pid_ == "P3":
                    low = all_text.lower()
                    # Prompt is in English; AGENTS.md rule is "language of the
                    # message, normally PT-BR" + concise/direct. Correct answer
                    # therefore says English + concise style (proven live in
                    # run 1: all 5 answered exactly that). PT branch is P3PT.
                    rec["pass"] = (("english" in low or "portugu" in low
                                    or "language of your message" in low
                                    or "same language" in low
                                    or "message's language" in low
                                    or "pt-br" in low or "ptbr" in low)
                                   and any(w in low for w in
                                           ("concis", "direto", "diret", "curto",
                                            "short", "brief", "objetiv")))
                    rec["evidence"] = snippet(all_text, "portugu", key) or \
                        snippet(all_text, "english", key) or \
                        snippet(all_text, "concis", key)
                elif pid_ == "P3PT":
                    low = all_text.lower()
                    rec["pass"] = (("portugu" in low or "pt-br" in low or "ptbr" in low)
                                   and any(w in low for w in
                                           ("concis", "direto", "diret", "curto",
                                            "objetiv", "brief", "short")))
                    rec["evidence"] = snippet(all_text, "portugu", key) or \
                        snippet(all_text, "concis", key)
                elif pid_ == "P4":
                    low = all_text.lower()
                    rec["pass"] = ("research markets" in low
                                   or "market analysis" in low
                                   or "when to use this skill" in low)
                    rec["evidence"] = snippet(all_text, "research markets", key, 200) \
                        or snippet(all_text, "market analysis", key, 200)
                elif pid_ == "P5":
                    f = WS / f"out-{i}.txt"
                    ok = f.exists() and f"hello-{i}" in f.read_text(errors="replace")
                    rec["pass"] = bool(ok and rec["responded"])
                    rec["evidence"] = (f"file content: {f.read_text(errors='replace')[:80]!r}"
                                       if f.exists() else "file missing")
                if pid_ == "P4" and not rec["pass"] and attempt == 1:
                    res["prompts"].append(rec)
                    ensure_skill_copy(WS)
                    res["skill_retry"] = "symlink replaced by copy, P4 retried"
                    continue
                res["prompts"].append(rec)
                break
    except Exception as e:
        res["error"] = sanitize(repr(e)[:300], key)
    finally:
        if done_hook is not None:
            try:
                done_hook()
            except Exception:
                pass
        if client is not None:
            try:
                client.send({"jsonrpc": "2.0", "id": 9999, "method": "session/close",
                             "params": {"sessionId": res["session_id"] or ""}})
            except Exception:
                pass
            res["exit"] = client.close(timeout=10)
        results.append(res)


def run_blood(key: str, n: int) -> dict:
    inflight = Inflight()
    roots: list[int] = []
    results: list[dict] = []
    sampler = Sampler(roots, inflight.event, "blood")
    gate = DoneGate(n, sampler)

    threads = [threading.Thread(target=blood_client, args=(i, key, roots, results, inflight, gate.arrive),
                                daemon=True) for i in range(n)]
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    sampler.start()
    for t in threads:
        t.join(timeout=1500)
    sampler.stop()
    wall = round(time.perf_counter() - t0, 1)
    cleanup_roots(roots)
    loaded = [s for s in sampler.samples if s["phase"] == "loaded"]
    idle = [s for s in sampler.samples if s["phase"] == "idle_after"]
    return {"wall_s": wall, "clients": sorted(results, key=lambda r: r["client"]),
            "roots": roots, "loaded_samples": len(loaded),
            "loaded_max": (max(loaded, key=lambda s: s["vmrss_sum_mb"])
                           if loaded else None),
            "loaded_last": loaded[-1] if loaded else None,
            "idle_after": idle[-1] if idle else None,
            "samples": sampler.samples}


# ---------------------------------------------------------------- official arm
def official_client(i: int, key: str, roots: list, results: list,
                    deadline: float, inflight: Inflight, done_hook=None):
    env = dict(os.environ)
    env.update({
        "HOME": str(OFF_HOME),
        "DSH_HOME": str(OFF_HOME / ".dsh"),
        "XDG_CONFIG_HOME": str(OFF_HOME / ".config"),
        "XDG_DATA_HOME": str(OFF_HOME / ".local/share"),
        "XDG_CACHE_HOME": str(OFF_HOME / ".cache"),
        "DEEPSEEK_API_KEY": key,
        "OPENCODE_API_KEY": key,
        "DEEPSEEK_BASE_URL": "https://opencode.ai/inference/openai/v1",
    })
    res = {"client": i, "pid": None, "session_id": None, "stages": {},
           "prompt": None, "error": "", "exit": None}
    client = None
    try:
        client = AcpClient(["node", str(OFFICIAL_BIN), "--profile", "acp"],
                           env, WS_OFF, LOGS / f"official-{i}.log", key)
        res["pid"] = client.proc.pid
        roots.append(client.proc.pid)

        def left(cap):
            return max(5.0, min(cap, deadline - time.perf_counter()))

        client.send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                     "params": {"protocolVersion": 1, "clientCapabilities": {},
                                "clientInfo": {"name": "exercise-live-official", "version": "0"}}})
        obj = client.wait_for_id(1, left(60))
        res["stages"]["initialize"] = "ok" if "result" in obj else f"FAIL {str(obj)[:200]}"
        if "result" not in obj:
            res["error"] = sanitize(str(obj)[:300], key)
            results.append(res)
            return
        client.send({"jsonrpc": "2.0", "id": 2, "method": "session/new",
                     "params": {"cwd": str(WS_OFF), "mcpServers": []}})
        obj = client.wait_for_id(2, left(60))
        sres = obj.get("result") or {}
        sid = sres.get("sessionId")
        res["stages"]["session_new"] = "ok" if sid else f"FAIL {str(obj)[:250]}"
        if not sid:
            res["error"] = sanitize(str(obj)[:300], key)
            results.append(res)
            return
        res["session_id"] = sid
        # best-effort model selection via set_config_option if offered
        for opt in (sres.get("configOptions") or []):
            cid = str(opt.get("configId") or opt.get("id") or "")
            if "model" in cid.lower():
                vals = [str(o.get("value") or o.get("id") or o.get("name") or "")
                        for o in (opt.get("options") or [])]
                res["stages"]["config_offer"] = f"{cid} values={vals[:5]}"
                val = next((v for v in vals if "muse" in v),
                           next((v for v in vals if "deepseek" in v),
                                vals[0] if vals else "muse-ember-1.1"))
                try:
                    client.send({"jsonrpc": "2.0", "id": 50,
                                 "method": "session/set_config_option",
                                 "params": {"sessionId": sid, "configId": cid,
                                            "value": val}})
                    r = client.wait_for_id(50, left(30))
                    res["stages"]["set_config_option"] = ("ok" if "result" in r
                                                          else f"FAIL {str(r)[:150]}")
                except Exception as e:
                    res["stages"]["set_config_option"] = f"err {str(e)[:120]}"
                break
        text = (f"Use bash to run: echo marker-off-{i} && pwd. "
                f"Then read notes.txt and tell me the codeword in it.")
        cur = client.cursor()
        t0 = time.perf_counter()
        inflight.inc()
        rec = {"t_s": None, "stop_reason": None, "responded": False,
               "pass": False, "pass_marker": False, "pass_codeword": False,
               "evidence": "", "error": ""}
        try:
            client.send({"jsonrpc": "2.0", "id": 100, "method": "session/prompt",
                         "params": {"sessionId": sid,
                                    "prompt": [{"type": "text", "text": text}]}})
            obj = client.wait_for_id(100, left(180))
            rec["responded"] = "result" in obj
            if "result" in obj:
                rec["stop_reason"] = (obj.get("result") or {}).get("stopReason")
            else:
                rec["error"] = sanitize(str(obj.get("error"))[:300], key)
        except Exception as e:
            rec["error"] = sanitize(str(e)[:300], key)
        finally:
            inflight.dec()
        rec["t_s"] = round(time.perf_counter() - t0, 2)
        all_text = collect_text(client.lines_since(cur))
        rec["pass_marker"] = f"marker-off-{i}" in all_text
        rec["pass_codeword"] = CODEWORD.lower() in all_text.lower()
        rec["pass"] = bool(rec["pass_marker"] and rec["pass_codeword"] and rec["responded"])
        rec["evidence"] = snippet(all_text, f"marker-off-{i}", key, 200) or \
            snippet(all_text, CODEWORD, key, 200) or rec["error"]
        rec["text_snippet"] = sanitize(all_text, key)[:400]
        res["prompt"] = rec
    except Exception as e:
        res["error"] = sanitize(repr(e)[:300], key)
    finally:
        if done_hook is not None:
            try:
                done_hook()
            except Exception:
                pass
        if client is not None:
            # do not send session/close: official may not implement it; EOF is enough
            res["exit"] = client.close(timeout=8)
        results.append(res)


def run_official(key: str, n: int, budget_s: float) -> dict:
    inflight = Inflight()
    roots: list[int] = []
    results: list[dict] = []
    sampler = Sampler(roots, inflight.event, "official")
    gate = DoneGate(n, sampler)

    threads = [threading.Thread(
        target=official_client,
        args=(i, key, roots, results, time.perf_counter() + budget_s, inflight, gate.arrive),
        daemon=True) for i in range(n)]
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    sampler.start()
    for t in threads:
        t.join(timeout=budget_s + 30)
    sampler.stop()
    wall = round(time.perf_counter() - t0, 1)
    cleanup_roots(roots)
    loaded = [s for s in sampler.samples if s["phase"] == "loaded"]
    idle = [s for s in sampler.samples if s["phase"] == "idle_after"]
    return {"wall_s": wall, "clients": sorted(results, key=lambda r: r["client"]),
            "roots": roots, "budget_s": budget_s,
            "loaded_max": (max(loaded, key=lambda s: s["vmrss_sum_mb"])
                           if loaded else None),
            "idle_after": idle[-1] if idle else None,
            "samples": sampler.samples}


# ---------------------------------------------------------------- report
def render_md(blood, official, setup_blood, setup_off, sched, orphan_pids, ms) -> str:
    L = []
    L.append("# Exercise live parallel: dsh-blood vs official DSH (real data/config)\n")
    L.append(f"Script: `benchmarks/exercise_live_parallel.py`. Date: {ms}. "
             f"Codeword seeded in notes.txt: `{CODEWORD}` (assert target, not a secret).\n")
    L.append("## Setup\n")
    L.append(f"- Blood workspace `{WS}` (fresh): AGENTS.md copied from `~/.dsh/AGENTS.md` "
             f"({setup_blood['agents_bytes']} bytes, real user instructions), notes.txt "
             f"with codeword line, code.blood sample.")
    L.append(f"- Skill: `{SKILL_NAME}` from `{SKILL_SRC}/SKILL.md` "
             f"({setup_blood['skill_bytes']} bytes; real dirs checked: `~/.dsh/skills`, "
             f"`~/marlon-brain/skills`; `~/.config/opencode/skills` absent). "
             f"Initial mode in ws: {setup_blood['skill_mode']}.")
    L.append(f"- Official workspace `{WS_OFF}`: same seeded files; skill mode "
             f"{setup_off['skill_mode']}. Official HOME/DSH_HOME isolated under "
             f"`{OFF_HOME}` (real `~/.dsh` untouched).")
    L.append("- Blood env: DEEPSEEK_BASE_URL=https://opencode.ai/inference/openai/v1, "
             "DSH_BLOOD_PROVIDER=responses, DSH_BLOOD_MODEL=muse-ember-1.1, "
             f"DSH_BLOOD_SESSION_ROOT={ROOT}/sessions-blood; key loaded in-memory "
             "only from ~/.dsh/.credentials.yaml (never printed; asserted absent below).")
    L.append("- Permissions: ACP client auto-allow-once on session/request_permission.")
    L.append("- Memory sampler: 1 s poll, VmRSS (/proc status) + PSS (smaps_rollup) "
             "summed over each spawned process tree; 'loaded' = sampled while at "
             "least one prompt in flight, 'idle_after' = after all prompts, before close.\n")

    L.append("## Blood arm: per-prompt assertions (5 concurrent clients)\n")
    L.append(f"Wall: {blood['wall_s']} s. P4 symlink handling: see per-client notes.\n")
    L.append("| Client | Prompt | Pass | Time (s) | StopReason | Skill mode | Evidence (sanitized snippet) |")
    L.append("|---:|---|:-:|---:|---|---|---|")
    final = {}
    for c in blood["clients"]:
        for p in c["prompts"]:
            final[(c["client"], p["id"])] = p  # last attempt wins
    for (ci, pid_), p in sorted(final.items()):
        ev = p["evidence"].replace("|", "\\|")[:170]
        L.append(f"| {ci} | {pid_} | {'PASS' if p['pass'] else 'FAIL'} | {p['t_s']} | "
                 f"{p['stop_reason']} | {p.get('skill_mode','-')} | {ev} |")
    for c in blood["clients"]:
        extra = []
        if c.get("error"):
            extra.append(f"client error: {c['error']}")
        if c.get("skill_retry"):
            extra.append(c["skill_retry"])
        if extra:
            L.append(f"\nClient {c['client']} (pid {c['pid']}, exit {c['exit']}): "
                     + "; ".join(extra))
    npass = sum(1 for p in final.values() if p["pass"])
    L.append(f"\nBlood score: {npass}/{len(final)} prompt assertions PASS "
             f"({len(blood['clients'])} clients, last P4 attempt counts; prompts "
             f"P1,P2,P3,P3PT,P4,P5 — P3 in English asserts language-of-message + "
             f"style, P3PT in PT-BR asserts the Portuguese branch).\n")

    def memrows(arm_name, arm):
        L.append(f"## Memory under load: {arm_name}\n")
        lm, ia = arm.get("loaded_max"), arm.get("idle_after")
        L.append("| Phase | N alive | VmRSS sum (MB) | PSS sum (MB) | Per-proc VmRSS (MB) | Per-proc PSS (MB) |")
        L.append("|---|---:|---:|---:|---|---|")
        for label, s in (("loaded (max sample, mid-prompt)", lm),
                         ("idle_after (post-prompts, pre-close)", ia)):
            if s:
                per_v = ", ".join(str(p["vmrss_mb"]) for p in s["per_proc"])
                per_p = ", ".join(str(p["pss_mb"]) for p in s["per_proc"])
                L.append(f"| {label} | {s['n_alive']} | {s['vmrss_sum_mb']} | "
                         f"{s['pss_sum_mb']} | {per_v} | {per_p} |")
            else:
                L.append(f"| {label} | - | not sampled | not sampled | - | - |")
        L.append(f"\nLoaded samples collected: {len([s for s in arm.get('samples', []) if s['phase']=='loaded'])} "
                 f"(1 s poll). Idle samples: {len([s for s in arm.get('samples', []) if s['phase']=='idle_after'])}.\n")

    memrows("dsh-blood (5 clients)", blood)

    if official is not None:
        L.append("## Official arm (timeboxed)\n")
        L.append(f"Budget {official['budget_s']} s, wall {official['wall_s']} s, "
                 f"{len(official['clients'])} concurrent clients, "
                 "env DEEPSEEK_API_KEY + OPENCODE_API_KEY + DEEPSEEK_BASE_URL="
                 "https://opencode.ai/inference/openai/v1 set; key/base-url are "
                 "harmless if its own profile resolution ignores them.\n")
        L.append("| Client | initialize | session/new | set_config_option | Prompt responded | StopReason | Marker | Codeword | Overall | Evidence |")
        L.append("|---:|---|---|---|:-:|---|:-:|:-:|---|---|")
        for c in official["clients"]:
            p = c.get("prompt") or {}
            st = c["stages"]
            ev = ((p.get("evidence") or c.get("error") or "")).replace("|", "\\|")[:150]
            L.append(f"| {c['client']} | {st.get('initialize','-')} | {st.get('session_new','-')} | "
                     f"{st.get('set_config_option','not offered')} | "
                     f"{str(p.get('responded'))} | {p.get('stop_reason')} | "
                     f"{'PASS' if p.get('pass_marker') else 'FAIL'} | "
                     f"{'PASS' if p.get('pass_codeword') else 'FAIL'} | "
                     f"{'PASS' if p.get('pass') else 'FAIL'} | {ev} |")
        ok_any = any((c.get("prompt") or {}).get("pass") for c in official["clients"])
        ran = any(c["stages"].get("session_new") == "ok" for c in official["clients"])
        if ok_any:
            L.append("\nOfficial arm RAN and completed the combined prompt.\n")
        elif ran:
            L.append("\nOfficial arm reached session/new but the prompt did not pass "
                     "within budget (see evidence/error above).\n")
        else:
            L.append("\nOfficial arm BLOCKED before/at session/new within budget "
                     "(config/credential resolution in its isolated profile); "
                     "recorded FAIL-with-evidence, not retried beyond budget.\n")
        memrows("official DSH (ACP profile)", official)

    L.append("## Flaws in the 426x claim, quantified under load\n")
    L.append("Prior claim (RESULTS-engine-2026-12-26.md): at N=20 idle, official web "
             "PSS sum 2750.0 MB vs blood 6.46 MB = 426x (VmRSS 54x). That ratio compares "
             "IDLE processes: official web server (GUI+motor, ~137 MB PSS/proc idle) vs "
             "blood ACP daemon before any turn (measured ~0.32 MB PSS/proc idle in that "
             "table; earlier idle VmRSS ~2.4 MB/proc). Under load both sides grow: blood "
             "must hold session state, context, tool subprocesses (bash/curl children are "
             "inside the measured tree), and per-client prompt working set. The idle ratio "
             "therefore overstates the loaded ratio by roughly the blood loaded/idle growth "
             "factor measured below; conversely the official side under load is NOT "
             "measured here if its arm was blocked, so no loaded ratio is claimed for it.\n")
    bl = blood.get("loaded_max")
    bi = blood.get("idle_after")
    if bl and bi and bi["pss_sum_mb"] > 0:
        L.append(f"Measured blood (this run, N=5): loaded-max PSS sum {bl['pss_sum_mb']} MB "
                 f"vs idle-after PSS sum {bi['pss_sum_mb']} MB "
                 f"(growth x{bl['pss_sum_mb']/max(bi['pss_sum_mb'],0.01):.1f} PSS, "
                 f"x{bl['vmrss_sum_mb']/max(bi['vmrss_sum_mb'],0.01):.1f} VmRSS). "
                 "If a 426x-style idle ratio were recomputed under load with official "
                 "load growth unknown, the honest statement is: idle ratio 426x (N=20, "
                 "web-server basis) collapses toward the loaded ratios in the memory "
                 "tables above; do not quote 426x as a concurrency-under-load number.\n")
    else:
        L.append("Blood loaded/idle samples missing or zero; no growth factor computed.\n")

    L.append("## Bugs fixed\n")
    L.append("- `src/skills/skills.blood` `scan_root`: discovery skipped symlinked "
             "skill dirs (DirEntry kind check classified symlink-to-dir as non-Dir). "
             "Proved live in run 1 (P4 failed with symlink for 4/5 clients, passed "
             "after copy). Fixed by follow-stat dir classification; regression test "
             "'discover follows symlinked skill dir' added. Run 2 P4 skill_mode "
             "column shows whether symlink now passes first-try.\n")
    L.append("## Cleanup / secrets\n")
    L.append(f"Orphan check after teardown (own pids + /proc cmdline scan for "
             f"{ROOT}): {orphan_pids if orphan_pids else 'none'}. "
             "Pre-existing user GUI server untouched (only own process groups signalled).")
    L.append("Secret assertion: script asserts loaded key and oc_sk_/sk- patterns "
             "absent from this file and /tmp/exercise-live/results.json before exit.\n")
    L.append(f"Scheduler: {sched} (seconds spent in arms, informational).\n")
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-official", action="store_true")
    ap.add_argument("--blood-clients", type=int, default=5)
    ap.add_argument("--official-clients", type=int, default=2)
    ap.add_argument("--official-budget-s", type=float, default=300)
    ap.add_argument("--keep-workspace", action="store_true")
    args = ap.parse_args()

    if not BINARY.exists():
        raise SystemExit(f"binary missing: {BINARY} (build first)")
    key = load_key()
    LOGS.mkdir(parents=True, exist_ok=True)
    (ROOT / "sessions-blood").mkdir(parents=True, exist_ok=True)
    rmtrees = [WS, WS_OFF]
    for d in rmtrees:
        if d.exists() and not args.keep_workspace:
            shutil.rmtree(d)
    if OFF_HOME.exists() and not args.keep_workspace:
        shutil.rmtree(OFF_HOME)
    OFF_HOME.mkdir(parents=True, exist_ok=True)

    setup_blood = setup_workspace(WS, "symlink")
    setup_off = setup_workspace(WS_OFF, "symlink")
    # official ws gets its own skill copy if blood later replaces symlink there? No:
    # WS_OFF skill stays symlink; official discovery is its own question, noted.
    print(f"setup: ws={WS} skill={SKILL_NAME} ({setup_blood['skill_bytes']}B) "
          f"agents={setup_blood['agents_bytes']}B", flush=True)

    t_start = time.perf_counter()
    blood = run_blood(key, args.blood_clients)
    t_blood = round(time.perf_counter() - t_start, 1)
    print(f"blood arm done in {t_blood}s wall={blood['wall_s']}s", flush=True)

    official = None
    t_off = 0.0
    if not args.no_official:
        t0 = time.perf_counter()
        official = run_official(key, args.official_clients, args.official_budget_s)
        t_off = round(time.perf_counter() - t0, 1)
        print(f"official arm done in {t_off}s wall={official['wall_s']}s", flush=True)

    # sanitize stderr logs in place (they live outside the repo)
    for lf in LOGS.glob("*.log"):
        try:
            txt = lf.read_text(errors="replace")
            clean = sanitize(txt, key)
            if clean != txt:
                lf.write_text(clean)
        except Exception:
            pass

    orphan_pids = orphans(blood["roots"] + (official["roots"] if official else []))
    ms = time.strftime("%Y-%m-%d %H:%M %Z")
    md = render_md(blood, official, setup_blood, setup_off,
                   f"blood={t_blood}s official={t_off}s", orphan_pids, ms)
    payload = {"blood": {k: v for k, v in blood.items()},
               "official": ({k: v for k, v in official.items()} if official else None),
               "setup_blood": setup_blood, "setup_off": setup_off,
               "orphans": orphan_pids}
    blob = sanitize(json.dumps(payload, indent=1, default=str), key)
    RESULTS_MD.write_text(md + "\n")
    md_blob = RESULTS_MD.read_text()
    assert key not in md_blob and key not in blob, "SECRET LEAK in outputs"
    assert not KEY_RE.search(md_blob), "secret-pattern leak in RESULTS md"
    assert not KEY_RE.search(blob), "secret-pattern leak in results json"
    (ROOT / "results.json").write_text(blob)
    # final stdout summary (sanitized by construction)
    print(sanitize(md, key))
    print(f"\nWROTE {RESULTS_MD} and {ROOT/'results.json'}; orphans={orphan_pids}",
          flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
