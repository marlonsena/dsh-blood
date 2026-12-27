#!/usr/bin/env python3
"""End-to-end exercise of the Typert gateway (single-thread v1).

Starts a fresh `dsh-blood serve` against a loopback mock SSE provider
and a temp GUI stub, then drives the real HTTP + WS surface:

  1. serve ready line
  2. GET / unauthenticated -> 401, token value absent from body
  3. GET /?token=wrong -> 401 no cookie; GET /?token=<t> -> 302 +
     HttpOnly cookie; GET / with cookie -> 200, boot JSON has
     workspaceId and NO token field/value
  4. POST /api/session/list (cookie) -> ok envelope, items array
  5. session/create, WS session/follow snapshot BEFORE the prompt,
     then session/prompt: the mock SSE (delayed chunks) tool-calls
     bash `touch <marker1>`; the gateway consult parks on the mailbox
     <session_root>/.approvals/*.req.json. DURING the park this script
     probes, on separate connections, live WS follow and the unary
     $events/result RPC (expected to block: single-thread accept
     loop; recorded as a documented limitation with timing evidence,
     never faked as PASS). An external watchdog then writes the
     .res.json allow-once, the tool runs, marker1 appears, prompt
     returns, and the queued WS follow snapshot is read after.
  6. Reject path: second prompt, watchdog writes reject-once ->
     marker2 NOT created and the session page shows the rejection.
  7. SIGTERM the gateway: prompt exit, no orphan processes.

Exit code: 0 when every hard check passes (documented single-thread
limitations are reported separately), 1 on a hard failure.

Usage: python3 benchmarks/exercise_gateway.py [path-to-binary]
Env knobs: EXERCISE_ROOT (default /tmp/exercise-gateway).
Artifacts (markers, sessions, gui) stay under EXERCISE_ROOT.
"""

import base64
import hashlib
import json
import os
import re
import select
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BINARY = sys.argv[1] if len(sys.argv) > 1 else os.path.join(REPO, "out", "dsh-blood")
TOKEN = "test-token-123"
ROOT = os.environ.get("EXERCISE_ROOT", "/tmp/exercise-gateway")
SESSIONS = os.path.join(ROOT, "sessions")
GUI = os.path.join(ROOT, "gui")
WORK = os.path.join(ROOT, "work")
MARKER1 = os.path.join(WORK, "approved.marker")
MARKER2 = os.path.join(WORK, "rejected.marker")
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
         "prompt_cache_hit_tokens": 0}

RESULTS = []        # hard checks: {step, name, ok, detail}
LIMITATIONS = []    # documented FAILs (single-thread v1), with evidence


def check(step, name, cond, detail=""):
    RESULTS.append({"step": step, "name": name, "ok": bool(cond), "detail": detail})
    print(("PASS " if cond else "FAIL ") + f"[{step}] {name}"
          + (f" -- {detail}" if detail and not cond else ""), flush=True)


def limitation(name, evidence):
    LIMITATIONS.append({"name": name, "evidence": evidence})
    print(f"FAIL(documented limitation) {name} -- {evidence}", flush=True)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# ---------------------------------------------------------------- mock SSE

def sse_chunk(delta, finish=None, usage=None):
    chunk = {"id": "chatcmpl-exercise", "object": "chat.completion.chunk",
             "created": 0, "model": "mock",
             "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    if usage is not None:
        chunk["usage"] = usage
    return chunk


class MockState:
    def __init__(self):
        self.lock = threading.Lock()
        self.requests = 0
        self.tool_calls = 0
        self.tool_results = []

    def next_action(self, has_tool, tool_text):
        """Odd (tool-less) requests tool-call bash touch <markerN> in
        order; requests carrying a tool result answer final text that
        echoes the tool result. Prompt content is ignored on purpose."""
        with self.lock:
            self.requests += 1
            n = self.requests
            if has_tool:
                self.tool_results.append(tool_text)
        if has_tool:
            final = f"mock final after tool result: {tool_text.strip()[:160]}"
            half = max(1, len(final) // 2)
            return [sse_chunk({"content": final[:half]}),
                    sse_chunk({"content": final[half:]}, finish="stop",
                              usage=USAGE)]
        with self.lock:
            self.tool_calls += 1
            k = self.tool_calls
        marker = MARKER1 if k == 1 else MARKER2
        args = json.dumps({"command": f"touch {marker}",
                           "description": "exercise approval marker"})
        return [sse_chunk({"tool_calls": [{
                            "index": 0, "id": f"call_exercise_{k}",
                            "type": "function",
                            "function": {"name": "bash", "arguments": ""}}]}),
                sse_chunk({"tool_calls": [{
                            "index": 0, "function": {"arguments": args}}]}),
                sse_chunk({}, finish="tool_calls", usage=USAGE)]


STATE = MockState()


class MockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"  # close-delimited body; curl reads EOF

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
            self.send_response(404)
            self.send_header("Content-Length", "9")
            self.end_headers()
            self.wfile.write(b"not found")
            return
        has_tool, tool_text = False, ""
        for msg in body.get("messages") or []:
            if isinstance(msg, dict) and msg.get("role") == "tool":
                has_tool = True
                tool_text = str(msg.get("content") or "")
        chunks = STATE.next_action(has_tool, tool_text)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        # Delayed chunks on purpose: a follow-stream (if it were live)
        # and the transport's incremental SSE reader both get time to
        # observe partial delivery instead of one instant blob.
        for c in chunks:
            self.wfile.write(("data: " + json.dumps(c) + "\n\n").encode())
            self.wfile.flush()
            time.sleep(0.35)
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


# ---------------------------------------------------------------- HTTP/WS client

def http_req(port, method, path, body=None, headers=None, timeout=10):
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, hdrs, newurl):
            return None
    opener = urllib.request.build_opener(NoRedirect)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, r.headers, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode("utf-8", "replace")


def rpc(port, method, rpc_id, args, cookie, timeout=30):
    status, _h, body = http_req(
        port, "POST", f"/api/{method}",
        {"type": "client-request", "rpcId": rpc_id, "payload": {"args": args}},
        headers={"Cookie": cookie}, timeout=timeout)
    return status, json.loads(body)


def ws_send(sock, opcode, payload):
    mask = os.urandom(4)
    body = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    header = bytes([0x80 | opcode])
    n = len(payload)
    if n < 126:
        header += bytes([0x80 | n])
    elif n <= 65535:
        header += bytes([0x80 | 126]) + struct.pack(">H", n)
    else:
        header += bytes([0x80 | 127]) + struct.pack(">Q", n)
    sock.sendall(header + mask + body)


def ws_recv_frame(sock):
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


def ws_upgrade(port, cookie, timeout=10):
    """Returns (sock, head_bytes) after the 101 head, or raises."""
    key = base64.b64encode(os.urandom(16)).decode()
    expected = base64.b64encode(
        hashlib.sha1((key + GUID).encode()).digest()).decode()
    sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    sock.settimeout(timeout)
    req = ("GET /api/remote.mux HTTP/1.1\r\n"
           f"Host: 127.0.0.1:{port}\r\n"
           "Upgrade: websocket\r\nConnection: Upgrade\r\n"
           f"Sec-WebSocket-Key: {key}\r\n"
           "Sec-WebSocket-Version: 13\r\n"
           f"Cookie: {cookie}\r\n\r\n")
    sock.sendall(req.encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            raise RuntimeError("WS upgrade closed early")
        buf += chunk
    head, rest = buf.split(b"\r\n\r\n", 1)
    assert b"101" in head.split(b"\r\n")[0], head
    assert f"Sec-WebSocket-Accept: {expected}".encode() in head, head
    assert not rest, rest
    return sock


def ws_read_item(sock, want_stream, timeout=10):
    """Read frames (answering pings) until a text item for want_stream."""
    sock.settimeout(timeout)
    deadline = time.time() + timeout
    while time.time() < deadline:
        opcode, payload = ws_recv_frame(sock)
        if opcode == 0x9:
            ws_send(sock, 0xA, payload)
            continue
        if opcode == 0x8:
            raise RuntimeError(f"server closed WS: {payload!r}")
        if opcode == 0x1:
            msg = json.loads(payload.decode())
            if msg.get("streamId") == want_stream:
                return msg
    raise TimeoutError(f"no item for stream {want_stream}")


def ws_open_follow(port, cookie, sid, stream_id, timeout=10):
    sock = ws_upgrade(port, cookie, timeout=timeout)
    frame = {"type": "open", "streamId": stream_id,
             "endpoint": "session/follow",
             "payload": {"args": {"request": {
                 "address": {"kind": "session", "sessionId": sid}}}}}
    ws_send(sock, 0x1, json.dumps(frame).encode())
    return sock, ws_read_item(sock, stream_id, timeout=timeout)


def raw_post(port, path, body_dict, cookie, timeout):
    """One raw HTTP POST on a fresh socket; returns (elapsed, response
    text or '' on timeout, timed_out). Used to probe liveness DURING a
    parked prompt without urllib timeout-retry ambiguity."""
    body = json.dumps(body_dict).encode()
    req = (f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
           "Content-Type: application/json\r\n"
           f"Content-Length: {len(body)}\r\nCookie: " + cookie + "\r\n"
           "Connection: close\r\n\r\n").encode() + body
    sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    sock.settimeout(timeout)
    t0 = time.time()
    try:
        sock.sendall(req)
        data = b""
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
        return time.time() - t0, data.decode("utf-8", "replace"), False
    except (socket.timeout, TimeoutError):
        return time.time() - t0, "", True
    finally:
        sock.close()


# ---------------------------------------------------------------- mailbox watchdog

def wait_req(seen_ids, timeout=20):
    """Poll <sessions>/.approvals for a .req.json not in seen_ids.
    Returns (event_id, req_dict) or ('', {})."""
    mdir = os.path.join(SESSIONS, ".approvals")
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.isdir(mdir):
            for name in sorted(os.listdir(mdir)):
                if name.endswith(".req.json"):
                    try:
                        with open(os.path.join(mdir, name)) as f:
                            req = json.load(f)
                    except (ValueError, OSError):
                        continue
                    if req.get("eventId") and req["eventId"] not in seen_ids:
                        return req["eventId"], req
        time.sleep(0.1)
    return "", {}


def answer_mailbox(event_id, value):
    mdir = os.path.join(SESSIONS, ".approvals")
    path = os.path.join(mdir, event_id + ".res.json")
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"kind": "result", "value": value}, f)
    os.replace(tmp, path)  # atomic publish: consult never reads a torn file


def page_text(port, sid, cookie):
    _st, env = rpc(port, "session/page", "pg",
                   {"address": {"kind": "session", "sessionId": sid}},
                   cookie, timeout=15)
    return env


def orphans_for(gw_pid, gw_port):
    """Direct children of our gateway pid, plus any OTHER process
    still running OUR gateway instance (matched by our unique port).
    Scoped on purpose: unrelated serve processes from other runs on
    the same machine are not this exercise's orphans."""
    bad = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmd = f.read().decode("utf-8", "replace").replace("\x00", " ")
            with open(f"/proc/{pid}/stat") as f:
                ppid = int(f.read().rsplit(") ", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        if ppid == gw_pid:
            bad.append(f"child pid={pid}: {cmd.strip()[:120]}")
        elif BINARY in cmd and "serve" in cmd and f"--port {gw_port}" in cmd:
            bad.append(f"gateway pid={pid}: {cmd.strip()[:120]}")
    return bad


# ---------------------------------------------------------------- main

def main() -> int:
    if not os.path.exists(BINARY):
        print(f"FAIL: binary not found: {BINARY}")
        return 1
    # Fresh exercise root (also proves gateway creates what it needs).
    if os.path.isdir(ROOT):
        shutil.rmtree(ROOT)
    os.makedirs(GUI)
    os.makedirs(WORK)
    os.makedirs(SESSIONS)
    with open(os.path.join(GUI, "index.html"), "w") as f:
        # boot_inject inserts its <script> right before </head>; no
        # source placeholder is required by gateway.blood.
        f.write("<html><head><title>exercise stub</title></head>"
                "<body>exercise</body></html>")

    mock = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
    mock_port = mock.server_address[1]
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    gw_port = free_port()
    env = dict(os.environ)
    env.update({
        "DEEPSEEK_API_KEY": "fake-test-key",
        "DEEPSEEK_BASE_URL": f"http://127.0.0.1:{mock_port}",
        "DSH_BLOOD_MODEL": "mock",
        "DSH_BLOOD_SESSION_ROOT": SESSIONS,
        "DSH_BLOOD_GUI_TOKEN": TOKEN,
        "DSH_BLOOD_GUI_DIR": GUI,
        "DSH_BLOOD_PERMISSION_TIMEOUT_S": "20",
    })
    proc = subprocess.Popen(
        [BINARY, "serve", "--port", str(gw_port), "--host", "127.0.0.1",
         "--gui-dir", GUI],
        cwd=REPO, env=env, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True)
    gw_out = []
    cookie = ""
    sid = ""
    gw_exit = None
    try:
        # ---- 1. ready line
        ready = ""
        for _ in range(50):
            line = proc.stdout.readline()
            if not line:
                break
            gw_out.append(line)
            if "listening" in line:
                ready = line.strip()
                break
        check(1, "serve prints ready line", "listening" in ready
              and f"127.0.0.1:{gw_port}" in ready, ready or "".join(gw_out)[-200:])
        check(1, "ready line / argv carry no token",
              TOKEN not in ready and TOKEN not in " ".join(proc.args))

        # ---- 2. unauthenticated GET /
        status, _h, body = http_req(gw_port, "GET", "/")
        check(2, "GET / unauthenticated -> 401", status == 401, f"status={status}")
        check(2, "401 body does not contain token value", TOKEN not in body,
              body[:120])

        # ---- 3. token exchange + boot
        status, hdrs, body = http_req(gw_port, "GET", "/?token=wrong")
        check(3, "GET /?token=wrong -> 401, no cookie, no redirect",
              status == 401 and "dsh_blood_token" not in (hdrs.get("Set-Cookie") or "")
              and hdrs.get("Location") is None and TOKEN not in body,
              f"status={status} set-cookie={hdrs.get('Set-Cookie')!r} "
              f"location={hdrs.get('Location')!r}")
        status, hdrs, body = http_req(gw_port, "GET", f"/?token={TOKEN}")
        set_cookie = hdrs.get("Set-Cookie") or ""
        cookie = set_cookie.split(";")[0] if set_cookie else ""
        check(3, "GET /?token=<t> -> 302 + HttpOnly cookie",
              status == 302 and hdrs.get("Location") == "/"
              and cookie == f"dsh_blood_token={TOKEN}"
              and "HttpOnly" in set_cookie and "Path=/" in set_cookie
              and "SameSite=Strict" in set_cookie and TOKEN not in body,
              f"status={status} set-cookie={set_cookie!r} loc={hdrs.get('Location')!r}")
        status, _h, body = http_req(gw_port, "GET", "/",
                                    headers={"Cookie": cookie})
        m = re.search(r"Object\.assign\((\{.*?\}),window\.__DSH_BOOT__", body)
        boot = {}
        if m:
            try:
                boot = json.loads(m.group(1))
            except ValueError:
                boot = {}
        check(3, "GET / with cookie -> 200, boot before </head>",
              status == 200 and "__DSH_BOOT__" in body
              and body.index("__DSH_BOOT__") < body.index("</head>"),
              f"status={status}")
        check(3, "boot JSON has workspaceId, NO token field, no token value",
              boot.get("workspaceId") == "default" and "token" not in boot
              and TOKEN not in body and '"token":' not in body
              and boot.get("apiBase", "").startswith("http://127.0.0.1:"),
              f"boot={boot!r}")

        # ---- 4. session/list with cookie
        status, env_resp = rpc(gw_port, "session/list", "l1", {}, cookie)
        items = ((env_resp.get("result") or {}).get("value") or {}).get("items")
        check(4, "session/list with cookie -> ok envelope + items array",
              status == 200 and env_resp.get("type") == "server-response"
              and env_resp.get("rpcId") == "l1"
              and (env_resp.get("result") or {}).get("ok") is True
              and isinstance(items, list),
              json.dumps(env_resp)[:300])
        status, _h, _b = http_req(gw_port, "POST", "/api/session/list",
                                  {"type": "client-request", "rpcId": "x",
                                   "payload": {"args": {}}})
        check(4, "session/list without cookie -> 401", status == 401,
              f"status={status}")

        # ---- 5. create + follow-before + prompt approve
        _st, env_resp = rpc(gw_port, "session/create", "c1",
                            {"cwd": WORK, "sessionId": "exercise-s1"}, cookie)
        sid = (((env_resp.get("result") or {}).get("value") or {})
               .get("sessionId") or "")
        check(5, "session/create -> id", sid == "exercise-s1",
              json.dumps(env_resp)[:300])

        # WS follow snapshot BEFORE any prompt (gateway idle).
        try:
            wsock, snap = ws_open_follow(gw_port, cookie, sid, "follow-pre")
            val = snap.get("value") or {}
            check(5, "WS session/follow snapshot before prompt (idle gateway)",
                  snap.get("type") == "item" and val.get("type") == "snapshot"
                  and val.get("records") == [],
                  json.dumps(snap)[:300])
            wsock.close()
        except Exception as e:  # noqa: BLE001
            check(5, "WS session/follow snapshot before prompt (idle gateway)",
                  False, repr(e))

        outcome = {}

        def do_prompt1():
            try:
                outcome["r"] = rpc(gw_port, "session/prompt", "p1",
                                   {"sessionId": sid, "content": [
                                       {"type": "text",
                                        "text": f"touch {MARKER1} please"}]},
                                   cookie, timeout=60)
            except Exception as e:  # noqa: BLE001
                outcome["e"] = repr(e)

        pt = threading.Thread(target=do_prompt1)
        pt.start()
        event_id, req = wait_req(set(), timeout=20)
        check(5, "consult parks on mailbox: .req.json appears",
              bool(event_id) and req.get("tool") == "bash"
              and bool(req.get("toolCallId")) and len(req.get("options") or []) == 2,
              f"event={event_id} req={json.dumps(req)[:300]}")
        seen = {event_id} if event_id else set()

        # --- probes DURING the park (separate connections).
        queued_ws = None
        probe_evidence = {}
        if event_id:
            # Probe A: WS upgrade + session/follow open during prompt.
            try:
                qsock = socket.create_connection(("127.0.0.1", gw_port), timeout=3)
                qsock.settimeout(3)
                key = base64.b64encode(os.urandom(16)).decode()
                qsock.sendall((
                    "GET /api/remote.mux HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{gw_port}\r\n"
                    "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                    f"Sec-WebSocket-Key: {key}\r\n"
                    "Sec-WebSocket-Version: 13\r\n"
                    f"Cookie: {cookie}\r\n\r\n").encode())
                frame = {"type": "open", "streamId": "follow-during",
                         "endpoint": "session/follow",
                         "payload": {"args": {"request": {
                             "address": {"kind": "session",
                                         "sessionId": sid}}}}}
                ws_send(qsock, 0x1, json.dumps(frame).encode())
                t0 = time.time()
                try:
                    data = qsock.recv(4096)
                    probe_evidence["ws_follow_3s"] = (
                        f"recv {len(data)}B in {time.time()-t0:.2f}s: "
                        f"{data[:60]!r}")
                    queued_ws = qsock if data else None
                    if not data:
                        qsock.close()
                except (socket.timeout, TimeoutError):
                    probe_evidence["ws_follow_3s"] = (
                        f"no bytes within {time.time()-t0:.2f}s (TCP queued "
                        "in backlog, no 101)")
                    queued_ws = qsock
            except Exception as e:  # noqa: BLE001
                probe_evidence["ws_follow_3s"] = f"error {e!r}"
            # Probe B: live $events/result answer during prompt.
            elapsed, resp, timed_out = raw_post(
                gw_port, "/api/$events/result",
                {"type": "client-request", "rpcId": "live1",
                 "payload": {"args": {"clientId": "exercise",
                                       "eventId": event_id,
                                       "outcome": {"kind": "result",
                                                   "value": {"optionId": "allow-once"}}}}},
                cookie, timeout=3)
            probe_evidence["events_result_3s"] = (
                f"timed_out={timed_out} elapsed={elapsed:.2f}s resp={resp[:80]!r}")
            # Probe C: plain unary list during prompt.
            elapsed, resp, timed_out = raw_post(
                gw_port, "/api/session/list",
                {"type": "client-request", "rpcId": "live2",
                 "payload": {"args": {}}}, cookie, timeout=2)
            probe_evidence["unary_list_2s"] = (
                f"timed_out={timed_out} elapsed={elapsed:.2f}s resp={resp[:80]!r}")
            for k, v in probe_evidence.items():
                print(f"  probe-during-prompt {k}: {v}", flush=True)
            limitation(
                "live WS follow + $events/result + unary during parked prompt",
                "; ".join(f"{k}={v}" for k, v in probe_evidence.items())
                + " | single-thread accept loop serves prompt inline "
                  "(gateway.blood header); mailbox outside process is the seam")

        # External watchdog answer: allow-once via mailbox file.
        if event_id:
            answer_mailbox(event_id, {"optionId": "allow-once"})
        pt.join(timeout=60)
        prompt_env = (outcome.get("r") or (None, {}))[1]
        check(5, "prompt (approve) returns accepted/mailbox envelope",
              not pt.is_alive() and "e" not in outcome
              and ((prompt_env.get("result") or {}).get("value") or {})
              .get("approvalsMode") == "mailbox",
              f"alive={pt.is_alive()} outcome={json.dumps(outcome)[:300]}")
        check(5, "approved bash tool created marker1",
              os.path.exists(MARKER1), MARKER1)
        check(5, "mock saw delayed-chunk tool flow (2 requests for prompt 1)",
              STATE.requests >= 2 and STATE.tool_calls >= 1
              and any("mock final" not in t for t in STATE.tool_results)
              is not None and len(STATE.tool_results) >= 1,
              f"requests={STATE.requests} tool_calls={STATE.tool_calls} "
              f"tool_results={STATE.tool_results!r}"[:300])

        # Queued WS follow now (gateway free): handshake + snapshot
        # with the completed turn's records. Close it right after so
        # the single-thread loop is free for page calls.
        if queued_ws is not None:
            try:
                queued_ws.settimeout(8)
                buf = b""
                while b"\r\n\r\n" not in buf:
                    chunk = queued_ws.recv(4096)
                    if not chunk:
                        raise RuntimeError("queued WS closed before 101")
                    buf += chunk
                head = buf.split(b"\r\n\r\n")[0]
                snap2 = ws_read_item(queued_ws, "follow-during", timeout=8)
                val2 = snap2.get("value") or {}
                recs = json.dumps(val2.get("records") or [])
                check(5, "queued WS follow answered AFTER prompt (snapshot has turn)",
                      b"101" in head.split(b"\r\n")[0] and MARKER1 in recs,
                      f"head={head[:80]!r} records={recs[:300]}")
            except Exception as e:  # noqa: BLE001
                check(5, "queued WS follow answered AFTER prompt (snapshot has turn)",
                      False, repr(e))
            finally:
                try:
                    ws_send(queued_ws, 0x8, b"")
                except OSError:
                    pass
                queued_ws.close()
                time.sleep(0.3)  # let serve_ws see EOF and return

        env_page = page_text(gw_port, sid, cookie)
        page_blob = json.dumps(((env_page.get("result") or {}).get("value") or {})
                               .get("records") or [])
        check(5, "session/page shows tool call + result (marker path)",
              MARKER1 in page_blob and "(no output)" in page_blob,
              page_blob[-600:])

        # ---- 6. reject path (second prompt, same session)
        outcome2 = {}

        def do_prompt2():
            try:
                outcome2["r"] = rpc(gw_port, "session/prompt", "p2",
                                    {"sessionId": sid, "content": [
                                        {"type": "text",
                                         "text": f"touch {MARKER2} please"}]},
                                    cookie, timeout=60)
            except Exception as e:  # noqa: BLE001
                outcome2["e"] = repr(e)

        pt2 = threading.Thread(target=do_prompt2)
        pt2.start()
        event2, req2 = wait_req(seen, timeout=20)
        check(6, "second consult parks with a NEW eventId",
              bool(event2) and event2 != event_id and req2.get("tool") == "bash",
              f"event2={event2} req={json.dumps(req2)[:200]}")
        if event2:
            answer_mailbox(event2, {"optionId": "reject-once"})
            seen.add(event2)
        pt2.join(timeout=60)
        check(6, "reject prompt returns (not parked forever)",
              not pt2.is_alive() and "e" not in outcome2,
              f"alive={pt2.is_alive()} outcome={json.dumps(outcome2)[:200]}")
        check(6, "rejected bash tool did NOT create marker2",
              not os.path.exists(MARKER2), MARKER2)
        env_page2 = page_text(gw_port, sid, cookie)
        page2_blob = json.dumps(((env_page2.get("result") or {}).get("value") or {})
                                .get("records") or [])
        check(6, "session/page tool result contains rejection reason",
              "was rejected before execution" in page2_blob
              and len(STATE.tool_results) >= 2
              and "reject" in STATE.tool_results[1].lower(),
              f"page_tail={page2_blob[-500:]} tool_results={STATE.tool_results!r}")
        mdir = os.path.join(SESSIONS, ".approvals")
        leftovers = sorted(os.listdir(mdir)) if os.path.isdir(mdir) else []
        check(6, "mailbox cleaned up after both consults",
              leftovers == [], f"leftovers={leftovers}")

        # ---- 7. SIGTERM clean exit, no orphans
        gw_pid = proc.pid
        proc.terminate()  # SIGTERM
        try:
            gw_exit = proc.wait(timeout=5)
            term_ok = True
        except subprocess.TimeoutExpired:
            term_ok = False
            proc.kill()
            gw_exit = proc.wait(timeout=5)
        check(7, "gateway exits on SIGTERM without SIGKILL",
              term_ok, f"exit={gw_exit}")
        time.sleep(0.3)
        orphans = orphans_for(gw_pid, gw_port)
        check(7, "no orphan gateway/bash children after exit",
              orphans == [], "; ".join(orphans)[:300])
        check(7, "mock request log complete (4 requests: 2 per prompt)",
              STATE.requests == 4 and STATE.tool_calls == 2,
              f"requests={STATE.requests} tool_calls={STATE.tool_calls}")
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        mock.shutdown()
        mock.server_close()

    hard_fail = [r for r in RESULTS if not r["ok"]]
    print("--- summary (json) ---")
    print(json.dumps({
        "gateway_port": gw_port, "mock_port": mock_port,
        "checks": RESULTS, "documented_limitations": LIMITATIONS,
        "mock": {"requests": STATE.requests,
                 "tool_calls": STATE.tool_calls,
                 "tool_results": [t.strip()[:200] for t in STATE.tool_results]},
        "gateway_exit": gw_exit,
        "root": ROOT,
    }, indent=2))
    print(f"EXERCISE {'PASS' if not hard_fail else 'FAIL'} "
          f"({len(RESULTS) - len(hard_fail)}/{len(RESULTS)} hard checks; "
          f"{len(LIMITATIONS)} documented limitation(s))")
    return 0 if not hard_fail else 1


if __name__ == "__main__":
    sys.exit(main())
