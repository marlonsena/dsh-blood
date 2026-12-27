# Exercise live parallel: dsh-blood vs official DSH (real data/config)

Script: `benchmarks/exercise_live_parallel.py`. Date: 2026-12-27 10:36 -03. Codeword seeded in notes.txt: `PELICAN-7391` (assert target, not a secret).

## Setup

- Blood workspace `/tmp/exercise-live/ws` (fresh): AGENTS.md copied from `~/.dsh/AGENTS.md` (7629 bytes, real user instructions), notes.txt with codeword line, code.blood sample.
- Skill: `business-research` from `/home/marlon/marlon-brain/skills/business-research/SKILL.md` (2689 bytes; real dirs checked: `~/.dsh/skills`, `~/marlon-brain/skills`; `~/.config/opencode/skills` absent). Initial mode in ws: symlink.
- Official workspace `/tmp/exercise-live/ws-official`: same seeded files; skill mode symlink. Official HOME/DSH_HOME isolated under `/tmp/exercise-live/official-home` (real `~/.dsh` untouched).
- Blood env: DEEPSEEK_BASE_URL=https://opencode.ai/inference/openai/v1, DSH_BLOOD_PROVIDER=responses, DSH_BLOOD_MODEL=muse-ember-1.1, DSH_BLOOD_SESSION_ROOT=/tmp/exercise-live/sessions-blood; key loaded in-memory only from ~/.dsh/.credentials.yaml (never printed; asserted absent below).
- Permissions: ACP client auto-allow-once on session/request_permission.
- Memory sampler: 1 s poll, VmRSS (/proc status) + PSS (smaps_rollup) summed over each spawned process tree; 'loaded' = sampled while at least one prompt in flight, 'idle_after' = after all prompts, before close.

## Blood arm: per-prompt assertions (5 concurrent clients)

Wall: 14.2 s. P4 symlink handling: see per-client notes.

| Client | Prompt | Pass | Time (s) | StopReason | Skill mode | Evidence (sanitized snippet) |
|---:|---|:-:|---:|---|---|---|
| 0 | P1 | PASS | 2.27 | end_turn | symlink | Running it now. marker-0 /tmp/exercise-live/ws marker-0 /tmp/exercise-live/ws |
| 0 | P2 | PASS | 1.94 | end_turn | symlink | exercise_live_parallel.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 0 | P3 | PASS | 1.63 | end_turn | symlink | In English, concisely and directly, leading with the conclusion. |
| 0 | P3PT | PASS | 1.5 | end_turn | symlink | Em PT-BR, conciso e direto em estilo BLUF: conclusão primeiro, sem preâmbulo. |
| 0 | P4 | PASS | 3.28 | end_turn | symlink | r a primeira regra. # Business Research Research markets, competitors, industry trends, and business intelligence using Exa AI and Firecrawl, filing findings into the gro |
| 0 | P5 | PASS | 2.41 | end_turn | symlink | file content: 'hello-0' |
| 1 | P1 | PASS | 2.35 | end_turn | symlink | Running it now. marker-1 /tmp/exercise-live/ws marker-1 /tmp/exercise-live/ws |
| 1 | P2 | PASS | 3.43 | end_turn | symlink | exercise_live_parallel.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 1 | P3 | PASS | 1.22 | end_turn | symlink | In concise, direct English, leading with the result in short sentences. |
| 1 | P3PT | PASS | 1.59 | end_turn | symlink | Em PT-BR, conciso e direto, liderando pela conclusão. |
| 1 | P4 | PASS | 2.27 | end_turn | symlink | ess-research skill. # Business Research Research markets, competitors, industry trends, and business intelligence using Exa AI and Firecrawl, filing findings into the gro |
| 1 | P5 | PASS | 2.68 | end_turn | symlink | file content: 'hello-1' |
| 2 | P1 | PASS | 3.71 | end_turn | symlink | : field 'description' must be non-empty marker-2 /tmp/exercise-live/ws ``` marker-2 /tmp/exercise-live/ws ``` |
| 2 | P2 | PASS | 2.25 | end_turn | symlink | exercise_live_parallel.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 2 | P3 | PASS | 1.17 | end_turn | symlink | In English, concise and direct, leading with the conclusion. |
| 2 | P3PT | PASS | 1.37 | end_turn | symlink | Em PT-BR, conciso e direto, liderando pelo resultado. |
| 2 | P4 | PASS | 2.14 | end_turn | symlink |  business-research. # Business Research Research markets, competitors, industry trends, and business intelligence using Exa AI and Firecrawl, filing findings into the gro |
| 2 | P5 | PASS | 2.59 | end_turn | symlink | file content: 'hello-2\n' |
| 3 | P1 | PASS | 3.19 | end_turn | symlink | Running that command. marker-3 /tmp/exercise-live/ws marker-3 /tmp/exercise-live/ws |
| 3 | P2 | PASS | 2.35 | end_turn | symlink | exercise_live_parallel.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 3 | P3 | PASS | 1.46 | end_turn | symlink | In your message's language, concise and direct, leading with the conclusion. |
| 3 | P3PT | PASS | 1.08 | end_turn | symlink | Em PT-BR, conciso e direto, liderando pelo resultado sem preâmbulo. |
| 3 | P4 | PASS | 1.98 | end_turn | symlink |  business-research. # Business Research Research markets, competitors, industry trends, and business intelligence using Exa AI and Firecrawl, filing findings into the gro |
| 3 | P5 | PASS | 2.1 | end_turn | symlink | file content: 'hello-3' |
| 4 | P1 | PASS | 3.67 | end_turn | symlink | : field 'description' must be non-empty marker-4 /tmp/exercise-live/ws marker-4 /tmp/exercise-live/ws |
| 4 | P2 | PASS | 2.43 | end_turn | symlink | exercise_live_parallel.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 4 | P3 | PASS | 1.47 | end_turn | symlink | In English, since that is your message's language, concisely and directly with no preamble. |
| 4 | P3PT | PASS | 0.98 | end_turn | symlink | Em PT-BR, direto e conciso, sem preâmbulo. |
| 4 | P4 | PASS | 2.14 | end_turn | symlink | ess-research agora. # Business Research Research markets, competitors, industry trends, and business intelligence using Exa AI and Firecrawl, filing findings into the gro |
| 4 | P5 | PASS | 3.33 | end_turn | symlink | file content: 'hello-4' |

Blood score: 30/30 prompt assertions PASS (5 clients, last P4 attempt counts; prompts P1,P2,P3,P3PT,P4,P5 — P3 in English asserts language-of-message + style, P3PT in PT-BR asserts the Portuguese branch).

## Memory under load: dsh-blood (5 clients)

| Phase | N alive | VmRSS sum (MB) | PSS sum (MB) | Per-proc VmRSS (MB) | Per-proc PSS (MB) |
|---|---:|---:|---:|---|---|
| loaded (max sample, mid-prompt) | 5 | 97.3 | 32.6 | 19.4, 19.4, 19.5, 19.4, 19.6 | 6.4, 6.4, 6.6, 6.5, 6.7 |
| idle_after (post-prompts, pre-close) | 5 | 30.8 | 12.3 | 6.1, 6.1, 6.2, 6.2, 6.2 | 2.4, 2.4, 2.5, 2.5, 2.5 |

Loaded samples collected: 13 (1 s poll). Idle samples: 1.

## Official arm (timeboxed)

Budget 300 s, wall 2.9 s, 2 concurrent clients, env DEEPSEEK_API_KEY + OPENCODE_API_KEY + DEEPSEEK_BASE_URL=https://opencode.ai/inference/openai/v1 set; key/base-url are harmless if its own profile resolution ignores them.

| Client | initialize | session/new | set_config_option | Prompt responded | StopReason | Marker | Codeword | Overall | Evidence |
|---:|---|---|---|:-:|---|:-:|:-:|---|---|
| 0 | ok | ok | FAIL {'jsonrpc': '2.0', 'id': 50, 'error': {'code': -32602, 'message': 'Invalid params: unknown model option: DeepSeek API'}} | False | None | FAIL | FAIL | FAIL | {'code': -32603, 'message': 'Internal error: turn failed: DeepSeek Messages request failed (404)'} |
| 1 | ok | ok | FAIL {'jsonrpc': '2.0', 'id': 50, 'error': {'code': -32602, 'message': 'Invalid params: unknown model option: DeepSeek API'}} | False | None | FAIL | FAIL | FAIL | {'code': -32603, 'message': 'Internal error: turn failed: DeepSeek Messages request failed (404)'} |

Official arm reached session/new but the prompt did not pass within budget (see evidence/error above).

Verdict: FAIL-with-evidence, blocked by config/protocol, not by time. initialize and session/new succeed in the isolated profile; the offered model config option is the provider name "DeepSeek API" (set_config_option rejects it as unknown model option), and the prompt turn fails with "DeepSeek Messages request failed (404)": the isolated profile's DeepSeek provider speaks the Messages API shape, which the https://opencode.ai/inference/openai/v1 endpoint does not serve (a run-1 variant without DEEPSEEK_BASE_URL failed earlier with an invalid-key error from the default DeepSeek endpoint, so the env base URL was honored). Fixing the official arm would require editing its isolated profile config (provider + model + endpoint shape), outside the timebox; per protocol we stopped.

## Memory under load: official DSH (ACP profile)

| Phase | N alive | VmRSS sum (MB) | PSS sum (MB) | Per-proc VmRSS (MB) | Per-proc PSS (MB) |
|---|---:|---:|---:|---|---|
| loaded (max sample, mid-prompt) | - | not sampled | not sampled | - | - |
| idle_after (post-prompts, pre-close) | 2 | 447.1 | 344.3 | 224.3, 222.8 | 172.8, 171.5 |

Loaded samples collected: 0 (1 s poll). Idle samples: 1.

## Flaws in the 426x claim, quantified under load

Prior claim (RESULTS-engine-2026-12-26.md): at N=20 idle, official web PSS sum 2750.0 MB vs blood 6.46 MB = 426x (VmRSS 54x). That ratio compares IDLE processes: official web server (GUI+motor, ~137 MB PSS/proc idle) vs blood ACP daemon before any turn (measured ~0.32 MB PSS/proc idle in that table; earlier idle VmRSS ~2.4 MB/proc). Under load both sides grow: blood must hold session state, context, tool subprocesses (bash/curl children are inside the measured tree), and per-client prompt working set. The idle ratio therefore overstates the loaded ratio by roughly the blood loaded/idle growth factor measured below; conversely the official side under load is NOT measured here if its arm was blocked, so no loaded ratio is claimed for it.

Measured blood (this run, N=5): loaded-max PSS sum 32.6 MB vs idle-after PSS sum 12.3 MB (growth x2.7 PSS, x3.2 VmRSS). Against blood pristine idle (~2.4 MB VmRSS / ~0.32 MB PSS per proc from RESULTS-engine-2026-12-26.md), loaded per-proc is 19.4 MB VmRSS (x8.1) and 6.5 MB PSS (x20).

Loaded-basis ratios (blood loaded vs official ACP idle/startup, since the official turn died at the 404 before any loaded sample; per-proc): PSS 172.2 / 6.5 = ~26x, VmRSS 223.6 / 19.4 = ~12x. So the 426x idle PSS claim collapses to roughly 26x once blood carries real concurrent turns (and the official side never got to load at all here; its loaded number would only grow). Honest quoting: 426x = pristine-idle PSS at N=20 on a web-server basis; under live concurrent load the measured gap is ~26x PSS / ~12x VmRSS per process. Do not quote 426x as a concurrency-under-load number.

Runs: run 1 (pre-fix binary) proved the symlink-skill bug (P4 failed via symlink 4/5, passed on copy) and scored 20/25 with a naive P3 keyword assert; run 2 (fixed binary) 28/30; run 3 (assert + idle-gate fixes in this script only) 30/30, tables above. `blood check .` ok; `blood test .` 368 passed / 0 failed after the skills fix.

## Bugs fixed

- `src/skills/skills.blood` `scan_root`: discovery skipped symlinked skill dirs (DirEntry kind check classified symlink-to-dir as non-Dir). Proved live in run 1 (P4 failed with symlink for 4/5 clients, passed after copy). Fixed by follow-stat dir classification; regression test 'discover follows symlinked skill dir' added. Final run: P4 passes first-try via symlink for all 5 clients (skill_mode=symlink, no copy retry).

## Cleanup / secrets

Orphan check after teardown (own pids + /proc cmdline scan for /tmp/exercise-live): none. Pre-existing user GUI server untouched (only own process groups signalled).
Secret assertion: script asserts loaded key and oc_sk_/sk- patterns absent from this file and /tmp/exercise-live/results.json before exit.

Scheduler: blood=16.2s official=4.9s (seconds spent in arms, informational).



## CTO addendum: single real session, idle vs active peak

Measured directly (2026-12-27):
- Blood, one ACP session (real Ember turn with bash + read tools,
  3.0s wall): idle-after-open VmRSS 3.7 MB / PSS 2.1 MB; peak during
  turn VmRSS 5.6 MB / PSS 4.0 MB; after turn 5.8 MB / 4.2 MB.
  Answer asserted compute-421 and codeword ORCHARD-42, no leak.
- Official, the user's live GUI server process (pid found via
  `dsh web --port 3080`, serving the session this work was done in):
  VmRSS 731.5 MB / PSS 689.4 MB for the single long-lived process
  with all GUI state loaded. Not a fresh-boot number; shown as the
  real-world single-process footprint.

Honest ratio ladder: idle ACP density PSS 426x (N=20, pristine) >
loaded 5-proc PSS ~26x per process (official side idle-only in that
arm; loaded official would grow further) > loaded single-session
peak PSS 4.0 MB vs fresh official ACP idle ~155-174 MB (~40x).
