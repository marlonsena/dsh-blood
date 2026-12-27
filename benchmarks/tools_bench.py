#!/usr/bin/env python3
"""tools_bench.py - Blood native tools vs incumbent CLIs (formalized harness).

Formalizes the ad-hoc script used for RESULTS-2026-12-26.md
(original: /tmp/bloodtest/bench.py, kept logic, hardcoded paths removed).

stdout is clean markdown tables (progress goes to stderr, paste-ready).
Raw runs can be persisted as JSON with --json (default: benchmarks/raw/,
already gitignored; summaries belong in benchmarks/*.md).

Config precedence: CLI arg > BENCH_* env var > default (see Config below).
Missing binary/corpus => that row is skipped with a warning, never a crash.

Examples:
  python3 benchmarks/tools_bench.py                # full: 5-7 runs/task
  python3 benchmarks/tools_bench.py --quick        # smoke: 3 runs, 1 warmup
  python3 benchmarks/tools_bench.py --quick --json # + raw JSON in benchmarks/raw/
  BENCH_REPO=/path/to/repo python3 benchmarks/tools_bench.py --filter grep
"""
import argparse
import hashlib
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOME = Path.home()


def env_or(name: str, cli, default: str) -> str:
    if cli:
        return cli
    return os.environ.get(name) or default


class Config:
    """All paths in one place. Defaults match the 2026-12-26 measurement box."""

    def __init__(self, args: argparse.Namespace):
        self.blood_bin = Path(env_or(
            "BENCH_BLOOD_BIN", args.blood_bin, "/tmp/bloodtest/bin"))
        self.rivals_bin = Path(env_or(
            "BENCH_RIVALS_BIN", args.rivals_bin,
            "/tmp/bloodtest/rivals/root/usr/bin"))
        self.jq = Path(env_or(
            "BENCH_JQ", args.jq, str(HOME / ".local/bin/jq")))
        self.biglog = Path(env_or(
            "BENCH_BIGLOG", args.biglog, "/tmp/bloodtest/big.log"))
        self.ndjson = Path(env_or(
            "BENCH_NDJSON", args.ndjson, "/tmp/bloodtest/data.ndjson"))
        self.repo = Path(env_or(
            "BENCH_REPO", args.repo, "/tmp/bloodtest/blood-repo"))
        self.time_bin = env_or("BENCH_TIME_BIN", args.time_bin, "/usr/bin/time")
        # dust is bdu's stated baseline; GNU du is only a weak fallback (see README).
        self.dust = env_or("BENCH_DUST", args.dust, "") or shutil.which("dust") or ""
        self.quick = args.quick
        self.runs_override = args.runs
        self.warmup = 1 if args.quick else args.warmup
        self.startup_runs = 10 if args.quick else args.startup_runs
        self.startup_warmup = 3 if args.quick else args.startup_warmup
        self.filter = args.filter or ""

    def blood(self, name: str) -> Path:
        return self.blood_bin / name

    def rival(self, name: str) -> Path:
        return self.rivals_bin / name

    def bawk(self) -> Path:
        """bawk2 in the bench bin dir; installed copy is named bawk."""
        b2 = self.blood("bawk2")
        return b2 if b2.exists() else self.blood("bawk")

    def du_rival(self) -> tuple[str, list[str]]:
        """(label, argv-prefix) for the bdu incumbent column."""
        if self.dust:
            return "dust", [self.dust]
        return "du (weak baseline, dust not found)", ["/usr/bin/du", "-sh"]


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def norm_lines(b: bytes) -> bytes:
    """fd/bfd emit './x' vs 'x'; sort so ordering + prefix never false-diff."""
    lines = [l[2:] if l.startswith(b"./") else l for l in b.splitlines()]
    return b"\n".join(sorted(lines))


def parse_rss_kb(stderr: bytes) -> int | None:
    for line in stderr.decode(errors="ignore").splitlines():
        if "Maximum resident set size" in line:
            try:
                return int(line.rsplit(" ", 1)[-1])
            except ValueError:
                return None
    return None


def run_timed(cmd, cfg: Config, cwd=None, runs=5, verify=False):
    """Warmup + N timed runs under /usr/bin/time -v. Median time/RSS.

    Timing wraps the /usr/bin/time process itself (same as the original
    bench), so a constant ~1ms harness overhead is included in every tool.
    """
    prefix = [cfg.time_bin, "-v"] if Path(cfg.time_bin).exists() else list(cmd[:0])
    if not prefix:
        log(f"  warn: {cfg.time_bin} not found, timings without RSS")
    times, rss_kb, hashes, ok, last_out = [], [], set(), True, b""
    for i in range(cfg.warmup + runs):
        t0 = time.perf_counter()
        p = subprocess.run(prefix + list(cmd), cwd=cwd,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        dt = time.perf_counter() - t0
        if i < cfg.warmup:
            continue
        times.append(dt)
        kb = parse_rss_kb(p.stderr)
        if kb is not None:
            rss_kb.append(kb)
        last_out = p.stdout
        if verify:
            hashes.add(hashlib.sha256(norm_lines(p.stdout)).hexdigest())
        if p.returncode not in (0, 1):  # 1 = grep/harness "no match", still valid
            ok = False
    return {
        "median_ms": statistics.median(times) * 1000 if times else None,
        "times_ms": [round(t * 1000, 3) for t in times],
        "rss_median_mb": (statistics.median(rss_kb) / 1024) if rss_kb else None,
        "rss_kb_samples": rss_kb,
        "hashes": sorted(hashes),
        "n_hashes": len(hashes),
        "output_len": len(last_out),
        "ok": ok,
    }


def startup_median(path: Path, cfg: Config) -> dict:
    for _ in range(cfg.startup_warmup):
        subprocess.run([str(path), "--version"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ts = []
    for _ in range(cfg.startup_runs):
        t0 = time.perf_counter()
        subprocess.run([str(path), "--version"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        ts.append(time.perf_counter() - t0)
    return {
        "label": path.name,
        "path": str(path),
        "startup_median_ms": round(statistics.median(ts) * 1000, 3) if ts else None,
        "startup_times_ms": [round(t * 1000, 3) for t in ts],
        "size_mb": round(path.stat().st_size / 1e6, 2) if path.exists() else None,
    }


def task_runs(cfg: Config, full: int) -> int:
    if cfg.runs_override:
        return cfg.runs_override
    return 3 if cfg.quick else full


def build_tasks(cfg: Config):
    """(name, blood_cmd, rival_cmd, blood_label, rival_label, cwd, runs, verify, needs)"""
    du_label, du_cmd = cfg.du_rival()
    repo, log_f, nd = str(cfg.repo), str(cfg.biglog), str(cfg.ndjson)
    return [
        ("grep-literal-repo",
         [str(cfg.blood("bgrep")), "-c", "std.Unsafe", repo],
         [str(cfg.rival("rg")), "-c", "std.Unsafe", repo],
         "bgrep", "rg", None, 5, True, [cfg.blood("bgrep"), cfg.rival("rg"), cfg.repo]),
        ("grep-i-word-repo",
         [str(cfg.blood("bgrep")), "-i", "-w", "-c", "retry", repo],
         [str(cfg.rival("rg")), "-i", "-w", "-c", "retry", repo],
         "bgrep", "rg", None, 5, True, [cfg.blood("bgrep"), cfg.rival("rg"), cfg.repo]),
        ("grep-count-log",
         [str(cfg.blood("bgrep")), "-c", "ERROR", log_f],
         [str(cfg.rival("rg")), "-c", "ERROR", log_f],
         "bgrep", "rg", None, 7, True, [cfg.blood("bgrep"), cfg.rival("rg"), cfg.biglog]),
        ("find-blood-files",
         [str(cfg.blood("bfd")), "-e", "blood", "."],
         [str(cfg.rival("fdfind")), "-t", "f", "-e", "blood", "."],
         "bfd", "fd", repo, 7, True, [cfg.blood("bfd"), cfg.rival("fdfind"), cfg.repo]),
        ("jq-filter",
         [str(cfg.blood("bjq")), "-c", "select(.v>500)", nd],
         [str(cfg.jq), "-c", "select(.v>500)", nd],
         "bjq", "jq", None, 7, True, [cfg.blood("bjq"), cfg.jq, cfg.ndjson]),
        ("du-repo",
         [str(cfg.blood("bdu")), "-d", "0", repo],
         du_cmd + [repo],
         "bdu", du_label, None, 5, False, [cfg.blood("bdu"), cfg.repo]),
        ("awk-sum-log",
         [str(cfg.bawk()), "{s+=$3} END{print s}", log_f],
         [str(cfg.rival("gawk")), "{s+=$3} END{print s}", log_f],
         "bawk", "gawk", None, 7, True, [cfg.bawk(), cfg.rival("gawk"), cfg.biglog]),
    ]


def fmt(x, nd=1):
    return "n/a" if x is None else f"{x:.{nd}f}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--quick", action="store_true",
                    help="smoke mode: 3 runs/task, 1 warmup, 10 startup runs")
    ap.add_argument("--runs", type=int, default=0,
                    help="override measured runs per task (0 = per-task default)")
    ap.add_argument("--warmup", type=int, default=2, help="warmup runs per task (full mode)")
    ap.add_argument("--startup-runs", type=int, default=30)
    ap.add_argument("--startup-warmup", type=int, default=5)
    ap.add_argument("--filter", default="", help="only tasks/startup rows containing this substring")
    ap.add_argument("--json", nargs="?", const="auto", default=None,
                    help="write raw results JSON (default path: benchmarks/raw/tools-<ts>.json; "
                         "or pass an explicit path)")
    ap.add_argument("--blood-bin", default="", help="dir with bgrep/bfd/bjq/bdu/bawk2")
    ap.add_argument("--rivals-bin", default="", help="dir with rg/fdfind/gawk")
    ap.add_argument("--jq", default="", help="path to jq binary")
    ap.add_argument("--biglog", default="", help="path to big.log corpus")
    ap.add_argument("--ndjson", default="", help="path to data.ndjson corpus")
    ap.add_argument("--repo", default="", help="path to Blood repo corpus dir")
    ap.add_argument("--time-bin", default="", help="GNU time binary (default /usr/bin/time)")
    ap.add_argument("--dust", default="", help="path to dust binary (default: $PATH lookup)")
    args = ap.parse_args()
    cfg = Config(args)

    raw: dict = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "quick": cfg.quick,
        "config": {
            "blood_bin": str(cfg.blood_bin), "rivals_bin": str(cfg.rivals_bin),
            "jq": str(cfg.jq), "biglog": str(cfg.biglog), "ndjson": str(cfg.ndjson),
            "repo": str(cfg.repo), "time_bin": cfg.time_bin, "dust": cfg.dust or None,
            "warmup": cfg.warmup, "startup_runs": cfg.startup_runs,
            "startup_warmup": cfg.startup_warmup,
        },
        "machine": {"platform": platform.platform(), "machine": platform.machine(),
                    "python": platform.python_version()},
        "corpus_sizes_bytes": {}, "startup": [], "tasks": [], "skipped": [],
    }
    for key, pth in (("biglog", cfg.biglog), ("ndjson", cfg.ndjson)):
        raw["corpus_sizes_bytes"][key] = pth.stat().st_size if pth.exists() else None
    if cfg.repo.exists():
        raw["corpus_sizes_bytes"]["repo_files"] = sum(
            p.stat().st_size for p in cfg.repo.rglob("*") if p.is_file())

    # ---- startup table (no /usr/bin/time, --version only) ----
    du_label, _ = cfg.du_rival()
    startup_entries = [
        ("bgrep", cfg.blood("bgrep")), ("rg", cfg.rival("rg")),
        ("bfd", cfg.blood("bfd")), ("fd", cfg.rival("fdfind")),
        ("bjq", cfg.blood("bjq")), ("jq", cfg.jq),
        ("bdu", cfg.blood("bdu")),
        ("du*" if not cfg.dust else "dust",
         Path(cfg.dust) if cfg.dust else Path("/usr/bin/du")),
        ("bawk", cfg.bawk()),
        ("gawk", cfg.rival("gawk")),
    ]
    print("## Process startup (`--version`, median)")
    print()
    print("| Binary | Startup | Size |")
    print("|---|---:|---:|")
    for label, path in startup_entries:
        if cfg.filter and cfg.filter not in label:
            continue
        if not path.exists():
            log(f"skip startup {label}: missing {path}")
            raw["skipped"].append({"kind": "startup", "label": label, "reason": f"missing {path}"})
            continue
        r = startup_median(path, cfg)
        r["label"] = label
        raw["startup"].append(r)
        log(f"startup {label} done")
        print(f"| {label} | {fmt(r['startup_median_ms'], 2)} ms | "
              f"{fmt(r['size_mb'])} MB |")
    if not cfg.dust:
        print()
        print("* du is a weak baseline for bdu; dust not found (set --dust / BENCH_DUST).")

    # ---- task table ----
    print()
    print("## Task benchmarks (median, RSS via /usr/bin/time -v)")
    print()
    print("| Task | Blood | Incumbent | Ratio | Equality |")
    print("|---|---|---|---:|---|")
    for (name, a_cmd, b_cmd, a_lab, b_lab, cwd, full_runs, verify, needs) in build_tasks(cfg):
        if cfg.filter and cfg.filter not in name:
            continue
        missing = [str(p) for p in needs if not p.exists()]
        if missing:
            log(f"skip {name}: missing {', '.join(missing)}")
            raw["skipped"].append({"kind": "task", "label": name,
                                   "reason": f"missing {', '.join(missing)}"})
            continue
        runs = task_runs(cfg, full_runs)
        ra = run_timed(a_cmd, cfg, cwd=cwd, runs=runs, verify=verify)
        rb = run_timed(b_cmd, cfg, cwd=cwd, runs=runs, verify=verify)
        if verify:
            eq_ok = ra["n_hashes"] == 1 and ra["hashes"] == rb["hashes"]
            eq = "outputs-equal" if eq_ok else (
                f"OUTPUT-DIFF blood_hashes={ra['n_hashes']} rival_hashes={rb['n_hashes']} "
                f"len_blood={ra['output_len']} len_rival={rb['output_len']}")
        else:
            eq = "not compared (output formats differ)"
        ratio = (rb["median_ms"] / ra["median_ms"]
                 if ra["median_ms"] and rb["median_ms"] else None)
        raw["tasks"].append({
            "name": name, "blood_label": a_lab, "rival_label": b_lab,
            "blood_cmd": a_cmd, "rival_cmd": b_cmd, "cwd": cwd, "runs": runs,
            "verify": verify, "blood": ra, "rival": rb,
            "ratio_rival_over_blood": ratio, "equality": eq,
        })
        log(f"{name} done ({runs} runs)")
        print(f"| {name} | {a_lab} {fmt(ra['median_ms'])} ms, {fmt(ra['rss_median_mb'])} MB RSS "
              f"| {b_lab} {fmt(rb['median_ms'])} ms, {fmt(rb['rss_median_mb'])} MB RSS "
              f"| {fmt(ratio, 2)}x | {eq} |")

    if args.json is not None:
        out = (HERE / "raw" / f"tools-{datetime.now().strftime('%Y%m%dT%H%M%S')}.json"
               if args.json == "auto" else Path(args.json))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(raw, indent=2) + "\n")
        log(f"raw JSON written: {out}")
    log("DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
