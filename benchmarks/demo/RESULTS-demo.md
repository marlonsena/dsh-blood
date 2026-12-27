# Demo video: dsh-blood vs official DSH (live-measured)

Video: `benchmarks/demo/demo.mp4` — 1280x720, 30 fps, h264, 49.7 s.
Recording script: `benchmarks/demo/demo.sh` (measures live, renders PIL
frames, encodes with ffmpeg). Raw numbers from the recording run:
`benchmarks/demo/measurements.json` (regenerated on every run).
No `src/` changes. No LLM turn is shown (needs API-key handling); the
video ends on the scoreboard card.

## What is shown, section by section

1. **Title card.** dsh-blood, DeepSeek Harness motor in Blood. Subtitle
   carries measured repo facts: binary 2.84 MB, `blood test`
   361 passed (parsed from
   `benchmarks/RESULTS-perf-session.md`), official 0.3.0-rc.4
   vs blood dsh-blood 0.1.0.
2. **Startup race x10.** `dsh --version` vs `dsh-blood --version`,
   interleaved, every run printed live, medians at the end.
3. **Memory.** `/usr/bin/time -v` max RSS for the same job
   (`--version`) on both sides; blood `doctor` RSS also shown.
4. **Parallel density.** 20 real `dsh-blood acp` processes spawned live
   (initialize handshake each), summed VmRSS from `/proc/<pid>/status`
   counting up on screen. Official side is a **projection, labeled as
   such in the video**: 20 x 269.6 MB
   measured web-idle RSS (`benchmarks/RESULTS-engine-2026-12-26.md`).
   Official DSH was never spawned x20.
5. **Tool race.** Search: bgrep vs grep -r (GNU grep; rg not installed here), pattern
   `session` over `src/`, median of 5. JSON: bjq vs jq
   `select(.v>500)` over a generated 80000-line
   (1.66 MB) NDJSON, median of 5, output match counts equal.
6. **Scoreboard.** All rows computed in-script from the measured
   medians above. Density ratio carries `*` for projected.

## Numbers measured during this recording

| Metric | Official DSH | dsh-blood | Ratio |
|---|---:|---:|---:|
| Startup `--version`, median of 10 | 155.23 ms | 1.35 ms | 115x |
| Startup runs, official (ms) | 186.28, 172.59, 164.06, 162.41, 152.03, 145.11, 158.18, 152.28, 151.82, 151.75 | | |
| Startup runs, blood (ms) | | 1.45, 1.4, 1.5, 1.32, 1.37, 1.36, 1.3, 1.33, 1.33, 1.26 | |
| RSS `--version` (`/usr/bin/time -v`) | 71.27 MB | 2.43 MB | 29.3x |
| RSS blood `doctor` | | 2.8 MB | |
| 20 concurrent `acp`, sum VmRSS | 5392.0 MB (projected*) | 74.34 MB | 73x* |
| Per-process RSS (blood acp) | 269.6 MB web idle (measured constant) | 3.72 MB | |
| Repo search `session` in `src/`, median of 5 | 4.65 ms (grep -r (GNU grep; rg not installed here)) | 8.32 ms (bgrep) | 0.56x |
| Search matches | 1712 lines | 1712 lines | equal: True |
| NDJSON filter, median of 5 | 200.44 ms (jq) | 27.68 ms (bjq) | 7.24x |
| NDJSON records out | 39920 | 39920 | equal |

Honest row: on this small `src/` tree, GNU grep beats bgrep
(4.65 ms vs 8.32 ms median). The
video shows it as measured; bgrep's documented wins are on large
corpora and logs (see `benchmarks/RESULTS-2026-12-26.md`).

## Re-record

```bash
bash benchmarks/demo/demo.sh
```

Requires python3 + PIL, ffmpeg/ffprobe, `/usr/bin/time`, and the
binaries `dsh` (or `DSH_BIN=...`) and `out/dsh-blood`. The script
re-measures everything, rewrites `measurements.json`, re-renders all
frames and re-encodes `demo.mp4`. If `rg` is on PATH it is used as the
search comparator automatically; otherwise GNU `grep -r` is used and
labeled as such on screen. Runtime: ~85 s total on this machine
(measurements plus 1491 frames at 30 fps).

## Caveats

- WSL2 on the maintainer workstation; numbers do not transfer to bare
  metal or macOS.
- Warm page cache (all corpora already read by earlier runs).
- `--version` startup measures process creation plus entry-point
  dispatch only, not full harness load.
- Official density is a projection from a measured constant
  (269.6 MB web idle x20), not a
  measurement of 20 official processes. It ignores shared pages.
- Test count (361) is parsed from
  `benchmarks/RESULTS-perf-session.md`, not re-run for this video.
  The brief's 363 does not match that file (361/361 on 2026-12-27);
  the file value is what the video shows.
