#!/usr/bin/env python3
"""Live gateway concurrency exercise (v2: acp child per session).

Starts `dsh-blood serve` against a loopback mock provider with slow
SSE chunks (0.35s apart) and checks, against the REAL binary:

  1. While prompt A is parked on a live approval, a unary
     session/list on a fresh connection answers in <1s.
  2. A session/follow stream on session B receives live event
     items while prompt A is still parked on its approval.
  3. Approval round-trip LIVE over the wire: prompt A tool-calls
     bash, the gateway emits an `approval/request` waterfall on
     the subscribed $events stream, this script answers with the
     unary $events/result RPC (allow-once), the bash tool runs
     (marker file appears) and the prompt completes. No external
     mailbox writing by the script.
  4. Same round-trip with reject-once: prompt completes, marker
     file absent.
  5. Two concurrent slow prompts on different sessions complete
     independently.

Usage: python3 benchmarks/exercise_gateway_live.py [path-to-binary]
Default binary: <repo>/out/dsh-blood
"""

import base64
import hashlib
import json
import os
import re
import select
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BINARY = sys.argv[1] if len(sys.argv) > 1 else os.path.join(REPO, "out", "dsh-blood")
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
CHUNK_DELAY_S = 0.35


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Server:
    def __init__(self, gui_dir: str, sessions: str, extra_env: dict):
        self.port = free_port()
        env = dict(os.environ)
        env["DSH_BLOOD_SESSION_ROOT"] = sessions
        env["DSH_BLOOD_SELF"] = os.path.abspath(BINARY)
        env.pop("DSH_BLOOD_GUI_TOKEN", None)
        env.update(extra_env)
        self.proc = subprocess.Popen(
            [BINARY, "serve", "--port", str(self.port), "--gui-dir", gui_dir],
            cwd=REPO, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        line = ""
        for _ in range(20):
            line = self.proc.stdout.readline()
            if not line:
                break
            if "listening" in line:
                break
        if "listening" not in line:
            self.stop()
            raise RuntimeError(f"server did not print ready line: {line!r}")

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def post(self, path: str, body: dict, timeout: float = 30):
        data = json.dumps(body).encode()
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode())


def ws_send(sock: socket.socket, opcode: int, payload: bytes):
    mask = os.urandom(4)
    header = bytes([0x80 | opcode])
    n = len(payload)
    if n < 126:
        header += bytes([0x80 | n])
    elif n <= 65535:
        header += bytes([0x80 | 126]) + struct.pack(">H", n)
    else:
        header += bytes([0x80 | 127]) + struct.pack(">Q", n)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    sock.sendall(header + mask + masked)


class WsClient:
    """Buffered WS reader: returns parsed mux items, answers pings."""

    def __init__(self, port: int):
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        req = (
            "GET /api/remote.mux HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("WS upgrade closed early")
            buf += chunk
        head, self.buf = buf.split(b"\r\n\r\n", 1)
        assert b"101" in head.split(b"\r\n")[0], head

    def _read_exact(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("WS closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def recv_frame(self):
        b0, b1 = self._read_exact(2)
        opcode = b0 & 0x0F
        masked = b1 & 0x80
        plen = b1 & 0x7F
        if plen == 126:
            plen = struct.unpack(">H", self._read_exact(2))[0]
        elif plen == 127:
            plen = struct.unpack(">Q", self._read_exact(8))[0]
        mask = self._read_exact(4) if masked else None
        payload = self._read_exact(plen) if plen else b""
        if mask:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return opcode, payload

    def send_text(self, obj: dict):
        ws_send(self.sock, 0x1, json.dumps(obj).encode())

    def wait_item(self, pred, timeout: float = 60):
        """Collect mux items until pred(value, frame) holds."""
        deadline = time.time() + timeout
        seen = []
        while time.time() < deadline:
            self.sock.settimeout(max(0.1, deadline - time.time()))
            try:
                opcode, payload = self.recv_frame()
            except (socket.timeout, TimeoutError):
                break
            if opcode == 0x9:
                ws_send(self.sock, 0xA, payload)
                continue
            if opcode == 0x8:
                raise RuntimeError("server closed WS")
            if opcode != 0x1:
                continue
            try:
                frame = json.loads(payload.decode())
            except ValueError as e:
                raise RuntimeError(f"bad WS JSON ({e}): {payload[:400]!r}")
            seen.append(frame)
            if frame.get("type") == "item" and pred(frame.get("value")):
                return frame["value"], seen
        raise TimeoutError(f"no matching WS item in {timeout}s; saw {seen[-4:]!r}")

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
         "prompt_cache_hit_tokens": 0}


def _sse_chunk(delta, finish=None, usage=None):
    chunk = {"id": "chatcmpl-live", "object": "chat.completion.chunk",
             "created": 0, "model": "mock",
             "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    if usage is not None:
        chunk["usage"] = usage
    return chunk


def make_mock_handler():
    """Slow SSE mock. Prompt text drives behavior:
    - `path:<abs>` + no tool result yet -> bash tool_call touch <abs>
    - tool result present -> slow final text
    - otherwise -> slow plain text (0.35s between chunks)
    """
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                body = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                body = {}
            if not self.path.rstrip("/").endswith("/chat/completions"):
                return self._send_slow([b"not found"], "text/plain", 404)
            texts, has_tool = [], False
            for msg in body.get("messages") or []:
                if not isinstance(msg, dict):
                    continue
                if msg.get("role") == "tool":
                    has_tool = True
                c = msg.get("content")
                if isinstance(c, str):
                    texts.append(c)
                elif isinstance(c, list):
                    for part in c:
                        if isinstance(part, dict) and isinstance(part.get("text"), str):
                            texts.append(part["text"])
            joined = "\n".join(texts)
            m = re.search(r"path:(\S+)", joined)
            if has_tool:
                chunks = [_sse_chunk({"content": "mock final "}),
                          _sse_chunk({"content": "after tool"}, finish="stop", usage=USAGE)]
            elif m:
                args = json.dumps({"command": f"touch {m.group(1)}",
                                   "description": "live exercise marker"})
                chunks = [
                    _sse_chunk({"tool_calls": [{
                        "index": 0, "id": "call_live", "type": "function",
                        "function": {"name": "bash", "arguments": ""}}]}),
                    _sse_chunk({"tool_calls": [{
                        "index": 0, "function": {"arguments": args}}]}),
                    _sse_chunk({}, finish="tool_calls", usage=USAGE),
                ]
                return self._send_slow(chunks, "text/event-stream", delay=0.05)
            else:
                chunks = [_sse_chunk({"content": "slow "}),
                          _sse_chunk({"content": "plain "}),
                          _sse_chunk({"content": "mock"}, finish="stop", usage=USAGE)]
            self._send_slow(chunks, "text/event-stream", delay=CHUNK_DELAY_S)

        def _send_slow(self, chunks, ctype, status=200, delay=0.0):
            lines = []
            for chunk in chunks:
                if isinstance(chunk, bytes):
                    lines.append(chunk)
                else:
                    lines.append(("data: " + json.dumps(chunk) + "\n\n").encode())
            if ctype == "text/event-stream":
                lines.append(b"data: [DONE]\n\n")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "close")
            self.end_headers()
            for i, data in enumerate(lines):
                self.wfile.write(f"{len(data):X}\r\n".encode() + data + b"\r\n")
                self.wfile.flush()
                if delay and i + 1 < len(lines):
                    time.sleep(delay)
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()

    return Handler


def rpc(srv: Server, method: str, args: dict, rpc_id: str, timeout: float = 30):
    return srv.post(f"/api/{method}",
                    {"type": "client-request", "rpcId": rpc_id,
                     "payload": {"args": args}}, timeout=timeout)


def prompt_thread(srv: Server, sid: str, text: str, label: str, out: dict):
    def run():
        try:
            out[label] = rpc(srv, "session/prompt",
                             {"sessionId": sid, "content": [{"type": "text", "text": text}]},
                             f"p-{label}", timeout=120)
        except Exception as e:  # noqa: BLE001
            out[label] = ("error", repr(e))
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


def wait_marker(path: str, timeout: float = 20) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(path):
            return True
        time.sleep(0.1)
    return os.path.exists(path)


def main() -> int:
    if not os.path.exists(BINARY):
        print(f"FAIL: binary not found: {BINARY}")
        return 1
    failures = []

    def check(name, cond, detail=""):
        print(("PASS " if cond else "FAIL ") + name +
              (f" -- {detail}" if detail and not cond else ""))
        if not cond:
            failures.append(name)

    mock = ThreadingHTTPServer(("127.0.0.1", 0), make_mock_handler())
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory() as td:
            gui = os.path.join(td, "gui")
            os.makedirs(gui)
            with open(os.path.join(gui, "index.html"), "w") as f:
                f.write("<html><head><title>stub</title></head><body>hi</body></html>")
            sessions = os.path.join(td, "sessions")
            os.makedirs(sessions)
            srv = Server(gui, sessions, extra_env={
                "DEEPSEEK_BASE_URL": f"http://127.0.0.1:{mock.server_address[1]}",
                "DEEPSEEK_API_KEY": "sk-live-mock-not-real",
                "DSH_BLOOD_PERMISSION_TIMEOUT_S": "60",
                "DSH_BLOOD_MODEL": "mock",
            })
            try:
                marker_a = os.path.join(td, "approved.marker")
                marker_c = os.path.join(td, "rejected.marker")

                def create(sid):
                    st, env = rpc(srv, "session/create",
                                  {"cwd": td, "sessionId": sid}, f"c-{sid}")
                    assert st == 200 and env["result"]["ok"] is True, env

                # --- live approval setup: $events subscriber + prompt A
                ws = WsClient(srv.port)
                ws.send_text({"type": "open", "streamId": "ev1",
                              "endpoint": "$events", "payload": {"args": {}}})
                ready, _ = ws.wait_item(lambda v: v.get("type") == "ready", timeout=15)
                check("events stream ready item", ready.get("type") == "ready")

                create("live-a")
                outcomes = {}
                t_a = prompt_thread(srv, "live-a",
                                    f"LIVE_APPROVE path:{marker_a} run the marker tool",
                                    "a", outcomes)
                wf, _ = ws.wait_item(
                    lambda v: v.get("type") == "waterfall" and v.get("event") == "approval/request",
                    timeout=60)
                event_a = wf.get("eventId", "")
                check("approval waterfall emitted live on $events", bool(event_a),
                      f"waterfall={wf!r}")

                # --- scenario 2: follow on B live while A parked
                create("live-b")
                ws_b = WsClient(srv.port)
                ws_b.send_text({"type": "open", "streamId": "fb",
                                "endpoint": "session/follow",
                                "payload": {"args": {"request": {"address": {"sessionId": "live-b"}}}}})
                snap, _ = ws_b.wait_item(lambda v: v.get("type") == "snapshot", timeout=15)
                t_b = prompt_thread(srv, "live-b", "SLOW_PLAIN_B hello from b", "b", outcomes)
                follow_hit = False
                follow_detail = ""
                try:
                    ev, _ = ws_b.wait_item(lambda v: v.get("type") == "event", timeout=30)
                    follow_hit = True
                    follow_detail = repr(ev)[:200]
                except TimeoutError as e:
                    follow_detail = str(e)
                check("follow on B receives live event while A parked",
                      follow_hit and t_a.is_alive(), follow_detail)
                ws_b.close()

                # --- scenario 1: unary list <1s while A parked
                t0 = time.time()
                st, env = rpc(srv, "session/list", {}, "list-during-a", timeout=10)
                dt = time.time() - t0
                check("session/list <1s while prompt A parked on approval",
                      st == 200 and env["result"]["ok"] is True and dt < 1.0 and t_a.is_alive(),
                      f"dt={dt:.3f}s env={env!r}")

                # --- scenario 3: live allow round-trip (no mailbox writing)
                st, env = rpc(srv, "$events/result",
                              {"clientId": "live-ws", "eventId": event_a,
                               "outcome": {"kind": "result", "value": {"optionId": "allow-once"}}},
                              "res-a")
                check("$events/result allow accepted by gateway",
                      st == 200 and env["result"]["ok"] is True, f"{st} {env!r}")
                t_a.join(timeout=90)
                marker_ok = wait_marker(marker_a, timeout=10)
                check("live approval: bash executed (marker), prompt completed",
                      not t_a.is_alive() and marker_ok and
                      outcomes.get("a", (None, {}))[1].get("result", {}).get("ok") is True,
                      f"outcomes={outcomes!r} marker={marker_ok}")

                # --- scenario 4: live reject round-trip
                create("live-c")
                t_c = prompt_thread(srv, "live-c",
                                    f"LIVE_REJECT path:{marker_c} run the marker tool",
                                    "c", outcomes)
                wf_c, _ = ws.wait_item(
                    lambda v: v.get("type") == "waterfall" and v.get("eventId") != event_a,
                    timeout=60)
                event_c = wf_c.get("eventId", "")
                st, env = rpc(srv, "$events/result",
                              {"clientId": "live-ws", "eventId": event_c,
                               "outcome": {"kind": "result", "value": {"optionId": "reject-once"}}},
                              "res-c")
                t_c.join(timeout=90)
                time.sleep(1.0)
                check("live reject: prompt completed, marker absent",
                      bool(event_c) and not t_c.is_alive() and not os.path.exists(marker_c)
                      and outcomes.get("c", (None, {}))[1].get("result", {}).get("ok") is True,
                      f"event={event_c} outcomes={outcomes.get('c')!r} "
                      f"marker={os.path.exists(marker_c)}")
                ws.close()

                # B should have completed by now (slow plain prompt)
                t_b.join(timeout=30)
                check("session B slow prompt completed independently",
                      not t_b.is_alive() and
                      outcomes.get("b", (None, {}))[1].get("result", {}).get("ok") is True,
                      f"outcomes={outcomes.get('b')!r}")

                # --- scenario 5: two concurrent slow prompts
                create("live-d")
                create("live-e")
                t_d = prompt_thread(srv, "live-d", "SLOW_PLAIN_D hello from d", "d", outcomes)
                t_e = prompt_thread(srv, "live-e", "SLOW_PLAIN_E hello from e", "e", outcomes)
                overlapped = t_d.is_alive() and t_e.is_alive()
                t_d.join(timeout=90)
                t_e.join(timeout=90)
                ok_d = outcomes.get("d", (None, {}))[1].get("result", {}).get("ok") is True
                ok_e = outcomes.get("e", (None, {}))[1].get("result", {}).get("ok") is True
                check("two concurrent prompts on different sessions complete",
                      overlapped and not t_d.is_alive() and not t_e.is_alive() and ok_d and ok_e,
                      f"overlapped={overlapped} d={outcomes.get('d')!r} e={outcomes.get('e')!r}")
            finally:
                srv.stop()
    finally:
        mock.shutdown()

    if failures:
        print(f"LIVE FAIL ({failures})")
        return 1
    print("LIVE PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
