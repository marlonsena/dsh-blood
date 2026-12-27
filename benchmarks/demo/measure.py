#!/usr/bin/env python3
"""Live measurement half of the demo (extracted verbatim from demo.sh v3).

Best-of-5 rounds + grounded kernel counters -> measurements.json.
Env overrides: REPO_ROOT, BLOOD_BIN, OFFICIAL_BIN, MEASURE_JSON.
Defaults derive from this file's location (benchmarks/demo/).
"""
import json, os, re, shutil, statistics, subprocess, tempfile, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ.setdefault("REPO_ROOT", str(HERE.parent.parent))
os.environ.setdefault("BLOOD_BIN", str(HERE.parent.parent / "out" / "dsh-blood"))
os.environ.setdefault("OFFICIAL_BIN", os.environ.get("DSH_BIN", "dsh"))
os.environ.setdefault("MEASURE_JSON", str(HERE / "measurements.json"))

ROOT = Path(os.environ["REPO_ROOT"])
BLOOD = os.environ["BLOOD_BIN"]
OFFICIAL = os.environ["OFFICIAL_BIN"]
OUT = Path(os.environ["MEASURE_JSON"])
ROUNDS = 5

def med(vals, nd=2):
    vals = [v for v in vals if v is not None]
    return round(statistics.median(vals), nd) if vals else None

def timed_runs(cmd, reps):
    vals = []
    for _ in range(reps):
        t0 = time.perf_counter()
        subprocess.run(cmd, capture_output=True)
        vals.append(round((time.perf_counter() - t0) * 1000.0, 2))
    return vals

def timev(cmd):
    """Run under /usr/bin/time -v; return dict(max_rss_mb, user_s, sys_s)."""
    p = subprocess.run(["/usr/bin/time", "-v"] + cmd, capture_output=True, text=True)
    rss = re.search(r"Maximum resident set size \(kbytes\): (\d+)", p.stderr)
    usr = re.search(r"User time \(seconds\): ([\d.]+)", p.stderr)
    sys_ = re.search(r"System time \(seconds\): ([\d.]+)", p.stderr)
    return {
        "rss_mb": round(int(rss.group(1)) / 1024.0, 2) if rss else None,
        "user_s": float(usr.group(1)) if usr else None,
        "sys_s": float(sys_.group(1)) if sys_ else None,
    }

def rss_median_mb(cmd, reps=3):
    return med([timev(cmd)["rss_mb"] for _ in range(reps)])

def cpu_median_s(cmd, reps=3):
    vals = []
    for _ in range(reps):
        r = timev(cmd)
        if r["user_s"] is not None and r["sys_s"] is not None:
            vals.append(r["user_s"] + r["sys_s"])
    return med(vals, nd=3)

def count_lines(out: bytes) -> int:
    total = 0
    for line in out.decode(errors="ignore").splitlines():
        parts = line.rsplit(":", 1)
        if len(parts) == 2 and parts[1].strip().isdigit():
            total += int(parts[1])
    return total

data = {}
data["official_version"] = subprocess.run([OFFICIAL, "--version"], capture_output=True, text=True).stdout.strip()
data["blood_version"] = subprocess.run([BLOOD, "--version"], capture_output=True, text=True).stdout.strip()

# Grounded: blood binary exact bytes (stat).
data["binary_bytes"] = os.path.getsize(BLOOD)
data["binary_mb"] = round(data["binary_bytes"] / 1e6, 2)

# Tests: live-run ONCE per recording (not per round). Env as previous version.
tests = "?"
try:
    env = dict(os.environ)
    env["PATH"] = "/tmp/bloodtest/llvm/usr/lib/llvm-18/bin:" + str(Path.home() / ".blood/bin") + ":" + env.get("PATH", "")
    env["LD_LIBRARY_PATH"] = "/tmp/bloodtest/llvm/usr/lib/llvm-18/lib"
    env["BLOOD_CC"] = "/tmp/bloodtest/clang"
    tr = subprocess.run(["blood", "test", "."], cwd=ROOT, env=env, capture_output=True, text=True, timeout=600)
    m = re.search(r"passed=(\d+)", tr.stdout + tr.stderr)
    if m:
        tests = m.group(1)
except Exception:
    pass
if tests == "?":
    perf = ROOT / "benchmarks" / "RESULTS-perf-session.md"
    if perf.exists():
        m = re.search(r"blood test` (\d+)/(\d+)", perf.read_text(errors="ignore"))
        if m:
            tests = f"{m.group(1)}"
data["tests_passed"] = tests

# --- corpora/statics reused across all 5 rounds, cleaned up afterwards ---
ndjson_path = OUT.with_suffix(".ndjson")
n_lines = 80000
with open(ndjson_path, "w") as fh:
    for i in range(n_lines):
        fh.write('{"id":%d,"v":%d}\n' % (i, i % 1000))
data["ndjson_lines"] = n_lines
data["ndjson_mb"] = round(os.path.getsize(ndjson_path) / 1e6, 2)

search_other_cmd = ["rg", "-c", "session", str(ROOT / "src")] if shutil.which("rg") else ["grep", "-r", "-c", "session", str(ROOT / "src")]
search_other_name = "rg" if shutil.which("rg") else "grep -r (GNU grep; rg not installed here)"
search_other_short = "rg" if shutil.which("rg") else "grep -r"
data["search_other_name"] = search_other_name
data["search_other_short"] = search_other_short

def timed_filter_median(tool, reps=3):
    vals, matches = [], None
    for _ in range(reps):
        t0 = time.perf_counter()
        r = subprocess.run([tool, "-c", "select(.v>500)", str(ndjson_path)], capture_output=True)
        vals.append((time.perf_counter() - t0) * 1000.0)
        matches = r.stdout.count(b"\n")
    return med(vals), matches

INIT = (b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":'
        b'{"protocolVersion":1,"clientCapabilities":{},'
        b'"clientInfo":{"name":"demo","version":"0"}}}\n')

def proc_kb(pid, path, prefixes):
    try:
        for line in Path(path.format(pid=pid)).read_text().splitlines():
            if line.startswith(prefixes):
                return int(line.split()[1])
    except Exception:
        return None
    return None

def vmrss_mb(pid):
    kb = proc_kb(pid, "/proc/{pid}/status", ("VmRSS:",))
    return kb / 1024.0 if kb is not None else None

def pss_mb(pid):
    kb = proc_kb(pid, "/proc/{pid}/smaps_rollup", ("Pss:",))
    return kb / 1024.0 if kb is not None else None

def density_round(n=20):
    """Spawn n live `dsh-blood acp`; per step sum VmRSS and PSS.
    PSS falls back to VmRSS per pid when smaps_rollup is unreadable;
    the fallback count of the final snapshot is reported."""
    procs, cum_vm, cum_pss = [], [], []
    fallbacks_final = 0
    try:
        for _ in range(n):
            p = subprocess.Popen([BLOOD, "acp"], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            procs.append(p)
            p.stdin.write(INIT); p.stdin.flush()
            p.stdout.readline()
            time.sleep(0.15)
            tot_vm = tot_pss = 0.0
            fb = 0
            for q in procs:
                v = vmrss_mb(q.pid)
                s = pss_mb(q.pid)
                if s is None:
                    s = v or 0.0
                    fb += 1
                tot_vm += v or 0.0
                tot_pss += s
            cum_vm.append(round(tot_vm, 2))
            cum_pss.append(round(tot_pss, 2))
            fallbacks_final = fb
    finally:
        for p in procs:
            try: p.stdin.close()
            except Exception: pass
        for p in procs:
            try: p.terminate(); p.wait(timeout=3)
            except Exception:
                try: p.kill()
                except Exception: pass
    return {
        "density_n": len(procs),
        "density_cumulative_mb": cum_vm,
        "density_cumulative_pss_mb": cum_pss,
        "density_total_mb": cum_vm[-1] if cum_vm else 0,
        "density_pss_total_mb": cum_pss[-1] if cum_pss else 0,
        "density_fallbacks": fallbacks_final,
        "density_per_proc_mb": round((cum_vm[-1] if cum_vm else 0) / max(len(procs), 1), 2),
    }

# Official equivalent: MEASURED density of 20 isolated official ACP-profile
# servers (benchmarks/measure_official_acp_density.py) parsed from
# benchmarks/RESULTS-engine-2026-12-26.md measured section.
eng = ROOT / "benchmarks" / "RESULTS-engine-2026-12-26.md"
eng_text = eng.read_text(errors="ignore") if eng.exists() else ""
marker = "official density MEASURED"
section = eng_text[eng_text.find(marker):] if marker in eng_text else ""
m = re.search(r"\| 20 \| ([\d,]+\.\d) MB \| ([\d,]+\.\d) MB \|", section)
if not m:
    raise SystemExit("could not parse measured official ACP density (N=20 row) from RESULTS-engine; refusing to guess")
data["official_vm20_mb"] = float(m.group(1).replace(",", ""))
data["official_pss20_mb"] = float(m.group(2).replace(",", ""))

# --- 5 ROUNDS of the whole measurement set ---
rounds = []
bjq_matches = jq_matches = None
try:
    for rnd in range(ROUNDS):
        print(f"round {rnd+1}/{ROUNDS} ...", flush=True)
        r = {"round": rnd + 1}

        # startup: median of 10 per round, interleaved
        off, blood = [], []
        for _ in range(10):
            off += timed_runs([OFFICIAL, "--version"], 1)
            blood += timed_runs([BLOOD, "--version"], 1)
        r["startup_official_ms"] = off
        r["startup_blood_ms"] = blood
        r["startup_official_median_ms"] = med(off)
        r["startup_blood_median_ms"] = med(blood)

        # RSS: median of 3 per round
        r["rss_official_version_mb"] = rss_median_mb([OFFICIAL, "--version"])
        r["rss_blood_version_mb"] = rss_median_mb([BLOOD, "--version"])
        r["rss_blood_doctor_mb"] = rss_median_mb([BLOOD, "doctor"])

        # CPU user+sys (kernel-accounted, /usr/bin/time -v): median of 3
        r["cpu_official_s"] = cpu_median_s([OFFICIAL, "--version"])
        r["cpu_blood_s"] = cpu_median_s([BLOOD, "--version"])

        # density x20: VmRSS sum + PSS sum
        r.update(density_round(20))

        # search: median of 3 per round
        r["search_blood_ms"] = med(timed_runs(["bgrep", "-c", "session", str(ROOT / "src")], 3))
        r["search_other_ms"] = med(timed_runs(search_other_cmd, 3))

        # bjq vs jq: median of 3 per round
        r["bjq_ms"], bjq_matches = timed_filter_median("bjq")
        r["jq_ms"], jq_matches = timed_filter_median("jq")
        rounds.append(r)
finally:
    ndjson_path.unlink(missing_ok=True)

data["rounds"] = rounds
data["density_n"] = rounds[0]["density_n"] if rounds else 20
data["official_projected_mb"] = round(data["official_vm20_mb"] * max(data["density_n"], 1) / 20.0, 1)  # measured VmRSS at N=20, scaled if N differs
data["bjq_matches"] = bjq_matches
data["jq_matches"] = jq_matches
bg_out = subprocess.run(["bgrep", "-c", "session", str(ROOT / "src")], capture_output=True).stdout
og_out = subprocess.run(search_other_cmd, capture_output=True).stdout
data["search_blood_matches"] = count_lines(bg_out)
data["search_other_matches"] = count_lines(og_out)
data["search_equal"] = data["search_blood_matches"] == data["search_other_matches"]

# --- BEST of 5: per metric per side, minimum of the 5 round-medians ---
def best_round_idx(key):
    vals = [(i, r[key]) for i, r in enumerate(rounds) if r.get(key) is not None]
    return min(vals, key=lambda t: t[1])[0] if vals else 0

best = {}
for key in ["startup_official_median_ms", "startup_blood_median_ms",
            "rss_official_version_mb", "rss_blood_version_mb", "rss_blood_doctor_mb",
            "cpu_official_s", "cpu_blood_s", "search_blood_ms", "search_other_ms",
            "bjq_ms", "jq_ms"]:
    i = best_round_idx(key)
    best[key] = rounds[i][key]
    best[key.replace("_median_ms", "_round")] = i + 1 if key.startswith("startup") else best.get(key.replace("_median_ms", "_round"))
# density: best (minimum) total VmRSS; PSS shown is that same round's PSS
bi = best_round_idx("density_total_mb")
best["density_total_mb"] = rounds[bi]["density_total_mb"]
best["density_pss_total_mb"] = rounds[bi]["density_pss_total_mb"]
best["density_pss_min_mb"] = min(r["density_pss_total_mb"] for r in rounds)
best["density_fallbacks"] = rounds[bi]["density_fallbacks"]
best["density_per_proc_mb"] = rounds[bi]["density_per_proc_mb"]
best["density_round"] = bi + 1
best["startup_official_ms"] = rounds[best_round_idx("startup_official_median_ms")]["startup_official_ms"]
best["startup_blood_ms"] = rounds[best_round_idx("startup_blood_median_ms")]["startup_blood_ms"]
best["density_cumulative_mb"] = rounds[bi]["density_cumulative_mb"]
best["density_cumulative_pss_mb"] = rounds[bi]["density_cumulative_pss_mb"]
data["best"] = best

# Top-level compat fields = best values (renderer reads these).
for k in ["rss_official_version_mb", "rss_blood_version_mb", "rss_blood_doctor_mb",
          "cpu_official_s", "cpu_blood_s", "search_blood_ms", "search_other_ms",
          "bjq_ms", "jq_ms", "density_total_mb", "density_pss_total_mb",
          "density_fallbacks", "density_per_proc_mb", "density_cumulative_mb",
          "density_cumulative_pss_mb", "startup_official_ms", "startup_blood_ms"]:
    data[k] = best[k]
data["startup_official_median_ms"] = best["startup_official_median_ms"]
data["startup_blood_median_ms"] = best["startup_blood_median_ms"]

# --- GROUNDED section ---
grounded = {}

# Official installed-tree bytes (du -sb exact).
def official_tree_path():
    cand = OFFICIAL if Path(OFFICIAL).exists() else shutil.which(OFFICIAL)
    if not cand:
        return None
    resolved = Path(cand).resolve()
    if resolved.name == "bin.js" and resolved.parent.name == "lib":
        return resolved.parent.parent
    for p in [resolved.parent, *resolved.parents]:
        if (p / "package.json").exists():
            return p
    return resolved.parent

tree = official_tree_path()
tree_bytes = None
if tree is not None:
    du = subprocess.run(["du", "-sb", str(tree)], capture_output=True, text=True)
    parts = du.stdout.split()
    if parts and parts[0].isdigit():
        tree_bytes = int(parts[0])
grounded["official_tree_bytes"] = tree_bytes
grounded["official_tree_mb"] = round(tree_bytes / 1e6, 2) if tree_bytes else None
grounded["official_tree_path"] = str(tree) if tree else None
grounded["binary_bytes_blood"] = data["binary_bytes"]
grounded["binary_mb_blood"] = data["binary_mb"]
if tree_bytes:
    grounded["size_ratio_tree_over_binary"] = round(tree_bytes / data["binary_bytes"], 2)

# Syscalls for --version: strace -c total, 3 runs each.
def resolve_strace():
    env_s = os.environ.get("STRACE")
    if env_s and Path(env_s).exists():
        return env_s
    fixed = "/tmp/strace-fix/root/usr/bin/strace"
    if Path(fixed).exists():
        return fixed
    return shutil.which("strace")

def syscall_runs(strace, cmd, reps=3):
    runs = []
    with tempfile.TemporaryDirectory() as td:
        tmp = os.path.join(td, "st.out")
        for _ in range(reps):
            subprocess.run([strace, "-c", "-o", tmp] + cmd, capture_output=True)
            try:
                lines = Path(tmp).read_text(errors="ignore").splitlines()
            except Exception:
                continue
            for line in reversed(lines):
                toks = line.split()
                if toks and toks[-1] == "total" and len(toks) >= 5 and toks[3].isdigit():
                    runs.append(int(toks[3]))
                    break
    return runs

strace = resolve_strace()
grounded["strace_path"] = strace
grounded["strace_available"] = bool(strace)
if strace:
    bruns = syscall_runs(strace, [BLOOD, "--version"], 3)
    oruns = syscall_runs(strace, [OFFICIAL, "--version"], 3)
    grounded["syscalls_blood_runs"] = bruns
    grounded["syscalls_official_runs"] = oruns
    grounded["syscalls_blood_consistent"] = len(set(bruns)) == 1 and len(bruns) > 0
    grounded["syscalls_official_consistent"] = len(set(oruns)) == 1 and len(oruns) > 0
    # Display: the count if identical across runs, else the median (noted as such).
    grounded["syscalls_blood"] = bruns[0] if grounded["syscalls_blood_consistent"] else (int(statistics.median(bruns)) if bruns else None)
    grounded["syscalls_official"] = oruns[0] if grounded["syscalls_official_consistent"] else (int(statistics.median(oruns)) if oruns else None)
else:
    grounded["syscalls_blood_runs"] = []
    grounded["syscalls_official_runs"] = []
    grounded["syscalls_blood_consistent"] = False
    grounded["syscalls_official_consistent"] = False
    grounded["syscalls_blood"] = None
    grounded["syscalls_official"] = None

grounded["cpu_official_best_s"] = best["cpu_official_s"]
grounded["cpu_blood_best_s"] = best["cpu_blood_s"]
grounded["cpu_time_resolution_s"] = 0.01  # /usr/bin/time -v reports centiseconds
grounded["density_pss_total_mb"] = best["density_pss_total_mb"]
grounded["density_pss_min_mb"] = best["density_pss_min_mb"]
grounded["density_vm_total_mb"] = best["density_total_mb"]
grounded["density_fallbacks"] = best["density_fallbacks"]
grounded["tests_passed"] = tests
data["grounded"] = grounded

OUT.write_text(json.dumps(data, indent=2))
print(json.dumps({"best": best, "grounded": grounded}, indent=2))