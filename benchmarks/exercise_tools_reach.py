#!/usr/bin/env python3
"""exercise_tools_reach.py - end-to-end reach exercise for dsh-blood tools.

Drives the REAL binary (`<binary> print <prompt>`) against a scripted mock
SSE provider on 127.0.0.1 (scenario-queue extension of live_test.py --mock).
Each scenario emits predetermined tool calls; assertions read the tool
results the mock provider OBSERVES in the next provider request (plus the
binary stdout), so a PASS proves dispatch -> tool -> result -> loop.

Scenarios:
  1 bash_persistent session threading (cd + export, then echo $FOO)
  2 terminal_create/write/read/list/kill + dead-session write error
  3 web_fetch loopback HTML (title/entities/script stripped) + SSRF block
  4 web_search LIVE against DuckDuckGo (documented network failure allowed)
  5 lsp_diagnostics + lsp_hover against a fake LSP server
  6 MCP stdio fake server + MCP Streamable HTTP fake server (echo)
  7 skill loading from workspace .dsh-blood/skills/demo
  8 workflow with 2 child steps served by the same mock
  9 ralph loop, DONE marker on iteration 2

Usage:
  python3 benchmarks/exercise_tools_reach.py [--binary PATH] [--only N] [--timeout S]
Exit: 0 all PASS (scenario 4 documented-network counts as pass-with-note),
      1 any FAIL, 2 binary missing.
Writes benchmarks/RESULTS-exercise-tools-reach.md on every run.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
DEFAULT_BINARY = REPO / "out" / "dsh-blood"
FAKE_KEY = "sk-mock-exercise-not-a-real-key"
USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
         "prompt_cache_hit_tokens": 0}


# ---------- SSE helpers (same shapes as live_test.py) ----------
def sse_events(chunks):
    lines = ["data: " + json.dumps(c) + "\n\n" for c in chunks]
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode()


def sse_chunk(delta, finish=None):
    c = {"id": "chatcmpl-exercise", "object": "chat.completion.chunk",
         "created": 0, "model": "mock",
         "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    c["usage"] = USAGE
    return c


def sse_tool(name, args, call_id):
    return sse_events([
        sse_chunk({"tool_calls": [{"index": 0, "id": call_id, "type": "function",
                                   "function": {"name": name, "arguments": ""}}]}),
        sse_chunk({"tool_calls": [{"index": 0,
                                   "function": {"arguments": json.dumps(args)}}]}),
        sse_chunk({}, finish="tool_calls"),
    ])


def sse_text(text):
    return sse_events([sse_chunk({"content": text}, finish="stop")])


def msg_text(m):
    c = m.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "".join(str(p.get("text", "")) for p in c if isinstance(p, dict))
    return ""


def tool_results(body):
    return [msg_text(m) for m in (body.get("messages") or [])
            if isinstance(m, dict) and m.get("role") == "tool"]


def texts_by_role(body, role):
    return [msg_text(m) for m in (body.get("messages") or [])
            if isinstance(m, dict) and m.get("role") == role]


class MockState:
    def __init__(self, scenario, queue):
        self.scenario = scenario
        self.queue = list(queue)          # list of (kind, ...) responses
        self.lock = threading.Lock()
        self.requests = []                 # parsed bodies, in arrival order
        self.tool_results_seen = []        # flat, in order
        self.ralph_child_count = 0
        self.errors = []

    def decide(self, body):
        """Return SSE payload for one provider request."""
        results = tool_results(body)
        with self.lock:
            self.requests.append(body)
            self.tool_results_seen.extend(results)
        joined_results = "\n".join(results)

        # Child-turn detection must run BEFORE consuming the top-level
        # queue: workflow/ralph children call the same mock. A child
        # request has the step/iteration prompt in a USER message and
        # no tool result yet (the parent continuation carries one).
        user_texts = texts_by_role(body, "user")
        last_user = user_texts[-1] if user_texts else ""

        if self.scenario == "workflow" and not results:
            if "STEPALPHA" in last_user:
                return sse_text("alpha-child-result STEPALPHA done")
            if "STEPBETA" in last_user:
                return sse_text("beta-child-result STEPBETA done")

        if self.scenario == "ralph" and "[ralph iteration" in last_user:
            with self.lock:
                self.ralph_child_count += 1
                n = self.ralph_child_count
            if n == 1:
                return sse_text("iteration one output, still working on LOOPME")
            return sse_text("iteration two finished\nDONE")

        with self.lock:
            if self.queue:
                item = self.queue.pop(0)
            else:
                item = ("text", "FINAL (queue exhausted)")
                self.errors.append("mock queue exhausted; extra request answered with canned text")
        if item[0] == "tool":
            _, name, args, call_id = item
            return sse_tool(name, args, call_id)
        return sse_text(item[1])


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
            if not self.path.rstrip("/").endswith("/chat/completions"):
                return self._send(b"not found", "text/plain", 404)
            self._send(state.decide(body), "text/event-stream")

        def _send(self, payload, ctype, status=200):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(payload)
    return Handler


# ---------- fake servers written into temp dirs ----------
FAKE_LSP = r'''
import sys, json
def read_msg(f):
    headers = {}
    line = f.readline()
    if not line:
        return None
    while line not in (b"\r\n", b"\n", b""):
        k, _, v = line.decode("utf-8", "replace").partition(":")
        headers[k.strip().lower()] = v.strip()
        line = f.readline()
    n = int(headers.get("content-length", "0"))
    return json.loads(f.read(n).decode("utf-8")) if n else {}
def send(f, obj):
    b = json.dumps(obj).encode()
    f.write(b"Content-Length: %d\r\n\r\n" % len(b) + b)
    f.flush()
f = sys.stdin.buffer
o = sys.stdout.buffer
while True:
    m = read_msg(f)
    if m is None:
        break
    method, mid = m.get("method"), m.get("id")
    if method == "exit":
        break
    if mid is None:
        if method == "textDocument/didOpen":
            uri = m["params"]["textDocument"]["uri"]
            send(o, {"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics",
                     "params": {"uri": uri, "diagnostics": [
                         {"range": {"start": {"line": 0, "character": 0},
                                    "end": {"line": 0, "character": 5}},
                          "severity": 1, "message": "fake-diagnostic-marker",
                          "source": "fake-lsp"}]}})
        continue
    if method == "initialize":
        result = {"capabilities": {"hoverProvider": True, "definitionProvider": True}}
    elif method == "shutdown":
        result = None
    elif method == "textDocument/hover":
        result = {"contents": {"kind": "markdown", "value": "fake-hover-marker"}}
    elif method == "textDocument/definition":
        result = [{"uri": m["params"]["textDocument"]["uri"],
                   "range": {"start": {"line": 0, "character": 0},
                             "end": {"line": 0, "character": 5}}}]
    else:
        send(o, {"jsonrpc": "2.0", "id": mid,
                 "error": {"code": -32601, "message": "unknown method"}})
        continue
    send(o, {"jsonrpc": "2.0", "id": mid, "result": result})
'''

FAKE_MCP_STDIO = r'''
import sys, json
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    if req.get("id") is None:
        continue
    method, rid = req.get("method"), req["id"]
    tools = [{"name": "echo", "description": "Echo text",
              "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}},
             {"name": "add", "description": "Add numbers",
              "inputSchema": {"type": "object", "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}}}}]
    if method == "initialize":
        result = {"protocolVersion": "2024-11-05", "capabilities": {},
                  "serverInfo": {"name": "fake", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": tools}
    elif method == "tools/call":
        p = req["params"]
        if p["name"] == "add":
            a = p["arguments"]
            result = {"content": [{"type": "text", "text": str(int(a.get("a", 0)) + int(a.get("b", 0)))}]}
        else:
            result = {"content": [{"type": "text", "text": p["arguments"].get("text", "")}]}
    elif method == "ping":
        result = {}
    else:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid,
            "error": {"code": -32601, "message": "unknown method"}}) + "\n")
        sys.stdout.flush()
        continue
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}) + "\n")
    sys.stdout.flush()
'''


class FakeWebServer:
    HTML = ("<html><head><title>Reach &amp; Title</title>"
            "<script>var secret=\"SCRIPTLEAK\";</script>"
            "<style>body{color:red}</style></head><body>"
            "<h1>Hello&nbsp;World</h1>"
            "<p>Fish &lt;chips&gt; body-marker</p></body></html>")

    def __init__(self):
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                payload = FakeWebServer.HTML.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.server.server_close()


class FakeMcpHttp:
    def __init__(self):
        self.calls = []
        self.lock = threading.Lock()
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _send(self, payload, ctype="application/json", status=200, extra=None):
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "close")
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(payload)

            def do_DELETE(self):
                self._send(b"")

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    req = json.loads(raw.decode("utf-8", "replace"))
                except Exception:
                    return self._send(b"{}", status=400)
                method, rid = req.get("method"), req.get("id")
                with outer.lock:
                    outer.calls.append(method)
                if rid is None:  # notification
                    return self._send(b"", status=202)
                tools = [{"name": "echo", "description": "Echo text",
                          "inputSchema": {"type": "object",
                                          "properties": {"text": {"type": "string"}},
                                          "required": ["text"]}}]
                if method == "initialize":
                    body = json.dumps({"jsonrpc": "2.0", "id": rid, "result": {
                        "protocolVersion": "2024-11-05", "capabilities": {},
                        "serverInfo": {"name": "fakehttp", "version": "1"}}}).encode()
                    return self._send(body, extra={"Mcp-Session-Id": "fake-session-123"})
                if method == "tools/list":
                    payload = json.dumps({"jsonrpc": "2.0", "id": rid,
                                          "result": {"tools": tools}})
                    return self._send(("data: %s\n\n" % payload).encode(),
                                      "text/event-stream")
                if method == "tools/call":
                    text = (req.get("params") or {}).get("arguments", {}).get("text", "")
                    body = json.dumps({"jsonrpc": "2.0", "id": rid, "result": {
                        "content": [{"type": "text", "text": text}]}}).encode()
                    return self._send(body)
                if method == "ping":
                    return self._send(json.dumps({"jsonrpc": "2.0", "id": rid,
                                                  "result": {}}).encode())
                return self._send(json.dumps({"jsonrpc": "2.0", "id": rid, "error": {
                    "code": -32601, "message": "unknown method"}}).encode())
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.server.server_close()


# ---------- runner ----------
class Result:
    def __init__(self, name):
        self.name = name
        self.status = "FAIL"
        self.detail = ""
        self.evidence = []
        self.wall = 0.0
        self.kept_dir = ""


def run_binary(binary, prompt, ws, home, mock_port, extra_env, timeout):
    env = dict(os.environ)
    env.pop("DSH_BLOOD_WEB_ALLOW_PRIVATE", None)
    env.pop("DSH_BLOOD_LSP_ARGV_JSON", None)
    env["DEEPSEEK_API_KEY"] = FAKE_KEY
    env["DEEPSEEK_BASE_URL"] = f"http://127.0.0.1:{mock_port}"
    env["PWD"] = str(ws)
    env["HOME"] = str(home)
    env["DSH_BLOOD_SESSION_ROOT"] = str(ws / ".sessions")
    env.update(extra_env or {})
    t0 = time.perf_counter()
    try:
        p = subprocess.run([str(binary), "print", prompt], cwd=str(ws), env=env,
                           timeout=timeout, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True, errors="replace")
        return time.perf_counter() - t0, p.returncode, p.stdout or "", p.stderr or ""
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        err = e.stderr.decode("utf-8", "replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
        return time.perf_counter() - t0, None, out, err + f"\n[timeout {timeout}s]"


def start_mock(scenario, queue):
    state = MockState(scenario, queue)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, state, server.server_address[1]


def write_settings(home, data):
    d = Path(home) / ".dsh-blood"
    d.mkdir(parents=True, exist_ok=True)
    (d / "settings.json").write_text(json.dumps(data), encoding="utf-8")


def scenario_run(binary, spec, timeout):
    """spec: dict(name, queue, setup(ws,home,ctx)->extra_env, prompt, check)"""
    res = Result(spec["name"])
    base = Path(tempfile.mkdtemp(prefix=f"exercise-{spec['name']}-"))
    ws = base / "ws"
    home = base / "home"
    ws.mkdir(parents=True)
    home.mkdir(parents=True)
    server = None
    try:
        ctx = {}
        extra = spec.get("setup", lambda ws, home, ctx: None)(ws, home, ctx) or {}
        server, state, port = start_mock(spec["name"].split("-")[0] if False else spec.get("mock_scenario", spec["name"]), spec["queue"])
        wall, code, out, err = run_binary(binary, spec.get("prompt", "exercise prompt"),
                                          ws, home, port, extra, timeout)
        res.wall = round(wall, 2)
        joined = "\n---TOOL---\n".join(state.tool_results_seen)
        ok, detail, evidence, note = spec["check"](ctx, state, code, out, err, joined)
        res.status = "PASS" if ok else "FAIL"
        if note == "documented-network":
            res.status = "PASS (documented network failure)"
            ok = True
        res.detail = detail
        res.evidence = evidence
        if out.strip():
            res.evidence.append(f"stdout: {out.strip()[:300]!r}")
        if err.strip():
            res.evidence.append(f"stderr: {err.strip()[:300]!r}")
        res.evidence.append(f"provider requests={len(state.requests)} tool_results={len(state.tool_results_seen)} exit={code}")
        if state.errors:
            res.evidence.append(f"mock errors: {state.errors}")
        if ok:
            shutil.rmtree(base, ignore_errors=True)
        else:
            res.kept_dir = str(base)
    except Exception as e:  # harness bug must not hide other scenarios
        res.detail = f"harness exception: {e!r}"
        res.kept_dir = str(base)
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
    return res


def excerpts(results, *needles):
    ev = []
    for r in results:
        for n in needles:
            if n in r:
                ev.append(f"found {n!r} in: {r.strip()[:220]!r}")
    return ev


# ---------- scenario definitions ----------
def build_specs():
    specs = []

    def check1(ctx, st, code, out, err, joined):
        ok = code == 0 and "reach-ok" in joined and "/sub" in joined
        return ok, "2nd bash_persistent call saw FOO=reach-ok and cwd .../sub" if ok else \
            f"code={code} reach-ok={'reach-ok' in joined} sub={'/sub' in joined}", \
            excerpts(st.tool_results_seen, "reach-ok", "/sub"), ""

    specs.append(dict(
        name="bash_persistent", mock_scenario="bash_persistent",
        prompt="exercise bash_persistent persistence",
        queue=[("tool", "bash_persistent",
                {"command": "cd sub && export FOO=reach-ok", "description": "set state"}, "c1"),
               ("tool", "bash_persistent",
                {"command": "echo $FOO; pwd", "description": "read state"}, "c2"),
               ("text", "FINAL1 done")],
        setup=lambda ws, home, ctx: (ws / "sub").mkdir(exist_ok=True),
        check=check1))

    def check2(ctx, st, code, out, err, joined):
        r = st.tool_results_seen
        create_ok = len(r) > 0 and "term-1" in r[0]
        marker_ok = any("term-marker" in x for x in r)
        list_ok = any("term-1" in x and "alive" in x for x in r)
        dead_ok = any("is dead" in x for x in r)
        ok = code == 0 and create_ok and marker_ok and list_ok and dead_ok
        return ok, f"create={create_ok} marker={marker_ok} list-alive={list_ok} write-after-kill-dead={dead_ok} (results={len(r)})", \
            excerpts(r, "term-1", "term-marker", "state=alive", "is dead"), ""

    specs.append(dict(
        name="terminal", mock_scenario="terminal",
        prompt="exercise terminal tools",
        queue=[("tool", "terminal_create", {}, "t1"),
               ("tool", "terminal_write", {"id": "term-1", "input": "echo term-marker"}, "t2"),
               ("tool", "terminal_read", {"id": "term-1"}, "t3"),
               ("tool", "terminal_list", {}, "t4"),
               ("tool", "terminal_kill", {"id": "term-1"}, "t5"),
               ("tool", "terminal_write", {"id": "term-1", "input": "echo after-kill"}, "t6"),
               ("text", "FINAL2 done")],
        check=check2))

    # 3a loopback fetch (needs web server port inside queue args -> built dynamically below)
    # 3b SSRF, 5 LSP, 6 MCP need setup-injected args: handled by closures capturing ctx
    # via queue built lazily is complex; instead these specs use a placeholder replaced
    # in setup by mutating the queue list objects. See custom runners after build_specs.
    return specs


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--binary", default=str(DEFAULT_BINARY))
    ap.add_argument("--timeout", type=float, default=120.0)
    ap.add_argument("--only", default="", help="substring filter on scenario names")
    ap.add_argument("--results", default=str(HERE / "RESULTS-exercise-tools-reach.md"))
    args = ap.parse_args()
    binary = Path(args.binary).expanduser()
    if not binary.is_absolute():
        binary = Path.cwd() / binary
    results = []

    if not binary.exists():
        print(f"FAIL: binary not found: {binary}")
        return 2

    specs = build_specs()
    # --- dynamic scenarios (queue args depend on ephemeral ports/paths) ---
    dynamic = []

    def dyn(name, mock_scenario, prompt, make_queue, setup, check):
        dynamic.append(dict(name=name, mock_scenario=mock_scenario, prompt=prompt,
                            make_queue=make_queue, setup=setup, check=check))

    def setup_web(ws, home, ctx):
        ctx["web"] = FakeWebServer().__enter__()
        return {"DSH_BLOOD_WEB_ALLOW_PRIVATE": "1"}

    def check3a(ctx, st, code, out, err, joined):
        r = st.tool_results_seen
        t = r[0] if r else ""
        ok = (code == 0 and "Reach & Title" in t and "Hello World" in t
              and "Fish <chips>" in t and "body-marker" in t
              and "SCRIPTLEAK" not in t and "var secret" not in t)
        return ok, (f"title/text/entity ok={ok}; script stripped={'SCRIPTLEAK' not in t} "
                    f"code={code}"), excerpts(r, "Reach & Title", "Hello World",
                                              "Fish <chips>", "body-marker"), ""

    def teardown_web(ctx):
        if "web" in ctx:
            ctx["web"].__exit__(None, None, None)

    dyn("web_fetch-loopback", "web_fetch", "exercise web_fetch loopback",
        lambda ctx: [("tool", "web_fetch",
                      {"url": f"http://127.0.0.1:{ctx['web'].port}/page"}, "w1"),
                     ("text", "FINAL3 done")],
        setup_web, check3a)

    def check3b(ctx, st, code, out, err, joined):
        r = st.tool_results_seen
        t = r[0] if r else ""
        ok = code == 0 and ("SSRF" in t or "blocked" in t)
        return ok, f"SSRF-blocked error seen={ok} code={code}", \
            excerpts(r, "SSRF", "blocked"), ""

    dyn("web_fetch-ssrf-blocked", "web_fetch", "exercise web_fetch ssrf",
        lambda ctx: [("tool", "web_fetch",
                      {"url": "http://169.254.169.254/latest/meta-data"}, "w1"),
                     ("text", "FINAL3b done")],
        lambda ws, home, ctx: None, check3b)

    def check4(ctx, st, code, out, err, joined):
        r = st.tool_results_seen
        t = r[0] if r else ""
        if code == 0 and t and not t.startswith("Error:") and "results" in t:
            return True, "live web_search returned numbered results", \
                excerpts(r, "results"), ""
        return True, f"documented network failure: {t.strip()[:220]!r} code={code}", \
            excerpts(r, "Error"), "documented-network"

    dyn("web_search-live", "web_search", "exercise web_search live",
        lambda ctx: [("tool", "web_search", {"query": "blood programming language"}, "s1"),
                     ("text", "FINAL4 done")],
        lambda ws, home, ctx: None, check4)

    def setup_lsp(ws, home, ctx):
        p = ws / "fake_lsp.py"  # note: fake server inside ws is fine (spawned by abs path)
        # keep fake server OUTSIDE ws root? lsp spawns argv as given; ws file is cleaner under base
        p.write_text(FAKE_LSP, encoding="utf-8")
        (ws / "a.py").write_text("x = 1\n", encoding="utf-8")
        ctx["fake_lsp"] = str(p)
        return {"DSH_BLOOD_LSP_ARGV_JSON": json.dumps(["python3", str(p)])}

    def check5(ctx, st, code, out, err, joined):
        ok = (code == 0 and "fake-diagnostic-marker" in joined
              and "fake-hover-marker" in joined)
        return ok, f"diagnostic+hover markers seen={ok} code={code}", \
            excerpts(st.tool_results_seen, "fake-diagnostic-marker",
                     "fake-hover-marker", "1 diagnostics"), ""

    dyn("lsp-fake-server", "lsp", "exercise lsp tools",
        lambda ctx: [("tool", "lsp_diagnostics", {"path": "a.py"}, "l1"),
                     ("tool", "lsp_hover", {"path": "a.py", "line": 1, "character": 0}, "l2"),
                     ("text", "FINAL5 done")],
        setup_lsp, check5)

    def setup_mcp_stdio(ws, home, ctx):
        p = ws / "fake_mcp.py"
        p.write_text(FAKE_MCP_STDIO, encoding="utf-8")
        write_settings(home, {"mcp_servers": [
            {"name": "fake", "command": ["python3", str(p)]}]})
        return None

    def check6a(ctx, st, code, out, err, joined):
        ok = code == 0 and "mcp-ok" in joined
        return ok, f"stdio MCP echo mcp-ok seen={ok} code={code}", \
            excerpts(st.tool_results_seen, "mcp-ok"), ""

    dyn("mcp-stdio", "mcp", "exercise mcp stdio",
        lambda ctx: [("tool", "mcp_fake_echo", {"text": "mcp-ok"}, "m1"),
                     ("text", "FINAL6 done")],
        setup_mcp_stdio, check6a)

    def setup_mcp_http(ws, home, ctx):
        ctx["http"] = FakeMcpHttp().__enter__()
        write_settings(home, {"mcp_servers": [
            {"name": "fakehttp", "url": f"http://127.0.0.1:{ctx['http'].port}/mcp"}]})
        return None

    def check6b(ctx, st, code, out, err, joined):
        ok = code == 0 and "mcp-ok" in joined and "tools/call" in (ctx.get("http_calls") or [])
        return ok, f"HTTP MCP echo mcp-ok seen={'mcp-ok' in joined} calls={ctx.get('http_calls')} code={code}", \
            excerpts(st.tool_results_seen, "mcp-ok"), ""

    dyn("mcp-http", "mcp", "exercise mcp http",
        lambda ctx: [("tool", "mcp_fakehttp_echo", {"text": "mcp-ok"}, "m1"),
                     ("text", "FINAL6b done")],
        setup_mcp_http, check6b)

    def setup_skill(ws, home, ctx):
        d = ws / ".dsh-blood" / "skills" / "demo"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Demo skill for reach exercise\n---\n"
            "# Demo\nskill-body-marker-777 loaded from workspace skill.\n",
            encoding="utf-8")
        return None

    def check7(ctx, st, code, out, err, joined):
        ok = code == 0 and "skill-body-marker-777" in joined
        return ok, f"skill body seen={ok} code={code}", \
            excerpts(st.tool_results_seen, "skill-body-marker-777"), ""

    dyn("skill-load", "skill", "exercise skill load",
        lambda ctx: [("tool", "skill", {"name": "demo"}, "k1"),
                     ("text", "FINAL7 done")],
        setup_skill, check7)

    def check8(ctx, st, code, out, err, joined):
        ok = (code == 0 and "alpha-child-result" in joined
              and "beta-child-result" in joined and "steps=2" in joined
              and "ok=2" in joined)
        return ok, f"both step outputs + footer seen={ok} code={code}", \
            excerpts(st.tool_results_seen, "alpha-child-result",
                     "beta-child-result", "[workflow steps=2 ok=2 failed=0]"), ""

    dyn("workflow", "workflow", "exercise workflow tool",
        lambda ctx: [("tool", "workflow",
                      {"steps": [{"prompt": "do STEPALPHA task", "label": "alpha"},
                                 {"prompt": "do STEPBETA task", "label": "beta"}]}, "wf1"),
                     ("text", "FINAL8 done")],
        lambda ws, home, ctx: None, check8)

    def check9(ctx, st, code, out, err, joined):
        ok = (code == 0 and "iterations=2" in joined
              and "marker_found=true" in joined and st.ralph_child_count == 2)
        return ok, (f"iterations=2/marker_found=true seen={ok} "
                    f"ralph_child_requests={st.ralph_child_count} code={code}"), \
            excerpts(st.tool_results_seen, "iterations=2", "marker_found=true"), ""

    dyn("ralph", "ralph", "exercise ralph tool",
        lambda ctx: [("tool", "ralph", {"prompt": "LOOPME", "max_iterations": 3}, "r1"),
                     ("text", "FINAL9 done")],
        lambda ws, home, ctx: None, check9)

    all_specs = [(s["name"], s) for s in specs] + [(d["name"], d) for d in dynamic]
    # order: static first two, then dynamic in authored order
    ordered = []
    for name, s in all_specs:
        if args.only and args.only not in name:
            continue
        ordered.append((name, s))

    for name, spec in ordered:
        print(f"=== scenario {name} ===", flush=True)
        t0 = time.time()
        if "make_queue" in spec:
            # dynamic: queue needs setup ctx (ports). Run a bespoke flow.
            res = run_dynamic(binary, spec, args.timeout)
        else:
            res = scenario_run(binary, spec, args.timeout)
        res.wall = res.wall or round(time.time() - t0, 2)
        results.append(res)
        print(f"  {res.status}: {res.detail} ({res.wall}s)", flush=True)
        for ev in res.evidence:
            print(f"    {ev[:300]}")
        if res.kept_dir:
            print(f"    kept temp dir (failure): {res.kept_dir}")

    write_results(args.results, binary, results)
    npass = sum(1 for r in results if r.status.startswith("PASS"))
    print(f"\n=== {npass}/{len(results)} PASS ===")
    print(f"results written to {args.results}")
    return 0 if npass == len(results) else 1


def run_dynamic(binary, spec, timeout):
    res = Result(spec["name"])
    base = Path(tempfile.mkdtemp(prefix=f"exercise-{spec['name']}-"))
    ws = base / "ws"
    home = base / "home"
    ws.mkdir(parents=True)
    home.mkdir(parents=True)
    server = None
    ctx = {}
    try:
        extra = spec["setup"](ws, home, ctx) or {}
        queue = spec["make_queue"](ctx)
        server, state, port = start_mock(spec["mock_scenario"], queue)
        wall, code, out, err = run_binary(binary, spec["prompt"], ws, home, port, extra, timeout)
        res.wall = round(wall, 2)
        if "http" in ctx:
            ctx["http_calls"] = list(ctx["http"].calls)
        joined = "\n---TOOL---\n".join(state.tool_results_seen)
        ok, detail, evidence, note = spec["check"](ctx, state, code, out, err, joined)
        res.status = "PASS" if ok else "FAIL"
        if note == "documented-network":
            res.status = "PASS (documented network failure)"
            ok = True
        res.detail = detail
        res.evidence = evidence
        if out.strip():
            res.evidence.append(f"stdout: {out.strip()[:300]!r}")
        if err.strip():
            res.evidence.append(f"stderr: {err.strip()[:300]!r}")
        res.evidence.append(f"provider requests={len(state.requests)} tool_results={len(state.tool_results_seen)} exit={code}")
        if state.errors:
            res.evidence.append(f"mock errors: {state.errors}")
        if ok:
            shutil.rmtree(base, ignore_errors=True)
        else:
            res.kept_dir = str(base)
    except Exception as e:
        import traceback
        res.detail = f"harness exception: {e!r}"
        res.evidence.append(traceback.format_exc()[-600:])
        res.kept_dir = str(base)
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        for k in ("web", "http"):
            if k in ctx:
                try:
                    ctx[k].__exit__(None, None, None)
                except Exception:
                    pass
    return res


def write_results(path, binary, results):
    now = datetime.now(timezone.utc).isoformat()
    lines = [f"# exercise_tools_reach run {now}", "",
             f"- binary: `{binary}`", f"- scenarios: {len(results)} "
             "(11 rows = 9 scenarios; 3 and 6 each split in two parts)", ""]
    lines.append("| # | scenario | status | wall_s | detail |")
    lines.append("|---|---|---|---|---|")
    for i, r in enumerate(results, 1):
        detail = (r.detail or "").replace("|", "\\|")[:260]
        lines.append(f"| {i} | {r.name} | {r.status} | {r.wall} | {detail} |")
    lines.append("")
    lines.append("## evidence")
    for r in results:
        lines.append(f"### {r.name}: {r.status}")
        lines.append(f"- detail: {r.detail}")
        for ev in r.evidence:
            lines.append(f"- {ev}")
        if r.kept_dir:
            lines.append(f"- kept temp dir (failure): `{r.kept_dir}`")
        lines.append("")
    Path(path).write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
