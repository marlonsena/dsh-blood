# Security policy

## Reporting

This repository is currently private (public flip pending maintainer
decision). Report vulnerabilities by opening a private issue to the
maintainer (`marlonsena`) or, once the repository is public, through
GitHub private vulnerability reporting.
Do not attach real API keys, session files, or credential material to a
report.

## Known posture (read before running)

- Blood upstream states its cryptography and TLS are unaudited. This
  project therefore routes provider HTTPS through the system `curl`
  subprocess. The Authorization header and request body go in
  short-lived 0600 files inside a private 0700 temp dir (never in argv,
  never in the child environment, `curl -q` disables `~/.curlrc`), and
  non-loopback `http://` base URLs are rejected. Native Blood TLS is
  not used.
- Blood has no OS-level sandbox for child processes in this build. Agent
  tools (bash, subprocesses) run with your user privileges; file tools
  are confined to the session workspace, but a bash command can still
  leave it (`cd /etc`, absolute paths). Treat any workspace this engine
  opens as trusted code execution, the same as running a shell script
  from it.
- Bash children inherit a scrubbed environment (names containing KEY,
  TOKEN, SECRET, AUTH, BEARER, JWT, SESSION, credential patterns, and
  dynamic-linker/shell-startup hooks are dropped). This is a deny-list,
  not a whitelist: a secret exported under an unlisted name still
  reaches bash children.
- Cancellation is mostly wired, with stated residuals:
  `session/cancel` takes effect between steps, before dispatch,
  while waiting for a permission answer, and mid-provider-stream.
  A concurrent stdin reader thread owns ACP stdin and publishes a
  cancel sentinel the moment the line arrives; the transport
  token checks it before spawn, between retries, in backoff-sleep
  slices, and at every curl chunk boundary, aborting the curl
  child. Residuals: a provider that sends nothing at all delays
  the mid-stream abort until its first byte or stream end (the
  check fires when the blocked read returns); a cancel cannot
  reach a running bash command from the client (bash polls a
  snapshot-seeded flag, so it lands at the next step boundary);
  the reader sentinel fires only when a parsed line's top-level
  `method` is exactly `session/cancel` (prompt text merely containing
  that string does not trip it), regardless of session; session
  scoping applies in `handle_line`/permission consults. A permission
  wait has a deadline (`DSH_BLOOD_PERMISSION_TIMEOUT_S`, default
  120s) checked at poll boundaries against the reader queue, so
  it fires on schedule even when the client sends nothing;
  without the reader (spawn failure fallback) the wait blocks in
  the stdio read until the first byte or EOF. Unrelated lines
  received during a permission wait are preserved and dispatched
  after the turn, in order.
- In ACP (subprocess) mode, tool execution requires client approval:
  the engine first emits a `tool_call` session update and a
  `session/request_permission` carrying the tool title and raw input
  arguments, and only an explicit `selected` + `allow-once` outcome
  executes the tool. Reject, cancel, malformed responses, and EOF all
  deny by default.
- In gateway (`serve`) mode, tool execution requires GUI approval:
  the consult parks on a mailbox file under
  `<session_root>/.approvals/` and only an explicit allow outcome
  (`$events/result` with a `result` value naming allow) executes the
  tool; expiry (`DSH_BLOOD_PERMISSION_TIMEOUT_S`), `next`/`rejected`
  outcomes and malformed answers deny by default. Concurrency (v2):
  the gateway is one process running a cooperative poll loop, and
  each gateway session's prompt runs in its own `dsh-blood acp`
  child process (mailbox approval mode), so concurrent prompts on
  different sessions proceed independently and the live GUI
  approval round-trip works: while a child consult is parked on
  the mailbox, the gateway keeps accepting connections, emits the
  `$events` waterfall, and routes `$events/result` answers back
  into the mailbox. Remaining limits: a second prompt on a busy
  session queues until the active prompt settles; `session/cancel`
  reaches the child as an ACP cancel (honored at the child's
  existing step/tool/transport boundaries); a crashed child fails
  its parked prompt closed (error reply, no tool executes).
  Worker threads inside the gateway process remain blocked by the
  toolchain confining `std.sys.Env` (read throughout the agent run
  path) to a single thread, which is why the run path lives in
  child processes; see `src/gateway/gateway.blood`.
- Trust boundaries, explicitly: the gateway binds `127.0.0.1` by
  default (expose it only with a token set); GUI approvals are
  mailbox-based (0700 dir, O_EXCL 0600 request files, nonce-bearing
  event ids, single-user local trust); acp children spawned by the
  gateway receive a scrubbed-whitelist environment (provider keys,
  session root, approval mode) and run the session workspace as
  their cwd with the operator's privileges, same trust as the
  tools they execute; project-layer settings
  cannot set `base_url`, `credentials`, `hooks`, or `sandbox_cmd`
  (user layer and process env only), so a cloned repo cannot point
  a named credential at an attacker server or execute code through
  settings.
- The CLI `print` mode intentionally runs with an allow-all approval
  policy (named `PRINT_POLICY_MODE` in `src/app/main.blood`) and
  requires `DEEPSEEK_API_KEY` in the environment. It is a local
  operator tool, not a safe default for untrusted prompts.
- Session transcripts are sensitive (prompts, tool output, file
  contents). They are stored 0600 under your session root; treat the
  root directory accordingly.
- Never commit `.env` files, API keys, or session data. `.gitignore`
  covers the common cases; it is not a substitute for checking `git status`
  before committing.
