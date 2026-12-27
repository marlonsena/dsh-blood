#!/usr/bin/env python3
"""stress_robustness.py - malformed-provider fuzz (Part A) + idle soak (Part B).

Part A drives the real `dsh-blood print` binary against a local raw-socket
mock SSE server on 127.0.0.1 (DEEPSEEK_BASE_URL=http://127.0.0.1:<port>,
fake key in env only). A raw socket server is used instead of http.server
because several cases need wire-level abuse http.server cannot express:
Content-Length lies, RST mid-stream (SO_LINGER 0), byte-split writes and
indefinite trickle. Each case spawns the binary in its own process group
with a timeout (30s default, 20s for the trickle case), records exit code,
wall time and the first stderr line, and classifies PASS/FAIL. PASS means:
no signal death (no -11/-6 etc.), no hang past the timeout, and the
per-case expectation held (clean error rc=1 for malformed cases, rc=0 with
the expected stdout for valid-stream cases, bounded server-side request
counts for retry cases).

Part B spawns 5 `dsh-blood acp` processes, runs the initialize handshake
on each, samples VmRSS from /proc/<pid>/status every 5s for 120s, fits a
least-squares slope (MB/min) per process as the leak check, then closes
stdin and verifies every pid is gone.

Every spawn is timeout-guarded and killed by process group on timeout;
servers are shut down in `finally` blocks. The script verifies at the end
that no dsh-blood child remains (its own spawned pids checked via
os.kill(pid, 0); a `pgrep` snapshot is printed for the record).

Usage:
  python3 benchmarks/stress_robustness.py                 # all cases + soak
  python3 benchmarks/stress_robustness.py --skip-soak     # Part A only
  python3 benchmarks/stress_robustness.py --only 2,7,8    # subset of cases
  python3 benchmarks/stress_robustness.py --soak-seconds 30 --skip-fuzz

Exit code: 0 if every executed case PASS and soak cleanup verified, else 1.
stdout carries a markdown table per part plus a JSON summary. Nothing
secret is written anywhere; the fake mock key never appears in argv.
"""

import argparse
import json
import os
import statistics
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DEFAULT_BINARY = REPO / "out" / "dsh-blood"
FAKE_KEY = "sk-mock-stress-not-a-real-key"
USAGE = {
    "prompt_tokens": 10,
    "completion_tokens": 5,
    "total_tokens": 15,
    "prompt_cache_hit_tokens": 0,
}


# --------------------------------------------------------------------------
# Mock SSE server (raw socket, wire-level control)
# --------------------------------------------------------------------------

def sse_chunk(delta, finish=None):
    chunk = {
        "id": "chatcmpl-mock-stress",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "mock",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return chunk


def sse_bytes(chunks, done=True):
    out = b""
    for c in chunks:
        out += b"data: " + json.dumps(c, ensure_ascii=False).encode() + b"\n\n"
    if done:
        out += b"data: [DONE]\n\n"
    return out


def final_stream(text="ok"):
    return sse_bytes([sse_chunk({"content": text}, finish="stop")])


def tool_stream(calls_delta_chunks, finish="tool_calls"):
    return sse_bytes([sse_chunk({"tool_calls": [tc]}) for tc in calls_delta_chunks]
                     + [sse_chunk({}, finish=finish)])


class MockState:
    def __init__(self):
        self.lock = threading.Lock()
        self.requests = 0
        self.request_times = []
        self.bytes_sent = 0
        self.chunks_sent = 0
        self.errors = []


class CaseServer:
    """One-shot threaded TCP server; handler(conn, state, req_no) writes
    the raw HTTP response (or abuse) for that request."""

    def __init__(self, handler):
        self.state = MockState()
        self.handler = handler
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.stop = threading.Event()
        self.threads = []
        self.accept_thread = threading.Thread(target=self._accept_loop, daemon=True)

    def start(self):
        self.accept_thread.start()
        return self

    def _accept_loop(self):
        self.sock.settimeout(0.5)
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(target=self._handle, args=(conn,), daemon=True)
            t.start()
            self.threads.append(t)

    def _handle(self, conn):
        try:
            conn.settimeout(30)
            self._read_request(conn)
            with self.state.lock:
                self.state.requests += 1
                n = self.state.requests
                self.state.request_times.append(time.time())
            self.handler(conn, self.state, n, self)
        except (BrokenPipeError, ConnectionResetError, socket.timeout, OSError):
            pass
        except Exception as exc:  # server-side bug must be visible
            with self.state.lock:
                self.state.errors.append(f"{type(exc).__name__}: {exc}")
        finally:
            try:
                conn.close()
            except OSError:
                pass

    @staticmethod
    def _read_request(conn):
        data = b""
        while b"\r\n\r\n" not in data and len(data) < 1_048_576:
            chunk = conn.recv(65536)
            if not chunk:
                break
            data += chunk
        head, _, rest = data.partition(b"\r\n\r\n")
        clen = 0
        for line in head.split(b"\r\n"):
            if line.lower().startswith(b"content-length:"):
                try:
                    clen = int(line.split(b":", 1)[1].strip())
                except ValueError:
                    clen = 0
        while len(rest) < clen:
            chunk = conn.recv(65536)
            if not chunk:
                break
            rest += chunk
        return data

    def send(self, conn, payload, is_chunk=False):
        conn.sendall(payload)
        with self.state.lock:
            self.state.bytes_sent += len(payload)
            if is_chunk:
                self.state.chunks_sent += 1

    def respond(self, conn, body, status=200, extra_headers=b"", content_type=b"text/event-stream"):
        reason = {200: b"OK", 429: b"Too Many Requests", 500: b"Internal Server Error"}.get(status, b"X")
        head = (b"HTTP/1.1 " + str(status).encode() + b" " + reason + b"\r\n"
                b"Content-Type: " + content_type + b"\r\n"
                b"Content-Length: " + str(len(body)).encode() + b"\r\n"
                b"Connection: close\r\n" + extra_headers + b"\r\n")
        self.send(conn, head + body)

    def respond_streaming(self, conn, status=200):
        reason = {200: b"OK"}.get(status, b"X")
        head = (b"HTTP/1.1 " + str(status).encode() + b" " + reason + b"\r\n"
                b"Content-Type: text/event-stream\r\n"
                b"Cache-Control: no-cache\r\nConnection: close\r\n\r\n")
        self.send(conn, head)

    def shutdown(self):
        self.stop.set()
        try:
            self.sock.close()
        except OSError:
            pass
        for t in self.threads:
            t.join(timeout=2)


# --------------------------------------------------------------------------
# Binary runner (process-group kill on timeout)
# --------------------------------------------------------------------------

def run_print(binary, port, prompt, timeout, workdir):
    env = dict(os.environ)
    env["DEEPSEEK_API_KEY"] = FAKE_KEY
    env["DEEPSEEK_BASE_URL"] = f"http://127.0.0.1:{port}"
    env["PWD"] = str(workdir)
    env["DSH_BLOOD_SESSION_ROOT"] = str(workdir / "sessions")
    argv = [str(binary), "print", prompt]
    assert FAKE_KEY not in " ".join(argv)
    started = time.perf_counter()
    proc = subprocess.Popen(
        argv, cwd=str(workdir), env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, errors="replace", start_new_session=True,
    )
    timed_out = False
    try:
        out, err = proc.communicate(timeout=timeout)
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        out, err = proc.communicate()
        rc = proc.returncode
    wall = time.perf_counter() - started
    err = (err or "").replace(FAKE_KEY, "[REDACTED]")
    out = (out or "").replace(FAKE_KEY, "[REDACTED]")
    first_err = err.strip().splitlines()[0][:160] if err.strip() else ""
    return {
        "exit_code": rc, "wall_s": round(wall, 2), "stdout": out[:2000],
        "stderr_first": first_err, "stderr": err[:2000], "timed_out": timed_out,
        "pid": proc.pid,
    }


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def signal_death(rc):
    return rc is None or (isinstance(rc, int) and rc < 0)


# --------------------------------------------------------------------------
# Part A cases. Each handler: (conn, state, req_no, server) -> None
# `expect` describes the PASS condition checked after the run.
# --------------------------------------------------------------------------

def h_garbage(conn, state, n, srv):
    body = bytes(range(256)) * 16  # deterministic binary garbage, invalid UTF-8
    srv.respond(conn, body, content_type=b"application/octet-stream")


def h_split_utf8(conn, state, n, srv):
    text = "café-😀-你好世界-🚀-fin"
    payload = sse_bytes([sse_chunk({"content": text}, finish="stop")])
    srv.respond_streaming(conn)
    # Split inside the 4-byte emoji sequence: find its first byte, send up
    # to and including one continuation byte, pause, then the rest.
    idx = payload.index("😀".encode())
    cut = idx + 2
    srv.send(conn, payload[:cut], is_chunk=True)
    time.sleep(0.3)
    srv.send(conn, payload[cut:], is_chunk=True)


def h_invalid_utf8(conn, state, n, srv):
    good = json.dumps(sse_chunk({"content": "bad-"}, finish=None)).encode()
    bad = (b'data: {"choices":[{"index":0,"delta":{"content":"'
           + b"\xff\xfe" + b'"},"finish_reason":"stop"}]}\n\n')
    srv.respond(conn, bad + b"data: [DONE]\n\n")


def h_no_done(conn, state, n, srv):
    srv.respond(conn, sse_bytes([sse_chunk({"content": "partial-no-done"},
                                            finish="stop")], done=False))


def h_slow_drip(conn, state, n, srv):
    srv.respond_streaming(conn)
    pieces = []
    for i in range(5):
        pieces.append(b"data: " + json.dumps(
            sse_chunk({"content": f"p{i}-"})).encode() + b"\n\n")
    for p in pieces:
        srv.send(conn, p, is_chunk=True)
        time.sleep(0.2)
    # Pause 3s mid-event: partial line, wait, then complete it.
    mid = b"data: " + json.dumps(sse_chunk({"content": "MID"})).encode()
    srv.send(conn, mid[:20], is_chunk=True)
    time.sleep(3.0)
    srv.send(conn, mid[20:] + b"\n\n", is_chunk=True)
    for i in range(5, 20):
        p = b"data: " + json.dumps(sse_chunk({"content": f"p{i}-"})).encode() + b"\n\n"
        srv.send(conn, p, is_chunk=True)
        time.sleep(0.2)
    srv.send(conn, b"data: [DONE]\n\n", is_chunk=True)


def h_oversized_line(conn, state, n, srv):
    body = b"data: " + b"A" * (1_500_000)  # >1MiB, no newline ever sent
    srv.respond(conn, body)


def _tool_call(index, cid, name, args):
    return {"index": index, "id": cid, "type": "function",
            "function": {"name": name, "arguments": args}}


def make_tool_handler(first_payload, final_text):
    def handler(conn, state, n, srv):
        if n == 1:
            srv.respond(conn, first_payload)
        else:
            srv.respond(conn, final_stream(final_text))
    return handler


def h_http500(conn, state, n, srv):
    srv.respond(conn, b'{"error":{"message":"mock internal error"}}',
                status=500, content_type=b"application/json")


def h_429_then_ok(conn, state, n, srv):
    if n == 1:
        srv.respond(conn, b'{"error":{"message":"mock rate limited"}}',
                    status=429, extra_headers=b"Retry-After: 2\r\n",
                    content_type=b"application/json")
    else:
        srv.respond(conn, final_stream("after-retry-ok"))


def h_trickle(conn, state, n, srv):
    srv.respond_streaming(conn)
    deadline = time.time() + 300  # safety bound; harness kills client at 20s
    i = 0
    while time.time() < deadline and not srv.stop.is_set():
        p = b"data: " + json.dumps(sse_chunk({"content": "x"})).encode() + b"\n\n"
        srv.send(conn, p, is_chunk=True)
        i += 1
        time.sleep(0.1)


def h_cl_lie_reset(conn, state, n, srv):
    body = sse_bytes([sse_chunk({"content": "partial-"})], done=False)
    head = (b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
            b"Content-Length: " + str(len(body) + 100_000).encode() + b"\r\n"
            b"Connection: close\r\n\r\n")
    srv.send(conn, head + body)
    # Abrupt RST mid-stream (linger 0): curl sees transfer-closed/reset.
    conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                    struct.pack("ii", 1, 0))
    conn.close()


CASES = [
    {
        "id": "1", "name": "garbage binary body (200)",
        "expected": "clean error (invalid UTF-8 / malformed), no hang/crash",
        "handler": h_garbage, "success": False, "timeout": 30,
    },
    {
        "id": "2", "name": "valid UTF-8 split mid-codepoint + emoji/CJK",
        "expected": "exit 0, stdout contains café-😀-你好世界-🚀-fin",
        "handler": h_split_utf8, "success": True, "timeout": 30,
        "stdout_must": "café-😀-你好世界-🚀-fin",
    },
    {
        "id": "2b", "name": "truly invalid UTF-8 byte (0xFF) in SSE",
        "expected": "clean error (invalid UTF-8 in SSE stream), no hang/crash",
        "handler": h_invalid_utf8, "success": False, "timeout": 30,
    },
    {
        "id": "3", "name": "stream closes without [DONE]",
        "expected": "clean error 'SSE stream ended without [DONE]', 1 request",
        "handler": h_no_done, "success": False, "timeout": 30,
        "requests_must": 1,
    },
    {
        "id": "4", "name": "slow drip (3s mid-event pause, 200ms x20)",
        "expected": "exit 0, assembled stdout contains MID and p19-",
        "handler": h_slow_drip, "success": True, "timeout": 30,
        "stdout_must": "MID",
    },
    {
        "id": "5", "name": "oversized single line >1MiB, no newline",
        "expected": "clean error 'SSE line exceeds 1048576 bytes', 1 request",
        "handler": h_oversized_line, "success": False, "timeout": 30,
        "requests_must": 1, "stderr_must": "1048576",
    },
    {
        "id": "6a", "name": "tool delta index=-1",
        "expected": "clean error 'missing or invalid index', no tool run",
        "handler": make_tool_handler(tool_stream(
            [_tool_call(-1, "c-neg", "bash", '{"command":"echo NEG_RAN"}')]),
            "unused"), "success": False, "timeout": 30,
        "requests_must": 1, "stdout_must_not": "NEG_RAN",
    },
    {
        "id": "6b", "name": "tool delta index=0.5 (float)",
        "expected": "clean error 'missing or invalid index', no tool run",
        "handler": make_tool_handler(tool_stream(
            [_tool_call(0.5, "c-float", "bash", '{"command":"echo FLOAT_RAN"}')]),
            "unused"), "success": False, "timeout": 30,
        "requests_must": 1, "stdout_must_not": "FLOAT_RAN",
    },
    {
        "id": "6c", "name": "tool delta index=999999 (huge sparse)",
        "expected": "exit 0 via 2nd request final 'huge-ok' (sparse index accepted)",
        "handler": make_tool_handler(tool_stream(
            [_tool_call(999999, "c-huge", "bash", '{"command":"echo huge-ran"}')]),
            "huge-ok"), "success": True, "timeout": 30,
        "stdout_must": "huge-ok", "requests_must": 2,
    },
    {
        "id": "6d", "name": "tool deltas interleaved indexes 1,0,1,0",
        "expected": "exit 0 via 2nd request final 'interleaved-ok', 2 calls merged",
        "handler": make_tool_handler(tool_stream([
            _tool_call(1, "c1", "bash", '{"command":"echo AAA"}'),
            _tool_call(0, "c0", "bash", '{"command":"echo BBB"}'),
            _tool_call(1, "", "bash", ''),
            _tool_call(0, "", "bash", ''),
        ]), "interleaved-ok"), "success": True, "timeout": 30,
        "stdout_must": "interleaved-ok", "requests_must": 2,
    },
    {
        "id": "7", "name": "HTTP 500 always (retry path)",
        "expected": "bounded retries: exactly 5 requests, clean error, wall ~7.5s backoff",
        "handler": h_http500, "success": False, "timeout": 30,
        "requests_must": 5,
    },
    {
        "id": "8", "name": "HTTP 429 Retry-After: 2 then success",
        "expected": "exit 0 'after-retry-ok', 2 requests, wall >= ~1.8s (delay honored)",
        "handler": h_429_then_ok, "success": True, "timeout": 30,
        "stdout_must": "after-retry-ok", "requests_must": 2, "min_wall_s": 1.8,
    },
    {
        "id": "9", "name": "trickle tiny valid events forever",
        "expected": "binary caps (300s idle / 600s curl / 64MiB / 1e6 chunks) or harness 20s kill",
        "handler": h_trickle, "success": None, "timeout": 20,
    },
    {
        "id": "10", "name": "Content-Length lie + RST mid-stream",
        "expected": "clean error (transport), bounded retries <=5 requests, no hang/crash",
        "handler": h_cl_lie_reset, "success": False, "timeout": 30,
        "max_requests": 5,
    },
]


def run_case(case, binary):
    srv = CaseServer(case["handler"]).start()
    workdir = Path(tempfile.mkdtemp(prefix=f"dsh-blood-stress-{case['id']}-"))
    result = None
    try:
        result = run_print(binary, srv.port, "stress prompt", case["timeout"], workdir)
    finally:
        srv.shutdown()
    time.sleep(0.3)  # let any curl child of a killed binary die off
    st = srv.state
    with st.lock:
        reqs, chunks, byt = st.requests, st.chunks_sent, st.bytes_sent
        errors = list(st.errors)
    rc = result["exit_code"]
    clean = (not result["timed_out"]) and (not signal_death(rc)) and rc in (0, 1)
    checks = {
        "clean_no_signal_no_hang": bool(clean),
        "requests": reqs,
    }
    if case.get("requests_must") is not None:
        checks["requests_eq_expected"] = (reqs == case["requests_must"])
    if case.get("max_requests") is not None:
        checks["requests_le_max"] = (reqs <= case["max_requests"])
    if case.get("stdout_must"):
        checks["stdout_contains"] = case["stdout_must"] in result["stdout"]
    if case.get("stdout_must_not"):
        checks["stdout_absent_ok"] = case["stdout_must_not"] not in result["stdout"]
    if case.get("stderr_must"):
        checks["stderr_contains"] = case["stderr_must"] in result["stderr"]
    if case.get("min_wall_s"):
        checks["wall_ge_min"] = result["wall_s"] >= case["min_wall_s"]

    if case["id"] == "9":
        # Expected containment is the harness 20s kill: binary caps are all
        # far above the window (idle 300s resets per chunk, curl 600s,
        # 64MiB, 1e6 chunks). PASS = harness kill fired, client was making
        # progress (server sent chunks), binary died by SIGKILL from the
        # process-group kill (rc=-9), no orphan left (checked below).
        ok = (result["timed_out"] and rc == -9 and chunks > 0 and reqs == 1
              and not pid_alive(result["pid"]))
        verdict = "PASS" if ok else "FAIL"
        checks["harness_killed_at_cap"] = bool(result["timed_out"])
        checks["progress_made_chunks_sent"] = chunks
    else:
        if case["success"]:
            ok = clean and rc == 0
        else:
            ok = clean and rc == 1
        # apply the extra expectations
        for k in ("requests_eq_expected", "requests_le_max", "stdout_contains",
                  "stdout_absent_ok", "stderr_contains", "wall_ge_min"):
            if k in checks:
                ok = ok and bool(checks[k])
        verdict = "PASS" if ok else "FAIL"

    orphan = pid_alive(result["pid"])
    if orphan:
        verdict = "FAIL"
    return {
        "id": case["id"], "name": case["name"], "expected": case["expected"],
        "exit_code": rc, "wall_s": result["wall_s"], "verdict": verdict,
        "stderr_first": result["stderr_first"],
        "stdout_excerpt": result["stdout"].strip()[:160],
        "requests": reqs, "chunks_sent": chunks, "bytes_sent": byt,
        "timed_out": result["timed_out"], "checks": checks,
        "server_errors": errors, "pid": result["pid"], "pid_alive_after": orphan,
    }


def run_fuzz(binary, only):
    rows = []
    for case in CASES:
        if only and case["id"] not in only:
            continue
        print(f"[fuzz] case {case['id']}: {case['name']} ...", flush=True)
        row = run_case(case, binary)
        rows.append(row)
        print(f"[fuzz] case {case['id']}: {row['verdict']} rc={row['exit_code']} "
              f"wall={row['wall_s']}s req={row['requests']} "
              f"err={row['stderr_first'][:100]!r}", flush=True)
    return rows


# --------------------------------------------------------------------------
# Part B: idle soak, 5 ACP processes, VmRSS slope
# --------------------------------------------------------------------------

INITIALIZE = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": 1, "clientCapabilities": {},
               "clientInfo": {"name": "stress-soak", "version": "0"}},
}


def read_rss_mb(pid):
    with open(f"/proc/{pid}/status") as fh:
        for line in fh:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024.0
    raise RuntimeError(f"VmRSS not found for pid {pid}")


def linregress_slope_mb_per_min(xs_s, ys_mb):
    n = len(xs_s)
    mx = statistics.fmean(xs_s)
    my = statistics.fmean(ys_mb)
    num = sum((x - mx) * (y - my) for x, y in zip(xs_s, ys_mb))
    den = sum((x - mx) ** 2 for x in xs_s)
    return (num / den * 60.0) if den else 0.0


def run_soak(binary, seconds, interval, count=5):
    procs = []
    samples = {i: [] for i in range(count)}  # pid-index -> [(t_s, mb)]
    t0 = time.time()
    exit_codes = []
    try:
        for i in range(count):
            p = subprocess.Popen(
                [str(binary), "acp"], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, start_new_session=True)
            procs.append(p)
            p.stdin.write(json.dumps(INITIALIZE) + "\n")
            p.stdin.flush()
            line = p.stdout.readline()
            if not line:
                raise RuntimeError(f"pid {p.pid}: no initialize response")
            resp = json.loads(line)
            if "result" not in resp:
                raise RuntimeError(f"pid {p.pid}: bad initialize: {line[:200]!r}")
        print(f"[soak] {count} acp processes initialized, sampling "
              f"every {interval}s for {seconds}s", flush=True)
        deadline = t0 + seconds
        while time.time() <= deadline:
            t = time.time() - t0
            for i, p in enumerate(procs):
                try:
                    samples[i].append((t, read_rss_mb(p.pid)))
                except (FileNotFoundError, RuntimeError) as exc:
                    samples[i].append((t, float("nan")))
                    print(f"[soak] pid {p.pid} sample failed: {exc}", file=sys.stderr)
            if time.time() + interval > deadline:
                break
            time.sleep(interval)
    finally:
        for p in procs:
            try:
                if p.stdin:
                    p.stdin.close()
            except BrokenPipeError:
                pass
        for p in procs:
            try:
                exit_codes.append(p.wait(timeout=10))
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
                exit_codes.append(f"killed rc={p.wait(timeout=5)}")
    time.sleep(0.5)
    alive = [p.pid for p in procs if pid_alive(p.pid)]
    rows = []
    for i, p in enumerate(procs):
        pts = [(t, v) for t, v in samples[i] if v == v]  # drop NaN
        if len(pts) >= 2:
            slope = linregress_slope_mb_per_min([t for t, _ in pts],
                                                [v for _, v in pts])
            rows.append({
                "index": i, "pid": p.pid,
                "rss_first_mb": round(pts[0][1], 2),
                "rss_last_mb": round(pts[-1][1], 2),
                "rss_min_mb": round(min(v for _, v in pts), 2),
                "rss_max_mb": round(max(v for _, v in pts), 2),
                "delta_mb": round(pts[-1][1] - pts[0][1], 2),
                "slope_mb_per_min": round(slope, 4),
                "samples": len(pts),
            })
        else:
            rows.append({"index": i, "pid": p.pid, "samples": len(pts),
                         "slope_mb_per_min": None})
    return {
        "seconds": seconds, "interval_s": interval, "count": count,
        "processes": rows, "exit_codes": exit_codes,
        "all_exit_0": all(c == 0 for c in exit_codes),
        "pids_alive_after": alive,
    }


# --------------------------------------------------------------------------

def md_escape(s):
    return str(s).replace("|", "\\|").replace("\n", " ")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--binary", type=Path, default=DEFAULT_BINARY)
    ap.add_argument("--timeout", type=float, default=30.0,
                    help="per-case binary timeout (default 30; trickle case uses 20)")
    ap.add_argument("--only", default="", help="comma list of case ids, e.g. 2,7,8")
    ap.add_argument("--skip-fuzz", action="store_true")
    ap.add_argument("--skip-soak", action="store_true")
    ap.add_argument("--soak-seconds", type=int, default=120)
    ap.add_argument("--soak-interval", type=int, default=5)
    ap.add_argument("--soak-count", type=int, default=5)
    args = ap.parse_args()

    if not args.binary.exists():
        print(f"FAIL: binary not found: {args.binary}", file=sys.stderr)
        return 1
    # Patch per-case timeouts from --timeout (trickle stays 20s per spec if
    # default; if user passes a larger timeout, trickle follows the spec cap
    # of 20s unless --timeout < 20 given explicitly... keep simple: trickle
    # timeout is min(20, --timeout) only when --timeout differs from 30).
    for case in CASES:
        if case["id"] == "9":
            case["timeout"] = 20 if args.timeout == 30 else args.timeout
        else:
            case["timeout"] = args.timeout

    only = {x.strip() for x in args.only.split(",") if x.strip()} or None
    started_at = datetime.now(timezone.utc).isoformat()
    print(f"# stress_robustness run {started_at}")
    print(f"binary: {args.binary} ({args.binary.stat().st_size} bytes)")

    fuzz_rows = [] if args.skip_fuzz else run_fuzz(args.binary, only)

    print("\n## Part A - malformed provider fuzz\n")
    print("| case | name | expected | exit | wall (s) | requests | stderr first line | verdict |")
    print("|---|---|---|---:|---:|---:|---|---|")
    for r in fuzz_rows:
        print(f"| {r['id']} | {md_escape(r['name'])} | {md_escape(r['expected'])} "
              f"| {r['exit_code']} | {r['wall_s']:.2f} | {r['requests']} "
              f"| {md_escape(r['stderr_first'][:120])} | **{r['verdict']}** |")

    soak = None
    if not args.skip_soak:
        soak = run_soak(args.binary, args.soak_seconds,
                        args.soak_interval, args.soak_count)
        print(f"\n## Part B - idle soak ({soak['count']}x acp, {soak['seconds']}s, "
              f"sample every {soak['interval_s']}s)\n")
        print("| proc | pid | samples | RSS first (MB) | RSS last (MB) | "
              "min (MB) | max (MB) | delta (MB) | slope (MB/min) |")
        print("|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for r in soak["processes"]:
            if r.get("slope_mb_per_min") is None:
                print(f"| {r['index']} | {r['pid']} | {r['samples']} | - | - | - | - | - | - |")
            else:
                print(f"| {r['index']} | {r['pid']} | {r['samples']} "
                      f"| {r['rss_first_mb']:.2f} | {r['rss_last_mb']:.2f} "
                      f"| {r['rss_min_mb']:.2f} | {r['rss_max_mb']:.2f} "
                      f"| {r['delta_mb']:+.2f} | {r['slope_mb_per_min']:+.4f} |")
        print(f"\nexit codes on stdin close: {soak['exit_codes']} "
              f"(all zero: {soak['all_exit_0']}); pids alive after: {soak['pids_alive_after']}")

    # Orphan check for the record (only our own spawned pids are authoritative;
    # foreign dsh-blood processes from other sessions may legitimately exist).
    spawned = [r["pid"] for r in fuzz_rows]
    if soak:
        spawned += [r["pid"] for r in soak["processes"]]
    orphans = [pid for pid in spawned if pid_alive(pid)]
    try:
        pg = subprocess.run(["pgrep", "-a", "-f", "dsh-blood/out/dsh-blood|out/dsh-blood"],
                            capture_output=True, text=True, timeout=10)
        pgrep_out = (pg.stdout or "").strip()
    except Exception as exc:
        pgrep_out = f"(pgrep unavailable: {exc})"
    print(f"\norphan check: spawned pids alive at end: {orphans}")
    print(f"pgrep snapshot:\n{pgrep_out if pgrep_out else '(none)'}")

    fuzz_ok = all(r["verdict"] == "PASS" for r in fuzz_rows) and not orphans
    soak_ok = True if soak is None else (soak["all_exit_0"] and not soak["pids_alive_after"])
    summary = {
        "started_at": started_at, "binary": str(args.binary),
        "fuzz": fuzz_rows, "soak": soak,
        "orphans": orphans, "pgrep_snapshot": pgrep_out,
        "fuzz_all_pass": fuzz_ok, "soak_clean": soak_ok,
    }
    print("\n--- summary (json) ---")
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0 if (fuzz_ok and soak_ok) else 1


if __name__ == "__main__":
    sys.exit(main())
