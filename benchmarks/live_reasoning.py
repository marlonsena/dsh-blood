#!/usr/bin/env python3
"""live_reasoning.py - exercise reasoning_content end to end, live.

The 2026-12-27 live Ember run passed but the model returned no reasoning
blocks, so the reasoning replay path (assembler reasoning chunks -> session
records -> request replay -> ACP replay) was never exercised live. This
script forces the issue with a hard multi-step prompt that requires a bash
tool call midway, then a second ACP turn in the same session.

Phases:
  1. `print`  binary run with the hard prompt (tool call -> request 2 must
     replay the assistant message, reasoning_content included if produced).
  2. Decode every session file produced under the temp session root with
     system `zstd -dc`; inspect ONLY event-type sequence and whether
     assistant/message records carry reasoning-chunks with non-empty text
     (counts + total chars; reasoning text is never dumped anywhere).
  3. ACP drive: spawn `acp`, initialize, session/new, prompt 1 (same hard
     prompt, tool call auto-allowed), prompt 2 (follow-up that only makes
     sense with turn-1 history replayed). Success of prompt 2 without a
     provider 400 proves session-history replay including reasoning_content
     when present.
  4. Only if no reasoning was seen anywhere: a direct curl streaming
     probe of the raw endpoint (same curl transport the binary uses;
     key only in a 0600 temp curl-config file, deleted after, never in
     argv), counting delta fields (reasoning_content vs content vs
     tool_calls). Two variants: plain (mirrors the openai wire shape the
     binary sends) and with reasoning_effort=high. Counts only, no
     content recorded. This separates "provider emits no reasoning",
     "provider needs reasoning_effort requested", and "binary drops
     reasoning" (urllib gets a 403 from this endpoint, hence curl).

Key handling (same pattern as benchmarks/live_test.py, stricter): the
oc_sk_e79... key is read in-memory from ~/.dsh/.credentials.yaml, injected
into child env only, asserted absent from argv and from every captured
output; RESULTS is scanned for it before writing. No key value is ever
printed or written to the repo.

Outputs: sanitized transcript + JSON summary on stdout; RESULTS markdown
written to benchmarks/RESULTS-live-reasoning.md by default
(--no-write-results to skip). Runtime budget < 5 min total.

Exit codes: 0 evidence gathered (reasoning PASS/FAIL is reported in the
summary, an honest "provider emitted no reasoning" is a finding, not a
script crash); 1 infrastructure failure (binary error/timeout/leak).
"""
import argparse
import json
import os
import re
import select
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
DEFAULT_BINARY = REPO / "out" / "dsh-blood"
DEFAULT_RESULTS = HERE / "RESULTS-live-reasoning.md"
CRED_FILE = Path.home() / ".dsh" / ".credentials.yaml"
BASE_URL = "https://opencode.ai/inference/openai/v1"
ENDPOINT_HOST = "opencode.ai"
MODEL = "muse-ember-1.1"
WIRE = "openai"
SESSION_ROOT = Path("/tmp/dsh-blood-live-reasoning/sessions")
WORKDIR = Path("/tmp/dsh-blood-live-reasoning/work")
REDACTED = "[REDACTED]"
OVERALL_BUDGET_S = 270.0

# 17*24+13 = 421; 421 split over 7 days = 60/day, remainder 1.
PROMPT_1 = (
    "Use the bash tool to compute 17*24+13. Then reason step by step, "
    "showing your work: a reading group has that many pages to split "
    "equally among 7 days, with the remainder read on day 8. How many "
    "full pages per day for 7 days, and what is the remainder? End your "
    "answer with exactly this format: ANSWER: <total>, <full per day>, "
    "<remainder>"
)
PROMPT_2 = (
    "From your previous answer only: what was the remainder when those "
    "pages were split among 7 days? Reply with exactly: REMAINDER: <n>"
)
PROBE_PROMPT = (
    "A warehouse packs 17 crates of 24 bottles plus 13 loose bottles. "
    "Reason step by step: how many bottles in total, and if they are "
    "split equally among 7 shelves with the rest on an eighth shelf, "
    "how many full bottles per shelf and what is the remainder? "
    "End with exactly: ANSWER: <total>, <full per shelf>, <remainder>"
)
EXPECTED_ANSWER_RE = re.compile(r"ANSWER:\s*421\s*,\s*60\s*,\s*1\b")
EXPECTED_REMAINDER_RE = re.compile(r"REMAINDER:\s*1\b")


def load_key() -> str:
    """oc_sk_e79... key from the credentials file, in-memory only."""
    text = CRED_FILE.read_text(encoding="utf-8")
    keys = re.findall(r"oc_sk_[A-Za-z0-9_\-]+", text)
    if not keys:
        raise RuntimeError(f"no oc_sk_ key found in {CRED_FILE}")
    for k in keys:
        if k.startswith("oc_sk_e79"):
            return k
    return keys[0]


def sanitize(text: str, secret: str) -> tuple[str, bool]:
    leaked = bool(secret) and secret in text
    if leaked:
        text = text.replace(secret, REDACTED)
    return text, leaked


def child_env(key: str) -> dict:
    env = dict(os.environ)
    env["DEEPSEEK_API_KEY"] = key
    env["DEEPSEEK_BASE_URL"] = BASE_URL
    env["DSH_BLOOD_MODEL"] = MODEL
    env["DSH_BLOOD_WIRE"] = WIRE
    env["DSH_BLOOD_SESSION_ROOT"] = str(SESSION_ROOT)
    env["PWD"] = str(WORKDIR)
    return env


def remaining(deadline: float) -> float:
    return max(0.0, deadline - time.perf_counter())


def decode_sessions() -> list[dict]:
    """Inspect (never dump reasoning text) every session file in the root."""
    results = []
    if not SESSION_ROOT.exists():
        return results
    files = sorted(SESSION_ROOT.rglob("*.zstd")) + \
        sorted(SESSION_ROOT.rglob("session.v4.jsonl"))
    for path in files:
        entry = {
            "file": path.name, "bytes_on_disk": path.stat().st_size,
            "event_types": [], "reasoning_chunks": 0,
            "reasoning_chars": 0, "text_chunks": 0,
            "parse_errors": 0, "decode_ok": False,
        }
        try:
            if path.suffix == ".zstd":
                proc = subprocess.run(
                    ["zstd", "-dc", str(path)], capture_output=True,
                    timeout=30)
                raw = proc.stdout.decode("utf-8", "replace")
                entry["decode_ok"] = proc.returncode == 0
            else:
                raw = path.read_text(encoding="utf-8", errors="replace")
                entry["decode_ok"] = True
        except Exception as exc:  # counted, never fatal to the evidence
            entry["parse_errors"] += 1
            entry["error"] = type(exc).__name__
            results.append(entry)
            continue
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                entry["parse_errors"] += 1
                continue
            rtype = rec.get("type", "?")
            entry["event_types"].append(rtype)
            if rtype != "assistant/message":
                continue
            data = rec.get("data") or {}
            stream = data.get("stream") or []
            hit_stream = False
            for block in stream:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type") or block.get("kind") or ""
                texts = block.get("texts") or []
                if isinstance(texts, str):
                    texts = [texts]
                joined = "".join(t for t in texts if isinstance(t, str))
                if btype == "reasoning-chunks" or btype == "reasoning":
                    hit_stream = True
                    if joined:
                        entry["reasoning_chunks"] += 1
                        entry["reasoning_chars"] += len(joined)
                elif btype == "text-chunks" or btype == "text":
                    if joined:
                        entry["text_chunks"] += 1
            if not hit_stream:
                for block in (data.get("message") or {}).get("content") or []:
                    if isinstance(block, dict) and \
                            block.get("type") == "reasoning":
                        txt = block.get("text") or ""
                        if txt:
                            entry["reasoning_chunks"] += 1
                            entry["reasoning_chars"] += len(txt)
        results.append(entry)
    return results


def run_print(binary: Path, env: dict, key: str, timeout: float) -> dict:
    argv = [str(binary), "print", PROMPT_1]
    assert key not in " ".join(argv), "secret must never appear in argv"
    started = time.perf_counter()
    try:
        proc = subprocess.run(
            argv, cwd=str(WORKDIR), env=env, timeout=timeout,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, errors="replace")
        wall = time.perf_counter() - started
        out, leak_o = sanitize(proc.stdout or "", key)
        err, leak_e = sanitize(proc.stderr or "", key)
        return {"wall_s": round(wall, 3), "exit": proc.returncode,
                "stdout": out.strip(), "stderr": err.strip(),
                "leaked": leak_o or leak_e, "timeout": False}
    except subprocess.TimeoutExpired as exc:
        wall = time.perf_counter() - started
        out = exc.stdout.decode("utf-8", "replace") if isinstance(
            exc.stdout, bytes) else (exc.stdout or "")
        err = exc.stderr.decode("utf-8", "replace") if isinstance(
            exc.stderr, bytes) else (exc.stderr or "")
        out, leak_o = sanitize(out, key)
        err, leak_e = sanitize(err, key)
        return {"wall_s": round(wall, 3), "exit": None,
                "stdout": out.strip(), "stderr": err.strip(),
                "leaked": leak_o or leak_e, "timeout": True}


class AcpClient:
    """Minimal NDJSON ACP driver: auto-allows every permission request."""

    def __init__(self, binary: Path, env: dict, key: str):
        self.key = key
        self.permissions_seen = 0
        self.proc = subprocess.Popen(
            [str(binary), "acp"], cwd=str(WORKDIR), env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, bufsize=0)
        self.buf = b""
        self.next_id = 1
        self.leaked = False
        self.stderr_lines: list[str] = []

    def _send(self, obj: dict) -> None:
        self.proc.stdin.write((json.dumps(obj) + "\n").encode())
        self.proc.stdin.flush()

    def _readline(self, deadline: float) -> str | None:
        while b"\n" not in self.buf:
            if remaining(deadline) <= 0:
                return None
            r, _, _ = select.select(
                [self.proc.stdout], [], [], min(5.0, remaining(deadline)))
            if not r:
                if self.proc.poll() is not None:
                    return None
                continue
            chunk = os.read(self.proc.stdout.fileno(), 65536)
            if not chunk:
                return None
            self.buf += chunk
        line, self.buf = self.buf.split(b"\n", 1)
        text = line.decode("utf-8", "replace")
        safe, leaked = sanitize(text, self.key)
        self.leaked = self.leaked or leaked
        return safe

    def call(self, method: str, params: dict, deadline: float,
             on_update=None) -> dict:
        """One request/response; dispatch notifications and permissions."""
        rid = self.next_id
        self.next_id += 1
        self._send({"jsonrpc": "2.0", "id": rid, "method": method,
                    "params": params})
        while True:
            line = self._readline(deadline)
            if line is None:
                return {"__timeout__": True}
            try:
                msg = json.loads(line)
            except Exception:
                continue
            if msg.get("method") == "session/request_permission" \
                    and "id" in msg:
                self.permissions_seen += 1
                self._send({
                    "jsonrpc": "2.0", "id": msg["id"],
                    "result": {"outcome": {"outcome": "selected",
                                           "optionId": "allow-once"}}})
                continue
            if msg.get("method") == "session/update" and on_update:
                on_update(msg)
                continue
            if msg.get("id") == rid:
                return msg

    def close(self) -> int | None:
        try:
            self.proc.stdin.close()
        except BrokenPipeError:
            pass
        try:
            return self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            return self.proc.wait(timeout=5)


def run_acp(binary: Path, env: dict, key: str, deadline: float) -> dict:
    out = {"turns": [], "exit": None, "leaked": False}
    client = AcpClient(binary, env, key)
    try:
        t0 = time.perf_counter()
        init = client.call("initialize", {
            "protocolVersion": 1, "clientCapabilities": {},
            "clientInfo": {"name": "live-reasoning", "version": "0"}},
            deadline)
        out["initialize_ok"] = "result" in init
        if "result" not in init:
            out["error"] = "initialize failed"
            return out
        created = client.call("session/new", {
            "cwd": str(WORKDIR), "mcpServers": []}, deadline)
        sid = ((created.get("result") or {}).get("sessionId") or "")
        out["session_created"] = bool(sid)
        if not sid:
            out["error"] = "session/new returned no sessionId"
            return out

        for idx, prompt in enumerate((PROMPT_1, PROMPT_2), start=1):
            turn = {"n": idx, "thought_chunks": 0, "thought_chars": 0,
                    "message_text_chars": 0, "text": "",
                    "permissions_seen": 0}
            started = time.perf_counter()

            def on_update(msg, turn=turn):
                upd = ((msg.get("params") or {}).get("update") or {})
                kind = upd.get("sessionUpdate") or ""
                content = upd.get("content") or {}
                txt = content.get("text") if isinstance(content, dict) \
                    else ""
                if kind == "agent_thought_chunk" and txt:
                    turn["thought_chunks"] += 1
                    turn["thought_chars"] += len(txt)
                elif kind == "agent_message_chunk" and txt:
                    turn["message_text_chars"] += len(txt)
                    turn["text"] += txt

            resp = client.call("session/prompt", {
                "sessionId": sid,
                "prompt": [{"type": "text", "text": prompt}]},
                deadline, on_update=on_update)
            turn["wall_s"] = round(time.perf_counter() - started, 3)
            turn["permissions_seen"] = client.permissions_seen
            turn["ok"] = "result" in resp
            turn["error"] = (resp.get("error") or {}).get("message", "")[:200] \
                if "error" in resp else ""
            turn["text"] = turn["text"].strip()[:400]
            out["turns"].append(turn)
            if "result" not in resp:
                break
        out["acp_wall_s"] = round(time.perf_counter() - t0, 3)
    finally:
        out["exit"] = client.close()
        out["leaked"] = client.leaked
    return out


def run_probe_once(key: str, timeout: float, effort: bool,
                   tag: str) -> dict:
    """One curl streaming probe: count delta fields only, record nothing.

    The key lives only in a 0600 temp curl-config file (deleted in the
    finally block); the request body has no secret and goes via a temp
    data file, so neither argv nor any repo file ever carries the key.
    """
    counts = {"variant": tag, "sse_chunks": 0,
              "reasoning_delta_chunks": 0, "reasoning_chars": 0,
              "content_delta_chunks": 0, "content_chars": 0,
              "tool_call_chunks": 0, "http_status": None}
    body_obj = {"model": MODEL,
                "messages": [{"role": "user", "content": PROBE_PROMPT}],
                "stream": True}
    if effort:
        body_obj["reasoning_effort"] = "high"
    scratch = Path(f"/tmp/dsh-blood-live-reasoning/probe-{tag}")
    scratch.mkdir(parents=True, exist_ok=True)
    body_file = scratch / "body.json"
    cfg_file = scratch / "curl.cfg"
    started = time.perf_counter()
    try:
        body_file.write_text(json.dumps(body_obj), encoding="utf-8")
        cfg_file.write_text(
            f'url = "{BASE_URL.rstrip("/")}/chat/completions"\n'
            f'header = "Authorization: Bearer {key}"\n'
            'header = "Content-Type: application/json"\n'
            f'data-binary = "@{body_file}"\n', encoding="utf-8")
        os.chmod(cfg_file, 0o600)
        proc = subprocess.run(
            ["curl", "-sS", "-N", "--config", str(cfg_file),
             "-w", "\n__HTTP__:%{http_code}\n"],
            capture_output=True, timeout=timeout, text=True,
            errors="replace")
        for raw_line in (proc.stdout or "").splitlines():
            line = raw_line.strip()
            if line.startswith("__HTTP__:"):
                try:
                    counts["http_status"] = int(line.split(":", 1)[1])
                except ValueError:
                    pass
                continue
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                continue  # do not break: the __HTTP__ trailer follows
            try:
                chunk = json.loads(payload)
            except Exception:
                continue
            counts["sse_chunks"] += 1
            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            reasoning = delta.get("reasoning_content")
            if isinstance(reasoning, str) and reasoning:
                counts["reasoning_delta_chunks"] += 1
                counts["reasoning_chars"] += len(reasoning)
            content = delta.get("content")
            if isinstance(content, str) and content:
                counts["content_delta_chunks"] += 1
                counts["content_chars"] += len(content)
            if delta.get("tool_calls"):
                counts["tool_call_chunks"] += 1
        if proc.returncode != 0:
            counts["curl_exit"] = proc.returncode
    except subprocess.TimeoutExpired:
        counts["error"] = "timeout"
    except Exception as exc:
        counts["error"] = type(exc).__name__
    finally:
        counts["wall_s"] = round(time.perf_counter() - started, 3)
        for fp in (cfg_file, body_file):
            try:
                fp.unlink()
            except FileNotFoundError:
                pass
        try:
            scratch.rmdir()
        except OSError:
            pass
    return counts


def run_probe(key: str, timeout: float) -> dict:
    """Plain variant first; reasoning_effort=high only if plain shows no
    reasoning, to tell 'provider never emits' from 'must be asked'."""
    plain = run_probe_once(key, timeout, effort=False, tag="plain")
    result = {"plain": plain}
    if plain.get("reasoning_chars", 0) == 0:
        result["effort_high"] = run_probe_once(
            key, timeout, effort=True, tag="effort-high")
    return result


def fmt_checks(checks: dict) -> str:
    return "\n".join(
        f"- {name}: {'PASS' if ok else 'FAIL'}" for name, ok in checks.items())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--binary", default=str(DEFAULT_BINARY))
    ap.add_argument("--results", default=str(DEFAULT_RESULTS))
    ap.add_argument("--no-write-results", action="store_true")
    ap.add_argument("--timeout", type=float, default=110.0,
                    help="per-phase timeout seconds (default 110)")
    args = ap.parse_args()

    binary = Path(args.binary).expanduser()
    if not binary.is_absolute():
        binary = Path.cwd() / binary
    deadline = time.perf_counter() + OVERALL_BUDGET_S
    started_at = datetime.now(timezone.utc).isoformat()
    summary: dict = {"generated_at": started_at, "binary": str(binary),
                     "model": MODEL, "wire": WIRE,
                     "endpoint_host": ENDPOINT_HOST}

    if not binary.exists():
        summary.update(status="FAIL", error=f"binary not found: {binary}",
                       secret_leaked=False)
        print(json.dumps(summary, indent=2))
        return 1

    try:
        key = load_key()
    except Exception as exc:
        summary.update(status="FAIL", error=str(exc), secret_leaked=False)
        print(json.dumps(summary, indent=2))
        return 1
    summary["key_loaded_in_memory"] = True
    env = child_env(key)
    assert key not in json.dumps({k: v for k, v in env.items()
                                  if k != "DEEPSEEK_API_KEY"})

    # Fresh temp roots (only the exact paths this script owns).
    for root in (SESSION_ROOT, WORKDIR):
        if root.exists():
            shutil.rmtree(root)
        root.mkdir(parents=True, exist_ok=True)

    # ---- Phase 1: print --------------------------------------------------
    files_before = sorted(SESSION_ROOT.rglob("*"))
    pr = run_print(binary, env, key,
                   min(args.timeout, remaining(deadline)))
    summary["print"] = {"wall_s": pr["wall_s"], "exit": pr["exit"],
                        "timeout": pr["timeout"],
                        "stdout_excerpt": pr["stdout"][:400],
                        "stderr_excerpt": pr["stderr"][:400]}
    print("--- print stdout ---")
    print(pr["stdout"] or "(empty)")
    print("--- print stderr ---")
    print(pr["stderr"] or "(empty)")

    # ---- Phase 2: decode print sessions ----------------------------------
    print_sessions = decode_sessions()
    summary["print_sessions"] = print_sessions

    # ---- Phase 3: ACP two-turn -------------------------------------------
    acp = run_acp(binary, env, key, deadline) \
        if remaining(deadline) > 20 else {"turns": [], "error": "budget"}
    summary["acp"] = acp
    all_sessions = decode_sessions()
    summary["sessions_after_acp"] = all_sessions

    # ---- Phase 4: raw probe only if reasoning unseen ----------------------
    def reasoning_seen(sess_list, acp_res):
        if any(s["reasoning_chars"] > 0 for s in sess_list):
            return True
        return any(t.get("thought_chars", 0) > 0
                   for t in acp_res.get("turns", []))

    probe = None
    if not reasoning_seen(all_sessions, acp) and remaining(deadline) > 15:
        probe = run_probe(key, min(90.0, remaining(deadline)))
        summary["probe"] = probe

    # ---- Checks ------------------------------------------------------------
    reasoning_persisted = any(s["reasoning_chars"] > 0
                              for s in all_sessions)
    acp_thought = any(t.get("thought_chars", 0) > 0
                      for t in acp.get("turns", []))
    probe_reasoning_chars = 0
    if probe is not None:
        probe_reasoning_chars = max(
            (v.get("reasoning_chars", 0) for v in probe.values()
             if isinstance(v, dict)), default=0)
    if probe is not None:
        reasoning_produced = bool(
            reasoning_persisted or acp_thought
            or probe_reasoning_chars > 0)
    else:
        reasoning_produced = bool(reasoning_persisted or acp_thought)
    acp_turn2_ok = len(acp.get("turns", [])) >= 2 \
        and acp["turns"][1].get("ok", False)
    replayed = bool(
        (pr["exit"] == 0 and reasoning_persisted) or
        (acp_turn2_ok and reasoning_persisted))
    final_texts = pr["stdout"] + " " + " ".join(
        t.get("text", "") for t in acp.get("turns", [])[:1])
    answer_correct = bool(EXPECTED_ANSWER_RE.search(final_texts))
    turn2_text = acp["turns"][1].get("text", "") \
        if len(acp.get("turns", [])) >= 2 else ""
    remainder_correct = bool(EXPECTED_REMAINDER_RE.search(turn2_text))
    leaked = pr["leaked"] or acp.get("leaked", False)
    checks = {
        "print_exit_0": pr["exit"] == 0,
        "reasoning_produced": reasoning_produced,
        "reasoning_persisted_in_session": reasoning_persisted,
        "acp_turn2_ok": acp_turn2_ok,
        "reasoning_replayed_without_400": replayed,
        "final_answer_correct": answer_correct,
        "followup_remainder_correct": remainder_correct,
        "no_secret_leak": not leaked,
    }
    infra_ok = pr["exit"] == 0 and not pr["timeout"] and not leaked \
        and acp.get("initialize_ok", False)
    summary["checks"] = checks
    summary["secret_leaked"] = leaked
    summary["status"] = "PASS" if infra_ok else "FAIL"
    summary["reasoning_verdict"] = \
        "reasoning produced, persisted and replayed live" \
        if (reasoning_produced and reasoning_persisted and replayed) \
        else ("provider/binary emitted no reasoning_content on a hard "
              "prompt (see probe counts)" if not reasoning_produced
              else "reasoning seen but replay chain incomplete (see checks)")

    # ---- RESULTS markdown ---------------------------------------------------
    if not args.no_write_results:
        sess_lines = []
        for s in all_sessions:
            sess_lines.append(
                f"- `{s['file']}` ({s['bytes_on_disk']} B, decode_ok="
                f"{str(s['decode_ok']).lower()}): events="
                f"{','.join(s['event_types'])}; reasoning-chunks="
                f"{s['reasoning_chunks']} ({s['reasoning_chars']} chars); "
                f"text-chunks={s['text_chunks']}; parse_errors="
                f"{s['parse_errors']}")
        if not sess_lines:
            sess_lines.append("- (no session files decoded)")
        acp_lines = []
        for t in acp.get("turns", []):
            acp_lines.append(
                f"- turn {t['n']}: ok={str(t.get('ok', False)).lower()}, "
                f"wall={t.get('wall_s')}s, thought_chunks="
                f"{t.get('thought_chunks', 0)} "
                f"({t.get('thought_chars', 0)} chars), "
                f"message_chars={t.get('message_text_chars', 0)}, "
                f"permissions_seen={t.get('permissions_seen', 0)}, "
                f"error={t.get('error', '')!r}")

        def probe_lines(p: dict) -> str:
            lines = [
                f"- http_status: {p.get('http_status')}",
                f"- wall_s: {p.get('wall_s')}",
                f"- sse_chunks: {p.get('sse_chunks')}",
                f"- reasoning_content delta chunks: "
                f"{p.get('reasoning_delta_chunks')} "
                f"({p.get('reasoning_chars')} chars)",
                f"- content delta chunks: {p.get('content_delta_chunks')} "
                f"({p.get('content_chars')} chars)",
                f"- tool_call chunks: {p.get('tool_call_chunks')}",
            ]
            if "error" in p:
                lines.append(f"- error: {p['error']}")
            if "curl_exit" in p:
                lines.append(f"- curl_exit: {p['curl_exit']}")
            return "\n".join(lines)

        if probe is not None:
            probe_block = "\n## Direct curl streaming probe (raw endpoint, counts only)\n"
            for vname, v in probe.items():
                probe_block += f"\n### variant: {vname}\n\n{probe_lines(v)}\n"
        else:
            probe_block = "\n## Direct streaming probe\n\nNot needed: reasoning was seen through the binary path.\n"
        results_md = f"""# Live reasoning_content exercise - {started_at[:10]}

Date: {started_at} (UTC)
Endpoint host: {ENDPOINT_HOST} (https://{ENDPOINT_HOST}/inference/openai/v1)
Model: {MODEL}
Wire: {WIRE}
Binary: `{binary}`
Script: `benchmarks/live_reasoning.py`
Verdict: {summary['reasoning_verdict']}

## Per-check results

{fmt_checks(checks)}

- secret_leaked: {str(leaked).lower()} (key loaded in-memory only from
  ~/.dsh/.credentials.yaml, asserted absent from argv and all captured
  output; this file was scanned for it before writing)

## Phase 1: `print` run (hard prompt: bash 17*24+13, then multi-step split)

- wall_s: {summary['print']['wall_s']}
- exit: {summary['print']['exit']}
- timeout: {str(summary['print']['timeout']).lower()}
- stdout: {summary['print']['stdout_excerpt']!r}
- stderr: {summary['print']['stderr_excerpt']!r}

## Phase 2: session decode (system zstd -dc; reasoning text never dumped)

{chr(10).join(sess_lines)}

Reasoning in session records proves assembler -> session persistence.
The print turn completing with exit 0 after the tool call proves the
request-2 replay (assistant message incl. reasoning_content when
present) was accepted by the provider without a 400.

## Phase 3: ACP two-turn drive (same session, auto-allowed permissions)

- initialize_ok: {str(acp.get('initialize_ok', False)).lower()}
- session_created: {str(acp.get('session_created', False)).lower()}
- acp_wall_s: {acp.get('acp_wall_s')}
- child_exit: {acp.get('exit')}
{chr(10).join(acp_lines)}

Turn 2 asks for the remainder from turn 1's answer only. Its success
proves the turn-2 request (session history replayed) was accepted by
the provider without a 400; when reasoning was persisted (phase 2),
that replay includes reasoning_content. Caveat recorded honestly: if
the turn-2 assistant text says it could not see the prior answer and
searches the workspace instead, in-context history use is unproven
even though the request succeeded (see script stdout summary).

## Prompt set (fixed, no secrets)

- Turn 1: {PROMPT_1!r}
- Turn 2 (ACP only): {PROMPT_2!r}
- Expected: 17*24+13=421; 421 over 7 days = 60/day, remainder 1.
{probe_block}
## Method notes

- Session root: {SESSION_ROOT} (temp, rebuilt each run)
- Reasoning counts/chars only; full reasoning text is never written here.
- Probe (when present) counts raw SSE delta fields in-memory; no payload
  content is recorded.
"""
        safe_md, leak_md = sanitize(results_md, key)
        summary["secret_leaked"] = leaked or leak_md
        checks["no_secret_leak"] = not summary["secret_leaked"]
        results_path = Path(args.results).expanduser()
        if not results_path.is_absolute():
            results_path = Path.cwd() / results_path
        results_path.write_text(safe_md, encoding="utf-8")
        print(f"RESULTS written: {results_path}")

    print("--- summary (json) ---")
    print(json.dumps(summary, indent=2))
    return 0 if infra_ok and not summary["secret_leaked"] else 1


if __name__ == "__main__":
    sys.exit(main())
