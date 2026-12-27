#!/usr/bin/env python3
"""live_test.py - live-path smoke test for dsh-blood `print` mode.

Modes:
  live (default)  Run `<binary> print "<prompt>"` against the real
                  DeepSeek endpoint. Requires DEEPSEEK_API_KEY in the
                  environment (presence is checked only; the value is
                  never printed, never put in argv, and the captured
                  output is scanned for it and redacted if it appears).
                  Missing/empty key => clear SKIP message, exit 2.
  --mock          Run the same binary against a local mock SSE server
                  on 127.0.0.1 (plain http loopback is allowed by the
                  transport's base_url policy). No real key needed: a
                  fake placeholder key is injected into the child env
                  only. The mock answers request 1 with one `bash`
                  tool call (`echo live-mock-ok`) and request 2 with
                  a final sentence containing the observed tool output,
                  so PASS proves transport -> SSE assembly -> tool
                  dispatch -> tool result -> final answer end to end.

Phase-1 mock material already in the repo is unit-level only (SSE
parser and assembler tests in src/wire/sse.blood and
src/wire/assembler.blood, plus the curl-config/argv tests in
src/ai/provider-deepseek/transport.blood); there is no reusable
Python mock server, which is why this script carries a small one.

Exit codes:
  0  PASS (live: binary exited 0 with output; mock: all assertions hold)
  1  FAIL (binary error/timeout, leak detected, or mock assertion failed)
  2  SKIP (live mode without DEEPSEEK_API_KEY in env)

Stdout carries a sanitized transcript plus a JSON summary. Nothing
secret is written anywhere. --write-results PATH optionally appends a
dated metadata-only section to a markdown file (no custom prompt text,
no transcript excerpts, no key); results files are owned by the
human/CTO, this flag is only a convenience.

Examples:
  python3 benchmarks/live_test.py                 # live, needs key
  python3 benchmarks/live_test.py --mock          # no key needed
  DEEPSEEK_API_KEY=... python3 benchmarks/live_test.py --timeout 180
"""
import argparse
import json
import os
import platform
import re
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
DEFAULT_PROMPT = (
    "Use the bash tool to print the current working directory, "
    "then tell me the result in one sentence."
)
MOCK_MARKER = "live-mock-ok"
MOCK_TOOL_ID = "call_live_mock_1"
FAKE_MOCK_KEY = "sk-mock-live-test-not-a-real-key"
REDACTED = "[REDACTED]"


def sanitize(text: str, secret: str) -> tuple[str, bool]:
    """Redact the exact secret value if it leaked into captured output."""
    if not secret:
        return text, False
    if secret in text:
        return text.replace(secret, REDACTED), True
    return text, False


def sse_events(chunks: list[dict]) -> bytes:
    lines = []
    for chunk in chunks:
        lines.append("data: " + json.dumps(chunk) + "\n\n")
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode()


def sse_chunk(delta: dict, finish=None, usage=None) -> dict:
    chunk = {
        "id": "chatcmpl-mock-live-test",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "mock",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    if usage is not None:
        chunk["usage"] = usage
    return chunk


USAGE = {
    "prompt_tokens": 10,
    "completion_tokens": 5,
    "total_tokens": 15,
    "prompt_cache_hit_tokens": 0,
}


class MockState:
    def __init__(self):
        self.lock = threading.Lock()
        self.requests = 0
        self.paths: list[str] = []
        self.tool_result_seen = False
        self.tool_result_excerpt = ""
        self.errors: list[str] = []


def make_handler(state: MockState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # keep stderr clean; never log headers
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
                state.paths.append(self.path)
            if not self.path.rstrip("/").endswith("/chat/completions"):
                return self._send(b"not found", "text/plain", 404)
            # Inspect incoming messages (no auth header is ever recorded).
            messages = body.get("messages") or []
            tool_text = ""
            for msg in messages:
                if isinstance(msg, dict) and msg.get("role") == "tool":
                    tool_text = str(msg.get("content") or "")
            if n == 1:
                args = json.dumps({
                    "command": f"echo {MOCK_MARKER}",
                    "description": "mock live test echo",
                })
                payload = sse_events([
                    sse_chunk({"tool_calls": [{
                        "index": 0, "id": MOCK_TOOL_ID, "type": "function",
                        "function": {"name": "bash", "arguments": ""},
                    }]}),
                    sse_chunk({"tool_calls": [{
                        "index": 0,
                        "function": {"arguments": args},
                    }]}),
                    sse_chunk({}, finish="tool_calls", usage=USAGE),
                ])
            elif n == 2:
                if MOCK_MARKER in tool_text:
                    with state.lock:
                        state.tool_result_seen = True
                        state.tool_result_excerpt = tool_text.strip()[:200]
                    final = f"The mock bash tool returned: {MOCK_MARKER}"
                else:
                    with state.lock:
                        state.errors.append(
                            "request 2 carried no tool result containing "
                            f"{MOCK_MARKER!r} (tool content excerpt: "
                            f"{tool_text.strip()[:120]!r})"
                        )
                    final = "The mock bash tool did not return the expected output."
                half = len(final) // 2
                payload = sse_events([
                    sse_chunk({"content": final[:half]}),
                    sse_chunk({"content": final[half:]}, finish="stop",
                              usage=USAGE),
                ])
            else:
                payload = sse_events([
                    sse_chunk({"content": "unexpected extra mock request"},
                              finish="stop", usage=USAGE),
                ])
            self._send(payload, "text/event-stream")

        def _send(self, payload: bytes, content_type: str, status=200):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(payload)

    return Handler


def print_block(title: str, text: str):
    print(f"--- {title} ---")
    print(text.rstrip() if text.strip() else "(empty)")
    print(f"--- end {title} ---")


def append_results(path: Path, summary: dict) -> None:
    now = datetime.now(timezone.utc).isoformat()
    lines = [
        "",
        f"## live_test run {now}",
        "",
        f"- mode: {summary['mode']}",
        f"- status: {summary['status']} (script exit {summary['script_exit_code']})",
        f"- binary: `{summary['binary']}`",
        f"- wall_time_s: {summary['wall_time_s']}",
        f"- child_exit_code: {summary['child_exit_code']}",
        f"- key_present_in_env: {str(summary['key_present']).lower()} "
        f"(value never recorded)",
        f"- secret_leaked_into_output: "
        f"{str(summary['secret_leaked']).lower()}",
    ]
    if summary["prompt_is_default"]:
        lines.append(f"- prompt: {DEFAULT_PROMPT!r} (fixed default)")
    else:
        lines.append("- prompt: <custom prompt, not recorded>")
    if summary["mode"] == "mock":
        mock = summary["mock"]
        lines.append(f"- mock requests_seen: {mock['requests_seen']}")
        lines.append(f"- mock tool_executed_verified: "
                     f"{str(mock['tool_executed_verified']).lower()}")
        lines.append(f"- mock final_contains_marker: "
                     f"{str(mock['final_contains_marker']).lower()}")
    lines.append("")
    with path.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


def run_binary(binary: Path, prompt: str, timeout: float, cwd: Path,
               env: dict, secret: str) -> tuple[float, int | None, str, str, bool]:
    argv = [str(binary), "print", prompt]
    assert not secret or secret not in " ".join(argv), \
        "secret must never appear in argv"
    started = time.perf_counter()
    try:
        proc = subprocess.run(
            argv, cwd=str(cwd), env=env, timeout=timeout,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, errors="replace",
        )
        wall = time.perf_counter() - started
        out_safe, leak_out = sanitize(proc.stdout or "", secret)
        err_safe, leak_err = sanitize(proc.stderr or "", secret)
        return wall, proc.returncode, out_safe, err_safe, (leak_out or leak_err)
    except subprocess.TimeoutExpired as exc:
        wall = time.perf_counter() - started
        out = exc.stdout.decode("utf-8", "replace") if isinstance(
            exc.stdout, bytes) else (exc.stdout or "")
        err = exc.stderr.decode("utf-8", "replace") if isinstance(
            exc.stderr, bytes) else (exc.stderr or "")
        out_safe, leak_out = sanitize(out, secret)
        err_safe, leak_err = sanitize(err, secret)
        err_safe = (err_safe + f"\n[live_test timeout after {timeout}s]\n").strip()
        return wall, None, out_safe, err_safe, (leak_out or leak_err)


def emit_summary(summary: dict, write_results: Path | None) -> int:
    if write_results is not None:
        append_results(write_results, summary)
        print(f"results section appended to: {write_results}")
    print("--- summary (json) ---")
    print(json.dumps(summary, indent=2))
    return summary["script_exit_code"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--binary", default=str(DEFAULT_BINARY),
                    help=f"dsh-blood binary (default: {DEFAULT_BINARY})")
    ap.add_argument("--prompt", default=DEFAULT_PROMPT,
                    help="prompt passed to `dsh-blood print`")
    ap.add_argument("--timeout", type=float, default=180.0,
                    help="subprocess timeout in seconds (default: 180)")
    ap.add_argument("--cwd", default="",
                    help="working dir for the child (default: current dir; "
                         "also exported to the child as PWD, which print "
                         "mode uses as the workspace root)")
    ap.add_argument("--mock", action="store_true",
                    help="run against a local mock SSE server, no real key needed")
    ap.add_argument("--write-results", default="",
                    help="append a dated metadata-only section to this file")
    args = ap.parse_args()

    binary = Path(args.binary).expanduser()
    if not binary.is_absolute():
        binary = (Path.cwd() / binary)
    cwd = Path(args.cwd).expanduser() if args.cwd else Path.cwd()
    if not cwd.is_absolute():
        cwd = Path.cwd() / cwd
    write_results = Path(args.write_results).expanduser() \
        if args.write_results else None

    summary_base = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "machine": platform.platform(),
        "binary": str(binary),
        "prompt_is_default": args.prompt == DEFAULT_PROMPT,
        "timeout_s": args.timeout,
        "cwd": str(cwd),
    }

    if not args.mock:
        key = os.environ.get("DEEPSEEK_API_KEY") or ""
        if not key:
            print("SKIP: DEEPSEEK_API_KEY is missing or empty in the "
                  "environment; live test not run.")
            print("      Export a real key, then re-run: "
                  "DEEPSEEK_API_KEY=... python3 benchmarks/live_test.py")
            print("      (or use --mock for keyless live-path evidence)")
            summary = {
                **summary_base, "mode": "live", "status": "SKIP",
                "script_exit_code": 2, "child_exit_code": None,
                "wall_time_s": None, "key_present": False,
                "secret_leaked": False,
            }
            if write_results is not None:
                append_results(write_results, summary)
                print(f"results section appended to: {write_results}")
            print("--- summary (json) ---")
            print(json.dumps(summary, indent=2))
            return 2
        if not binary.exists():
            print(f"FAIL: binary not found: {binary}")
            summary = {
                **summary_base, "mode": "live", "status": "FAIL",
                "script_exit_code": 1, "child_exit_code": None,
                "wall_time_s": None, "key_present": True,
                "secret_leaked": False,
                "error": f"binary not found: {binary}",
            }
            return emit_summary(summary, write_results)
        env = dict(os.environ)
        env["PWD"] = str(cwd)
        wall, code, out, err, leaked = run_binary(
            binary, args.prompt, args.timeout, cwd, env, key)
        print_block("stdout (sanitized)", out)
        print_block("stderr (sanitized)", err)
        ok = code == 0 and bool(out.strip()) and not leaked
        summary = {
            **summary_base, "mode": "live",
            "status": "PASS" if ok else "FAIL",
            "script_exit_code": 0 if ok else 1,
            "child_exit_code": code, "wall_time_s": round(wall, 3),
            "key_present": True, "secret_leaked": leaked,
        }
        return emit_summary(summary, write_results)

    # ---- mock mode -----------------------------------------------------
    if not binary.exists():
        print(f"FAIL: binary not found: {binary}")
        summary = {
            **summary_base, "mode": "mock", "status": "FAIL",
            "script_exit_code": 1, "child_exit_code": None,
            "wall_time_s": None, "key_present": False,
            "secret_leaked": False,
            "error": f"binary not found: {binary}",
            "mock": {"requests_seen": 0, "tool_executed_verified": False,
                     "final_contains_marker": False},
        }
        return emit_summary(summary, write_results)

    state = MockState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    tmp = None
    try:
        env = dict(os.environ)
        env["DEEPSEEK_API_KEY"] = FAKE_MOCK_KEY
        env["DEEPSEEK_BASE_URL"] = f"http://127.0.0.1:{port}"
        env["PWD"] = str(cwd)
        if not args.cwd:
            # Isolated workspace + session root for the mock run.
            tmp = tempfile.TemporaryDirectory(prefix="dsh-blood-live-mock-")
            cwd = Path(tmp.name)
            env["PWD"] = str(cwd)
            env["DSH_BLOOD_SESSION_ROOT"] = str(cwd / "sessions")
            summary_base["cwd"] = str(cwd)
        wall, code, out, err, leaked = run_binary(
            binary, args.prompt, args.timeout, cwd, env, FAKE_MOCK_KEY)
    finally:
        server.shutdown()
        server.server_close()
    print_block("mock stdout (sanitized)", out)
    print_block("mock stderr (sanitized)", err)
    final_contains = MOCK_MARKER in out
    checks = {
        "child_exit_0": code == 0,
        "two_requests": state.requests == 2,
        "tool_executed_verified": bool(state.tool_result_seen),
        "final_contains_marker": bool(final_contains),
        "no_secret_leak": not leaked,
    }
    ok = all(checks.values())
    summary = {
        **summary_base, "mode": "mock",
        "status": "PASS" if ok else "FAIL",
        "script_exit_code": 0 if ok else 1,
        "child_exit_code": code, "wall_time_s": round(wall, 3),
        "key_present": bool(os.environ.get("DEEPSEEK_API_KEY")),
        "secret_leaked": leaked,
        "mock": {
            "port": port,
            "requests_seen": state.requests,
            "paths_seen": state.paths,
            "tool_executed_verified": bool(state.tool_result_seen),
            "tool_result_excerpt": state.tool_result_excerpt,
            "final_contains_marker": bool(final_contains),
            "checks": checks,
            "server_errors": state.errors,
        },
    }
    if tmp is not None:
        tmp.cleanup()
    return emit_summary(summary, write_results)


if __name__ == "__main__":
    sys.exit(main())
