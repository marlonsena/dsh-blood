#!/usr/bin/env python3
"""Real long-lived idle RSS measurement for dsh-blood in `acp` mode.

Purpose: replace the doctor-proxy idle numbers in
benchmarks/RESULTS-engine-2026-12-26.md with a genuine idle measurement.
`dsh-blood acp` blocks reading stdin after answering `initialize`, so a
spawned subprocess that has answered initialize and then sits idle is a
real long-lived daemon, not a short-lived proxy process.

Method, per process count N:
  1. Spawn N `dsh-blood acp` subprocesses.
  2. Send one JSON-RPC `initialize` line to each; read the response
     (a reply proves the process is healthy and past startup).
  3. Wait 1 s to settle, then sum VmRSS from /proc/<pid>/status
     (KB -> MB), and record per-process median/min/max.
  4. Close stdin; expect exit code 0 from every process.

Usage:
  python3 benchmarks/acp_idle_bench.py            # N = 1, 5, 20
  python3 benchmarks/acp_idle_bench.py --quick    # N = 1, 5
  python3 benchmarks/acp_idle_bench.py --json     # also write benchmarks/raw/acp-idle-<ts>.json

Binary: /home/marlon/dsh-blood/out/dsh-blood by default (override with
--binary). If missing, it is built in the repo root with:
  env PATH="/tmp/bloodtest/llvm/usr/lib/llvm-18/bin:$HOME/.blood/bin:$PATH" \
      LD_LIBRARY_PATH=/tmp/bloodtest/llvm/usr/lib/llvm-18/lib \
      BLOOD_CC=/tmp/bloodtest/clang \
      blood build . --release -o out/dsh-blood

Official comparison arm: there is no simple official idle ACP server
binary to spawn idly (`dsh --help` exposes no acp/server mode; only
`dsh headless`, which runs one task and exits), so this script does NOT
fake one. Instead the table carries two REFERENCE constants, labeled as
such and not measured in this run:
  - official `dsh --version` RSS 69.6 MB (RESULTS-engine-2026-12-26.md)
  - official web idle tree RSS 269.6 MB (engine_bench, temp HOME)
Any future official spawn must use a temp HOME under /tmp, never the
real user profile roots.

Caveats:
  - WSL2 /proc VmRSS is the metric; it is resident set size, not PSS.
  - The summed RSS double-counts shared pages across the N processes
    (shared libraries, shared file mappings), so the sum is an upper
    bound on unique memory, not a PSS total.
  - While idle, the child `curl` the agent uses for model calls is not
    running; this measures the idle daemon only, not a turn in flight.
  - RSS is sampled once after a 1 s settle; pages touched during
    startup may still be resident.
  - Reference constants for the official arm come from a different
    measurement (short-lived --version / web idle probe), so the
    comparison is asymmetric by construction and labeled as such.
"""

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BINARY = REPO_ROOT / "out" / "dsh-blood"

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
        "clientInfo": {"name": "acp-idle-bench", "version": "0"},
    },
}

# REFERENCE constants (not measured in this run); see docstring.
OFFICIAL_VERSION_RSS_MB = 69.6
OFFICIAL_WEB_IDLE_RSS_MB = 269.6


def ensure_binary(binary: Path) -> None:
    if binary.exists():
        return
    print(f"binary missing at {binary}; building release...", file=sys.stderr)
    env = {**os.environ, **BUILD_ENV}
    subprocess.run(
        ["blood", "build", ".", "--release", "-o", "out/dsh-blood"],
        cwd=REPO_ROOT, env=env, check=True,
    )
    if not binary.exists():
        raise SystemExit(f"build finished but binary still missing: {binary}")


def read_rss_mb(pid: int) -> float:
    with open(f"/proc/{pid}/status") as fh:
        for line in fh:
            if line.startswith("VmRSS:"):
                kb = int(line.split()[1])
                return kb / 1024.0
    raise RuntimeError(f"VmRSS not found for pid {pid}")


def measure_n(binary: Path, n: int, settle_s: float = 1.0) -> dict:
    procs = []
    try:
        for _ in range(n):
            p = subprocess.Popen(
                [str(binary), "acp"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                text=True,
            )
            procs.append(p)
            p.stdin.write(json.dumps(INITIALIZE) + "\n")
            p.stdin.flush()
            line = p.stdout.readline()
            if not line:
                raise RuntimeError(f"pid {p.pid}: no initialize response (EOF)")
            resp = json.loads(line)
            if "result" not in resp:
                raise RuntimeError(f"pid {p.pid}: bad initialize response: {line[:200]!r}")
        time.sleep(settle_s)
        rss = [read_rss_mb(p.pid) for p in procs]
    finally:
        exit_codes = []
        for p in procs:
            try:
                if p.stdin:
                    p.stdin.close()
            except BrokenPipeError:
                pass
            try:
                exit_codes.append(p.wait(timeout=10))
            except subprocess.TimeoutExpired:
                p.kill()
                exit_codes.append(f"timeout(killed, rc={p.wait(timeout=5)})")
    return {
        "n": n,
        "rss_mb_per_process": [round(x, 2) for x in rss],
        "sum_rss_mb": round(sum(rss), 2),
        "median_rss_mb": round(statistics.median(rss), 2),
        "min_rss_mb": round(min(rss), 2),
        "max_rss_mb": round(max(rss), 2),
        "exit_codes": exit_codes,
        "all_exit_0": all(c == 0 for c in exit_codes),
    }


def render_table(results: list[dict]) -> str:
    lines = [
        "| Processes (N) | dsh-blood idle sum RSS (measured) | per-process median | per-process min | per-process max | exit codes |",
        "|---:|---:|---:|---:|---:|---|",
    ]
    for r in results:
        codes = ",".join(str(c) for c in r["exit_codes"])
        lines.append(
            f"| {r['n']} | {r['sum_rss_mb']:.1f} MB | {r['median_rss_mb']:.1f} MB "
            f"| {r['min_rss_mb']:.1f} MB | {r['max_rss_mb']:.1f} MB | {codes} |"
        )
    lines += [
        "",
        "Official DSH reference constants (NOT measured in this run, asymmetric bases):",
        "",
        "| Reference | RSS |",
        "|---|---:|",
        f"| official `dsh --version` RSS (RESULTS-engine-2026-12-26.md) | {OFFICIAL_VERSION_RSS_MB:.1f} MB |",
        f"| official web idle tree RSS (engine_bench, temp HOME) | {OFFICIAL_WEB_IDLE_RSS_MB:.1f} MB |",
        f"| official web idle projected x5 / x20 (269.6 x N, for scale) | {OFFICIAL_WEB_IDLE_RSS_MB*5:.1f} MB / {OFFICIAL_WEB_IDLE_RSS_MB*20:.1f} MB |",
    ]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--quick", action="store_true", help="N = 1, 5 (default: 1, 5, 20)")
    ap.add_argument("--binary", type=Path, default=DEFAULT_BINARY)
    ap.add_argument("--json", action="store_true",
                    help="also write benchmarks/raw/acp-idle-<ts>.json")
    args = ap.parse_args()

    ensure_binary(args.binary)
    ns = [1, 5] if args.quick else [1, 5, 20]

    results = [measure_n(args.binary, n) for n in ns]
    table = render_table(results)
    print(table)

    if args.json:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out = REPO_ROOT / "benchmarks" / "raw" / f"acp-idle-{ts}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "measured_at": datetime.now(timezone.utc).isoformat(),
            "binary": str(args.binary),
            "binary_bytes": args.binary.stat().st_size,
            "method": "spawn `dsh-blood acp`, initialize handshake, 1s settle, sum VmRSS from /proc/<pid>/status",
            "results": results,
            "official_reference_constants_mb": {
                "dsh_version_rss": OFFICIAL_VERSION_RSS_MB,
                "web_idle_rss": OFFICIAL_WEB_IDLE_RSS_MB,
                "note": "reference constants from RESULTS-engine-2026-12-26.md / engine_bench, not measured in this run",
            },
        }
        out.write_text(json.dumps(payload, indent=2) + "\n")
        print(f"\nJSON written: {out}", file=sys.stderr)

    return 0 if all(r["all_exit_0"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
