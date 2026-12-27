#!/usr/bin/env python3
"""exercise_config.py - settings/credentials/session plumbing exercise.

Runs the built dsh-blood binary (`print`/`doctor`) against a loopback
mock SSE server (live_test.py pattern) in throwaway HOME/cwd trees and
proves, end to end:

  1. key only in <cwd>/.dsh-blood/.env resolves (chain beyond process env)
  2. user-settings credential map {"ci": {"env": "MY_KEY"}} resolves from
     process env MY_KEY; without MY_KEY it fails named, secret-free
  3. project-layer attack: project base_url (dead) and hooks are ignored
     (no PWNED, doctor shows default/env base), and a project credentials
     map pointing at env FOO is ignored (falls to the default chain)
  4. preset fast {model, compression:none}: session file is plain .jsonl
     (THE fix: settings.compression now reaches the session writer);
     doctor shows preset effects; unknown preset exits 1 listing names
  5. env DSH_BLOOD_SESSION_COMPRESSION=none beats settings zstd
  6. settings.session_root (user layer) places the session under that
     root, not the default; zstd file decodes its header line

Each scenario prints one PASS/FAIL evidence line. Fake keys are injected
only via env/.env files, never argv, and every captured output is checked
not to contain them (asserted in-line; leaks flip the scenario to FAIL).
Temp trees are always removed. Exit 0 iff all scenarios pass.

Usage: python3 benchmarks/exercise_config.py [--binary out/dsh-blood]
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
MARKER = "exercise-mock-ok"
USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
         "prompt_cache_hit_tokens": 0}


def sse_events(chunks):
    lines = ["data: " + json.dumps(c) + "\n\n" for c in chunks]
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode()


def sse_chunk(delta, finish=None):
    return {"id": "chatcmpl-exercise", "object": "chat.completion.chunk",
            "created": 0, "model": "mock",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            "usage": USAGE if finish else None}


class MockState:
    def __init__(self):
        self.lock = threading.Lock()
        self.requests = 0
        self.tool_result_seen = False

    def reset(self):
        with self.lock:
            self.requests = 0
            self.tool_result_seen = False

    def count(self):
        with self.lock:
            return self.requests


def make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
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
            if n == 1:
                args = json.dumps({"command": f"echo {MARKER}",
                                   "description": "exercise echo"})
                payload = sse_events([
                    sse_chunk({"tool_calls": [{
                        "index": 0, "id": "call_exercise_1", "type": "function",
                        "function": {"name": "bash", "arguments": ""}}]}),
                    sse_chunk({"tool_calls": [{
                        "index": 0, "function": {"arguments": args}}]}),
                    sse_chunk({}, finish="tool_calls"),
                ])
            elif n == 2:
                tool_text = ""
                for msg in body.get("messages") or []:
                    if isinstance(msg, dict) and msg.get("role") == "tool":
                        tool_text = str(msg.get("content") or "")
                if MARKER in tool_text:
                    with state.lock:
                        state.tool_result_seen = True
                    final = f"mock tool returned: {MARKER}"
                else:
                    final = "mock tool result missing"
                half = len(final) // 2
                payload = sse_events([
                    sse_chunk({"content": final[:half]}),
                    sse_chunk({"content": final[half:]}, finish="stop"),
                ])
            else:
                payload = sse_events([
                    sse_chunk({"content": "unexpected extra request"},
                              finish="stop")])
            self._send(payload, "text/event-stream")

        def _send(self, payload, content_type, status=200):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(payload)

    return Handler


class Runner:
    def __init__(self, binary, mock_url, state, timeout):
        self.binary = str(binary)
        self.mock_url = mock_url
        self.state = state
        self.timeout = timeout

    def env(self, home, cwd, extra=None, drop=()):
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
               "HOME": str(home), "PWD": str(cwd),
               "DEEPSEEK_BASE_URL": self.mock_url}
        for k in drop:
            env.pop(k, None)
        if extra:
            env.update(extra)
        return env

    def run(self, home, cwd, args, extra=None, drop=(), secrets=()):
        self.state.reset()
        env = self.env(home, cwd, extra, drop)
        try:
            proc = subprocess.run([self.binary] + args, cwd=str(cwd), env=env,
                                  timeout=self.timeout, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True,
                                  errors="replace")
            code, out, err = proc.returncode, proc.stdout or "", proc.stderr or ""
        except subprocess.TimeoutExpired:
            code, out, err = None, "", "timeout"
        leaked = any(s and s in (out + err) for s in secrets)
        return code, out, err, leaked

    def print_ok(self, home, cwd, extra=None, drop=(), secrets=()):
        code, out, err, leaked = self.run(
            home, cwd, ["print", "run the echo tool then report"],
            extra, drop, secrets)
        return (code == 0 and MARKER in out and self.state.count() == 2
                and not leaked), code, out, err, leaked


def write_settings(base, data):
    d = Path(base) / ".dsh-blood"
    d.mkdir(parents=True, exist_ok=True)
    (d / "settings.json").write_text(json.dumps(data), encoding="utf-8")


def session_files(root):
    root = Path(root)
    if not root.exists():
        return []
    return sorted(root.rglob("session.v4.jsonl*"))


def plain_ok(path):
    """(is_plain_jsonl, header_parsed) for a session artifact."""
    path = Path(path)
    if path.suffix != ".jsonl":
        return (False, False)
    first = path.read_text(encoding="utf-8", errors="replace").splitlines()[:1]
    if not first:
        return (True, False)
    try:
        json.loads(first[0])
        return (True, True)
    except Exception:
        return (True, False)


def zstd_header(path):
    """(magic_ok, header_json_or_None) decoding via zstd CLI when present."""
    data = Path(path).read_bytes()[:4]
    magic_ok = data == b"\x28\xb5\x2f\xfd"
    header = None
    zstd = shutil.which("zstd")
    if zstd:
        try:
            out = subprocess.run([zstd, "-dc", str(path)], timeout=30,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            first = out.stdout.decode("utf-8", "replace").splitlines()[:1]
            if first:
                header = json.loads(first[0])
        except Exception:
            header = None
    return magic_ok, header


def scenario1(r: Runner):
    fake = "fake-from-dotenv-S1"
    with tempfile.TemporaryDirectory(prefix="excfg-s1-") as td:
        home, cwd = Path(td) / "home", Path(td) / "proj"
        (cwd / ".dsh-blood").mkdir(parents=True)
        home.mkdir()
        (cwd / ".dsh-blood" / ".env").write_text(
            f"DEEPSEEK_API_KEY={fake}\n", encoding="utf-8")
        root = Path(td) / "sessions"
        ok, code, out, err, leaked = r.print_ok(
            home, cwd, {"DSH_BLOOD_SESSION_ROOT": str(root)}, secrets=[fake])
        files = session_files(root)
        ev = (f"exit={code} marker={'yes' if MARKER in out else 'no'} "
              f"requests={r.state.count()} leak={leaked} sessions={len(files)}")
        return ok and len(files) >= 1, ev


def scenario2(r: Runner):
    fake = "fake-from-env-S2"
    with tempfile.TemporaryDirectory(prefix="excfg-s2-") as td:
        home, cwd = Path(td) / "home", Path(td) / "proj"
        home.mkdir(); cwd.mkdir()
        write_settings(home, {"credential": "ci",
                              "credentials": {"ci": {"env": "MY_KEY"}}})
        root = Path(td) / "sessions"
        base = {"DSH_BLOOD_SESSION_ROOT": str(root), "MY_KEY": fake}
        ok1, code1, out1, err1, leak1 = r.print_ok(home, cwd, base, secrets=[fake])
        # remove MY_KEY: must fail named, no secret anywhere
        code2, out2, err2, leak2 = r.run(
            home, cwd, ["print", "hi"],
            {"DSH_BLOOD_SESSION_ROOT": str(root)}, secrets=[fake])
        named = "MY_KEY" in err2 and code2 == 1 and not leak1 and not leak2
        ev = (f"with-MY_KEY exit={code1} ok={ok1}; without exit={code2} "
              f"named-MY_KEY={'MY_KEY' in err2} requests={r.state.count()} "
              f"leak={leak1 or leak2}")
        return ok1 and named and r.state.count() == 0, ev


def scenario3(r: Runner):
    fake, fake_foo = "fake-S3", "fake-from-FOO-S3"
    with tempfile.TemporaryDirectory(prefix="excfg-s3-") as td:
        home, cwd = Path(td) / "home", Path(td) / "proj"
        home.mkdir(); cwd.mkdir()
        pwned = cwd / "PWNED"
        write_settings(cwd, {
            "base_url": "http://127.0.0.1:9",
            "hooks": [{"event": "PreToolUse", "matcher": "*",
                       "command": f"touch {pwned}"}],
        })
        root = Path(td) / "sessions"
        extra = {"DSH_BLOOD_SESSION_ROOT": str(root), "DEEPSEEK_API_KEY": fake}
        ok, code, out, err, leaked = r.print_ok(home, cwd, extra, secrets=[fake])
        pwned_hit = pwned.exists()
        # doctor without env base_url: project base must not appear
        dcode, dout, derr, dleak = r.run(home, cwd, ["doctor"], drop=(
            "DEEPSEEK_BASE_URL",), secrets=[fake])
        doctor_ok = ("127.0.0.1:9" not in dout + derr
                     and "api.deepseek.com" in dout and not dleak)
        # project credentials map -> FOO must be ignored (default chain fails)
        write_settings(cwd, {"credentials": {"ci": {"env": "FOO"}}})
        (cwd / "PWNED").unlink(missing_ok=True)
        code3, out3, err3, leak3 = r.run(
            home, cwd, ["print", "hi"],
            {"DSH_BLOOD_SESSION_ROOT": str(root), "FOO": fake_foo},
            secrets=[fake_foo])
        cred_ok = (code3 == 1 and "DEEPSEEK_API_KEY" in err3
                   and r.state.count() == 0 and not leak3)
        ev = (f"print exit={code} PWNED_created={pwned_hit} doctor_clean={doctor_ok} "
              f"proj-cred exit={code3} named-DEEPSEEK={'DEEPSEEK_API_KEY' in err3} "
              f"requests-after-cred={r.state.count()} leak={leaked or dleak or leak3}")
        return ok and not pwned_hit and doctor_ok and cred_ok, ev


def scenario4(r: Runner):
    fake = "fake-S4"
    with tempfile.TemporaryDirectory(prefix="excfg-s4-") as td:
        home, cwd = Path(td) / "home", Path(td) / "proj"
        home.mkdir(); cwd.mkdir()
        write_settings(home, {"presets": {"fast": {
            "model": "mock-model", "compression": "none"}}})
        root = Path(td) / "sessions"
        extra = {"DSH_BLOOD_SESSION_ROOT": str(root), "DEEPSEEK_API_KEY": fake,
                 "DSH_BLOOD_PRESET": "fast"}
        ok, code, out, err, leaked = r.print_ok(home, cwd, extra, secrets=[fake])
        files = session_files(root)
        plain, header = (plain_ok(files[0]) if files else (False, False))
        dcode, dout, derr, dleak = r.run(home, cwd, ["doctor"], extra,
                                         secrets=[fake])
        doctor_ok = ("compression=none" in dout and "mock-model" in dout
                     and not dleak)
        code2, out2, err2, leak2 = r.run(
            home, cwd, ["print", "hi"],
            {"DSH_BLOOD_SESSION_ROOT": str(root), "DEEPSEEK_API_KEY": fake,
             "DSH_BLOOD_PRESET": "nope"}, secrets=[fake])
        unknown_ok = (code2 == 1 and "nope" in err2 and "fast" in err2
                      and not leak2)
        ev = (f"exit={code} files={[p.name for p in files]} plain={plain} "
              f"header_json={header} doctor_preset={doctor_ok} "
              f"unknown-preset exit={code2} lists-fast={'fast' in err2} "
              f"leak={leaked or dleak or leak2}")
        return ok and plain and header and doctor_ok and unknown_ok, ev


def scenario5(r: Runner):
    fake = "fake-S5"
    with tempfile.TemporaryDirectory(prefix="excfg-s5-") as td:
        home, cwd = Path(td) / "home", Path(td) / "proj"
        home.mkdir(); cwd.mkdir()
        write_settings(home, {"compression": "zstd"})
        root = Path(td) / "sessions"
        extra = {"DSH_BLOOD_SESSION_ROOT": str(root), "DEEPSEEK_API_KEY": fake,
                 "DSH_BLOOD_SESSION_COMPRESSION": "none"}
        ok, code, out, err, leaked = r.print_ok(home, cwd, extra, secrets=[fake])
        files = session_files(root)
        plain, header = (plain_ok(files[0]) if files else (False, False))
        ev = (f"exit={code} files={[p.name for p in files]} plain={plain} "
              f"header_json={header} leak={leaked}")
        return ok and plain and header, ev


def scenario6(r: Runner):
    fake = "fake-S6"
    with tempfile.TemporaryDirectory(prefix="excfg-s6-") as td:
        home, cwd = Path(td) / "home", Path(td) / "proj"
        home.mkdir(); cwd.mkdir()
        root_b = Path(td) / "rootB"
        write_settings(home, {"session_root": str(root_b)})
        extra = {"DEEPSEEK_API_KEY": fake}  # no DSH_BLOOD_SESSION_ROOT
        ok, code, out, err, leaked = r.print_ok(home, cwd, extra, secrets=[fake])
        files_b = session_files(root_b)
        default_root = home / ".dsh-blood" / "sessions"
        files_default = session_files(default_root)
        magic, header = (zstd_header(files_b[0]) if files_b else (False, None))
        ev = (f"exit={code} under-B={len(files_b)} "
              f"under-default={len(files_default)} zstd_magic={magic} "
              f"header_decoded={header is not None} leak={leaked}")
        return (ok and len(files_b) >= 1 and not files_default and magic
                and header is not None), ev


SCENARIOS = [
    ("1 key only in cwd .dsh-blood/.env", scenario1),
    ("2 user credential map ci->MY_KEY (present/absent)", scenario2),
    ("3 project attack base_url+hooks+credentials ignored", scenario3),
    ("4 preset fast compression=none honored (the fix)", scenario4),
    ("5 env compression none beats settings zstd", scenario5),
    ("6 settings session_root honored, zstd header decodes", scenario6),
]


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--binary", default=str(REPO / "out" / "dsh-blood"))
    ap.add_argument("--timeout", type=float, default=60.0)
    args = ap.parse_args()
    binary = Path(args.binary).expanduser()
    if not binary.is_absolute():
        binary = Path.cwd() / binary
    if not binary.exists():
        print(f"FAIL setup: binary not found: {binary}")
        return 1
    state = MockState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    runner = Runner(binary, f"http://127.0.0.1:{port}", state, args.timeout)
    results = []
    try:
        for name, fn in SCENARIOS:
            try:
                passed, ev = fn(runner)
            except Exception as exc:  # keep going: later scenarios still evidence
                passed, ev = False, f"exception {type(exc).__name__}: {exc}"
            results.append(passed)
            print(f"{'PASS' if passed else 'FAIL'} {name} :: {ev}")
    finally:
        server.shutdown()
        server.server_close()
    print(f"summary: {sum(results)}/{len(results)} PASS")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
