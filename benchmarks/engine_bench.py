#!/usr/bin/env python3
"""engine_bench.py - Engine-level comparison: official DSH (Node) vs dsh-blood.

Question: how much does the runtime itself cost before any real work happens?
This is NOT a task/tool benchmark (that is tools_bench.py). It measures:
  1. Startup to first output (`--version`), binary/entry size, installed tree size.
  2. Short-lived RSS proxy via `/usr/bin/time -v` (`--version` runs, and
     `dsh-blood doctor`). dsh-blood has no long-lived no-op yet, so `doctor`
     RSS is only a proxy for idle footprint, not a measurement of it.
  3. Optional isolated `dsh web` probe (official only): time-to-ready and
     idle RSS after ready, in a throwaway HOME/DSH_HOME under /tmp.
  4. A clearly labelled PROJECTION (not a measurement) of per-process RSS
     multiplied by N = 1, 5, 20, 50 parallel processes.

Caveats (read before quoting any number from this script):
  - Methodology mirrors tools_bench.py: warmup runs discarded, medians
    reported, RSS parsed from GNU time "Maximum resident set size",
    progress to stderr, paste-ready markdown tables to stdout.
  - Plain startup medians do NOT use /usr/bin/time (same as tools_bench.py
    startup_median), because the time wrapper adds ~1 ms of harness overhead
    that would dominate a ~2 ms native binary. RSS numbers DO use
    /usr/bin/time -v, and their wall-clock column therefore includes that
    overhead; do not compare that column against the plain startup column.
  - `--version` is a startup proxy, not "time to first token" or time to an
    interactive prompt. Official DSH may defer work that dsh-blood does
    eagerly (or vice versa); --version exit paths differ by construction.
  - Official entry size is meaningless alone: lib/bin.js is a ~1 KB shim.
    The real footprint is the installed tree (du) plus the Node runtime
    binary, reported as separate rows. Shared libraries/pages between the
    Node process and other processes are counted per-process by RSS and
    would be double-counted in the projection table.
  - `dsh-blood doctor` RSS is the peak RSS of a short-lived diagnostic
    command. It is not an idle-daemon measurement: a resident process keeps
    pages warm, may grow on first real work, and may shrink after GC/trim.
    Treat it as a floor/proxy with unknown error bars.
  - Official DSH has no `doctor` equivalent in this probe. We never run
    `dsh doctor`: in the official CLI the first bare word is a profile
    name, so it could boot a profile instead of printing diagnostics.
  - Web probe safety: only with an isolated temp HOME (tempfile under /tmp),
    DSH_HOME, and XDG_* overrides, cwd inside the temp dir, `--no-open`,
    port 0 (OS-assigned), a hard timeout, and SIGTERM/SIGKILL of the whole
    process group afterwards. The temp dir is deleted afterwards (guarded
    to paths under /tmp). A fresh DSH_HOME may lack the shipped `web`
    profile, in which case the probe records a skip reason instead of
    touching the real profile. Use --no-web to skip it entirely.
  - Web RSS is summed VmRSS over the process tree (/proc), sampled once
    after the first successful HTTP response. One sample, not a median:
    use --web-runs to repeat (full boot each time, slower).
  - Density table is arithmetic, not measurement: N * per-process RSS.
    It ignores shared pages, page cache pressure, CPU contention, and the
    fact that real parallel agents would not all be at --version/doctor
    steady state. Labelled PROJECTION everywhere it appears.
  - du sizes use `du -sb` (apparent size) when available. Apparent size
    differs from disk blocks (sparse files, compression) and from RSS.
  - All numbers are this-machine, this-moment numbers: background load,
    filesystem cache state, and CPU frequency scaling move them. Warmup
    reduces but does not remove cache effects. Re-run before publishing.

stdout is clean markdown tables (progress goes to stderr, paste-ready).
Raw runs can be persisted as JSON with --json (default: benchmarks/raw/,
already gitignored; summaries belong in benchmarks/*.md).

Config precedence: CLI arg > BENCH_* env var > default (see Config below).
Missing binary/tree => that row is skipped with a warning, never a crash.

Examples:
  python3 benchmarks/engine_bench.py                # full: 30 startup runs
  python3 benchmarks/engine_bench.py --quick        # smoke: 10 runs, 1 probe
  python3 benchmarks/engine_bench.py --no-web       # skip the web probe
  python3 benchmarks/engine_bench.py --quick --json # + raw JSON in benchmarks/raw/
  BENCH_NODE=/path/to/node python3 benchmarks/engine_bench.py --filter web
"""
import argparse
import json
import os
import platform
import re
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
HOME = Path.home()

DENSITY_NS = (1, 5, 20, 50)
WEB_TIMEOUT_FULL_S = 20.0
WEB_TIMEOUT_QUICK_S = 12.0


def env_or(name: str, cli, default: str) -> str:
    if cli:
        return cli
    return os.environ.get(name) or default


class Config:
    """All paths in one place. Defaults match the 2026-12-26 measurement box."""

    def __init__(self, args: argparse.Namespace):
        self.blood_bin = Path(env_or(
            "BENCH_BLOOD_BIN", args.blood_bin, str(REPO / "out" / "dsh-blood")))
        self.blood_tree = Path(env_or(
            "BENCH_BLOOD_TREE", args.blood_tree, str(REPO / "out")))
        default_dsh = (HOME / ".nvm/versions/node/v26.15.1/lib/node_modules"
                       "/@deepseek-ai/dsh")
        self.dsh_tree = Path(env_or("BENCH_DSH_TREE", args.dsh_tree, str(default_dsh)))
        self.official_bin_js = Path(env_or(
            "BENCH_DSH_BIN", args.dsh_bin, str(default_dsh / "lib" / "bin.js")))
        self.node = env_or(
            "BENCH_NODE", args.node,
            shutil.which("node") or str(HOME / ".nvm/versions/node/v26.15.1/bin/node"))
        self.time_bin = env_or("BENCH_TIME_BIN", args.time_bin, "/usr/bin/time")
        self.quick = args.quick
        self.runs_override = args.runs
        self.warmup = 1 if args.quick else args.warmup
        self.startup_runs = 10 if args.quick else args.startup_runs
        self.startup_warmup = 3 if args.quick else args.startup_warmup
        self.web = not args.no_web
        self.web_runs = 1 if args.quick else args.web_runs
        self.filter = args.filter or ""

    def official_cmd(self, extra: list[str]) -> list[str]:
        return [self.node, str(self.official_bin_js)] + extra

    def blood_cmd(self, extra: list[str]) -> list[str]:
        return [str(self.blood_bin)] + extra

    def web_timeout_s(self) -> float:
        return WEB_TIMEOUT_QUICK_S if self.quick else WEB_TIMEOUT_FULL_S


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def parse_rss_kb(stderr: bytes) -> int | None:
    for line in stderr.decode(errors="ignore").splitlines():
        if "Maximum resident set size" in line:
            try:
                return int(line.rsplit(" ", 1)[-1])
            except ValueError:
                return None
    return None


def run_timed(cmd, cfg: Config, runs=5, ok_codes=(0,)):
    """Warmup + N timed runs under /usr/bin/time -v. Median time/RSS.

    Same contract as tools_bench.py run_timed (minus corpus hashing):
    timing wraps the /usr/bin/time process itself, so a constant ~1 ms
    harness overhead is included in every wall-clock number here.
    """
    prefix = [cfg.time_bin, "-v"] if Path(cfg.time_bin).exists() else []
    if not prefix:
        log(f"  warn: {cfg.time_bin} not found, timings without RSS")
    times, rss_kb, ok = [], [], True
    total = cfg.warmup + runs
    for i in range(total):
        t0 = time.perf_counter()
        p = subprocess.run(prefix + list(cmd),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        dt = time.perf_counter() - t0
        if i < cfg.warmup:
            continue
        times.append(dt)
        kb = parse_rss_kb(p.stderr)
        if kb is not None:
            rss_kb.append(kb)
        if p.returncode not in ok_codes:
            ok = False
    return {
        "median_ms": statistics.median(times) * 1000 if times else None,
        "times_ms": [round(t * 1000, 3) for t in times],
        "rss_median_mb": (statistics.median(rss_kb) / 1024) if rss_kb else None,
        "rss_kb_samples": rss_kb,
        "ok": ok,
    }


def plain_startup_median(cmd, cfg: Config) -> dict:
    """tools_bench.py startup_median style: no /usr/bin/time wrapper."""
    for _ in range(cfg.startup_warmup):
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ts = []
    for _ in range(cfg.startup_runs):
        t0 = time.perf_counter()
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        ts.append(time.perf_counter() - t0)
    return {
        "cmd": cmd,
        "startup_median_ms": round(statistics.median(ts) * 1000, 3) if ts else None,
        "startup_times_ms": [round(t * 1000, 3) for t in ts],
    }


def du_bytes(path: Path) -> int | None:
    """Apparent size via `du -sb`, falling back to a python walk."""
    if not path.exists():
        return None
    du = shutil.which("du") or "/usr/bin/du"
    try:
        p = subprocess.run([du, "-sb", str(path)],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
        if p.returncode == 0 and p.stdout:
            return int(p.stdout.split()[0])
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    if path.is_file():
        return path.stat().st_size
    total = 0
    for p in path.rglob("*"):
        try:
            if p.is_file() and not p.is_symlink():
                total += p.stat().st_size
        except OSError:
            continue
    return total


def process_tree_rss_kb(root_pid: int) -> int:
    """Sum VmRSS (kB) over root_pid and all /proc descendants."""
    ppid: dict[int, int] = {}
    rss: dict[int, int] = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            status = (entry / "status").read_text(errors="ignore")
        except OSError:
            continue
        for line in status.splitlines():
            if line.startswith("PPid:"):
                try:
                    ppid[pid] = int(line.split()[1])
                except (IndexError, ValueError):
                    pass
            elif line.startswith("VmRSS:"):
                try:
                    rss[pid] = int(line.split()[1])
                except (IndexError, ValueError):
                    pass
    wanted, frontier = {root_pid}, [root_pid]
    while frontier:
        nxt = []
        for pid in frontier:
            for child, parent in ppid.items():
                if parent == pid and child not in wanted:
                    wanted.add(child)
                    nxt.append(child)
        frontier = nxt
    return sum(rss.get(pid, 0) for pid in wanted)


def http_ready(url: str, timeout_s: float = 1.0) -> bool:
    """True on any HTTP response (including 4xx/5xx surfaced as HTTPError)."""
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as resp:
            resp.read(512)
        return True
    except urllib.error.HTTPError:
        return True
    except (OSError, ValueError):
        return False


def measure_web_once(cfg: Config) -> dict:
    """Boot official `dsh web` in an isolated temp HOME. Never touches real HOME.

    Returns either a measurement or {"skipped": True, "reason": ...}.
    The child always runs in its own session/process group and is killed
    (TERM, then KILL) in the finally block; the temp dir is removed only
    after verifying it lives directly under /tmp with our prefix.
    """
    if not (cfg.official_bin_js.exists() and Path(cfg.node).exists()):
        return {"skipped": True,
                "reason": f"missing node ({cfg.node}) or bin.js ({cfg.official_bin_js})"}
    tmp_root = Path(tempfile.mkdtemp(prefix="dsh-bench-home-", dir="/tmp"))
    env = {
        "HOME": str(tmp_root),
        "DSH_HOME": str(tmp_root / ".dsh"),
        "XDG_CONFIG_HOME": str(tmp_root / ".config"),
        "XDG_DATA_HOME": str(tmp_root / ".local" / "share"),
        "XDG_CACHE_HOME": str(tmp_root / ".cache"),
        "PATH": "/usr/bin:/bin",
        "TERM": "dumb",
    }
    cmd = cfg.official_cmd(
        ["web", "--no-open", "--host", "127.0.0.1", "--port", "0"])
    proc = None
    t0 = time.perf_counter()
    ready_ms = None
    url_found = None
    tail: list[str] = []
    try:
        try:
            proc = subprocess.Popen(
                cmd, env=env, cwd=str(tmp_root), start_new_session=True,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                errors="ignore")
        except OSError as exc:
            return {"skipped": True, "reason": f"spawn failed: {exc}"}
        assert proc.stdout is not None
        os.set_blocking(proc.stdout.fileno(), False)
        deadline = t0 + cfg.web_timeout_s()
        buf = ""
        while time.perf_counter() < deadline:
            if proc.poll() is not None:
                break
            try:
                import select
                rlist, _, _ = select.select([proc.stdout], [], [], 0.2)
            except (OSError, ValueError):
                rlist = []
            if rlist:
                try:
                    chunk = os.read(proc.stdout.fileno(), 65536).decode(errors="ignore")
                except OSError:
                    chunk = ""
                if chunk:
                    buf += chunk
                    tail = (tail + chunk.splitlines())[-20:]
                    m = re.search(r"https?://127\.0\.0\.1:\d+[^\s\"']*", buf)
                    if m:
                        url_found = m.group(0).rstrip("/")
                        break
            else:
                time.sleep(0.05)
        if proc.poll() is not None:
            # Drain whatever was printed, for the skip reason.
            try:
                time.sleep(0.1)
                chunk = os.read(proc.stdout.fileno(), 65536).decode(errors="ignore")
                if chunk:
                    tail = (tail + chunk.splitlines())[-20:]
            except OSError:
                pass
            reason = (f"process exited rc={proc.returncode} before serving "
                      f"(fresh DSH_HOME may lack the shipped web profile); "
                      f"last output: {' | '.join(tail)[-300:] or '(none)'}")
            return {"skipped": True, "reason": reason, "cmd": cmd}
        if not url_found:
            return {"skipped": True,
                    "reason": (f"no http://127.0.0.1:<port> URL in output within "
                               f"{cfg.web_timeout_s():.0f}s; last output: "
                               f"{' | '.join(tail)[-300:] or '(none)'}"),
                    "cmd": cmd}
        # Poll for HTTP readiness on the discovered port.
        deadline = t0 + cfg.web_timeout_s()
        while time.perf_counter() < deadline:
            if proc.poll() is not None:
                break
            if http_ready(url_found + "/", timeout_s=1.0):
                ready_ms = (time.perf_counter() - t0) * 1000
                break
            time.sleep(0.1)
        if ready_ms is None:
            return {"skipped": True,
                    "reason": (f"server printed {url_found!r} but never answered "
                               f"HTTP within {cfg.web_timeout_s():.0f}s"),
                    "cmd": cmd}
        rss_kb = process_tree_rss_kb(proc.pid)
        return {
            "skipped": False,
            "cmd": cmd,
            "url": url_found,
            "time_to_ready_ms": round(ready_ms, 3),
            "rss_mb": round(rss_kb / 1024, 3) if rss_kb else None,
            "rss_kb": rss_kb,
            "env_home": str(tmp_root),
        }
    finally:
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError,OSError):
                pass
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
        # Guarded cleanup: only our own temp dir directly under /tmp.
        try:
            if tmp_root.parent == Path("/tmp") and tmp_root.name.startswith("dsh-bench-home-"):
                shutil.rmtree(tmp_root, ignore_errors=True)
        except OSError:
            pass


def measure_web(cfg: Config) -> dict:
    runs = []
    for i in range(max(1, cfg.web_runs)):
        log(f"web probe {i + 1}/{cfg.web_runs} (isolated temp HOME)...")
        runs.append(measure_web_once(cfg))
        # Matches are the successful probes; a failure is recorded once.
        if runs[-1].get("skipped"):
            break
    ok = [r for r in runs if not r.get("skipped")]
    if not ok:
        return {"skipped": True,
                "reason": runs[0].get("reason", "unknown failure") if runs else "no runs",
                "attempts": runs}
    return {
        "skipped": False,
        "runs": ok,
        "time_to_ready_median_ms": statistics.median(
            [r["time_to_ready_ms"] for r in ok]),
        "rss_median_mb": statistics.median(
            [r["rss_mb"] for r in ok if r["rss_mb"] is not None] or [None]),
    }


def fmt(x, nd=1):
    return "n/a" if x is None else f"{x:.{nd}f}"


def mb(n_bytes: int | None) -> float | None:
    return (n_bytes / 1e6) if n_bytes is not None else None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--quick", action="store_true",
                    help="smoke mode: 3 runs/task, 1 warmup, 10 startup runs, 1 web probe")
    ap.add_argument("--runs", type=int, default=0,
                    help="override measured runs for RSS tasks (0 = per-task default)")
    ap.add_argument("--warmup", type=int, default=2, help="warmup runs per task (full mode)")
    ap.add_argument("--startup-runs", type=int, default=30)
    ap.add_argument("--startup-warmup", type=int, default=5)
    ap.add_argument("--web-runs", type=int, default=3,
                    help="successful web probes to take medians over (full mode)")
    ap.add_argument("--no-web", action="store_true", help="skip the isolated dsh web probe")
    ap.add_argument("--filter", default="", help="only rows containing this substring")
    ap.add_argument("--json", nargs="?", const="auto", default=None,
                    help="write raw results JSON (default path: benchmarks/raw/engine-<ts>.json; "
                         "or pass an explicit path)")
    ap.add_argument("--blood-bin", default="", help="path to dsh-blood binary")
    ap.add_argument("--blood-tree", default="", help="dsh-blood installed tree dir (du)")
    ap.add_argument("--dsh-bin", default="", help="path to official lib/bin.js")
    ap.add_argument("--dsh-tree", default="", help="official installed tree dir (du)")
    ap.add_argument("--node", default="", help="path to node binary")
    ap.add_argument("--time-bin", default="", help="GNU time binary (default /usr/bin/time)")
    args = ap.parse_args()
    cfg = Config(args)

    raw: dict = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "quick": cfg.quick,
        "config": {
            "blood_bin": str(cfg.blood_bin), "blood_tree": str(cfg.blood_tree),
            "dsh_bin_js": str(cfg.official_bin_js), "dsh_tree": str(cfg.dsh_tree),
            "node": cfg.node, "time_bin": cfg.time_bin,
            "warmup": cfg.warmup, "startup_runs": cfg.startup_runs,
            "startup_warmup": cfg.startup_warmup, "web": cfg.web,
            "web_runs": cfg.web_runs, "web_timeout_s": cfg.web_timeout_s(),
        },
        "machine": {"platform": platform.platform(), "machine": platform.machine(),
                    "python": platform.python_version()},
        "sizes": {}, "startup": [], "rss_tasks": [], "web": None,
        "density_projection": [], "skipped": [],
    }

    def wanted(label: str) -> bool:
        return not cfg.filter or cfg.filter in label

    # ---- sizes (du) ----
    blood_size = cfg.blood_bin.stat().st_size if cfg.blood_bin.exists() else None
    binjs_size = (cfg.official_bin_js.stat().st_size
                  if cfg.official_bin_js.exists() else None)
    node_size = Path(cfg.node).stat().st_size if Path(cfg.node).exists() else None
    blood_tree_b = du_bytes(cfg.blood_tree)
    dsh_tree_b = du_bytes(cfg.dsh_tree)
    raw["sizes"] = {
        "blood_binary_bytes": blood_size,
        "blood_tree_bytes": blood_tree_b,
        "official_bin_js_bytes": binjs_size,
        "official_tree_bytes": dsh_tree_b,
        "node_binary_bytes": node_size,
    }
    for label, pth in (("blood", cfg.blood_bin), ("official", cfg.official_bin_js),
                       ("node", Path(cfg.node))):
        if not pth.exists():
            raw["skipped"].append({"kind": "binary", "label": label,
                                   "reason": f"missing {pth}"})
            log(f"skip {label}: missing {pth}")

    # ---- startup + RSS tables ----
    engines = [
        ("dsh-blood", cfg.blood_cmd(["--version"]), [str(cfg.blood_bin)]),
        ("official DSH (node bin.js)", cfg.official_cmd(["--version"]),
         [cfg.node, str(cfg.official_bin_js)]),
    ]
    startup_by_engine: dict[str, dict] = {}
    rss_by_label: dict[str, dict] = {}
    doctor_rss = None

    print("## Startup to first output (`--version`, median, no time wrapper)")
    print()
    print("| Engine | Startup | Entry/binary size | Installed tree (du -sb) |")
    print("|---|---:|---:|---:|")
    for label, cmd, needs in engines:
        if not wanted(label) and not wanted("startup"):
            continue
        missing = [p for p in needs if not Path(p).exists()]
        if missing:
            log(f"skip startup {label}: missing {', '.join(missing)}")
            continue
        r = plain_startup_median(cmd, cfg)
        r["label"] = label
        raw["startup"].append(r)
        startup_by_engine[label] = r
        log(f"startup {label} done")
        if label.startswith("dsh-blood"):
            size_b, tree_b = blood_size, blood_tree_b
        else:
            size_b, tree_b = binjs_size, dsh_tree_b
        print(f"| {label} | {fmt(r['startup_median_ms'], 2)} ms | "
              f"{fmt(mb(size_b), 2)} MB | {fmt(mb(tree_b), 1)} MB |")
    print()
    print(f"* Node runtime binary alone: {fmt(mb(node_size), 1)} MB "
          f"({cfg.node}). Official entry above is the bin.js shim; "
          "the tree column is the real installed footprint.")
    ratio = None
    if "dsh-blood" in startup_by_engine and "official DSH (node bin.js)" in startup_by_engine:
        a = startup_by_engine["official DSH (node bin.js)"]["startup_median_ms"]
        b = startup_by_engine["dsh-blood"]["startup_median_ms"]
        if a and b:
            ratio = a / b
            print(f"* Startup ratio official/blood: {fmt(ratio, 1)}x "
                  f"(see caveats: --version exit paths differ).")

    # RSS tasks: --version for both, doctor for blood only.
    rss_tasks = [
        ("version-blood", "dsh-blood --version", cfg.blood_cmd(["--version"]),
         [cfg.blood_bin]),
        ("version-official", "official DSH --version", cfg.official_cmd(["--version"]),
         [Path(cfg.node), cfg.official_bin_js]),
        ("doctor-blood", "dsh-blood doctor (idle proxy)", cfg.blood_cmd(["doctor"]),
         [cfg.blood_bin]),
    ]
    default_runs = 3 if cfg.quick else 7
    runs = cfg.runs_override or default_runs
    print()
    print("## Short-lived RSS proxy (median, RSS via /usr/bin/time -v)")
    print()
    print("| Command | Median ms (under time) | RSS |")
    print("|---|---:|---:|")
    for key, label, cmd, needs in rss_tasks:
        if not wanted(label) and not wanted(key):
            continue
        missing = [str(p) for p in needs if not p.exists()]
        if missing:
            log(f"skip {label}: missing {', '.join(missing)}")
            raw["skipped"].append({"kind": "rss", "label": label,
                                    "reason": f"missing {', '.join(missing)}"})
            continue
        r = run_timed(cmd, cfg, runs=runs)
        r.update({"key": key, "label": label, "cmd": cmd, "runs": runs})
        raw["rss_tasks"].append(r)
        rss_by_label[key] = r
        log(f"{label} done ({runs} runs)")
        print(f"| {label} | {fmt(r['median_ms'])} ms | {fmt(r['rss_median_mb'])} MB |")
    print("| official DSH doctor | n/a | n/a (no equivalent; never run: bare word = profile name) |")
    if rss_by_label.get("doctor-blood"):
        doctor_rss = rss_by_label["doctor-blood"]["rss_median_mb"]
    print()
    print("* `doctor` RSS is a short-lived peak, not an idle-daemon measurement "
          "(dsh-blood has no long-lived no-op yet). Wall ms here include "
          "/usr/bin/time overhead; prefer the startup table for latency.")

    # ---- web probe (official only, isolated) ----
    web = None
    if cfg.web and wanted("web"):
        web = measure_web(cfg)
        raw["web"] = web
        print()
        print("## Web server probe (official `dsh web`, isolated temp HOME/DSH_HOME)")
        print()
        if web["skipped"]:
            print(f"| skipped | {web['reason']} |")
            print()
            print("* Skipped rather than risking the real profile: fresh DSH_HOME "
                  "may lack the shipped web profile. Re-run with a prepared "
                  "profile via --dsh-tree/--node on a machine where that is safe.")
            raw["skipped"].append({"kind": "web", "label": "dsh web",
                                    "reason": web["reason"]})
        else:
            print("| Metric | Value |")
            print("|---|---:|")
            print(f"| time-to-ready (median of {len(web['runs'])}) | "
                  f"{fmt(web['time_to_ready_median_ms'], 1)} ms |")
            print(f"| idle RSS after ready, process tree (median) | "
                  f"{fmt(web['rss_median_mb'])} MB |")
            print()
            print("* One boot per sample in a throwaway HOME under /tmp, "
                  "killed afterwards; never the real profile.")
    elif not cfg.web:
        raw["web"] = {"skipped": True, "reason": "--no-web passed"}
        raw["skipped"].append({"kind": "web", "label": "dsh web",
                                "reason": "--no-web passed"})

    # ---- parallel density PROJECTION (not measured) ----
    official_base = None
    official_base_label = None
    if web and not web.get("skipped") and web.get("rss_median_mb"):
        official_base = web["rss_median_mb"]
        official_base_label = "official web idle RSS (process tree)"
    elif rss_by_label.get("version-official"):
        official_base = rss_by_label["version-official"]["rss_median_mb"]
        official_base_label = "official --version RSS (short-lived peak)"
    print()
    print("## Parallel density PROJECTION (arithmetic, NOT measured)")
    print()
    print(f"* Bases: dsh-blood = doctor RSS proxy "
          f"({fmt(doctor_rss)} MB/process); official = {official_base_label} "
          f"({fmt(official_base)} MB/process). N x base; ignores shared pages, "
          "cache/CPU contention. Do not quote as measurement.")
    print()
    print("| Processes N | dsh-blood projected MB | Official projected MB |")
    print("|---:|---:|---:|")
    for n in DENSITY_NS:
        b_proj = (doctor_rss * n) if doctor_rss else None
        o_proj = (official_base * n) if official_base else None
        raw["density_projection"].append({
            "n": n, "blood_projected_mb": b_proj, "official_projected_mb": o_proj,
            "blood_base_mb": doctor_rss, "official_base_mb": official_base,
            "official_base_label": official_base_label,
            "note": "PROJECTION: N * per-process RSS median; not measured at N>1.",
        })
        print(f"| {n} | {fmt(b_proj)} MB | {fmt(o_proj)} MB |")

    if args.json is not None:
        out = (HERE / "raw" / f"engine-{datetime.now().strftime('%Y%m%dT%H%M%S')}.json"
               if args.json == "auto" else Path(args.json))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(raw, indent=2) + "\n")
        log(f"raw JSON written: {out}")
    log("DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
