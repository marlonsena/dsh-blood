# dsh-blood

A Blood-native implementation of the DeepSeek Harness agent motor.

> Status: **private, pre-proof.** This repository is not public yet and makes
> no compatibility or performance claims until the benchmark suite in
> `benchmarks/` reproduces them on recorded hardware.

## Why

The DeepSeek Harness (`dsh`) is a Node/TypeScript agent harness: all-plugin
architecture on Cordis, a React web GUI, and roughly 352k lines of production
TypeScript. Its motor (agent loop, providers, tools, session persistence,
subagent coordination) is where a native implementation can win on startup,
idle memory, and parallel subagent density, measured on 2026-12-26:

- `dsh --version` median startup 179 ms vs a Blood binary at 2.3 ms
- Node empty-process startup 57 ms vs Blood binary 2.3 ms
- First-party Blood CLI tools beat incumbent tools on most measured tasks
  (bjq 4.2x jq, bawk 6.1x gawk, bfd 1.6x fd, bdu 3x du), while bgrep trails
  ripgrep by ~15% on repository search. Full numbers, hardware, and caveats:
  `benchmarks/RESULTS-2026-12-26.md` (to be added with the harness).

The GUI is explicitly **not** in scope for the port. The target shape is a
Blood engine behind the same contracts the official GUI already speaks, so
switching from `dsh-official` to `dsh-blood` is a profile change, not a new
product. See `docs/ARCHITECTURE.md`.

## Scope of the motor port

1. Agent loop, context, and event log the model-visible state derives from.
2. Provider streaming (DeepSeek first), retry, and token accounting.
3. Core tools: read, write, edit, bash, plus the Blood-native
   bgrep/bfd/bjq wrappers.
4. Session persistence compatible with the official JSONL format.
5. Subagent-as-subprocess seam (ACP), so official DSH can drive this engine
   as a child agent, and this engine can spawn its own children.

Out of scope: the React GUI, the Cordis/npm plugin ecosystem, and sandboxing
(Blood has no OS sandbox today; children run under the same privileges as the
parent process unless an external runner is used).

## Security posture

Blood's own TLS and cryptography are **unaudited** upstream. Phase 1 therefore
sends provider requests through the system `curl` subprocess (secrets on
stdin, never in argv) instead of Blood's native TLS. Do not point this build
at production credentials you cannot afford to lose. See `SECURITY.md`.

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
blood build src/app -o out/dsh-blood --release
```
