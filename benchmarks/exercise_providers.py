#!/usr/bin/env python3
"""exercise_providers.py - live exercise of every provider flavor.

Runs the real `dsh-blood print` binary against real Zen endpoints for
each flavor (responses / anthropic / openai / deepseek), with a bash
tool round-trip prompt. Keys are loaded in-memory ONLY from
~/.dsh/.credentials.yaml `refs` and injected into the child env as
DEEPSEEK_API_KEY (the binary's credential chain); they are never
printed, logged, written to disk, or put in argv. Every captured
output is scanned for every ref value and the run FAILs on any leak.

Usage:
  python3 benchmarks/exercise_providers.py [--flavor responses|anthropic|openai|deepseek|all]
                                            [--timeout 180] [--binary out/dsh-blood]
Stdout: one sanitized block per flavor + JSON summary on stdout.
Exit: 0 all exercised flavors PASS, 1 any FAIL/leak, 2 usage/key missing.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CREDS = Path.home() / ".dsh" / ".credentials.yaml"
ZEN_OPENAI_BASE = "https://opencode.ai/inference/openai/v1"
ZEN_ANTHROPIC_BASE = "https://opencode.ai/inference/anthropic/v1"

# flavor -> (base_url, model, cred_ref, prompt, expected_token)
FLAVORS = {
    "responses": (
        ZEN_OPENAI_BASE, "muse-ember-1.1", "OPENCODE_GO_OPENAI_RESPONSES_API_KEY",
        'Use the bash tool to echo prov-ok then answer with its output.', "prov-ok",
    ),
    "anthropic": (
        ZEN_ANTHROPIC_BASE, "claude-sonnet-5", "OPENCODE_GO_OPENAI_RESPONSES_API_KEY",
        'Use the bash tool to echo anthropic-ok then answer with its output.', "anthropic-ok",
    ),
    "openai": (
        ZEN_OPENAI_BASE, "muse-ember-1.1", "OPENCODE_GO_OPENAI_RESPONSES_API_KEY",
        'Use the bash tool to echo prov-ok then answer with its output.', "prov-ok",
    ),
    "deepseek": (
        # deepseek-v4-flash returns HTTP 400 "Model is unavailable" on
        # both Zen bases for this key (direct-curl proven, shape-
        # independent); deepseek-v4-pro is the available route.
        ZEN_OPENAI_BASE, "deepseek-v4-pro", "OPENCODE_GO_API_KEY",
        'Use the bash tool to echo ds-ok then answer with its output.', "ds-ok",
    ),
}


def load_refs() -> dict:
    try:
        import yaml
    except ImportError:
        print("error: PyYAML required to load credentials (not installed)", file=sys.stderr)
        sys.exit(2)
    if not CREDS.exists():
        print(f"error: credentials file not found: {CREDS}", file=sys.stderr)
        sys.exit(2)
    data = yaml.safe_load(CREDS.read_text())
    refs = data.get("refs") or {}
    return {str(k): str(v) for k, v in refs.items() if v}


def sanitize(text: str, secrets: list) -> tuple:
    leaked = False
    for s in secrets:
        if s and s in text:
            text = text.replace(s, "[REDACTED]")
            leaked = True
    return text, leaked


def run_flavor(flavor, binary, refs, secrets, timeout):
    base, model, ref_name, prompt, expect = FLAVORS[flavor]
    key = refs.get(ref_name, "")
    if not key:
        return {"flavor": flavor, "result": "SKIP", "reason": f"cred ref {ref_name} absent",
                "base_url": base, "model": model}
    with tempfile.TemporaryDirectory(prefix=f"exercise-{flavor}-") as td:
        cwd = Path(td) / "cwd"
        cwd.mkdir()
        session_root = Path(td) / "sessions"
        env = dict(os.environ)
        # Binary credential chain reads DEEPSEEK_API_KEY; flavor via env.
        env["DEEPSEEK_API_KEY"] = key
        env["DEEPSEEK_BASE_URL"] = base
        env["DSH_BLOOD_MODEL"] = model
        env["DSH_BLOOD_PROVIDER"] = flavor
        env["DSH_BLOOD_SESSION_ROOT"] = str(session_root)
        env.pop("DSH_BLOOD_WIRE", None)
        t0 = time.time()
        try:
            p = subprocess.run([str(binary), "print", prompt], cwd=str(cwd), env=env,
                               capture_output=True, text=True, timeout=timeout)
            exit_code, out, err = p.returncode, p.stdout or "", p.stderr or ""
            timed_out = False
        except subprocess.TimeoutExpired as e:
            exit_code, timed_out = -1, True
            out = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            err = (e.stderr or b"").decode(errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
        wall = time.time() - t0
    out_s, leak_out = sanitize(out, secrets)
    err_s, leak_err = sanitize(err, secrets)
    leaked = leak_out or leak_err
    combined = (out_s + err_s)
    has_token = expect.lower() in combined.lower()
    passed = (not leaked) and exit_code == 0 and has_token and not timed_out
    return {
        "flavor": flavor, "result": "PASS" if passed else "FAIL",
        "base_url": base, "model": model, "cred_ref": ref_name,
        "exit_code": exit_code, "timed_out": timed_out, "wall_s": round(wall, 1),
        "expect_token": expect, "token_seen": has_token, "key_leak": leaked,
        "stdout_first200": out_s[:200].replace("\n", "\\n"),
        "stderr_first300": err_s[:300].replace("\n", "\\n"),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--flavor", default="all", choices=list(FLAVORS) + ["all"])
    ap.add_argument("--timeout", type=int, default=180)
    ap.add_argument("--binary", default=str(REPO / "out" / "dsh-blood"))
    args = ap.parse_args()
    binary = Path(args.binary)
    if not binary.exists():
        print(f"error: binary not found: {binary}", file=sys.stderr)
        return 2
    refs = load_refs()
    secrets = list(refs.values())
    flavors = list(FLAVORS) if args.flavor == "all" else [args.flavor]
    results = []
    for f in flavors:
        r = run_flavor(f, binary, refs, secrets, args.timeout)
        results.append(r)
        print(f"=== {f}: {r['result']} (exit={r.get('exit_code')}, {r.get('wall_s')}s, "
              f"token={r.get('token_seen')}, leak={r.get('key_leak')}) ===")
        print(f"endpoint: {r['base_url']} model={r['model']}")
        if r["result"] == "SKIP":
            print(r.get("reason", ""))
        else:
            print(f"stdout[0:200]: {r['stdout_first200']}")
            if r["stderr_first300"].strip():
                print(f"stderr[0:300]: {r['stderr_first300']}")
    summary = {"results": results}
    # Final leak assert over the serialized summary itself.
    blob = json.dumps(summary)
    for s in secrets:
        if s and s in blob:
            print("error: LEAK in serialized results", file=sys.stderr)
            return 1
    print("JSON_SUMMARY:" + blob)
    return 0 if all(r["result"] == "PASS" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
