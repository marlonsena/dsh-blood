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
