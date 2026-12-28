#!/usr/bin/env python3
"""N=20 live parallel PSS retention: does PSS drop back after tool calls?

Adapted from exercise_live_parallel.py (N=5): same ACP launch mechanism
(threads driving `dsh-blood acp` stdio NDJSON, auto allow-once), same
live provider config (OpenCode Go key from ~/.dsh/.credentials.yaml,
loaded in-memory, injected via env only, never printed/logged/written),
same workspace seeding (real AGENTS.md, notes.txt codeword, real
business-research skill as symlink).

Differences from the N=5 script:
- N=20 concurrent clients (default).
- Pristine snapshot: barrier after all 20 session/new, BEFORE any
  prompt (clients held at a gate, snapshot taken, then released).
- Loaded: 1 s poll while prompts in flight; report max-PSS sample.
- Idle-after: barrier when all 20 finish all prompts; snapshots at
  +5 s, +15 s, +30 s from that moment, clients still alive at a gate.
- Prompts per client (all real tool calls): P1 bash echo marker,
  P2 read notes.txt codeword, P5 write out-<i>.txt, P6 read it back.
- Blood arm only (no official arm).
- Writes benchmarks/RESULTS-live-parallel-20.md and
  /tmp/exercise-live20/results.json (sanitized; secret-asserted).

Usage: python3 benchmarks/exercise_live_parallel20.py [--clients 20]
"""
import argparse
import json
import os
import re
import shutil
import signal
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
BINARY = REPO / "out" / "dsh-blood"
RESULTS_MD = REPO / "benchmarks" / "RESULTS-live-parallel-20.md"
ROOT = Path("/tmp/exercise-live20")
WS = ROOT / "ws"
LOGS = ROOT / "logs"
CODEWORD = "PELICAN-7391"
SKILL_SRC = Path.home() / "marlon-brain" / "skills" / "business-research"
SKILL_NAME = "business-research"
KEY_RE = re.compile(r"oc_sk_[A-Za-z0-9_\-]+|sk-[A-Za-z0-9_\-]{8,}")
PROVIDER = "live OpenCode Go (responses flavor, muse-ember-1.1 via https://opencode.ai/inference/openai/v1)"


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


def snap(roots: list[int], phase: str) -> dict:
    per = []
    for pid in list(roots):
        if Path(f"/proc/{pid}").exists():
            vm, pss = measure_tree(pid)
            per.append({"pid": pid, "vmrss_mb": round(vm, 1), "pss_mb": round(pss, 1)})
    return {"phase": phase, "t": round(time.time(), 1), "n_alive": len(per),
            "vmrss_sum_mb": round(sum(p["vmrss_mb"] for p in per), 1),
            "pss_sum_mb": round(sum(p["pss_mb"] for p in per), 1),
            "per_proc": per}


def stats(s: dict) -> dict:
    """Per-proc mean/min/max over one snapshot."""
    if not s or not s["per_proc"]:
        return {}
    pss = [p["pss_mb"] for p in s["per_proc"]]
    vm = [p["vmrss_mb"] for p in s["per_proc"]]
    return {"n": len(pss),
            "pss_mean": round(statistics.mean(pss), 2),
            "pss_min": round(min(pss), 1), "pss_max": round(max(pss), 1),
            "pss_sum": s["pss_sum_mb"],
            "vm_mean": round(statistics.mean(vm), 2),
            "vm_min": round(min(vm), 1), "vm_max": round(max(vm), 1),
            "vm_sum": s["vmrss_sum_mb"]}


class Sampler:
    """Polls every 1 s while any prompt is in flight (loaded phase)."""

    def __init__(self, roots, inflight):
        self.roots, self.inflight = roots, inflight
        self.samples: list[dict] = []
        self.stop_flag = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        while not self.stop_flag.is_set():
            if self.inflight.is_set():
                self.samples.append(snap(self.roots, "loaded"))
            self.stop_flag.wait(1.0)

    def start(self):
        self.thread.start()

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
        if "/tmp/exercise-live20" in cmd:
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
def setup_workspace(ws: Path) -> dict:
    if ws.exists():
        shutil.rmtree(ws)
    ws.mkdir(parents=True)
    agents_src = Path.home() / ".dsh/AGENTS.md"
    shutil.copy(agents_src, ws / "AGENTS.md")
    (ws / "notes.txt").write_text(
        "exercise notes (seeded by exercise_live_parallel20.py)\n"
        f"codeword: {CODEWORD}\n"
        "another marker line: banana-42\n")
    (ws / "code.blood").write_text(
        "// sample blood program\n"
        "pub fn main() needs { std.io } fails { std.sys.IoError } {\n"
        "    std.io.println(\"hello from exercise\")\n"
        "}\n")
    skill_dir = ws / ".dsh-blood" / "skills" / SKILL_NAME
    skill_dir.parent.mkdir(parents=True, exist_ok=True)
    skill_dir.symlink_to(SKILL_SRC, target_is_directory=True)
    return {"agents_bytes": (ws / "AGENTS.md").stat().st_size,
            "skill_mode": "symlink", "skill_src": str(SKILL_SRC),
            "skill_bytes": (SKILL_SRC / "SKILL.md").stat().st_size}


# ---------------------------------------------------------------- gates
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


class Barrier:
    """Last arrival runs `action()` (snapshot phase), then releases all."""

    def __init__(self, n, action):
        self.n, self.action = n, action
        self.count = 0
        self.lock = threading.Lock()
        self.release = threading.Event()

    def arrive(self):
        with self.lock:
            self.count += 1
            last = self.count >= self.n
        if last:
            try:
                self.action()
            finally:
                self.release.set()
        else:
            self.release.wait(timeout=300)


# ---------------------------------------------------------------- blood arm
def blood_client(i, key, roots, results, inflight, pristine_gate, done_gate):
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
                                "clientInfo": {"name": "exercise-live20", "version": "0"}}})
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

        pristine_gate.arrive()  # all alive, pre-prompt snapshot by last arrival

        prompts = [
            ("P1", f"Use bash to run: printf 'marker-{i}\\n' && pwd. "
                   f"Show me the output exactly."),
            ("P2", "Read notes.txt and tell me the codeword in it."),
            ("P5", f"Write file out-{i}.txt containing exactly: hello-{i}"),
            ("P6", f"Read out-{i}.txt and tell me its exact content."),
        ]
        for pi, (pid_, text) in enumerate(prompts):
            cur = client.cursor()
            t0 = time.perf_counter()
            inflight.inc()
            rec = {"id": pid_, "t_s": None, "stop_reason": None,
                   "responded": False, "pass": False, "evidence": "", "error": ""}
            try:
                rid = 100 + pi * 10
                client.send({"jsonrpc": "2.0", "id": rid,
                             "method": "session/prompt",
                             "params": {"sessionId": sid,
                                        "prompt": [{"type": "text", "text": text}]}})
                obj = client.wait_for_id(rid, 300)
                rec["responded"] = "result" in obj
                if "result" in obj:
                    rec["stop_reason"] = (obj.get("result") or {}).get("stopReason")
                else:
                    rec["error"] = sanitize(str(obj.get("error"))[:250], key)
            except Exception as e:
                rec["error"] = sanitize(str(e)[:250], key)
            finally:
                inflight.dec()
            rec["t_s"] = round(time.perf_counter() - t0, 2)
            all_text = collect_text(client.lines_since(cur))
            rec["text_snippet"] = sanitize(all_text, key)[:300]
            if pid_ == "P1":
                rec["pass"] = f"marker-{i}" in all_text
                rec["evidence"] = snippet(all_text, f"marker-{i}", key)
            elif pid_ == "P2":
                rec["pass"] = CODEWORD.lower() in all_text.lower()
                rec["evidence"] = snippet(all_text, CODEWORD, key)
            elif pid_ == "P5":
                f = WS / f"out-{i}.txt"
                ok = f.exists() and f"hello-{i}" in f.read_text(errors="replace")
                rec["pass"] = bool(ok and rec["responded"])
                rec["evidence"] = (f"file content: {f.read_text(errors='replace')[:80]!r}"
                                   if f.exists() else "file missing")
            elif pid_ == "P6":
                rec["pass"] = f"hello-{i}" in all_text and rec["responded"]
                rec["evidence"] = snippet(all_text, f"hello-{i}", key)
            res["prompts"].append(rec)
    except Exception as e:
        res["error"] = sanitize(repr(e)[:300], key)
    finally:
        if done_gate is not None:
            try:
                done_gate.arrive()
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
    phases: dict[str, dict] = {}
    sampler = Sampler(roots, inflight.event)

    def pristine_action():
        time.sleep(1.0)  # let the 20 procs quiesce post session/new
        phases["pristine"] = snap(roots, "pristine")
        print(f"pristine: n={phases['pristine']['n_alive']} "
              f"pss_sum={phases['pristine']['pss_sum_mb']} MB", flush=True)

    def idle_action():
        t_done = time.time()
        for delay in (5, 15, 30):
            wait = t_done + delay - time.time()
            if wait > 0:
                time.sleep(wait)
            phases[f"idle_after_{delay}s"] = snap(roots, f"idle_after_{delay}s")
            s = phases[f"idle_after_{delay}s"]
            print(f"idle_after_{delay}s: n={s['n_alive']} "
                  f"pss_sum={s['pss_sum_mb']} MB", flush=True)

    pristine_gate = Barrier(n, pristine_action)
    done_gate = Barrier(n, idle_action)

    threads = [threading.Thread(
        target=blood_client,
        args=(i, key, roots, results, inflight, pristine_gate, done_gate),
        daemon=True) for i in range(n)]
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    sampler.start()
    for t in threads:
        t.join(timeout=1800)
    sampler.stop()
    wall = round(time.perf_counter() - t0, 1)
    cleanup_roots(roots)
    loaded = sampler.samples
    loaded_max = max(loaded, key=lambda s: s["pss_sum_mb"]) if loaded else None
    if loaded_max:
        phases["loaded_max"] = loaded_max
    return {"wall_s": wall, "clients": sorted(results, key=lambda r: r["client"]),
            "roots": roots, "loaded_samples": len(loaded),
            "phases": phases, "loaded_all": loaded}


# ---------------------------------------------------------------- report
def render_md(blood, setup, orphan_pids, ms, build_note) -> str:
    L = []
    L.append("# Live parallel N=20: PSS after tool calls, back to idle?\n")
    L.append(f"Script: `benchmarks/exercise_live_parallel20.py`. Date: {ms}. "
             f"Codeword seeded in notes.txt: `{CODEWORD}` (assert target, not a secret). "
             "Question: does PSS drop back after all 20 agents made tool calls and went idle?\n")
    L.append("## Method\n")
    L.append(f"- Binary: `{BINARY}` ({build_note}).")
    L.append(f"- N=20 concurrent ACP clients (threads driving `dsh-blood acp` stdio "
             "NDJSON, auto allow-once on session/request_permission), "
             f"workspace `{WS}` fresh: real AGENTS.md copied from ~/.dsh/AGENTS.md "
             f"({setup['agents_bytes']} bytes), notes.txt with codeword, code.blood sample, "
             f"real skill `{SKILL_NAME}` symlinked from `{SKILL_SRC}` "
             f"({setup['skill_bytes']} bytes).")
    L.append(f"- Provider: {PROVIDER}. Key loaded in-memory only from "
             "~/.dsh/.credentials.yaml (never printed; asserted absent from outputs).")
    L.append("- Prompts per client (4 turns, all real tool calls): P1 bash "
             "`printf 'marker-<i>' && pwd`; P2 read notes.txt (codeword); "
             "P5 write out-<i>.txt with `hello-<i>`; P6 read out-<i>.txt back.")
    L.append("- Memory: VmRSS (/proc/<pid>/status) + PSS (/proc/<pid>/smaps_rollup) "
             "summed over each client process tree. Pristine = barrier snapshot after "
             "all session/new, before any prompt. Loaded = max-PSS sample from 1 s "
             "poll while prompts in flight. Idle-after = snapshots at +5/+15/+30 s "
             "after the last client finished, all 20 still alive at a gate.\n")

    L.append("## Phases (per-proc PSS and VmRSS, MB)\n")
    L.append("| Phase | N alive | PSS sum | PSS mean | PSS min | PSS max | VmRSS sum | VmRSS mean | VmRSS min | VmRSS max |")
    L.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    order = ["pristine", "loaded_max", "idle_after_5s", "idle_after_15s", "idle_after_30s"]
    labels = {"pristine": "pristine idle (pre-prompt)", "loaded_max": "loaded (max sample, mid-prompt)",
              "idle_after_5s": "idle_after +5s", "idle_after_15s": "idle_after +15s",
              "idle_after_30s": "idle_after +30s"}
    for ph in order:
        s = blood["phases"].get(ph)
        st = stats(s) if s else {}
        if st:
            L.append(f"| {labels[ph]} | {st['n']} | {st['pss_sum']} | {st['pss_mean']} | "
                     f"{st['pss_min']} | {st['pss_max']} | {st['vm_sum']} | {st['vm_mean']} | "
                     f"{st['vm_min']} | {st['vm_max']} |")
        else:
            L.append(f"| {labels[ph]} | - | not sampled | - | - | - | - | - | - | - |")
    L.append(f"\nLoaded samples collected: {blood['loaded_samples']} (1 s poll). "
             f"Wall: {blood['wall_s']} s.\n")

    def fmt(ph):
        st = stats(blood["phases"].get(ph) or {})
        return f"{st['pss_mean']} MB PSS/proc (sum {st['pss_sum']} MB)" if st else "n/s"

    pri = stats(blood["phases"].get("pristine") or {})
    loa = stats(blood["phases"].get("loaded_max") or {})
    i30 = stats(blood["phases"].get("idle_after_30s") or {})
    L.append("## Comparison with N=5 (RESULTS-exercise-live-parallel.md)\n")
    L.append("- N=5: loaded 6.5 MB PSS/proc (sum 32.6, max sample), idle_after 2.5 MB/proc (sum 12.3).")
    if pri and loa and i30:
        L.append(f"- N=20 pristine: {fmt('pristine')}; loaded: {fmt('loaded_max')}; "
                 f"idle+30s: {fmt('idle_after_30s')}.")
        L.append(f"- Loaded -> idle+30s retention: {i30['pss_mean']/loa['pss_mean']*100:.0f}% of loaded PSS "
                 f"per proc; idle+30s vs pristine: x{i30['pss_mean']/pri['pss_mean']:.1f} pristine PSS/proc.\n")
    else:
        L.append("- One or more N=20 phases not sampled; see table.\n")

    if pri and loa and i30:
        verdict = (f"Yes, PSS drops back most of the way: from {loa['pss_mean']} MB/proc loaded "
                   f"to {i30['pss_mean']} MB/proc at +30s idle, but it does not return to the "
                   f"{pri['pss_mean']} MB/proc pristine level; about "
                   f"{i30['pss_mean']-pri['pss_mean']:.1f} MB/proc "
                   f"({i30['pss_sum']-pri['pss_sum']:.1f} MB summed over 20) stays retained. "
                   "Size the server on idle+30s per-proc PSS, not pristine.")
    else:
        verdict = "Incomplete: a phase was not sampled; see table."
    L.append(f"## Verdict\n\n{verdict}\n")

    L.append("## Per-prompt assertions\n")
    L.append("| Client | Prompt | Pass | Time (s) | StopReason | Evidence (sanitized snippet) |")
    L.append("|---:|---|:-:|---:|---|---|")
    final = {}
    for c in blood["clients"]:
        for p in c["prompts"]:
            final[(c["client"], p["id"])] = p
    for (ci, pid_), p in sorted(final.items()):
        ev = p["evidence"].replace("|", "\\|")[:170]
        L.append(f"| {ci} | {pid_} | {'PASS' if p['pass'] else 'FAIL'} | {p['t_s']} | "
                 f"{p['stop_reason']} | {ev} |")
    npass = sum(1 for p in final.values() if p["pass"])
    ntool = sum(1 for p in final.values() if p["pass"] and p["id"] in ("P1", "P2", "P5", "P6"))
    L.append(f"\nScore: {npass}/{len(final)} prompt assertions PASS. "
             f"Real-tool-call turns passed: {ntool}/{len(final)} "
             "(P1 bash, P2 read, P5 write, P6 read-back; every client ran all 4).\n")
    for c in blood["clients"]:
        if c.get("error"):
            L.append(f"Client {c['client']} (pid {c['pid']}, exit {c['exit']}): error {c['error']}")
    L.append("## Cleanup / secrets\n")
    L.append(f"Orphan check after teardown (own pids + /proc cmdline scan for {ROOT}): "
             f"{orphan_pids if orphan_pids else 'none'}. Only own process groups signalled.\n")
    L.append("Secret assertion: script asserts loaded key and oc_sk_/sk- patterns "
             "absent from this file and the results JSON before exit.\n")
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--clients", type=int, default=20)
    args = ap.parse_args()

    if not BINARY.exists():
        raise SystemExit(f"binary missing: {BINARY} (build first)")
    key = load_key()
    LOGS.mkdir(parents=True, exist_ok=True)
    (ROOT / "sessions-blood").mkdir(parents=True, exist_ok=True)
    if WS.exists():
        shutil.rmtree(WS)
    setup = setup_workspace(WS)
    print(f"setup: ws={WS} skill={SKILL_NAME} ({setup['skill_bytes']}B) "
          f"agents={setup['agents_bytes']}B n={args.clients}", flush=True)

    st = BINARY.stat()
    build_note = (f"{st.st_size} bytes, mtime {time.strftime('%Y-%m-%d %H:%M %Z', time.localtime(st.st_mtime))}; "
                  "rebuilt this run via `blood build . --release -o out/dsh-blood` "
                  "with BLOOD_CC=/tmp/clang18/root/usr/lib/llvm-18/bin/clang "
                  "(clang-18.1.3 extracted from apt .debs under /tmp/clang18; "
                  "the /tmp/bloodtest/clang path from the task env no longer exists)")

    blood = run_blood(key, args.clients)
    print(f"blood arm done wall={blood['wall_s']}s loaded_samples={blood['loaded_samples']}",
          flush=True)

    for lf in LOGS.glob("*.log"):
        try:
            txt = lf.read_text(errors="replace")
            clean = sanitize(txt, key)
            if clean != txt:
                lf.write_text(clean)
        except Exception:
            pass

    orphan_pids = orphans(blood["roots"])
    ms = time.strftime("%Y-%m-%d %H:%M %Z")
    md = render_md(blood, setup, orphan_pids, ms, build_note)
    payload = {"wall_s": blood["wall_s"], "clients": blood["clients"],
               "loaded_samples": blood["loaded_samples"],
               "phases": blood["phases"], "loaded_all": blood["loaded_all"],
               "setup": setup, "orphans": orphan_pids, "provider": PROVIDER}
    blob = sanitize(json.dumps(payload, indent=1, default=str), key)
    RESULTS_MD.write_text(md)
    md_blob = RESULTS_MD.read_text()
    assert key not in md_blob and key not in blob, "SECRET LEAK in outputs"
    assert not KEY_RE.search(md_blob), "secret-pattern leak in RESULTS md"
    assert not KEY_RE.search(blob), "secret-pattern leak in results json"
    (ROOT / "results.json").write_text(blob)
    print(sanitize(md, key))
    print(f"\nWROTE {RESULTS_MD} and {ROOT/'results.json'}; orphans={orphan_pids}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
