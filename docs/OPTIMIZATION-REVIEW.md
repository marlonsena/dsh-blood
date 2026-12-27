# Optimization review: adversarial check (2026-12-27)

Scope: review only, no code changes. Doc under review:
`docs/OPTIMIZATION.md` (HEAD claim: `2c489ff`).

Repo state at review time: HEAD is `0b917e0` ("ci: pin Blood 0.0.24,
retry installer, allow known lint debt"), i.e. `2c489ff` plus exactly
two files: `.github/workflows/ci.yml` (+24 lines) and new
`blood-lint.json`. No `src/` file differs from the doc's refs. Two
consequences: (a) all src file:line citations in the doc remain valid;
(b) ci.yml line numbers shifted, pwsh diagnostics now at
`.github/workflows/ci.yml:49-50` (doc said 44-46).

Scale yardstick used throughout: a live turn is ~100ms (mock) to ~30s
(provider-bound, typical ~2.7s). Any saving under ~10ms/turn is under
0.1% of a live turn and only visible in the mock loop or at very long
histories. Local measures this round (python subprocess, 30 runs,
this machine): `--version` median 2.50ms, `doctor` median 2.36ms.
Process spawn dominates both, so one `settings.load` (doctor's whole
remaining path included) costs well under 0.5ms here. Note
`~/.dsh-blood/settings.json` does not exist on this machine, so the
loads below took the early-return path (`read_layer` stat then empty
layer, `src/settings/settings.blood:1067-1085`).

## Top 5 verdicts

| # | Item | Claim | Verified cost (evidence) | Verdict | Corrected gain |
|---|---|---|---|---|---|
| 1 | Cache turn-start FS work (settings, instructions, skills, specs) | Up to 3-4 settings parses + instruction/skill walks per turn, 0.5-3ms/turn | Real, and understated in one place. Per turn inside `run_once_impl`: hooks load gated on `policy.ext_hooks.len() == 0` (`src/agent/agent.blood:3241`), so zero-hook users re-read every turn, confirmed. MCP servers load unconditionally (`src/agent/agent.blood:3310-3317`, internally `load_user_mcp_servers` → `read_layer`, `src/settings/settings.blood:1197-1203`). Compression mode does a full `settings.load(cwd)` (user+project layers) unless the env var is set (`src/agent/agent.blood:3186-3205`). That is 3 user-layer reads + 1 project-layer read per turn, plus `build_system_context` walk (`src/agent/agent.blood:3334` → `src/context/context.blood:295-299`, `src/skills/skills.blood:252-278` walks every ancestor). | Worth testing now, narrow version only (see below) | Typical (small/absent settings): 0.3-1.5ms/turn. Deep tree + many skills: up to ~2-3ms. Against a live turn: <0.1%. Against the 0.109s mock median: ~1-3% |
| 2 | Resolve sandbox template once per turn, not per spawn | One settings re-read per bash/pwsh/job call | Real. `resolve_sandbox_template` (`src/subprocess/subprocess.blood:320`) calls `settings_layer_sandbox_cmd(user_path)` → `read_layer` on every `run_argv`/`run_shell` (`src/subprocess/subprocess.blood:693,731`), i.e. per tool call, not per turn. Nuance the doc misses: when `DSH_BLOOD_SANDBOX_CMD_JSON` env is set (line 322-329) no file is read at all, and when HOME is unset it returns early. The repeated read only bites in the no-env config. | Later; bundle with #1 (same cache mechanism) | Saves 1 user-layer read per tool call after the first: est. 0.05-0.3ms/call with a small settings file, ~0 when env-configured or file absent. Negligible live |
| 3 | Suffix-only plan/goal derivation | O(history) prefix inflate+scan per appended turn becomes O(new bytes) | Real cost, overstated fix. Derivation starts `line_cursor_from_byte(path, 0)` (`src/agent/agent.blood:3374`) and `next_line` batch-inflates every zstd frame in the prefix (`src/session/session.blood:1004-1050`). ACP already computes the end-of-file offset (`existing_replay_cursor`, `src/app/acp.blood:462-475`) but only uses it for replay filtering, never passes it in. Correction: `line_cursor_from_byte` reads and clones the entire file regardless of offset (`src/session/session.blood:964-973`, `Fs.read` then `raw.clone()`), so a suffix start saves inflate+scan+fold, not the read/clone. "O(new bytes)" is wrong as stated; getting there also needs a seek/suffix read. | Worth testing now, with the corrected scope | Saves prefix inflate+scan only. Est. 0 at short histories, 1-10ms/turn at 200-turn histories, growing linearly. The only Top-5 item whose cost grows without bound |
| 4 | Reuse MCP connections across turns | Spawn+initialize+tools/list per server per turn, 10-500ms/server | Real when configured: discovery gated on `loaded_mcp_servers.len() > 0` (`src/agent/agent.blood:3318-3326`), serial spawns (`src/mcp/mcp_client.blood:1314-1345`), `close_all` at turn end (`src/agent/agent.blood:3690`). Default path: exactly zero. No servers configured → discovery skipped, `build_specs` on empty clients, close is a no-op. Default `mcp_servers` is `Vec.new()` (`src/settings/settings.blood:273`). | Later (only if MCP usage is real) | 0ms/turn default. When configured: plausibly 20-500ms/turn/server. This is conditional upside, not a default-path win |
| 5 | Incremental token estimate in step loop | Full clone + full re-estimate per step and per truncation iteration | Real, and worse than stated (triple clone). Caller clones at `src/agent/agent.blood:3522` (step>0), `:3593`, `:3625`. `apply_token_budget` clones again (`src/context/context.blood:95`), and `estimate_wire_messages` clones the whole Vec internally (`src/context/context.blood:56-58`, `for m in messages.clone()`). Each truncation iteration re-estimates from scratch (`src/context/context.blood:102`) and rebuilds the Vec element-by-element with `get_cloned` (`src/context/context.blood:138-160`). But `estimate_tokens` is `(len+3)/4` (`src/context/context.blood:30-35`), O(1) arithmetic: the arithmetic is not the cost, the deep clones are. | Later; cheapest subset first (drop redundant clones) | Removes O(history bytes) of cloning per step/iteration: est. 0.1-3ms per long multi-step turn. <0.1% of a live turn; visible in mock loop at scale |

### Hidden risks the doc underplays

Top 1 (cache): the doc proposes keying by cwd, but hooks, MCP and
sandbox loads ignore cwd entirely (`let _ignored = cwd.clone()` in all
three, e.g. `src/settings/settings.blood:1146`); only the compression
load is cwd-dependent (project layer). Cache user-layer once per
process (mtime-checked), compression per cwd. Mid-session settings
edit: today the new hooks/servers/sandbox_cmd apply next turn;
an unconditional forever-cache silently breaks that, so mtime
invalidation is not optional. An mtime stat per turn is roughly the
cost `read_layer` already pays when the file is absent, so the win
exists only when the file is present and non-trivial. `session/
set_config_option` is safe: the handler only rewrites the `model`
field of the session record (`src/app/acp.blood:969-998`), it never
touches settings, hooks or policy. `DSH_BLOOD_PRESET` is process env,
immutable mid-process, so caching compression mode per cwd cannot go
stale from env. Gateway caveat: the gateway discards the returned
policy (`src/gateway/gateway.blood:906`, `let (r, _pol)`), so a
policy-threaded cache only persists in ACP mode; gateway would need
the cache on its server struct.

Top 2 (sandbox): same staleness point. Env override wins before any
file read and env is immutable, so a per-turn resolved template is
safe except for mid-session settings-file edits (same mtime answer).

Top 3 (suffix derivation): semantics check out with one trap. The
loop derives a candidate per `tool/result` line and overwrites
`derived_plan`/`derived_goal` (`src/agent/agent.blood:3385-3415`), so
final state is last-deriving-result-wins; suffix-only is equivalent
when the suffix contains that last result. The trap: current code
resets `plan_state` to the empty default when no result in the whole
file derives. A suffix version must keep the threaded in-memory state
when the suffix derives nothing, and must fall back to a full scan
when it has no threaded state (new process, resume). Without that
fallback, resume in a new process loses plan/goal silently. Goal is
already partial by design (rounds bump is never logged,
`src/agent/agent.blood:3406-3414` comment); suffix derivation
preserves that limitation identically, neither fixes nor worsens it.
External edits to the session file are missed, acceptable for an
append-only writer.

Top 4 (MCP reuse): thread-safety is not the real risk today. ACP
prompt handling is synchronous in the main loop (`run_prompt`,
`src/app/acp.blood:741,1005`); the reader thread only queues lines.
No concurrent prompts exist in-process. The real risks are keying and
lifecycle: sessions carry different cwds, so a registry on
`acp.Server` must key by (cwd, settings identity, env) or spawn
servers in the wrong directory; a server that dies mid-session needs
respawn-on-error, which today's per-turn discovery gets for free;
`close_all` must move to shutdown/EOF handling in both ACP and
gateway paths or processes leak. Settings edit revalidation needs
mtime/content check, same as Top 1.

Top 5 (incremental estimate): drift is avoidable exactly, not
approximately. The estimate is a sum of per-field `(len+3)/4` terms
plus 4/message. An incremental version that maintains per-message
estimates and adjusts by delta is bit-exact. Drift appears only if
the implementer sums raw byte lengths and divides once at the end;
the spec for the change must forbid that. Note the estimate only
gates truncation/compaction thresholds, so even a small drift would
be harmless, but exactness is free here.

## CUT list verification

| # | Item | Verified | Verdict |
|---|---|---|---|
| 1 | Dead pub definitions (7 symbols) | Grep over `src/`: `run_once_with_policy_max_turns` (`src/agent/agent.blood:3743`), `app.DEFAULT_MODEL`/`app.DEFAULT_BASE_URL` (`src/app/main.blood:21-22`; `settings.DEFAULT_MODEL` is a different, used const), `acp.ERR_INVALID_REQUEST` (`src/app/acp.blood:75`), `context.TOKEN_BUDGET_FALLBACK` (`src/context/compaction.blood:24`), `tools.BASH_STREAM_CAP_BYTES` (`src/tools/bash.blood:49`), `session_query.root_resolved` (`src/tools/session_query.blood:66`), `session.fold_text` (`src/session/projection.blood:392`) each appear only at their definition. Binary saving could not be measured here: the shipped binary is stripped (0 symbols via `nm`) and this sandbox has no clang, so an A/B build is impossible (`blood build` fails at link: "could not start clang"). The doc's "~0 binary (dead code is likely stripped)" is an unverified assumption, stated as likely, which is honest. Package entry is `app.main` only (`package.blood:5`), so nothing external can reference them. | Cut for hygiene, not size. Bonus: deleting them shrinks the `unwired_export` allowlist added today in `blood-lint.json` |
| 2 | pwsh on non-Windows (dynamic spec omission) | See dedicated section below. Code refs verified: unconditional specs at `src/tools/tools.blood:904-905`, hardcoded pwsh in `SYSTEM_PROMPT` (`src/agent/agent.blood:2904`), named error via `resolve_binary` (`src/tools/pwsh.blood:70-82`). | Later, bundled with test/prompt fixes. Corrected saving: 0 binary, ~1-2KB of spec JSON per provider request, 0 CPU |
| 3 | Catalog rows / `context` column | Directionally verified: `models_for_flavor` has no prod callers (tests only, `src/ai/catalog.blood:141,205-221`); `cfg_for` calls `flavor_for_model` once per turn (`src/agent/agent.blood:3473`), CTO measure 56-70us. That is 0.05% of the mock turn and ~0.002% of a live turn. | Reject as a project; opportunistic single-pass scan only. Doc verdict stands |
| 4 | Gateway static serving | Not independently re-derived beyond spot checks; doc's keep-by-default reasoning (single-binary story) is sound. | Keep, agree |
| 5 | Whole subsystems | Agree. Largest is ~6% line-share proxy; none dominates. | Keep all, agree |
| 6 | Legacy direct-stdin path | Defer verdict stands; approval-consult path is load-bearing for print/gateway/tests. | Defer, agree |
| 7 | Docs/benchmarks in tarballs | Verified binary saving is exactly 0 (neither is in `package.blood` src). | Exclude from release artifacts, agree |
| 8 | Duplicate binary at repo root | Verified on disk: `app` 2,812,160 bytes next to `out/dsh-blood` 2,843,136 bytes (different builds, both ~2.8MB). | Publish one. Zero-risk artifact fix |

### pwsh dynamic omission: judged

The premise "CI has Windows runners where pwsh exists" is false for
this repo. The CI matrix is `[ubuntu-latest, macos-latest]`
(`.github/workflows/ci.yml:14-17`); there is no Windows runner, and
pwsh is absent on both current runners (diagnostics step prints
`pwsh: absent`, `ci.yml:49-50`). The pwsh-present branch is therefore
exercised nowhere in CI today; real-session tests gate on
`pwsh.available()` (`src/tools/pwsh.blood:38-44` header).

What dynamic omission would actually break:

- `src/tools/todo.blood:465`: a test enumerates `tools.specs()` and
  asserts the exact name string including `pwsh,pwsh_persistent`.
  On a pwsh-absent machine (all of current CI) dynamic omission makes
  this test fail. It must become conditional on `pwsh.available()`.
- `SYSTEM_PROMPT` (`src/agent/agent.blood:2904`) hardcodes the tool
  list; omitting specs without gating the prompt leaves the model
  told about tools it cannot call. Harmless (dispatch still answers
  the named error) but sloppy.
- Nothing else loads pwsh by spec presence: plan/read-only gating is
  by tool name at dispatch (`src/agent/agent.blood:2336,2362`), so
  `plan.allows`-style checks are unaffected by spec omission, and a
  hallucinated `pwsh` call still resolves to the named error.

Net: correct idea, small gain (two spec JSONs not sent per request),
0 binary saving (code stays compiled for Windows), one test and the
prompt string to fix. Worth doing eventually, not a headline win.

### Honorable mentions check

- Catalog single-pass (~60us/turn): real but negligible at any real
  scale. Opportunistic only.
- Gateway `index.html` caching: uncontroversial, sub-ms. Fine anytime.
- Persistent LSP: same conditional profile as MCP (zero when no
  server binary present). Later.
- `blood test --slowest 20`: agree, measure first. Note this sandbox
  lacks clang, so per-test timings still need a clang machine.

## CTO shortlist

Implement these three, in this order:

1. **Suffix derivation (Top 3), corrected scope.** The only item with
   unbounded growth. First step: thread `(derived_plan, derived_goal,
   end_offset)` out of `run_once_impl` and accept an optional start
   offset seeded from `existing_replay_cursor`; when no offset/state
   is supplied, keep today's byte-0 scan. Add an equality test: full
   scan vs suffix scan on a fixture session with deriving and
   non-deriving results. Larger follow-up (suffix read instead of
   whole-file read) only if profiling shows the read dominates.
2. **Settings loaded-flags + mtime cache (Top 1, narrow).** First
   step: add `hooks_loaded` beside `ext_hooks` in `ApprovalPolicy`
   (today's `len() == 0` test is the bug-shaped part), and cache the
   parsed user layer keyed by path+mtime, shared by hooks/MCP/
   sandbox reads. Refresh-on-mtime-change preserves today's
   mid-session-edit behavior. Do not cache instructions/skills in
   the same change; that is a separate staleness decision.
3. **Clone diet in the step loop (Top 5, cheap subset).** First step:
   drop caller-side `messages.clone()` where the callee already
   clones (`src/agent/agent.blood:3593` into `apply_token_budget`,
   and the internal clone in `estimate_wire_messages`,
   `src/context/context.blood:56-58`), then re-measure the 200-turn
   mock loop. Full incremental estimate only if clones still show.

Cuts worth doing now:

1. **Dead pub definitions (CUT 1).** Seven symbols, grep-verified
   unreferenced, entry is `app.main` only. Zero behavior change;
   also lets `blood-lint.json` drop `unwired_export` eventually.
   Claim hygiene value, not bytes.
2. **Publish one binary (CUT 8).** `app` and `out/dsh-blood` both
   ship ~2.8MB. Pick `out/dsh-blood`, stop committing the root copy.

Everything else: defer with the doc's own reasoning, which held up
well. The doc's main errors were scope overclaims on Top 3
("O(new bytes)" without a suffix read) and Top 5 (the cost is clones,
not estimate arithmetic), plus the missing mtime/cwd-keying caveats
on Top 1 that would have turned a cache into a staleness bug.
