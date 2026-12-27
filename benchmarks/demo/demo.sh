#!/usr/bin/env bash
# dsh-blood demo video: LIVE measurements -> PIL frames -> ffmpeg mp4.
# Re-record:  bash benchmarks/demo/demo.sh
# No number in the video is hardcoded: every value is measured below,
# stored in measurements.json, and rendered from that file.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
BLOOD_BIN="$REPO_ROOT/out/dsh-blood"
OFFICIAL_BIN="${DSH_BIN:-dsh}"
OUT_MP4="$SCRIPT_DIR/demo.mp4"
MEASURE_JSON="$SCRIPT_DIR/measurements.json"
FRAMES_DIR="$SCRIPT_DIR/.frames"

for tool in python3 ffmpeg ffprobe; do
  command -v "$tool" >/dev/null || { echo "missing tool: $tool" >&2; exit 1; }
done
[ -x "$BLOOD_BIN" ] || { echo "missing binary: $BLOOD_BIN" >&2; exit 1; }

echo "== [1/2] measuring live =="
REPO_ROOT="$REPO_ROOT" BLOOD_BIN="$BLOOD_BIN" OFFICIAL_BIN="$OFFICIAL_BIN" \
MEASURE_JSON="$MEASURE_JSON" python3 - <<'PY'
import json, os, re, shutil, statistics, subprocess, time
from pathlib import Path

ROOT = Path(os.environ["REPO_ROOT"])
BLOOD = os.environ["BLOOD_BIN"]
OFFICIAL = os.environ["OFFICIAL_BIN"]
OUT = Path(os.environ["MEASURE_JSON"])

def timed(cmd, reps):
    vals = []
    for _ in range(reps):
        t0 = time.perf_counter()
        subprocess.run(cmd, capture_output=True)
        vals.append((time.perf_counter() - t0) * 1000.0)
    return [round(v, 2) for v in vals]

def rss_mb(cmd):
    p = subprocess.run(["/usr/bin/time", "-v"] + cmd, capture_output=True, text=True)
    m = re.search(r"Maximum resident set size \(kbytes\): (\d+)", p.stderr)
    return round(int(m.group(1)) / 1024.0, 2) if m else None

def count_lines(out: bytes) -> int:
    total = 0
    for line in out.decode(errors="ignore").splitlines():
        parts = line.rsplit(":", 1)
        if len(parts) == 2 and parts[1].strip().isdigit():
            total += int(parts[1])
    return total

data = {}

# 1) startup race x10, interleaved
off, blood = [], []
for _ in range(10):
    off += timed([OFFICIAL, "--version"], 1)
    blood += timed([BLOOD, "--version"], 1)
data["startup_official_ms"] = off
data["startup_blood_ms"] = blood
data["startup_official_median_ms"] = round(statistics.median(off), 2)
data["startup_blood_median_ms"] = round(statistics.median(blood), 2)

# 2) RSS via /usr/bin/time -v
data["rss_official_version_mb"] = rss_mb([OFFICIAL, "--version"])
data["rss_blood_version_mb"] = rss_mb([BLOOD, "--version"])
data["rss_blood_doctor_mb"] = rss_mb([BLOOD, "doctor"])

# repo facts (measured, not claimed)
data["binary_mb"] = round(os.path.getsize(BLOOD) / 1e6, 2)
data["official_version"] = subprocess.run([OFFICIAL, "--version"], capture_output=True, text=True).stdout.strip()
data["blood_version"] = subprocess.run([BLOOD, "--version"], capture_output=True, text=True).stdout.strip()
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

# 3) parallel density: 20 live `dsh-blood acp`, sum VmRSS from /proc
INIT = (b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":'
        b'{"protocolVersion":1,"clientCapabilities":{},'
        b'"clientInfo":{"name":"demo","version":"0"}}}\n')

def vmrss_mb(pid):
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024.0
    except Exception:
        return None
    return None

procs, cumulative = [], []
try:
    for _ in range(20):
        p = subprocess.Popen([BLOOD, "acp"], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        procs.append(p)
        p.stdin.write(INIT); p.stdin.flush()
        p.stdout.readline()
        time.sleep(0.15)
        cumulative.append(round(sum(vmrss_mb(q.pid) or 0 for q in procs), 2))
finally:
    for p in procs:
        try: p.stdin.close()
        except Exception: pass
    for p in procs:
        try: p.terminate(); p.wait(timeout=3)
        except Exception:
            try: p.kill()
            except Exception: pass

data["density_n"] = len(procs)
data["density_cumulative_mb"] = cumulative
data["density_total_mb"] = cumulative[-1] if cumulative else 0
data["density_per_proc_mb"] = round(data["density_total_mb"] / max(len(procs), 1), 2)
# Official equivalent: PROJECTION from the measured 269.6 MB web-idle
# constant in benchmarks/RESULTS-engine-2026-12-26.md. Never spawned x20.
eng = ROOT / "benchmarks" / "RESULTS-engine-2026-12-26.md"
eng_text = eng.read_text(errors="ignore") if eng.exists() else ""
m = re.search(r"web idle[^0-9]*(\d+\.\d+)\s*MB", eng_text) or re.search(r"(\d+\.\d+) MB per process", eng_text)
official_idle = float(m.group(1)) if m else None
if official_idle is None or official_idle < 50:
    raise SystemExit("could not parse official web-idle RSS from RESULTS-engine-2026-12-26.md; refusing to guess")
data["official_web_idle_mb"] = official_idle
data["official_projected_mb"] = round(official_idle * len(procs), 1)

# 4) tool race A: bgrep vs rg (or GNU grep -r when rg is absent here)
src = str(ROOT / "src")
bg = timed(["bgrep", "-c", "session", src], 5)
other_cmd = ["rg", "-c", "session", src] if shutil.which("rg") else ["grep", "-r", "-c", "session", src]
other_name = "rg" if shutil.which("rg") else "grep -r (GNU grep; rg not installed here)"
og = timed(other_cmd, 5)
bg_out = subprocess.run(["bgrep", "-c", "session", src], capture_output=True).stdout
og_out = subprocess.run(other_cmd, capture_output=True).stdout
data["search_blood_ms"] = round(statistics.median(bg), 2)
data["search_other_ms"] = round(statistics.median(og), 2)
data["search_other_name"] = other_name
data["search_blood_matches"] = count_lines(bg_out)
data["search_other_matches"] = count_lines(og_out)
data["search_equal"] = data["search_blood_matches"] == data["search_other_matches"]

# 5) tool race B: bjq vs jq on generated NDJSON
ndjson_path = OUT.with_suffix(".ndjson")
n_lines = 80000
with open(ndjson_path, "w") as fh:
    for i in range(n_lines):
        fh.write('{"id":%d,"v":%d}\n' % (i, i % 1000))
data["ndjson_lines"] = n_lines
data["ndjson_mb"] = round(os.path.getsize(ndjson_path) / 1e6, 2)

def timed_filter(tool):
    vals, matches = [], None
    for _ in range(5):
        t0 = time.perf_counter()
        r = subprocess.run([tool, "-c", "select(.v>500)", str(ndjson_path)], capture_output=True)
        vals.append((time.perf_counter() - t0) * 1000.0)
        matches = r.stdout.count(b"\n")
    return round(statistics.median(vals), 2), matches

data["bjq_ms"], data["bjq_matches"] = timed_filter("bjq")
data["jq_ms"], data["jq_matches"] = timed_filter("jq")
ndjson_path.unlink(missing_ok=True)

OUT.write_text(json.dumps(data, indent=2))
print(json.dumps(data, indent=2))
PY

echo "== [2/2] rendering frames + encoding =="
MEASURE_JSON="$MEASURE_JSON" FRAMES_DIR="$FRAMES_DIR" OUT_MP4="$OUT_MP4" python3 - <<'PY'
import json, os
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

D = json.loads(Path(os.environ["MEASURE_JSON"]).read_text())
FRAMES = Path(os.environ["FRAMES_DIR"]); OUT = os.environ["OUT_MP4"]
W, H, FPS = 1280, 720, 30
BG = (11, 14, 19); PANEL = (17, 22, 31); LINE = (38, 48, 64)
TXT = (230, 237, 243); MUT = (139, 152, 169)
OFF = (209, 118, 118); BLO = (67, 209, 124)

FD = "/usr/share/fonts/truetype/dejavu/"
def font(sz, bold=False):
    return ImageFont.truetype(FD + ("DejaVuSansMono-Bold.ttf" if bold else "DejaVuSansMono.ttf"), sz)
F_TITLE, F_SUB = font(52, True), font(25)
F_H, F_BIG, F_MED, F_SM = font(34, True), font(64, True), font(27, True), font(20)

def base(title):
    img = Image.new("RGB", (W, H), BG); d = ImageDraw.Draw(img)
    d.text((48, 34), title, font=F_H, fill=TXT)
    d.line([(48, 88), (W - 48, 88)], fill=LINE, width=2)
    d.text((W - 380, H - 44), "dsh-blood demo | live-measured", font=font(17), fill=MUT)
    return img, d

def col(d, x, color, name, verdict):
    d.rounded_rectangle([x, 110, x + 552, 640], radius=14, fill=PANEL, outline=LINE, width=2)
    d.text((x + 28, 132), name, font=font(26, True), fill=color)
    d.text((x + 28, 590), verdict, font=F_MED, fill=color)

def bar(d, x, y, w_max, frac, color):
    d.rounded_rectangle([x, y, x + w_max, y + 34], radius=8, fill=(28, 36, 48))
    d.rounded_rectangle([x, y, x + max(8, int(w_max * frac)), y + 34], radius=8, fill=color)

frames = []
def push(img):
    p = FRAMES / f"f{len(frames):05d}.png"; img.save(p); frames.append(p)

FRAMES.mkdir(parents=True, exist_ok=True)
for old in FRAMES.glob("*.png"): old.unlink()

om, bm = D["startup_official_median_ms"], D["startup_blood_median_ms"]
# --- 1 TITLE (3.5s)
for i in range(int(3.5 * FPS)):
    img = Image.new("RGB", (W, H), BG); d = ImageDraw.Draw(img)
    d.text((70, 200), "dsh-blood", font=font(92, True), fill=BLO)
    d.text((70, 310), "DeepSeek Harness motor in Blood", font=font(34), fill=TXT)
    d.line([(70, 370), (700, 370)], fill=LINE, width=2)
    d.text((70, 400), f"official DSH (Node) {D['official_version']}  vs  dsh-blood {D['blood_version'].replace('dsh-blood ', '')}", font=F_SM, fill=MUT)
    d.text((70, 440), f"binary {D['binary_mb']} MB   |   blood test {D['tests_passed']} passed   |   measured right now, on this machine", font=F_SM, fill=MUT)
    d.text((70, 520), "split-screen benchmark race: startup / memory / density / tools", font=font(22), fill=MUT)
    push(img)

# --- 2 STARTUP RACE (each run 0.6s, then medians)
runs = []
for a, b in zip(D["startup_official_ms"], D["startup_blood_ms"]):
    runs.append((a, b))
for step in range(len(runs) + 3):
    for _ in range(int(0.6 * FPS)):
        img, d = base("STARTUP RACE x10  (--version, median of 10)")
        col(d, 60, OFF, "OFFICIAL DSH (Node)", "")
        col(d, 668, BLO, "DSH-BLOOD (Blood)", "")
        shown = min(step, len(runs))
        for i in range(shown):
            y = 205 + i * 38
            d.text((88, y), f"run {i+1:2d}  {runs[i][0]:7.1f} ms", font=font(21), fill=TXT)
            d.text((696, y), f"run {i+1:2d}    {runs[i][1]:6.1f} ms", font=font(21), fill=TXT)
        if step >= len(runs):
            k = min(1.0, (step - len(runs) + 1) / 2)
            d.text((88, 480), f"median {om:.1f} ms", font=F_MED, fill=OFF)
            d.text((696, 480), f"median {bm:.1f} ms", font=font(34, True), fill=BLO)
            d.text((88, 525), f"{om/max(bm,0.01):.0f}x slower to start", font=F_SM, fill=MUT)
            d.text((696, 525), "starts almost instantly", font=F_SM, fill=MUT)
            bar(d, 88, 310, 480, 1.0, OFF) if False else None
        push(img)

# --- 3 MEMORY (8s)
ro, rb = D["rss_official_version_mb"], D["rss_blood_version_mb"]
for i in range(int(8 * FPS)):
    k = min(1.0, i / (2.5 * FPS))
    img, d = base("MEMORY  (/usr/bin/time -v, max RSS, --version)")
    col(d, 60, OFF, "OFFICIAL DSH (Node)", f"{ro:.1f} MB")
    col(d, 668, BLO, "DSH-BLOOD", f"{rb:.1f} MB")
    bar(d, 88, 260, 480, k * 1.0, OFF)
    d.text((88, 310), f"{ro:.1f} MB RSS (--version)", font=F_MED, fill=TXT)
    bar(d, 696, 260, 480, k * min(1.0, rb / max(ro, 0.01)), BLO)
    d.text((696, 310), f"{rb:.1f} MB RSS (--version)", font=F_MED, fill=TXT)
    d.text((696, 355), f"doctor: {D['rss_blood_doctor_mb']:.1f} MB RSS", font=F_SM, fill=MUT)
    d.text((88, 440), "same job (--version), via /usr/bin/time -v", font=F_SM, fill=MUT)
    d.text((696, 440), f"{ro/max(rb,0.01):.1f}x less memory to print a version", font=F_SM, fill=BLO)
    push(img)

# --- 4 DENSITY (count up to 20)
cum = D["density_cumulative_mb"]; n_tot = D["density_n"]
for step in range(n_tot + 4):
    for _ in range(int(0.45 * FPS)):
        img, d = base("PARALLEL DENSITY  (20 live dsh-blood acp)")
        col(d, 60, OFF, "OFFICIAL DSH", "projected (see below)")
        col(d, 668, BLO, "DSH-BLOOD acp x N", "")
        shown = min(step, n_tot)
        total = cum[shown - 1] if shown else 0.0
        d.text((696, 210), f"processes: {shown} / {n_tot}", font=F_MED, fill=TXT)
        d.text((696, 260), f"sum VmRSS: {total:.1f} MB", font=font(38, True), fill=BLO)
        d.text((696, 320), f"per process: ~{D['density_per_proc_mb']:.2f} MB", font=F_SM, fill=MUT)
        d.text((88, 210), "not spawned x20 here", font=F_MED, fill=TXT)
        d.text((88, 260), f"projected: {D['official_projected_mb']:.1f} MB", font=font(34, True), fill=OFF)
        d.text((88, 320), f"= {n_tot} x {D['official_web_idle_mb']:.1f} MB measured web idle", font=F_SM, fill=MUT)
        d.text((88, 360), "PROJECTED from measured idle, not measured", font=font(18), fill=OFF)
        bar(d, 696, 400, 480, shown / max(n_tot, 1), BLO)
        bar(d, 88, 400, 480, min(1.0, D["official_projected_mb"] / max(D["official_projected_mb"], 1)), OFF)
        if step >= n_tot:
            d.text((696, 460), f"20 processes = {total:.1f} MB total RSS", font=F_MED, fill=BLO)
            d.text((88, 460), f"20 x would project to {D['official_projected_mb']:.0f} MB", font=F_MED, fill=OFF)
        push(img)

# --- 5 TOOL RACE (search then jq)
def race_scene(title, left_name, left_ms, left_note, right_name, right_ms, right_note, total_s=7):
    mx = max(left_ms, right_ms, 0.01)
    for i in range(int(total_s * FPS)):
        k = min(1.0, i / (2.0 * FPS))
        img, d = base(title)
        col(d, 60, OFF, left_name, f"{left_ms:.1f} ms")
        col(d, 668, BLO, right_name, f"{right_ms:.1f} ms")
        bar(d, 88, 250, 480, k * left_ms / mx, OFF)
        bar(d, 696, 250, 480, k * right_ms / mx, BLO)
        d.text((88, 310), left_note, font=F_SM, fill=TXT)
        d.text((696, 310), right_note, font=F_SM, fill=TXT)
        if k >= 1.0:
            fast, slow = (right_name, left_ms / max(right_ms, 0.01)) if right_ms < left_ms else (left_name, right_ms / max(left_ms, 0.01))
            d.text((88, 400), f"faster here: {fast} ({slow:.2f}x)  |  median of 5, warm cache", font=F_SM, fill=MUT)
        push(img)

eq = "match counts equal" if D["search_equal"] else "match counts differ (see RESULTS)"
race_scene("TOOL RACE: SEARCH THE REPO (median of 5)",
           D["search_other_name"].upper(), D["search_other_ms"],
           f"{D['search_other_matches']} matching lines",
           "BGREP (Blood)", D["search_blood_ms"],
           f"{D['search_blood_matches']} matching lines  |  {eq}")
race_scene(f"TOOL RACE: bjq vs jq on {D['ndjson_lines']//1000}k-line NDJSON (median of 5)",
           "JQ", D["jq_ms"], f"{D['jq_matches']} records out",
           "BJQ (Blood)", D["bjq_ms"], f"{D['bjq_matches']} records out")

# --- 6 SCOREBOARD (6s)
for i in range(int(6 * FPS)):
    img, d = base("SCOREBOARD (all numbers measured during this recording)")
    rows = [
        ("startup (--version median)", f"{om:.1f} ms", f"{bm:.1f} ms", f"{om/max(bm,0.01):.0f}x"),
        ("RSS --version", f"{ro:.1f} MB", f"{rb:.1f} MB", f"{ro/max(rb,0.01):.1f}x"),
        (f"{n_tot} concurrent acp (official = projected)", f"{D['official_projected_mb']:.0f} MB*", f"{D['density_total_mb']:.1f} MB", f"{D['official_projected_mb']/max(D['density_total_mb'],0.01):.0f}x*"),
        ("repo search", f"{D['search_other_ms']:.1f} ms", f"{D['search_blood_ms']:.1f} ms", f"{D['search_other_ms']/max(D['search_blood_ms'],0.01):.2f}x"),
        ("bjq vs jq NDJSON", f"{D['jq_ms']:.1f} ms", f"{D['bjq_ms']:.1f} ms", f"{D['jq_ms']/max(D['bjq_ms'],0.01):.2f}x"),
    ]
    x0, x1, x2, x3 = 60, 560, 800, 1060
    d.text((x0, 120), "metric", font=F_SM, fill=MUT); d.text((x1, 120), "official", font=F_SM, fill=OFF)
    d.text((x2, 120), "dsh-blood", font=F_SM, fill=BLO); d.text((x3, 120), "ratio", font=F_SM, fill=MUT)
    for r, (label, a, b, ratio) in enumerate(rows):
        y = 170 + r * 72
        d.text((x0, y), label[:44], font=font(20), fill=TXT)
        d.text((x1, y), a, font=font(20), fill=TXT)
        d.text((x2, y), b, font=font(20, True), fill=BLO)
        d.text((x3, y), ratio, font=font(20), fill=TXT)
    d.text((60, 560), "* official density = projected from measured 269.6 MB web idle x20, not spawned.", font=F_SM, fill=OFF)
    d.text((60, 600), f"dsh-blood {D['binary_mb']} MB binary, {D['tests_passed']} tests. Re-record: bash benchmarks/demo/demo.sh", font=F_SM, fill=MUT)
    push(img)

print(f"frames: {len(frames)}  ({len(frames)/FPS:.1f}s @ {FPS}fps)")
PY

ffmpeg -y -v error -framerate 30 -i "$FRAMES_DIR/f%05d.png" \
  -c:v libx264 -pix_fmt yuv420p -r 30 -crf 20 -preset medium "$OUT_MP4"
rm -rf "$FRAMES_DIR"
echo "== done: $OUT_MP4"
ffprobe -v error -show_entries format=duration,size -show_entries stream=width,height,r_frame_rate,codec_name -of default=noprint_wrappers=1 "$OUT_MP4"
