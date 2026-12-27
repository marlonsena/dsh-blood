# dsh-blood

The DeepSeek Harness agent motor, reimplemented in Blood — same ACP surface and session format, ~100x less memory per agent.

> [!WARNING]
> **Status: experimental, not production ready.** This started as a hypothesis test: how light can an official-grade agent motor get without breaking its protocol? Treat it as a research prototype. There is no OS sandbox, the GUI gateway is a minimal subset, Windows is unsupported, and the Blood toolchain is pinned to a pre-release tag (0.0.24), so APIs and formats may still move. Audit the code and the benchmarks before trusting it with credentials or real workloads.

A single native binary that speaks the official ACP protocol, writes official-format v4 sessions, and can be driven by official drivers and orchestrators as a drop-in subprocess agent. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

**Based on:** the motor inside `@deepseek-ai/dsh` **0.3.0-rc.4**. The specs (provider wire shapes, SSE semantics, session format, ACP seam, tool contracts) were extracted from its bundled motor packages and verified against the installed official build, including its v4 session reader.

**Scope, plainly:** this replaces only the heavy part: the motor. It is not the DeepSeek Harness app. There is no React GUI client of our own, no Cordis plugin ecosystem, and no full settings/credentials management UI. The `serve` gateway is a minimal Typert subset so the official GUI can drive these sessions, nothing more. Everything else (the agent loop, providers, tools, sessions, compaction, subagents) is the motor, reimplemented.

## Demo

[![Demo poster](benchmarks/demo/poster.png)](benchmarks/demo/demo.mp4)

53s, recorded live: startup, RSS, parallel density, tool races (best of 5 rounds). Full method and caveats in [benchmarks/demo/RESULTS-demo.md](benchmarks/demo/RESULTS-demo.md).

## Why

Orchestrators (Orca and similar) run one agent process per terminal or worktree, so per-agent cost is the process cost. The official Node motor costs roughly 160 MB PSS per process (measured: 155-174 MB PSS per ACP process). This motor costs about 0.3 MB PSS per `acp` process (3.67 MB VmRSS), and 20 concurrent processes measure 6.46 MB PSS total. At N=500 the count is 2.48 MB RSS per process, flat from N=1, with zero handshake failures ([benchmarks/RESULTS-stress-2026-12-26.md](benchmarks/RESULTS-stress-2026-12-26.md)).

## Quickstart

Prerequisites: Linux or macOS (Windows is not supported), Clang 16+ and `lld`, and the Blood 0.0.24 toolchain pinned by tag. On Debian/Ubuntu: `sudo apt install clang lld`.

```sh
curl -fsSL --retry 3 --retry-delay 5 -o install.sh \
  https://github.com/anomalyco/blood/raw/v0.0.24/tools/install/install.sh
sh install.sh --version 0.0.24
export PATH="$HOME/.blood/bin:$PATH"

blood build . --release -o out/dsh-blood
blood test .
```

Run modes:

| Mode | Command | What it is |
|---|---|---|
| `print` | `dsh-blood print "your prompt"` | One-shot CLI turn, prints the final answer. Allow-all approval policy, local operator tool. |
| `acp` | `dsh-blood acp` | ACP subprocess agent over stdio (NDJSON JSON-RPC) for Orca and official drivers. Tool execution needs client approval. |
| `serve` | `dsh-blood serve [--port N] [--host ADDR] [--gui-dir DIR]` | Typert gateway v1 for the official GUI. Subset only, see Limitations. |
| `doctor` | `dsh-blood doctor` | Prints curl, config, and session-root status. Never prints secrets. |

## How to use it

```sh
# One-shot turn against DeepSeek direct (key in env only, never as an argument)
export DEEPSEEK_API_KEY=sk-...
out/dsh-blood print "List the files here and summarize this repo in three lines"

# OpenCode Go (Zen works the same way with its /inference/ base URL)
export DEEPSEEK_BASE_URL=https://opencode.ai/inference/go/openai/v1
export DSH_BLOOD_PROVIDER=responses
export DSH_BLOOD_MODEL=muse-ember-1.1
out/dsh-blood print "Run pwd and tell me where we are"
out/dsh-blood print --image screenshot.png "What is on this screen?"

# As the agent process for Orca or any ACP driver: point the driver at
out/dsh-blood acp

# Official GUI against the gateway subset (default port inside the command banner)
out/dsh-blood serve --port 3080
```

Sessions land in `~/.dsh-blood/sessions` in official v4 format, verified readable by the official build's session reader (`benchmarks/verify-session-compat.mjs`).

Configuration via environment:

| Variable | Purpose |
|---|---|
| `DEEPSEEK_API_KEY` | Provider key. Or use the credentials config (named credentials resolving to env vars or `.env` files). Never accepted as a CLI argument. |
| `DEEPSEEK_BASE_URL` | Provider endpoint override. |
| `DSH_BLOOD_MODEL` | Model override. |
| `DSH_BLOOD_PROVIDER` | Wire flavor: `deepseek`, `openai`, `anthropic`, or `responses`. Legacy alias: `DSH_BLOOD_WIRE`. |
| `DSH_BLOOD_SESSION_ROOT` | Session root override (default `~/.dsh-blood/sessions`). |
| `DSH_BLOOD_SESSION_COMPRESSION` | `zstd` (default, official v4 frames) or `none` (plain JSONL, dedicated root only). |
| `DSH_BLOOD_PERMISSION_TIMEOUT_S` | Approval wait deadline in seconds (default 120). |

OpenCode Go endpoints need a stable `x-opencode-session` header and a client User-Agent. dsh-blood sends both automatically (`User-Agent: dsh-blood/0.1.0`, session id as the header value). No extra configuration.

## Benchmarks

All numbers below are measured on one WSL2 workstation with a warm page cache. Best-of-5 tables take the minimum of 5 round-medians per side, which is optimistic by design and disclosed on screen in the demo. Links point to the RESULTS file behind each table.

Startup, memory, and on-disk size (best of 5 rounds, `--version`):

| Metric | Official DSH (Node) | dsh-blood | Ratio |
|---|---:|---:|---:|
| Startup `--version` | 183.3 ms | 1.6 ms | 117x |
| RSS `--version` (`/usr/bin/time -v`) | 69.9 MB | 2.4 MB | 29x |
| Syscalls `--version` (`strace -c`, median of 3) | 2336 | 45 | 52x |
| On-disk bytes | 739,318,962 (installed tree) | 2,854,592 (binary) | 259x |

Source: [benchmarks/demo/RESULTS-demo.md](benchmarks/demo/RESULTS-demo.md) (raw data in `benchmarks/demo/measurements.json`, regenerated by `benchmarks/demo/demo.sh`).

Parallel density, measured (not projected):

| N=20 processes | Official (web servers, measured) | dsh-blood (`acp`) |
|---|---:|---:|
| VmRSS sum | 3,971.3 MB | 73.3 MB |
| PSS sum | 2,750.0 MB | 6.46 MB |

The official column spawns 20 real `dsh web` servers (Motor + gateway in one Node process each). Motor-only, the official ACP profile measures 213-221 MB VmRSS / 155-174 MB PSS per process (measured at N=1, 5, 10; the ACP profile boots the same plugin graph without web serving). Blood `acp`: 3.67 MB VmRSS, about 0.3 MB PSS per process. Source: [benchmarks/RESULTS-engine-2026-12-26.md](benchmarks/RESULTS-engine-2026-12-26.md).

Tool races (median, warm cache):

| Task | Blood tool | Incumbent | Ratio |
|---|---|---:|---:|
| NDJSON filter, 80k lines (demo, best of 5) | bjq 25.1 ms | jq 205.2 ms | 8.19x |
| NDJSON filter, 27 MB / 300k records | bjq | jq | 4.18x |
| NDJSON filter, 1M records | bjq | jq | 4.57x |
| awk sum, 98 MB log | bawk | gawk | 6.11x |
| awk sum+count+max, 250 MB | bawk | gawk | 2.10x |
| find files, Blood repo | bfd | fd | 1.57x |
| find files, 30k-file tree | bfd | fd | 2.15x |
| disk scan, Blood repo | bdu | du | 2.95x (weak baseline) |
| disk scan, 30k-file tree | bdu | du | 6.57x |

Sources: [benchmarks/RESULTS-2026-12-26.md](benchmarks/RESULTS-2026-12-26.md), [benchmarks/RESULTS-stress-2026-12-26.md](benchmarks/RESULTS-stress-2026-12-26.md), demo table above.

bgrep vs ripgrep, stated plainly. On a small `src/` tree GNU grep wins: bgrep runs at 0.52x of grep speed in the demo (median of 5, 9.75 ms vs 5.08 ms), and 0.84x of rg on the 301 MB Blood repo. At scale the rows flip: 2.88x on a 200 MB single file, 6.60x on a 250 MB log, 2.78x regex over a 30k-file tree, at 6-8 MB RSS against rg's 206-256 MB mmap-backed RSS. Small corpora favor the incumbent. Large single-stream workloads favor streaming.

Live endpoint results: Muse Ember 1.1 through OpenCode Zen, PASS with a real bash tool round-trip (2.689 s wall). Through OpenCode Go, PASS in both `responses` and `openai` flavors (1.97 s and 1.94 s wall). Source: [benchmarks/RESULTS-live-2026-12-26.md](benchmarks/RESULTS-live-2026-12-26.md).

### Caveats

- WSL2 on the maintainer workstation, warm page cache. Numbers do not transfer to bare metal or macOS without a re-run.
- Best-of-5 is the minimum of 5 round-medians per side. Round spread in the demo is small, but the bias is real and disclosed.
- `--version` startup measures process creation plus entry-point dispatch, not full harness load, for both runtimes.
- VmRSS sums double-count shared pages across processes. PSS apportions shared pages once across the set, which is why the Blood PSS column (6.46 MB for 20) sits far below its VmRSS column (73.3 MB). Compare PSS to PSS, VmRSS to VmRSS.
- Earlier density figures in the demo were projections from a single measured constant. The tables above use measured 20-process sums instead.

## What it implements

- ✓ Providers: 4 wire flavors (DeepSeek, generic OpenAI, Anthropic, OpenAI Responses) behind one transport seam, plus a generated 8,806-model catalog used as flavor fallback. Flavor precedence: env, then base-URL heuristic, then catalog, then OpenAI default.
- ✓ Agent tools: about 35 static tool specs (read, write, edit, bash, background jobs, todo, plan, goal, terminal, LSP, web fetch/search, session search/export, skill, plus the Blood-native bfd/bgrep/bjq/bdu/bawk wrappers), with MCP-generated tools appended per turn.
- ✓ Sessions: official v4 format (`session.v4.jsonl.zst`, real zstd frames, checksum on), verified readable by the installed official reader (`benchmarks/verify-session-compat.mjs`). Plain JSONL mode stays available on a dedicated root.
- ✓ ACP server and client: initialize, session new/list/resume/close, prompt with committed-event updates, permission round-trips, cancel, dispose. Blood can drive official-style children and be driven as one.
- ✓ Gateway (`serve`): Typert v1 subset for the official GUI, 11 of 63 GUI-facing endpoints functional (8 unary, 3 streams), approvals through a local mailbox. See Limitations.
- ✓ Subagents: three drivers, in-process, ACP client, and CLI templates (`claude -p`, `codex exec`, overridable by env JSON argv).
- ✓ Jobs and schedule: `job_start/poll/list/kill`, plus a poll-driven cron (add/list/remove) evaluated at loop start. No daemon.
- ✓ Terminal and LSP: terminal create/write/read/kill/list/resize and LSP diagnostics/hover/definition, registries scoped to one turn.
- ✓ MCP client: tools, resources, and prompts over stdio and HTTP. Sampling and roots are not implemented.
- ✓ Context and compaction: project instruction loading (32 KB cap), token-budget guard, summary-based compaction with a fixed 2,048-token summary cap.
- ✓ Goal, plan, and todo: full goal state machine wired into dispatch, read-only plan gate.
- ✓ Hooks: Claude Code bridge events (SessionStart, UserPromptSubmit, Stop, SubagentStart/Stop, PreToolUse, PostToolUse) wired into the loop, fail-closed on PreToolUse errors.
- ✓ Skills: discovery from `.dsh-blood/skills` up the tree with nearest-wins, listing in system context, `skill` tool dispatch.
- ✓ Telemetry: OTLP/HTTP JSON traces, exported via curl once at turn end.
- ✓ Sandbox seam: an optional user-layer `sandbox_cmd` string template wraps subprocess execution (for example `bwrap`). Wrapper failure is a typed error, never a silent fallback. There is no in-process OS sandbox.

Parity audit detail, section by section: [docs/PARITY-FINAL.md](docs/PARITY-FINAL.md) (motor about 78%, GUI about 17% of the official endpoint surface).

## Limitations

- The gateway is a subset. 11 of 63 GUI-facing endpoints work; settings and credentials management happen through files and env, not the GUI. Approvals in gateway mode go through mailbox files under `<session_root>/.approvals/`, single-user local trust.
- Workflow divergences: parallel steps run only under allow-all and only in-process; anything else falls back to sequential with the fallback recorded in the session header. Workflows execute through the tool/subagent contract, not an isolated JS realm. No webhook ingress.
- No Windows support. Linux and macOS only.
- Reasoning replay is proven by unit tests only. The Zen endpoint returned no `reasoning_content` for Muse Ember 1.1 in the live run, so no live evidence exists yet.
- Cancellation limits: a client cancel cannot reach a running bash or pwsh command; the flag is snapshot-seeded per poll and lands at the next step boundary. Persistent pwsh semantics follow the same rule, and pwsh needs the `pwsh` binary on PATH. A silent provider delays mid-stream abort until its first byte.
- Terminal, LSP, and MCP registries live for one turn, not for the ACP session. Terminal PTY allocation goes through the `script` utility when present, with resize injected via `stty` instead of a PTY ioctl.
- `web_fetch` guards the literal URL string (SSRF denylist) but DNS rebinding and redirects to private hosts are not fully closed. See [SECURITY.md](SECURITY.md).
- Blood is pre-alpha. The toolchain is pinned to 0.0.24 by tag on purpose; provider TLS goes through the system `curl` subprocess because Blood's own TLS and cryptography are unaudited upstream. Read [SECURITY.md](SECURITY.md) before pointing this at credentials you care about.

## Repository layout

- `src/wire/`: provider wire types and SSE framing (parse only, no I/O)
- `src/ai/`: provider flavors, catalog, and the curl transport
- `src/tools/`: agent tools (files, bash, terminal, LSP, web, goal/plan/todo)
- `src/session/`: v4 session read/write, projection, titles
- `src/agent/`: agent loop, events, tool dispatch, subagent drivers
- `src/app/`: CLI entry point, ACP subprocess mode, `serve` wiring
- `src/gateway/`: Typert v1 gateway for the official GUI
- `src/context/`, `src/hooks/`, `src/skills/`, `src/mcp/`, `src/jobs/`, `src/schedule/`, `src/settings/`, `src/telemetry/`, `src/workflow/`, `src/subprocess/`, `src/subagent/`: the remaining motor subsystems
- `benchmarks/`: reproducible comparisons against official DSH, demo recording script
- `docs/`: architecture, parity audit, session compatibility notes

## Architecture

```text
Orca / official GUI / official drivers
  -> ACP (stdio subprocess) or Typert gateway (serve)
    -> dsh-blood motor: agent loop, tools, hooks, subagents, jobs
      -> providers via curl subprocess (DeepSeek, OpenAI, Anthropic, Responses)
      -> tools in the workspace (files, bash, terminal, LSP, MCP)
Sessions: .dsh v4 files under ~/.dsh-blood/sessions, readable by the official reader
```

One binary, no dynamic loading. Dependencies point one way: `app -> agent -> {ai, tools, session} -> wire`. Details in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Security

Provider requests route through system `curl` with the key in a short-lived 0600 config file, never in argv or the child environment. Bash children run with a scrubbed environment and your user privileges; there is no OS sandbox. Full posture, trust boundaries, and cancellation residuals: [SECURITY.md](SECURITY.md).

## License and attribution

MIT licensed, see [LICENSE](LICENSE). This is an independent implementation derived from the DeepSeek Harness, Copyright (c) 2026 DeepSeek, MIT licensed. That notice is preserved in [NOTICE](NOTICE) and [LICENSES/DeepSeek-Harness-MIT.txt](LICENSES/DeepSeek-Harness-MIT.txt), alongside the Blood toolchain notice. Not affiliated with, sponsored by, or endorsed by DeepSeek. "DeepSeek" and "DeepSeek Harness" are trademarks of their respective owners, used here only to identify the upstream project.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Short-lived branches from `main`, one concern per branch, gates green before merge: `blood check .`, `blood test .`, `blood lint .`.

Security reports: see [SECURITY.md](SECURITY.md) for reporting routes and what never to attach to a report.
