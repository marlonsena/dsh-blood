# GAP-MOTOR: motor parity inventory, upstream DSH vs Blood

Date: 2026-12-26. Upstream: `/home/marlon/deepseek-harness/packages`.
Blood: `/home/marlon/dsh-blood/src` (8,337 LOC total today: wire, `ai/provider-deepseek`, tools `read/write/edit/bash`, session v4 zstd, agent loop, app ACP+print).

Method: upstream production LOC counted with `wc` over `packages/<group>/<pkg>/src`, test files excluded. Blood status read from `src/**/*.blood`. Estimates are Blood LOC for a v1 of each subsystem (production code; tests counted separately in section 3), assuming Blood keeps its current shape: no Cordis plugin framework, no typert schema compiler, no npm pi-ai library, no client UI. That shape is why Blood estimates run at roughly 0.35 to 0.55 of upstream TS for logic-heavy parts, and higher where Blood must reimplement a wire protocol upstream gets from a library.

Scope note: client UI (83k LOC), API gateway/session-controller (14.6k), extensions runners (18k), experimental webworker/inspector (36k), e2b (2.6k), storage/sqlite (2.5k), typert (8.6k) are out of "motor" scope unless a row below says otherwise. Motor parity here means: everything the agent loop can call, spawn, schedule, or be governed by, headless.

## 1. Summary table

| Subsystem | Upstream prod LOC | Blood status | Blood LOC est. (v1 prod) |
|---|---:|---|---:|
| context + compaction | 6,949 (context 4,095 + compaction 2,854) | partial (static prompt) | 1,200-2,200 |
| goal + plan + todo | 3,548 (goal 2,596 + plan 569 + todo 383) | missing | 900-1,500 |
| hooks | 1,751 | missing (internal approval hook only) | 900-1,400 |
| skill | 2,400 | missing | 800-1,300 |
| terminal | 2,475 | missing | 900-1,600 |
| lsp | 2,397 | missing | 1,000-1,700 |
| web | 3,211 | missing | 900-1,500 |
| subagent | 10,897 | missing (ACP server exists, ACP client does not) | 1,800-3,000 |
| workflow + jobs + schedule/webhook | 7,829 | missing | 1,800-3,000 |
| credentials | 1,966 | partial (env var only) | 500-900 |
| interaction | 2,113 | partial (ACP permission only) | 900-1,500 |
| settings + preset | 4,087 (settings 1,528 + preset 2,559) | missing (env knobs only) | 900-1,500 |
| guard | 314 | partial (timeouts only) | 150-350 |
| llm beyond DeepSeek | 13,016 total; pi-ai adapter alone 3,908 | missing (DeepSeek only) | 1,400-2,300 |
| fs policy / shell pwsh / subprocess | 12,933 (fs 5,710 + shell 4,011 + subprocess 3,212), Blood already covers part | partial | 1,800-3,000 (incremental) |
| session titles/projections/telemetry | about 3,700 non-persistence, inside session group 13,314 | partial (writer/reader only) | 700-1,200 |
| **Total** | | | **16,550-27,950 prod** |

## 2. Per subsystem

Status vocabulary: done = parity behavior present. partial = a usable subset present. missing = no Blood code.

### 2.1 context + compaction

Upstream: context group = `agent-instructions` 1,824 (AGENTS.md/CLAUDE.md discovery, digest, render into system prompt), `file-reference` 113 + `file-reference-local` 526 (@file injection grammar and local resolution), `session-reference` 834, `time-context` 533 (request-zone timestamp header), `tmux-context` 265. Compaction group = `compaction` core 842 (checkpoint types, tool-pairing repair), `compaction-basic` 1,601 (region selection, summarizer call, config thresholds), `compaction-tool-result-pruner` 305, `command-compact` 106. Token budgeting lives across `agent/request` waterfall plugins and `token-meter` (in llm group, 1,478).

Blood: partial, weakest form. One static `SYSTEM_PROMPT` constant at `src/agent/agent.blood:713`, sent as `system/message` at `:1045`. No instruction-file discovery, no date/time block, no token counting, no budget check before a request, no compaction event, no pruning. Long sessions hit the 1M window blind and fail at the provider.

Missing behavior: project instructions files merged into system prompt (model-visible, therefore must be logged as `system/message` content or a context event; upstream logs them); periodic time header; request-time token estimate with a compaction trigger; basic compaction (pick old region, summarize with purpose=compaction call, write checkpoint event, repair tool pairs across the cut); old tool-result pruning.

Dependency order: needs settings (thresholds), token counting in the wire/provider layer, and the session event vocabulary. Land token counting first, then instructions+time, then compaction.

### 2.2 goal, plan, todo

Upstream: `goal` 1,338 (domain, fold over events, runtime, client projection), `goal-round-driver` 567 (auto-injects continuation rounds until goal criteria met), `tool-goal` 495 (set/complete tools, wrapup check), `command-goal` 196. `plan-mode` 569 (read-only tool gating plus plan prompt composition). `tool-todo` 383 (`todo_write` tool + `todo/write` event + render).

Blood: missing, all three. Tool catalog is exactly 4 specs in `tools.specs()` (`src/tools/tools.blood:298-321`): read, write, edit, bash. No todo event, no plan gate, no goal state in the session log.

Missing behavior: `todo_write` updates visible to user and model each step (cheap, high value); plan mode blocks mutating tools and substitutes a planning prompt; goal mode loops rounds with a driver prompt until the model marks the goal done, with a wrapup tool the driver can refuse.

Dependency order: todo needs only a new tool + event type. Plan needs the settings/preset layer to be switchable per session. Goal needs plan-adjacent prompt composition and the round driver in the loop; do it after todo and plan.

### 2.3 hooks (assess: motor scope or defer)

Upstream: `hook-protocol` 854 (event vocabulary, matcher groups, merge, codec, detached runner, subprocess runner), `hooks-claude-code` 483, `hooks-codex` 414. Bridges translate Claude Code / Codex hook JSON (`PreToolUse`, `PostToolUse`, `SessionStart`, `Stop`, `UserPromptSubmit`: allow/deny, additionalContext, exit codes) into the harness extension points.

Blood: missing as a subsystem. The only hook-shaped code is the internal approval consult (`consult_approval`, `src/agent/agent.blood:533`) and per-tool timeout clamps.

Assessment: deferrable, with one exception. Hooks are an external compatibility surface: their whole point is running third-party commands that upstream users already have in `.claude/settings.json` or Codex config. Nothing in loop correctness needs them; Blood has no plugin loader for them to attach to yet, and the bridge wire shapes (Claude vs Codex field differences) are pure translation cost. Exception: an internal PreToolUse/PostToolUse seam in Blood's own dispatch is worth building early (it is where guard, permission presets, and future hooks plug in), but the subprocess runner and the two external bridges can wait until a user actually migrates settings. Recommendation: internal seam in phase 0, full bridges last or never for v1.

### 2.4 skill

Upstream: `skill` 869 (registry, catalog types), `skill-filesystem` 1,041 (scan skill dirs, parse SKILL.md frontmatter, local+project precedence), `tool-skill` 430 (`skill` load tool the model calls), `skill-badge` 60.

Blood: missing. No skill discovery, no `skill` tool, no catalog. Skills only exist today if pasted into the prompt by hand.

Missing behavior: scan configured skill roots at session start, list name+description in system prompt, load full SKILL.md body on demand via tool, project-over-global precedence, logged load event.

Dependency order: needs preset/settings for root list, and context (instructions) composition. No loop surgery.

### 2.5 terminal

Upstream: `terminal` 653 (session types, capability), `terminal-bash` 1,244 (persistent PTY bash session: spawn, resize, sanitize output, read/write/send, kill), `tool-terminal` 578 (`terminal_*` tools).

Blood: missing. `bash` is one-shot foreground (`src/tools/bash.blood`, `bash_core` at `:218`): spawn, capture, timeout kill. No PTY, no persistent shell state, no interactive input, no background job ids (upstream bash also has a background branch).

Missing behavior: long-lived shell per session (REPLs, dev servers, watch processes), send input to a running process, read incremental output, resize. This is the tool interactive debugging depends on.

Risk note: PTY allocation is the one place Blood stdlib coverage is unknown. If `std.sys` has no PTY spawn, this row needs FFI or a `script`-based fallback, and the estimate moves up 30-50%.

Dependency order: needs subprocess capability edges (section 2.15) first.

### 2.6 lsp

Upstream: `lsp` 309 (capability types), `lsp-stdio` 1,634 (server lifecycle, Content-Length framing, JSON-RPC, request translation, abort), `tool-lsp` 454 (diagnostics, hover, definition, references tools).

Blood: missing. No language server spawning, no `lsp` tool. The model greps text instead of asking the compiler.

Missing behavior: start configured servers per workspace, `textDocument/didOpen` sync on read/write, diagnostics after edits, go-to-definition/references/hover tools. Framing and lifecycle are the bulk; the tools are thin once stdio JSON-RPC works.

Dependency order: needs subprocess edges. Independent of everything else.

### 2.7 web

Upstream: `web` 332 (provider capability), `web-search-deepseek` 559, `web-search-exa` 270, `web-search-perplexity` 264, `web-fetch-http` 784 (fetch, HTML to markdown, network policy), `tool-web` 1,002 (`web_search`, `web_fetch` tools, trust marking of fetched content).

Blood: missing. No HTTP client usage except the DeepSeek transport itself (`src/ai/provider-deepseek/transport.blood`, curl-based). The agent cannot see the outside world except through `bash` curl.

Missing behavior: `web_search` tool (v1: one provider, DeepSeek search is the natural first since the key already exists), `web_fetch` tool with HTML stripping, size caps, and untrusted-content marking in the render, SSRF/private-range refusal in the fetch policy.

Dependency order: needs credentials for provider keys (Exa/Perplexity). Fetch alone can land earlier.

### 2.8 subagent

Upstream: `subagent` core 5,233 (lifecycle, fork, background runs, result delivery into parent inbox, lineage events), drivers: in-process 378 + fork-in-process 95 + spawn-in-process 70, `subagent-acp` 813 (spawn ACP child, drive one prompt), `subagent-dsh-sdk` 559, `subagent-claude-code` 913, `subagent-codex` 1,287, `tool-subagent` 1,239 + `tool-subagent-control` 310 (`subagent` spawn tool, cancel/list tools).

Blood: missing as a driver. Blood is an ACP *server* (`src/app/acp.blood`, 1,592 LOC) but has no ACP *client*, no in-process spawn, no `subagent` tool. A Blood session cannot delegate anything.

Missing behavior, in driver order of value: (1) in-process driver: run a child Blood loop in-process with its own session log, return final text to parent inbox. (2) ACP client driver: spawn any ACP agent (including official DSH and Blood itself), `initialize`/`session/new`/`session/prompt`, fold `agent_message_chunk`, auto-answer permissions by policy, cancel+dispose. Blood already speaks the server side, so the client is the cheaper half. (3) `tool-subagent` surface: sync spawn, background spawn, cancel, result delivery as a surface event so it is logged. Claude Code and Codex subprocess drivers are long-tail parity: each is one spawn+protocol translator, worth doing only after the tool surface exists.

Dependency order: needs interaction (inbox/ask-user), session lineage (`parentSession`, `delegationDepth` already in Blood header writer), jobs if background runs reuse them. Do in-process first, it forces the right loop seams.

### 2.9 workflow + jobs + schedule/webhook

Upstream: workflow = `workflow` 519 (script types/runtime contract), `tool-workflow` 565, `tool-ralph` 477 (loop-until-dry driver), `workflow-worker-thread` 1,961 (runs workflow scripts in a worker thread with a restricted `agent()`/`parallel()` API). Jobs = `jobs` 424 (job records, states), `jobs-local` 534 (file-backed store), `tool-jobs` 401 (background job tools; also backs `bash run_in_background`). Schedule 2,134 (cron domain, persistence, runtime timer, tools: create/list/pause recurring prompts). Webhook 531 + `webhook-github` 283 (ingress endpoint, event routing into sessions).

Blood: missing, all four. `bash` has no background mode, no job ids. No cron, no webhook listener, no workflow execution.

Missing behavior: background bash jobs with poll/kill tools (upstream bash parity needs this too); scheduled prompt firing across restarts; webhook-triggered sessions; workflow scripts that fan out subagents from code. Workflow worker parity is the expensive part upstream because it embeds a JS realm; in Blood the v1 equivalent is running workflow scripts as subprocesses (bash/node) with the same tool contract, which is a behavior match, not a sandbox match.

Dependency order: jobs first (subagent background runs and bash background both want it), then schedule (needs jobs+persistence), then webhook (needs a listener decision: Blood today has no server socket surface except ACP stdio), workflow last.

### 2.10 credentials

Upstream: `credentials` 458 (records, scopes, store contract), `credentials-local` 935 (JSON-file record store), `authorization` 573 (capability that gates which secrets a subprocess/tool may receive, env scrubbing policies).

Blood: partial, env-only. `DEEPSEEK_API_KEY` read from process env in print mode (`src/app/main.blood:111-118`), never argv, `doctor` reports set/not-set. Bash child env is already scrubbed of injection-prone names (`scrubbed_child_env`, `src/tools/bash.blood:123`), which is a slice of the authorization idea. No `.env` file loading, no stored records, no per-provider keys (blocks Exa/Perplexity search, blocks any non-DeepSeek provider), no OAuth/login flows (pi-ai login upstream).

Missing behavior: `.env` loading for the harness process (workspace `.dsh/.env` or root), per-provider key resolution by name, a small records file for keys the user pastes once, authorization policy deciding which env names reach bash/subprocess children.

Dependency order: early. Web search providers, multi-provider llm, and subagent env inheritance all consume it.

### 2.11 interaction (beyond ACP permission)

Upstream: `user-approval` 503 (approval capability: pending approvals, allow-once/always/deny, presets), `permission-presets` 525 (named policies: strict, standard, permissive tool matrices), `tool-ask-user` 101, `user-questions` 245 (structured questions to the human mid-turn), `commands` 739 (slash command registry/dispatch).

Blood: partial. ACP-mode permission exists and is solid: `ApprovalPolicy` + `consult_approval` with client round-trip, timeout, cancel handling (`src/agent/agent.blood:255-630`), and ACP server permission wiring in `src/app/acp.blood`. Print mode is allow-all by named constant (`PRINT_POLICY_MODE`, `src/app/main.blood:16`). Missing: any non-ACP channel (print mode cannot ask), presets, ask-user tool, structured questions, slash commands, allow-always persistence.

Missing behavior: `ask_user` tool that works in print mode too (stdin prompt), permission presets (per-tool allow/ask/deny matrices), approval memory across calls in a session, a `commands` registry so `/compact`, `/goal` etc. have somewhere to live.

Dependency order: phase 0/1. Subagent, goal driver, and plan mode all need a general "ask the surface" capability; today only the ACP permission path exists.

### 2.12 settings + preset

Upstream: `settings` 1,157 (layered settings: defaults, file, per-session overrides, typed keys), `settings-file` 371 (JSON file IO, atomic write), `agent-presets` 2,495 (named presets bundling system prompt, tools, model, effort, plugin list; persona 64).

Blood: missing. Configuration is env vars with hardcoded fallbacks: `DSH_BLOOD_MODEL`, `DEEPSEEK_BASE_URL`, `DSH_BLOOD_SESSION_COMPRESSION`, permission timeout env (`src/app/main.blood:33-62`, `src/agent/agent.blood:550`). No settings file, no presets, model is chosen by env or ACP `setConfigOption` only.

Missing behavior: a settings file (project + user layers) read at startup, per-session overrides via ACP, named presets switching model+effort+prompt+tool set together. This is the composition root every other subsystem reads thresholds and roots from.

Dependency order: first. Almost every row below reads config from here instead of env.

### 2.13 guard

Upstream: `repeat-tool-reminder` 233 (detects repeated identical tool calls, injects a reminder block), `timeout-policy` 81 (per-tool timeout defaults/caps as policy).

Blood: partial. Timeout handling exists inside tools (bash clamp `src/tools/bash.blood:46`, permission deadline `src/agent/agent.blood:269-312`, provider idle timeout in transport). No repeat-call detection, no loop-hygiene injection, no per-tool policy table.

Missing behavior: identical-call repeat detection with a model-visible reminder (must be a logged event), unified per-tool timeout policy. Small, cheap, do early; it prevents the most common degenerate loop.

### 2.14 llm beyond DeepSeek (multi-provider surface)

Upstream: `llm` core 3,525 (adapter contract, message/content types, assembler, retry policy 195, token types), `llm-deepseek` 3,168 (Blood's current provider equivalent), `llm-retry` 528, `token-meter` 1,478, `llm-pi-ai` 3,908 (adapter 448, catalog 908, config 487, context/replay 555, stream 232, auth 231, discovery 362, login 161).

The pi-ai surface Blood would face: pi-ai ships 46 provider modules in the installed bundle (`all, amazon-bedrock, ant-ling, anthropic, azure-openai-responses, baseten, cerebras, cloudflare-*, deepseek, faux, fireworks, github-copilot, google, google-vertex, groq, huggingface, kimi-coding, minimax(+cn), mistral, moonshotai(+cn), nvidia, openai, openai-codex, opencode(+go), openrouter(+images), qwen-token-plan-*, radius, together, vercel-ai-gateway, xai, xiaomi-*, zai, zai-coding-cn`) over **9 core wire shapes**: `openai-completions`, `openai-responses`, `azure-openai-responses`, `openai-codex-responses`, `anthropic-messages`, `google-generative-ai`, `google-vertex`, `bedrock-converse-stream`, `mistral-conversations` (plus `cloudflare` gateway binding and `pi-messages` for pi's own server). Upstream's catalog.ts carries compat gates for the 3 shared compat families (completions, responses, anthropic): fields like `supportsStore`, `maxTokensField`, `cacheControlFormat`, thinking formats. One generic OpenAI-completions adapter with baseURL+key covers roughly 30 of the 46 providers; Responses, Anthropic, and Google are the other three must-have shapes.

Blood: missing. DeepSeek wire only (`src/ai/provider-deepseek/{request,transport,retry}.blood`, 1,669 LOC), hardcoded base URL default and model default in `src/app/main.blood:7-8`. No provider abstraction: `agent.run_once` takes `(api_key, base_url, model)` strings.

Missing behavior: provider/model resolution from settings, request serialization per wire shape (message/tool/thinking mapping differs per shape), SSE parsing per shape (Anthropic and Google event grammars differ from OpenAI chunk deltas), usage mapping per shape, replay degradation rules (reasoning passback does not exist on most shapes), catalog of models with context windows/efforts per provider.

Estimate assumes v1 = OpenAI-completions generic + Anthropic + Google + Responses shapes, catalog as settings data, no OAuth login flows, no Bedrock signing. Full 46-provider parity (Bedrock SigV4, Vertex ADC, Copilot/Codex OAuth, gateway bindings) is 3,200-4,800 and mostly catalog/compat-gate data, not new shapes.

Dependency order: after credentials (key resolution) and settings (provider config). Token-meter work in 2.1 shares the usage types.

### 2.15 fs policy / shell providers / subprocess capability edges

Upstream: fs = `fs` 516 (capability types), `fs-local` 1,184 (rooted local backend), `fs-observation-policy` 159, `fs-sandbox` 223, `tool-fs` 1,547 (read/write/edit upstream versions), `tool-fs-search` 1,550 (grep/glob tools), `tool-str-replace-editor` 531. Shell = `shell` 328, `shell-env` 200, `bash-local` 335, `bash-sandbox` 298, `tool-bash` 523, `tool-bash-persistent` 472, `pwsh-local` 444, `pwsh-sandbox` 309, `tool-pwsh` 588, `tool-pwsh-persistent` 514. Subprocess = `subprocess` 418 (capability), `subprocess-local` 1,966 (spawn, env scrub, kill trees, stdio), `win32-process` 828.

Blood: partial, Linux/bash only. `read/write/edit` rooted at workspace with escape refusal (`src/tools/tools.blood:31-321`), foreground `bash` with env scrub, timeout, head/tail truncation (`src/tools/bash.blood`). No grep/glob search tools (the model must shell out to `rg` via bash today), no persistent bash tool, no pwsh anything, no sandbox confinement modes, no spill-to-file for oversized output (truncation tail is kept inline only), subprocess work goes through the bash tool's own spawn path rather than a shared capability (LSP, terminal, subagent drivers will each need spawn; today there is no shared seam).

Missing behavior: `grep`/`glob` tools (highest daily value of this row), `pwsh` + `pwsh_persistent` tools (Windows parity; `pwsh-local` 444 + tool 588 upstream is a bash-clone with PowerShell quoting/env differences), persistent bash tool variant, spill files for truncated output, fs policy modes (rooted-only today; upstream adds read-only/sandbox variants), shared subprocess capability with process-tree kill and credential-scrubbed env for non-bash drivers.

Note on `sandbox_permissions`/`justification` schema fields: upstream tools advertise them only when a confining backend is composed. Blood omits them (per SPEC-motor phase 1 decision); adding sandbox composition later changes tool schemas, so it is a settings-gated feature, not a schema edit.

Dependency order: grep/glob early (pure fs, no deps). Shared subprocess seam before terminal/lsp/subagent drivers. pwsh last (Windows-only users, but it is a clone of bash once the seam exists).

### 2.16 session titles/projections/telemetry (assess: motor or defer)

Upstream non-persistence parts of the session group: `session-title` 1,091 + `session-title-llm` 296 (+ first/all-prompts variants 76), `session-projection` 735 (fold log into derived history), `session-projection-cache` 550, `session-telemetry` 472 + `session-telemetry-otel` 301, `session-stats` 318, `session-turn-outline` 225, `session-checkpoint-policy` 83.

Blood: partial. The persistence writer/reader exists (`src/session/session.blood`, 1,022 LOC: v2 header, zstd frames, lock, torn-tail). Nothing downstream of the log: no titles, no projection cache, no stats, no telemetry, no turn outline. ACP `session/list` in Blood reads headers minimally.

Assessment: split verdict. **Projections are motor**: compaction (2.1), goal fold, skill load state, and todo state all derive model-visible context by folding the log; Blood needs at least an internal fold per subsystem as those land, and a shared projection helper avoids five incompatible folds. **Titles, telemetry/OTel, stats, outline are deferrable**: they are display and observability surfaces. Title generation is one extra cheap LLM call per session and belongs with the llm purpose plumbing from 2.14; telemetry needs an exporter decision Blood has not made (no server, no OTLP endpoint config). Defer titles+telemetry to a late phase; build the fold helper early inside 2.1/2.2 work. Estimate here covers fold helper + title (LLM, first-prompt variant) + stats/outline; full OTel parity adds ~400 on top.

## 3. Phased order

Phases are dependency-ordered. Each phase ends in a runnable Blood with new tools visible to the model.

**Phase 0, seams (no new user-visible features):** settings+preset skeleton (2.12), credentials v1 (.env + named keys) (2.10), interaction capability generalized beyond ACP (ask_user channel interface) (2.11), internal hook seam in dispatch (2.3 exception), guard timeout policy + repeat detection (2.13), shared subprocess capability (2.15 seam), grep/glob tools (2.15). Rationale: every later row reads config, keys, spawn, or ask-user. Building them later means retrofitting five subsystems.

**Phase 1, session intelligence:** context v1 (instructions files, time header, token counting) (2.1), todo (2.2), plan mode (2.2), projection fold helper (2.16 motor part). Rationale: these change what the model sees every turn and harden long sessions before delegation multiplies session count.

**Phase 2, reach:** compaction basic + tool-result pruner (2.1), web fetch+search (2.7), skill loader (2.4), fs spill + persistent bash variant (2.15 remainder). Rationale: compaction needs token counting from phase 1; web needs credentials from phase 0; skill needs settings roots.

**Phase 3, delegation:** subagent in-process driver + tool surface, ACP client driver (2.8), jobs with background bash/subagent runs (2.9 first slice). Rationale: in-process driver forces loop reentrancy seams; background runs need jobs; ACP client reuses the ACP server Blood already has.

**Phase 4, platform:** terminal PTY (2.5), lsp (2.6), goal mode (2.2), llm multi-provider v1 (2.14), schedule (2.9), titles (2.16 display part). Rationale: terminal/lsp are independent but spawn-heavy and land safer once the subprocess seam is proven by subagent drivers; llm providers ride on credentials+settings; schedule needs jobs+persistence.

**Phase 5, parity tail (deferrable):** workflow scripts + ralph (2.9), webhook ingress (2.9; needs a listener), hooks bridges Claude/Codex subprocess runner (2.3), pwsh tools (2.15 Windows slice), remaining subagent drivers Claude Code/Codex/DSH-SDK (2.8), full pi-ai catalog parity (2.14), telemetry/OTel (2.16). Rationale: each is compat surface for external ecosystems or Windows, valuable but none gates the core loop.

## 4. Totals

| | LOC |
|---|---:|
| Blood production (sum of section 1 ranges) | 16,550-27,950 |
| Tests (Blood inline-test ratio today is high; budget 30-45% of prod) | 5,000-12,500 |
| **Full motor parity, prod+tests** | **about 22,000-39,000** |

Context: Blood today is 8,337 LOC including its current tests. Full motor parity is roughly a 3x to 5x growth of the codebase. For calibration, the upstream motor rows above total about 58k production TS LOC excluding client/gateway/core-loop-framework/typert; Blood reaching parity in 22-39k (prod+tests) reflects no plugin framework, no schema compiler, and no UI, paid for by reimplementing wire shapes upstream borrows from pi-ai and Cordis conventions.

Exclusions inside the ranges: Windows sandbox ACLs (upstream `sandbox-windows-acl` 1,806), e2b remote execution, attachment/image upload pipeline, MCP client (1,149; a motor-adjacent row the lead can scope separately), session-query/export tooling, and any GUI. pwsh estimate covers tools+local provider, not Windows sandbox composition.

## 5. Top 5 risks

1. **PTY and process-tree primitives.** Terminal (2.5), persistent bash, LSP, and every subagent driver depend on spawn semantics Blood stdlib may not fully offer (PTY allocation, process groups, kill trees, async stdin). If FFI is needed, phases 3-4 estimates grow and phase 0's subprocess seam becomes the critical path. Mitigation: spike the seam in phase 0 with terminal-shaped tests.
2. **Workflow execution model.** Upstream parity means running untrusted model-written scripts with a restricted `agent()` API in a worker realm. Blood has no JS realm. Subprocess-based scripts match behavior but not isolation; anyone needing sandbox guarantees hits a design decision, not just LOC. Mitigation: scope workflow as subprocess with the same tool contract, document the isolation gap.
3. **Multi-provider wire long tail.** The 3-shape v1 covers most providers, but replay degradation (reasoning/tool-call reconstruction differs per shape), compat-gate fields, and per-provider SSE quirks are where interop bugs breed (see SPEC-motor section 1 for how strict DeepSeek already is). Catalog parity (Bedrock signing, Vertex auth, OAuth logins) is unbounded data entry. Mitigation: fixtures per shape from upstream tests, one shape per iteration.
4. **Model-visible-implies-logged creep.** Every new context source (instructions, skills, todos, goal rounds, compaction, subagent results, hook output, web trust marks) must land as a session event or the log stops reconstructing the request, breaking official-DSH readability (`docs/SESSION-COMPAT.md` contract). This is the most likely place to silently ship an incompatibility. Mitigation: fold helper and event vocabulary designed in phase 0/1 before features stack.
5. **Approval/interaction goes multi-channel.** Today permission is ACP-only and print is allow-all forever. Plan mode, presets, ask-user in print, subagent permission inheritance, and background jobs that outlive their approver all collide here. Getting the capability shape wrong in phase 0 means reworking every caller. Mitigation: design the capability around pending-request records (upstream `user-approval` shape), with ACP and stdin as two transports.
