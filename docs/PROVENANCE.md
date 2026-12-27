# Provenance log

Every source file in this repository records where it came from. Origins:

- `original` — written in Blood for this project, no upstream code read as
  a template beyond published interfaces.
- `from spec` — implemented from `docs/SPEC-motor.md` (contracts extracted
  from DeepSeek Harness behavior and tests, rewritten in Blood).
- `ported from <path>@<sha>` — translated from the named DeepSeek Harness
  file at the given commit. The DeepSeek MIT notice in
  `LICENSES/DeepSeek-Harness-MIT.txt` covers these files.

Upstream audited at commit
`6d4d98f055ea542b5f6825b6c7ae6a83a91cae53` (DeepSeek Harness checkout,
2026-12-26). Cordis-family code (`vendor/` upstream, Copyright
(c) 2021-present Shigma) is **not** copied in this port; its concepts
(service activation, fiber lifecycle) are reimplemented natively. If any
vendored code is ever translated, add its verbatim MIT text under
`LICENSES/` and an entry here before merging.

| File | Origin | Upstream reference |
|---|---|---|
| `docs/SPEC-motor.md` | from spec extraction | summarizes `packages/llm/llm-deepseek`, `packages/core`, `packages/session/session-persistence-jsonl`, `packages/acp`, `packages/subagent/subagent-acp` @ `6d4d98f` |
| `docs/ARCHITECTURE.md` | original | Blood 0.0.24 APIs in `pkg/http`, `std/sys/process`, `std/compress` |
| `docs/LEGAL.md` | original | license audit of DSH @ `6d4d98f`, vendored Cordis family, Blood @ dev |
| `benchmarks/RESULTS-2026-12-26.md` | original | measurements taken 2026-12-26 on the maintainer machine |
| `package.blood` | original | single-package layout (`src: "src"`, entry `app.main`), Blood 0.0.24 |
| `src/wire/sse.blood` | from spec | `docs/SPEC-motor.md` §1.3 (SSE framing, [DONE], truncation semantics); caps hardened per `docs/REVIEW-code-2026-12-26.md` finding 25 (1 MiB line / 4 MiB event-data, distinct `Oversized` error, scan-offset line consumption) |
| `src/wire/assembler.blood` | from spec | `docs/SPEC-motor.md` §1.2 (chunk assembly, tool-call index merge, usage mapping, deferred finish) |
| `src/wire/json.blood` | from spec | `docs/SPEC-motor.md` §§1.1, 4.1 (JSON string escaping for request builder and JSONL writer) |
| `src/ai/provider-deepseek/request.blood` | from spec | `docs/SPEC-motor.md` §1.1 (request body fields, thinking/effort resolution, message replay rules), §1.4 (HTTP status mapping) |
| `src/ai/provider-deepseek/retry.blood` | from spec | `docs/SPEC-motor.md` §1.4 (retryable codes, 5 attempts, 500ms doubling to 10s, jitter 0.1, retry-after cap) |
| `src/ai/provider-deepseek/transport.blood` | from spec | `docs/SPEC-motor.md` §§1.1-1.4 and `docs/ARCHITECTURE.md` §2 as amended by `docs/REVIEW-2026-12-26.md` (curl via `std.sys.spawn_io`, 0600 config/body files in a private temp dir, whitelisted child env without the API key, trailing `-w` status marker); hardened per `docs/REVIEW-code-2026-12-26.md` findings 6-14 (CR/LF/control rejection in config values, https-only base_url with loopback http exception, `-q` first argv and HOME dropped from child env, atomic 0600 secret files, random-suffix 0700 temp dir, cleanup failures propagated, byte-safe status-marker split, Retry-After via capped `-D` dump); idle timeout stays 300s between chunks (slow-drip residual documented in file header) |
| `src/tools/tools.blood` | from spec | `docs/SPEC-motor.md` §§3.1-3.3 (read/write/edit contracts and renders) |
| `src/tools/bash.blood` | from spec | `docs/SPEC-motor.md` §3.4 (bash render markers, non-zero exit not an error) via `std.sys.spawn_io` per `docs/REVIEW-2026-12-26.md` |
| `src/session/session.blood` | from spec | `docs/SPEC-motor.md` §4.1, §4.5 (header key set, project key and segment encoding, one JSON event per line, fsync per append); phase 3: v4 header/generation (`session.v4.jsonl[.zstd]`), zstd framing per `docs/SESSION-COMPAT.md` §4/spike (header own frame, one checksummed frame per append batch, `push`/`finish_reuse`/`reset`, `content_size: .None`), mode switch `DSH_BLOOD_SESSION_COMPRESSION=zstd\|none` default zstd, suffix never mixed in one session dir |
| `src/agent/agent.blood` | from spec | `docs/SPEC-motor.md` §2.1 (minimum loop event vocabulary and emission order), §2.1 loop invariants (tools in model order after the assistant message settles); phase 3 payload shapes pinned to installed v4 types in `@deepseek-ai/dsh-session`/`dsh-llm` (whole UserMessage, model source on assistant messages, compact `AssistantStreamRecord`s, ToolResultMessage, `request/header` EpochHeader snapshot announcing tools, 1-based turn/step); phase 4 approval policy (`ApprovalPolicy` allow_all/reject_all/client modes, `consult_approval` client-mode `session/request_permission` exchange, `dispatch_with_policy`, `run_once_with_policy` returning the evolved policy) per `docs/REVIEW-code-2026-12-26.md` finding 24 |
| `benchmarks/verify-session-compat.mjs` | from spec | adapted from the Phase-3 spike `/tmp/bloodtest/zstd-spike/official-test.mjs` (technique from `docs/SESSION-COMPAT.md` spike appendix): drives the Blood `compat fixture` test via `DSH_BLOOD_COMPAT_OUT`, then opens the result with the installed official `JsonlSessionPersistence` (format v4, `DSH_PKG_DIR` overridable) asserting list/stat/read and event shapes |
| `src/app/main.blood` | from spec | `docs/ARCHITECTURE.md` §§1, 5 phase 1 (CLI entrypoint, `--version`/`doctor`/`print`, API key from environment only); phase 2 adds the `acp` dispatch arm; phase 3 doctor line reports the session compression mode (no secrets); phase 4 named permissive CLI policy `PRINT_POLICY_MODE = "allow_all"` (CTO decision: print keeps allow-all explicitly, ACP uses the client-mediated policy) |
| `src/app/acp.blood` | from spec | ACP wire shapes and semantics from `packages/acp/acp/src/index.ts` (method set, initialize/session responses, `sessionCapabilities`, one-shot permission options), `session.ts` (one in-flight prompt per session, updates drained before the prompt settles, `session/cancel` notification), `updates.ts` (committed `agent_message_chunk`/`agent_thought_chunk`/`tool_call`/`tool_call_update` projections), `codec.ts` (lossy turn-end to stop-reason map), `model-control.ts` (`model` select config option), and `packages/subagent/subagent-acp/src/run.ts` (driver expectations: protocol version 1, no client capabilities, text-only prompt blocks, stdin EOF quiesce) @ `6d4d98f`; method names and protocol version from `@agentclientprotocol/sdk` 1.4.0 (`AGENT_METHODS`/`CLIENT_METHODS`, `PROTOCOL_VERSION = 1`). Phase-2 limits: sequential loop (cancel cannot abort an in-flight curl call; no transport cancel seam), committed updates replayed from the session log after the turn, no multi-turn history, no MCP mounts, `session/list` covers this connection only; phase 2.5 replay decodes the v4 session shapes emitted by `src/agent/agent.blood` (compact `*-chunks` stream records with `texts`/`args`, ToolResultMessage with `toolCallId`/`source.callId`/`isError` on the message, `turn/end` reason `{kind}` mapped by the same lossy codec, `blocked` -> `end_turn`), with legacy phase-1 shapes as graceful fallback and missing fields skipped, never fatal; phase 4 wires the client-mediated approval policy as the server default, the shared single stdin buffer in `run_loop` (one line dispatched at a time so permission responses/cancels pipelined after a prompt are consumed by the consult), `session/cancel` flag semantics, and stopReason `cancelled` |
