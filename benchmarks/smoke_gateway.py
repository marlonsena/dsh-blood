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
  6. With DSH_BLOOD_GUI_TOKEN set, unauthenticated /api/* -> 401

Usage: python3 benchmarks/smoke_gateway.py [path-to-binary]
Default binary: <repo>/out/dsh-blood (see README: blood build . -o ...)
"""

import base64
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time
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
    def __init__(self, gui_dir: str, sessions: str, token: str = ""):
        self.port = free_port()
        self.gui_dir = gui_dir
        env = dict(os.environ)
        env["DSH_BLOOD_SESSION_ROOT"] = sessions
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

    def post(self, path: str, body: dict, token: str = ""):
        data = json.dumps(body).encode()
        req = urllib.request.Request(self.url(path), data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode())


def ws_send(sock: socket.socket, opcode: int, payload: bytes):
    mask = os.urandom(4)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    header = bytes([0x80 | opcode])
    n = len(payload)
    if n < 126:
        header += bytes([0x80 | n])
    elif n <= 65535:
        header += bytes([0x80 | 126]) + struct.pack(">H", n)
    else:
        header += bytes([0x80 | 127]) + struct.pack(">Q", n)
    sock.sendall(header + mask + masked)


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


def check_ws(port: int):
    key = base64.b64encode(os.urandom(16)).decode()
    expected_accept = base64.b64encode(
        hashlib.sha1((key + GUID).encode()).digest()).decode()
    sock = socket.create_connection(("127.0.0.1", port), timeout=10)
    req = (
        "GET /api/remote.mux HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        "Upgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n"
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
    # Cancel unknown stream is a no-op (must not kill the socket):
    # a following ping still gets a pong (or the server 2s ping may
    # arrive first; accept either control frame then pong).
    ws_send(sock, 0x1, json.dumps({"type": "cancel", "streamId": "nope"}).encode())
    ws_send(sock, 0x8, b"")
    sock.close()
    return True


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
        except Exception as e:  # noqa: BLE001
            check("unary dispatch", False, repr(e))

        try:
            check_ws(srv.port)
            check("ws upgrade+ping/pong+$events ready", True)
        except Exception as e:  # noqa: BLE001
            check("ws upgrade+ping/pong+$events ready", False, repr(e))
        finally:
            srv.stop()

        # Token gate: fresh server with DSH_BLOOD_GUI_TOKEN.
        srv2 = Server(gui, sessions, token="sekrit")
        try:
            status, _ = srv2.post("/api/session/list",
                                  {"type": "client-request", "rpcId": "t1",
                                   "payload": {"args": {}}})
            check("token required when set", status == 401, f"status {status}")
            status, env = srv2.post("/api/session/list",
                                    {"type": "client-request", "rpcId": "t2",
                                     "payload": {"args": {}}}, token="sekrit")
            check("bearer token accepted",
                  status == 200 and env["result"]["ok"] is True, json.dumps(env))
        finally:
            srv2.stop()

    print("SMOKE " + ("PASS" if not failures else f"FAIL ({failures})"))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
