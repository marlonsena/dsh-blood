#!/usr/bin/env python3
"""Generate composition/index.html (HyperFrames) from measurements.json.

Layout discipline (fixes the PIL v3 defects: text crossing panel borders):
- 1280x720, 64px safe margin, two-column grid with 48px gutter (552px cols,
  496px content width after panel padding). Every text block lives inside a
  panel with max-width; footnotes wrap inside their column (max 2 lines);
  mono source captions are nowrap+ellipsis inside their panel.
- Type scale: title 40, big numbers 72, labels 20, body 21, footnotes 15-16.
- Left = official (muted red), right = blood (green), consistent everywhere.
Motion: seekable GSAP only (paused timeline on window.__timelines), bars via
scaleX, count-ups via proxy tweens, staggered reveals. No clocks/random.
"""
import html
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
D = json.loads((HERE / "measurements.json").read_text())
B = D.get("best", D)
G = D.get("grounded", {})
OUT = HERE / "composition" / "index.html"

def e(s):
    return html.escape(str(s), quote=True)

def fmt(v, dec=1):
    return f"{v:,.{dec}f}" if isinstance(v, (int, float)) else str(v)

# ---- derived display values (all from this recording's measurements) ----
om = B["startup_official_median_ms"]; bm = B["startup_blood_median_ms"]
ro = B["rss_official_version_mb"]; rb = B["rss_blood_version_mb"]
rdoctor = B["rss_blood_doctor_mb"]
sys_o = G.get("syscalls_official"); sys_b = G.get("syscalls_blood")
cpu_o_ms = (G.get("cpu_official_best_s") or 0) * 1000
cpu_b_ms = (G.get("cpu_blood_best_s") or 0) * 1000
tree_b = G.get("official_tree_bytes"); blood_b = G.get("binary_bytes_blood") or D.get("binary_bytes")
size_ratio = G.get("size_ratio_tree_over_binary")
density_vm = B["density_total_mb"]; density_pss = B["density_pss_total_mb"]
off_vm20 = D["official_vm20_mb"]; off_pss20 = D["official_pss20_mb"]
cum_vm = B["density_cumulative_mb"]; cum_pss = B.get("density_cumulative_pss_mb") or cum_vm
n_tot = D["density_n"]
search_o = B["search_other_ms"]; search_b = B["search_blood_ms"]
bjq = B["bjq_ms"]; jq = B["jq_ms"]
search_ratio = search_o / max(search_b, 0.01)
bjq_ratio = jq / max(bjq, 0.01)
eq_txt = "match counts equal" if D.get("search_equal") else "match counts differ (see RESULTS)"
sys_ratio = (sys_o / sys_b) if (sys_o and sys_b) else None
cpu_ratio = (cpu_o_ms / cpu_b_ms) if cpu_b_ms > 0 else None

def ratio_txt(r, dec=0):
    return f"{r:.{dec}f}x" if r is not None else "n/a"

# scene timeline (seconds)
T = {"title": (0, 5), "startup": (5, 12), "rss": (12, 17), "kernel": (17, 25),
     "density": (25, 33), "search": (33, 37.5), "bjq": (37.5, 42),
     "score": (42, 49), "end": (49, 54)}
TOTAL = 54
FOOT = "dsh-blood demo \u00b7 live-measured"
SUB = "best of 5 rounds \u00b7 WSL2 \u00b7 kernel counters where marked"

CSS = """
* { margin:0; padding:0; box-sizing:border-box; }
html,body { width:1280px; height:720px; overflow:hidden; background:#0B0E13; }
body { font-family:"DejaVu Sans", system-ui, sans-serif; color:#E6EDF3; }
#root { position:relative; width:1280px; height:720px; overflow:hidden; background:#0B0E13; }
.scene { position:absolute; inset:0; padding:44px 64px 52px; display:flex; flex-direction:column; overflow:hidden; }
.scene .head { flex:0 0 auto; }
h1.stitle { font-size:40px; font-weight:700; letter-spacing:-0.01em; line-height:1.15; max-width:1152px; }
.ssub { font-size:16px; color:#8B98A5; margin-top:8px; max-width:1152px; line-height:1.3; }
.rule { height:2px; background:#232B38; margin:18px 0 22px; flex:0 0 auto; }
.footer { margin-top:auto; flex:0 0 auto; display:flex; justify-content:space-between; align-items:baseline;
  border-top:1px solid #232B38; padding-top:12px; font-size:15px; color:#8B98A5; }
.cols { display:grid; grid-template-columns:552px 552px; gap:48px; flex:1 1 auto; align-content:stretch; }
.panel.grow, .grow { flex:1 1 auto; }
.panel { display:flex; flex-direction:column; background:#12161D; border:1px solid #232B38; border-radius:14px; padding:26px 28px; overflow:hidden; }
.panel.wide { width:1152px; }
.clab { font-size:20px; font-weight:700; letter-spacing:0.06em; text-transform:uppercase; }
.clab.off { color:#C65B54; } .clab.blo { color:#3ECF7A; }
.big { font-size:72px; font-weight:700; line-height:1.05; margin-top:14px; max-width:496px; }
.big .unit { font-size:30px; font-weight:600; color:#8B98A5; }
.body { font-size:21px; line-height:1.35; margin-top:12px; max-width:496px; }
.muted { color:#8B98A5; }
.note { font-size:15px; line-height:1.35; color:#8B98A5; margin-top:12px; max-width:496px; height:42px; overflow:hidden; }
.note.wide { max-width:1096px; height:auto; }
.track { width:496px; height:26px; background:#1C2430; border-radius:8px; margin-top:20px; overflow:hidden; }
.track.wide { width:1096px; }
.fill { display:block; width:100%; height:100%; border-radius:8px; }
.fill.off { background:#C65B54; } .fill.blo { background:#3ECF7A; }
.chip { display:inline-block; border:1px solid #232B38; background:#12161D; border-radius:10px;
  padding:14px 20px; font-size:20px; line-height:1.3; margin-right:16px; }
.chip b { color:#3ECF7A; } .chip .muted { font-size:16px; }
.mono { font-family:"DejaVu Sans Mono", monospace; font-size:14px; color:#8B98A5;
  white-space:nowrap; overflow:hidden; text-overflow:ellipsis; max-width:496px; }
.mono.wide { max-width:1096px; }
.mono.blo { color:#3ECF7A; }
table.sb { width:1096px; border-collapse:separate; border-spacing:0 6px; }
table.sb td, table.sb th { font-size:20px; line-height:1.25; padding:6px 12px 6px 0; text-align:left; vertical-align:top; }
table.sb th { font-size:16px; text-transform:uppercase; letter-spacing:0.06em; color:#8B98A5; }
table.sb td.o { color:#C65B54; text-align:right; } table.sb td.b { color:#3ECF7A; text-align:right; font-weight:700; }
table.sb td.r { text-align:right; font-weight:700; width:110px; }
table.sb td.l { width:420px; max-width:420px; }
.dots { display:grid; grid-template-columns:repeat(10, 34px); gap:10px; margin-top:18px; width:430px; }
.dot { width:34px; height:34px; border-radius:50%; background:#3ECF7A; }
.ratio { font-size:30px; font-weight:700; margin-top:16px; }
.ratio.blo { color:#3ECF7A; } .ratio.off { color:#C65B54; }
"""

def footer(idx):
    return f'<div class="footer"><div>{FOOT}</div><div>{idx:02d} / 08</div></div>'

def head(title, sub=SUB):
    return (f'<div class="head reveal"><h1 class="stitle">{e(title)}</h1>'
            f'<div class="ssub">{e(sub)}</div><div class="rule"></div></div>')

def clip(idx, sid, label):
    s, en = T[sid]
    return (f'<section id="{sid}" class="clip scene" data-start="{s}" '
            f'data-duration="{en - s}" data-track-index="1"></section>')

scenes = []

# 1 TITLE
tests = D.get("tests_passed", "?")
scenes.append(f"""
<section id="title" class="clip scene" data-start="0" data-duration="5" data-track-index="1">
  <div style="margin-top:96px; max-width:1152px;">
    <div class="reveal" style="font-size:92px; font-weight:700; color:#3ECF7A; line-height:1.05;">dsh-blood</div>
    <div class="reveal" style="font-size:38px; margin-top:16px; max-width:900px; line-height:1.25;">DeepSeek Harness motor in Blood</div>
    <div class="reveal muted" style="font-size:20px; margin-top:14px; max-width:1000px; line-height:1.35;">
      official DSH (Node) {e(D.get("official_version",""))} vs dsh-blood {e(str(D.get("blood_version","")).replace("dsh-blood ",""))} \u00b7 measured live on this machine</div>
    <div class="reveal" style="margin-top:36px;">
      <span class="chip"><b>{fmt(D.get("binary_mb"),2)} MB</b> <span class="muted">single binary</span></span>
      <span class="chip"><b>{e(tests)} tests</b> <span class="muted">blood test, live-run</span></span>
      <span class="chip"><b>best of 5</b> <span class="muted">rounds, disclosed</span></span>
    </div>
    <div class="reveal muted" style="font-size:20px; margin-top:36px; max-width:1000px; line-height:1.35;">
      split-screen benchmark race: startup / memory / kernel counters / density / tools</div>
  </div>
  {footer(1)}
</section>""")

# 2 STARTUP
sratio = om / max(bm, 0.01)
scenes.append(f"""
<section id="startup" class="clip scene" data-start="5" data-duration="7" data-track-index="1">
  {head("Startup race: --version")}
  <div class="cols">
    <div class="panel reveal">
      <div class="clab off">Official DSH (Node)</div>
      <div class="big"><span class="cnt" data-val="{om:.1f}" data-dec="1">0.0</span><span class="unit"> ms</span></div>
      <div class="body muted">median of 10 per round, best round shown</div>
      <div class="track"><span class="fill off" id="bar-s-off"></span></div>
      <div class="note">Same job both sides: print the version string and exit.</div>
    </div>
    <div class="panel reveal">
      <div class="clab blo">dsh-blood (Blood)</div>
      <div class="big" style="color:#3ECF7A;"><span class="cnt" data-val="{bm:.2f}" data-dec="2">0.00</span><span class="unit"> ms</span></div>
      <div class="body muted">median of 10 per round, best round shown</div>
      <div class="track"><span class="fill blo" id="bar-s-blo"></span></div>
      <div class="ratio blo"><span class="cnt" data-val="{sratio:.0f}" data-dec="0">0</span>x faster to start</div>
    </div>
  </div>
  <div class="mono" style="margin-top:14px;">best-of-5: min of 5 round-medians per side \u00b7 wall clock</div>
  {footer(2)}
</section>""")

# 3 RSS
rratio = ro / max(rb, 0.01)
scenes.append(f"""
<section id="rss" class="clip scene" data-start="12" data-duration="5" data-track-index="1">
  {head("Memory: max RSS printing --version")}
  <div class="cols">
    <div class="panel reveal">
      <div class="clab off">Official DSH (Node)</div>
      <div class="big"><span class="cnt" data-val="{ro:.1f}" data-dec="1">0.0</span><span class="unit"> MB</span></div>
      <div class="track"><span class="fill off" id="bar-r-off"></span></div>
      <div class="note">Maximum resident set size via /usr/bin/time -v, median of 3 per round, best of 5.</div>
    </div>
    <div class="panel reveal">
      <div class="clab blo">dsh-blood (Blood)</div>
      <div class="big" style="color:#3ECF7A;"><span class="cnt" data-val="{rb:.1f}" data-dec="1">0.0</span><span class="unit"> MB</span></div>
      <div class="track"><span class="fill blo" id="bar-r-blo"></span></div>
      <div class="body muted" style="font-size:19px;">doctor: {fmt(rdoctor,1)} MB RSS</div>
      <div class="ratio blo"><span class="cnt" data-val="{rratio:.1f}" data-dec="1">0.0</span>x less memory</div>
    </div>
  </div>
  {footer(3)}
</section>""")

# 4 KERNEL-GROUNDED
sys_note_o = fmt(sys_o, 0) + ("" if G.get("syscalls_official_consistent") else " (median of 3)")
sys_note_b = fmt(sys_b, 0) + ("" if G.get("syscalls_blood_consistent") else " (median of 3)")
def krow(label, a, b, r, last=False):
    bb = "border-bottom:none;" if last else ""
    return (f'<tr style="{bb}"><td class="l">{e(label)}</td>'
            f'<td class="o">{e(a)}</td><td class="b">{e(b)}</td><td class="r">{e(r)}</td></tr>')
scenes.append(f"""
<section id="kernel" class="clip scene" data-start="17" data-duration="8" data-track-index="1">
  {head("Kernel-grounded counters", "deterministic or kernel-counted \u00b7 not wall-clock estimates")}
  <div class="panel wide reveal grow" style="padding:18px 28px;">
    <table class="sb">
      <tr><th>Metric</th><th style="text-align:right; color:#C65B54;">Official</th><th style="text-align:right; color:#3ECF7A;">dsh-blood</th><th style="text-align:right;">Ratio</th></tr>
      {krow("syscalls --version (strace -c)", sys_note_o, sys_note_b, ratio_txt(sys_ratio, 0))}
      {krow("CPU user+sys --version", f"{cpu_o_ms:.0f} ms", f"{cpu_b_ms:.0f} ms (<10 ms floor)" if cpu_b_ms == 0 else f"{cpu_b_ms:.0f} ms", ratio_txt(cpu_ratio, 0) if cpu_ratio else "\u226521x floor")}
      {krow("on-disk bytes (tree vs binary)", f"{tree_b:,} B" if tree_b else "?", f"{blood_b:,} B" if blood_b else "?", ratio_txt(size_ratio, 0) if size_ratio else "n/a")}
      {krow("20x acp PSS (smaps_rollup)", f"{off_pss20:.0f} MB measured", f"{density_pss:.1f} MB", ratio_txt(off_pss20 / max(density_pss, 0.01), 0), last=True)}
    </table>
    <div class="note wide">Blood identical in 3/3 runs; official median shown. CPU via /usr/bin/time -v: blood 0 ms = &lt;10 ms. PSS fallbacks: {B.get("density_fallbacks", 0)} pids.</div>
  </div>
  <div class="mono wide" style="margin-top:12px;">strace -c totals \u00b7 /usr/bin/time -v \u00b7 du -sb installed tree vs stat binary</div>
  {footer(4)}
</section>""")

# 5 DENSITY
dots = "".join('<span class="dot"></span>' for _ in range(n_tot))
dratio_vm = off_vm20 / max(density_vm, 0.01)
scenes.append(f"""
<section id="density" class="clip scene" data-start="25" data-duration="8" data-track-index="1">
  {head(f"Parallel density: {n_tot} servers side by side")}
  <div class="cols">
    <div class="panel reveal">
      <div class="clab off">Official DSH \u00d7 {n_tot} (measured)</div>
      <div class="big" style="font-size:64px;"><span class="cnt" data-val="{off_vm20:.0f}" data-dec="0">0</span><span class="unit"> MB</span></div>
      <div class="body muted">sum VmRSS, 20 spawned web servers</div>
      <div class="body">PSS: {fmt(off_pss20,0)} MB</div>
      <div class="note">Measured, not projected: 20 real web servers spawned and summed from /proc.</div>
      <div class="mono" style="margin-top:8px;">src: benchmarks/measure_official_density.py</div>
    </div>
    <div class="panel reveal">
      <div class="clab blo">dsh-blood acp \u00d7 {n_tot} (live)</div>
      <div class="dots" id="dots">{dots}</div>
      <div class="body" style="margin-top:14px;">VmRSS sum: <b style="color:#3ECF7A;"><span class="cnt" data-val="{density_vm:.1f}" data-dec="1">0.0</span> MB</b>
        \u00b7 PSS sum: <b style="color:#3ECF7A;"><span class="cnt" data-val="{density_pss:.1f}" data-dec="1">0.0</span> MB</b></div>
      <div class="ratio blo"><span class="cnt" data-val="{dratio_vm:.0f}" data-dec="0">0</span>x less VmRSS at {n_tot} processes</div>
      <div class="note">PSS splits shared pages across the set, so it reads far below summed VmRSS.</div>
    </div>
  </div>
  {footer(5)}
</section>""")

# 6 TOOL RACES (two clips)
def race(sid, start, dur, title, lname, lms, lnote, rname, rms, rnote, ratio, ratio_dec, honest):
    mx = max(lms, rms, 0.01)
    lf, rf = lms / mx, rms / mx
    fast_blood = rms < lms
    ratio_cls = "blo" if fast_blood else "off"
    ratio_line = (f'<div class="ratio {ratio_cls}">{rname} {ratio:.2f}x faster</div>' if fast_blood
                  else f'<div class="ratio {ratio_cls}">{lname} wins this one ({ratio:.2f}x)</div>')
    return f"""
<section id="{sid}" class="clip scene" data-start="{start}" data-duration="{dur}" data-track-index="1">
  {head(title)}
  <div class="cols">
    <div class="panel reveal">
      <div class="clab off">{e(lname)}</div>
      <div class="big"><span class="cnt" data-val="{lms:.1f}" data-dec="1">0.0</span><span class="unit"> ms</span></div>
      <div class="track"><span class="fill off" id="bar-{sid}-l"></span></div>
      <div class="body muted" style="font-size:19px;">{e(lnote)}</div>
    </div>
    <div class="panel reveal">
      <div class="clab blo">{e(rname)}</div>
      <div class="big" style="color:#3ECF7A;"><span class="cnt" data-val="{rms:.1f}" data-dec="1">0.0</span><span class="unit"> ms</span></div>
      <div class="track"><span class="fill blo" id="bar-{sid}-r"></span></div>
      <div class="body muted" style="font-size:19px;">{e(rnote)}</div>
      {ratio_line}
    </div>
  </div>
  <div class="mono" style="margin-top:14px;">{e(honest)}</div>
  {footer(6)}
</section>"""

scenes.append(race("search", 33, 4.5, "Tool race: search the repo",
    str(D.get("search_other_short", "grep -r")).upper(), search_o,
    f"{D.get('search_other_matches')} matching lines",
    "bgrep (Blood)", search_b,
    f"{D.get('search_blood_matches')} matching lines \u00b7 {eq_txt}",
    search_ratio, 2,
    "best of 5 \u00b7 median of 3/round \u00b7 small src/ tree"))
scenes.append(race("bjq", 37.5, 4.5, f"Tool race: NDJSON filter ({D.get('ndjson_lines',0)//1000}k lines)",
    "jq", jq, f"{D.get('jq_matches')} records out",
    "bjq (Blood)", bjq, f"{D.get('bjq_matches')} records out \u00b7 select(.v>500)",
    bjq_ratio, 2,
    "best of 5 \u00b7 median of 3/round \u00b7 same NDJSON"))

# 7 SCOREBOARD
score_rows = [
    ("startup --version", f"{om:.1f} ms", f"{bm:.2f} ms", ratio_txt(sratio, 0)),
    ("RSS --version", f"{ro:.1f} MB", f"{rb:.1f} MB", ratio_txt(rratio, 1)),
    (f"{n_tot}x acp VmRSS (measured)", f"{off_vm20:,.0f} MB", f"{density_vm:.1f} MB", ratio_txt(dratio_vm, 0)),
    (f"{n_tot}x acp PSS (measured)", f"{off_pss20:,.0f} MB", f"{density_pss:.1f} MB", ratio_txt(off_pss20 / max(density_pss, 0.01), 0)),
    ("repo search", f"{search_o:.1f} ms", f"{search_b:.1f} ms", ratio_txt(search_ratio, 2)),
    ("NDJSON filter", f"{jq:.1f} ms", f"{bjq:.1f} ms", ratio_txt(bjq_ratio, 2)),
    ("syscalls --version", fmt(sys_o, 0) if sys_o else "n/a", fmt(sys_b, 0) if sys_b else "n/a", ratio_txt(sys_ratio, 0)),
    ("on-disk bytes (tree vs binary)", f"{tree_b:,} B" if tree_b else "?", f"{blood_b:,} B" if blood_b else "?", ratio_txt(size_ratio, 0) if size_ratio else "n/a"),
]
rows_html = "".join(
    f'<tr class="srow"><td class="l">{e(a)}</td><td class="o">{e(b)}</td><td class="b">{e(c)}</td><td class="r">{e(d)}</td></tr>'
    for a, b, c, d in score_rows)
scenes.append(f"""
<section id="score" class="clip scene" data-start="42" data-duration="7" data-track-index="1">
  {head("Scoreboard")}
  <div class="panel wide reveal grow" style="padding:16px 28px;">
    <table class="sb">
      <tr><th>Metric</th><th style="text-align:right; color:#C65B54;">Official</th><th style="text-align:right; color:#3ECF7A;">dsh-blood</th><th style="text-align:right;">Ratio</th></tr>
      {rows_html}
    </table>
    <div class="note wide">Official density is measured: 20 spawned web servers, VmRSS+PSS summed from /proc (measure_official_density.py, RESULTS-engine-2026-12-26.md).</div>
  </div>
  {footer(7)}
</section>""")

# 8 END CARD
scenes.append(f"""
<section id="end" class="clip scene" data-start="49" data-duration="5" data-track-index="1">
  <div style="margin-top:120px; max-width:1152px;">
    <div class="reveal" style="font-size:26px; color:#8B98A5;">dsh-blood \u00b7 DeepSeek Harness motor in Blood</div>
    <div class="reveal mono blo wide" style="font-size:44px; font-family:'DejaVu Sans Mono',monospace; margin-top:22px; max-width:1096px;">github.com/marlonsena/dsh-blood</div>
    <div class="reveal muted" style="font-size:20px; margin-top:26px; max-width:1000px; line-height:1.4;">
      best of 5 rounds \u00b7 WSL2 \u00b7 measured live on this machine \u00b7 binary {fmt(D.get("binary_mb"),2)} MB \u00b7 {e(tests)} tests passed</div>
    <div class="reveal" style="margin-top:40px; border:1px solid #232B38; background:#12161D; border-radius:12px; padding:20px 24px; max-width:820px; overflow:hidden;">
      <div class="mono" style="font-size:15px; margin-bottom:8px;">re-record (re-measures everything, then re-renders):</div>
      <div class="mono blo" style="font-size:24px; max-width:760px;">$ bash benchmarks/demo/demo.sh</div>
    </div>
  </div>
  {footer(8)}
</section>""")

# ---- GSAP timeline (seekable, absolute positions) ----
def counters_js(sid, at):
    return [f'countUp("#{sid} .cnt", {at});']

bar_js = [
    ('#bar-s-off', 1.0, 5.7), ('#bar-s-blo', bm / max(om, 0.01), 5.85),
    ('#bar-r-off', 1.0, 12.7), ('#bar-r-blo', rb / max(ro, 0.01), 12.85),
    ('#bar-search-l', search_o / max(search_o, search_b), 33.6),
    ('#bar-search-r', search_b / max(search_o, search_b), 33.75),
    ('#bar-bjq-l', 1.0, 38.1), ('#bar-bjq-r', bjq / max(jq, bjq), 38.25),
]
bars = "\n".join(
    f'  tl.fromTo("{sel}", {{ scaleX: 0 }}, {{ scaleX: {frac:.4f}, duration: 1.1, ease: "power3.out", transformOrigin: "left center" }}, {at});'
    for sel, frac, at in bar_js)

JS = f"""
window.__timelines = window.__timelines || {{}};
const tl = gsap.timeline({{ paused: true }});
function countUp(scope, at) {{
  document.querySelectorAll(scope).forEach(function(el) {{
    const end = parseFloat(el.dataset.val), dec = parseInt(el.dataset.dec, 10);
    const o = {{ v: 0 }};
    tl.fromTo(o, {{ v: 0 }}, {{ v: end, duration: 1.2, ease: "power2.out",
      onUpdate: function() {{ el.textContent = o.v.toLocaleString("en-US", {{ minimumFractionDigits: dec, maximumFractionDigits: dec }}); }} }}, at);
  }});
}}
function reveal(scope, at) {{
  tl.fromTo(scope + " .reveal", {{ y: 20, opacity: 0.3 }},
    {{ y: 0, opacity: 1, duration: 0.5, ease: "power3.out", stagger: 0.09 }}, at);
}}
reveal("#title", 0.05);
reveal("#startup", 5.05); countUp("#startup .cnt", 5.7);
reveal("#rss", 12.05); countUp("#rss .cnt", 12.7);
reveal("#kernel", 17.05);
reveal("#density", 25.05); countUp("#density .cnt", 25.8);
reveal("#search", 33.05); countUp("#search .cnt", 33.6);
reveal("#bjq", 37.55); countUp("#bjq .cnt", 38.1);
reveal("#score", 42.05);
reveal("#end", 49.05);
{bars}
tl.fromTo("#dots .dot", {{ scale: 0, opacity: 0 }},
  {{ scale: 1, opacity: 1, duration: 0.35, ease: "back.out(1.7)", stagger: 0.12 }}, 25.7);
window.__timelines["main"] = tl;
"""

html_doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=1280, height=720" />
<title>dsh-blood demo (live-measured)</title>
<script src="https://cdn.jsdelivr.net/npm/gsap@3.15.0/dist/gsap.min.js"></script>
<style>{CSS}</style>
</head>
<body>
<div id="root" data-composition-id="main" data-start="0" data-duration="{TOTAL}" data-width="1280" data-height="720">
<div style="position:absolute; inset:0; background:#0B0E13;"></div>
{''.join(scenes)}
</div>
<script>{JS}</script>
</body>
</html>
"""

OUT.write_text(html_doc)
print(f"wrote {OUT} ({len(html_doc)} bytes)")
print(f"startup {om} vs {bm} ({sratio:.1f}x) | rss {ro} vs {rb} ({rratio:.1f}x) | "
      f"densityVm {off_vm20} vs {density_vm} ({dratio_vm:.0f}x) | pss {density_pss} | "
      f"search {search_o} vs {search_b} ({search_ratio:.2f}x) | bjq {bjq} vs jq {jq} ({bjq_ratio:.2f}x) | "
      f"syscalls {sys_o} vs {sys_b} | binary {D.get('binary_mb')} MB tests {tests}")
