# dsh-blood

A Blood-native implementation of the DeepSeek Harness agent motor.

> Status: **private; proof complete locally, public flip pending.**
> The "Why" section below keeps its original scoping (measurements of
> other binaries, taken before `dsh-blood` existed). Since then the
> engine itself was measured: startup 1.19 ms vs official 172.85 ms,
> ACP idle 2.4 MB per process (20 = 49.8 MB measured), and sessions
> written by this engine are read back by the installed official DSH
> reader. One proof item remains open: a live run against the real
> DeepSeek endpoint, pending an API key in the environment
> (`benchmarks/live_test.py` runs it in one command; mock-engine
> evidence already passes). The repository stays private until the
> maintainer flips visibility.

## Why

The DeepSeek Harness (`dsh`) is a Node/TypeScript agent harness: all-plugin
architecture on Cordis, a React web GUI, and roughly 352k lines of production
TypeScript. Its motor (agent loop, providers, tools, session persistence,
subagent coordination) is where a native implementation can win on startup,
idle memory, and parallel subagent density. Two different measurements were taken on
2026-12-26, on one WSL2 workstation with a warm page cache (WSL2 numbers do
not transfer to bare metal or macOS):

- Blood CLI tools vs incumbents: first-party Blood tools beat incumbent
  tools on most measured tasks (bjq 4.2x jq, bawk 6.1x gawk, bfd 1.6x fd;
  bdu 3x du is indicative only, because du is a weak baseline), while bgrep
  trails ripgrep by ~15% on repository search.
- Node-vs-Blood process startup context: `dsh --version` median startup
  179 ms and Node empty-process startup 57 ms, against 2.3 ms for
  `blood --version`, the empty Blood toolchain binary. That 2.3 ms does
  not measure `dsh-blood` (no such binary existed when it was taken), and
  `--version` understates full harness load for both runtimes; the honest
  native-vs-native rows (rg/fd/jq/du/gawk, all 1-2 ms) show no Blood
  startup advantage. The `dsh-blood` binary itself has since been
  measured: `--version` 1.19 ms vs official 172.85 ms, and real ACP
  subprocess idle RSS 2.4 MB per process (20 processes = 49.8 MB
  measured). See `benchmarks/RESULTS-engine-2026-12-26.md` and
  `benchmarks/RESULTS-2026-12-26.md` for method and caveats (WSL2,
  warm caches, asymmetric official baselines).

The GUI is explicitly **not** in scope for the port. The target shape is a
Blood engine behind the same contracts the official GUI already speaks, so
switching from `dsh-official` to `dsh-blood` is a profile change, not a new
product. See `docs/ARCHITECTURE.md`.

## Scope of the motor port

1. Agent loop, context, and event log the model-visible state derives from.
2. Provider streaming (DeepSeek first), retry, and token accounting.
3. Core tools: read, write, edit, bash, plus the Blood-native
   bgrep/bfd/bjq wrappers.
4. Session persistence. Writes official-format v4 sessions
   (`session.v4.jsonl.zst`: real zstd frames, one per append batch,
   header in its own frame, checksum on) under the dedicated root
   `~/.dsh-blood/sessions`. Verified: the installed official reader
   lists, stats, and reads Blood-written sessions
   (`benchmarks/verify-session-compat.mjs`). Plain mode remains
   available via `DSH_BLOOD_SESSION_COMPRESSION=none` for a dedicated
   plain root only. See `docs/SESSION-COMPAT.md`.
5. Subagent-as-subprocess seam (ACP), so official DSH can drive this engine
   as a child agent, and this engine can spawn its own children.

Known limitations (see `SECURITY.md` for the full list): cancellation
is partial (step boundaries, permission waits, interruptible retry
sleep; a client cancel cannot yet reach a mid-stream provider read
or a running bash command); ACP permission waits have a deadline
but no timed stdin read; CLI `print` mode is allow-all by explicit
constant; there is no OS sandbox. Live-verified on Muse Ember 1.1
via OpenCode Zen (`benchmarks/RESULTS-live-2026-12-26.md`); the Zen
endpoint returns no reasoning_content for this model, so reasoning
replay remains exercised only by unit tests
(`benchmarks/RESULTS-live-reasoning.md`).

Out of scope: the React GUI, the Cordis/npm plugin ecosystem, and sandboxing
(Blood has no OS sandbox today; children run under the same privileges as the
parent process unless an external runner is used).

## Security posture

Blood's own TLS and cryptography are **unaudited** upstream. Phase 1 therefore
sends provider requests through the system `curl` subprocess (API key and
request body in private 0600 temp files, child env reduced to a whitelist
without the key, never in argv) instead of Blood's native TLS. Do not point
this build at production credentials you cannot afford to lose. See
`SECURITY.md`.

## License and attribution

Derived from the DeepSeek Harness, Copyright (c) 2026 DeepSeek, MIT licensed.
This project preserves that notice and adds its own for new work; see
`LICENSE`, `NOTICE`, and `docs/LEGAL.md` for the exact obligations tracked
during the port. Not affiliated with or endorsed by DeepSeek.

## Layout (planned)

- `src/wire/` — provider wire types and SSE parsing
- `src/ai/` — provider implementations (DeepSeek first)
- `src/tools/` — agent tools
- `src/session/` — JSONL session read/write
- `src/agent/` — agent loop and events
- `src/app/` — CLI entry point and ACP subprocess mode
- `benchmarks/` — reproducible comparisons against official DSH
- `docs/` — spec, architecture, legal notes

## Building

Requires Blood 0.0.24+ and Clang 16+ with lld
(`sudo apt install clang lld` on Debian/Ubuntu).

```sh
curl -fsSLO https://github.com/anomalyco/blood/raw/HEAD/tools/install/install.sh
sh install.sh
export PATH="$HOME/.blood/bin:$PATH"
blood test
blood build . --release -o out/dsh-blood
```
