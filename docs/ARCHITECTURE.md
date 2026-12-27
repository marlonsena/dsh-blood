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
  Transport is an interface (curl subprocess via the `spawn_io` seam in
  phase 1, section 2) so a native implementation later changes one package,
  not the loop.
- `tools` — one file per tool behind a common contract
  (`name, description, input schema, run(input, ctx) -> result`). Phase 1:
  `read`, `write`, `edit`, `bash` only. Bash runs through the `spawn_io`
  seam (`std.sys.spawn_io` / `IoChild`, section 2) with a budget object
  (timeout, output cap): `read_stdout_within` reads incrementally so partial
  stdout survives a timeout, which `Process.run` capture-to-completion
  cannot do. The rest are plain `std.fs` operations with path confinement
  to the workspace root. No tool knows about the provider.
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
No package imports `app`. Blood stdlib used: `std.json`, `std.sys`
(`spawn_io` / `IoChild` in `std/sys.blood`, section 2),
`std.compress.zstd` (section 3), `std.text`/`std.buf` for SSE buffering.

## 2. Transport decision: DeepSeek HTTPS/SSE

Options considered:

| Criterion | curl subprocess (streaming) | Blood native TLS (`pkg/tls` + `pkg/http`) | FFI to OpenSSL/libcurl |
|---|---|---|---|
| Secret hygiene | Key in a private 0600 temp config file (`-K <path>`), body in a private 0600 temp file referenced from that config; argv carries only file paths and flags. Child env is a whitelist (`Some(env)`) without `DEEPSEEK_API_KEY`. Key on stdin via `-K -` is impossible together with a body on stdin: one stdin, two consumers. | Key in process memory only; cleanest in theory. | Key in memory; FFI string handling in Blood is new surface to audit. |
| Streaming flush | `curl -N` (no buffer) over a pipe, spawned via `std.sys.spawn_io`; stdout read incrementally with `read_stdout_within` and fed to the SSE parser as bytes, not line-buffered text. Known-good SSE behavior. | `pkg/http/sse.blood` has a parser and request-string builder with tests, but no live SSE-over-TLS client path to a real endpoint is built yet. | Streaming callbacks across FFI; most code to write and debug. |
| Error semantics | curl exit codes + stderr are coarse; HTTP status comes from a `-w` trailing marker appended to stdout (carries only `http_code`, so `Retry-After` is not captured in phase 1). Mappable, but lossy. | Typed errors from `pkg/http`; best long-term. | libcurl error buffer per handle; good, but FFI lifecycle (easy handle cleanup on cancel) is fiddly. |
| Security posture | System curl uses the OS trust store and a maintained TLS stack (OpenSSL 3.x). No unaudited crypto in our binary. Dependency is a ubiquitous system binary; absence is a clear startup error. | `pkg/tls` is functional but unaudited; Blood `SECURITY.md` guidance says terminate TLS externally or link an audited native library in production. Shipping this in a repo that may go public is the wrong default. | Audited TLS, but linking via FFI in a 0.0.24 toolchain is the largest unknown; build portability (dev machines without libcurl headers) suffers. |

Decision for phase 1: curl subprocess streaming, following the Bloodborne
precedent.

- Spawn `/usr/bin/curl` (resolved once at startup; fail early with a clear
  error if missing) through the `spawn_io` seam in `std/sys.blood`:
  `std.sys.spawn_io(cmd, SpawnOptions.piped())` returns an `IoChild` whose
  `read_stdout_within` reads the pipe incrementally. Not `Process.run` /
  capture batch, which buffers to completion, has no stdin field, and loses
  partial output on timeout.
- Secret hygiene as implemented: the `curl -K` config file (containing the
  `Authorization` header) and the request body file (`data-binary
  "@<path>"`) live in a private 0700 temp dir as 0600 files, removed after
  the attempt; argv carries only the config path and flags, never the key
  or the body. The child environment is `Some(whitelist)` built from the
  parent env (`PATH`, `HOME`, `TMPDIR`, `LANG`, `LC_*`, `SSL_CERT_FILE`,
  `SSL_CERT_DIR`, `XDG_CACHE_HOME`) with `DEEPSEEK_API_KEY` explicitly
  excluded: `env = .None` would inherit the parent env and leak the key via
  `/proc/<pid>/environ`. The key is read from `DEEPSEEK_API_KEY` in the
  parent only. Tradeoff accepted in phase 1: the secret touches disk
  briefly (0600, private dir), because stdin cannot carry both the config
  and the body.
- Flags: `-sS -N`, stream response to stdout; HTTP status via a `-w`
  trailing marker (`__DSH_BLOOD_HTTP__:%{http_code}`) appended to the
  stdout stream and split off by the parser, so 4xx/5xx bodies still parse
  as provider errors instead of looking like an empty stream. Known
  limitation: the marker carries only `http_code`, so the `Retry-After`
  response header is not captured in phase 1 and provider retry-after
  delays are unavailable. Phase-2 fix: curl `-D` header dump to a file in
  the same private temp dir, parsed for `Retry-After` per request.
- The provider package reads stdout incrementally as bytes via
  `read_stdout_within`, feeds chunks to the byte-oriented SSE parser in
  `wire` (events spanning reads and multi-byte UTF-8 split across reads
  must survive; never line-buffered text decoding), and treats EOF without
  `[DONE]`/finish as truncation error (per spec semantics), aborting the
  child (`IoChild.abort`) on cancel/timeout.
- Retry policy (429/5xx, transport reset) lives in `ai/provider-deepseek`,
  not in curl flags, so semantics stay identical when transport changes.
- Windows is out of scope for this transport in phase 1: `/usr/bin/curl`
  is a POSIX path, and Blood Windows launches run `.exe`/`.com` via
  CreateProcessW with experimental support upstream. No Windows curl
  resolution, signal, or `MAX_PATH` story exists yet.

Migration path: the `Transport` interface in `ai/provider-deepseek` is the
seam. When `pkg/tls` gains an audit (or per Blood guidance an audited
native lib is linked), replace the curl implementation with a native
client without touching `wire`, `agent`, or `tools`. Budget this as new
work, not a drop-in swap: `pkg/http` today provides an SSE parser and a
request-string builder, not a wired live client. FFI to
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

Decision (phase 1, as implemented in `src/session/`): plain append-only
JSONL on a dedicated root (`DSH_BLOOD_SESSION_ROOT`, else
`~/.dsh-blood/sessions`), with NO official-DSH compatibility claim. Header
and envelope fields follow SPEC-motor section 4.1 where cheap (strict
header key set: `type`, `version`, `id`, `createdAt`, `isSeeded`,
`delegationDepth`, optional absolute `cwd`; per-event `type`/`seq`/`time`/
`data` plus surface fields), so a later migration is deliberate, not free:
DSH refuses unknown header keys, and fields outside the DSH key set would
make phase 3 a rewrite plus converter, not an additive extension.

- One JSON object per line, appended and flushed per event (line-buffered;
  no fsync per event in phase 1, fsync on turn end). Plain JSONL on the
  dedicated root can be inspected with `bjq`, tailed, and recovered
  line-by-line after a crash, which matters more than size while the
  format is moving. The dedicated root is load-bearing: a default
  zstd-configured DSH backend rejects any plain `.jsonl` artifact in its
  root (filename-suffix check before body decode; one plain file poisons
  root-wide listing), so phase-1 files must never land in the default
  root. Official DSH can read them only when pointed at the dedicated
  root with a `compression: none` profile (`docs/SESSION-COMPAT.md` §2.2).
- Session root placement: keep the root on the native Linux filesystem
  (`/home/...`). POSIX `flock` on `session.lock` is not reliable on a
  WSL2 `/mnt/c` (9p/drvfs) root; a root there risks silent lock failure.

What DSH-compatible zstd writing actually requires (phase 3, per
`docs/SESSION-COMPAT.md` §2.1): concatenated independent zstd frames,
header line in its own frame, first event batch as a second frame, then
one frame per durable append batch, checksum flag on every frame
(`ZSTD_c_checksumFlag = 1`, xxHash64 low 32 bits). NOT one frame per
generation: a single long-lived streaming frame is unreadable mid-flight,
since DSH treats an incomplete final frame as a torn tail and truncates
it on repair. Phase 3 therefore adds (a) a DSH-compatible reader (decode
DSH JSONL+zstd, including generations) and (b) real zstd writing via
`std.compress.zstd` `Encoder`: `push` + `finish` for the header frame,
then per batch `reset` + `push` + `finish` (checksum on by default,
`content_size: .None`, file fsync per batch and directory fsync on
create), with a converter between plain phase-1 files and zstd frames.
Interop must be proven by decoding a Blood-written sample with the
reference `zstd` binary and opening it with official DSH before any
compressed mode is default.

Open decision (blocks the phase-3 compat writer): version skew. The
checkout this spec was extracted from is session format v2
(`SESSION_FORMAT_VERSION = 2`), but the DSH installed on this machine
writes v4 (1122 of 1289 sampled live artifacts; header key sets identical,
v4 adds `system/message`/`developer/message` surface types). Pick the
acceptance oracle (v2 checkout vs installed v4) before writing the compat
writer; a v2 reader hard-refuses v4 files, and v2-into-v4 migration-on-read
is observed but unverified (`docs/SESSION-COMPAT.md` §5.1).

Non-goal for phase 1: resuming a DSH-written session file, and any claim
that official DSH can resume a phase-1 file under its default profile.
Resume of our own JSONL is required; cross-resume arrives with the phase 3
reader (and, for writing, option (b) above).

## 4. Subagent seam (ACP)

Goal: the compiled Blood binary can be spawned by official DSH drivers as
a subprocess agent speaking ACP over stdio, the same seam
`packages/subagent/subagent-acp` + `packages/acp` define on the DSH side.
The protocol below is the real one from SPEC-motor section 5, not an
invented subset; an implementation against any other method or capability
shape fails the official driver's handshake.

- Binary mode: `dsh-blood acp` (chosen in `app`). Stdout is reserved for
  JSON-RPC messages only, one framed message per line (newline-delimited
  JSON). All logs go to stderr. No banners, no prompts on stdout, ever.
- Loop: read line, parse JSON-RPC (`jsonrpc: "2.0"`, `id`, `method`,
  `params`), dispatch to a handler table in `agent`/`app`, write the
  response line, flush immediately. Unknown method: standard
  method-not-found error, never a crash. Malformed line: parse error
  response if an id is recoverable, else log to stderr and continue.
- Lifecycle (exact method set per SPEC-motor section 5): the driver first
  sends `initialize` with `{protocolVersion, clientCapabilities: {}}` (no
  optional client capabilities: the child self-serves filesystem and
  terminal in its own process). The server replies `{protocolVersion,
  agentInfo, agentCapabilities: {mcpCapabilities, promptCapabilities,
  sessionCapabilities: {close, list, resume}}, authMethods: []}`;
  `authenticate` is a no-op. Sessions are `session/new`
  (`{cwd, mcpServers: []}` -> `{sessionId, configOptions}`),
  `session/list`, `session/resume` (refuses subagent-origin or parented
  persisted sessions and cwd mismatch), `session/close`, and
  `session/setConfigOption`. Prompt turns are `session/prompt` (one prompt
  in flight per session; a second is `invalidParams`) ending in
  `{stopReason}` through the lossy codec (`completed` -> `end_turn`,
  `max-tokens` -> `max_tokens`, `interrupted` -> `cancelled`, while
  `aborted`/`blocked`/`error` also collapse to `end_turn`; `cancelled` is
  reserved for explicit cancel and disposal).
- Updates are derived from committed session events only, never live
  deltas: the server subscribes to `session/event` and translates durable
  events into `session/update` notifications (`agent_message_chunk`,
  `agent_thought_chunk`, `tool_call`, `tool_call_update`,
  `usage_update`). Nothing reaches the ACP client that is not already in
  the session log (model-visible implies logged, applied to the seam).
- Permissions: `session/request_permission` travels over the same pipe.
  When Blood drives ACP children (the `subagent-acp` client pattern), it
  answers by configured allow/reject policy (default reject, or no allow
  option, answers outcome `cancelled`); as a server it honors the driver's
  answer to any permission request it sends.
- Cancel and dispose: `session/cancel` is a best-effort notification that
  aborts the in-flight provider stream (aborts the curl child) and tool
  call; process teardown stays authoritative (close stdin, EOF grace
  6000 ms, then SIGTERM, then SIGKILL after the 3000 ms signal grace).
- Tools: in ACP mode the Blood binary executes its own tools locally
  (read/write/edit/bash in the workspace; no client-side tool execution is
  requested, matching `clientCapabilities: {}`), and tool activity is
  reported through the committed-event updates above, not live calls over
  the pipe. Phase 2 ACP scope: the method set above as server, plus the
  client pattern (spawn, initialize, new, prompt, fold
  `agent_message_chunk` text, answer permissions, cancel, dispose) for
  Blood's own children.
- Secrets: the API key still comes from the parent process environment,
  passed by the driver that spawned us, or inherited env. Never accept a
  key as a JSON-RPC param and never echo it in logs/notifications.
- A session started over ACP writes the same JSONL session file (section
  3), so ACP mode and CLI mode share one motor. ACP is a transport skin
  on `agent`, exactly like the CLI skin in `app`.

Acceptance is a scripted stdio transcript test that speaks the real
protocol above: spawn `dsh-blood acp`, `initialize` with empty client
capabilities, `session/new`, a prompt against a fake-provider build,
assert committed-event-derived `session/update` notifications and the
codec-mapped final `stopReason`, answer a `session/request_permission`
exchange, send `session/cancel` mid-stream, close stdin, assert clean
exit and a valid session file. A transcript against an invented protocol
proves nothing about interop with `subagent-acp`.

## 5. Phases 0-4

LOC estimates are Blood source lines including tests, rough by design.

### Phase 0: scaffold and toolchain (about 150 LOC)

- Repo layout per section 1, build script pinned to Blood 0.0.24 +
  clang (`BLOOD_CC`), `docs/` with this file, spec, legal. Empty packages
  compile; `app` prints version. Installer pinning is part of the build
  definition: pin the Blood installer to the 0.0.24 tag/commit and verify
  its hash before running it. Fetching unpinned `HEAD` install script and
  piping it to `sh` is a supply-chain risk this repo does not take; one
  clang version is stated everywhere (README included).
- Acceptance: clean build from scratch produces a binary under 5 MB;
  `blood test` (or project test runner) runs an empty suite green; README
  states the clang prerequisite.

### Phase 1: MVP motor (about 1,500-2,000 LOC)

- `wire`: DeepSeek request/response types, SSE parser over byte chunks.
- `ai/provider-deepseek`: curl transport (section 2), request build,
  SSE-to-event mapping, typed errors, bounded retry.
- `tools`: read, write, edit, bash (process budget, output caps).
- `session`: append-only plain JSONL writer + reader on a dedicated root
  (section 3; phase 1 makes no official-compatibility claim), DSH envelope
  fields.
- `agent`: turn loop with tool dispatch, cancellation, usage accounting.
- `app`: one-shot CLI (`dsh-blood "prompt"` and stdin prompt), config via
  env/flags, key never in argv.
- Acceptance: against the live DeepSeek API, a prompt that needs a file
  read and a bash call completes end-to-end; recorded-fixture parser tests
  cover split chunks, `[DONE]`, truncation-without-finish, and 4xx/5xx;
  tool tests cover path confinement and bash timeout/output cap; session
  file replays to the same event sequence under our own reader (phase 1
  claims no official-DSH readability); transport test audits argv +
  child environ + `/proc/<pid>/fd` and finds no key in any of them (and no
  `Retry-After` capture yet, per the phase-1 `-w` limitation in section 2).

### Phase 2: ACP subagent mode (about 400-600 LOC)

- JSON-RPC stdio loop in `app`, the real method/capability set per
  section 4 (initialize with empty client capabilities, session
  new/list/resume/close/setConfigOption/prompt/cancel,
  `session/request_permission` answering, lossy stop-reason codec),
  committed-event-derived session-update notifications.
- Acceptance: transcript test from section 4 passes; a DSH driver (or a
  harness implementing SPEC-motor section 5) drives one full turn,
  cancels one mid-stream turn, and shuts down cleanly on EOF.

### Phase 3: session compatibility and compression (about 600-900 LOC)

- DSH JSONL+zstd reader (generations per spec), resume of DSH sessions;
  zstd write mode with correct DSH framing (header own frame, one frame
  per append batch, checksum on) via `std.compress.zstd` `Encoder`
  `push`/`finish`/`reset` per batch (section 3, option (b)); converter
  CLI (`dsh-blood convert`) between plain phase-1 files and zstd frames.
  Blocked on the version-skew oracle decision in section 3 (checkout v2
  vs installed v4) for the compat writer.
- Acceptance: a golden DSH session fixture resumes and continues with an
  equivalent next-turn request; a Blood-written zstd sample decodes under
  the reference `zstd` binary and opens in official DSH (decode-equal,
  not byte-equal); plain-JSONL writing remains available behind a flag on
  the dedicated root.

### Phase 4: hardening and transport revisit (about 500-800 LOC)

- Windows support decision, currently out of scope: POSIX-only pieces are
  `/usr/bin/curl` resolution, SIGTERM/SIGKILL teardown, and the `flock`
  session lease (DSH uses a named semaphore on Windows, no lock file);
  Blood Windows launches accept only `.exe`/`.com` and upstream support is
  experimental in 0.x. State support or non-support explicitly before
  shipping, including `MAX_PATH` vs the 251-char project-key slug risk.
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
