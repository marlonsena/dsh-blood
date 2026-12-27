# RESULTS exercise providers (live, 2026-12-27)

Binary rebuilt at HEAD `b9598de` (`blood build . --release -o out/dsh-blood`).
Runner: `benchmarks/exercise_providers.py` (loads OpenCode keys in-memory
only from `~/.dsh/.credentials.yaml` refs, injects as `DEEPSEEK_API_KEY`
into the child env, asserts every ref value absent from captured
stdout/stderr and from the serialized JSON summary; temp cwd + temp
`DSH_BLOOD_SESSION_ROOT` per flavor; prompt asks for a bash tool
round-trip and PASS requires the echoed token in the output).

| flavor | endpoint (base + path) | model | cred ref | result | exit | wall | token |
|---|---|---|---|---|---|---|---|
| responses | `https://opencode.ai/inference/openai/v1/responses` | muse-ember-1.1 | OPENCODE_GO_OPENAI_RESPONSES_API_KEY | PASS | 0 | 3.5s | prov-ok |
| anthropic | `https://opencode.ai/inference/anthropic/v1/messages` | claude-sonnet-5 | OPENCODE_GO_OPENAI_RESPONSES_API_KEY | PASS | 0 | 2.1s | anthropic-ok |
| openai | `https://opencode.ai/inference/openai/v1/chat/completions` | muse-ember-1.1 | OPENCODE_GO_OPENAI_RESPONSES_API_KEY | PASS | 0 | 2.4s | prov-ok |
| deepseek | `https://opencode.ai/inference/openai/v1/chat/completions` | deepseek-v4-pro | OPENCODE_GO_API_KEY | PASS | 0 | 15.1s | ds-ok |

Tool round-trip verified in decompressed session logs (not just final
text): responses step 1 `tool-call` bash (`call_01a2b5c…`) -> `tool/result`
`prov-ok\n` -> step 2 assistant `prov-ok` with `provider:"responses"`
(replay via `function_call`/`function_call_output` accepted by Zen).
Anthropic likewise: `tool/result` with `toolu_01ESGL…` = `anthropic-ok\n`,
`provider:"anthropic"` recorded.

Endpoint discovery (direct curl, x-api-key/Bearer, streaming tool calls):
`https://opencode.ai/inference/anthropic/v1/messages` and
`https://opencode.ai/zen/v1/messages` both serve claude-sonnet-5;
`https://opencode.ai/zen/anthropic/v1/messages` returned HTTP 405.
Responses probed at `POST /responses {model,input,stream:true}` on the
inference/openai base: full SSE (`response.output_item.added` reasoning,
`response.function_call_arguments.delta`, `response.completed`).

Deepseek flavor notes: with `deepseek-v4-flash` the binary exits 1 in
0.4s with `error: Upstream request failed: Model is unavailable.` Direct
curl proves this is endpoint-side, shape-independent: the same HTTP 400
comes back for the openai shape and for the deepseek shape (thinking +
reasoning_effort) on both `inference/openai/v1` and `zen/v1`, and for
`deepseek-v4-flash-free`. `deepseek-v4-pro` on the same bases/keys
streams fine, and the binary's deepseek flavor (thinking fields
included) passes the full tool round-trip against it (exit 0).

stdout excerpts (first 200 chars, sanitized): responses `prov-ok\n`,
anthropic `anthropic-ok\n`, openai `prov-ok\n`, deepseek
"The bash tool output was:\n\n```\nds-ok\n```\n". No stderr on PASS
runs. Key-leak assert: false for every flavor (all ref values scanned).

Fixes made: none in `src/`. All four flavors passed live at HEAD as-is;
the only change is the new runner script and this file. The deepseek
FAIL with v4-flash is Zen model availability, not a dsh-blood bug
(evidence above).

Acceptance (all in `/home/marlon/dsh-blood`, build env
`PATH=/tmp/bloodtest/llvm/usr/lib/llvm-18/bin:$HOME/.blood/bin:$PATH`,
`LD_LIBRARY_PATH=/tmp/bloodtest/llvm/usr/lib/llvm-18/lib`,
`BLOOD_CC=/tmp/bloodtest/clang`):
- `blood check .` -> ok
- `timeout 900 blood test .` -> passed=358 failed=0 (exit 0)
- `node benchmarks/verify-session-compat.mjs` -> PASS

Re-run: `python3 benchmarks/exercise_providers.py --flavor all`
(optionally `--binary` / `--timeout`).
