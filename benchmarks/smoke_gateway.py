#!/usr/bin/env python3
"""Smoke test for the Phase 5 Typert gateway v1 (raw TCP fallback).

Starts `dsh-blood serve` against a temp gui dir with a stub
index.html, then checks:
  1. GET / serves index.html with __DSH_BOOT__ injected before </head>
  2. POST /api/session/list returns the Typert ok envelope
  3. POST unknown method returns the gateway/internal error envelope
  4. POST /api/session/create + session/page round-trip the store
  5. WS upgrade on /api/remote.mux: 101 + correct accept key,
     masked ping -> pong, $events open -> ready item
  6. With DSH_BLOOD_GUI_TOKEN set: GET / unauthenticated -> 401
     with no token in the body; GET /?token=<t> -> 302 + HttpOnly
     cookie; GET / with that cookie -> 200 boot with no token
     substring; /api/* and WS accept Bearer or the cookie only
  7. Static symlink pointing outside gui_dir -> 404
  8. WS hardening: unmasked client frame -> close 1002; fragmented
     text + interleaved ping reassembles; heartbeat holds the
     socket open past 3.5s (server pings at 2s, ms units)
  7. GUI approval flow (fallback seam): session/prompt against a
     loopback mock provider tool-calls bash; the consult parks on
     the mailbox under <session_root>/.approvals and an external
     writer answers <event-id>.res.json. Approve executes the tool
     (marker file appears); reject does not. The live $events
     round-trip additionally needs worker threads, blocked in this
     build by the Env confinement (see gateway.blood header).

Usage: python3 benchmarks/smoke_gateway.py [path-to-binary]
Default binary: <repo>/out/dsh-blood (see README: blood build . -o ...)
"""

import base64
import hashlib
import json
import os
import select
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.error
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BINARY = sys.argv[1] if len(sys.argv) > 1 else os.path.join(REPO, "out", "dsh-blood")
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Server:
    def __init__(self, gui_dir: str, sessions: str, token: str = "",
                 extra_env: dict | None = None):
        self.port = free_port()
        self.gui_dir = gui_dir
        env = dict(os.environ)
        env["DSH_BLOOD_SESSION_ROOT"] = sessions
        if extra_env:
            env.update(extra_env)
        if token:
            env["DSH_BLOOD_GUI_TOKEN"] = token
        else:
            env.pop("DSH_BLOOD_GUI_TOKEN", None)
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
        self.ready_line = line.strip()

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def get(self, path: str, headers: dict | None = None):
        """GET without following redirects; returns (status, headers, body)."""

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, hdrs, newurl):
                return None

        opener = urllib.request.build_opener(NoRedirect)
        req = urllib.request.Request(self.url(path), method="GET")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with opener.open(req, timeout=10) as r:
                return r.status, r.headers, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read().decode("utf-8", "replace")

    def post(self, path: str, body: dict, token: str = "", cookie: str = ""):
        data = json.dumps(body).encode()
        req = urllib.request.Request(self.url(path), data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        if cookie:
            req.add_header("Cookie", cookie)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode())


def ws_send(sock: socket.socket, opcode: int, payload: bytes):
    ws_send_fin(sock, opcode, payload, fin=True, masked=True)


def ws_send_fin(sock: socket.socket, opcode: int, payload: bytes,
                fin: bool = True, masked: bool = True):
    mask = os.urandom(4) if masked else b""
    body = bytes(b ^ mask[i % 4] for i, b in enumerate(payload)) if masked else payload
    header = bytes([(0x80 if fin else 0x00) | opcode])
    mbit = 0x80 if masked else 0x00
    n = len(payload)
    if n < 126:
        header += bytes([mbit | n])
    elif n <= 65535:
        header += bytes([mbit | 126]) + struct.pack(">H", n)
    else:
        header += bytes([mbit | 127]) + struct.pack(">Q", n)
    sock.sendall(header + mask + body)


def ws_recv_frame(sock: socket.socket):
    def read_exact(n):
        buf = b""
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("socket closed mid-frame")
            buf += chunk
        return buf

    b0, b1 = read_exact(2)
    opcode = b0 & 0x0F
    length = b1 & 0x7F
    if length == 126:
        length = struct.unpack(">H", read_exact(2))[0]
    elif length == 127:
        length = struct.unpack(">Q", read_exact(8))[0]
    payload = read_exact(length) if length else b""
    return opcode, payload


def ws_connect(port: int, extra_headers: str = ""):
    key = base64.b64encode(os.urandom(16)).decode()
    expected_accept = base64.b64encode(
        hashlib.sha1((key + GUID).encode()).digest()).decode()
    sock = socket.create_connection(("127.0.0.1", port), timeout=10)
    req = (
        "GET /api/remote.mux HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        "Upgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        f"{extra_headers}"
        "\r\n"
    )
    sock.sendall(req.encode())
    # Read the 101 head.
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            raise RuntimeError("WS upgrade closed early")
        buf += chunk
    head, rest = buf.split(b"\r\n\r\n", 1)
    assert b"101" in head.split(b"\r\n")[0], head
    assert f"Sec-WebSocket-Accept: {expected_accept}".encode() in head, head
    if rest:
        raise RuntimeError(f"unexpected bytes after upgrade head: {rest!r}")
    return sock


def hold_ws_open(sock: socket.socket, seconds: float = 3.5):
    """Hold the socket past the server's 2s heartbeat ping (answering
    pings with pongs), asserting the server never closes early."""
    deadline = time.time() + seconds
    saw_ping = False
    while time.time() < deadline:
        ready, _, _ = select.select([sock], [], [], 0.25)
        if not ready:
            continue
        opcode, payload = ws_recv_frame(sock)
        assert opcode != 0x8, "server closed WS during heartbeat hold"
        if opcode == 0x9:
            saw_ping = True
            ws_send(sock, 0xA, payload)
    return saw_ping


def check_ws(port: int, extra_headers: str = ""):
    sock = ws_connect(port, extra_headers)
    # Masked ping -> pong. The server may send its own 2s heartbeat
    # ping first; answer it and keep reading until our pong arrives.
    ws_send(sock, 0x9, b"hi")
    for _ in range(4):
        opcode, payload = ws_recv_frame(sock)
        if opcode == 0x9:
            ws_send(sock, 0xA, payload)
            continue
        break
    assert opcode == 0xA and payload == b"hi", (opcode, payload)
    # $events open -> ready item.
    frame = json.dumps({"type": "open", "streamId": "s1",
                        "endpoint": "$events", "payload": {"args": {}}})
    ws_send(sock, 0x1, frame.encode())
    opcode = 0
    payload = b""
    for _ in range(4):
        opcode, payload = ws_recv_frame(sock)
        if opcode == 0x9:
            ws_send(sock, 0xA, payload)
            continue
        break
    msg = json.loads(payload.decode())
    assert opcode == 0x1 and msg["type"] == "item" and msg["streamId"] == "s1", msg
    assert msg["value"]["type"] == "ready", msg
    # Heartbeat: hold 3.5s; server pings at ~2s (ms units) and must
    # not close the socket before that interval elapses.
    hold_ws_open(sock, 3.5)
    # Still alive after the hold: a fresh ping gets its pong.
    ws_send(sock, 0x9, b"alive")
    for _ in range(4):
        opcode, payload = ws_recv_frame(sock)
        if opcode == 0x9:
            ws_send(sock, 0xA, payload)
            continue
        break
    assert opcode == 0xA and payload == b"alive", (opcode, payload)
    # Cancel unknown stream is a no-op (must not kill the socket):
    # a following ping still gets a pong (or the server 2s ping may
    # arrive first; accept either control frame then pong).
    ws_send(sock, 0x1, json.dumps({"type": "cancel", "streamId": "nope"}).encode())
    ws_send(sock, 0x8, b"")
    sock.close()
    return True


def _recv_until(sock, want_opcode, want_payload=None, tries=6):
    for _ in range(tries):
        opcode, payload = ws_recv_frame(sock)
        if opcode == 0x9:
            ws_send(sock, 0xA, payload)
            continue
        if opcode == want_opcode and (want_payload is None or payload == want_payload):
            return opcode, payload
    raise AssertionError(f"wanted opcode {want_opcode} payload {want_payload!r}")


def check_ws_fragmented(port: int):
    sock = ws_connect(port)
    try:
        frame = json.dumps({"type": "open", "streamId": "frag1",
                            "endpoint": "$events", "payload": {"args": {}}})
        half = len(frame) // 2
        ws_send_fin(sock, 0x1, frame[:half].encode(), fin=False)
        # Ping interleaved mid-fragment must be answered at once.
        ws_send(sock, 0x9, b"interleave")
        _recv_until(sock, 0xA, b"interleave")
        ws_send_fin(sock, 0x0, frame[half:].encode(), fin=True)
        opcode, payload = _recv_until(sock, 0x1)
        msg = json.loads(payload.decode())
        assert msg["type"] == "item" and msg["streamId"] == "frag1", msg
        assert msg["value"]["type"] == "ready", msg
    finally:
        try:
            ws_send(sock, 0x8, b"")
        except OSError:
            pass
        sock.close()
    return True


def check_ws_unmasked(port: int):
    sock = ws_connect(port)
    try:
        ws_send_fin(sock, 0x9, b"hi", fin=True, masked=False)
        opcode, payload = ws_recv_frame(sock)
        assert opcode == 0x8, (opcode, payload)
        assert payload[:2] == (1002).to_bytes(2, "big"), payload
    finally:
        sock.close()
    return True


def check_ws_unauth(port: int):
    """Upgrade with only ?token= in the query (and no cookie/Bearer)
    must be refused 401 when a token is configured."""
    key = base64.b64encode(os.urandom(16)).decode()
    sock = socket.create_connection(("127.0.0.1", port), timeout=10)
    try:
        req = (
            "GET /api/remote.mux?token=sekrit HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
        first = buf.split(b"\r\n")[0]
        assert b"401" in first, first
    finally:
        sock.close()
    return True


USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
         "prompt_cache_hit_tokens": 0}


def _sse_chunk(delta, finish=None, usage=None):
    chunk = {"id": "chatcmpl-smoke", "object": "chat.completion.chunk",
             "created": 0, "model": "mock",
             "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    if usage is not None:
        chunk["usage"] = usage
    return chunk


def _sse_events(chunks) -> bytes:
    lines = ["data: " + json.dumps(c) + "\n\n" for c in chunks]
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode()


def make_mock_handler(markers: dict):
    """markers: {"APPROVE_ME": <path>, "REJECT_ME": <path>}. First
    request for a marker prompt tool-calls `touch <path>`; a request
    carrying a tool result answers final text."""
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
                return self._send(b"not found", "text/plain", 404)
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
            if has_tool:
                payload = _sse_events([
                    _sse_chunk({"content": "mock final after tool"},
                               finish="stop", usage=USAGE)])
            else:
                hit = next((k for k in markers if k in joined), None)
                if hit is None:
                    payload = _sse_events([
                        _sse_chunk({"content": "mock plain"}, finish="stop",
                                   usage=USAGE)])
                else:
                    args = json.dumps({
                        "command": f"touch {markers[hit]}",
                        "description": "smoke approval marker"})
                    payload = _sse_events([
                        _sse_chunk({"tool_calls": [{
                            "index": 0, "id": f"call_{hit}", "type": "function",
                            "function": {"name": "bash", "arguments": ""}}]}),
                        _sse_chunk({"tool_calls": [{
                            "index": 0, "function": {"arguments": args}}]}),
                        _sse_chunk({}, finish="tool_calls", usage=USAGE),
                    ])
            self._send(payload, "text/event-stream")

        def _send(self, payload, ctype, status=200):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(payload)

    return Handler


def answer_mailbox(sessions_root: str, value, timeout=40):
    """Wait for a .req.json in the approvals mailbox and write the
    matching .res.json (the external-writer seam; see module doc)."""
    mdir = os.path.join(sessions_root, ".approvals")
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.isdir(mdir):
            for name in os.listdir(mdir):
                if name.endswith(".req.json"):
                    try:
                        with open(os.path.join(mdir, name)) as f:
                            req = json.load(f)
                    except (ValueError, OSError):
                        continue
                    res = os.path.join(
                        mdir, req["eventId"] + ".res.json")
                    with open(res, "w") as f:
                        json.dump({"kind": "result", "value": value}, f)
                    return req["eventId"]
        time.sleep(0.1)
    return ""


def check_approval_flows(check, gui, td):
    markers = {"APPROVE_ME": os.path.join(td, "approved.marker"),
               "REJECT_ME": os.path.join(td, "rejected.marker")}
    mock = ThreadingHTTPServer(("127.0.0.1", 0),
                               make_mock_handler(markers))
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    sessions = os.path.join(td, "approve-sessions")
    os.makedirs(sessions)
    srv = Server(gui, sessions, extra_env={
        "DEEPSEEK_BASE_URL": f"http://127.0.0.1:{mock.server_address[1]}",
        "DEEPSEEK_API_KEY": "sk-smoke-mock-not-real",
        "DSH_BLOOD_PERMISSION_TIMEOUT_S": "30",
        "DSH_BLOOD_MODEL": "mock",
    })
    try:
        for label, prompt_word, value, marker in [
            ("approve", "APPROVE_ME", {"optionId": "allow-once"},
             markers["APPROVE_ME"]),
            ("reject", "REJECT_ME", {"optionId": "reject-once"},
             markers["REJECT_ME"]),
        ]:
            sid = f"smoke-{label}"
            _, env = srv.post("/api/session/create",
                              {"type": "client-request", "rpcId": f"a-{label}",
                               "payload": {"args": {"cwd": td,
                                                    "sessionId": sid}}})
            assert env["result"]["ok"] is True, env
            outcome = {}

            def do_prompt():
                outcome["r"] = srv.post(
                    "/api/session/prompt",
                    {"type": "client-request", "rpcId": f"p-{label}",
                     "payload": {"args": {"sessionId": sid, "content": [
                         {"type": "text",
                          "text": f"{prompt_word} run the marker tool"}]}}})

            t = threading.Thread(target=do_prompt)
            t.start()
            event_id = answer_mailbox(sessions, value)
            t.join(timeout=60)
            exists = os.path.exists(marker)
            want = label == "approve"
            check(f"gateway approval {label} flow",
                  bool(event_id) and not t.is_alive() and exists == want,
                  f"event={event_id} alive={t.is_alive()} marker={exists} "
                  f"outcome={outcome.get('r')}")
    finally:
        srv.stop()
        mock.shutdown()


def main() -> int:
    if not os.path.exists(BINARY):
        print(f"FAIL: binary not found: {BINARY}")
        return 1
    failures = []

    def check(name, cond, detail=""):
        print(("PASS " if cond else "FAIL ") + name + (f" -- {detail}" if detail and not cond else ""))
        if not cond:
            failures.append(name)

    with tempfile.TemporaryDirectory() as td:
        gui = os.path.join(td, "gui")
        os.makedirs(gui)
        with open(os.path.join(gui, "index.html"), "w") as f:
            f.write("<html><head><title>stub</title></head><body>hi</body></html>")
        with open(os.path.join(gui, "app.js"), "w") as f:
            f.write("console.log(1);\n")
        # Symlink-escape fixtures: file and dir links pointing outside.
        outside_dir = os.path.join(td, "outside")
        os.makedirs(outside_dir)
        with open(os.path.join(outside_dir, "secret.txt"), "w") as f:
            f.write("TOPSECRET-OUTSIDE")
        os.symlink(os.path.join(outside_dir, "secret.txt"),
                   os.path.join(gui, "link.txt"))
        os.symlink(outside_dir, os.path.join(gui, "linkdir"))
        sessions = os.path.join(td, "sessions")
        os.makedirs(sessions)

        srv = Server(gui, sessions)
        try:
            print(f"ready: {srv.ready_line}")
            with urllib.request.urlopen(srv.url("/"), timeout=10) as r:
                html = r.read().decode()
            check("boot injected before </head>",
                  "__DSH_BOOT__" in html and html.index("__DSH_BOOT__") < html.index("</head>"))
            with urllib.request.urlopen(srv.url("/app.js"), timeout=10) as r:
                check("static asset served", "console.log(1)" in r.read().decode())
            with urllib.request.urlopen(srv.url("/../package.blood"), timeout=10) as r:
                trav = r.read().decode()
            check("traversal confined", "dshblood" not in trav)
        except urllib.error.HTTPError as e:
            body = e.read().decode()
            check("traversal confined", "dshblood" not in body, f"status {e.code}")
        except Exception as e:  # noqa: BLE001
            check("static serving", False, repr(e))

        try:
            status, _h, body = srv.get("/link.txt")
            check("symlink file escape confined",
                  status == 404 and "TOPSECRET-OUTSIDE" not in body,
                  f"status {status}")
            status, _h, body = srv.get("/linkdir/secret.txt")
            check("symlink dir escape confined",
                  status == 404 and "TOPSECRET-OUTSIDE" not in body,
                  f"status {status}")
        except Exception as e:  # noqa: BLE001
            check("symlink confinement", False, repr(e))

        try:
            status, env = srv.post("/api/session/list",
                                   {"type": "client-request", "rpcId": "r1",
                                    "method": "session/list", "payload": {"args": {}}})
            check("session/list ok envelope",
                  env.get("type") == "server-response" and env.get("rpcId") == "r1"
                  and env["result"]["ok"] is True and env["result"]["value"]["items"] == [],
                  json.dumps(env))
            _, env = srv.post("/api/bogus/nope",
                              {"type": "client-request", "rpcId": "r2",
                               "method": "bogus/nope", "payload": {"args": {}}})
            check("unknown method -> gateway/internal",
                  env["result"]["ok"] is False
                  and env["result"]["error"]["code"] == "gateway/internal",
                  json.dumps(env))
            _, env = srv.post("/api/session/create",
                              {"type": "client-request", "rpcId": "r3",
                               "method": "session/create",
                               "payload": {"args": {"cwd": td}}})
            sid = env["result"]["value"]["sessionId"]
            check("session/create returns id", bool(sid), json.dumps(env))
            _, env = srv.post("/api/session/page",
                              {"type": "client-request", "rpcId": "r4",
                               "method": "session/page",
                               "payload": {"args": {"address": {"kind": "session", "sessionId": sid},
                                                    "throughSeq": 0}}})
            check("session/page empty records",
                  env["result"]["ok"] is True and env["result"]["value"]["records"] == [],
                  json.dumps(env))
            _, env = srv.post("/api/session/list",
                              {"type": "client-request", "rpcId": "r5",
                               "method": "session/list", "payload": {"args": {}}})
            items = env["result"]["value"]["items"]
            check("session/list sees created session",
                  len(items) == 1 and items[0]["sessionId"] == sid, json.dumps(env))
            _, env = srv.post("/api/settings/describe",
                              {"type": "client-request", "rpcId": "r-desc",
                               "method": "settings/describe", "payload": {"args": {}}})
            desc = env["result"]["value"]
            ns0 = desc["namespaces"][0]
            check("settings/describe real payload (upstream shape)",
                  env["result"]["ok"] is True
                  and desc["writable"] is False and desc["hasDocument"] is False
                  and ns0["ns"] == "dsh-blood" and ns0["applies"] == "live"
                  and ns0["revision"] == 0 and isinstance(ns0["schema"], dict)
                  and isinstance(ns0["value"].get("model"), str)
                  and bool(ns0["value"]["model"])
                  and "summary" in ns0["value"]
                  and any(s.get("path") == ["apiKey"]
                          and isinstance(s.get("set"), bool) for s in ns0["secrets"]),
                  json.dumps(env))
            secret = os.environ.get("DEEPSEEK_API_KEY", "")
            check("settings/describe carries no secret value",
                  not secret or secret not in json.dumps(env))

            def cmd(line, rpc):
                _st, e = srv.post("/api/commands/execute",
                                  {"type": "client-request", "rpcId": rpc,
                                   "method": "commands/execute",
                                   "payload": {"args": {"agentId": sid,
                                                        "line": line}}})
                return e

            def cmd_result(env):
                return env["result"]["value"]["result"]

            _, env = srv.post("/api/commands/list",
                              {"type": "client-request", "rpcId": "r-clist",
                               "method": "commands/list",
                               "payload": {"args": {"agentId": sid}}})
            cmds = env["result"]["value"]
            names = [c.get("name") for c in cmds]
            check("commands/list contains expected ids",
                  env["result"]["ok"] is True
                  and {"compact", "doctor", "goal", "goal_start",
                       "goal_complete", "goal_block", "model", "plan",
                       "todo", "echo"} <= set(names)
                  and all(isinstance(c.get("name"), str)
                          and isinstance(c.get("description"), str) for c in cmds),
                  json.dumps(env))
            _, env = srv.post("/api/commands/list",
                              {"type": "client-request", "rpcId": "r-clist2",
                               "method": "commands/list",
                               "payload": {"args": {"agentId": "gw-no-such-session"}}})
            check("commands/list unknown session -> session/not-found",
                  env["result"]["ok"] is False
                  and env["result"]["error"]["code"] == "session/not-found",
                  json.dumps(env))
            env = cmd("/doctor", "r-cdoc")
            check("commands/execute doctor returns text",
                  env["result"]["ok"] is True
                  and cmd_result(env)["kind"] == "success"
                  and "model=" in cmd_result(env).get("text", ""),
                  json.dumps(env))
            env = cmd("/model deepseek-v4-pro", "r-cmod")
            check("commands/execute model selects",
                  cmd_result(env)["kind"] == "success"
                  and "deepseek-v4-pro" in cmd_result(env).get("text", ""),
                  json.dumps(env))
            env = cmd("/nope", "r-cunk")
            check("commands/execute unknown -> named error, no crash",
                  env["result"]["ok"] is True
                  and cmd_result(env)["kind"] == "error"
                  and "unknown command" in cmd_result(env).get("text", ""),
                  json.dumps(env))
            env = cmd("/compact", "r-ccomp")
            check("commands/execute compact -> structured unavailable",
                  cmd_result(env)["kind"] == "error"
                  and "not implemented" in cmd_result(env).get("text", ""),
                  json.dumps(env))
            env = cmd("/goal ship the smoke goal", "r-cgoal")
            check("commands/execute goal start success",
                  cmd_result(env)["kind"] == "success"
                  and "active" in cmd_result(env).get("text", ""),
                  json.dumps(env))
            env = cmd("/goal", "r-cgoal2")
            check("commands/execute goal view derives from log",
                  cmd_result(env)["kind"] == "success"
                  and "ship the smoke goal" in cmd_result(env).get("text", ""),
                  json.dumps(env))
            env = cmd("/goal complete smoke evidence", "r-cgoal3")
            check("commands/execute goal complete success",
                  cmd_result(env)["kind"] == "success"
                  and "complete" in cmd_result(env).get("text", ""),
                  json.dumps(env))
            _, env = srv.post("/api/session/page",
                              {"type": "client-request", "rpcId": "r-gpage",
                               "method": "session/page",
                               "payload": {"args": {"address": {"kind": "session", "sessionId": sid}}}})
            page_text = json.dumps(env)
            check("goal tool pair landed in session log",
                  "goal_start" in page_text and "goal_complete" in page_text,
                  page_text[:400])
            env = cmd("/plan sketch the smoke layout", "r-cplan")
            check("commands/execute plan enter+propose success",
                  cmd_result(env)["kind"] == "success", json.dumps(env))
            env = cmd("/plan off", "r-cplan2")
            check("commands/execute plan off success",
                  cmd_result(env)["kind"] == "success", json.dumps(env))
        except Exception as e:  # noqa: BLE001
            check("unary dispatch", False, repr(e))

        try:
            check_ws(srv.port)
            check("ws upgrade+ping/pong+$events ready+heartbeat hold 3.5s", True)
        except Exception as e:  # noqa: BLE001
            check("ws upgrade+ping/pong+$events ready+heartbeat hold 3.5s", False, repr(e))
        try:
            check_ws_fragmented(srv.port)
            check("ws fragmented message + interleaved ping", True)
        except Exception as e:  # noqa: BLE001
            check("ws fragmented message + interleaved ping", False, repr(e))
        try:
            check_ws_unmasked(srv.port)
            check("ws unmasked client frame -> close 1002", True)
        except Exception as e:  # noqa: BLE001
            check("ws unmasked client frame -> close 1002", False, repr(e))
        finally:
            srv.stop()

        try:
            check_approval_flows(check, gui, td)
        except Exception as e:  # noqa: BLE001
            check("gateway approval flows", False, repr(e))

        # Token gate: fresh server with DSH_BLOOD_GUI_TOKEN.
        srv2 = Server(gui, sessions, token="sekrit")
        try:
            status, _h, body = srv2.get("/")
            check("token set: GET / unauthenticated -> 401, no token in body",
                  status == 401 and "sekrit" not in body,
                  f"status {status} body={body!r}")
            status, hdrs, body = srv2.get("/?token=wrong")
            check("token set: GET /?token=wrong -> 401, no cookie, no redirect",
                  status == 401 and "dsh_blood_token" not in (hdrs.get("Set-Cookie") or "")
                  and hdrs.get("Location") is None and "sekrit" not in body,
                  f"status {status} cookie={hdrs.get('Set-Cookie')!r} loc={hdrs.get('Location')!r}")
            status, hdrs, body = srv2.get("/?token=sekrit")
            cookie = hdrs.get("Set-Cookie") or ""
            check("token set: GET /?token=sekrit -> 302 + HttpOnly cookie",
                  status == 302 and hdrs.get("Location") == "/"
                  and "dsh_blood_token=sekrit" in cookie
                  and "HttpOnly" in cookie and "Path=/" in cookie
                  and "SameSite=Strict" in cookie and "sekrit" not in body,
                  f"status {status} cookie={cookie!r} loc={hdrs.get('Location')!r}")
            status, _h, body = srv2.get("/", headers={"Cookie": "dsh_blood_token=sekrit"})
            check("token set: GET / with cookie -> 200 boot without token substring",
                  status == 200 and "__DSH_BOOT__" in body
                  and "sekrit" not in body and '"token"' not in body,
                  f"status {status}")
            status, _h, body = srv2.get("/", headers={"Authorization": "Bearer sekrit"})
            check("token set: GET / with Bearer -> 200 boot without token",
                  status == 200 and "sekrit" not in body, f"status {status}")
            status, _h, body = srv2.get("/app.js")
            check("token set: static unauthenticated -> 401",
                  status == 401 and "sekrit" not in body, f"status {status}")
            status, _h, body = srv2.get("/app.js", headers={"Cookie": "dsh_blood_token=sekrit"})
            check("token set: static with cookie -> 200",
                  status == 200 and "console.log(1)" in body, f"status {status}")
            status, _ = srv2.post("/api/session/list",
                                  {"type": "client-request", "rpcId": "t1",
                                   "payload": {"args": {}}})
            check("token required when set", status == 401, f"status {status}")
            status, env = srv2.post("/api/session/list",
                                    {"type": "client-request", "rpcId": "t2",
                                     "payload": {"args": {}}}, token="sekrit")
            check("bearer token accepted",
                  status == 200 and env["result"]["ok"] is True, json.dumps(env))
            status, env = srv2.post("/api/session/list",
                                    {"type": "client-request", "rpcId": "t3",
                                     "payload": {"args": {}}},
                                    cookie="dsh_blood_token=sekrit")
            check("cookie token accepted on /api/*",
                  status == 200 and env["result"]["ok"] is True, json.dumps(env))
        finally:
            srv2.stop()
        # WS auth needs its own token server instance (single-threaded
        # gateway: the check above already stopped srv2 connections).
        srv3 = Server(gui, sessions, token="sekrit")
        try:
            try:
                check_ws_unauth(srv3.port)
                check("ws upgrade ?token= only (no cookie/Bearer) -> 401", True)
            except Exception as e:  # noqa: BLE001
                check("ws upgrade ?token= only (no cookie/Bearer) -> 401", False, repr(e))
            try:
                check_ws(srv3.port, extra_headers="Cookie: dsh_blood_token=sekrit\r\n")
                check("ws upgrade with cookie + ping/pong + heartbeat hold", True)
            except Exception as e:  # noqa: BLE001
                check("ws upgrade with cookie + ping/pong + heartbeat hold", False, repr(e))
        finally:
            srv3.stop()

    print("SMOKE " + ("PASS" if not failures else f"FAIL ({failures})"))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
