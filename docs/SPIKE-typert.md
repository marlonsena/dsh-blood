# SPIKE: official DSH GUI against a Blood backend over Typert

Research only. Question: can the official DSH web GUI (built from
`/home/marlon/deepseek-harness`, `apps/web` + `packages/client/*`) talk directly
to the Blood process (`/home/marlon/dsh-blood`, currently ACP subprocess only),
instead of to a Node/Cordis host? Phase 1 constraint: the GUI build stays a
TS/Vite sidecar artifact; this spike only assesses serving the built assets
and the wire protocol from the Blood process.

## Verdict

Implement the minimal Typert subset in Blood (section 3): 12 unary endpoints
(including the internal `$events/result`), 4 logical streams, 7 forwarded
event keys, plus static boot serving and the cookie auth fence. Budget
3,500 to 5,000 Blood LOC. Full endpoint parity is not a protocol project:
8,000 to 13,000 LOC on top of product subsystems Blood does not have
(settings, credentials, presets, goals). Gate the work on two proofs first
(section 6): boot the prebuilt bundle against a stub host, and prove a
resumable/background agent loop in Blood. If the second proof fails, fall
back to a Node shim that reuses the upstream gateway and generated codecs,
with Blood behind ACP; if the deployment constraint is "Blood owns HTTP",
fall back to a Blood-native SSE UI and drop the official GUI.

## 1. Protocol summary

Three carriers, all JSON text. No binary frames anywhere: the mux server
closes binary messages with code 1003 and invalid requests with 1008
(`packages/api/gateway/src/stream-server.ts:116-126`).

### 1.1 Unary RPC over HTTP

One POST per call: `POST /api/<namespace>/<method>` with content type
`application/json` (`packages/client/connection/src/rpc-host.ts:209-254`).
Request body is the Connection envelope
(`packages/client/connection/src/rpc.ts:61-66`):

```json
{"type":"client-request","rpcId":"<caller-minted>","method":"session/prompt","payload":{"args":{...}}}
```

`payload` is always `{args: {<named wire fields>}}`; the gateway client
builds it from the generated descriptor, dropping the trailing `signal`
parameter (`packages/api/gateway/src/client/index.ts:443,494-521`).
Response:

```json
{"type":"server-response","rpcId":"<echoed>","result":{"ok":true,"value":...}}
{"type":"server-response","rpcId":"<echoed>","result":{"ok":false,"error":{"code":"session/...","message":"...","details":{}}}}
```

Business errors cross as `RemoteError` with a stable `<domain>/<reason>`
code (`packages/typert/protocol/src/remote-error.ts`,
`packages/api/gateway/src/remote-error-codes.ts`); carrier failures fold to
`gateway/internal`, caller abort to `gateway/cancelled`, bad arguments to
`gateway/bad-request` with `issues`. The client face turns every carrier
failure into `{ok:false}` instead of rejecting; only assembly faults
(wrong arity, unmounted method) reject locally (gateway `README.md:46`).

### 1.2 Streams over one WebSocket mux

`GET /api/remote.mux` upgrade (`REMOTE_STREAM_MUX_PATH`,
`packages/api/gateway/src/stream-protocol.ts:6`), registered by the gateway
on the shared webserver (`packages/api/gateway/src/index.ts:205-229`).
One socket carries many logical streams, each with a client-minted
`streamId` (`stream-protocol.ts:242-263`):

```json
{"type":"open","streamId":"s1","endpoint":"session/follow","payload":{"args":{"request":{...}}}}
{"type":"cancel","streamId":"s1"}
{"type":"item","streamId":"s1","value":...}
{"type":"item","streamId":"s1"}            // value may be absent (unit item)
{"type":"end","streamId":"s1"}
{"type":"error","streamId":"s1","error":{"code":"...","message":"...","details":{}}}
```

Server rules worth copying exactly (`stream-server.ts`): sends are
serialized through one write chain per socket (187-199); unknown stream
cancel is a no-op (136-138); duplicate `streamId` is a protocol error
closing the socket (140-142); socket close aborts every active stream
(128-132); an error frame that fails to encode closes the socket with 1011
(171-175). Heartbeat is WS Ping control frames at `websocketHeartbeatIntervalMs`,
default 2000 ms; one missed Pong doubles the debt and the second miss
terminates the socket (`stream-server.ts:22,75-94`; `index.ts:116-122`).
There is no application-level keepalive frame.

On the client, `$stream()` spans physical generations: one immediate retry,
then it waits for the next Connection generation, annotating items with the
generation number. Journal streams add follow-before-page opening, cursor
replay and gap repair; snapshot streams add baseline-then-delta semantics
(gateway `README.md:50`). The server obligation is narrow: honor the
request cursor (`throughSeq`, ranges) and re-emit a baseline on each new
generation. Replay and gap detection live in the client
(`packages/api/gateway/src/client/journal-stream.ts`,
`packages/api/session-controller/src/client/transport.ts:110-239`).

### 1.3 Forwarded host events: the `$events` stream and `$events/result`

Approvals and most live pushes do not ride a named endpoint. The gateway
reserves a logical stream `$events` and a unary endpoint `$events/result`
(`stream-protocol.ts:8-12`). The `$events` stream's first item is
`{"type":"ready","clientId":"...","host":{"home":"..."}}`; after that,
four frame types (`stream-protocol.ts:32-70`):

- `emit`: one-way notification, `{"type":"emit","event":"<name>","args":[...]}`. Not replayed after reconnect.
- `waterfall`: agent-scoped request needing a client answer,
  `{"type":"waterfall","event":"...","eventId":"...","agentId":"...","request":{...JSON fields...}}`.
  The Host `agent` object and `AbortSignal` are stripped before the wire
  (`projectRemoteEventRequest`, `stream-protocol.ts:145-172`).
- `cancel`: the pending waterfall was aborted host-side; same `eventId`.

The client answers a waterfall through the unary `$events/result` RPC with
`{clientId, eventId, outcome}`, where outcome is `{"kind":"next"}` (delegate
to the next listener), `{"kind":"result","value":...}`, or
`{"kind":"rejected","error":{name,message,code?,details?}}`
(`stream-protocol.ts:86-137`). Pending waterfalls keep their `eventId`
across reconnect generations; emits do not (gateway `README.md:52,74`).

The application's forwarded set is one allowlist
(`packages/api/remotes/src/remote-events.ts:16-35`): 18 keys, 16 `emit` and
2 `waterfall` (`approval/request`, `user-questions/request`). A Blood host
implements the same frames with its own selection; the client only cares
about keys its plugins subscribed to.

### 1.4 Typert: descriptors, generated codecs, lookups

Business methods are marked `@Remote` or `@RemoteScope(key)` on a
`TypertRemoteService` subclass bound to a wire namespace
(`packages/typert/protocol/src/index.ts`, gateway `README.md:27`). The
generator (`packages/typert/generator`) runs a TypeScript analysis per
package face and emits, per package, a `./typert` artifact: zod v4 schemas
for every parameter/result type plus `InvocationDescriptor` records
(`descriptor` shape: `packages/typert/protocol/src/types.ts:255-296`).
The loader imports each package's `./typert` export and rejects non-strict
codecs (`packages/typert/loader/src/index.ts:190-274`); the registry
(`packages/typert/registry/src/service.ts`) stores descriptors by
`<namespace>/<method>` endpoint and by stable generated `id`.

Two codec modes exist (`types.ts:221-230`):

- `strict`: generated zod schema with `.parse()`. The gateway validates
  arguments and results (and every stream item) with it; the client face
  validates again before application code sees a value. Only strict
  contributions can mount on the client (gateway `README.md:73`).
- `src-json`: weak fallback parsed from source parameter names, JSON-safety
  only. Host-side development path; never reaches the browser.

Host objects that cannot cross the wire (an `Agent`, a session-scoped
`Context`) travel as lookup/context wire identities resolved host-side
(`types.ts:326-419`): by the time a payload reaches Blood, parameters are
plain JSON (`agentId` strings, ids, records). A final `signal: AbortSignal`
parameter is injected by the gateway, never a wire field
(`types.ts:287-291`).

Consequence for Blood: there is no codec to run. The GUI bundle already
contains the generated client face and its zod schemas; Blood must emit
byte-compatible JSON shapes (exact key sets matter because both sides
parse with strict schemas and the protocol layer uses exact-key checks,
e.g. `stream-protocol.ts:338-341`). Validation is a conformance obligation,
not a runtime component.

### 1.5 Versioning

There is no wire version field. The endpoint string `<namespace>/<method>`,
the generated descriptor `id`, and the session log format version are the
versioning surfaces. Pre-stable API policy is explicit in the repo
`AGENTS.md` ("Public APIs are pre-stable; update every consumer"). Drift
example on this machine: the checkout writes `SESSION_FORMAT_VERSION = 2`
while the installed package writes v4, with different event vocabularies
(see `/home/marlon/dsh-blood/docs/SESSION-COMPAT.md` section 1.3). Blood
already writes v2 lines (`src/session/session.blood:177-225`), matching
the checkout GUI. Any GUI bundle rebuild from a newer checkout must be
re-verified against the Blood emitters.

### 1.6 Auth and browser trust

Every `/api` request and the mux upgrade pass two gates
(`packages/client/connection/src/rpc-host.ts:96-100`):

1. Host/Origin fence: `Host` must be loopback or a configured trusted
   authority, else 403 (`api-request-trust.ts`, config in
   `packages/client/connection/src/index.ts:70-91`).
2. Browser auth: a signed cookie. The process prints a launch URL
   `/?token=<32 random bytes, base64url>`; the first GET exchanges it for a
   303 to `/` plus `Set-Cookie: dsh-auth-<sha256(authority)> =
   v1.<payload>.<hmac-sha256>` with `HttpOnly; SameSite=Strict`, 30 days
   default; the signing secret persists in the credentials store
   (`packages/client/connection/src/browser-auth.ts:180-313`).

Browsers cannot set `Authorization` on a WebSocket upgrade, so the cookie
is the mux credential; the gateway applies the same `requestRejection`
before `handleUpgrade` and answers 401/403 as a raw HTTP rejection on the
socket (`index.ts:214-220`, `stream-server.ts:213-224`). For a loopback-only
phase 1, Blood can keep gate 1 as "bind 127.0.0.1 + Host check" and gate 2
as launch token exchanged for an HMAC cookie; the format above is cheap to
copy and the GUI never inspects it.

### 1.7 Serving the GUI bundle (boot)

The Vite build is not a standalone app: `apps/web/vite.config.ts` fails
bare Vite runs because only `dsh web` injects `window.__DSH_BOOT__`. The
served index carries injected script rows: `__DSH_BOOT__` (boot manifest
with plugin entries and bundle URLs), a `__ModuleLoader__` facade, and a
`__DSH_BOOT_READY__` promise the boot kernel awaits before activating
plugins (`packages/client/web/src/boot.ts:55-95`,
`apps/web/tests/assembled-boot.ts:264-266`). Dynamic plugin bundles
(`lib/client.js` per client package) load through that module system; the
client plugin host (`cordis/request-run` events, `cordisInspect` remotes)
supports in-GUI plugin development and HMR.

For Blood phase 1 this means: serve the sidecar-built `dist` statically,
but generate/serve an index with the boot rows for exactly that bundle set
(pre-rendered at build time by the TS sidecar is acceptable and much safer
than generating a manifest in Blood). Static file serving itself is a
solved problem on the Blood side (section 4).

## 2. Method inventory

Counted from `@Remote` markers on host services, namespaces resolved from
each service binding, cross-checked against client call sites
(`ctx.remote.*`, the session-controller client, workspace-controller
client) in `packages/client/src`, `packages/api/*/src/client`.

Repo-wide there are 78 `@Remote` methods. 63 are production GUI-facing;
3 are experimental (`agentTeams`, `packages/experimental/agent-team`); 12
belong to the in-GUI plugin-development runner (`cordisInspect` /
`dynamicCordisRunner`, `packages/extensions/cordis-host-runner`) and are
dev tooling, not chat. There is no terminal wire namespace: terminal
output rides `session/follow` tool events (`terminal` catalog key is a
Cordis service, not a Remote).

| Subsystem (namespace) | Endpoints | Kind | Verdict |
|---|---:|---|---|
| `session` (session-controller) | 16: list, search, create, selectModel, modelCatalog, canOpenWorkspacePath, openWorkspacePath, rename, fork, prompt, attachment, updateQueue, cancel, page (unary); follow, control (stream) | 14 unary, 2 stream | must: 9 unary + 2 stream (section 3); nice: search, fork, attachment, canOpenWorkspacePath, openWorkspacePath |
| `workspace` (workspace-controller) | 7: create, rename, delete, insertBefore, insertSessionBefore, archiveSession (unary); follow (stream) | 6 unary, 1 stream | must: follow; nice: the 6 mutations |
| `subagents` (subagent runtime) | 3: list, prompt, interruptByParent | unary | nice (single-agent phase 1); `list`+`prompt` needed to open/drive a subagent session view |
| `goals` (goal plugin) | 6: create, edit, pause, resume, complete, clear | unary | nice; UI calls pause/resume/edit/clear directly, create/complete arrive via commands |
| `commands` (interaction) | 2: list, execute | unary | must: execute (composer slash commands such as `/goal`, `/plan` ride it; `ui-conversation` sends through it); nice: list |
| `settings` (settings-controller) | 7: describe, update, replace, mutate, canOpenAgentPresetDirectory, openSettingsDocument, openAgentPresetDirectory | unary | must: describe (settings mirror boot read); nice: the rest |
| `credentials` | 3: describe, set, unset | unary | nice (settings UI only; values never return) |
| `llm` | 3: listProviders, listConfigurableProviders, discoverModels | unary | nice (model settings UI; Blood model picker can ride `session.modelCatalog`) |
| `agentPresets` | 5: list, read, copy, select, deletePreset | unary | nice (preset settings UI) |
| `directoryPicker` | 3: pick, list, createDirectory | unary | nice (workspace creation UI; `pick` needs a native dialog host-side) |
| `fileReferences` | 1: list | unary | nice (@-mention file lookup) |
| `sessionReferenceResolver` | 1: candidates | unary | nice (@-mention session lookup) |
| `skills` | 1: list | unary | nice (skill picker) |
| `fileUploads` | 1: upload | unary | nice (file attachments; images ride `session.prompt/attachment` base64) |
| `messageFeedback` | 3: list, put, delete | unary | nice (thumbs feedback) |
| `pluginInventory` | 1: list | unary | nice (settings UI) |
| `$events` + `$events/result` (gateway internal) | 1 stream + 1 unary | internal | must (approvals, live list) |
| Forwarded events | 18 keys: 16 emit, 2 waterfall | `$events` frames | must: 7 keys (section 3); nice: the other 11 |
| `cordisInspect`/`dynamicCordisRunner` + `agentTeams` | 15 | unary | out of scope (dev runner, experimental) |

Client-side call-site evidence: 32 distinct `ctx.remote.*` endpoints are
called directly from `packages/client/*` UI packages (settings, goals,
credentials, llm, presets, feedback, commands, file upload, references),
plus the session/workspace data layer
(`packages/api/session-controller/src/client/sessions/manager.ts:372-600`,
`session.ts:249-357`, `transport.ts:120-225`;
`packages/api/workspace-controller/src/client/model.ts:86-98`) which calls
the `session.*`, `workspace.*` and `subagents.*` endpoints above. The
keyless-testing fixture host in
`packages/client/connection/src/client/fixture.ts` implements every
endpoint and both transports in-process; it is the best conformance
reference for payload shapes (its RPC switch starts at line 3540).

Payload types are dominated by `session-controller/src/types.ts` (598
lines: list/search/create/prompt/page/follow/control request and frame
types, projection baselines, queue items, jobs) and by the session event
vocabulary itself (53 known event types in the v2 log; follow frames carry
`SessionWireEvent` entries plus assistant-stream notifications). Everything
crosses as plain JSON values; branded ids are strings on the wire.

## 3. Minimal GUI-driving subset

Smallest set for chat + tools + approvals to function in the official GUI:

Unary (12 including internal):

| Endpoint | Why it is load-bearing |
|---|---|
| `session/list` | Session sidebar + manager bootstrap (`manager.ts:463`) |
| `session/create` | New chat (`manager.ts:564`); `{cwd, agentPreset?, ...}` to a Blood session |
| `session/page` | History window + load-older (`transport.ts:225`) |
| `session/prompt` | Send (queue/steer modes, content blocks, `requestId` echo) (`session.ts:249`) |
| `session/cancel` | Stop button (`session.ts:339`) |
| `session/updateQueue` | Queue edit/remove/steer (`session.ts:321`) |
| `session/rename` | Title edit (`session.ts:357`) |
| `session.selectModel` | Model picker persist (single-model stub value acceptable) |
| `session.modelCatalog` | Model picker read (`ui-model-selection`, `catalog.ts:45`) |
| `settings/describe` | Settings mirror boot read; failure degrades settings UI only |
| `commands/execute` | Slash commands in the composer (`commands/service.ts:344`) |
| `$events/result` | Waterfall answers (approvals, user questions) |

Streams (4): `session/follow` (per-session journal: baseline page, then
appended `SessionWireEvent`s and cursorless assistant-stream notifications),
`session/control` (host-wide snapshot stream: baseline of all session
projections, then deltas; drives sidebar status/queue/usage),
`workspace/follow` (workspace baseline, can be a fixed single-workspace
baseline in phase 1), `$events` (section 1.3).

Forwarded events (7): `approval/request` (waterfall, the tool approval
card), `user-questions/request` (waterfall, ask-user card),
`api-session/added`, `api-session/removed`, `api-session/status`,
`api-session/activity`, `api-session/error` (emit; feed the live session
list). The other 11 forwarded keys (settings, credentials, commands, llm
adapters, cordis runner, agent-preset) only refresh settings/dev lanes.

Everything not implemented returns
`{ok:false,error:{code:"gateway/internal",...}}`. The client face folds
carrier failures into the error branch (section 1.1), so a missing nice
endpoint degrades its lane instead of breaking boot; this must still be
verified empirically (proof 1 below), especially the settings mirror and
the workspace service, whose clients may treat errors as fatal for their
lane only.

Two semantic obligations hide inside the must list:

- `session/prompt` is admission, not completion: the GUI sends, then
  watches `follow` for the turn. Blood's ACP loop currently runs a prompt
  to completion before answering (`src/app/acp.blood:933-970`); the GUI
  host needs a background run with a cancel flag honored at step/tool
  boundaries (the same places ACP `session/cancel` is honored today).
- The approval waterfall parks a tool call mid-run. Blood's ACP permission
  consult already waits for a `session/request_permission` answer over
  stdio; the GUI version must park the run on a `$events` waterfall frame
  and resume on the `$events/result` outcome (`next` = delegate/deny-chain,
  `result` = allow value, `rejected` = error into the tool result).

## 4. Blood-side capability and LOC estimate

### 4.1 What Blood already provides

Checked in `/tmp/bloodtest/blood-repo/pkg/http` (there is no `pkg/ws`;
WebSocket lives inside `pkg/http`):

- Handshake and framing primitives: `websocket_accept_key`,
  `ws_encode_frame`/`ws_encode_frame_into`, `ws_decode_frame` with payload
  caps (`websocket.blood`, 221 lines). Client masking, close codes and a
  full client state machine exist for outbound WS (`client/ws_client.blood`);
  server-side, frames arrive masked and must be unmasked by the caller.
- Upgrade detach: the server reactor supports `101 Switching Protocols`
  via `StreamAction.UpgradeDetach`, handing the app a linear `Duplex`
  (`server/reactor_stream.blood:80-195`, `server/duplex.blood:99-367`,
  `server/app_service.blood:53-79`). The 501 default is replaced by
  transferring socket ownership to app code.
- Routing and app services: `BoundServer.bind` + `App.routes`/`dispatch`,
  `Request.json`, bearer/header access (`server/server.blood`,
  `app/app.blood:451-464`).
- Static files: `serve_file`/`open_static_file` with index resolution,
  trailing-slash redirects, ETag/range/conditionals, MIME from extension,
  traversal rejection (`server/static.blood:89-1556`, tests in
  `static_tests.blood`). This covers the sidecar `dist` tree, except the
  boot-row injection into `index.html` (section 1.7), which needs a small
  template step at serve time.
- SSE hub and streaming replies exist (`server/sse_hub.blood`,
  `sse_writer.blood`) for the native-UI alternative.

Blood session storage is already format-compatible: the writer emits v2
header/event lines with project-key paths and zstd frame discipline
(`src/session/session.blood:177-627`, see
`/home/marlon/dsh-blood/docs/SESSION-COMPAT.md`). `session/list`,
`session/page` and `session/follow` therefore read Blood's own log lines;
no ACP-to-DSH event translation layer is needed. The ACP module
(1,592 lines) already contains the loop driver, tool-call emission, queue
of pending permission consults, and cancel-at-boundaries the GUI host
needs to reuse.

### 4.2 Estimate

Blood LOC, production code excluding the existing ACP/session code, at
ACP-module density (hand-built JSON strings, explicit field checks):

| Work item | Minimal subset |
|---|---:|
| HTTP bring-up: boot index injection, static dist, launch-token exchange, HMAC cookie, Host fence | 400-700 |
| WS server glue over `Duplex`: frame reassembly (fragmentation, masking), ping/pong clock at 2 s with 2-miss terminate, close codes 1003/1008/1011 | 350-550 |
| Unary envelope parse/validate, endpoint dispatch table, `RemoteError` mapping | 250-400 |
| Mux streams: open/cancel/item/end/error, per-stream abort flags, serialized writes | 300-500 |
| `$events`: per-generation emit queues, waterfall pending map, `cancel` frames, result correlation | 400-600 |
| Session endpoints over the existing log: list 150, create 80, page 120, rename/selectModel/modelCatalog 150-250 | 500-750 |
| `session/follow` journal semantics (baseline, `throughSeq` cursor, catch-up on reopen, assistant-stream notifications) | 400-600 |
| `session/control` projections: baseline builder + delta emission for status/activity/queue fields the GUI reads | 300-500 |
| Prompt admission + background run + cancel flag + queue (`updateQueue` semantics Blood does not have today: ACP prompts block) | 400-700 |
| Approval/user-question parking wired to the existing permission consult | 200-350 |
| `workspace/follow` fixed-baseline stub, `settings/describe` stub, `commands/execute` minimal (`/goal`, `/plan` pass-through or explicit error) | 200-350 |
| Misc JSON emission conformance (exact key sets, escaping) | 200-350 |
| Subtotal | 3,900-6,350 |
| Less: reuse of `acp.blood` JSON helpers and loop-driver pieces | -400 to -1,000 |
| Tests (fixture-shape contract tests, mux/WS loopback tests) at ~25% | +800-1,200 |

Round number: **3,500 to 5,000 Blood LOC for the minimal subset**, with the
wide end driven by the background-run rewire. This excludes any TS work
(the sidecar build already exists upstream).

Full subset: the remaining ~51 GUI-facing endpoints are 30-80 LOC each
where a backing Blood service exists (almost none do). Reaching parity
means building the subsystems: settings store with namespaces and redacted
reads, credentials service/store (web Models page writes keys; no external vault in upstream), goals service, skills catalog,
file-upload storage, directory browsing, message feedback store, plugin
inventory, subagent runtime. That is **8,000 to 13,000 additional Blood LOC
plus the subsystem builds**, i.e. reimplementing the DSH host product
surface, not the protocol. The 15 dev-runner/experimental endpoints should
never be ported.

The dominant uncertainty is not protocol code. It is concurrency: Blood's
reactor is a single-threaded state-machine server, and the current agent
loop is a blocking driver. Running a prompt in the background while
serving `follow`, answering `$events/result`, and honoring cancel requires
either a resumable step machine (run one step per reactor tick) or a
threading story Blood may not have. That rewire is inside the estimate
above; if Blood has no usable thread or green-task primitive, add a
multi-week risk premium and prefer the API below.

## 5. Risks

- **Codec conformance without a generator.** The GUI sidecar validates
  every argument, result and stream item with generated zod schemas.
  Blood emits hand-built JSON; a wrong key set, a `null` where the schema
  allows only absent, or a `-0`/non-finite number fails the lane silently
  (error branch, not a crash). Mitigation: pin the GUI bundle to a commit,
  capture golden frames per endpoint from a real `dsh web` host (and from
  `connection/src/client/fixture.ts`), and run contract tests that parse
  Blood output with the upstream schemas in CI.
- **Upstream drift.** Pre-stable APIs, no version negotiation (section
  1.5). Endpoint renames, descriptor changes, boot manifest changes, or a
  session format bump (v2 checkout vs v4 installed is the live example)
  break Blood without any wire-level signal. Budget a re-verification pass
  per GUI upgrade; keep the bundle commit pinned in the Blood repo.
- **Boot manifest coupling.** The served index must carry boot rows
  matching the exact bundle set (platform modules, dynamic rows, preload
  order). A hand-generated manifest in Blood will drift; generate it in
  the TS sidecar build and have Blood serve the rendered index verbatim.
  In-GUI plugin development (HMR, `cordis/request-run`) is out of scope
  and will simply not work against a Blood host.
- **Auth on the mux.** The WS upgrade depends on the cookie; a Blood bug
  in the HMAC cookie or Host fence exposes a shell-equivalent API (prompt
  injection plus tool execution) to any local process or LAN peer that can
  reach the port. Phase 1 must bind loopback only, keep the Host fence,
  and treat the launch token as a secret (it appears in the printed URL
  and shell history).
- **Heartbeat timing.** The client terminates the mux socket after two
  missed Pongs at a 2 s cadence. A Blood reactor blocked in a long step
  (provider call, tool run) must still answer Ping/Pong and flush writes;
  this couples the step-machine granularity to a 2 s budget, or Blood
  must raise the interval (client offers no negotiation; the interval is
  host config the browser tolerates because termination is host-side,
  but the browser also pings nothing itself, so a larger host interval is
  safe).
- **Waterfall lifetime.** Approvals have no upstream timeout; a forgotten
  card parks a tool call forever. Blood needs at least the ACP behavior
  (wait until answer, cancel, or stream death) plus `cancel` frames when
  the run is aborted, and must keep the `eventId` stable across mux
  reconnects while the client re-opens `$events`.
- **Journal correctness.** `session/follow` must be follow-before-page
  consistent: entries appended between baseline and subscribe appear
  exactly once, seqs contiguous. The client repairs gaps by re-paging, so
  defects degrade to growth in page traffic rather than corruption, but a
  permanently gapping server makes the GUI unusable.
- **Large payloads.** Image prompts ride unary JSON as base64; upstream
  defaults cap buffered bodies at 300 MiB and derive the floor from image
  limits (`packages/client/connection/src/index.ts:50-65`). Blood needs
  an explicit cap and a matching error, or a single big image stalls the
  reactor.
- **Settings mirror and workspace boot paths.** Section 3 assumes missing
  endpoints degrade per-lane. If either client treats a describe/follow
  failure as fatal to boot, the minimal set grows. Proof 1 resolves this
  before committing to the estimate.

## 6. Recommendation

1. **Proof 1 (days, no Blood code):** boot the sidecar GUI bundle against
   the keyless fixture host, then against a stub that implements only the
   section 3 subset with canned responses. Confirm the GUI reaches a
   usable chat with `gateway/internal` stubs elsewhere, and record which
   lanes hard-fail. This validates the minimal set and the degradation
   assumption behind the estimate.
2. **Proof 2 (days):** in Blood, drive one fake prompt through the
   `Duplex` upgrade path: serve `dist`, complete a mux `open` on
   `session/follow`, and park/resume on a synthetic waterfall. This
   validates the upgrade glue and exposes the concurrency model cost
   before the endpoint work starts.
3. **Phase 1: minimal subset in Blood** (section 4.2), loopback bind,
   launch-token cookie, pre-rendered boot index from the sidecar build,
   GUI bundle commit pinned. Keep ACP untouched as the fallback transport
   for non-GUI clients.

Alternatives, honestly priced:

- **Node shim (reuses upstream gateway + generated codecs):** a small TS
  host process that mounts the real `dsh-api-gateway`/`dsh-typert-*`
  machinery and translates the section 3 endpoints to Blood over ACP.
  Lowest protocol risk (codecs and drift handled by construction), faster
  to ship, but Blood no longer owns HTTP and gains a Node dependency: it
  contradicts the "Blood process serves the GUI" goal while satisfying
  "official GUI talks to Blood". Choose this if proof 2 shows the Blood
  concurrency rewire is a multi-week sink.
- **Blood-native simple web UI:** static page over the existing SSE hub
  (`pkg/http/server/sse_hub.blood`) driving ACP-shaped events. Cheapest
  (roughly 1,000-1,500 Blood LOC, no Typert), but rebuilds approvals, tool
  cards, trajectory and queue UI poorly and permanently forks the GUI
  experience. Choose only if official-GUI fidelity is not a requirement.
- **Keep ACP-only:** zero new code, no GUI. Correct while Blood lacks a
  web surface entirely; increasingly wrong once approvals in a browser are
  a requirement, because ACP clients with approval UI are scarce.

Decision: run proofs 1 and 2, then take the minimal subset in Blood if
proof 2 keeps the background-run rewire inside the section 4.2 estimate;
otherwise ship the Node shim (same minimal endpoint set, same GUI bundle)
and revisit native Typert in Blood only when the reactor gains a task
primitive.
