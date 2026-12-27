# dsh-blood architecture

Blood 0.0.24 port of the DeepSeek Harness (DSH) motor. Prebuilt-style
single binaries (2-4 MB, cf. `/tmp/bloodtest/bin/{bgrep,bfd,bjq,bdu,bawk2}`),
built with clang as the C backend (`apt install clang lld` on a normal dev
machine; today `BLOOD_CC=/tmp/bloodtest/clang/...`). This document fixes
package boundaries, the HTTPS transport decision, the session format, the
subagent seam, and phases 0-4. Wire/tool/event contracts themselves come
from `docs/SPEC-motor.md` (task #2); licensing constraints from `docs/LEGAL.md`
(task #1). Where this file says "DSH envelope/event", it means the field
names and shapes in that spec, not its file layout.

## 1. Package layout

Mirror contracts, not DSH file structure. DSH is a Cordis plugin graph in
TypeScript; Blood has no plugin host in this port. Packages are Blood
namespaces composed by the app binary, so each package is a pure contract
plus a small number of implementations. One binary, no dynamic loading.

```
dsh-blood/
  src/
    wire/            DeepSeek wire types + SSE framing (parse only, no I/O)
    ai/
      provider-deepseek/  request build, SSE event mapping, errors/retry
    tools/           read, write, edit, bash (+ glob/grep later)
    session/         append-only JSONL writer/reader, envelope
    agent/           agent loop: events, turn state machine, tool dispatch
    app/             CLI entrypoint, config, ACP stdio mode
  tests/
  docs/
```

Justification per package:

- `wire` — DeepSeek request/response JSON shapes and the SSE byte stream
  grammar (`data:` lines, `[DONE]`, split-chunk buffering). Pure functions
  over `std.json` and byte slices. Isolating the grammar lets the transport
  (section 2) be swapped without touching parsing, and lets parser tests run
  against recorded fixtures with no network.
- `ai/provider-deepseek` — the only package that knows the DeepSeek API:
  builds the chat-completions request (model, messages, tool schemas,
  stream flag), consumes a `Transport` interface, maps SSE events to the
  normalized stream events the agent loop consumes (text delta, tool-call
  delta, finish reason, usage), and owns error typing and retry policy.
  Transport is an interface (`std.sys.Process`-backed curl in phase 1) so a
  native implementation later changes one package, not the loop.
- `tools` — one file per tool behind a common contract
  (`name, description, input schema, run(input, ctx) -> result`). Phase 1:
  `read`, `write`, `edit`, `bash` only. Bash runs through
  `std.sys.process` (`std.sys.Process.run` / capture batch) with a budget
  object (timeout, output cap); the rest are plain `std.fs` operations with
  path confinement to the workspace root. No tool knows about the provider.
- `session` — the append-only writer/reader (section 3). Owns the envelope
  fields, sequencing, and flush/fsync policy. The agent loop emits events;
  `session` decides how they hit disk. A reader exists from phase 1 for
  resume tests, even before DSH-compatible reading.
- `agent` — the motor proper: turn loop (build messages, call provider,
  stream events, dispatch tool calls, append results, repeat until finish
  or budget), the `SessionEventMap`-shaped event stream from the spec, and
  cancellation. Depends on `wire`, `ai`, `tools`, `session` contracts only.
  This is the package tested headlessly with a fake provider.
- `app` — the only binary target. Parses flags/env (`DEEPSEEK_API_KEY` from
  environment, never a flag), wires concrete implementations (curl
  transport, real file tools, session path under the workspace), and picks
  the mode: interactive one-shot CLI (phase 1) or ACP stdio server
  (section 4). Keeping wiring here means every lower package stays testable
  without process or network access.

Dependencies point one way: `app -> agent -> {ai, tools, session} -> wire`.
No package imports `app`. Blood stdlib used: `std.json`, `std.sys.process`,
`std.compress.zstd` (section 3), `std.text`/`std.buf` for SSE buffering.

## 2. Transport decision: DeepSeek HTTPS/SSE

Options considered:

| Criterion | curl subprocess (streaming) | Blood native TLS (`pkg/tls` + `pkg/http`) | FFI to OpenSSL/libcurl |
|---|---|---|---|
| Secret hygiene | Key on stdin via config/env file descriptor; argv carries only URL and flags. Precedent: Bloodborne. `ps` shows no secret. | Key in process memory only; cleanest in theory. | Key in memory; FFI string handling in Blood is new surface to audit. |
| Streaming flush | `curl -N` (no buffer) over a pipe; read line-by-line. Known-good SSE behavior. | `pkg/http/sse.blood` exists with tests, but end-to-end SSE-over-TLS against a live API is unproven here. | Streaming callbacks across FFI; most code to write and debug. |
| Error semantics | curl exit codes + stderr are coarse; HTTP status needs `-w` plumbing. Mappable, but lossy. | Typed errors from `pkg/http`; best long-term. | libcurl error buffer per handle; good, but FFI lifecycle (easy handle cleanup on cancel) is fiddly. |
| Security posture | System curl uses the OS trust store and a maintained TLS stack (OpenSSL 3.x). No unaudited crypto in our binary. Dependency is a ubiquitous system binary; absence is a clear startup error. | `pkg/tls` is functional but unaudited; Blood `SECURITY.md` guidance says terminate TLS externally or link an audited native library in production. Shipping this in a repo that may go public is the wrong default. | Audited TLS, but linking via FFI in a 0.0.24 toolchain is the largest unknown; build portability (dev machines without libcurl headers) suffers. |

Decision for phase 1: curl subprocess streaming, following the Bloodborne
precedent.

- Spawn `/usr/bin/curl` (resolved once at startup; fail early with a clear
  error if missing) via `std.sys.process` with pipes for stdin/stdout.
- Request body and the `Authorization` header go through stdin-fed curl
  config (`-K -`, with `header = "Authorization: Bearer ..."` and
  `data-binary @-` semantics arranged so the key is never in argv, never in
  the process environment of the child beyond the pipe, and never written
  to disk). The key is read from `DEEPSEEK_API_KEY` in the parent only.
- Flags: `-sS -N --no-buffer`, stream response to stdout; capture HTTP
  status via `-w` to a side channel (fd/file) so 4xx/5xx bodies still parse
  as provider errors instead of looking like an empty stream.
- The provider package reads stdout line-by-line, feeds complete SSE events
  to `wire`, and treats EOF without `[DONE]`/finish as truncation error
  (per spec semantics), killing the child on cancel/timeout.
- Retry policy (429/5xx, transport reset) lives in `ai/provider-deepseek`,
  not in curl flags, so semantics stay identical when transport changes.

Migration path: the `Transport` interface in `ai/provider-deepseek` is the
seam. When `pkg/tls` gains an audit (or per Blood guidance an audited
native lib is linked), swap the curl implementation for a native
`pkg/http` client without touching `wire`, `agent`, or `tools`. FFI to
libcurl is kept as fallback only if native TLS stalls but curl subprocess
becomes a measured bottleneck. Revisit at phase 4 with recorded reasons.

## 3. Session format

Verified: Blood 0.0.24 ships a pure-Blood zstd in `std.compress.zstd`
(`/tmp/bloodtest/blood-repo/std/compress/zstd.blood`): one-shot
`compress`/`decompress` plus a streaming `Encoder` (`push`/`flush`/`finish`)
and bounded `Decoder`, RFC 8878 frames, checksum on by default. So zstd
itself is not a blocker. DSH's JSONL v2 framing/generation semantics are
the blocker: task #2 is still extracting them, and guessing them now would
bake in a format we then have to migrate.

Decision: phase 1 writes a new append-only JSONL format that reuses DSH
envelope field names where cheap (event type, role/content shape, tool
call/result linkage, timestamps, model/usage fields). Concretely:

- One JSON object per line, appended and flushed per event (line-buffered;
  no fsync per event in phase 1, fsync on turn end).
- Header line first: format name/version, session id, workspace root,
  model, client version. Every later line carries the cheap envelope
  fields from the spec; unknown-to-Blood fields are simply absent in
  phase 1, never invented.
- No compression in phase 1. Plain JSONL can be inspected with `bjq`,
  tailed, and recovered line-by-line after a crash, which matters more
  than size while the format is moving.

Tradeoff: we give up byte-level DSH compatibility and zstd size in
phase 1. We gain a format we fully control, trivial crash recovery, and a
free migration window: once envelope fields stabilize, phase 3 adds
(a) a DSH-compatible reader (decode DSH JSONL+zstd, including generations)
and (b) an optional zstd mode for our own files using
`std.compress.zstd.Encoder` streaming (one frame per generation/chunk, not
one frame per line: per-line frames waste more than they save and break
streaming append). Interop must be proven against the reference `zstd`
binary (present on this machine, 1.5.5) with round-trip tests before any
compressed mode is default.

Non-goal for phase 1: resuming a DSH-written session file. Resume of our
own JSONL is required; cross-resume arrives with the phase 3 reader.

## 4. Subagent seam (ACP)

Goal: the compiled Blood binary can be spawned by official DSH drivers as
a subprocess agent speaking ACP over stdio, the same seam
`packages/subagent/subagent-acp` + `packages/acp` define on the DSH side
(task #2 extracts the exact method set). Designed from the Blood side:

- Binary mode: `dsh-blood acp` (chosen in `app`). Stdout is reserved for
  JSON-RPC messages only, one framed message per line (newline-delimited
  JSON). All logs go to stderr. No banners, no prompts on stdout, ever.
- Loop: read line, parse JSON-RPC (`jsonrpc: "2.0"`, `id`, `method`,
  `params`), dispatch to a handler table in `agent`/`app`, write the
  response line, flush immediately. Unknown method: standard
  method-not-found error, never a crash. Malformed line: parse error
  response if an id is recoverable, else log to stderr and continue.
- Lifecycle mapping (exact method names per spec): initialize/handshake
  first (capabilities: tools supported, session resume yes/no), then
  session create/load, then prompt turns. Each prompt turn runs the normal
  agent loop and streams notifications back (text deltas, tool-call
  start/result, finish) as ACP session updates; the turn ends with a
  result carrying stop reason and usage. Cancel notification aborts the
  in-flight provider stream (kills the curl child) and tool call.
- Tools: in ACP mode the Blood binary still executes its own tools
  locally (read/write/edit/bash in the workspace); tool *activity* is
  reported as notifications, matching this seam's precedent. If the
  driver's protocol expects client-side tool calls over the same pipe,
  that is a protocol-level addition decided from the spec's method list,
  not a phase 1 assumption. Phase 1 ACP scope: handshake, one session,
  prompt turns with streamed updates, cancel, clean EOF shutdown.
- Secrets: the API key still comes from the parent process environment,
  passed by the driver that spawned us, or inherited env. Never accept a
  key as a JSON-RPC param and never echo it in logs/notifications.
- A session started over ACP writes the same JSONL session file (section
  3), so ACP mode and CLI mode share one motor. ACP is a transport skin
  on `agent`, exactly like the CLI skin in `app`.

Acceptance is a scripted stdio transcript test: spawn `dsh-blood acp`,
handshake, send a prompt with a fake-provider build, assert streamed
notifications and final result, send cancel mid-stream, close stdin, assert
clean exit and a valid session file.

## 5. Phases 0-4

LOC estimates are Blood source lines including tests, rough by design.

### Phase 0: scaffold and toolchain (about 150 LOC)

- Repo layout per section 1, build script pinned to Blood 0.0.24 +
  clang (`BLOOD_CC`), `docs/` with this file, spec, legal. Empty packages
  compile; `app` prints version.
- Acceptance: clean build from scratch produces a binary under 5 MB;
  `blood test` (or project test runner) runs an empty suite green; README
  states the clang prerequisite.

### Phase 1: MVP motor (about 1,500-2,000 LOC)

- `wire`: DeepSeek request/response types, SSE parser over byte chunks.
- `ai/provider-deepseek`: curl transport (section 2), request build,
  SSE-to-event mapping, typed errors, bounded retry.
- `tools`: read, write, edit, bash (process budget, output caps).
- `session`: append-only JSONL writer + reader, DSH envelope fields.
- `agent`: turn loop with tool dispatch, cancellation, usage accounting.
- `app`: one-shot CLI (`dsh-blood "prompt"` and stdin prompt), config via
  env/flags, key never in argv.
- Acceptance: against the live DeepSeek API, a prompt that needs a file
  read and a bash call completes end-to-end; recorded-fixture parser tests
  cover split chunks, `[DONE]`, truncation-without-finish, and 4xx/5xx;
  tool tests cover path confinement and bash timeout/output cap; session
  file replays to the same event sequence; `ps`-visible argv contains no
  key (asserted in a transport test).

### Phase 2: ACP subagent mode (about 400-600 LOC)

- JSON-RPC stdio loop in `app`, handshake/session/prompt/cancel per
  section 4, streamed session-update notifications.
- Acceptance: transcript test from section 4 passes; a DSH driver (or a
  transcript-equivalent harness) drives one full turn, cancels one
  mid-stream turn, and shuts down cleanly on EOF.

### Phase 3: session compatibility and compression (about 600-900 LOC)

- DSH JSONL+zstd reader (generations per spec), resume of DSH sessions;
  optional zstd write mode via `std.compress.zstd` streaming encoder;
  converter CLI (`dsh-blood convert`) between formats.
- Acceptance: a golden DSH session fixture resumes and continues with an
  equivalent next-turn request; zstd round-trip matches reference `zstd`
  bytes semantically (decode-equal, not byte-equal); plain-JSONL writing
  remains available behind a flag.

### Phase 4: hardening and transport revisit (about 500-800 LOC)

- Prompt/tool-result size budgets, permission prompts surface in CLI/ACP,
  `pkg/watch`-based file-change events if the spec requires them,
  structured logging to stderr, crash-recovery tests (kill -9 mid-turn,
  resume from last complete line).
- Transport decision revisited with data: keep curl, move to native
  `pkg/tls`/`pkg/http` if audited, or FFI libcurl; record the decision and
  migration cost in this file.
- Acceptance: kill-mid-turn recovery test passes; a public-repo readiness
  checklist (no secrets in fixtures/logs, legal notices in place,
  `SECURITY.md` note on TLS posture) is green.

Total to a hardened phase 4: roughly 3,200-4,400 LOC. Phase 1 is the
commit point: everything after it is compatibility and hardening on a
working motor.
