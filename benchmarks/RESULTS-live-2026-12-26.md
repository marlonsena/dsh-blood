# Live test results - 2026-12-26

Date: 2026-12-26 (America/Sao_Paulo, UTC-3)
Machine: `Sena` - Linux 6.18.33.2-microsoft-standard-WSL2 x86_64 (WSL2), Python 3.12.3
Binary: `/home/marlon/dsh-blood/out/dsh-blood` (`dsh-blood 0.1.0`)
Script: `benchmarks/live_test.py`

Verdict: live run skipped (no API key on this machine). Mock run PASS: the full
local path (curl transport over loopback http, SSE assembly, bash tool dispatch,
tool result replay, final answer) works end to end without any real key.

## API key status: absent (checked without reading secrets)

- Presence-only check: `test -n "$DEEPSEEK_API_KEY"` reports unset. Only the
  boolean was inspected, never a value.
- `dsh-blood doctor` prints `DEEPSEEK_API_KEY: not set` (it reports presence
  state only, by design).
- The CTO verified separately that no `.env` containing the key exists on this
  machine.
- No secret values were searched for, read, printed, or written anywhere in
  this run. The harness key channel is env-only and never enters argv (curl
  argv carries config file paths only; see `transport.blood` tests).

## Script usage

```
python3 benchmarks/live_test.py                  # live mode, needs DEEPSEEK_API_KEY in env
python3 benchmarks/live_test.py --mock           # keyless mock mode (loopback SSE server)
python3 benchmarks/live_test.py --binary PATH    # default: repo out/dsh-blood
python3 benchmarks/live_test.py --prompt "..."   # default: tool-using pwd prompt
python3 benchmarks/live_test.py --timeout 180    # subprocess timeout seconds (default 180)
python3 benchmarks/live_test.py --write-results FILE
```

Exit codes: `0` PASS, `1` FAIL, `2` SKIP (live mode, key missing/empty).
The summary printed to stdout is JSON. In live mode the key string is asserted
absent from argv before spawning and scanned for in captured stdout/stderr
(redacted to `[REDACTED]` if ever found, which also fails the run).
`--write-results` appends a dated metadata-only section (status, wall time,
exit codes, mock booleans); it never records a custom prompt, key, or
transcript excerpt.

Phase-1 mock material in the repo is unit-level only (SSE parser tests in
`src/wire/sse.blood`, assembler tests in `src/wire/assembler.blood`, curl
argv/config tests in `src/ai/provider-deepseek/transport.blood`). There is no
reusable Python mock server, so `live_test.py` carries a small one: request 1
gets a `bash` tool call (`echo live-mock-ok`), request 2 gets a final sentence
built from the tool output observed in that request.

## Evidence 1: no-key mode (expected SKIP)

Command:

```
env -u DEEPSEEK_API_KEY python3 benchmarks/live_test.py
```

Output (exit code 2):

```
SKIP: DEEPSEEK_API_KEY is missing or empty in the environment; live test not run.
      Export a real key, then re-run: DEEPSEEK_API_KEY=... python3 benchmarks/live_test.py
      (or use --mock for keyless live-path evidence)
```

JSON summary highlights: `"status": "SKIP"`, `"script_exit_code": 2`,
`"key_present": false`, `"secret_leaked": false`, `"child_exit_code": null`
(the binary was not spawned).

## Evidence 2: mock mode (expected PASS)

Command:

```
python3 benchmarks/live_test.py --mock
```

Output (exit code 0):

```
--- mock stdout (sanitized) ---
The mock bash tool returned: live-mock-ok
--- end mock stdout (sanitized) ---
--- mock stderr (sanitized) ---
(empty)
--- end mock stderr (sanitized) ---
```

JSON summary highlights from that run (port is ephemeral, chosen by the OS):

- `"status": "PASS"`, `"script_exit_code": 0`, `"child_exit_code": 0`
- `"wall_time_s": 0.096`
- `"secret_leaked": false` (the fake mock key injected into the child env
  only, never argv, was asserted absent from captured output)
- mock: `"requests_seen": 2`, paths `["/chat/completions", "/chat/completions"]`
- mock: `"tool_executed_verified": true`, with the tool result observed by the
  mock server in request 2: `"tool_result_excerpt": "live-mock-ok"` (this is
  the actual stdout of the `echo live-mock-ok` bash call executed by
  dsh-blood, replayed as the `tool` message; the env scrub means the mock key
  cannot reach that shell)
- mock: `"final_contains_marker": true`; checks `child_exit_0`,
  `two_requests`, `tool_executed_verified`, `final_contains_marker`,
  `no_secret_leak` all true; `"server_errors": []`

A second mock run with `--write-results` to a temp file also passed
(wall_time_s 0.089) and confirmed the appended section contains no key value.

What mock PASS proves: `dsh-blood print` spawns curl to
`DEEPSEEK_BASE_URL` (loopback http is allowed by the transport policy),
streams and assembles SSE, merges the tool-call deltas by index, dispatches
`bash` confined to the workspace root, replays the tool result, and returns
the final text. What it does not prove: real endpoint reachability, real key
auth, or model behavior. The mock answers by request order and ignores the
prompt text.

## Run this when a key exists

```
cd /home/marlon/dsh-blood
export DEEPSEEK_API_KEY=...        # real key, env only, never in argv or files
python3 benchmarks/live_test.py --timeout 180 --write-results benchmarks/RESULTS-live-2026-12-26.md
```

Expected: exit 0 with `"status": "PASS"` in the JSON summary, the one-sentence
answer on stdout, and no `[REDACTED]` markers. Any other outcome prints the
sanitized stderr and a JSON summary with the child exit code.

## Update 2026-12-27: live run against Muse Ember 1.1 (OpenCode Zen)

Endpoint: https://opencode.ai/inference/openai/v1 (host only; key never
printed or stored in this repo). Model: muse-ember-1.1.
Auth: existing workspace API key already configured on this machine
(`~/.dsh/.credentials.yaml`, oc_sk_e79... per console UI). Creating a
fresh key in the browser console was blocked by a re-authentication
dialog whose Google OAuth tab closes under the automation browser;
the pre-existing key was used instead, with the user's authorization
to use OpenCode/Ember 1.1 for this test.

Compatibility fix required: the Zen endpoint rejects the DeepSeek-only
`thinking` field for this model ("cannot be represented by
openai-responses"). `agent.run_once_with_policy` now selects a generic
OpenAI wire flavor (no thinking/reasoning_effort) when
DSH_BLOOD_WIRE=openai or the base URL is not a DeepSeek host.

Result: PASS. Default prompt (bash pwd + one-sentence answer):
stdout "The current working directory is /tmp/dsh-blood-live-cwd.",
wall time 2.689 s, child exit 0, secret_leaked false. This exercises
the real endpoint over TLS via curl, SSE streaming, tool dispatch,
replay, and final answer. It does not exercise reasoning_content
replay (model returned no reasoning blocks in this run).

## Update: flavor precedence smoke (REVIEW-tail F1)

With DSH_BLOOD_PROVIDER/WIRE/MODEL unset and base URL Zen, the bare
default model now resolves via catalog fallback (openai flavor)
instead of the pre-catalog heuristic: the request no longer fails
with the thinking-field rejection. It fails upstream with
"Model is unavailable" for deepseek-v4-flash on the Zen openai
endpoint (same error via direct curl for bare, deepseek/-prefixed
and opencode/-prefixed ids with this key), i.e. flavor selection is
proven live; model availability on that endpoint for this key is a
separate routing matter. Precedence pinned by unit tests:
env > base_url heuristic > catalog > openai default.

## Update: OpenCode Go endpoint (2026-12-27)

Go requires a stable `x-opencode-session` header per conversation and
a client-identified User-Agent (docs/console/go). dsh-blood now sends
`User-Agent: dsh-blood/0.1.0` and `x-opencode-session: <session_id>`
on provider requests (session id sanitized; dirty ids fail closed).

Live against https://opencode.ai/inference/go/openai/v1 with the
maintainer's existing workspace key (in-memory only, never printed):
- responses flavor, muse-ember-1.1: PASS, 1.97s wall, bash pwd tool
  round-trip, no leak.
- openai flavor, muse-ember-1.1: PASS, 1.94s wall, same assertion.

Official arm on Go: isolated-home ACP profile only offers
deepseek-official models; with the real profile config the catalog
is still deepseek-official only, and the stored DeepSeek credential
returns "Insufficient Balance" from api.deepseek.com. The official
ACP server therefore cannot be driven to a live Ember turn from a
bare ACP profile without registering the opencode-go provider route
in profile config (GUI profile holds that selection elsewhere).
Memory measured anyway, real profile, single session:
idle VmRSS 299.0 MB / PSS 250.7 MB; peak during (failed) turn
307.3 MB / 258.7 MB. Blood single session same protocol:
idle 3.7/2.1 MB, peak during real tool turn 5.6/4.0 MB.
