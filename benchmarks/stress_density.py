#!/usr/bin/env python3
"""Stress test 1/4: parallel process density for `dsh-blood acp`.

Measures, for N = 1, 10, 25, 50, 100, 200 concurrent `dsh-blood acp`
processes: per-process spawn+handshake wall time, handshake success
count, summed VmRSS after a 2 s settle (per-process median/max too),
and failed count.

Also:
  - Idle CPU at N=50: utime+stime delta from /proc/<pid>/stat over 5 s,
    reported as total CPU-seconds consumed while idle.
  - Breaking point: keep spawning (incrementally, one by one) until
    failures appear or the N=500 cap; record where and how failures
    manifest (exception type / partial handshake detail).
  - Official DSH comparison is a PROJECTION ONLY from the measured
    constant in RESULTS-engine-2026-12-26.md (web idle tree RSS
    269.6 MB x N). The official binary is never spawned N times here.

Cleanup: every batch is torn down in a finally block (stdin close ->
terminate -> kill survivors). At the end, our own pids are verified
dead and `pgrep -f dsh-blood` is reported (foreign pids belonging to
other concurrent test runs are listed, never killed).

Binary: benchmarks/../out/dsh-blood (acp mode), built only if missing:
  env PATH="/tmp/bloodtest/llvm/usr/lib/llvm-18/bin:$HOME/.blood/bin:$PATH" \
      LD_LIBRARY_PATH=/tmp/bloodtest/llvm/usr/lib/llvm-18/lib \
      BLOOD_CC=/tmp/bloodtest/clang \
      blood build . --release -o out/dsh-blood

Usage: python3 benchmarks/stress_density.py
Output: tables + one JSON blob on stdout. Writes no files.
"""

import json
import os
import select
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BINARY = REPO_ROOT / "out" / "dsh-blood"

BUILD_ENV = {
    "PATH": "/tmp/bloodtest/llvm/usr/lib/llvm-18/bin:"
            + os.path.expanduser("~/.blood/bin") + ":" + os.environ.get("PATH", ""),
    "LD_LIBRARY_PATH": "/tmp/bloodtest/llvm/usr/lib/llvm-18/lib",
    "BLOOD_CC": "/tmp/bloodtest/clang",
}

INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": 1,
        "clientCapabilities": {},
        "clientInfo": {"name": "stress-density", "version": "0"},
    },
}

HANDSHAKE_TIMEOUT_S = 10.0
SETTLE_S = 2.0
IDLE_CPU_N = 50
IDLE_CPU_WINDOW_S = 5.0
BREAKING_CAP = 500
BREAKING_MAX_CONSECUTIVE_FAILURES = 3
OFFICIAL_WEB_IDLE_MB = 269.6  # measured constant, RESULTS-engine-2026-12-26.md
CLK_TCK = os.sysconf("SC_CLK_TCK")

ALL_SPAWNED_PIDS: set[int] = set()


def ensure_binary() -> None:
    if BINARY.exists():
        return
    print(f"binary missing at {BINARY}; building release...", file=sys.stderr)
    env = {**os.environ, **BUILD_ENV}
    subprocess.run(
        ["blood", "build", ".", "--release", "-o", "out/dsh-blood"],
        cwd=REPO_ROOT, env=env, check=True,
    )
    if not BINARY.exists():
        raise SystemExit(f"build finished but binary still missing: {BINARY}")


def read_rss_mb(pid: int) -> float | None:
    try:
        with open(f"/proc/{pid}/status") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024.0
    except (FileNotFoundError, ProcessLookupError):
        return None
    return None


def read_cpu_ticks(pid: int) -> int | None:
    """utime+stime (clock ticks) from /proc/<pid>/stat."""
    try:
        with open(f"/proc/{pid}/stat") as fh:
            data = fh.read()
    except (FileNotFoundError, ProcessLookupError):
        return None
    rest = data[data.rfind(") ") + 2:].split()
    # rest[0] is field 3 (state); utime is field 14 -> rest[11], stime field 15 -> rest[12]
    return int(rest[11]) + int(rest[12])


def spawn_one() -> tuple[subprocess.Popen, float]:
    """Spawn one process and complete the initialize handshake.

    Returns (process, wall_seconds_from_popen_to_handshake_reply).
    Raises on spawn failure, timeout, EOF, or a bad response.
    """
    t0 = time.perf_counter()
    p = subprocess.Popen(
        [str(BINARY), "acp"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True,
    )
    ALL_SPAWNED_PIDS.add(p.pid)
    try:
        p.stdin.write(json.dumps(INITIALIZE) + "\n")
        p.stdin.flush()
        ready, _, _ = select.select([p.stdout], [], [], HANDSHAKE_TIMEOUT_S)
        if not ready:
            raise TimeoutError(f"pid {p.pid}: no initialize response within {HANDSHAKE_TIMEOUT_S}s")
        line = p.stdout.readline()
        if not line:
            raise EOFError(f"pid {p.pid}: EOF before initialize response (rc={p.poll()})")
        resp = json.loads(line)
        if "result" not in resp:
            raise RuntimeError(f"pid {p.pid}: bad initialize response: {line[:200]!r}")
    except BaseException:
        try:
            p.kill()
            p.wait(timeout=5)
        except Exception:
            pass
        raise
    return p, time.perf_counter() - t0


def cleanup(procs: list[subprocess.Popen]) -> None:
    for p in procs:
        try:
            if p.stdin:
                p.stdin.close()
        except (BrokenPipeError, OSError):
            pass
    for p in procs:
        try:
            p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                p.terminate()
            except OSError:
                pass
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    p.kill()
                except OSError:
                    pass
                try:
                    p.wait(timeout=5)
                except Exception:
                    pass
        except Exception:
            pass


def measure_n(n: int, with_idle_cpu: bool = False) -> dict:
    procs: list[subprocess.Popen] = []
    spawn_times: list[float] = []
    failures: list[dict] = []
    batch_t0 = time.perf_counter()
    idle_cpu = None
    rss: list[float] = []
    try:
        for i in range(n):
            try:
                p, dt = spawn_one()
                procs.append(p)
                spawn_times.append(dt)
            except Exception as exc:  # spawn/handshake failure: record, keep trying
                failures.append({
                    "attempt": i + 1,
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:300],
                })
        batch_wall = time.perf_counter() - batch_t0
        time.sleep(SETTLE_S)
        for p in procs:
            r = read_rss_mb(p.pid)
            if r is not None:
                rss.append(r)
        if with_idle_cpu and procs:
            before = {p.pid: read_cpu_ticks(p.pid) for p in procs}
            time.sleep(IDLE_CPU_WINDOW_S)
            after = {p.pid: read_cpu_ticks(p.pid) for p in procs}
            deltas = [
                (after[pid] - before[pid]) / CLK_TCK
                for pid in before
                if before[pid] is not None and after[pid] is not None
            ]
            idle_cpu = {
                "n_sampled": len(deltas),
                "window_s": IDLE_CPU_WINDOW_S,
                "total_cpu_seconds": round(sum(deltas), 4),
                "per_process_cpu_seconds": round(sum(deltas) / len(deltas), 4) if deltas else None,
                "max_per_process_cpu_seconds": round(max(deltas), 4) if deltas else None,
            }
    finally:
        cleanup(procs)
    return {
        "n_requested": n,
        "n_alive_after_settle": len(rss),
        "handshake_ok": len(spawn_times),
        "failed_count": len(failures),
        "failures": failures[:10],
        "batch_wall_s": round(batch_wall, 3),
        "spawn_wall_per_process_s": {
            "median": round(statistics.median(spawn_times), 4) if spawn_times else None,
            "mean": round(statistics.mean(spawn_times), 4) if spawn_times else None,
            "max": round(max(spawn_times), 4) if spawn_times else None,
        },
        "sum_rss_mb": round(sum(rss), 1),
        "median_rss_mb": round(statistics.median(rss), 2) if rss else None,
        "max_rss_mb": round(max(rss), 2) if rss else None,
        "idle_cpu": idle_cpu,
    }


def breaking_point() -> dict:
    """Spawn incrementally (one at a time, all concurrent) up to the cap,
    stopping after BREAKING_MAX_CONSECUTIVE_FAILURES in a row."""
    procs: list[subprocess.Popen] = []
    failures: list[dict] = []
    consecutive = 0
    stopped_at_attempt = None
    try:
        for attempt in range(1, BREAKING_CAP + 1):
            try:
                p, _ = spawn_one()
                procs.append(p)
                consecutive = 0
            except Exception as exc:
                failures.append({
                    "attempt": attempt,
                    "concurrent_ok_so_far": len(procs),
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:300],
                })
                consecutive += 1
                if consecutive >= BREAKING_MAX_CONSECUTIVE_FAILURES:
                    stopped_at_attempt = attempt
                    break
        time.sleep(SETTLE_S)
        rss = [r for p in procs if (r := read_rss_mb(p.pid)) is not None]
        peak_concurrent = len(procs)
        sum_rss = round(sum(rss), 1)
    finally:
        cleanup(procs)
    reached_cap = peak_concurrent >= BREAKING_CAP and not failures
    return {
        "cap": BREAKING_CAP,
        "peak_concurrent_ok": peak_concurrent,
        "reached_cap_without_failure": reached_cap,
        "stopped_at_attempt": stopped_at_attempt,
        "failure_count": len(failures),
        "failures_sample": failures[:10],
        "sum_rss_mb_at_peak": sum_rss,
        "median_rss_mb_at_peak": round(statistics.median(rss), 2) if rss else None,
        "verdict": (
            f"cap N={BREAKING_CAP} reached with zero failures; breaking point > {BREAKING_CAP}"
            if reached_cap else
            f"first failure at concurrent_ok={failures[0]['concurrent_ok_so_far'] if failures else 'n/a'}; "
            f"see failures_sample"
        ),
    }


def verify_cleanup() -> dict:
    time.sleep(0.5)
    ours_alive = []
    for pid in ALL_SPAWNED_PIDS:
        try:
            os.kill(pid, 0)
            ours_alive.append(pid)
        except ProcessLookupError:
            pass
        except PermissionError:
            ours_alive.append(pid)
    try:
        out = subprocess.run(
            ["pgrep", "-f", "dsh-blood"], capture_output=True, text=True, timeout=10,
        )
        pgrep_pids = [int(x) for x in out.stdout.split() if x.strip().isdigit()]
    except Exception as exc:
        pgrep_pids = []
        return {"ours_alive": ours_alive, "pgrep_f_dsh_blood": pgrep_pids,
                "pgrep_error": f"{type(exc).__name__}: {exc}"}
    foreign = [p for p in pgrep_pids if p not in ALL_SPAWNED_PIDS]
    return {
        "ours_alive": ours_alive,
        "pgrep_f_dsh_blood": pgrep_pids,
        "foreign_pids_not_ours_left_untouched": foreign,
    }


def main() -> int:
    ensure_binary()
    uname = subprocess.run(["uname", "-a"], capture_output=True, text=True).stdout.strip()
    info = {
        "measured_at_local": datetime.now().astimezone().isoformat(),
        "uname": uname,
        "nproc": os.cpu_count(),
        "binary": str(BINARY),
        "binary_bytes": BINARY.stat().st_size,
        "clk_tck": CLK_TCK,
        "settle_s": SETTLE_S,
    }
    print("=== stress_density: parallel process density ===")
    print(f"date_local: {info['measured_at_local']}")
    print(f"uname: {uname}")
    print(f"nproc: {info['nproc']}  binary: {BINARY} ({info['binary_bytes']} bytes)")
    print()

    # Warmup (not counted): one full spawn+handshake+teardown cycle.
    print("warmup: 1 process spawn+handshake+teardown (not counted)")
    wp, _ = spawn_one()
    cleanup([wp])
    print("warmup ok\n")

    ns = [1, 10, 25, 50, 100, 200]
    results = []
    for n in ns:
        r = measure_n(n, with_idle_cpu=(n == IDLE_CPU_N))
        results.append(r)
        sw = r["spawn_wall_per_process_s"]
        print(
            f"N={n:>4}  ok={r['handshake_ok']:>4}  failed={r['failed_count']}  "
            f"batch_wall={r['batch_wall_s']:.2f}s  spawn_med={sw['median']}s "
            f"spawn_max={sw['max']}s  sumRSS={r['sum_rss_mb']:.1f}MB "
            f"medRSS={r['median_rss_mb']}MB maxRSS={r['max_rss_mb']}MB"
        )
        if r["failures"]:
            print(f"       failures: {r['failures']}")
        if r["idle_cpu"]:
            ic = r["idle_cpu"]
            print(
                f"       IDLE CPU (N={IDLE_CPU_N}, {ic['window_s']}s window): "
                f"total={ic['total_cpu_seconds']} CPU-s  per-process={ic['per_process_cpu_seconds']} CPU-s  "
                f"max-per-process={ic['max_per_process_cpu_seconds']} CPU-s  sampled={ic['n_sampled']}"
            )
    print()

    print(f"breaking point probe: spawning incrementally up to cap N={BREAKING_CAP}...")
    bp = breaking_point()
    print(f"breaking: peak_concurrent_ok={bp['peak_concurrent_ok']}  failures={bp['failure_count']}  "
          f"sumRSS_at_peak={bp['sum_rss_mb_at_peak']}MB  verdict: {bp['verdict']}")
    if bp["failures_sample"]:
        print(f"breaking failures_sample: {bp['failures_sample']}")
    print()

    cleanup_check = verify_cleanup()
    print(f"cleanup: ours_alive={cleanup_check['ours_alive']}  "
          f"pgrep_-f_dsh-blood={cleanup_check['pgrep_f_dsh_blood']}  "
          f"foreign_left_untouched={cleanup_check['foreign_pids_not_ours_left_untouched']}")
    print()

    print("official DSH projection (NOT measured; 269.6 MB web idle x N, RESULTS-engine-2026-12-26.md):")
    for n in ns + [BREAKING_CAP]:
        print(f"  N={n:>4}  official_projected={OFFICIAL_WEB_IDLE_MB * n:,.1f} MB")
    print()

    payload = {
        "info": info,
        "results": results,
        "breaking_point": bp,
        "cleanup_check": cleanup_check,
        "official_projection": {
            "constant_mb_per_process_web_idle_from_RESULTS_engine": OFFICIAL_WEB_IDLE_MB,
            "projected_mb_by_n": {str(n): round(OFFICIAL_WEB_IDLE_MB * n, 1) for n in ns + [BREAKING_CAP]},
            "note": "projection only (constant x N); official DSH was not spawned N times",
        },
    }
    print("```json")
    print(json.dumps(payload, indent=2))
    print("```")
    ok = all(r["failed_count"] == 0 for r in results) and not cleanup_check["ours_alive"]
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
