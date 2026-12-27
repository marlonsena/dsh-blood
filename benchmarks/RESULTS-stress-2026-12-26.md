# Stress suite, 2026-12-26 (consolidated)

Four parallel stress tracks, run on the maintainer machine (WSL2).
Scripts and per-track reports live next to this file
(`stress_density.py`, `stress_tools.py`, `stress_session.py`,
`stress_robustness.py`).

## Density (RESULTS-stress-density.md)

- 500 concurrent `dsh-blood acp` processes: **zero failures**, every
  handshake answered, breaking point above the N=500 cap tested.
- 2.48 MB RSS per process (median, flat from N=1 to N=500);
  500 processes = 1,231.2 MB = 7.7% of 16 GB RAM.
- Idle CPU at N=50 over 5 s: 0.0 CPU-seconds total.
- Official projection at 269.6 MB/process: 500 = 134.8 GB (does not
  fit any single machine). Ratio per process is ~109x.

## Tools at scale (RESULTS-stress-tools.md)

Corpora: 250 MB log, 200 MB single file, 1M-record NDJSON (90 MB),
30,000-file tree. All 9 comparisons output-equal, zero failures.

| Task | Blood | Incumbent | Ratio |
|---|---:|---:|---:|
| bgrep literal count, 200 MB file | 29.3 ms / 6.0 MB | rg 84.5 ms / 206 MB | 2.88x |
| bgrep -i -w count, 250 MB log | 46.7 ms / 6.0 MB | rg 308.1 ms / 256 MB | 6.60x |
| bgrep regex over 30k tree | 50.0 ms / 8.3 MB | rg 139.1 ms / 7.8 MB | 2.78x |
| bfd all files, 30k tree | 11.4 ms / 4.5 MB | fd 24.5 ms / 13.3 MB | 2.15x |
| bjq select, 1M records | 1,112.6 ms / 4.5 MB | jq 5,086.5 ms / 2.4 MB | 4.57x |
| bjq heavy transform, 1M | 2,948.1 ms / 4.7 MB | jq 12,229.4 ms / 2.4 MB | 4.15x |
| bawk sum+count+max, 250 MB | 908.7 ms / 3.9 MB | gawk 1,912.3 ms / 3.7 MB | 2.10x |
| bdu scan 30k tree | 14.0 ms / 3.8 MB | du 92.2 ms / 1.9 MB | 6.57x |

Note the earlier small-corpus result (bgrep 0.84x vs rg on the Blood
repo) does not contradict these: at 200 MB+ single-stream workloads
bgrep wins big because rg's mmap RSS and page-in cost dominate.

## Session endurance (RESULTS-stress-session.md)

- 200 turns, one ACP session, 100 with bash tool calls: **200/200,
  zero errors**, median turn 0.0997 s, p95 0.1411 s (mock provider).
- 200 session files, 521,512 bytes total, 2,200 events; official
  reader: list=200, read all 2,200 events in 1,472 ms, seq contiguous.
- RSS 2.14 MB → 3.53 MB by turn 20, flat to turn 200 (no leak).
- Finding: each ACP prompt currently writes its own session file
  (`<sessionId>-p<n>`); the writer's `open_append` recovery path
  exists but no entrypoint calls it yet, so a torn tail is not
  exercised end-to-end. Truncated-copy behavior: official reader
  silently returns the good prefix.

## Robustness fuzz + soak (RESULTS-stress-robustness.md)

14/14 PASS, zero crashes/hangs/orphans:

- Binary garbage, invalid UTF-8, missing [DONE], >1 MiB line: clean
  named errors in <0.1 s.
- Emoji/CJK split mid-codepoint: intact output.
- Slow drip (3 s + 20×200 ms): completes in 7.09 s.
- Bad tool-call indexes (-1, 0.5): Malformed, tool never runs.
  Sparse index 999999 and interleaved 1,0,1,0: handled correctly.
- HTTP 500: exactly 5 requests then clean failure (7.6 s backoff).
- HTTP 429 + Retry-After: 2: succeeds on retry at 2.10 s.
- Content-Length lie + TCP RST: clean StreamClosed, no retry.
- Infinite trickle: no internal cap trips before external harness
  kill at 20 s (documented residual: a slow-drip holds one attempt
  until the 600 s curl ceiling).
- Soak: 5 ACP processes × 120 s, RSS slope +0.0000 MB/min each.

## Caveats

WSL2, warm page cache (CPU/cache bound, not cold disk), VmRSS sums
double-count shared pages, mock-provider turns are not model latency.
Re-run scripts on target hardware before public release claims.
