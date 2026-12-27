# Stress test 1/4: parallel process density, 2026-12-26

`dsh-blood acp` spawned at N = 1, 10, 25, 50, 100, 200 concurrent
processes, plus an incremental breaking-point probe up to N = 500.
Script: `benchmarks/stress_density.py`. Binary: `out/dsh-blood`
(1,139,944 bytes, already present; no rebuild needed).

## Measured

| N | handshake ok | failed | batch wall (spawn+handshake all) | spawn per process, median (max) | sum VmRSS after 2 s settle | per-process median RSS | per-process max RSS |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 1 | 0 | 0.002 s | 2.3 ms (2.3 ms) | 2.4 MB | 2.42 MB | 2.42 MB |
| 10 | 10 | 0 | 0.023 s | 2.4 ms (4.2 ms) | 24.6 MB | 2.48 MB | 2.53 MB |
| 25 | 25 | 0 | 0.063 s | 2.4 ms (5.3 ms) | 61.5 MB | 2.48 MB | 2.49 MB |
| 50 | 50 | 0 | 0.107 s | 1.9 ms (3.3 ms) | 123.1 MB | 2.48 MB | 2.49 MB |
| 100 | 100 | 0 | 0.192 s | 1.7 ms (3.2 ms) | 246.4 MB | 2.48 MB | 2.52 MB |
| 200 | 200 | 0 | 0.374 s | 1.7 ms (3.1 ms) | 493.4 MB | 2.48 MB | 2.52 MB |

Handshake = one JSON-RPC `initialize` line in, one response with
`result` out, per process. Spawning is sequential per batch
(spawn + handshake, then next); all N processes are resident
concurrently during the settle and the RSS sample.

Idle CPU at N = 50: `utime + stime` from `/proc/<pid>/stat` sampled
either side of a 5 s sleep. Delta = 0 ticks for all 50 processes:
**0.0 total CPU-seconds consumed while idle**. At `SC_CLK_TCK = 100`
the resolution floor is 10 ms per process, so the true value is
below 0.01 CPU-s per process (below 0.5 CPU-s total worst case,
measured 0.0).

## Breaking point

Incremental probe (one spawn + handshake at a time, all kept
resident): **cap N = 500 reached with zero failures**. No exception,
no partial handshake, no timeout at any attempt. Sum VmRSS at 500
concurrent = 1,231.2 MB (median 2.48 MB per process). Breaking point
is therefore **> 500** on this machine and these limits; the probe
stopped at the cap by design, not at a failure. Machine limits at
run time: `ulimit -u` (max user processes) 63,715, `ulimit -n` (open
files) 1,048,576, RAM 15,939 MB, 24 cores. None were approached:
500 processes used about 7.7% of RAM by summed VmRSS.

Failure manifestation: none observed. The script records failures
per attempt (exception type, message, concurrent-ok count) and stops
the probe after 3 consecutive failures; that path never triggered.

Cleanup: every batch torn down in a `finally` block (stdin close,
then terminate, then kill survivors). Verification at end: zero of
this script's own pids alive. `pgrep -f dsh-blood` at that moment
listed 6 foreign pids belonging to a sibling stress run executing in
parallel (`stress_tools.py`); they were left untouched and exited on
their own. A follow-up `pgrep -af '[d]sh-blood'` after this run
showed no `out/dsh-blood` process alive.

## Official DSH comparison: projection only, not measurement

Official DSH was **not** spawned N times. Projection = measured
constant from `RESULTS-engine-2026-12-26.md` (official web idle tree
RSS 269.6 MB per process) multiplied by N, ignoring shared pages and
contention. Labeled projection, asymmetric bases (concurrent ACP
daemon here vs web server idle there).

| N | dsh-blood sum VmRSS (measured) | Official projected (269.6 MB x N) |
|---:|---:|---:|
| 1 | 2.4 MB | 269.6 MB |
| 10 | 24.6 MB | 2,696.0 MB |
| 25 | 61.5 MB | 6,740.0 MB |
| 50 | 123.1 MB | 13,480.0 MB |
| 100 | 246.4 MB | 26,960.0 MB |
| 200 | 493.4 MB | 53,920.0 MB |
| 500 | 1,231.2 MB | 134,800.0 MB |

By the measured per-process medians the ratio is about 109x
(269.6 MB vs 2.48 MB). At N = 50 the official projection alone
(13,480 MB) approaches the 15,939 MB RAM of this machine.

## Methodology

- Machine: `Linux Sena 6.18.33.2-microsoft-standard-WSL2 #1 SMP
  PREEMPT_DYNAMIC Thu Jun 18 21:54:43 UTC 2026 x86_64 x86_64 x86_64
  GNU/Linux`, 24 cores, 15,939 MB RAM.
- Date: 2026-12-26T22:47:40-03:00 (America/Sao_Paulo).
- Binary: `/home/marlon/dsh-blood/out/dsh-blood`, `acp` mode, already
  built (no rebuild; build env recorded in the script header).
- Warmup: one full spawn + handshake + teardown cycle before the
  measured batches, not counted.
- Per batch: spawn processes one at a time, each timed from `Popen`
  to the `initialize` response (10 s handshake timeout via `select`);
  failures counted per attempt and recorded with exception type.
  Then 2 s settle, VmRSS summed from `/proc/<pid>/status`
  (KB to MB), per-process median/max recorded. Every process must
  have answered `initialize` to count as handshake-ok.
- Idle CPU: `/proc/<pid>/stat` utime (field 14) + stime (field 15)
  deltas over a 5 s window at N = 50, divided by `SC_CLK_TCK` (100).
- Breaking probe: fresh batch, spawn+handshake incrementally one at
  a time with all processes resident, up to cap N = 500, stopping
  after 3 consecutive failures.

## Caveats

- WSL2: `/proc` VmRSS is the metric; it is resident set size, not PSS.
- Summed VmRSS double-counts shared pages across the N processes
  (shared libraries, mappings), so sums are upper bounds on unique
  memory. Per-process median (2.48 MB) is the cleaner density number.
- Spawning is serialized by the harness (one handshake at a time);
  a true simultaneous fork burst could show different contention.
  Batch wall still measures time to N healthy resident processes.
- Idle means post-handshake, blocked on stdin. No model call, tool
  call, or child `curl` is running; a turn in flight costs more.
- Idle CPU resolution is 10 ms per process (`SC_CLK_TCK = 100`);
  0.0 measured means below one tick of delta per process in 5 s.
- Sibling stress runs executed in parallel on the same machine;
  timings carry that background load. RSS and counts are unaffected.
- Official column is a projection from a single measured constant
  (web idle tree) in `RESULTS-engine-2026-12-26.md`, not a spawn
  measurement of the official binary.
