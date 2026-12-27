#!/usr/bin/env python3
"""stress_acp_cancel.py - mid-stream ACP cancel latency test.

Starts a mock provider whose SSE stream dribbles for ~6s, launches
the built `dsh-blood acp` binary against it, sends initialize +
session/new + session/prompt, then sends `session/cancel` 0.5s into
the stream. PASS requires all of:
  - the prompt settles (result or error for its id) < 2.5s after cancel
  - the mock stream did NOT run to completion (chunks sent at settle
    time are far below the total, proving a mid-stream abort)
  - the ACP server still answers initialize + session/list afterwards
  - clean exit 0 on stdin EOF

Usage: python3 benchmarks/stress_acp_cancel.py [--binary PATH]
Exit:  0 PASS, 1 FAIL.
"""

import argparse
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TOTAL_CHUNKS = 24
CHUNK_DELAY_S = 0.25  # 24 * 0.25 = ~6s stream


def sse_line(delta: dict, finish=None) -> bytes:
    chunk = {
        "id": "chatcmpl-stress-cancel",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "mock",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return ("data: " + json.dumps(chunk) + "\n\n").encode()


class MockState:
    def __init__(self):
        self.lock = threading.Lock()
        self.requests = 0
        self.chunks_sent = 0
        self.stream_completed = False
        self.client_gone = False


def make_handler(state: MockState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length > 0:
                self.rfile.read(length)
            with state.lock:
                state.requests += 1
            if not self.path.rstrip("/").endswith("/chat/completions"):
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                for i in range(TOTAL_CHUNKS):
                    last = i == TOTAL_CHUNKS - 1
                    payload = sse_line({"content": f"chunk{i} "},
                                       finish="stop" if last else None)
                    if last:
                        payload += b"data: [DONE]\n\n"
                    self.wfile.write(payload)
                    self.wfile.flush()
                    with state.lock:
                        state.chunks_sent += 1
                    if not last:
                        time.sleep(CHUNK_DELAY_S)
                with state.lock:
                    state.stream_completed = True
            except (BrokenPipeError, ConnectionResetError):
                with state.lock:
                    state.client_gone = True

    return Handler


class AcpClient:
    def __init__(self, proc: subprocess.Popen):
        self.proc = proc
        self.inbox: queue.Queue = queue.Queue()
        self.seen: list[tuple[float, dict]] = []
        self.stderr_lines: list[str] = []
        self._t_out = threading.Thread(target=self._drain_out, daemon=True)
        self._t_err = threading.Thread(target=self._drain_err, daemon=True)
        self._t_out.start()
        self._t_err.start()

    def _drain_out(self):
        for line in self.proc.stdout:  # type: ignore[union-attr]
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                obj = {"_raw": line}
            self.inbox.put((time.perf_counter(), obj))

    def _drain_err(self):
        for line in self.proc.stderr:  # type: ignore[union-attr]
            self.stderr_lines.append(line.rstrip())

    def send(self, obj: dict) -> None:
        self.proc.stdin.write(json.dumps(obj) + "\n")  # type: ignore[union-attr]
        self.proc.stdin.flush()  # type: ignore[union-attr]

    def wait_for(self, pred, timeout_s: float, what: str):
        deadline = time.perf_counter() + timeout_s
        while True:
            for seen_at, obj in self.seen:
                if pred(obj):
                    return seen_at, obj
            remain = deadline - time.perf_counter()
            if remain <= 0:
                raise TimeoutError(f"timed out waiting for {what}")
            try:
                at, obj = self.inbox.get(timeout=remain)
                self.seen.append((at, obj))
            except queue.Empty:
                raise TimeoutError(f"timed out waiting for {what}")


def by_id(req_id):
    return lambda o: o.get("id") == req_id


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--binary", default=str(REPO / "out" / "dsh-blood"))
    args = ap.parse_args()
    binary = str(Path(args.binary).expanduser())
    if not Path(binary).is_absolute():
        binary = str(Path.cwd() / binary)

    state = MockState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    failures: list[str] = []
    with tempfile.TemporaryDirectory(prefix="acp-cancel-stress-") as td:
        work = Path(td) / "work"
        home = Path(td) / "home"
        work.mkdir()
        home.mkdir()
        env = dict(os.environ)
        env["PWD"] = str(work)
        env["HOME"] = str(home)
        env["DEEPSEEK_BASE_URL"] = f"http://127.0.0.1:{port}"
        env["DEEPSEEK_API_KEY"] = "sk-stress-cancel-mock-not-real"
        env["DSH_BLOOD_SESSION_ROOT"] = str(Path(td) / "sessions")
        proc = subprocess.Popen(
            [binary, "acp"], cwd=str(work), env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, bufsize=1)
        client = AcpClient(proc)
        t0 = time.perf_counter()
        prompt_settle_latency = None
        try:
            client.send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                         "params": {}})
            client.wait_for(by_id(1), 10.0, "initialize result")

            client.send({"jsonrpc": "2.0", "id": 2, "method": "session/new",
                         "params": {"cwd": str(work), "mcpServers": []}})
            _, created = client.wait_for(by_id(2), 10.0, "session/new result")
            sid = (created.get("result") or {}).get("sessionId") or ""
            if not sid:
                failures.append(f"session/new gave no sessionId: {created}")

            client.send({
                "jsonrpc": "2.0", "id": 10, "method": "session/prompt",
                "params": {"sessionId": sid,
                           "prompt": [{"type": "text", "text": "stress"}]},
            })
            time.sleep(0.5)
            with state.lock:
                chunks_at_cancel = state.chunks_sent
                requests_at_cancel = state.requests
            t_cancel = time.perf_counter()
            client.send({"jsonrpc": "2.0", "method": "session/cancel",
                         "params": {"sessionId": sid}})

            settled_at, prompt_resp = client.wait_for(
                by_id(10), 12.0, "prompt settle")
            prompt_settle_latency = settled_at - t_cancel
            shape = prompt_resp.get("result") or prompt_resp.get("error") or {}
            print(f"prompt settled {prompt_settle_latency:.2f}s after cancel; "
                  f"shape={json.dumps(shape)[:200]}")
            print(f"mock at cancel: requests={requests_at_cancel} "
                  f"chunks_sent={chunks_at_cancel}/{TOTAL_CHUNKS}")

            if prompt_settle_latency >= 2.5:
                failures.append(
                    f"prompt settled {prompt_settle_latency:.2f}s after "
                    f"cancel (>= 2.5s budget; full stream is ~6s)")
            with state.lock:
                chunks_at_settle = state.chunks_sent
                completed = state.stream_completed
            print(f"mock at settle: chunks_sent={chunks_at_settle}/"
                  f"{TOTAL_CHUNKS} stream_completed={completed}")
            if completed or chunks_at_settle >= TOTAL_CHUNKS:
                failures.append("mock stream ran to completion; no "
                                "mid-stream abort observed")

            client.send({"jsonrpc": "2.0", "id": 99, "method": "initialize",
                         "params": {}})
            client.wait_for(by_id(99), 5.0, "post-cancel initialize")
            client.send({"jsonrpc": "2.0", "id": 100,
                         "method": "session/list", "params": {}})
            client.wait_for(by_id(100), 5.0, "post-cancel session/list")
            print("server alive after cancel (initialize + session/list ok)")
        except TimeoutError as exc:
            failures.append(str(exc))
        finally:
            try:
                proc.stdin.close()  # type: ignore[union-attr]
            except Exception:
                pass
            try:
                rc = proc.wait(timeout=6.0)
                if rc != 0:
                    failures.append(f"acp exit code {rc} on stdin EOF (want 0)")
            except subprocess.TimeoutExpired:
                failures.append("acp did not exit within 6s of stdin EOF")
                proc.kill()
                proc.wait(timeout=5.0)

        wall = time.perf_counter() - t0
        print(f"wall={wall:.2f}s")
        if failures:
            print("stderr tail:")
            for line in client.stderr_lines[-15:]:
                print(f"  {line}")
        server.shutdown()

    if failures:
        print("FAIL")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
