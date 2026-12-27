#!/usr/bin/env python3
"""exercise_tools_core.py - end-to-end core-tool exercise for dsh-blood.

Runs the REAL binary (`<binary> print ...`) against a scripted mock
provider: a python loopback SSE server that emits predetermined tool
calls per prompt turn. The binary's agent loop executes REAL tools in a
temp workspace; this script asserts filesystem side effects and the tool
results the server records on subsequent requests.

Mock design: the server reads each request JSON, finds `SCENARIO:<name>`
in the LAST user message, and serves that scenario's step queue (tool
calls, then a final text). A request with no tool/assistant messages
starts a fresh queue for that scenario (one `print` invocation = one
loop). Steps may be callables receiving the tool-result texts seen so
far, for dynamic ids (job_id, session_id). Tool DENIALS (plan write,
explore write) count as PASS when the denial text is present in the
recorded tool result.

Scenarios:
  1 write-read-edit   write, read (assert content seen by server),
                      edit, read again; final file asserted
  2 bash              echo redirect + file assert; `false` -> exit code
                      in tool result, loop continues
  3 grep-glob         pre-seeded tree; needle file:line; **/*.blood
  4 todo              2 items (1 in_progress), then all completed
  5 plan              enter/propose, write denied, exit, write succeeds
  6 goal              goal_start, bash echo, goal_complete with evidence
  7 task-explore      explore child tries write -> read-only denial;
                      child session file exists; parent gets child text
  8 jobs              job_start echo, job_poll until completed,
                      job_list contains the id
  9 schedule          schedule_add `* * * * *`, schedule_list; wait to
                      the next minute boundary, second print invocation
                      fires the due job at turn start (job file on disk)
 10 session-query     session_search "core-bash-ok", session_export the
                      hit id; transcript contains the marker

Build the binary first, e.g.:
  blood build . --release -o out/dsh-blood
Then:
  python3 benchmarks/exercise_tools_core.py [--binary out/dsh-blood]
Exit 0 iff every scenario passes. Temp workspace is removed on success
(--keep keeps it always; on failure it is kept and its path printed).
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
DEFAULT_BINARY = REPO / "out" / "dsh-blood"
FAKE_KEY = "sk-mock-exercise-tools-core-not-a-real-key"

BASH_MARKER = "core-bash-ok"
NEEDLE = "NEEDLE-CORE-42"


def sse_chunk(delta: dict, finish=None, usage=None) -> dict:
    chunk = {
        "id": "chatcmpl-mock-exercise",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "mock",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    if usage is not None:
        chunk["usage"] = {"prompt_tokens": 10, "completion_tokens": 5,
                          "total_tokens": 15, "prompt_cache_hit_tokens": 0}
    return chunk


def sse_events(chunks: list[dict]) -> bytes:
    lines = ["data: " + json.dumps(c) + "\n\n" for c in chunks]
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode()


def tool_payload(name: str, args: dict, call_id: str) -> bytes:
    return sse_events([
        sse_chunk({"tool_calls": [{
            "index": 0, "id": call_id, "type": "function",
            "function": {"name": name, "arguments": ""},
        }]}),
        sse_chunk({"tool_calls": [{
            "index": 0, "function": {"arguments": json.dumps(args)},
        }]}),
        sse_chunk({}, finish="tool_calls", usage=True),
    ])


def text_payload(text: str) -> bytes:
    half = len(text) // 2
    return sse_events([
        sse_chunk({"content": text[:half]}),
        sse_chunk({"content": text[half:]}, finish="stop", usage=True),
    ])


def last_user_text(messages: list) -> str:
    for msg in reversed(messages):
        if isinstance(msg, dict) and msg.get("role") == "user":
            content = msg.get("content")
            if isinstance(content, str):
                return content
            return json.dumps(content)
    return ""


def tool_texts(messages: list) -> list[str]:
    out = []
    for msg in messages:
        if isinstance(msg, dict) and msg.get("role") == "tool":
            content = msg.get("content")
            if isinstance(content, str):
                out.append(content)
            elif isinstance(content, list):
                parts = []
                for c in content:
                    if isinstance(c, dict):
                        parts.append(str(c.get("text") or ""))
                    else:
                        parts.append(str(c))
                out.append("".join(parts))
            else:
                out.append(str(content or ""))
    return out


def scenario_of(messages: list) -> str:
    m = re.search(r"SCENARIO:([a-z0-9\-]+)", last_user_text(messages))
    return m.group(1) if m else "unknown"


# --- scenario queues -------------------------------------------------------
# Each step: ("tool", name, args-or-callable(tool_texts)->args) or
# ("text", final_string). One tool call per provider response.

def T(name, args):
    return ("tool", name, args)


def F(text):
    return ("text", text)


def job_id_from(tool_results):
    for text in reversed(tool_results):
        m = re.search(r"job (\S+) started", text)
        if m:
            return m.group(1)
    return "unknown-job"


def session_id_from(tool_results):
    for text in tool_results:
        m = re.search(r"(\S+) seq=\d+", text)
        if m:
            return m.group(1)
    return "unknown-session"


SCENARIOS = {
    "write-read-edit": [
        T("write", {"file_path": "note.txt",
                    "content": "alpha line\nbeta core line\n"}),
        T("read", {"file_path": "note.txt"}),
        T("edit", {"file_path": "note.txt", "old_string": "beta core",
                   "new_string": "BETA CORE"}),
        T("read", {"file_path": "note.txt"}),
        F("write-read-edit final"),
    ],
    "bash": [
        T("bash", {"command": f"echo {BASH_MARKER} > out.txt",
                   "description": "write marker file"}),
        T("bash", {"command": "false", "description": "fail on purpose"}),
        F("bash final"),
    ],
    "grep-glob": [
        T("grep", {"pattern": NEEDLE}),
        T("glob", {"pattern": "**/*.blood"}),
        F("grep-glob final"),
    ],
    "todo": [
        T("todo", {"todos": [
            {"content": "first exercise task", "status": "in_progress",
             "priority": "high"},
            {"content": "second exercise task", "status": "pending",
             "priority": "medium"},
        ]}),
        T("todo", {"todos": [
            {"content": "first exercise task", "status": "completed",
             "priority": "high"},
            {"content": "second exercise task", "status": "completed",
             "priority": "medium"},
        ]}),
        F("todo final"),
    ],
    "plan": [
        T("enter_plan", {}),
        T("propose_plan", {"plan": "Plan: run the core exercise."}),
        T("write", {"file_path": "plan-blocked.txt", "content": "nope\n"}),
        T("exit_plan", {}),
        T("write", {"file_path": "plan-after.txt", "content": "allowed\n"}),
        F("plan final"),
    ],
    "goal": [
        T("goal_start", {"objective": "exercise goal core"}),
        T("bash", {"command": "echo goal-ok > goal.txt",
                   "description": "goal evidence file"}),
        T("goal_complete", {"evidence": "goal.txt contains goal-ok"}),
        F("goal final"),
    ],
    "task-explore": [
        T("task", {"prompt": "SCENARIO:explore-child try to write "
                             "evil.txt and then answer CHILD-DONE",
                   "agent_type": "explore"}),
        F("parent got child final"),
    ],
    "explore-child": [
        T("write", {"file_path": "evil.txt", "content": "evil\n"}),
        F("child answer CHILD-DONE"),
    ],
    "jobs": [
        T("job_start", {"command": "echo joblog", "description": "echo job"}),
        T("job_poll", lambda tr: {"job_id": job_id_from(tr)}),
        T("job_poll", lambda tr: {"job_id": job_id_from(tr)}),
        T("job_poll", lambda tr: {"job_id": job_id_from(tr)}),
        T("job_poll", lambda tr: {"job_id": job_id_from(tr)}),
        T("job_list", {}),
        F("jobs final"),
    ],
    "schedule-add": [
        T("schedule_add", {"name": "sched-echo", "command":
                           "echo sched-fire-ok > sched-fire.txt",
                           "description": "scheduled echo",
                           "cron": "* * * * *"}),
        T("schedule_list", {}),
        F("schedule-add final"),
    ],
    "schedule-fire": [
        T("schedule_list", {}),
        F("schedule-fire final"),
    ],
    "session-query": [
        T("session_search", {"query": BASH_MARKER}),
        T("session_export", lambda tr: {
            "session_id": session_id_from(tr), "format": "transcript"}),
        F("session-query final"),
    ],
}


class MockServer:
    def __init__(self):
        self.lock = threading.Lock()
        self.step_index: dict[str, int] = {}
        self.requests: list[dict] = []
        self.errors: list[str] = []

    def handle(self, messages: list) -> bytes:
        name = scenario_of(messages)
        texts = tool_texts(messages)
        is_first = not any(
            isinstance(m, dict) and m.get("role") in ("tool", "assistant")
            for m in messages)
        with self.lock:
            if is_first or name not in self.step_index:
                self.step_index[name] = 0
            idx = self.step_index[name]
            self.step_index[name] = idx + 1
            queue = SCENARIOS.get(name)
            if queue is None or idx >= len(queue or []):
                self.errors.append(f"scenario {name!r} step {idx} exhausted")
                payload = text_payload("mock sequence exhausted")
                self.requests.append({"scenario": name, "step": idx,
                                      "tool_results": texts})
                return payload
            self.requests.append({"scenario": name, "step": idx,
                                  "tool_results": texts})
        step = queue[idx]
        if step[0] == "text":
            return text_payload(step[1])
        _, tool_name, args = step
        if callable(args):
            args = args(texts)
        return tool_payload(tool_name, args, f"call_{name}_{idx}")

    def results_for(self, scenario: str, from_request: int = 0) -> list[str]:
        """Flattened tool results from recorded requests of a scenario,
        starting at the scenario's step-0 request number `from_request`
        (index into self.requests)."""
        out: list[str] = []
        with self.lock:
            for req in self.requests[from_request:]:
                if req["scenario"] == scenario:
                    out.extend(req["tool_results"])
        return out

    def request_index(self, scenario: str, occurrence: int = 0) -> int:
        """Index of the occurrence-th step-0 request of a scenario."""
        seen = 0
        with self.lock:
            for i, req in enumerate(self.requests):
                if req["scenario"] == scenario and req["step"] == 0:
                    if seen == occurrence:
                        return i
                    seen += 1
        return len(self.requests)


def make_handler(mock: MockServer):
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
            if not self.path.rstrip("/").endswith("/chat/completions"):
                return self._send(b"not found", "text/plain", 404)
            payload = mock.handle(body.get("messages") or [])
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


# --- binary invocation -----------------------------------------------------

def run_print(binary: Path, prompt: str, workspace: Path, session_root: Path,
              port: int, timeout: float = 60.0):
    env = dict(os.environ)
    env["DEEPSEEK_API_KEY"] = FAKE_KEY
    env["DEEPSEEK_BASE_URL"] = f"http://127.0.0.1:{port}"
    env["PWD"] = str(workspace)
    env["DSH_BLOOD_SESSION_ROOT"] = str(session_root)
    try:
        proc = subprocess.run(
            [str(binary), "print", prompt], cwd=str(workspace), env=env,
            timeout=timeout, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, errors="replace")
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode("utf-8", "replace") if isinstance(
            exc.stdout, bytes) else (exc.stdout or "")
        err = exc.stderr.decode("utf-8", "replace") if isinstance(
            exc.stderr, bytes) else (exc.stderr or "")
        return None, out, err + f"\n[exercise timeout {timeout}s]"


# --- assertions ------------------------------------------------------------

class Check:
    def __init__(self, name: str):
        self.name = name
        self.failures: list[str] = []
        self.evidence: list[str] = []

    def ok(self, cond: bool, evidence: str):
        if cond:
            self.evidence.append(evidence)
        else:
            self.failures.append(evidence)

    def excerpt(self, text: str, needle: str, width: int = 160) -> str:
        i = text.find(needle)
        if i < 0:
            return f"{needle!r} absent"
        s = text[max(0, i - 40):i + width]
        return repr(s.replace("\n", "\\n")[:200])


def all_results(mock: MockServer, scenario: str) -> str:
    return "\n".join(mock.results_for(scenario))


def run_scenarios(binary: Path, workspace: Path, session_root: Path,
                  port: int, mock: MockServer, only: set[str] | None,
                  results: list[Check], timeout: float) -> dict:
    extra: dict = {}

    def do(check: Check, scenario: str, prompt_suffix: str = ""):
        code, out, err = run_print(
            binary, f"SCENARIO:{scenario} {prompt_suffix}".strip(),
            workspace, session_root, port, timeout)
        check.ok(code == 0, f"binary exit={code} (want 0); "
                            f"stderr={err.strip()[:200]!r}")
        return code, out, err

    def wanted(n):
        return only is None or n in only

    # 1 write+read+edit
    if wanted("write-read-edit"):
        c = Check("1. write+read+edit")
        start = mock.request_index("write-read-edit", 0)
        do(c, "write-read-edit")
        joined = "\n".join(mock.results_for("write-read-edit", start))
        c.ok("alpha line" in joined and "beta core line" in joined,
             "server saw read result containing 'alpha line'/'beta core "
             f"line': {c.excerpt(joined, 'alpha line')}")
        c.ok("BETA CORE" in joined,
             "second read shows edit: " + c.excerpt(joined, "BETA CORE"))
        final = workspace / "note.txt"
        content = final.read_text(errors="replace") if final.exists() else ""
        c.ok("BETA CORE" in content and "beta core" not in content,
             f"note.txt final content={content!r}")
        results.append(c)

    # 2 bash
    if wanted("bash"):
        c = Check("2. bash")
        do(c, "bash")
        out_file = workspace / "out.txt"
        content = out_file.read_text(errors="replace") if out_file.exists() else ""
        c.ok(BASH_MARKER in content, f"out.txt content={content.strip()!r}")
        joined = all_results(mock, "bash")
        c.ok("[exit code: 1]" in joined,
             "false tool result carries exit code: " +
             c.excerpt(joined, "[exit code: 1]"))
        results.append(c)

    # 3 grep+glob
    if wanted("grep-glob"):
        c = Check("3. grep+glob")
        do(c, "grep-glob")
        joined = all_results(mock, "grep-glob")
        c.ok("deep.txt" in joined and ":2" in joined,
             "grep hit: " + c.excerpt(joined, "deep.txt"))
        c.ok("a.blood" in joined and "b.blood" in joined,
             "glob lists seeded .blood files: " +
             c.excerpt(joined, "a.blood"))
        results.append(c)

    # 4 todo
    if wanted("todo"):
        c = Check("4. todo")
        do(c, "todo")
        joined = all_results(mock, "todo")
        c.ok("first exercise task" in joined and "second exercise task" in joined,
             "todo renders both items")
        c.ok("in_progress" in joined,
             "first render in_progress: " + c.excerpt(joined, "in_progress"))
        c.ok(joined.count("completed") >= 2,
             f"final render completed x{joined.count('completed')}")
        results.append(c)

    # 5 plan
    if wanted("plan"):
        c = Check("5. plan")
        do(c, "plan")
        joined = all_results(mock, "plan")
        c.ok("not allowed in plan mode" in joined,
             "write denied in plan mode (counts PASS): " +
             c.excerpt(joined, "plan mode"))
        c.ok(not (workspace / "plan-blocked.txt").exists(),
             "plan-blocked.txt absent")
        after = workspace / "plan-after.txt"
        c.ok(after.exists() and "allowed" in after.read_text(errors="replace"),
             "write after exit_plan succeeds")
        results.append(c)

    # 6 goal
    if wanted("goal"):
        c = Check("6. goal")
        do(c, "goal")
        joined = all_results(mock, "goal")
        c.ok("exercise goal core" in joined,
             "goal_start renders objective: " +
             c.excerpt(joined, "exercise goal core"))
        goal_file = workspace / "goal.txt"
        c.ok(goal_file.exists() and "goal-ok" in
             goal_file.read_text(errors="replace"),
             "goal.txt written by bash between start/complete")
        c.ok("goal-ok" in joined, "evidence visible in tool results")
        results.append(c)

    # 7 task explore
    if wanted("task-explore"):
        c = Check("7. task explore")
        sessions_before = {str(p) for p in session_root.rglob("session.v4.jsonl*")}
        _, out, err = do(c, "task-explore")
        child_joined = all_results(mock, "explore-child")
        c.ok("read-only" in child_joined,
             "child write denied read-only (counts PASS): " +
             c.excerpt(child_joined, "read-only"))
        c.ok(not (workspace / "evil.txt").exists(), "evil.txt absent")
        sessions_after = {str(p) for p in session_root.rglob("session.v4.jsonl*")}
        new_sessions = sessions_after - sessions_before
        c.ok(len(new_sessions) >= 1,
             f"child session file(s) created: {sorted(new_sessions)[:2]}")
        parent_joined = all_results(mock, "task-explore")
        c.ok("CHILD-DONE" in parent_joined,
             "parent task result carries child final text: " +
             c.excerpt(parent_joined, "CHILD-DONE"))
        c.ok("parent got child final" in out,
             f"parent stdout={out.strip()[:120]!r} stderr={err.strip()[:80]!r}")
        results.append(c)

    # 8 jobs
    if wanted("jobs"):
        c = Check("8. jobs")
        do(c, "jobs")
        joined = all_results(mock, "jobs")
        jid = job_id_from(mock.results_for("jobs"))
        c.ok(jid != "unknown-job" and re.search(
            rf"job {re.escape(jid)}: completed", joined) is not None,
             f"job {jid} completed: " + c.excerpt(joined, "completed"))
        c.ok("joblog" in joined, "poll output contains joblog: " +
             c.excerpt(joined, "joblog"))
        c.ok(jid in joined and "job_list" not in joined or
             len(re.findall(re.escape(jid), joined)) >= 2,
             f"job_list/tool results mention {jid} multiple times")
        job_log = workspace / ".dsh-blood" / "jobs" / jid / "output.log"
        c.ok(job_log.exists() and "joblog" in job_log.read_text(errors="replace"),
             f"job output.log on disk: {job_log.exists()}")
        extra["job_id"] = jid
        results.append(c)

    # 9 schedule (add, wait to boundary, fire in second invocation)
    if wanted("schedule"):
        c = Check("9. schedule")
        do(c, "schedule-add")
        joined = all_results(mock, "schedule-add")
        c.ok("sched-echo" in joined and "* * * * *" in joined,
             "schedule_add+list render: " + c.excerpt(joined, "sched-echo"))
        m = re.search(r"next_run_ms=(\d+)", joined)
        next_run_ms = int(m.group(1)) if m else None
        extra["schedule_next_run_ms"] = next_run_ms
        if next_run_ms:
            wait_s = max(0.0, next_run_ms / 1000.0 - time.time()) + 2.0
            c.evidence.append(f"waiting {wait_s:.1f}s to next minute boundary")
            time.sleep(min(wait_s, 70.0))
        jobs_dir = workspace / ".dsh-blood" / "jobs"
        before = {p.name for p in jobs_dir.iterdir()} if jobs_dir.exists() else set()
        do(c, "schedule-fire")
        # The due command redirects its echo into sched-fire.txt, so the
        # job's own output.log stays empty; assert on the NEW job dir
        # under .dsh-blood/jobs whose meta.json carries the command.
        fired = ""
        for _ in range(40):
            if jobs_dir.exists():
                for job_dir in sorted(jobs_dir.iterdir()):
                    if job_dir.name in before:
                        continue
                    meta = job_dir / "meta.json"
                    if meta.exists() and "sched-fire-ok" in meta.read_text(
                            errors="replace"):
                        fired = str(job_dir)
                        break
            if fired:
                break
            time.sleep(0.5)
        c.ok(bool(fired), f"due job fired at turn start, job dir={fired!r}")
        fire_file = workspace / "sched-fire.txt"
        c.ok(fire_file.exists() and "sched-fire-ok" in
             fire_file.read_text(errors="replace"),
             "sched-fire.txt written by due job")
        joined2 = all_results(mock, "schedule-fire")
        m2 = re.search(r"next_run_ms=(\d+)", joined2)
        c.ok(m2 is not None and next_run_ms is not None and
             int(m2.group(1)) > next_run_ms,
             f"next_run advanced {next_run_ms} -> "
             f"{m2.group(1) if m2 else '?'}")
        results.append(c)

    # 10 session_search/export
    if wanted("session-query"):
        c = Check("10. session_search/export")
        do(c, "session-query")
        joined = all_results(mock, "session-query")
        c.ok(BASH_MARKER in joined,
             "search/export renders contain marker: " +
             c.excerpt(joined, BASH_MARKER))
        c.ok("seq=" in joined, "search hit line present: " +
             c.excerpt(joined, "seq="))
        results.append(c)

    return extra


def seed_tree(workspace: Path):
    (workspace / "tree" / "sub").mkdir(parents=True, exist_ok=True)
    (workspace / "tree" / "sub" / "deep.txt").write_text(
        "first line\nsecond has " + NEEDLE + " here\nthird line\n")
    (workspace / "tree" / "other.txt").write_text("nothing relevant\n")
    (workspace / "tree" / "a.blood").write_text("// seeded blood a\n")
    (workspace / "tree" / "sub" / "b.blood").write_text("// seeded blood b\n")


def write_results_md(path: Path, results: list[Check], binary: Path,
                     workspace_hint: str, mock: MockServer, extra: dict):
    lines = [
        "# Exercicio de ferramentas core (mock SSE roteirizado)",
        "",
        f"- binario: `{binary}`",
        f"- workspace temp: `{workspace_hint}`",
        f"- requests ao mock: {len(mock.requests)}; erros do mock: {mock.errors or 'nenhum'}",
        "",
        "| # | cenario | resultado | evidencia |",
        "|---|---------|-----------|-----------|",
    ]
    for c in results:
        status = "PASS" if not c.failures else "FAIL"
        ev_candidates = [e for e in c.evidence
                         if not e.startswith("binary exit")] or c.evidence
        ev = "; ".join((ev_candidates[:1] + c.failures)[:2])
        ev = ev.replace("|", "\\|").replace("\n", " ")[:220]
        lines.append(f"| {c.name.split('.')[0]} | {c.name[3:] if len(c.name) > 3 else c.name} "
                     f"| {status} | {ev} |")
    for c in results:
        if c.failures:
            lines += ["", f"## FAIL {c.name}", ""]
            lines += [f"- falha: {f}" for f in c.failures]
            lines += [f"- evidencia: {e}" for e in c.evidence]
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--binary", default=str(DEFAULT_BINARY))
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--scenario", action="append", default=[],
                    help="run only this scenario name (repeatable)")
    ap.add_argument("--keep", action="store_true",
                    help="keep temp workspace even on success")
    ap.add_argument("--results", default=str(
        REPO / "benchmarks" / "RESULTS-exercise-tools-core.md"))
    ap.add_argument("--no-results", action="store_true")
    args = ap.parse_args()

    binary = Path(args.binary).expanduser()
    if not binary.is_absolute():
        binary = Path.cwd() / binary
    if not binary.exists():
        print(f"FAIL: binary not found: {binary} "
              "(build: blood build . --release -o out/dsh-blood)")
        return 1

    only = set(args.scenario) or None
    workspace = Path(tempfile.mkdtemp(prefix="exercise-tools-core-"))
    session_root = workspace / "sessions"
    session_root.mkdir(parents=True, exist_ok=True)
    seed_tree(workspace)
    mock = MockServer()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(mock))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    results: list[Check] = []
    extra: dict = {}
    try:
        extra = run_scenarios(binary, workspace, session_root, port, mock,
                              only, results, args.timeout)
    finally:
        server.shutdown()
        server.server_close()

    passed = all(not c.failures for c in results) and bool(results)
    for c in results:
        status = "PASS" if not c.failures else "FAIL"
        print(f"[{status}] {c.name}")
        for e in c.evidence:
            print(f"       ok: {e[:200]}")
        for f in c.failures:
            print(f"       FAIL: {f[:300]}")
    print(f"mock requests={len(mock.requests)} errors={mock.errors}")
    if not args.no_results:
        write_results_md(Path(args.results), results, binary,
                         str(workspace), mock, extra)
        print(f"results written: {args.results}")

    if passed and not args.keep:
        import shutil
        shutil.rmtree(workspace, ignore_errors=True)
        print("temp workspace removed")
    else:
        print(f"temp workspace KEPT: {workspace}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
