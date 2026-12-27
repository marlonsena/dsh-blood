# Engine benchmarks, 2026-12-26 (Phase 1 binary)

Measured on the maintainer machine (WSL2, same conditions as
`RESULTS-2026-12-26.md`). Script: `benchmarks/engine_bench.py`.
Phase 1 binary: `out/dsh-blood`, 775 KB, version 0.1.0.

## Measured

| Metric | dsh-blood (Blood) | Official DSH (Node) |
|---|---:|---:|
| `--version` startup (median) | 1.19 ms | 172.85 ms |
| `--version` RSS (median of 7, `/usr/bin/time -v`) | 2.1 MB | 69.6 MB |
| `doctor` RSS (short-lived process) | 2.2 MB | (no equivalent) |
| Binary / entry | 0.72 MB binary | shim script |
| Installed tree | 0.7 MB | 739.3 MB |

Official web server idle probe (isolated temp HOME under /tmp, killed
after): time-to-ready 3,416.5 ms, idle tree RSS 269.6 MB.

## Projection (not measurement)

Per-process RSS multiplied, ignoring shared pages and contention.
dsh-blood uses the `doctor` proxy (no long-lived idle mode exists yet);
official uses measured idle web RSS. Asymmetric bases, labeled as such.

| Processes | dsh-blood projected | Official projected |
|---:|---:|---:|
| 1 | 2.2 MB | 269.6 MB |
| 5 | 11.0 MB | 1,348.2 MB |
| 20 | 44.1 MB | 5,392.7 MB |
| 50 | 110.2 MB | 13,481.6 MB |

## Caveats

- `--version` measures process creation plus entry dispatch, not first
  token or full profile load for either runtime.
- Until dsh-blood gains a long-lived idle/server mode, its density
  numbers are projections from a short-lived proxy process.
- Re-run after Phase 2/3 with a real ACP subprocess idle measurement
  (official driver spawning dsh-blood) to replace the proxy.

## Update: real ACP idle measurement (same day, Phase 4)

Script `benchmarks/acp_idle_bench.py` spawns `dsh-blood acp`
subprocesses (healthy after `initialize`), settles 1 s, sums VmRSS
from /proc. This replaces the doctor proxy above with a genuine
long-lived idle process.

| Processes | dsh-blood idle sum RSS (measured) | Per process (median) |
|---:|---:|---:|
| 1 | 2.4 MB | 2.4 MB |
| 5 | 12.2 MB | 2.4 MB |
| 20 | 49.8 MB | 2.5 MB |

All processes exited 0 on stdin EOF. Official references remain
unmeasured in this run (no idle ACP server binary exposed by the
official CLI): `--version` RSS 69.6 MB, web idle 269.6 MB.

## Update: official density MEASURED (2026-12-27, replaces projection)

Script `benchmarks/measure_official_density.py` spawned 1/5/10/20
isolated official `dsh web` servers (temp HOME/DSH_HOME under /tmp,
127.0.0.1 ephemeral ports, killed after; the pre-existing user
server on port 3080 was not touched). VmRSS from /proc status,
PSS from smaps_rollup, summed over each server process tree
(single-node trees observed).

| N | Official VmRSS sum | Official PSS sum | Blood VmRSS sum (measured) | Blood PSS sum (measured) |
|---:|---:|---:|---:|---:|
| 1 | 194.0 MB | 147.0 MB | 3.66 MB | ~0.32 MB |
| 5 | 993.2 MB | 715.5 MB | — | — |
| 10 | 1,985.4 MB | 1,396.7 MB | — | — |
| 20 | 3,971.3 MB | 2,750.0 MB | 73.3 MB | 6.46 MB |

Ratios at N=20: VmRSS 54x, PSS 426x in Blood's favor. Per-process
official PSS ~137.5 MB vs Blood ~0.32 MB. The demo video's 5,392 MB
figure was a projection from the single-server web idle constant
(269.6 MB, GUI-loaded server); the measured idle web server here
is ~194 MB VmRSS — use this table, not the projection, for claims.

## Update: motor-only density measured (ACP profile, no GUI)

The web-server numbers above bundle the GUI gateway with the motor.
For an apples-to-apples motor comparison, `benchmarks/measure_official_acp_density.py`
spawns isolated official processes under the `acp` profile (the
subprocess-agent server: full plugin graph, no web serving),
sends initialize, settles, and sums VmRSS/PSS over each tree:

| N | Official ACP VmRSS sum | Official ACP PSS sum |
|---:|---:|---:|
| 1 | 221.5 MB | 174.1 MB |
| 5 | 1,081.9 MB | 806.3 MB |
| 10 | 2,098.9 MB | 1,516.5 MB |

Per process: ~213-221 MB VmRSS, ~155-174 MB PSS. Blood ACP mode
measured: 3.67 MB VmRSS / ~0.32 MB PSS per process (20 procs:
73.3 MB / 6.46 MB). Motor-only ratios at matched N: ~57x VmRSS,
~485x PSS per process. The motor-only official process costs as
much as the web server because both boot the same Cordis plugin
graph in one Node process; the GUI bundle adds comparatively
little — Node + plugins + V8 heap dominate.
