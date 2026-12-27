# SPEC: DSH motor contracts for the Blood engine

Source checkout: `/home/marlon/deepseek-harness` (read only). Every claim below cites the file it was read from. Paths are relative to that checkout unless marked absolute. Priority order is the order of the sections: wire API first, session format last in the numbered list but first for file compatibility decisions (see Phase 1).

Golden rule from `AGENTS.md`: **model-visible implies logged**. Anything that reaches a model request must be reconstructable from the session log, and a new model-visible input requires a session event. A Blood engine that sends the model anything not in its log is not DSH-compatible, even if the wire bytes match.

## 1. DeepSeek provider (`packages/llm/llm-deepseek`)

### 1.1 Request

Endpoint: `POST {baseURL}/chat/completions`. Default base URL `https://api.deepseek.com` (`src/index.ts:200`, `PUBLIC_BASE_URL`); `$DEEPSEEK_BASE_URL` from a trusted layer overrides (`src/index.ts:128-129,201-202`). API key resolved per request from the env var named by `apiKeyEnv` (default `DEEPSEEK_API_KEY`); missing key fails the request with `MISSING_CREDENTIAL`, not at load (`src/index.ts:125-127,177-178`).

Headers (`src/adapter.ts:531-541`): `authorization: Bearer <key>`, `content-type: application/json`, `accept: text/event-stream`, attribution headers, `x-deepseek-harness-user-id`, optional `x-deepseek-harness-session-id`, optional `x-deepseek-harness-compact: 1` when purpose is compaction. One stable abort signal covers fetch and body reads; caller abort maps to `ABORTED`, per-read idle watchdog to `TIMEOUT` (`src/adapter.ts:347-352`).

Body fields (`src/types.ts:13-30`, assembled in `src/serialize.ts:342-392`):

| Field | Rule |
|---|---|
| `model` | Wire model id. The harness model name IS the wire name (`src/adapter.ts:347-348`). |
| `messages` | Wire messages below. |
| `stream: true` | Always. |
| `stream_options: {include_usage: true}` | Always. |
| `thinking: {type: enabled\|disabled}` | Top level, NOT inside extra_body. Omitted when unresolved. |
| `reasoning_effort: low\|high\|max` | Only when thinking enabled. Off/low/high/max resolve in `src/serialize.ts:83-99`; `off` disables thinking and never appears on the wire. Adapters reject unsupported efforts with `UNSUPPORTED_REASONING_EFFORT` (`src/serialize.ts:72-80`). Purpose `session-title` forces thinking disabled (`src/serialize.ts:84`). |
| `tools[]` | `{type:'function', function:{name, description, parameters}}` where `parameters` is a JSON Schema object. Omitted when empty. |
| `temperature`, `max_tokens`, `stop[]` | Only when set; optionals are omitted, never sent as null (`src/serialize.ts:366-369`). |

Wire messages (`src/types.ts:32-116`, `src/serialize.ts:246-275`):

| Role | Content rule |
|---|---|
| `system` | Single string (flattened text blocks). |
| `user` | String for text-only; ordered parts `{type:'text',text}` / `{type:'file',file_id}` / `{type:'image_url',image_url:{url}}` only when images are present. |
| `assistant` | `content` is the flattened text, `""` for tool-call-only turns, NEVER null when the turn had text or tool calls (some gateways reject null; a null reasoning-only turn bricks the session with a 400) (`src/serialize.ts:217-235`). `reasoning_content` present on every turn whose content carried reasoning; REQUIRED on tool-call turns in thinking mode (`src/types.ts:87-99`). `tool_calls: [{id, type:'function', function:{name, arguments}}]`, `arguments` the raw JSON string. |
| `tool` | One per tool result: `{role:'tool', tool_call_id, content}`. Empty tool output sends `(no output)`. Tool results in harness user messages expand to standalone tool messages after the user text. |

### 1.2 Response chunks

One SSE `data:` payload is one `chat.completion.chunk` (`src/types.ts:118-160`):

| Field | Rule |
|---|---|
| `choices[].delta.content` | Visible text. Null or empty on reasoning and tool-call chunks. |
| `choices[].delta.reasoning_content` | CoT. First chunk carries `""` and must NOT open a reasoning block. Absent in non-thinking mode. |
| `choices[].delta.tool_calls[]` | `{index, id?, type?, function?: {name?, arguments?}}`. Fragments sharing `index` concatenate. `id` and `name` arrive on the first delta; gateways repeat them as `''` or null on continuations, meaning "unchanged", never clear (`src/translate.ts`, `acceptIdentity`). |
| `choices[].finish_reason` | Non-null only on the terminal chunk. `stop` -> stop, `tool_calls` -> tool-calls, `length` -> max-tokens, anything else -> error with uppercased code (`src/translate.ts`, `mapFinishReason`). |
| `usage` | On the finish chunk and/or a trailing usage-only chunk. Keep the latest; defer reporting until `[DONE]` (`src/translate.ts`, `translate`). |
| `error` | Non-2xx body `{error:{message,type,code}}` (`src/types.ts:180-183`). |

Usage mapping (`src/translate.ts`, `mapUsage`): DeepSeek `prompt_tokens` INCLUDES cache hits, harness counts are disjoint, so `inputTokens = prompt_tokens - (prompt_tokens_details.cached_tokens ?? prompt_cache_hit_tokens ?? 0)`; `outputTokens = completion_tokens`; `cacheReadTokens` is that same precedence count, `prompt_tokens_details.cached_tokens ?? prompt_cache_hit_tokens` (`src/translate.ts:56`, verified: `cached_tokens` wins when both fields are present and disagree); `reasoningTokens` from `completion_tokens_details.reasoning_tokens`; `totalTokens` only when prompt and completion are safe non-negative integers and any wire `total_tokens` agrees with their sum.

Translation semantics (`src/translate.ts`): one stateful harness block per content, reasoning, or tool-call index. Empty initial reasoning opens nothing. `block-end`, `usage`, and `finish` are all deferred to `[DONE]` so no chunk follows finish. Malformed JSON payload aborts with `MALFORMED_RESPONSE`. A `stop` (or absent) finish with zero opened blocks becomes an `EMPTY_RESPONSE` error finish, not a successful empty message. Internal stream chunk types (`packages/llm/llm/src/types.ts:379-395`): `block-start`, `text-delta`, `reasoning-delta`, `tool-call-delta`, `block-end`, `usage`, `finish`. Tool arguments stay raw JSON strings end to end.

### 1.3 SSE parser (`src/sse.ts`, 40 lines, normative)

1. Framing is `eventsource-parser`: chunk reassembly, UTF-8 via `TextDecoderStream` (reads may split anywhere, including mid-UTF-8 sequence), CRLF and BOM handling, comment and non-data field skipping, multi-`data:` joining. Comments go only to an optional transport-activity callback; they never enter the payload stream.
2. `[DONE]` is yielded as the final value and the generator returns; the caller owns final flushing.
3. EOF before `[DONE]` throws `LlmError('SSE stream ended without [DONE]', 'STREAM_CLOSED')`. The model call cannot be trusted.
4. Spec-strict framing: an event dispatches only on its blank-line terminator, so an unterminated tail at EOF is truncation, not a flushable payload.

A Blood SSE reader must reproduce all four points. Streaming decode must be incremental over bytes, not line-buffered text, or a multi-byte UTF-8 sequence split across reads corrupts output.

### 1.4 Errors and retry

HTTP status mapping (`src/adapter.ts:332-345`, `httpErrorCode`): 401/403 -> `AUTH`, 413 -> `INVALID_REQUEST`, quota detail -> quota code, 429 -> `RATE_LIMIT`, 400 -> context-window code if the detail matches else `INVALID_REQUEST`, 5xx -> `SERVER`, else `HTTP_<status>`. Non-2xx keeps the raw body as cause, the provider message when parseable, `status`, plus `providerRetryAfterMs` from `retry-after` and the provider request id when present (`src/adapter.ts:659-693`). Fetch failure (not abort) -> `TRANSPORT`; no response body -> `EMPTY_RESPONSE`.

Retry policy (`packages/llm/llm/src/retry-policy.ts:14-24`, executed by `packages/llm/llm-retry/src/index.ts`): default normal mode, `maxRetries 5`, backoff `initialDelayMs 500`, `maxDelayMs 10000`, `jitterRatio 0.1` (symmetric jitter, delay capped at max). Retryable codes: `EMPTY_RESPONSE`, `RATE_LIMIT`, `SERVER`, `TIMEOUT`, `TRANSPORT`. A provider `retry-after` delay wins when positive and not above `maxDelayMs`; above the cap, normal mode gives up and always mode falls back to local backoff (`packages/llm/llm-retry/src/index.ts:223-240`). Parsing (`providerRetryAfterMs`, `src/adapter.ts:311-319`, verified): a delta-seconds value (`^\d+$`) becomes delay-seconds in ms; anything else is tried as an HTTP-date via `Date.parse(value) - Date.now()`; a non-positive or unparseable result yields no provider delay and local backoff applies. Each retry appends `llm/retry` then `llm/retry-started` session events before returning a retry action (same file, `backoff`). Pulling retry into the adapter instead of the loop extension point breaks that logging contract.

Idle timeout: default stream idle timeout 300000 ms per outstanding read (`src/adapter.ts:138`).

### 1.5 Model and token fields

Catalog defaults (`src/index.ts:92-113`): `deepseek-v4-flash`, `deepseek-v4-pro` (text), `deepseek-v4-flash-vision-exp` (text+image). Defaults: context window 1000000 (`src/adapter.ts:140`), max output tokens 256000 (`src/adapter.ts:142`), reasoning effort default `high` (`src/index.ts:122-123,132-133`). Model info carries provider, id, name, description, input modalities, context window, max tokens, and reasoning efforts off/low/high/max (`src/adapter.ts:301-430`). The catalog is advisory; requests for unlisted models are unrestricted.

## 2. Agent loop core events (`packages/core`)

### 2.1 Durable log events: `SessionEventMap`

Defined in `packages/core/session/src/types.ts` (the `SessionEventMap` interface). The loop's own durable vocabulary (phase 1 minimum marked *):

| Type | Payload essentials | Notes |
|---|---|---|
| `turn/start`* | `{turn}` | Opens a turn before input is claimed. |
| `turn/end`* | `{turn, reason}` | Reason: `completed`, `aborted{reason}`, `blocked`, `error{error: LlmFailure}`, `max-tokens`, `interrupted` (`TurnEndReasonMap`, same file). |
| `step/start`* | `{turn, step}` | One step = one model call plus its tool executions. |
| `step/end`* | `{turn, step}` | |
| `user/message`* | `UserMessage` | Surface event. Direct prompt, synthetic inject, or goal round; `source` distinguishes them. |
| `assistant/message`* | `{turn, step, message, stream, usage?, interrupted?}` | Surface event. `stream` is the exact compacted `AssistantStreamRecord[]` (`packages/llm/llm/src/assistant-stream.ts:14-38`: `text-chunks`, `reasoning-chunks`, `tool-call-chunks`, or generic `chunk` records). Cancelled mid-stream settles here with `interrupted: true` and the delivered prefix; undispatched tool calls are absent. |
| `assistant/attempt` | `{turn, step, stream}` | A model attempt that committed no surface message (failed, retried, cancelled, stream error). |
| `tool/call`* | `{turn, step, callId, name, arguments}` | `arguments` is the raw JSON string, unparsed. |
| `tool/result`* | `{turn, step, message, error?, meta?}` | Surface event. `meta` is tool-private but MUST be JSON-serializable; replay reads it back. `error` is `{name, code}`. |
| `request/header`* | `{header, reason, startsSeries?}` | Log-only full snapshot: `{config: LlmCallConfig, adapterDefaults?, system?, tools?: ToolSchema[]}`. Reason is `initial`, `resume`, `change`, or `series`. The latest snapshot reconstructs provider/model/effort/system/tools per request. |
| `request/context` | `{provider, model, contextWindow?}` | Logged only when route or capacity changes. Not part of reconstruction. |
| `session/end-seed` | `{inherited?: true}` | Written only by the `Session` constructor. Marks the fork/resume seed cut. |

Emission order in the loop (`packages/core/agent-loop/src/agent.ts`): `turn/start` (line 267), `step/start` (291), `user/message` claims (295), `request/header` inside the step before dispatch (552-561), `request/context` on change (575), `assistant/message` or `assistant/attempt` settlement (389-460), `tool/call` + `tool/result` pairs per call (`packages/core/agent-loop/src/tool-calls.ts:264,282`), `step/end` (304), `turn/end` (331).

Envelope (`packages/core/session/src/types.ts`, `SessionEvent`): `{type, seq, time, data, ignorable?}` plus surface-only fields. `seq` is monotonic and contiguous within the session; `time` is epoch ms. Surface events (`SurfaceEventType`: `user/message`, `assistant/message`, `tool/result`) carry `surfaceOp` (`'append'` or `{op:'replace', start, end}`) and, except v2 `assistant/message` which embeds its stream and must NOT carry it, `sourceEventSeqs` citing earlier events (for `tool/result`, its `tool/call` seq). Log-only events never carry surface metadata; the compiler enforces this at append sites.

Version rules (`packages/core/session/src/types.ts`, `SESSION_FORMAT_VERSION = 2`): members are required-on-read. A reader that does not know a type must refuse the log unless the event carries `ignorable: true`. Only structural changes (header shape, envelope, core event semantics, surface mechanism) bump the format version; adding an event type does not. The full known vocabulary is generated in `packages/core/session/src/known-event-types.ts` (53 types including plugin events such as `llm/retry`, `compaction/*`, `todo/write`).

Live (non-durable) Cordis events (`packages/core/agent/src/runtime-types.ts:192-345`): `agent/created`, `agent/disposed`, `agent/status`, `agent/inbox/inserted|claimed|discarded`, `agent/session-start`, and the extension points `agent/pre-step` (waterfall, may reject or replace messages), `agent/request` (waterfall returning `LlmCallConfig`), `agent/request-error` (waterfall returning a `RequestErrorAction`, the retry hook), `agent/assistant-stream` (frames: `start`, `chunk`, `end{committed, eventType, seq}` or `abandoned`, see `packages/core/agent-loop/src/assistant-stream.ts`), `agent/turn-stopping`, `agent/error`. These are process-local; a Blood engine needs only the ones its own UI consumes. `agent-loop/config-start-failed` is declared in `packages/core/agent-loop/src/index.ts:236-249`.

Content blocks (`packages/llm/llm/src/types.ts:54-124`): `text{text}`, `reasoning{text}`, `image`, `file`, `tool-call{id, name, arguments}`, `tool-result{toolCallId, content, isError?}`. Messages (`packages/llm/llm/src/message.ts:137-160`): `{id, role, content, source}`; `ToolResultMessage` is a user-role message whose content is a single-element `[ToolResultBlock]`.

Loop invariants a Blood port keeps: steps run tools in model order after the assistant message settles; a cancelled turn with no streamed content appends no `assistant/message`; skipped tool calls after cancellation still get a `tool/call` and a synthetic `tool/result` with text `Error: tool call aborted before dispatch` (`packages/core/agent-loop/src/tool-calls.ts:240-262`); concurrent tool execution is capped (`DEFAULT_MAX_PARALLEL_TOOL_CALLS`, `packages/core/agent-loop/src/index.ts`).

## 3. Core tool contracts

Tool definition shape (`packages/core/tools/src/schema.ts:480-540`, `defineTool`): `name`, `description`, `parameters` (per-property schema compiled to a JSON Schema object root), `output: {schema, render(args, value) -> ContentBlock[], presentationMeta?}`, `execute(args, exec) -> canonical value`, optional `timeoutMs`, `isConcurrencySafe`, `finalizeContent`, `presentCall`, `presentResult`. Arguments are validated against the schema before `execute`; violations raise `ToolArgsError` with code `INVALID_ARGS`. Wire tool schema sent to the model is `{name, description, parameters}` (`packages/llm/llm/src/types.ts:399-407`). Tool file tools live in `packages/fs/tool-fs`, bash in `packages/shell/tool-bash` (not under `packages/core`).

### 3.1 `read` (`packages/fs/tool-fs/src/read.ts`)

Input: `file_path` (string, required, non-blank), `offset` (number, optional, positive integer, default 1), `limit` (number, optional, positive integer, default and maximum are the configured cap, `READ_LIMIT` 2000 by default). Output schema: `{path, offset, lines: [{number, text}], totalLines}`. Rendered (model-visible) text: `<number>: <text>` lines, blank line, then a footer: `(End of file - total N lines)`, `(Showing lines A-B of N. Use offset=B+1 to continue.)`, or the byte-capped variant `(Output capped. Showing lines A-B. Use offset=B+1 to continue.)` (`src/read-render.ts:152-164`). The structured window also lands in persisted result `meta` for replay.

### 3.2 `write` (`packages/fs/tool-fs/src/write.ts:69-105`)

Input: `file_path` (string, required, non-blank), `content` (string, required; empty is legitimate). Output schema: `{path, operation: 'create'|'update', before: string|null, after}`. Rendered text is an envelope, no content echoed:

```
<path>P</path>
<type>file</type>
<content>
Created file
</content>
```

(`src/write.ts:37-46`; `Updated file` for overwrites.) Diff metadata goes in `meta` via `presentationMeta`.

### 3.3 `edit` (`packages/fs/tool-fs/src/edit.ts:83-110`)

Input: `file_path` (required), `old_string` (required, non-empty), `new_string` (required; empty deletes the match), `replace_all` (boolean, default false). Validation: `old_string` must differ from `new_string` (`src/edit.ts:46-56`). Without `replace_all`, `old_string` must appear exactly once. Output schema: `{path, before, after}`. Rendered text: `The file P has been updated successfully.` or, with `replace_all`, `The file P has been updated. All occurrences were successfully replaced.` (`src/edit.ts:64-68`).

Note: `read`/`write`/`edit` also advertise `sandbox_permissions` + `justification` only when a confining fs backend is composed; absent from the schema otherwise, so the validator rejects them (`src/write.ts:50-55,74`, `src/edit.ts:85-91`). Phase 1 should omit them.

### 3.4 `bash` (`packages/shell/tool-bash/src/index.ts:242-330`, render in `src/render.ts`)

Input: `command` (string, required), `description` (string, required, display only), `timeoutMs` (number, optional; executor applies its default and cap and kills on expiry), `workdir` (string, optional; relative resolves against the session workspace). `run_in_background` and `sandbox_permissions`/`justification` are composition-dependent optional fields.

Canonical foreground output: `{kind:'foreground', exitCode: int|null, signal: string|null, timedOut, aborted, timeoutMs, stdout:{text, truncated, spillPath?}, stderr:{...}, sandbox?}`. Background output is a separate oneOf branch carrying a `jobId`.

Rendered model-visible text (`render.ts:20-60`): stdout body, then `[stderr]\n<stderr>` if any, `(no output)` if both empty, truncation appends `\n[output truncated; full output: <path>]` per stream, then markers each on its own line, exit marker last: `[exit code: N]` (only non-zero), `[killed by signal: S]`, `[timed out after Nms]`, sandbox denial marker. Non-zero exits are reported, not errored; only infrastructure failures (spawn errors, aborts) surface as `isError` results. Background acknowledgement renders as `started background job <jobId>`.

Model-facing result delivery: `output.render` converts the canonical value to text blocks; the loop wraps them in a `ToolResultMessage` and appends `tool/result` citing the `tool/call` seq. Tool errors become `isError: true` results the model reads, not loop crashes (`packages/core/agent-loop/src/tool-calls.ts:282-290`, `packages/core/tools/src/schema.ts`).

## 4. Session JSONL format (`packages/session/session-persistence-jsonl`)

Logical format version is 2 (`packages/core/session/src/types.ts`, `SESSION_FORMAT_VERSION`). Physical layout from `src/format.ts` and `src/index.ts`:

```
<root>/<projectKey(cwd)>/<encodeSegment(sessionId)>/session.v2.jsonl[.zstd]
```

`projectKey` is `--<slug>--` (separators collapsed to `-`, unsafe code units escaped as `~XXXX`, slug capped at 251 chars; undefined cwd uses `_no-cwd`) (`src/format.ts:231-265`). `encodeSegment` keeps `[A-Za-z0-9._-]` literal except `.` and `..`, escapes everything else (including `~`) as `~XXXX` per UTF-16 code unit (`src/format.ts:196-220`). Generation filenames (`packages/session/session-format/src/filename.ts:14-30`): version 0 is `session.jsonl`, later versions are `session.vN.jsonl`; with zstd the suffix is `.jsonl.zstd`.

### 4.1 Records

Line 1 is the header, one JSON object: `{type:'session', version, id, createdAt, isSeeded, delegationDepth}` required; optional `cwd` (absolute), `parentSession`, `origin` (only `'subagent'`), `agentPreset`. Optionals are omitted, never null. Unknown keys are refused; retired `sandboxMode`/`approvalPolicy` fields are refused (`src/format.ts:83-180`, `isHeaderLine`, `assertNoRetiredHeaderFields`). `delegationDepth` absent in memory means 0 but is always written.

Each following line is one event, JSON-serialized envelope from section 2.1 (`eventLines`, `src/format.ts:322-330`). One storage compression: `sourceEventSeqs` runs of 3+ consecutive seqs are stored as `[start,end]` pairs (`encodeSeqRanges`, `packages/core/session/src/seq-ranges.ts`) and expanded on read; a Blood writer may store them verbatim, a reader must handle both forms (`src/format.ts:332-356`).

A seeded (fork/resume) v2 log must contain exactly the lineage rule: seeded header requires an `{inherited: true}` `session/end-seed` marker whose seq is the cut; unseeded header forbids one (`src/format.ts:358-372`). Wrong combination is corrupt.

### 4.2 Compression (default `zstd`)

Default physical encoding is `zstd`, selectable `none` (`src/index.ts:64,81-83,95-96`). Artifacts are concatenated checksummed zstd frames (`src/zstd.ts:1-24`): materialization writes the header as its own frame, then the first event batch as a second frame; each durable append batch is one frame (`encodeMaterialization`, `encodeEventBatch`, `src/index.ts:955-977`). Frame scan tolerates a torn final frame (returns its start for repair) but rejects bad magic or reserved block types (`src/zstd.ts:42-95`). Plain mode is the same bytes uncompressed with suffix `.jsonl`.

Blocker for phase 1: a backend configured for `zstd` refuses an opposite-encoding artifact in the same root and tells the operator to use a separate root or switch mode (`src/index.ts:1332-1339`). So Blood-written plain `.jsonl` files are NOT readable by a default official DSH pointing at the same root. Options: write real zstd frames (needs a zstd encoder with checksum flag in Blood), or accept a separate root / `compression: none` official profile for the phase 1 interop test.

### 4.3 Generations and migration

Committed generations are immutable files named by version (`src/format.ts:44-72`). Reads may add a version-named successor generation but never move, overwrite, or delete committed ones (`AGENTS.md`, released session migration rule). `generation.ts` stages a migration as a temp sibling, validates, links/renames into place, and refuses when a newer generation already exists (`JsonlGenerationNewerVersionError`). A foreign header version refuses with "upgrade the harness" before any body decode (`refuseForeignFormatVersion`, `src/format.ts:374-384`). For phase 1: Blood writes exactly one new generation (`v2`) per session and never rewrites it.

### 4.4 Lease and locking

One writer per session directory: POSIX non-blocking `flock(2)` on `session.lock` inside the session dir, held for the handle's life, released by closing the descriptor (kernel releases on process death, so a crashed holder never blocks a successor) (`src/lease.ts:1-25`). Contention maps to `SessionAlreadyOwnedError`. The holder re-verifies the locked inode is still the file at the lock path and retries on mismatch. The lock file is never deleted. Windows uses a named semaphore instead, no lock file. Readers never take the lock. An unmaterialized session has no filesystem footprint until first flush (`src/index.ts:232-233`).

### 4.5 Minimal compatible reader/writer (phase 1)

Writer needs: project dir and segment encoding, header line, one JSON event per line with contiguous `seq` from 0, `time` epoch ms, surface fields per section 2.1, `sourceEventSeqs` verbatim or range-encoded, only known event types (or `ignorable: true` on foreign ones), fsync per append batch (the official writer syncs file and directory; `src/index.ts:979-990`), torn-tail tolerance on read (incomplete last line or frame is truncated and ignored, `SessionLogScanner`, `src/format.ts:386+`). Reader needs: header validation, foreign-version refusal, unknown-type refusal unless `ignorable`, both provenance encodings, zstd concatenated frames with torn-final-frame handling if zstd artifacts are in scope.

Blockers to official-DSH-reads-Blood-written (phase 1 goal, append-only NEW sessions):

1. Encoding mismatch above (default root expects zstd). Decisive blocker unless Blood emits zstd frames or the test profile sets `compression: none` with a dedicated root.
2. Unknown event types without `ignorable: true` make the official reader refuse the whole log.
3. Missing or malformed surface metadata (`surfaceOp`, `sourceEventSeqs` on `tool/result`, forbidden `sourceEventSeqs` on v2 `assistant/message`) breaks reconstruction or append validation.
4. Assistant stream records must be valid `AssistantStreamRecord` values; the compact forms are not optional decoration, v2 derives assistant history from the embedded stream.
5. Header strictness: exact key set, absolute `cwd`, `delegationDepth` present, no retired fields, filename version must equal header version (`src/index.ts:772-790`).
6. Lease: if official DSH opens the session for writing while Blood holds `session.lock`, open fails with already-owned. Reading is lock-free.

## 5. ACP seam (`packages/acp`, `packages/subagent/subagent-acp`)

Two sides. Server side: `packages/acp/acp` is an automation-only ACP agent server over stdio NDJSON (`src/index.ts:379-395`, `src/codec.ts`). Client side: `packages/subagent/subagent-acp/src/run.ts` spawns a child ACP agent as a subprocess and drives one session.

Spawn (`src/run.ts:29-90,346-355`): spec is `{command, args, cwd (absolute), permission: 'allow'|'reject', env, disposeEofGraceMs, disposeGraceMs, spawn}`. Spawned via the shared subprocess seam with `stdio: {stdin:'pipe', stdout:'pipe', stderr:'inherit'}` (diagnostics stay on parent stderr; only ACP stdout feeds the result), env merged over a credential-scrubbed parent env (`src/subagent-acp/src/index.ts:43-50`). Defaults: EOF grace 6000 ms, signal grace 3000 ms (`src/run.ts:83-86`).

 Drive sequence (`src/run.ts:476-570`):

1. `initialize` request `{protocolVersion: PROTOCOL_VERSION, clientCapabilities: {}}`. No optional client capabilities: the child self-serves fs and terminal in its own process.
2. `session/new` request `{cwd, mcpServers: []}` -> returns `{sessionId, configOptions}`. The returned id is validated as a string; the parent mints its own lifecycle id in its own namespace (child ids are unique only within the child).
3. `session/prompt` request `{sessionId, prompt: [{type:'text', text}, ...]}` (non-text harness blocks are dropped by `toAcpPrompt`, `src/run.ts:248-260`) -> `{stopReason}`.
4. Notifications inbound during the prompt: `session/update` with `sessionUpdate` variants `agent_message_chunk` (folded into the returned output text), `agent_thought_chunk`, `tool_call`, `tool_call_update`, `usage_update` (`packages/acp/acp/src/updates.ts`). The subagent client surfaces only `agent_message_chunk` text; other updates are consumed and dropped.
5. Inbound request `session/request_permission`: auto-answered by policy. `allow` picks the first `allow_once`/`allow_always` option; `reject` (default) or no allow option answers `{outcome: {outcome: 'cancelled'}}` (`src/run.ts:424-441`).
6. Cancel: best-effort `session/cancel` notification `{sessionId}`, but process teardown is authoritative; cancellation settles the local result without waiting for a cooperative child (`src/run.ts:454-466`).
7. Dispose: close stdin, wait EOF grace, then SIGTERM, then SIGKILL after the signal grace (POSIX); Windows force-terminates directly.

Server side essentials (`packages/acp/acp/src/index.ts:176-395`): methods `initialize`, `authenticate` (no-op), `session/new`, `session/list`, `session/resume` (refuses subagent-origin or parented persisted sessions and cwd mismatch), `session/close`, `session/setConfigOption`, `session/prompt` (one prompt in flight per session; a second is `invalidParams`), `session/cancel` notification. `initialize` returns `{protocolVersion, agentInfo:{name:'deepseek-harness-acp', version:'0.0.1'}, agentCapabilities:{mcpCapabilities:{http:true}, promptCapabilities:{image, audio:false, embeddedContext:false}, sessionCapabilities:{close, list, resume}}, authMethods: []}`. Stop-reason codec (`src/codec.ts:8-34`): `completed`->`end_turn`, `max-tokens`->`max_tokens`, `interrupted`->`cancelled`, `aborted`->`end_turn` (cancelled is reserved for explicit `session/cancel` and disposal), `blocked`/`error`->`end_turn`. Updates are derived from committed session events only (`packages/acp/acp/src/updates.ts`, `src/index.ts:127-135`): the server subscribes to `session/event` and translates, so nothing reaches the ACP client that is not already durable. That is the model-visible-implies-logged rule applied to the seam.

For a Blood engine, phase 1 ACP means: be able to act as the client in `subagent-acp` (spawn, initialize, new, prompt, collect `agent_message_chunk`, auto-answer permissions, cancel, dispose), or as the server (stdio NDJSON, the method set above, committed-event-derived updates). Both sides are testable with a canned child.

## Phase 1 minimal subset

Smallest slice that is truly DSH-compatible. Anything dropped from this list breaks either the wire call, the log, or official readability.

1. **Provider**: `POST {baseURL}/chat/completions`, headers of section 1.1 (session/user id headers optional but cheap), body with `stream:true`, `stream_options.include_usage`, thinking/effort resolution of section 1.1, tools as `{type:'function', function:{name, description, parameters}}`, assistant replay with `content` never null on text/tool turns and `reasoning_content` passback on reasoning turns, tool results as standalone `tool` messages with `(no output)` for empty.
2. **SSE**: incremental UTF-8 byte decode, blank-line-terminated dispatch, `[DONE]` required (EOF before it is `STREAM_CLOSED`, unterminated tail is truncation), malformed JSON is `MALFORMED_RESPONSE`, finish and usage deferred to `[DONE]`, empty completion is `EMPTY_RESPONSE`, tool-call deltas keyed by `index` with `''`/null identity meaning unchanged. Retry: normal mode, 5 retries, codes `EMPTY_RESPONSE|RATE_LIMIT|SERVER|TIMEOUT|TRANSPORT`, backoff 500ms doubling to 10000ms with 0.1 symmetric jitter, provider `retry-after` honored up to the cap (delta-seconds or HTTP-date, `src/adapter.ts:311-319`; phase-1 Blood curl transport captures neither yet, see ARCHITECTURE section 2). Log `llm/retry` and `llm/retry-started` when retrying.
3. **Loop and log**: emit only the starred events of section 2.1, in loop order, with contiguous `seq`, `surfaceOp:'append'` on `user/message`, `assistant/message`, `tool/result`, `sourceEventSeqs` citing the `tool/call` seq on each `tool/result`, no `sourceEventSeqs` on `assistant/message`, compact `AssistantStreamRecord` stream embedded in every `assistant/message` and `assistant/attempt`, `request/header` snapshots (`initial` first, `change`/`series`/`resume` after) carrying the exact config, system text, and tool schemas sent. Unknown types only with `ignorable: true`.
4. **Tools**: `read` (file_path, offset=1, limit<=2000, line-numbered render with footer), `write` (file_path, content, Created/Updated envelope), `edit` (file_path, old_string, new_string, replace_all=false, exactly-once rule), `bash` (command, description, optional timeoutMs/workdir; render stdout + `[stderr]` + `[exit code: N]` markers, non-zero exit is not an error). Canonical output shapes of section 3 so `meta` presentation payloads stay JSON. No sandbox fields in phase 1 schemas.
5. **Session files**: `root/<projectKey>/<encodeSegment(id)>/session.v2.jsonl[.zstd]`, strict header line of section 4.1, one JSON event per line, fsync per batch, torn-tail tolerant reads, `session.lock` flock for the writer. Encoding decision is the one open blocker: zstd concatenated checksummed frames (header frame separate) for same-root official reads, or plain `.jsonl` plus a dedicated `compression: none` root for the interop test. Pick before writing code; it determines the writer.
6. **ACP client side only**: spawn with piped stdin/stdout and inherited stderr, `initialize` with empty client capabilities, `session/new {cwd, mcpServers: []}`, `session/prompt` with text blocks, fold `agent_message_chunk` updates into output, answer `session/request_permission` by configured allow/reject policy, `session/cancel` notification plus process teardown (EOF grace 6s, SIGTERM then SIGKILL after 3s). Server side and images deferred.

Acceptance check for phase 1: run one Blood session (one user prompt, one tool call each of read/write/edit/bash, one retry forced) writing a NEW session, then open it with official DSH (matching compression/root) and confirm identical derived history and a successful resume. That single check exercises sections 1-4; section 5 is proven separately against a canned ACP child.
