# Optimization analysis (2026-12-27)

Scope: analysis only, no code changes. Repo HEAD at analysis time: `2c489ff`
("Session perf debt paid: streaming reads, header-only recovery"), on top of
the CTO-measured state. CTO numbers are from 2026-12-26/27 (WSL2, maintainer
machine, medians). Cheap local re-measures below used `out/dsh-blood`
(2,843,136 bytes on disk; `size` reports `.text` 2,834,165 bytes) and the
Blood 0.0.24 toolchain. Estimates derived from code are labelled as
estimates; line-share binary figures are a proxy (prod lines per file vs
total prod lines), not per-object symbol sizes, and are upper bounds.

Baseline already paid (do not re-open): `--version` 1.19ms vs official DSH
172.85ms, RSS 2.1MB vs 69.6MB, ACP spawn+initialize 4.9ms after poll backoff,
200-turn mock loop median turn 0.109s, session RSS growth +6-8MB/200 turns
after the streaming fix (was +51MB), `open_append` recovery 4.5ms
(header-walk). Live Ember turn ~2.7s is provider-bound; nothing below
changes that. The remaining wins are per-turn repeated work inside
`run_once_impl`, not startup.

## Local cheap measures (this machine, 2026-12-27)

| Command | Median wall (7 runs, python subprocess) |
|---|---|
| `./out/dsh-blood --version` | 1.86ms (min 1.23ms) |
| `./out/dsh-blood doctor` | 2.73ms |
| `./out/dsh-blood --help` (unknown command) | 1.43ms |
| `acp` + one `initialize` line + EOF | 4.61ms |

Startup is already short-circuited: `--version`/`-V`/`version` return before
any settings load (`src/app/main.blood:283-312`), `doctor` is the first path
that loads settings (`src/app/main.blood:152-183`), and ACP loads settings
once at boot (`src/app/acp.blood:1336-1347`). There is no lazy-load win left
at startup worth more than ~3ms.

Test suite local note: a cached `blood test` run reported
`picked=363 executed=152 passed=354 cached=202` (verdict cache masks most
cost). A forced re-run in this sandbox refused all 363 tests because
`clang` is absent here (each test links its own `selected.bin`); CI installs
clang+lld (`.github/workflows/ci.yml:24-27`). Per-test timings
(`blood test --slowest N`) therefore still need a clang machine; section
"Test suite cost drivers" below uses test-region size and spawn/sleep
patterns instead, and says so.

## Opportunity table

Effort: S = under a day, M = days, L = week+. Gain figures marked "est."
are code-derived estimates, not measurements.

| # | Opportunity | Evidence (file:line + cost) | Estimated gain | Effort | Risk | Verdict |
|---|---|---|---|---|---|---|
| 1 | MCP servers spawn + initialize + tools/list on EVERY turn, then close | `src/agent/agent.blood:3318-3326` discover+build_specs at turn start, `src/agent/agent.blood:3690` close_all at turn end; discovery loop spawns each server serially (`src/mcp/mcp_client.blood:1314-1345`), timeout 10s/server (`src/mcp/mcp_client.blood:50`). Cost per turn = N spawns + 2 RPC round-trips each, even when the turn never calls an `mcp_*` tool. Zero when no servers configured (common case). | Largest absolute win when MCP is configured: est. 10-500ms/turn/server depending on server start time; 0ms when unconfigured | M-L | Med: long-lived MCP sessions must survive across turns in ACP; settings changes need invalidation | Keep feature, defer optimization to reuse (see Top 5 #4) |
| 2 | Same user settings file read+parsed up to 3x per turn, plus once per subprocess spawn | Hooks: `src/agent/agent.blood:3241-3248` -> `src/settings/settings.blood:1145-1151`. MCP: `src/agent/agent.blood:3310-3317` -> `src/settings/settings.blood:1197-1203`. Compression: `src/agent/agent.blood:3186-3205` full `settings.load(cwd)` again (skipped only if the env var is set). Sandbox: `src/subprocess/subprocess.blood:320-339` re-reads the user layer on EVERY `run_argv`/`run_shell` call (`src/subprocess/subprocess.blood:693,731`), i.e. per bash/pwsh/job tool call, not per turn. Note the hooks read repeats every turn whenever the user has zero hooks, because the cache test is `len()==0` (`src/agent/agent.blood:3241`). | Est. 0.1-0.5ms per extra parse for a small settings file; sandbox read is per tool call, so multi-tool turns pay it repeatedly | S-M | Low: cache keyed by path+mtime or by turn; trust rule (user layer only) unchanged | Keep, optimize (Top 5 #1, #2) |
| 3 | Instructions + skills discovery walks the tree and re-reads files every turn | `src/agent/agent.blood:3334` `build_system_context` per turn -> `src/context/context.blood:295-299` -> `load_instructions` (`src/context/context.blood:218-258`: for each ancestor dir, try 3 filenames, read hits up to 32KB total) and `skills.discover_from` (`src/skills/skills.blood:252-278`: walk up + home root, read+parse every `SKILL.md` up to 256KB each, `src/skills/skills.blood:192-214`). In a deep checkout this is dozens of stat/read calls per turn. | Est. 0.2-3ms/turn depending on tree depth and skill count; pure local FS work, visible against the 0.109s mock-turn median at 200 turns | M | Med: stale instructions if files change mid-session; mitigate with cwd-keyed cache + refresh on session resume | Keep, optimize (Top 5 #1) |
| 4 | Plan/goal derivation rescans and inflates the whole session prefix on every appended turn | `src/agent/agent.blood:3373-3415` starts `LineCursor` at byte 0; `src/session/session.blood:964-973` reads the entire file into `raw` (and clones it); `next_line` inflates zstd frames across the prefix (`src/session/session.blood:976-1110`). CTO already paid the recovery half (4.5ms header-walk, `src/session/session.blood:519-597`); derivation is the documented residual. ACP already computes a suffix cursor for replay (`src/app/acp.blood:462-475`, used at `src/app/acp.blood:762`) but does not pass it into `run_once_impl`. | O(history) per turn becomes O(new bytes). Est. grows linearly with session length; at 200 turns this is repeated prefix inflate+scan on top of the measured +6-8MB RSS growth | M | Med: derived (plan, goal, offset) must match bulk-fold semantics exactly; external edits to the session file would be missed | Keep, optimize (Top 5 #3) |
| 5 | `messages` Vec cloned and fully re-estimated every step | Step loop: `src/agent/agent.blood:3522` estimate on a clone, `src/agent/agent.blood:3593` `apply_token_budget(messages.clone(), ...)` per step, `src/agent/agent.blood:3625` `messages.clone()` + `turn_specs.clone()` into the provider call. `apply_token_budget` clones again (`src/context/context.blood:94-95`) and re-estimates the whole list from scratch per truncation iteration (`src/context/context.blood:102`), rebuilding the Vec by reconstruction each cut (`src/context/context.blood:138-160`). | O(steps x history) CPU + allocation. Est. low single-digit ms per long turn today; grows with history and tool-result sizes | M | Low: keep a running estimate, only rebuild on actual truncation | Keep, optimize (Top 5 #5) |
| 6 | `ApprovalPolicy` cloned per dispatch, including buffers and hook lists | Struct: `src/agent/agent.blood:541-613`, `stdin_buf: Bytes` at line 547, `ext_hooks`/`before_tool`/`recent_calls` Vecs at 573/581/585. Dispatch clones at entry (`src/agent/agent.blood:2330`), consult clones again (`src/agent/agent.blood:2371`, `1403`), step loop clones per call (`src/agent/agent.blood:3656`). 98 `policy.clone()` sites and 917 `.clone()` sites in `agent.blood` alone. The header comment at `src/agent/agent.blood:555-557` already flags that the struct "is cloned constantly". In ACP `line_dir` mode `stdin_buf` stays empty (reader thread owns stdin, `src/agent/agent.blood:548-557`), so the Bytes copy is cheap there; the legacy direct-stdin path (print/tests) pays O(buffered bytes) per dispatch. | Est. microseconds per dispatch in ACP mode; up to O(buffer) per call in legacy stdin mode. Main cost is allocation churn, not wall time | M-L | High if refactored broadly: the clone-threading is the ownership model of the language; touch only hot fields (move `stdin_buf` out of the policy into consult state) | Defer; only extract `stdin_buf` if legacy-path profiling ever shows it |
| 7 | Static tool specs rebuilt from literals every turn, re-cloned every step | `src/agent/agent.blood:3330` `tools.specs()` builds ~35 `ToolSpec` values with inline JSON strings (`src/tools/tools.blood:815-927`), then `src/agent/agent.blood:3631-3633` clones each MCP spec in and `src/agent/agent.blood:3625` clones the whole list per provider step. Only the MCP suffix varies per turn; the static prefix never changes inside a process. | Est. tens of microseconds per turn plus per-step clone of ~35 specs. Small, but free to cache | S | Low: cache static specs once per process; MCP specs still appended per turn | Keep, optimize opportunistically (part of Top 5 #1) |
| 8 | Catalog TABLE fully parsed into a Vec of entries per turn | `src/agent/agent.blood:3473` `cfg_for` -> `src/ai/catalog.blood:118-139` -> `flavor_for_model` (`src/ai/catalog.blood:85-111`) -> `catalog.all()` (`src/ai/catalog.blood:54-71`) splits the 18,488-byte TABLE (283 rows: opencode 166, opencode-go 56, openai 37, anthropic 18, deepseek 4) and allocates 283 entries with 3 string splits each, then clones the Vec up to 3 more times in the slash-matching passes (`src/ai/catalog.blood:90,99,104`). CTO measure: 56-70us/turn, once per turn in `cfg_for` only (not per step). | ~60us/turn saved by a single-pass TABLE scan that stops at first match; binary saving if rows are cut is at most the 18.5KB TABLE = 0.65% of binary | S | Low: pure function, exact-match semantics preserved | Defer; do it as a opportunistic micro-fix, not a project |
| 9 | LSP spawns a fresh server per tool call | Design stated at `src/tools/lsp.blood:5`; spawn at `src/tools/lsp.blood:524,1220`; initialize+request+shutdown per call (`src/tools/lsp.blood:1118-1195`); init timeout 10s (`src/tools/lsp.blood:57`). Three calls (diagnostics+hover+definition) on one file = 3 spawns. When no server binary exists the call is a named error before spawn (`src/tools/lsp.blood:1670`), so cost is only paid when a server is present. | Est. 100ms-seconds saved per extra call on the same file when a server is present; 0 otherwise | M | Med: persistent session must be threaded like `bash_persistent` (`src/agent/agent.blood:3260-3272` pattern) and closed on both paths | Keep feature; persistent-session variant is a defer candidate (see Top 5 honorable mentions) |
| 10 | Gateway: single-thread accept loop, prompt blocks everything; static index re-read per request | Limitation documented at `src/gateway/gateway.blood:9-13`; blocking serve loop at `src/gateway/gateway.blood:1813-1854`; prompt runs synchronously through `prompt_entry` (`src/gateway/gateway.blood:904-911,1044`). Static branch re-reads `index.html` from disk and re-injects boot JSON on every `GET /` (`src/gateway/gateway.blood:1275-1289`), and `resolve_confined` canonicalizes paths per static request (`src/gateway/gateway.blood:508-538`). | Threading the prompt path: unblocks the gateway during turns (latency for other clients goes from turn-length to ~0). Index caching: saves one read+canonicalize per `GET /`, est. sub-ms | L (threading) / S (index cache) | Med-High for threading: header at `src/gateway/gateway.blood:60-62` already names the unblock path (Env-free run path + per-prompt threads) | Keep; cache index now (S), threading defer |
| 11 | Schedule due-check reads schedule state every turn | `src/agent/agent.blood:3438-3453` calls `schedule.due(cwd, now)` at every turn start, including CLI `print` single turns. | Est. sub-ms to low-ms per turn depending on schedule file size | S | Low | Keep; fold into the Top 5 #1 cache if touched |
| 12 | Test suite: 363 tests, CTO clean-clone 34.5s wall | See "Test suite cost drivers" below. | CI/developer wall time only; 0 runtime impact | M | Low | Keep; measure first, then split |

## Per-turn repeated-work inventory

Everything `run_once_impl` does before the first provider step
(`src/agent/agent.blood:3214-3474`), in order:

1. `policy.clone()` (3227) + clear cancel sentinel (3229, one FS stat).
2. User hooks load if `ext_hooks` empty (3241-3248): reads+parses
   `~/.dsh-blood/settings.json`. Repeats every turn when the user has no
   hooks (empty-list cache test).
3. MCP: user servers load (3310-3317, same settings file again), discover
   = spawn+initialize+tools/list per server (3319), build_specs (3326).
4. `tools.specs()` static rebuild (3330).
5. `build_system_context` (3334): instruction walk + skills walk (row 3).
6. Session open_append (3348-3352): header-walk recovery 4.5ms (CTO,
   already optimized) + `session_compression_mode` settings load (3186).
7. Appended turns only: full-prefix derivation scan (3373-3415, row 4).
8. Schedule due poll (3439).
9. Provider config: `cfg_for` catalog parse 56-70us (3473, row 8).

Per step inside the loop: policy cancel stat (3501), estimate+budget on
clones (3522, 3593), specs+messages clone into provider call (3625), and per
tool call a policy clone chain (3656) plus sandbox template resolution
inside each subprocess spawn (row 2). Per subprocess spawn also:
`scrubbed_child_env` rebuild (`src/subprocess/subprocess.blood:668`).

Settings loads once at process boot are fine and not counted above:
ACP loads once (`src/app/acp.blood:1336`), CLI print/doctor/serve load
once (`src/app/main.blood:158,233,390`). The waste is only the per-turn
re-reads inside `run_once_impl`, which ACP settings already in memory
(`Server` fields) could serve.

## Binary size contributors

Prod lines = lines before the first top-level `test` in each file
(29,681 total). Test regions (9,630 lines) do not ship. Line-share % of
`.text` is a proxy upper bound.

| File | Prod lines | Share | Proxy .text |
|---|---|---|---|
| `src/agent/agent.blood` | 3,782 | 12.7% | ~360KB |
| `src/gateway/gateway.blood` | 1,853 | 6.2% | ~176KB |
| `src/app/acp.blood` | 1,566 | 5.3% | ~150KB |
| `src/tools/lsp.blood` | 1,416 | 4.8% | ~136KB |
| `src/mcp/mcp_client.blood` | 1,346 | 4.5% | ~129KB |
| `src/tools/web.blood` | 1,216 | 4.1% | ~116KB |
| `src/settings/settings.blood` | 1,205 | 4.1% | ~115KB |
| `src/schedule/schedule.blood` | 1,153 | 3.9% | ~110KB |
| `src/ai/provider-deepseek/transport.blood` | 1,134 | 3.8% | ~108KB |
| `src/session/session.blood` | 1,084 | 3.7% | ~104KB |
| `src/jobs/jobs.blood` | 1,054 | 3.6% | ~101KB |
| `src/subagent/acp_client.blood` | 1,020 | 3.4% | ~97KB |
| `src/tools/pwsh.blood` | 926 | 3.1% | ~88KB |
| `src/tools/tools.blood` | 913 | 3.1% | ~87KB |
| `src/ai/provider-deepseek/flavors.blood` | 900 | 3.0% | ~86KB |
| `src/ai/catalog.blood` TABLE string | 176 (code) | 0.6% | 18.5KB fixed TABLE |

The 775KB Phase 1 slice grew to 2.8MB because the motor is now complete
(38.5k source lines total, 29.7k prod). No single subsystem dominates;
agent+gateway+acp together are 24%. Any cut below 1% needs a subsystem
removal, which is a product decision, not an optimization.

## Test suite cost drivers

363 tests (counted `^test ` across `src/`). CTO clean-clone wall: 34.5s.
Local cached run: 152 executed, 202 verdict-cached, so warm runs hide the
cost. Each test links its own binary (363 clang links dominate a clean
run; this sandbox has no clang, so `--slowest` could not be measured
here). By test-region size and spawn/sleep content, the likely drivers:

| File | Tests | Test lines | Why it is probably slow |
|---|---|---|---|
| `src/agent/agent.blood` | 55 | 1,982 | Largest test region; dispatch, subagent, ACP-client and loop tests, some with 20ms poll sleeps (`src/agent/agent.blood:5190`) |
| `src/app/acp.blood` | 18 | 499 | Session/prompt/replay flows over temp session files |
| `src/settings/settings.blood` | 18 | 458 | Pure parsing, but many tempdir fixtures |
| `src/session/session.blood` | 18 | 452 | zstd write/recovery/torn-tail tests over temp files |
| `src/tools/bash.blood` | 13 | 366 | Real spawns: `head -c 200000` streams (`src/tools/bash.blood:559,564,706`), 300ms sleep + grandchild kill (`src/tools/bash.blood:589-637`) |
| `src/subprocess/subprocess.blood` | 14 | 364 | ~20 spawn-ish tests, 200KB stream test (`src/subprocess/subprocess.blood:865`) |
| `src/tools/lsp.blood` | 5 | 362 | Fake-server protocol tests |
| `src/jobs/jobs.blood` | 7 | 244 | Real background jobs, `sleep 30` procs killed by test (`src/jobs/jobs.blood:1111,1173`), 10-30ms poll sleeps |

First step before any split: run `blood test --slowest 20` on a clang
machine and record the ranking in `benchmarks/`. Then tag pure vs
spawn/sleep tests (`--tag`/`--skip-tag` exist in `blood test`) and run the
spawn subset in CI nightly instead of per-push.

## CUT list

Quantified where possible. "Proxy" = line-share estimate of `.text`,
upper bound only.

1. **Dead pub definitions (zero behavior change).** A whole-repo reference
   count found definitions with no other reference: `agent.run_once_with_policy_max_turns`
   (`src/agent/agent.blood:3743`), `app.DEFAULT_MODEL` / `app.DEFAULT_BASE_URL`
   (`src/app/main.blood:21-22`), `acp.ERR_INVALID_REQUEST` (`src/app/acp.blood:75`),
   `context.TOKEN_BUDGET_FALLBACK` (`src/context/compaction.blood:24`),
   `tools.BASH_STREAM_CAP_BYTES` (`src/tools/bash.blood:49`),
   `session_query.root_resolved` (`src/tools/session_query.blood:66`),
   `session.fold_text` (`src/session/projection.blood:392`). Saving: ~0
   binary (dead code is likely stripped), small source hygiene. Effort S,
   risk near zero (package entry is `app.main` only, `package.blood:5`).
   Verdict: cut.
2. **pwsh tools on non-Windows builds.** `pwsh`+`pwsh_persistent` are
   always compiled and always advertised in specs and the system prompt
   (`src/tools/tools.blood:912-918`, `src/agent/agent.blood:2904`), yet the
   file header notes pwsh/powershell is verified absent on the dev/CI
   Linux box (`src/tools/pwsh.blood:38-40`) and CI prints `pwsh: absent`
   (`.github/workflows/ci.yml:44-46`). Calls answer a named error via
   `resolve_binary` (`src/tools/pwsh.blood:70-82`). Saving: 926 prod
   lines = 3.1% proxy (~88KB upper bound) plus 2 fewer tool specs in every
   provider request on Linux. Cheaper variant with the same runtime
   saving: drop pwsh specs dynamically when `resolve_binary` fails, using
   the existing per-turn spec mechanism (MCP specs at
   `src/agent/agent.blood:3330-3333` prove the pattern). Verdict: defer to
   a build flavor or dynamic spec gating; keep the code for Windows.
3. **Catalog rows for unreachable bare-model lookups.** First match in
   table order wins (`src/ai/catalog.blood:10-13,89-94`), so a later row
   with the same model id is only reachable via the qualified
   `provider/model` pass (`src/ai/catalog.blood:96-108`). The `context`
   column is parsed but unused by prod flavor lookup; only tests assert
   it (`src/ai/catalog.blood:224-235`), and `models_for_flavor`/
   `providers()` have no prod callers (tests only, `src/ai/catalog.blood:141-166`).
   Saving: at most a few KB of the 18.5KB TABLE (0.65% of binary) and
   ~60us/turn only if paired with row 8. Verdict: defer; not worth
   breaking qualified lookup for <0.3% binary.
4. **Gateway static file serving (optional).** `confine`/`resolve_confined`/
   `boot_inject`/`content_type` plus the static branch
   (`src/gateway/gateway.blood:487-538,1275-1310`) exist so the gateway can
   serve `gui-dist` itself. If the GUI is served by a separate static
   host, this is ~120-180 prod lines (proxy ~11-17KB) and removes a
   per-request read+canonicalize. Verdict: keep by default (single-binary
   story is a feature); cut only if deployment changes.
5. **Whole subsystems: do not cut.** LSP (1,416 lines, ~136KB proxy),
   gateway (1,853, ~176KB), MCP client (1,346, ~129KB), schedule (1,153),
   jobs (1,054), terminal (803), workflow/ralph (471), session_query (616)
   are each coherent features with tests. Removing any is a product cut,
   not an optimization, and saves at most ~5% binary each. LSP and pwsh
   are already inert when their binaries are absent (named error, no
   spawn), so the runtime cost of keeping them is binary bytes only.
   Verdict: keep all.
6. **Legacy direct-stdin path: defer.** The ACP reader-thread queue is
   primary (`src/app/acp.blood:1348-1408`); the legacy direct-read fallback
   (empty `line_dir`, `stdin_buf` consult path `src/agent/agent.blood:800-816`)
   still serves print/gateway/tests. Cutting it saves a few hundred lines
   but touches the approval-consult path. Verdict: defer until legacy
   callers are gone.
7. **Docs, spikes, benchmarks in the repo: cut from tarballs, keep in git.**
   `docs/` is 432KB on disk (SPIKE files 76KB, ten REVIEW files ~180KB),
   `benchmarks/` is 560KB (9,179 lines of Python + dated RESULTS files).
   Binary/runtime saving: exactly 0 (neither is in `package.blood` src).
   Saving if a release tarball ships them: ~1MB download. Verdict: keep
   in repo, exclude from release artifacts.
8. **Duplicate binary at repo root.** `app` (2.7MB) sits next to
   `out/dsh-blood` (2.8MB). Not a code cut, but shipping both doubles
   artifact size. Verdict: publish one.

## Top 5 recommendations (gain/effort)

1. **Cache turn-start filesystem work per process (settings, instructions,
   skills, static specs).** Rows 2, 3, 7, 11. One settings parse instead of
   3-4, one instruction/skills walk per session instead of per turn.
   Estimated gain: est. 0.5-3ms/turn in a typical checkout, more in deep
   trees with many skills; compounds over 200-turn sessions. Effort M.
   First step: add a "loaded" flag + cached values beside the existing
   `ext_hooks` precedent in `ApprovalPolicy`
   (`src/agent/agent.blood:3241-3248`, `581`), keyed by cwd; refresh on
   session resume. ACP already threads the policy across prompts
   (`src/app/acp.blood:745,781`), so no new plumbing shape is invented.
2. **Resolve the sandbox template once per turn, not per spawn.** Row 2.
   Estimated gain: one settings read+parse saved per bash/pwsh/job tool
   call after the first in a turn. Effort S-M. First step: resolve in
   `run_once_impl` next to the hooks load (`src/agent/agent.blood:3241`)
   and thread the template through `RunCtx` (`src/agent/agent.blood:3499`)
   into `subprocess.run_argv` (`src/subprocess/subprocess.blood:693`),
   keeping the env override semantics identical.
3. **Persist derivation state across appended turns (suffix-only).**
   Row 4. Estimated gain: appended-turn cost stops growing with history;
   est. saves the repeated prefix inflate+scan, CTO-documented residual
   after the 4.5ms recovery fix. Effort M. First step: have `run_once_impl`
   return `(plan_state, goal_state, end_byte_offset)` alongside the policy
   and accept an optional start offset; seed it from ACP's existing
   `existing_replay_cursor` (`src/app/acp.blood:462-475`) instead of byte 0
   (`src/agent/agent.blood:3374`). Keep the byte-0 path as the fallback
   when no offset is supplied, and assert equality in tests.
4. **Reuse MCP connections across turns in long-lived processes.**
   Row 1. Estimated gain: when MCP is configured, removes N spawns +
   2N RPCs per turn (est. 10-500ms/turn/server); zero when unconfigured.
   Effort M-L. First step: keep the discovered registry on `acp.Server`
   (next to `policy`, `src/app/acp.blood:745`) and rediscover only when
   the user settings file mtime/content changes; `close_all` moves from
   per-turn (`src/agent/agent.blood:3690`) to server shutdown. Print mode
   keeps today's per-turn discovery.
5. **Incremental token estimate in the step loop.** Row 5. Estimated gain:
   removes one full clone + full re-estimate per step and per truncation
   iteration; est. low single-digit ms on long multi-step turns, growing
   with history. Effort M. First step: track the estimate as a loop-local
   variable updated on each `messages.push` (`src/agent/agent.blood:3638,3667`)
   and pass it into `apply_token_budget` (`src/context/context.blood:94`)
   so the guard loop re-estimates only after an actual cut.

Honorable mentions, in order: catalog single-pass scan (row 8, S effort,
~60us/turn, do opportunistically); gateway index.html caching (row 10, S);
persistent LSP session threaded like `bash_persistent` (row 9, M, large
when LSP is actually used); `blood test --slowest 20` ranking then
pure/spawn test split (row 12, M, CI wall only).

## What not to do

- Do not chase `--version` startup (1.19ms CTO). It is already optimal.
- Do not split `ApprovalPolicy` broadly (row 6): clone-threading is the
  ownership model; the measured cost in ACP mode is small because
  `stdin_buf` is empty on the primary path.
- Do not cut catalog rows or subsystems for binary %: the TABLE is 0.65%
  of the binary and the largest subsystem is ~6% proxy. The binary is
  2.8MB because the motor is complete, not because of removable fat.
- Do not parallelize the gateway before the Env-free prompt path exists;
  the header at `src/gateway/gateway.blood:60-62` names that prerequisite.
