# RESULTS exercise gateway (Typert gateway E2E)

Date: 2026-12-27. Head: `b9598de` (+ uncommitted fix below).
Script: `benchmarks/exercise_gateway.py` (raw HTTP + manual WS framing,
stdlib only, patterns extended from `smoke_gateway.py`).
Binary: fresh `blood build . --release -o out/dsh-blood`.
Run root: `/tmp/exercise-gateway` (sessions, gui stub, work markers).
Gateway port 55921, mock provider port 39857 (final run).
Mock: loopback SSE server, close-delimited, 0.35s delay between
chunks; odd tool-less requests tool-call bash `touch <markerN>` in
order (prompt content ignored), requests carrying a tool result
answer final text echoing that result. 4 requests total (2/prompt).

Env for the gateway process: `DEEPSEEK_API_KEY=fake-test-key`,
`DEEPSEEK_BASE_URL=http://127.0.0.1:<mockport>`,
`DSH_BLOOD_MODEL=mock`,
`DSH_BLOOD_SESSION_ROOT=/tmp/exercise-gateway/sessions`,
`DSH_BLOOD_GUI_TOKEN=test-token-123`,
`DSH_BLOOD_GUI_DIR=<stub gui>`,
`DSH_BLOOD_PERMISSION_TIMEOUT_S=20` (bounds a hung consult).
GUI stub: `index.html` with a `</head>` and no source placeholder;
`gateway.boot_inject` inserts its script before `</head>` (verified
against `boot_inject`/`boot_json` in `src/gateway/gateway.blood`).

## Steps

| Step | Check | Result | Evidence |
|------|-------|--------|----------|
| 1 | ready line with host:port | PASS | `dsh-blood gateway listening on http://127.0.0.1:55921/ (gui: ..., auth: bearer token required); approvals via mailbox (single-thread v1)` |
| 1 | token in ready line/argv | PASS (absent) | token never printed, never in argv |
| 2 | `GET /` unauthenticated -> 401 | PASS | status 401 |
| 2 | 401 body has no token value | PASS | body is the static unauthorized page |
| 3 | `GET /?token=wrong` -> 401, no cookie, no redirect | PASS | status 401, `Set-Cookie=None`, `Location=None` |
| 3 | `GET /?token=test-token-123` -> 302 + HttpOnly cookie | PASS | `dsh_blood_token=test-token-123; HttpOnly; Path=/; SameSite=Strict`, `Location: /` |
| 3 | `GET /` with cookie -> 200, boot before `</head>` | PASS | `__DSH_BOOT__` index < `</head>` index |
| 3 | boot JSON: workspaceId, no token field/value | PASS | parsed boot `{"workspaceId": "default", "apiBase": "http://127.0.0.1:55921"}`; no `"token":`, token value absent from body |
| 4 | `POST /api/session/list` with cookie | PASS | ok envelope, rpcId `l1`, `value.items == []` (actual shape is `items`, not `sessions`) |
| 4 | `session/list` without cookie -> 401 | PASS | status 401 |
| 5 | `session/create` -> id | PASS | `exercise-s1` |
| 5 | WS `session/follow` snapshot before prompt (idle) | PASS | item/snapshot, `records == []`, cursor 0 |
| 5 | consult parks on mailbox | PASS | `.req.json` event `perm-exercise-s1-1-1798346426958-b6d209e46604270c`, tool `bash`, 2 options |
| 5 | live WS follow during parked prompt | **FAIL (documented limitation)** | see below |
| 5 | live `$events/result` during parked prompt | **FAIL (documented limitation)** | see below |
| 5 | mailbox watchdog allow-once `.res.json` | PASS | atomic tmp+rename publish by external writer thread |
| 5 | prompt returns after approval | PASS | `{"accepted":true,"approvalsMode":"mailbox"}` |
| 5 | approved `touch` marker created | PASS | `/tmp/exercise-gateway/work/approved.marker` exists |
| 5 | queued WS follow answered after prompt | PASS | 101 then snapshot whose records contain the finished turn and marker path |
| 5 | `session/page` shows tool call + result | PASS | marker path and `(no output)` tool result in records; mock's 2nd request carried the tool result |
| 6 | second consult parks, new eventId | PASS | `perm-exercise-s1-1-1798346437334-3e3ab98ee23ac910` |
| 6 | watchdog reject-once -> prompt returns | PASS | accepted/mailbox envelope, no hang |
| 6 | rejected marker2 NOT created | PASS | `/tmp/exercise-gateway/work/rejected.marker` absent |
| 6 | page/mock tool result has rejection reason | PASS | `Error: tool call 'bash' was rejected before execution: rejected by client` (mock echoed the exact tool result) |
| 6 | mailbox cleaned after both consults | PASS (after fix) | `.approvals/` empty; see bug fix |
| 7 | SIGTERM clean exit | PASS | exited on SIGTERM within 5s, no SIGKILL (exit -15 by signal) |
| 7 | no orphans (own pid/port scoped) | PASS | no children of gateway pid, no other process on gateway port 55921 |
| 7 | mock log complete | PASS | 4 requests, 2 tool calls |

Totals: 26/26 hard checks PASS, script exit 0, plus 1 documented
limitation entry (3 probes). Before the fix: 24/26 (mailbox litter
FAIL + an over-broad orphan check of mine, see below).

## Documented limitation: live approval round-trip is impossible in v1

While the approve consult was parked on the mailbox, three probes on
separate connections were attempted and all timed out with zero
bytes of response:

- WS upgrade + `session/follow` open: no bytes within 3.00s (TCP
  queued in the listen backlog, no 101).
- unary `POST /api/$events/result` with `allow-once` for the parked
  eventId: timed out after 3.00s, no response.
- unary `POST /api/session/list`: timed out after 2.00s.

Cause (already stated in the `gateway.blood` header, now proven
with timing evidence): the accept loop is single-threaded and
`session/prompt` runs the agent loop inline on the connection
thread, so nothing else is accepted until the prompt finishes.
Consequences measured here: the queued WS connection was only
answered after the prompt completed (101 + full snapshot, no live
tailing during the turn), and the queued `$events/result` was only
processed after the consult had already ended (which produced the
orphan-file bug below). The working approval seam in v1 is the
mailbox written by a process outside the gateway, exactly as the
header documents. The script does not fake this as PASS.

## Bug found and fixed: orphan `.res.json` from late `$events/result`

First run evidence: after both consults,
`.approvals/perm-exercise-s1-1-...c.res.json` remained, containing
the queued probe's `{"kind":"result","value":{"optionId":"allow-once"}}`.
Root cause: `$$events/result` dispatch in `src/gateway/gateway.blood`
unconditionally wrote the result mailbox file. A result processed
after its consult already decided (backlog-queued during a parked
prompt, or simply late) writes a file nobody will ever read or
clean up.

Fix (gateway.blood only, consult routing hunk): `$$events/result`
now checks that the matching `.req.json` still exists (the consult
removes it when it decides; the GUI only answers waterfalls emitted
from a live request) and acks idempotently with `{}` without
writing when it is gone. The existing unit test "events/result
routes the outcome into the per-request mailbox file" was updated
to publish the request file first (the real flow) and to assert a
late answer creates no result file. No `agent.blood` or
`main.blood` change was needed.

Script bug found by the same run (fixed in the script, not the
gateway): my first orphan check scanned the whole machine for any
`serve` process and flagged two gateways started at 00:07 (about
90 minutes before this exercise, gui dirs under other `/tmp/tmp*`
dirs, not this run's port/pid). The check is now scoped to this
run's pid children and port. Those two pre-existing processes were
left untouched (outside this task's scope).

## Regression

- `blood check .` -> ok
- `blood test .` -> picked 358, passed 358, failed 0 (executed
  154 + cached 204); `-k gateway` 17/17; the updated
  `events/result` test force-run uncached (`BLOOD_NO_VERDICT_CACHE=1`) 1/1
- `python3 benchmarks/smoke_gateway.py` -> SMOKE PASS (27/27)
- `python3 benchmarks/exercise_gateway.py` -> EXERCISE PASS
  (26/26 hard checks, 1 documented limitation), exit 0

## Scope

Changed (uncommitted): `src/gateway/gateway.blood` (fix + its test),
new `benchmarks/exercise_gateway.py`, this file. `src/agent/agent.blood`
and `src/app/main.blood` needed no changes.
