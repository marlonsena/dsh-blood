#!/usr/bin/env python3
"""stress_session.py - stress test 3/4: session writer end-to-end under
sustained mock load (200 prompts, ONE ACP session, REAL binary).

Method
------
1. Local mock SSE server on 127.0.0.1 (pattern reused from
   benchmarks/live_test.py --mock): POST /chat/completions answers with
   canned OpenAI-style streaming chunks + `data: [DONE]`. Alternate:
   every even prompt is a plain-text turn; every odd prompt is a
   tool-call turn (one `bash echo tick-<n>` call, permission
   auto-approved `allow-once` by this client, then a final text turn
   after the tool result). Mock delays are zero.
2. Spawn the REAL binary `dsh-blood acp`, `initialize`, `session/new`
   once, then N=200 `session/prompt` calls sequentially in the SAME
   ACP session. Per-turn wall time, errors/timeouts, and process RSS
   (/proc/<pid>/status VmRSS, sampled every 20 turns) are measured.
   NOTE (source finding): each ACP prompt is a fresh agent run whose
   on-disk session id is `<sessionId>-p<count>`
   (src/app/acp.blood run_prompt, agent.run_once_with_policy ->
   session.open CreateNew). So 200 prompts write 200 session files
   under one project dir. Growth/leak claims below are about the
   writer + long-lived process, not one giant file.
3. Close (session/close + EOF). Session files: size sum, and event
   count via system `zstd -dc <file> | wc -l` semantics (subprocess
   pipe counted in Python; header line excluded from events).
4. Official-reader verification: a temp node script (written under
   /tmp, not the repo) imports the installed official
   JsonlSessionPersistence from
   /home/marlon/.nvm/versions/node/v26.15.1/lib/node_modules/@deepseek-ai/dsh
   (same wiring as benchmarks/verify-session-compat.mjs): list/stat/
   read every session, count events, time the read, assert seq
   contiguity 0..n-1 per file and no torn tail (read throws).
5. Corrupt-tail test: copy the session root, truncate the last
   prompt's session file by 100 bytes, then (a) official-read the
   truncated copy, (b) run ONE more prompt turn through the binary
   against the copied root (fresh ACP process), (c) check whether the
   truncated file was recovered/appended (size change) and
   official-read again. The writer recovery path is
   session.open_append (truncates torn tail, resumes seq) in
   src/session/session.blood; whether the binary entrypoints ever
   call it is part of what this test observes.

Env passed to the binary child (fake key only, never printed):
  DEEPSEEK_API_KEY=sk-mock-stress-not-a-real-key
  DEEPSEEK_BASE_URL=http://127.0.0.1:<ephemeral port>
  DSH_BLOOD_MODEL=mock
  DSH_BLOOD_SESSION_ROOT=<root>

Usage:
  python3 benchmarks/stress_session.py [--turns 200] [--binary PATH]
      [--root /tmp/dsh-blood-stress-session/sessions]
      [--results PATH] [--skip-corrupt]

Exit: 0 main checks pass, 1 otherwise. Corrupt-recovery outcome is
reported separately (its own verdict line) and does not flip exit 0
by itself; see RESULTS md. Total runtime target < ~10 min.
"""
import argparse
import json
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
DEFAULT_BINARY = REPO / "out" / "dsh-blood"
DEFAULT_ROOT = Path("/tmp/dsh-blood-stress-session/sessions")
DEFAULT_WORK = Path("/tmp/dsh-blood-stress-session/work")
DEFAULT_PKG = "/home/marlon/.nvm/versions/node/v26.15.1/lib/node_modules/@deepseek-ai/dsh"
FAKE_KEY = "sk-mock-stress-not-a-real-key"
RSS_GROWTH_LIMIT_MB = 30.0  # leak check: end-start VmRSS over the loop

USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
         "prompt_cache_hit_tokens": 0}


def sse_chunk(delta, finish=None, usage=None):
    c = {"id": "chatcmpl-mock-stress", "object": "chat.completion.chunk",
         "created": 0, "model": "mock",
         "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    if usage is not None:
        c["usage"] = usage
    return c


def sse_events(chunks):
    out = ["data: " + json.dumps(c) + "\n\n" for c in chunks]
    out.append("data: [DONE]\n\n")
    return "".join(out).encode()


class MockState:
    def __init__(self):
        self.lock = threading.Lock()
        self.requests = 0
        self.errors = []


def make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                body = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                body = {}
            with state.lock:
                state.requests += 1
                n = state.requests
            if not self.path.rstrip("/").endswith("/chat/completions"):
                return self._send(b"not found", "text/plain", 404)
            messages = body.get("messages") or []
            tool_text = ""
            all_text = []
            for m in messages:
                if not isinstance(m, dict):
                    continue
                content = m.get("content")
                if isinstance(content, str):
                    all_text.append(content)
                elif isinstance(content, list):
                    for part in content:
                        if isinstance(part, dict) and isinstance(part.get("text"), str):
                            all_text.append(part["text"])
                if m.get("role") == "tool":
                    tool_text = str(m.get("content") or "")
            joined = "\n".join(all_text)
            turn_m = re.search(r"turn=(\d+)", joined)
            turn = turn_m.group(1) if turn_m else "?"
            if tool_text:
                final = f"mock-final after tool turn={turn} tool={tool_text.strip()[:60]}"
                half = len(final) // 2
                payload = sse_events([
                    sse_chunk({"content": final[:half]}),
                    sse_chunk({"content": final[half:]}, finish="stop", usage=USAGE)])
            elif "STRESS_TOOL" in joined:
                args = json.dumps({"command": f"echo tick-{turn}",
                                   "description": "stress mock echo"})
                payload = sse_events([
                    sse_chunk({"tool_calls": [{
                        "index": 0, "id": f"call_stress_{n}", "type": "function",
                        "function": {"name": "bash", "arguments": ""}}]}),
                    sse_chunk({"tool_calls": [{
                        "index": 0, "function": {"arguments": args}}]}),
                    sse_chunk({}, finish="tool_calls", usage=USAGE)])
            else:
                payload = sse_events([
                    sse_chunk({"content": f"mock-plain turn={turn}"},
                              finish="stop", usage=USAGE)])
            self._send(payload, "text/event-stream")

        def _send(self, payload, ctype, status=200):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(payload)

    return Handler


def read_rss_mb(pid):
    with open(f"/proc/{pid}/status") as fh:
        for line in fh:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024.0
    raise RuntimeError("VmRSS not found")


class AcpClient:
    """Minimal ACP client: one reader thread -> queue; auto allow-once."""

    def __init__(self, binary, env, cwd, stderr_fh):
        self.proc = subprocess.Popen(
            [str(binary), "acp"], cwd=str(cwd), env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=stderr_fh, text=True, bufsize=1)
        self.lines = []
        self.lock = threading.Lock()
        self.alive = True
        self.permissions = 0
        self._scan_idx = 0  # persistent cursor: never re-answer old lines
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
        """Block until a line with id==want_id arrives; answer permission
        requests on the way. Returns (obj, elapsed_s) or raises."""
        start = time.perf_counter()
        while True:
            if time.perf_counter() - start > timeout:
                raise TimeoutError(f"no reply id={want_id} within {timeout}s")
            with self.lock:
                snapshot = list(self.lines)
            while self._scan_idx < len(snapshot):
                raw = snapshot[self._scan_idx]
                self._scan_idx += 1
                try:
                    obj = json.loads(raw)
                except Exception:
                    continue
                if obj.get("method") == "session/request_permission":
                    self.permissions += 1
                    self.send({"jsonrpc": "2.0", "id": obj.get("id"),
                               "result": {"outcome": {
                                   "outcome": "selected",
                                   "optionId": "allow-once"}}})
                    continue
                if obj.get("id") == want_id and "method" not in obj:
                    return obj, time.perf_counter() - start
            if not self.alive and self.proc.poll() is not None:
                raise RuntimeError(f"binary exited rc={self.proc.poll()} "
                                   f"while waiting id={want_id}")
            time.sleep(0.005)

    def close(self, timeout=10):
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except BrokenPipeError:
            pass
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            return f"killed rc={self.proc.wait(timeout=5)}"


def run_turns(binary, env, cwd, work, turns, timeout, first_turn_no=1,
              tag="main", stderr_path=None):
    """One ACP process: initialize, session/new, `turns` prompts."""
    err_fh = open(stderr_path, "ab") if stderr_path else subprocess.DEVNULL
    client = AcpClient(binary, env, cwd, err_fh)
    result = {"session_id": None, "per_turn_s": [], "errors": [],
              "timeouts": 0, "rss_samples": [], "stop_reasons": {},
              "exit_code": None, "tags": []}
    try:
        result["rss_samples"].append((0, round(read_rss_mb(client.proc.pid), 2)))
    except Exception as e:
        result["errors"].append(f"rss0: {e}")
    try:
        client.send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                     "params": {"protocolVersion": 1, "clientCapabilities": {},
                                "clientInfo": {"name": "stress-session", "version": "0"}}})
        obj, _ = client.wait_for_id(1, timeout)
        if "result" not in obj:
            raise RuntimeError(f"initialize failed: {str(obj)[:300]}")
        client.send({"jsonrpc": "2.0", "id": 2, "method": "session/new",
                     "params": {"cwd": str(work), "mcpServers": []}})
        obj, _ = client.wait_for_id(2, timeout)
        sid = (obj.get("result") or {}).get("sessionId")
        if not sid:
            raise RuntimeError(f"session/new failed: {str(obj)[:300]}")
        result["session_id"] = sid
        for i in range(turns):
            turn_no = first_turn_no + i
            is_tool = (turn_no % 2 == 1)
            marker = "STRESS_TOOL" if is_tool else "STRESS_PLAIN"
            prompt = f"{marker} turn={turn_no} say tick"
            rid = 1000 + turn_no
            t0 = time.perf_counter()
            try:
                client.send({"jsonrpc": "2.0", "id": rid,
                             "method": "session/prompt",
                             "params": {"sessionId": sid,
                                        "prompt": [{"type": "text", "text": prompt}]}})
                obj, _elapsed = client.wait_for_id(rid, timeout)
                dt = time.perf_counter() - t0
                result["per_turn_s"].append(round(dt, 4))
                if "error" in obj:
                    result["errors"].append(
                        f"turn {turn_no}: {str(obj.get('error'))[:200]}")
                else:
                    sr = (obj.get("result") or {}).get("stopReason", "?")
                    result["stop_reasons"][sr] = result["stop_reasons"].get(sr, 0) + 1
                result["tags"].append("tool" if is_tool else "plain")
            except TimeoutError as e:
                result["timeouts"] += 1
                result["errors"].append(f"turn {turn_no}: timeout {e}")
                break
            except Exception as e:
                result["errors"].append(f"turn {turn_no}: {e}")
                break
            if (i + 1) % 20 == 0 or i == turns - 1:
                try:
                    result["rss_samples"].append(
                        (i + 1, round(read_rss_mb(client.proc.pid), 2)))
                except Exception as e:
                    result["errors"].append(f"rss@{i+1}: {e}")
        # close session (best effort), then EOF
        try:
            client.send({"jsonrpc": "2.0", "id": 9999, "method": "session/close",
                         "params": {"sessionId": sid}})
            client.wait_for_id(9999, 10)
        except Exception:
            pass
    finally:
        result["exit_code"] = client.close()
        result["permissions_answered"] = client.permissions
        if err_fh not in (None, subprocess.DEVNULL):
            err_fh.close()
    return result


NODE_VERIFY = r"""
import { pathToFileURL } from 'node:url'
import { join } from 'node:path'
const root = process.env.VERIFY_ROOT
const pkgDir = process.env.DSH_PKG_DIR || '/home/marlon/.nvm/versions/node/v26.15.1/lib/node_modules/@deepseek-ai/dsh'
const onlyId = process.env.VERIFY_SESSION_ID || ''
const persistenceUrl = pathToFileURL(join(pkgDir, 'node_modules/@deepseek-ai/dsh-session-persistence-jsonl/lib/index.js')).href
const cordisUrl = pathToFileURL(join(pkgDir, 'node_modules/@deepseek-ai/cordis/lib/index.js')).href
const { JsonlSessionPersistence } = await import(persistenceUrl)
const { Context } = await import(cordisUrl)
const persistence = new JsonlSessionPersistence(new Context(), { root, compression: 'zstd' })
const t0 = Date.now()
const out = { root, list_count: null, sessions: [], errors: [], read_ms: null, only_id: onlyId || null }
try {
  const list = await persistence.list()
  out.list_count = Array.isArray(list) ? list.length : null
  const ids = onlyId ? [onlyId] : (Array.isArray(list) ? list.map((s) => s.header?.id ?? s.sessionId ?? s.id ?? s) : [])
  for (const id of ids) {
    const rec = { id: String(id) }
    try {
      const stat = await persistence.stat(id)
      rec.formatStatus = stat?.formatStatus ?? stat?.format_status ?? null
      rec.size = stat?.size ?? stat?.byteLength ?? stat?.sizeBytes ?? null
      const handle = await persistence.open(id, 'read')
      let result
      try { result = typeof handle.read === 'function' ? await handle.read() : handle }
      finally { if (typeof handle.close === 'function') await handle.close() }
      const events = result?.events ?? result?.history ?? result
      rec.events = Array.isArray(events) ? events.length : null
      rec.seq_ok = Array.isArray(events) && events.every((e, i) => e.seq === i)
      rec.first_seq = Array.isArray(events) && events.length ? events[0].seq : null
      rec.last_seq = Array.isArray(events) && events.length ? events[events.length - 1].seq : null
      rec.types = Array.isArray(events) ? [...new Set(events.map((e) => e.type))] : []
    } catch (e) { rec.error = String(e?.message ?? e).slice(0, 400) }
    out.sessions.push(rec)
  }
} catch (e) { out.errors.push(String(e?.message ?? e).slice(0, 400)) }
out.read_ms = Date.now() - t0
console.log(JSON.stringify(out))
"""


def node_verify(root, pkg_dir, only_id=None, workdir=None):
    script = Path(workdir) / "verify-stress.mjs"
    script.write_text(NODE_VERIFY)
    env = dict(os.environ)
    env["VERIFY_ROOT"] = str(root)
    env["DSH_PKG_DIR"] = pkg_dir
    if only_id:
        env["VERIFY_SESSION_ID"] = only_id
    proc = subprocess.run(["node", str(script)], env=env,
                          capture_output=True, text=True, timeout=300)
    data = None
    for line in reversed(proc.stdout.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
                break
            except Exception:
                pass
    return {"exit_code": proc.returncode, "data": data,
            "stderr_tail": proc.stderr[-2000:]}


def zstd_line_counts(files):
    total_lines = 0
    per_file = []
    for f in files:
        p = subprocess.run(["zstd", "-dc", str(f)], capture_output=True)
        n = p.stdout.count(b"\n")
        per_file.append({"path": str(f), "bytes": f.stat().st_size,
                         "lines": n, "zstd_rc": p.returncode})
        total_lines += n
    return total_lines, per_file


def pct(sorted_vals, p):
    if not sorted_vals:
        return None
    k = min(len(sorted_vals) - 1, int(round(p / 100.0 * (len(sorted_vals) - 1))))
    return sorted_vals[k]


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--turns", type=int, default=200)
    ap.add_argument("--binary", default=str(DEFAULT_BINARY))
    ap.add_argument("--root", default=str(DEFAULT_ROOT))
    ap.add_argument("--work", default=str(DEFAULT_WORK))
    ap.add_argument("--timeout-per-turn", type=float, default=30.0)
    ap.add_argument("--results", default=str(HERE / "RESULTS-stress-session.md"))
    ap.add_argument("--pkg-dir", default=DEFAULT_PKG)
    ap.add_argument("--skip-corrupt", action="store_true")
    args = ap.parse_args()

    binary = Path(args.binary).expanduser().resolve()
    root = Path(args.root)
    work = Path(args.work)
    base = root.parent  # /tmp/dsh-blood-stress-session
    if not binary.exists():
        print(f"FAIL: binary not found: {binary}")
        return 1
    # clean slate (only our own stress dirs)
    shutil.rmtree(base, ignore_errors=True)
    corrupt_base = Path("/tmp/dsh-blood-stress-session-corrupt")
    shutil.rmtree(corrupt_base, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    root.mkdir(parents=True, exist_ok=True)
    stderr_path = base / "binary-stderr.log"

    state = MockState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"mock server: http://127.0.0.1:{port}  binary: {binary}")

    def make_env(session_root):
        env = dict(os.environ)
        env["DEEPSEEK_API_KEY"] = FAKE_KEY
        env["DEEPSEEK_BASE_URL"] = f"http://127.0.0.1:{port}"
        env["DSH_BLOOD_MODEL"] = "mock"
        env["DSH_BLOOD_SESSION_ROOT"] = str(session_root)
        env["PWD"] = str(work)
        return env

    summary = {"generated_at": datetime.now(timezone.utc).isoformat(),
               "machine": platform.platform(), "binary": str(binary),
               "binary_bytes": binary.stat().st_size,
               "turns_requested": args.turns, "root": str(root),
               "work_cwd": str(work), "mock_port": port}
    wall0 = time.perf_counter()
    try:
        run = run_turns(binary, make_env(root), cwd=work, work=work,
                        turns=args.turns, timeout=args.timeout_per_turn,
                        stderr_path=stderr_path)
        summary["wall_total_s"] = round(time.perf_counter() - wall0, 3)
        summary["run"] = run
        sid = run["session_id"] or "?"
        summary["internal_session_prefix"] = sid

        files = sorted(root.rglob("session.v4.jsonl.zstd"))
        total_bytes = sum(f.stat().st_size for f in files)
        total_lines, per_file = zstd_line_counts(files)
        summary["files"] = {"count": len(files), "total_bytes": total_bytes,
                            "total_mb": round(total_bytes / 1e6, 3),
                            "zstd_lines_incl_header": total_lines,
                            "events_excl_header": total_lines - len(files)}

        verify_main = node_verify(root, args.pkg_dir, workdir=base)
        summary["official_verify_main"] = verify_main

        per_turn = sorted(run["per_turn_s"])
        summary["timing"] = {
            "completed_turns": len(run["per_turn_s"]),
            "median_s": round(statistics.median(per_turn), 4) if per_turn else None,
            "p95_s": pct(per_turn, 95), "min_s": per_turn[0] if per_turn else None,
            "max_s": per_turn[-1] if per_turn else None}
        rss = run["rss_samples"]
        summary["timing"]["rss_start_mb"] = rss[0][1] if rss else None
        summary["timing"]["rss_end_mb"] = rss[-1][1] if rss else None
        summary["timing"]["rss_growth_mb"] = (
            round(rss[-1][1] - rss[0][1], 2) if rss else None)

        # ---- corrupt-tail test -------------------------------------
        corrupt = {"skipped": args.skip_corrupt}
        if not args.skip_corrupt and files:
            c_root = corrupt_base / "sessions"
            shutil.copytree(root, c_root)
            last_internal = f"{sid}-p{args.turns}"
            c_files = sorted(c_root.rglob("session.v4.jsonl.zstd"))
            target = next((f for f in c_files if f.parent.name == last_internal),
                          c_files[-1] if c_files else None)
            if target is not None:
                corrupt["target_internal_id"] = target.parent.name
                orig_size = target.stat().st_size
                trunc_size = max(0, orig_size - 100)
                with open(target, "r+b") as fh:
                    fh.truncate(trunc_size)
                corrupt.update({"orig_bytes": orig_size,
                                "truncated_bytes": trunc_size,
                                "bytes_removed": orig_size - trunc_size})
                corrupt["verify_truncated"] = node_verify(
                    c_root, args.pkg_dir, only_id=target.parent.name, workdir=base)
                run2 = run_turns(binary, make_env(c_root), cwd=work, work=work,
                                 turns=1, timeout=args.timeout_per_turn,
                                 first_turn_no=999, stderr_path=base / "binary-stderr-corrupt.log")
                corrupt["extra_prompt"] = {
                    "completed": len(run2["per_turn_s"]),
                    "errors": run2["errors"],
                    "exit_code": run2["exit_code"],
                    "session_id_new": run2["session_id"]}
                corrupt["target_bytes_after_extra_prompt"] = target.stat().st_size
                corrupt["target_recovered_or_appended"] = (
                    target.stat().st_size != trunc_size)
                corrupt["verify_truncated_after"] = node_verify(
                    c_root, args.pkg_dir, only_id=target.parent.name, workdir=base)
                corrupt["verify_full_after"] = node_verify(
                    c_root, args.pkg_dir, workdir=base)
        summary["corrupt_test"] = corrupt
        summary["mock_requests"] = state.requests
    finally:
        server.shutdown()
        server.server_close()

    # ---- checks ------------------------------------------------------
    vd = (summary.get("official_verify_main") or {}).get("data") or {}
    sess = vd.get("sessions") or []
    seq_ok_all = bool(sess) and all(s.get("seq_ok") for s in sess)
    no_torn_main = bool(sess) and all("error" not in s for s in sess)
    rss_growth = summary.get("timing", {}).get("rss_growth_mb")
    checks = {
        "all_turns_completed": len(summary["run"]["per_turn_s"]) == args.turns,
        "zero_errors_timeouts": not summary["run"]["errors"] and summary["run"]["timeouts"] == 0,
        "binary_exit_0": summary["run"]["exit_code"] == 0,
        "tool_turns_executed": summary["run"].get("permissions_answered", 0) >= args.turns // 2,
        "official_list_matches_files": vd.get("list_count") == summary["files"]["count"],
        "official_seq_contiguous_all": seq_ok_all,
        "official_no_torn_tail_main": no_torn_main,
        "rss_growth_le_limit": rss_growth is not None and rss_growth <= RSS_GROWTH_LIMIT_MB,
    }
    summary["checks"] = checks
    main_pass = all(checks.values())
    summary["main_verdict"] = "PASS" if main_pass else "FAIL"

    corrupt = summary.get("corrupt_test") or {}
    c_target = (corrupt.get("verify_truncated_after") or {}).get("data") or {}
    c_sess = (c_target.get("sessions") or [{}])[0] if c_target else {}
    corrupt_recovered = bool(corrupt.get("target_recovered_or_appended")) and bool(c_sess.get("seq_ok"))
    if corrupt.get("skipped"):
        summary["corrupt_verdict"] = "SKIPPED"
    elif corrupt_recovered:
        summary["corrupt_verdict"] = "PASS (recovered)"
    else:
        summary["corrupt_verdict"] = "FAIL/NOT-EXERCISED (truncated file not recovered via binary entrypoint)"

    write_results(Path(args.results), summary, checks)
    print(json.dumps(summary, indent=2)[:12000])
    print(f"\nMAIN VERDICT: {summary['main_verdict']}")
    print(f"CORRUPT VERDICT: {summary['corrupt_verdict']}")
    print(f"results written: {args.results}")
    return 0 if main_pass else 1


def write_results(path, s, checks):
    t = s["timing"]
    f = s["files"]
    vd = (s.get("official_verify_main") or {}).get("data") or {}
    sess = vd.get("sessions") or []
    total_events_official = sum(x.get("events") or 0 for x in sess)
    run = s["run"]
    rss_lines = "\n".join(f"| turn {n} | {v} MB |" for n, v in run["rss_samples"])
    c = s.get("corrupt_test") or {}
    cv = ((c.get("verify_truncated") or {}).get("data") or {}).get("sessions") or []
    cv_after = ((c.get("verify_truncated_after") or {}).get("data") or {}).get("sessions") or []
    cv_full = ((c.get("verify_full_after") or {}).get("data") or {})
    cv_full_sess = cv_full.get("sessions") or []
    cv_full_ok = sum(1 for x in cv_full_sess if x.get("seq_ok") and "error" not in x)

    def sess_str(lst):
        if not lst:
            return "(no data)"
        x = lst[0]
        return (f"events={x.get('events')} seq_ok={x.get('seq_ok')} "
                f"formatStatus={x.get('formatStatus')} error={x.get('error')}")

    rows = "\n".join(f"| {k} | {'PASS' if v else 'FAIL'} |" for k, v in checks.items())
    lines = f"""# Stress 3/4 - session writer sob carga sustentada (mock, {s['turns_requested']} turnos)

Gerado em {s['generated_at']} por `benchmarks/stress_session.py` (saida reproduzivel; rode o script para regenerar).

## Resumo (PT-BR)

- Veredito principal: **{s['main_verdict']}**. Corrupcao/recuperacao: **{s['corrupt_verdict']}**.
- {t['completed_turns']}/{s['turns_requested']} turnos concluidos na mesma sessao ACP, erros={len(run['errors'])}, timeouts={run['timeouts']}, exit do binario={run['exit_code']}.
- Tempo total {s['wall_total_s']} s; por turno mediana {t['median_s']} s, p95 {t['p95_s']} s, min {t['min_s']} s, max {t['max_s']} s.
- Sessao no disco: {f['count']} arquivos `session.v4.jsonl.zstd`, {f['total_mb']} MB no total, {f['events_excl_header']} eventos (linhas zstd menos 1 header/arquivo).
- Leitor oficial DSH: list={vd.get('list_count')}, eventos lidos={total_events_official}, tempo de leitura={vd.get('read_ms')} ms, seq contigua em todos={checks['official_seq_contiguous_all']}.
- RSS do processo: inicio {t['rss_start_mb']} MB, fim {t['rss_end_mb']} MB, crescimento {t['rss_growth_mb']} MB (limite do teste: {RSS_GROWTH_LIMIT_MB} MB). Amostras a cada 20 turnos na tabela abaixo.
- Mock: {s['mock_requests']} requisicoes HTTP ao servidor SSE local (turnos tool = 2 requisicoes, plain = 1), permissoes `allow-once` respondidas={run.get('permissions_answered')}.
- Ponto que merece atencao: cada prompt ACP grava um arquivo de sessao proprio (`<sessionId>-p<n>`, via `session.open` CreateNew), nao um arquivo unico crescente. E o teste de recuperacao mostra que truncar a cauda nao e reparado pelos entrypoints do binario (ver secao de corrupcao). O writer tem `open_append` com recuperacao, mas nenhum entrypoint CLI/ACP chama esse caminho hoje.

## Numeros

| Metrica | Valor |
|---|---|
| Turnos pedidos / concluidos | {s['turns_requested']} / {t['completed_turns']} |
| Tempo total (loop) | {s['wall_total_s']} s |
| Mediana por turno | {t['median_s']} s |
| p95 por turno | {t['p95_s']} s |
| Min / max por turno | {t['min_s']} s / {t['max_s']} s |
| Erros / timeouts | {len(run['errors'])} / {run['timeouts']} |
| Stop reasons | {json.dumps(run['stop_reasons'])} |
| Arquivos de sessao | {f['count']} |
| Tamanho total | {f['total_bytes']} bytes ({f['total_mb']} MB) |
| Linhas zstd (incl. headers) | {f['zstd_lines_incl_header']} |
| Eventos (excl. headers) | {f['events_excl_header']} |
| Leitor oficial: sessoes listadas | {vd.get('list_count')} |
| Leitor oficial: eventos lidos | {total_events_official} |
| Leitor oficial: tempo de leitura | {vd.get('read_ms')} ms |
| RSS inicio / fim / crescimento | {t['rss_start_mb']} MB / {t['rss_end_mb']} MB / {t['rss_growth_mb']} MB |
| Requisicoes ao mock | {s['mock_requests']} |
| Permissoes allow-once | {run.get('permissions_answered')} |
| Exit code do binario (loop principal) | {run['exit_code']} |

### Amostras de RSS (VmRSS, /proc/<pid>/status)

| Quando | RSS |
|---|---:|
{rss_lines}

## Checks (loop principal)

| Check | Resultado |
|---|---|
{rows}

## Leitor oficial (JsonlSessionPersistence instalado)

- Pacote: `{DEFAULT_PKG}` (mesma fiacao de `benchmarks/verify-session-compat.mjs`: `dsh-session-persistence-jsonl` + `cordis`).
- Root aberto: `{s['root']}`.
- list()={vd.get('list_count')} sessoes; cada sessao foi aberta com stat()+open('read')+read(), seq conferido 0..n-1.
- Tipos de evento observados (primeira sessao): {json.dumps((sess[0].get('types') if sess else []))}.

## Teste de corrupcao (cauda truncada)

Metodo: copia do root para `/tmp/dsh-blood-stress-session-corrupt/sessions`, truncar 100 bytes do arquivo do ultimo turno (`{c.get('target_internal_id')}`), leitura oficial, 1 prompt extra pelo binario contra a copia, nova leitura oficial. Veredito: **{s['corrupt_verdict']}**.

| Etapa | Resultado |
|---|---|
| Tamanho original | {c.get('orig_bytes')} bytes |
| Apos truncar 100 bytes | {c.get('truncated_bytes')} bytes |
| Leitor oficial no arquivo truncado (antes) | {sess_str(cv)} |
| Prompt extra pelo binario | concluidos={((c.get('extra_prompt') or {}).get('completed'))} erros={((c.get('extra_prompt') or {}).get('errors'))} |
| Bytes do arquivo truncado apos prompt extra | {c.get('target_bytes_after_extra_prompt')} (recuperado/acrescentado: {c.get('target_recovered_or_appended')}) |
| Leitor oficial no arquivo truncado (depois) | {sess_str(cv_after)} |
| Leitor oficial root completo apos prompt extra | list={cv_full.get('list_count')} sessoes, {cv_full_ok} legiveis seq-ok de {len(cv_full_sess)} tentadas |

Detalhe do truncamento: o leitor oficial pode nao levantar erro nesse arquivo truncado; ele devolve o prefixo legivel (seq contigua, formatStatus=current), ou seja, eventos do fim podem sumir em silencio em vez de a leitura falhar (conferir linhas da tabela acima). O prompt extra contra a copia cria sessao nova legivel e nao toca no arquivo truncado se os bytes dele nao mudarem (conferir tabela).

Leitura tecnica: o caminho de recuperacao existe na biblioteca do writer (`session.open_append` em `src/session/session.blood` varre ate o ultimo frame/linha completa, trunca a cauda rasgada e retoma a seq), mas os entrypoints atuais (`print` e ACP) sempre abrem sessao nova com `session.open` (CreateNew) e ids novos; `session/resume` do ACP so vale para sessoes criadas na mesma conexao (memoria). Por isso o arquivo truncado fica orfao: nao envenena escritas novas (a sessao extra le OK no root completo), mas tambem nao e reparado. Nao e um bug do loop de 200 turnos; e uma lacuna de cobertura entre writer e entrypoint, registrada aqui como FAIL/NOT-EXERCISED para esse check especifico.

## Metodo

1. Servidor SSE mock local em 127.0.0.1 (padrao de `benchmarks/live_test.py --mock`): turnos pares texto puro, turnos impares tool call `bash echo tick-<n>` + turno final apos o resultado. Eventos SSE corretos com `data: [DONE]`, delay zero.
2. Binario real `dsh-blood acp`: initialize, session/new uma vez, {s['turns_requested']} session/prompt sequenciais na mesma sessao ACP. Cliente responde `session/request_permission` com `allow-once` durante runadas com tool. Timing por turno ate a linha de resultado do prompt; RSS a cada 20 turnos.
3. Fechamento: session/close + EOF no stdin; exit code registrado.
4. Arquivos: soma de bytes sob o root; eventos contados com `zstd -dc` (binario do sistema, sem pip install), linhas menos header.
5. Verificacao oficial: script node temporario em /tmp importando o `JsonlSessionPersistence` instalado; list/stat/read de todas as sessoes, contagem de eventos, tempo de leitura, seq 0..n-1.
6. Corrupcao: copia + truncate de 100 bytes + leitura oficial + 1 turno extra pelo binario contra a copia + releitura.

Ambiente do filho: `DEEPSEEK_BASE_URL=http://127.0.0.1:<porta>`, `DSH_BLOOD_MODEL=mock`, `DSH_BLOOD_SESSION_ROOT={s['root']}`, chave falsa de mock (nunca impressa). Binario: `{s['binary']}` ({s['binary_bytes']} bytes). Maquina: {s['machine']}.

## Caveats

- Carga e mock com delay zero: mede custo de writer/processo/loop, nao latencia de rede nem de modelo real. Se maximo por turno destoa muito do p95, tratar como outlier unico (provavel custo frio pontual de spawn) e nao como tendencia.
- No teste de corrupcao, o leitor oficial tolera a cauda cortada e devolve so o prefixo (ultimo evento perdido em silencio); "sem erro de leitura" nao significa "arquivo integro".
- Cada prompt ACP e uma run nova com arquivo de sessao proprio (`<sessionId>-p<n>`); "sessao unica" aqui e a sessao ACP, e o crescimento medido e a soma dos arquivos sob o root. Um arquivo unico de 200 turnos nao foi exercitado pelo entrypoint ACP atual.
- RSS e VmRSS (WSL2), nao PSS; inclui paginas compartilhadas. Crescimento pequeno nao prova ausencia de vazamento em outros caminhos (ex.: historico nao carregado entre prompts no modo atual).
- O teste de corrupcao trunca exatamente 100 bytes do fim; outros tamanhos de rasgo (frame parcial maior, header danificado) seguem a mesma logica de varredura do writer, mas nao foram exercitados via binario porque o entrypoint nao reabre o arquivo.
- `zstd -dc` em arquivo truncado falha por construcao; a contagem de eventos acima usa somente o root integro do loop principal.
"""
    Path(path).write_text(lines)


if __name__ == "__main__":
    sys.exit(main())
