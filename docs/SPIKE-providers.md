# Spike: multi-provider support for dsh-blood

Research only. No code changes proposed here are implemented. Sources: the
dsh-blood tree as of 2026-12-26 (`src/ai/provider-deepseek/`, `src/wire/`,
`src/agent/agent.blood`, `src/app/`, `src/session/`), upstream
`/home/marlon/deepseek-harness/packages/llm/` (`llm`, `llm-deepseek`,
`llm-pi-ai`), https://models.dev/api.json (fetched 2026-12-26), and the
OpenCode Console docs at https://opencode.ai/docs/console/models/ and
https://opencode.ai/docs/console/go/ (fetched 2026-12-26; the legacy
`/docs/zen/` URL redirects to the Console models page).

Verdict first. dsh-blood today is not "DeepSeek with an OpenAI flavor
switch". It is one DeepSeek-shaped pipeline (chat-completions URL, Bearer
auth, `choices[0].delta` assembly, `[DONE]` terminator) with one narrow
concession: `DSH_BLOOD_WIRE=openai` (or a non-DeepSeek base URL) suppresses
the `thinking` and `reasoning_effort` request fields
([agent.blood](/home/marlon/dsh-blood/src/agent/agent.blood) lines 1008-1021).
Everything else, including SSE assembly and usage mapping, still assumes
the DeepSeek/OpenAI-completions wire. The fix is a flavor dispatch at three
seams (request build, SSE-to-internal-chunks translation, transport auth/URL)
over the existing neutral accumulator, not a rewrite. The session (v4)
record shapes are already provider-neutral and need no version change.

## 1. Current seam audit: where DeepSeek assumptions leak

### 1.1 Request builder (`src/ai/provider-deepseek/request.blood`, 219 lines)

- `message_json` (lines 70-110) emits DeepSeek/OpenAI-completions message
  shapes only: flat `content` string, `reasoning_content` sibling field on
  assistant messages (line 86), `tool_calls[].function.{name,arguments}`
  with stringified arguments, and a top-level `role:"tool"` /
  `tool_call_id` result message (line 73). Anthropic needs content-block
  arrays and `tool_result` blocks inside a user message; Responses needs
  `input` items (`function_call`, `function_call_output`, reasoning items);
  Google needs `contents[].parts` with `functionCall`/`functionResponse`.
- `build_request` (lines 112-165) hardcodes `"stream":true` plus
  `"stream_options":{"include_usage":true}` (line 127, completions-only),
  `"max_tokens"` (line 141, wrong spelling for newer OpenAI models which
  want `max_completion_tokens`, and insufficient for Anthropic where a cap
  is mandatory), tools as `{type:"function",function:{...}}` (line 153),
  and the DeepSeek thinking dialect: `"thinking":{"type":...}` plus
  `"reasoning_effort"` resolved from `off/low/high/max` by
  `resolve_thinking`/`resolved_effort` (lines 37-68). That dialect is one
  entry in upstream pi-ai's `thinkingFormat` list (`openai`, `deepseek`,
  `openrouter`, `together`, `baseten`, `zai`, `qwen`, `chat-template`,
  `qwen-chat-template`, `string-thinking`, `ant-ling`; see
  `llm-pi-ai/src/catalog.ts`), not a universal one.
- `RequestConfig` (lines 27-32) carries DeepSeek vocabulary
  (`thinking: Option<str>`, `effort: Option<str>`, `max_tokens`) with no
  provider, endpoint path, auth, or compat fields.

### 1.2 SSE framing (`src/wire/sse.blood`, 378 lines)

- The parser keeps only `data:` payloads and silently drops every other
  field, including `event:` (lines 202-204 comment). That is correct for
  OpenAI completions and wrong for Anthropic (event name is the type:
  `message_start`, `content_block_delta`, ...), OpenAI Responses (typed
  events such as `response.output_text.delta`), and Google (no event
  lines, but also no terminator sentinel).
- Termination is `[DONE]`-based: `is_done` is set only when the joined
  data equals `[DONE]` (line 173), and `finish` fails `StreamClosed`
  unless `[DONE]` was seen (lines 218-226). Anthropic ends with
  `message_stop`, Responses with `response.completed`, Google with a
  final `finishReason` chunk. None sends `[DONE]`, so all three would
  fail today even if their payloads were understood.
- The caps and the incremental UTF-8 handling are provider-neutral and
  stay as they are. The seam is per-event metadata (event name) plus a
  per-flavor "is terminal" predicate.

### 1.3 Assembler (`src/wire/assembler.blood`, 486 lines)

- `apply` (lines 163-324) parses exactly one wire shape:
  `choices[0].delta.{content,reasoning_content,tool_calls[].{index,id,
  function.{name,arguments}}}` and `choices[].finish_reason`
  (`stop|tool_calls|length`, anything else is `Malformed`, lines
  191-206). Tool-call deltas merge by numeric `index`, and a missing or
  invalid index is `Malformed` (lines 239-242). Anthropic deltas carry a
  content-block `index` but no per-delta numeric tool index and no id
  after `content_block_start`; Responses carries `output_index` plus
  `item_id`/`call_id`; Google function calls usually arrive complete, in
  one part, sometimes with no id at all. The merge-by-index core is
  reusable; the extraction feeding it is not.
- `map_usage` (lines 118-155) is DeepSeek-first: cache hits from
  `prompt_cache_hit_tokens`, falling back to
  `prompt_tokens_details.cached_tokens` (lines 119-124), disjoint-input
  subtraction `prompt_tokens - hit` clamped at 0 (line 149), reasoning
  from `completion_tokens_details.reasoning_tokens` (lines 129-132), and
  a cross-checked `total_tokens` (lines 133-145). That matches upstream
  `llm-deepseek/src/translate.ts` `mapUsage` exactly (including the
  `prompt_tokens_details.cached_tokens ?? prompt_cache_hit_tokens`
  fallback). For Anthropic the input count is already disjoint
  (`input_tokens` excludes `cache_read_input_tokens` and
  `cache_creation_input_tokens`), for Responses it is
  `input_tokens` minus `input_tokens_details.cached_tokens`, and for
  Google it is `usageMetadata.promptTokenCount` alongside
  `cachedContentTokenCount`. One mapper cannot serve all four.
- Finish and usage stay deferred until the terminal event (lines 326-354),
  and the finish-vs-calls cross-check (lines 333-348) and the
  `EmptyResponse` rule (lines 329-331) are provider-neutral policies
  worth keeping for every flavor. Upstream DeepSeek and pi-ai adapters
  do the same (deferred `block-end`/`usage`/`finish`, empty completion
  becomes an `EMPTY_RESPONSE` finish).

### 1.4 Transport and retry (`transport.blood` 1281 lines, `retry.blood` 169 lines)

- Auth is Bearer-only: `build_curl_config` writes a single
  `Authorization: Bearer <key>` header (line 297). Anthropic wants
  `x-api-key` plus `anthropic-version: 2023-06-01`; Google wants
  `x-goog-api-key`. The config-file mechanism (0600 files in a private
  0700 dir, key never in argv, `-q` first, whitelist env) is neutral and
  reusable; only the header lines differ.
- The URL is `base_url + "/chat/completions"` (line 776). Anthropic is
  `/v1/messages`, Responses is `/responses`, Google is
  `/v1beta/models/{model}:streamGenerateContent?alt=sse` (model in the
  path, so the URL builder needs the model, which today only the body
  carries).
- `minimal_env` drops exactly `DEEPSEEK_API_KEY` by name (line 353) plus
  a whitelist. A second provider's key env var must be dropped by the
  same mechanism, driven by the resolved provider config, not by a
  hardcoded name. (The key still never enters the child env because of
  the whitelist, but the explicit drop is the belt to the whitelist's
  braces and should stay explicit.)
- `http_error` (lines 710-748) extracts `error.message` from the JSON
  body. That works for OpenAI/DeepSeek errors and, by luck, Anthropic
  (`{type:"error", error:{type, message}}`). It misses Google's
  top-level `{error:{code,message,status}}` message extraction quirk
  (message is present, so it works) and misses Anthropic-style typed
  errors where the `error.type` (e.g. `overloaded_error`,
  `rate_limit_error`, `invalid_request_error`) is the better mapping
  input than the HTTP status alone. `http_error_kind` (lines 597-609,
  status-only) is generic and reusable as the fallback.
- `map_sse_error` ties the transport to `wire.SseError`, whose
  `StreamClosed` message says "without [DONE]" (line 702,
  transport.blood). Terminal-event wording must become flavor-aware.
- `retry.blood` is the most neutral file in the provider directory: the
  `ErrKind` taxonomy (`EmptyResponse`, `RateLimit`, `Server`, `Timeout`,
  `Transport`, `Auth`, `InvalidRequest`, `MalformedResponse`,
  `StreamClosed`, `Cancelled`, `Other`, defined in request.blood lines
  5-17) and the 5-attempt/500ms-to-10s policy carry no wire assumptions
  except the namespace name. Two upstream codes have no counterpart and
  will be wanted: context-window-exceeded (upstream
  `CONTEXT_WINDOW_EXCEEDED`, a non-retryable `InvalidRequest` subclass in
  effect) and quota-vs-rate-limit (`QUOTA`). Both can be added as
  `ErrKind` variants without touching the policy shape.

### 1.5 Agent loop and session records (`src/agent/agent.blood`, `src/session/session.blood`)

- Provider identity is a compile-time constant:
  `priv const PROVIDER: str = "deepseek"` (agent.blood line 708), used
  both in `assistant_data` message source (line 807) and in
  `request_header_data` (line 896). Parameterizing it is a one-line
  change in shape but touches every recorded assistant message and
  header, which is exactly the point: the v4 records already carry
  `source.provider` and `config.provider`, so a second provider needs
  data, not schema.
- The wire-flavor inference at lines 1013-1021 is fragile in both
  directions: `DSH_BLOOD_WIRE=openai` only suppresses thinking fields,
  and the unset case infers DeepSeek-ness from `base_url.contains("deepseek")`.
  A Zen/Go endpoint serving a DeepSeek model would be misclassified as
  DeepSeek-native and sent `thinking`/`reasoning_effort` fields its
  completions translator may reject (the comment at lines 1008-1012
  records exactly this failure for Zen routing muse-ember-1.1 via
  Responses). Flavor must become explicit configuration (see section 2),
  with the URL containing "deepseek" at most a defaulting hint for the
  stock DeepSeek endpoint.
- Effort is hardcoded: deepseek_wire gets `thinking: enabled` +
  `effort: high`, generic gets neither (lines 1019-1020), and the header
  snapshot mirrors `cfg.effort` (lines 1025-1028). There is no per-model
  effort vocabulary, so `medium`/`minimal`/`xhigh` cannot be expressed
  today even where the wire accepts them (upstream `THINKING_LEVELS` in
  `llm-pi-ai/src/catalog.ts`: `off, minimal, low, medium, high, xhigh,
  max`).
- Reasoning replay inside a turn is unconditional: any non-empty
  assembled reasoning is stored on the assistant `WireMessage` and sent
  back as `reasoning_content` next step (lines 1072-1077). That is
  correct for DeepSeek (thinking mode requires it on tool-call turns,
  per `llm-deepseek/src/serialize.ts` line ~229) and wrong as a default
  for Anthropic (thinking blocks must replay with their `signature`, or
  be dropped/converted to text) and for Responses (reasoning items
  replay by `id`, or are dropped). See section 5.
- Session usage recording drops two fields the assembler already has:
  `assistant_data` writes `inputTokens`, `outputTokens`, optional
  `totalTokens`, optional `cacheReadTokens` (lines 813-833) but never
  `reasoningTokens`, and there is no `cacheWriteTokens` in
  `wire.Usage` at all (assembler.blood lines 30-36). Upstream
  `TokenUsage` (llm/src/types.ts lines 149-163) is disjoint-counts with
  optional `cacheReadTokens`/`cacheWriteTokens`/`reasoningTokens`.
  Writing `reasoningTokens` when >0, and adding `cacheWriteTokens` to
  `wire.Usage`, are additive record changes; whether the installed v4
  reader accepts the extra usage keys must be verified against the
  oracle reader before shipping (see section 5).
- `session.blood` itself has no provider leak: the header line
  (v4, id, createdAt), the generic `event_line`, seq resume, torn-tail
  recovery, and the zstd/none modes are all provider-neutral. The only
  provider-shaped decisions in the agent are the constants and fields
  above.
- Record shapes for content already match upstream's neutral vocabulary:
  v4 assistant content blocks are `{type:"reasoning",text}`,
  `{type:"text",text}`, `{type:"tool-call",id,name,arguments}` (agent.blood
  lines 739-793), which are exactly upstream `ReasoningBlock`/`TextBlock`/
  `ToolCallBlock` (llm/src/types.ts lines 53-98). Tool results are
  `{role:"tool", source:{kind:"tool",callId}, toolCallId, content:[text],
  isError}` (agent.blood lines 855-874), matching upstream
  `ToolResultMessage` (llm/src/message.ts lines 153-158) in substance.
  One structural difference: blood collapses each kind into a single
  `*-chunks` stream record with `dt:[0]` and orders blocks
  reasoning-then-text-then-calls (lines 728-731), discarding interleave
  order. Upstream preserves block indexes (`StreamChunk` carries
  `index` per block-start/delta, types.ts lines 378-390) and the
  assembled order. For text-only backends the collapse is invisible;
  for interleaved thinking/text/tool streams (Anthropic, Responses) the
  collapse loses ordering fidelity that replay then cannot reconstruct.
  Section 2 keeps the collapse for phase 1 and names the cost.

### 1.6 App wiring (`src/app/main.blood`, `src/app/acp.blood`)

- Env surface is DeepSeek-only: `DEEPSEEK_API_KEY` (main.blood line 111,
  acp.blood line 1052), `DEEPSEEK_BASE_URL` (line 119 / acp 1056),
  `DSH_BLOOD_MODEL` with default `deepseek-v4-flash` (main.blood
  lines 7-8), and `doctor` prints those names (lines 47-55). A provider
  instance needs its own key-env name, base URL, flavor, and model
  default, selected by a provider name, without breaking the existing
  env names for the stock DeepSeek route.

## 2. Target design

### 2.1 What upstream does (the pattern to copy, at blood scale)

Upstream normalization lives in `packages/llm/llm`:

- One neutral request type: `GenerateOptions {provider, model,
  reasoningEffort?, messages: Message[], system?, tools?, temperature?,
  maxTokens?, stop?, ...}` (types.ts lines 407-443). Messages are
  block-structured (`ContentBlock` union: text, reasoning, image, file,
  tool-call, tool-result) with a required `source` (`model` sources
  carry `provider`, `model`, and optional adapter-private
  `replayState`).
- One neutral stream type: `StreamChunk` (types.ts lines 378-390) —
  `block-start`, `text-delta`, `reasoning-delta`, `tool-call-delta`,
  `block-end`, `usage`, `finish` — with block indexes correlating
  interleaved deltas. Usage is always disjoint counts.
- One adapter contract: `LlmAdapter.stream(GenerateOptions) ->
  AsyncIterable<StreamChunk>`, registered per provider route string.
  The runtime owns retry policy capture, adapter selection, the
  pass-through of `replayState` only when the same adapter instance owns
  both the historical and target provider (`forAdapter` in llm/src/index.ts),
  and normalization of adapter throws into terminal `finish` chunks with
  `error`/`aborted` reasons (adapter-failure.ts).
- Two adapter families demonstrate the split:
  - `llm-deepseek` is direct-fetch: `serialize.ts` builds the
    chat-completions body from neutral messages, `translate.ts` consumes
    SSE payloads and yields `StreamChunk`s (deferring block-ends, usage,
    and finish to `[DONE]`), `types.ts` pins the wire types. This is the
    closest relative of the current blood code; blood's
    request/assembler pair is a port of this design at smaller scale,
    minus block indexes.
  - `llm-pi-ai` delegates the wire to the pi-ai library and translates
    at the event level: `context.ts` projects neutral messages to
    pi-ai context (single `systemPrompt` slot), `provider.ts` registers
    one pi-ai `Provider` per route over a deliberately narrow protocol
    table (`openai-completions`, `openai-responses`,
    `anthropic-messages` for hand-declared routes; catalog routes reuse
    pi-ai's own provider, which is the only way Google/Bedrock/etc.
    become reachable), `stream.ts` maps pi-ai assistant events to
    `StreamChunk`s (including its error classification heuristics) and
    `replay.ts` reconstructs native assistant messages from durable
    content plus a validated `ReplayEnvelope`, degrading to
    provider-neutral content (reasoning becomes bare `thinking` text,
    tool arguments are re-parsed) whenever the envelope is absent,
    mismatched, or from another provider.
- Per-route/per-model compat is data, not code branches: pi-ai profiles
  carry `api`, `baseURL`, `compat` (max-tokens field spelling,
  thinkingFormat, supportsReasoningEffort, supportsUsageInStreaming,
  cacheControlFormat, ...), and `reasoningEfforts` (wire spellings per
  level, `off` included). Effort is an opaque adapter-owned id
  (`ReasoningEffortId`) with a display list per model route; the adapter
  materializes defaults when the caller omits it.

Blood does not need the registry, the waterfall, or pi-ai. It needs the
same three separations, expressed as data plus a flavor match:

### 2.2 Blood-scale provider interface

Add one config struct and one internal chunk enum. Do not add dynamic
dispatch; blood modules are namespace functions, and the transport loop
already dispatches on state. A `match` on the flavor at the three seams
is the whole interface.

```
// provider config (in a new provider namespace or the renamed
// provider-deepseek module; see 2.4)
pub enum Flavor { DeepSeek, OpenAIChat, Anthropic, OpenAIResponses, Google }

pub struct ProviderCfg {
    pub flavor: Flavor,
    pub name: str,            // recorded in v4 source.provider / header config.provider
    pub base_url: str,        // no trailing path; flavor supplies the path
    pub api_key_env: str,     // name only; resolved by app layer, dropped from child env
    pub model: str,
    pub effort: str,          // off|minimal|low|medium|high|xhigh|max, "" = omit
    pub max_tokens: Option<u64>,
    pub thinking_format: str, // openai-chat compat dialect: "openai"|"deepseek"|...
    pub max_tokens_field: str,// "max_tokens"|"max_completion_tokens"
    pub extra_headers: Vec<(str,str)>, // e.g. anthropic-version, x-opencode-session
    pub auth_style: str,      // "bearer"|"api_key"|"goog_api_key" (or enum)
}
```

Internal chunk model: extend the existing `wire.Delta` rather than
inventing a parallel one. Today `Delta` is `{Text, Reasoning{text},
ToolCall{call}}` (assembler.blood lines 38-42) and `Assembler.apply`
returns `Vec<Delta>` per payload while accumulating into `Assembled`.
Target: an internal event enum the three flavor translators produce and
the accumulator consumes:

```
pub enum Chunk {
    TextDelta { block: u64, text: str },
    ReasoningDelta { block: u64, text: str, sig: str }, // sig "" when none
    ToolDelta { block: u64, id: str, name: str, args_frag: str },
    BlockEnd { block: u64 },
    Usage { usage: wire.Usage },
    Finish { kind: FinishKind },   // Stop|ToolCalls|MaxTokens (+Error at transport layer)
}
```

`wire.Assembler` keeps its caps, merge-by-index logic, deferred
finish/usage, cross-checks, and `EmptyResponse` rule, but `apply` splits
into (a) a flavor translator `translate_<flavor>(state, event_name,
payload) -> Vec<Chunk>` and (b) the neutral accumulator
`apply_chunks(Vec<Chunk>)`. The SSE parser gains an `event_name` field on
`SseEvent` and a flavor-aware terminal predicate; `[DONE]` handling
becomes the OpenAIChat translator's business, not the parser's. That
keeps the hardened parser (caps, UTF-8 splits, CR/LF) untouched in
spirit: it still frames events, it just also reports the `event:` line
it currently discards.

Three seam functions, one per layer, each matched on `Flavor`:

1. `build_request(cfg, messages, tools) -> str` — one builder per flavor
   module (`provider-deepseek/request.blood` stays the DeepSeek one;
   new siblings for the others), all consuming the same neutral-ish
   history. The history type needs one addition: assistant reasoning
   must carry an optional signature and tool calls an optional wire id
   distinct from the internal id (section 5). Minimal form: add
   `reasoning_sig: Option<str>` and `wire_id: str` ("" = same as `id`)
   to `WireMessage`/`ToolCall`. System prompt stops being a fake first
   message for Anthropic/Responses/Google and is passed as the
   dedicated slot (Anthropic top-level `system`, Responses
   `instructions`, Google `systemInstruction`); the agent loop already
   builds `messages` as system+user (agent.blood lines 994-999), so this
   is a builder-side extraction, not a loop change.
2. `translate` (the assembler split above).
3. Transport: `url_for(cfg)`, `auth_headers(cfg) -> Vec<(str,str)>`,
   `http_error_for(cfg, status, body, retry_after)` (base case is today's
   `http_error_kind` plus `error.message` extraction; Anthropic adds
   `error.type` mapping, Google adds nothing, Responses adds
   `response.error` for in-stream `response.failed`). Retry policy and
   the whole curl hardening (private dir, 0600 config, caps, cancel
   token, backoff slicing) stay shared and flavor-blind. The namespace
   `deepseek.ErrKind`/`ProviderError` moves to a neutral home (e.g.
   `provider` namespace) with the DeepSeek module re-exporting aliases
   during the transition, or the neutral names land first and callers
   migrate in the same change; aliasing types across namespaces in
   blood needs a spike-level check, so budget for updating the call
   sites in `agent.blood`/`app/*.blood` instead.

### 2.3 Per-flavor modules

Layout mirroring today, one directory per wire flavor under
`src/ai/` (each with `request.blood` for the builder; translation lives
in `src/wire/` next to the accumulator or inside the flavor module —
recommendation: translation inside the flavor module, accumulator stays
in `wire/`, transport stays shared in `src/ai/transport.blood` renamed
out of `provider-deepseek/`):

- `provider-deepseek/` (existing): DeepSeek dialect of completions.
  `thinking{type}` + `reasoning_effort`, `reasoning_content` replay
  required on thinking tool turns, `prompt_cache_hit_tokens` usage.
  Changes: none to behavior; namespace types move out (see above).
- `provider-openai-chat/`: generic completions as today’s
  `DSH_BLOOD_WIRE=openai` path, promoted to a real flavor:
  `max_tokens_field` compat (`max_tokens` vs `max_completion_tokens`),
  `reasoning_effort` levels `minimal..xhigh` (no `max`), thinkingFormat
  dialect field defaulting to `"openai"`, no `thinking` object, usage
  via `prompt_tokens_details.cached_tokens` +
  `completion_tokens_details.reasoning_tokens` (already the fallback in
  `map_usage`). Reasoning replay: none (generic endpoints either ignore
  or reject `reasoning_content`; dialects that want it set
  `thinking_format:"deepseek"` and reuse the DeepSeek message shape).
  This flavor is "done-ish" today only for the subset Zen/Go-style
  gateways accept without thinking fields; the delta over today is the
  config plumbing, the max-tokens-field compat, and effort levels.
- `provider-anthropic/`: `/v1/messages`, `x-api-key` +
  `anthropic-version`, top-level `system`, mandatory `max_tokens`,
  content-block messages, `tool_use`/`tool_result` blocks,
  `thinking:{type:enabled,budget_tokens}` or adaptive thinking,
  event-named SSE (`message_start` carries initial usage,
  `content_block_delta` with `text_delta`/`thinking_delta`/
  `input_json_delta`, `message_delta` carries final usage + stop
  reason, `message_stop` is terminal, no `[DONE]`), signatures on
  thinking blocks for replay.
- `provider-openai-responses/`: `/responses`, Bearer,
  `instructions` for system, `input` item array (assistant history
  becomes `message` items with `output_text`, `function_call` items,
  `reasoning` items replayed by `id`), flat function tools
  (`{type,name,parameters,strict}`), `reasoning:{effort,summary}`,
  `max_output_tokens`, typed SSE events
  (`response.output_item.added/done`, `response.output_text.delta`,
  `response.reasoning_summary_text.delta`,
  `response.function_call_arguments.delta/done`,
  `response.completed/failed`), usage under `response.usage` with
  `input_tokens_details.cached_tokens` and
  `output_tokens_details.reasoning_tokens`.
- Google is designed here but deferred to last (section 4):
  `/v1beta/models/{model}:streamGenerateContent?alt=sse`,
  `x-goog-api-key`, `contents[].parts`, `functionDeclarations`,
  `generationConfig.thinkingConfig`, `usageMetadata`, thought parts
  flagged `thought:true`, function calls frequently id-less.

### 2.4 Assembler and session-record changes

Assembler: split `apply` as in 2.2. The accumulator keeps merge-by-index
for tool calls (Anthropic/Responses block indexes serve as the merge
key; Google synthesizes one per function-call part), caps, deferred
finish/usage, and cross-checks. `map_usage` becomes per-flavor; the
output type is today's `wire.Usage` plus `cache_write_tokens: u64`
(default 0). `service_tier`-style provider extras are dropped, as
today.

Session records (v4): no shape change required for content, sources, or
tool results — they already match the upstream neutral vocabulary
(section 1.5). Three additive changes, each gated on an oracle-reader
check:

1. `source.provider` / `config.provider` carry the configured provider
   name instead of the `"deepseek"` constant. No schema change; this is
   the point of the exercise and `request/header` already has the
   `change`/`resume` reason vocabulary for a mid-session switch
   (agent.blood line 1060).
2. Usage gains `reasoningTokens` (already computed, currently dropped)
   and, when a flavor reports it, `cacheWriteTokens`. Additive optional
   keys in the usage object; verify the installed official reader
   tolerates them (it must, if upstream's own writer emits them — but
   blood's oracle is the installed 0.3.0-rc.4 reader named in
   session.blood, so test, don't assume).
3. Reasoning signatures and Responses reasoning-item ids: store them
   where? Upstream puts adapter-private state in
   `ModelMessageSource.replayState` (message.ts lines 9-21), exposed to
   a target adapter only when the same adapter owns the historical
   provider. Blood's v4 records have no replayState field today, and
   adding one is the riskiest compat item in this design (unknown-key
   tolerance of the official reader again). Interim design without it:
   keep signatures/ids in the reasoning content block as extra keys
   (`{"type":"reasoning","text":...,"signature":...}`) — same
   unknown-key question, smaller surface. If the reader rejects unknown
   keys in content blocks, the fallback is upstream's degrade path:
   replay reasoning as plain text (or drop it) whenever the target
   flavor is not the producing flavor, and drop unsigned thinking blocks
   for Anthropic. Decide after the reader-tolerance probe; do not guess
   in code.

Block-order fidelity: the current collapse (reasoning, text, calls; one
chunks record each with `dt:[0]`) cannot represent interleaved
thinking/text/tool sequences. Phase 1 keeps it (documented cost:
cross-flavor replay of interleaved turns degrades to grouped blocks).
Recording true block order later means emitting one chunks record per
block in stream order with `index` following stream order — a writer
change in `assistant_data` only, no reader change, since indices are
already written. Budget it as its own step once a second flavor exists,
because the accumulator must retain per-block text (it already retains
calls separately; text/reasoning are single strings today).

## 3. Per-provider delta table

Conventions: "today" = current blood behavior. Effort levels use the
upstream canonical set `off|minimal|low|medium|high|xhigh|max`
(blood today accepts only `off|low|high|max`).

| Aspect | DeepSeek (today) | OpenAI chat (generic) | Anthropic messages | OpenAI responses | Google (deferred) |
|---|---|---|---|---|---|
| Endpoint | `{base}/chat/completions` | `{base}/chat/completions` | `{base}/v1/messages` | `{base}/responses` | `{base}/v1beta/models/{model}:streamGenerateContent?alt=sse` |
| Auth headers | `Authorization: Bearer` | Bearer | `x-api-key` + `anthropic-version: 2023-06-01` | Bearer | `x-goog-api-key` |
| System slot | first `system` message | first `system` message (or `developer`) | top-level `system` | `instructions` | `systemInstruction.parts` |
| Messages | flat `content` string; assistant `reasoning_content`; `role:"tool"` + `tool_call_id` | same minus `reasoning_content` (unless deepseek dialect) | content-block arrays; assistant `tool_use`; user `tool_result` blocks | `input` items: `message`/`function_call`/`function_call_output`/`reasoning` | `contents[].parts`: `text`, `functionCall`, `functionResponse{name,response}` |
| Tools request | `{type:"function",function:{name,description,parameters}}` | same | `{name,description,input_schema}` | `{type:"function",name,description,parameters,strict}` | `{functionDeclarations:[{name,description,parameters}]}` |
| Output cap | `max_tokens` | `max_tokens` or `max_completion_tokens` (compat field) | `max_tokens` (required) | `max_output_tokens` | `generationConfig.maxOutputTokens` |
| SSE framing | `data:` only, `[DONE]` terminal | same | `event:` + `data:`, `message_stop` terminal, in-stream `error` events | `event:` + `data:`, `response.completed` terminal, no `[DONE]` | `data:` only, no sentinel; final chunk has `finishReason` |
| Text delta | `choices[0].delta.content` | same | `content_block_delta.delta{text_delta}` by block index | `response.output_text.delta` (+ `item_id`, `output_index`) | `candidates[0].content.parts[].text` |
| Reasoning delta | `delta.reasoning_content` | none (o-series reasoning not returned; some gateways add `reasoning`/`reasoning_content` extension — treat per dialect) | `content_block_delta.delta{thinking_delta}`; block start carries the block, stop carries `signature` | `response.reasoning_summary_text.delta`; reasoning item added/done with `id` | part with `thought:true` text; `thoughtSignature` on function-call parts (Gemini 3) |
| Tool-call delta | `delta.tool_calls[].index` merge key; `id`/`function.name` first delta only, `function.arguments` fragments | same | `content_block_start{tool_use id,name}`, then `input_json_delta.partial_json` fragments by block index | `output_item.added{function_call call_id,name}`, `function_call_arguments.delta` fragments, `.done` | usually complete in one `functionCall{name,args}` part; `args` is an object, not a string |
| Finish mapping | `stop|tool_calls|length` | same (+`content_filter` today = Malformed; keep) | `end_turn|tool_use|max_tokens|stop_sequence` | `response.status` completed/incomplete + `incomplete_details.reason` | `finishReason: STOP|MAX_TOKENS|SAFETY|...` |
| Usage wire -> disjoint | `prompt_tokens` incl. hits; subtract `prompt_cache_hit_tokens` or `prompt_tokens_details.cached_tokens`; `completion_tokens_details.reasoning_tokens` | `prompt_tokens` incl. cached; subtract `prompt_tokens_details.cached_tokens` | already disjoint: `input_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens`, `output_tokens` (cumulative in message_delta); no reasoning count | `input_tokens` incl. cached; subtract `input_tokens_details.cached_tokens`; `output_tokens_details.reasoning_tokens`; total = input+output | `usageMetadata`: `promptTokenCount` (cached included), `cachedContentTokenCount`, `candidatesTokenCount`, `thoughtsTokenCount`, `totalTokenCount` |
| Error body | `{error:{message,...}}` | same | `{type:"error",error:{type,message}}`; typed mapping (`overloaded_error`->Server, `rate_limit_error`->RateLimit, `invalid_request_error`->InvalidRequest); mid-stream `error` events after HTTP 200 | HTTP errors chat-shaped; in-stream `response.failed` with `response.error{code,message}`; `error` event | `{error:{code,message,status}}`; in-stream error chunks possible |
| Effort mapping | `thinking:{type:enabled/disabled}` + `reasoning_effort: low|high|max`; `off`->disabled, no effort field | `reasoning_effort: minimal|low|medium|high|xhigh` (`max`->`xhigh`); `off` = omit (unsupported on many models) | `thinking:{type:enabled,budget_tokens}` budgets per level (must be < `max_tokens`), or adaptive + `output_config.effort` on newer models; `off`/`minimal` = omit thinking | `reasoning:{effort:minimal..xhigh}` (`max`->`xhigh`), optional `summary`; `off` = omit | `generationConfig.thinkingConfig{thinkingBudget, includeThoughts}`; `-1` = dynamic; `off` = 0 |
| Reasoning replay | `reasoning_content` required on thinking tool-call turns | drop (or deepseek dialect: same as DeepSeek) | thinking blocks must replay verbatim incl. `signature`, else drop/convert to text | reasoning items replay by `id` (store on the block), else drop | thought parts usually dropped from history; `thoughtSignature` required to replay them faithfully |

LOC estimates (blood lines, production + inline tests, calibrated on
today's files: request 219, assembler 486 of which `apply`+`map_usage`
are ~240, sse 378, transport 1281 of which the flavor-specific parts
(URL, headers, http_error) are ~120):

- Seam refactor (flavor enum + `ProviderCfg`, `Chunk` split of the
  assembler, SSE `event_name`, transport auth/URL/error seams, provider
  parameterization in agent/session records, env wiring in main/acp,
  `ErrKind` namespace move): 700-1000 lines. This is the price of the
  second provider and is paid once.
- OpenAI chat generic flavor: 250-400 lines. Mostly config plumbing,
  max-tokens-field compat, effort-level widening, and tests reusing
  today's assembler tests (the translator is today's `apply` minus the
  DeepSeek fields).
- Anthropic messages: 900-1300 lines. Request builder ~180, event-named
  translator ~250 (block lifecycle state machine: message_start
  usage seeding, content_block_start/delta/stop, message_delta,
  message_stop, ping/error tolerance), usage/finish/error mapping ~80,
  remainder tests. Signature capture on reasoning blocks included;
  signature replay is a builder-side conditional (section 5).
- OpenAI Responses: 1100-1500 lines. Input-item builder ~200 (history
  items by block kind), typed-event translator ~350 (output-item
  lifecycle keyed by `output_index`, reasoning items, function-call
  argument deltas, completed/failed), usage/finish ~60, remainder tests.
- Google: 800-1100 lines (deferred). Contents builder ~180, translator
  ~200, id synthesis ~80, remainder tests.

For calibration: upstream does the same work in
`llm-deepseek/src/serialize.ts` (430) + `translate.ts` (210) for one
flavor, and delegates three flavors to pi-ai behind ~230 lines of event
translation (`llm-pi-ai/src/stream.ts`) plus context/replay projection.
Blood has no library to delegate to, so per-flavor costs above are the
honest equivalent.

## 4. Phased order recommendation

Recommendation: (1) seam refactor landing the OpenAI-chat generic flavor
against live Zen/Go completions endpoints, (2) OpenAI Responses,
(3) Anthropic messages, (4) Google last.

Why Responses second, ahead of Anthropic:

- It is the maintainer's proven live pain. The `DSH_BLOOD_WIRE` hack and
  its comment (agent.blood lines 1008-1012) exist because Zen routes
  muse-ember-1.1 through Responses and rejected DeepSeek fields. A
  Responses flavor is testable today against the exact endpoint that
  motivated the hack.
- Zen/Console and Go expose every text model through every text API
  ("every text model also works through the other APIs, which Console
  translates", Console models and Go docs), so all flavors are
  live-testable with one key. But translation can mask native strictness
  (section 5), so order by native-endpoint value, not by Zen
  availability. Responses-native models on Zen/Go include GPT-5.x,
  Grok, and Muse Ember itself; Anthropic-native includes Claude and
  Qwen3.8-Flash-class models.
- Responses' typed-event stream (item lifecycle by index) is the
  strictest test of the new `Chunk`/block-index design; landing it
  second validates the abstraction before Anthropic's signature rules
  are layered on the same machinery.

models.dev evidence (fetched 2026-12-26, `api.json`): the `opencode`
provider (166 models) has provider-level `api` of
`https://opencode.ai/inference/openai/v1` with per-model `provider.api`
overrides: 125 models on the OpenAI base (80 `@ai-sdk/openai-compatible`
= completions-native, 44 `@ai-sdk/openai` = responses-native, 1 mistral),
28 on `https://opencode.ai/inference/anthropic/v1`, 13 on
`https://opencode.ai/inference/google/v1beta`. `opencode-go` (56 models)
mirrors the split: 47 OpenAI-base (36 compatible, 11 responses),
7 Anthropic, 2 Google. So a Zen/Go key reaches all four flavors; the
per-model `provider.api`/`provider.npm` pair is also a ready-made
catalog for flavor defaults, though blood should treat it as data to
copy from, not a runtime dependency.

Upstream corroborates the Google deferral: pi-ai's hand-declared
protocol table in `llm-pi-ai/src/provider.ts` (lines 47-51) offers only
`openai-completions`, `openai-responses`, `anthropic-messages`. Google
is reachable upstream only by reusing pi-ai's shipped catalog provider
for a Google route. If upstream's multi-provider adapter does not offer
a hand-rolled Google path, blood should not be first.

One transport note for Zen/Go live testing: Go asks clients to send a
stable `x-opencode-session` header per conversation and a self-identifying
user agent (Go docs, "Where can I use it?"). The `extra_headers` field in
section 2.2 covers this; the session id is already available in the
agent loop. Console (Zen) pay-as-you-go endpoints do not state the same
requirement, but sending the header is harmless and future-proof.

Native-endpoint validation caveat: Zen/Go translation means a flavor
that passes on Zen may still fail on the native provider (signature
checks, strict item replay). Treat Zen/Go as the smoke environment and
require at least one native-endpoint pass (direct Anthropic/OpenAI keys,
or a second gateway with known strictness) before declaring a flavor
done. This is a testing-requirement statement, not a blocker for the
phased order above.

## 5. Risks

- Reasoning replay across providers (highest risk). Each flavor has a
  different replay contract: DeepSeek requires `reasoning_content` on
  thinking tool-call turns and hashes it into a signature; Anthropic
  requires the original thinking block including its cryptographic
  `signature` (an unsigned or edited block is rejected, and pi-ai has a
  compat flag, `allowEmptySignature`, for endpoints that don't check);
  Responses reasoning items replay by server-issued `id`; Google
  thought parts carry `thoughtSignature` for function calls. Blood
  today stores reasoning as bare text with no signature/id anywhere
  (section 1.5). Consequences if ignored: switching provider mid-session
  (or even resuming a session on a different provider) fails on the
  first replayed thinking turn. Mitigation, mirroring upstream
  `llm-pi-ai/src/replay.ts`: durable content stays the source of truth;
  flavor metadata (signature, reasoning item id) is captured at
  translation time and stored with the block; the request builder
  replays it only when the producing flavor matches the target flavor,
  and otherwise degrades per message (reasoning dropped, or as text
  where the flavor accepts text-ified thinking). Never fail the whole
  request over replay metadata, and never send one provider's reasoning
  tokens to another provider as if they were its own. Open question for
  implementation: where the metadata lives in v4 records (section 2.4,
  item 3 — needs the reader-tolerance probe).
- Tool-call id formats. Internal ids today come from the provider
  (`call_...` on completions; agent dispatch requires a non-empty id,
  agent.blood line 638, and builds session message ids from it, line
  861). Across flavors: Anthropic `toolu_...`, Responses `fc_...` items
  with a separate `call_id`, Google often no id (correlation by
  function name). Two failure modes: (a) a flavor with no id breaks
  dispatch and session recording unless the translator synthesizes one
  (upstream pi-ai brands whatever id the partial carry, including "",
  and its block-end carries the final id); (b) a synthesized id sent
  back to the provider as a real correlation id (Responses
  `function_call_output.call_id`, Anthropic `tool_use_id`) is rejected.
  Mitigation: keep `ToolCall.id` as the internal correlation id
  (synthesized as `<name>-<block>-<n>` when the wire has none) and add a
  separate wire-correlation field sent back only when the provider
  issued one; Google results correlate by `name` regardless. Session
  records keep the internal id, which is provider-neutral by
  construction after synthesis.
- Session compatibility when switching provider mid-session. The v4
  writer/reader contract does not change (section 2.4), and
  `request/header` with reason `change` is the sanctioned record of a
  switch. The risks are semantic, not structural: (a) history
  reconstruction from the log (when it lands beyond the current
  in-memory per-run history) must apply the replay-degrade rules above
  per message, using `source.provider` to decide what metadata is still
  valid; (b) the block-collapse in `assistant_data` (section 1.5) loses
  interleave order, so a faithful native replay of an interleaved
  Anthropic/Responses turn is impossible from current records — degrade
  is grouped-blocks replay, with the fidelity consequence that some
  providers' strict continuation checks may reject grouped history
  (Anthropic is the known strict case: thinking blocks must be
  preserved in order relative to tool use); (c) usage records written
  under one provider must not be re-interpreted under another's
  conventions — they are already disjoint counts, which is the safe
  common denominator, provided the reasoning/cache-write additions in
  section 2.4 keep the same disjoint meaning on every flavor (Anthropic
  input is natively disjoint; completions/Responses/Google need the
  subtraction, which the per-flavor usage mappers own).
- Unknown-key tolerance of the installed v4 reader. Two planned
  additions (usage keys, reasoning signature keys) assume additive
  tolerance. If the official reader rejects unknown keys in content
  blocks or usage, both additions shrink: usage additions can be
  dropped with no fidelity loss beyond accounting, but signature
  storage would then have no home in the record, forcing the degrade
  path (drop reasoning on cross-provider replay, and drop-or-textify
  even same-provider Anthropic replay after a restart, since the
  in-memory history of a single run would still carry signatures until
  the process exits). Probe this first; it sizes phase 3.
- Effort vocabulary drift. Blood's `off|low|high|max` predates the
  canonical seven-level set. Widening is cheap in the config struct but
  each flavor mapper must define the folding (`max` has no completions
  or Responses spelling; Anthropic needs budgets, and a budget >=
  `max_tokens` is a request error the builder must clamp or refuse
  loudly). Unknown effort strings must fail at config resolution
  (upstream fails loud at profile resolution), never silently omit
  thinking.
- Gateway translation masking (Zen/Go). Section 4's caveat, restated as
  a risk: Console translates between APIs, so Zen-passed Anthropic or
  Responses traffic does not prove native signature/item strictness.
  The phased plan's exit criteria per flavor must include one native or
  known-strict endpoint pass, or the flavor ships with that limitation
  recorded.

## 6. What not to build

- No provider registry, plugin loading, or waterfall middleware. One
  configured provider per process (selected by env/config in main/acp),
  switching only between runs via a new `request/header` snapshot; the
  upstream registry exists for a multi-plugin host blood is not.
- No model catalog/discovery in this work. Flavor, endpoint, and effort
  defaults come from config; models.dev/Zen model lists are reference
  data for defaults, fetched by a human, not by the binary.
- No Google flavor in phases 1-3 (section 4).
- No session format version bump. If the reader-tolerance probe fails
  for usage keys, drop the keys; if it fails for signature keys, use the
  degrade path. A format bump is a separate compat project (see
  docs/SESSION-COMPAT.md), not a rider on this one.
