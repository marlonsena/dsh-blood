# Live reasoning_content exercise - 2026-12-27

Date: 2026-12-27T01:58:50.691762+00:00 (UTC)
Endpoint host: opencode.ai (https://opencode.ai/inference/openai/v1)
Model: muse-ember-1.1
Wire: openai
Binary: `/home/marlon/dsh-blood/out/dsh-blood`
Script: `benchmarks/live_reasoning.py`
Verdict: provider/binary emitted no reasoning_content on a hard prompt (see probe counts)

## Per-check results

- print_exit_0: PASS
- reasoning_produced: FAIL
- reasoning_persisted_in_session: FAIL
- acp_turn2_ok: PASS
- reasoning_replayed_without_400: FAIL
- final_answer_correct: PASS
- followup_remainder_correct: PASS
- no_secret_leak: PASS

- secret_leaked: false (key loaded in-memory only from
  ~/.dsh/.credentials.yaml, asserted absent from argv and all captured
  output; this file was scanned for it before writing)

## Phase 1: `print` run (hard prompt: bash 17*24+13, then multi-step split)

- wall_s: 5.782
- exit: 0
- timeout: false
- stdout: 'Step 1: Compute $17 \\times 24 + 13$ using bash.\n$17 \\times 24 = 408$\n$408 + 13 = 421$\n\nThe total is 421 pages. Bash confirmed: `421`\n\nStep 2: Split 421 pages equally among 7 days.\n$421 \\div 7 = 60$ remainder $1$, since $7 \\times 60 = 420$ and $421 - 420 = 1$.\nBash confirmed: `60 1`\n\nSo there are 60 full pages per day for 7 days, with 1 page remainder to read on day 8.\n\nANSWER: 421, 60, 1'
- stderr: ''

## Phase 2: session decode (system zstd -dc; reasoning text never dumped)

- `session.v4.jsonl.zstd` (5640 B, decode_ok=true): events=session,turn/start,step/start,system/message,user/message,request/header,assistant/message,tool/call,tool/result,step/end,step/start,request/header,assistant/message,tool/call,tool/result,step/end,step/start,request/header,assistant/message,step/end,turn/end; reasoning-chunks=0 (0 chars); text-chunks=3; parse_errors=0
- `session.v4.jsonl.zstd` (3964 B, decode_ok=true): events=session,turn/start,step/start,system/message,user/message,request/header,assistant/message,tool/call,tool/result,step/end,step/start,request/header,assistant/message,step/end,turn/end; reasoning-chunks=0 (0 chars); text-chunks=2; parse_errors=0
- `session.v4.jsonl.zstd` (15529 B, decode_ok=true): events=session,turn/start,step/start,system/message,user/message,request/header,assistant/message,tool/call,tool/result,step/end,step/start,request/header,assistant/message,tool/call,tool/result,step/end,step/start,request/header,assistant/message,tool/call,tool/result,step/end,step/start,request/header,assistant/message,step/end,turn/end; reasoning-chunks=0 (0 chars); text-chunks=2; parse_errors=0

Reasoning in session records proves assembler -> session persistence.
The print turn completing with exit 0 after the tool call proves the
request-2 replay (assistant message incl. reasoning_content when
present) was accepted by the provider without a 400.

## Phase 3: ACP two-turn drive (same session, auto-allowed permissions)

- initialize_ok: true
- session_created: true
- acp_wall_s: 7.725
- child_exit: 0
- turn 1: ok=true, wall=2.592s, thought_chunks=0 (0 chars), message_chars=405, permissions_seen=1, error=''
- turn 2: ok=true, wall=5.131s, thought_chunks=0 (0 chars), message_chars=101, permissions_seen=4, error=''

Turn 2 asks for the remainder from turn 1's answer only. Its success
proves the turn-2 request (session history replayed) was accepted by
the provider without a 400; when reasoning was persisted (phase 2),
that replay includes reasoning_content. Caveat recorded honestly: if
the turn-2 assistant text says it could not see the prior answer and
searches the workspace instead, in-context history use is unproven
even though the request succeeded (see script stdout summary).

## Prompt set (fixed, no secrets)

- Turn 1: 'Use the bash tool to compute 17*24+13. Then reason step by step, showing your work: a reading group has that many pages to split equally among 7 days, with the remainder read on day 8. How many full pages per day for 7 days, and what is the remainder? End your answer with exactly this format: ANSWER: <total>, <full per day>, <remainder>'
- Turn 2 (ACP only): 'From your previous answer only: what was the remainder when those pages were split among 7 days? Reply with exactly: REMAINDER: <n>'
- Expected: 17*24+13=421; 421 over 7 days = 60/day, remainder 1.

## Direct curl streaming probe (raw endpoint, counts only)

### variant: plain

- http_status: 200
- wall_s: 2.159
- sse_chunks: 9
- reasoning_content delta chunks: 0 (0 chars)
- content delta chunks: 6 (212 chars)
- tool_call chunks: 0

### variant: effort_high

- http_status: 200
- wall_s: 1.827
- sse_chunks: 9
- reasoning_content delta chunks: 0 (0 chars)
- content delta chunks: 6 (192 chars)
- tool_call chunks: 0

## Method notes

- Session root: /tmp/dsh-blood-live-reasoning/sessions (temp, rebuilt each run)
- Reasoning counts/chars only; full reasoning text is never written here.
- Probe (when present) counts raw SSE delta fields in-memory; no payload
  content is recorded.
