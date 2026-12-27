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
