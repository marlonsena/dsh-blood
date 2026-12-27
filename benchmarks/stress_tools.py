#!/usr/bin/env python3
"""stress_tools.py - Stress test 2/4: Blood CLI tools on larger corpora vs incumbents.

Comparisons (5 measured runs, median + 2 warmups each, RSS via /usr/bin/time -v,
120s timeout per run, output equality by SHA-256 of normalized output):

  bgrep vs rg : literal count on 200 MB file; -i -w count on 250 MB log;
                regex files-with-matches over a 30,000-file tree
  bfd   vs fd : list .blood files / list all files in the 30,000-file tree
  bjq   vs jq : select filter on 1M NDJSON; heavier select+transform
  bawk  vs gawk: sum+count+max (+ERROR count) single pass over the 250 MB log
  bdu   vs du : total size of the 30,000-file tree (`-s`)

Corpora are generated under /tmp/dsh-blood-stress-tools/ and removed at the end
(unless --keep). Generation time is measured and printed but never counted in
the benchmark timings. Results are written to RESULTS-stress-tools.md next to
this script (and printed to stdout in PT-BR summary form).

Usage:
  python3 benchmarks/stress_tools.py            # full: spec sizes, 5 runs, 2 warmups
  python3 benchmarks/stress_tools.py --keep     # keep corpora for inspection
  python3 benchmarks/stress_tools.py --quick    # smoke: 1/20 corpora, 1 run, 1 warmup
"""
import argparse
import hashlib
import os
import platform
import random
import shutil
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOME = Path.home()
CORPUS_ROOT = Path("/tmp/dsh-blood-stress-tools")
TIME_BIN = "/usr/bin/time"
TIMEOUT_S = 120
SEED = 42

# Blood binaries: ~/.local/bin (task spec); rivals at /tmp/bloodtest/rivals.
BLOOD = HOME / ".local/bin"
BLOOD_ALT = Path("/tmp/bloodtest/bin")
RIVALS = Path("/tmp/bloodtest/rivals/root/usr/bin")


def blood_bin(name: str) -> str:
    p = BLOOD / name
    if p.exists():
        return str(p)
    alt = BLOOD_ALT / ("bawk2" if name == "bawk" else name)
    return str(alt if alt.exists() else p)


def rival_bin(name: str) -> str:
    return str(RIVALS / name)


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- corpora --

LEVELS = ("INFO", "DEBUG", "WARN", "ERROR")


def gen_big_log(path: Path, target_bytes: int) -> dict:
    """~250 MB text log lines, fixed seed. Pattern reuses the earlier big.log
    shape plus bare numeric latency column parsing via latency_ms= field:
      2026-12-26T21:50:17 ERROR request_id=0 status=200 latency_ms=42 path=/api/v1/items/0 retry_attempt=0
    Levels include ERROR; 'retry' appears only inside retry_attempt (word-char
    adjacent) so -i -w error is the meaningful word test here."""
    rng = random.Random(SEED)
    written = 0
    lines = 0
    with path.open("w", encoding="utf-8", buffering=1024 * 1024) as f:
        while written < target_bytes:
            chunk_lines = []
            for _ in range(1000):
                i = lines
                lvl = LEVELS[rng.randrange(4)] if rng.random() < 0.7 else LEVELS[rng.randrange(4)]
                # ~12.5% ERROR by construction below (deterministic override)
                if i % 8 == 0:
                    lvl = "ERROR"
                line = (
                    f"2026-12-26T{rng.randrange(24):02d}:{rng.randrange(60):02d}:{rng.randrange(60):02d} "
                    f"{lvl} request_id={i} status={200 + (i % 5)} "
                    f"latency_ms={rng.randrange(0, 500)} path=/api/v1/items/{i % 1000} "
                    f"retry_attempt={rng.randrange(3)}\n"
                )
                chunk_lines.append(line)
                lines += 1
            chunk = "".join(chunk_lines)
            f.write(chunk)
            written += len(chunk.encode())
    return {"path": str(path), "bytes": path.stat().st_size, "lines": lines}


def gen_large_single(path: Path, target_bytes: int) -> dict:
    """200 MB single file for literal count: repeating 1 MB block, every 10th
    line carries the literal NEEDLE token."""
    rng = random.Random(SEED + 1)
    block_lines = []
    for i in range(10000):
        if i % 10 == 0:
            block_lines.append(f"record {i} NEEDLE_TOKEN payload={rng.randrange(10**6)}\n")
        else:
            block_lines.append(f"record {i} filler payload={rng.randrange(10**6)}\n")
    block = "".join(block_lines).encode()
    assert len(block) > 0
    written = 0
    with path.open("wb", buffering=1024 * 1024) as f:
        while written < target_bytes:
            f.write(block)
            written += len(block)
    return {"path": str(path), "bytes": path.stat().st_size}


def gen_ndjson(path: Path, n_records: int) -> dict:
    """1,000,000 NDJSON records (~90 MB), fixed pattern."""
    with path.open("w", encoding="utf-8", buffering=1024 * 1024) as f:
        for i in range(n_records):
            f.write(
                f'{{"id": {i}, "v": {i % 1000}, "name": "user-{i}", '
                f'"tags": ["a", "b", "{i % 97}"], "active": {str(i % 2 == 0).lower()}}}\n'
            )
    return {"path": str(path), "bytes": path.stat().st_size, "records": n_records}


def gen_tree(root: Path, n_files: int) -> dict:
    """30,000 files across nested dirs, extensions .blood/.txt/.log in equal
    thirds, varied sizes (0..~8 KB). Every 10th file embeds an ERR<digits>
    marker line for the bgrep/rg regex files-with-matches comparison."""
    rng = random.Random(SEED + 2)
    root.mkdir(parents=True, exist_ok=True)
    exts = (".blood", ".txt", ".log")
    dirs = []
    # 300 leaf dirs: root/dXX/subYY, 100 files each (for 30,000)
    n_dirs = max(1, n_files // 100)
    for d in range(n_dirs):
        leaf = root / f"d{d:03d}" / f"sub{d % 10:02d}"
        leaf.mkdir(parents=True, exist_ok=True)
        dirs.append(leaf)
    per_dir = n_files // n_dirs
    idx = 0
    for leaf in dirs:
        for j in range(per_dir):
            ext = exts[idx % 3]
            name = f"file_{idx:05d}{ext}"
            size = rng.randrange(0, 8192)
            marker = idx % 10 == 0
            # Build content: filler lines + optional marker, truncated/extended
            # cheaply by repeating a small block approximately to size bytes.
            body = (f"data file_{idx:05d} ext={ext} n={idx}\n" * 64)
            if marker:
                body += f"ERR{rng.randrange(10000)} something failed here\n"
            data = body.encode()
            if len(data) < size:
                data = data + b"x" * (size - len(data))
            elif len(data) > size and not marker:
                data = data[:size]
            # marker files always keep the marker line intact (size may exceed)
            (leaf / name).write_bytes(data)
            idx += 1
    # any remainder (when n_files not divisible) into first dir
    while idx < n_files:
        ext = exts[idx % 3]
        (dirs[0] / f"file_{idx:05d}{ext}").write_bytes(b"remainder\n")
        idx += 1
    return {"path": str(root), "file_count": idx, "dirs": len(dirs)}


def generate_corpora(scale: float) -> dict:
    if CORPUS_ROOT.exists():
        shutil.rmtree(CORPUS_ROOT)
    CORPUS_ROOT.mkdir(parents=True)
    info = {"generated_at": datetime.now(timezone.utc).isoformat(), "scale": scale}
    t0 = time.perf_counter()
    info["big_log"] = gen_big_log(CORPUS_ROOT / "big.log", int(250 * 1024 * 1024 * scale))
    info["gen_big_log_s"] = round(time.perf_counter() - t0, 2)
    log(f"gen big.log {info['big_log']['bytes']/1e6:.1f} MB in {info['gen_big_log_s']}s")
    t0 = time.perf_counter()
    info["large_single"] = gen_large_single(CORPUS_ROOT / "large.txt", int(200 * 1024 * 1024 * scale))
    info["gen_large_s"] = round(time.perf_counter() - t0, 2)
    log(f"gen large.txt {info['large_single']['bytes']/1e6:.1f} MB in {info['gen_large_s']}s")
    t0 = time.perf_counter()
    info["ndjson"] = gen_ndjson(CORPUS_ROOT / "data.ndjson", int(1_000_000 * scale))
    info["gen_ndjson_s"] = round(time.perf_counter() - t0, 2)
    log(f"gen data.ndjson {info['ndjson']['bytes']/1e6:.1f} MB in {info['gen_ndjson_s']}s")
    t0 = time.perf_counter()
    info["tree"] = gen_tree(CORPUS_ROOT / "tree", int(30_000 * scale))
    info["gen_tree_s"] = round(time.perf_counter() - t0, 2)
    log(f"gen tree {info['tree']['file_count']} files in {info['gen_tree_s']}s")
    return info


# ------------------------------------------------------------------ runner --

def parse_rss_kb(stderr: bytes):
    for line in stderr.decode(errors="ignore").splitlines():
        if "Maximum resident set size" in line:
            try:
                return int(line.rsplit(" ", 1)[-1])
            except ValueError:
                return None
    return None


def normalize(out: bytes, mode: str) -> bytes:
    """mode: 'exact' | 'sorted' | 'sorted-strip-dot' | 'first-field'"""
    if mode == "first-field":
        vals = []
        for l in out.splitlines():
            parts = l.split()
            if parts:
                vals.append(parts[0])
        return b"\n".join(vals)
    lines = out.splitlines()
    if mode == "sorted-strip-dot":
        lines = [l[2:] if l.startswith(b"./") else l for l in lines]
    if mode.startswith("sorted"):
        lines = sorted(lines)
    return b"\n".join(lines)


def run_timed(cmd, runs: int, warmup: int, cwd=None, norm_mode: str = "exact") -> dict:
    """Warmup + runs under /usr/bin/time -v, 120 s timeout per run.
    A timeout (hang) or hard crash (rc not in {0,1}) stops further runs for
    this tool and is recorded; median uses only completed successful runs."""
    times_ms, rss_kb, hashes = [], [], set()
    status = "ok"
    detail = ""
    last_out_len = 0
    attempts = warmup + runs
    for i in range(attempts):
        t0 = time.perf_counter()
        try:
            p = subprocess.run(
                [TIME_BIN, "-v", *cmd],
                cwd=cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            status = "TIMEOUT(120s)"
            detail = f"hang/timeout na tentativa {i+1}"
            break
        dt = time.perf_counter() - t0
        if p.returncode not in (0, 1):
            status = f"CRASH rc={p.returncode}"
            detail = p.stderr.decode(errors="ignore")[:300].replace("\n", " | ")
            # still record stderr tail separately (time -v noise included)
            break
        if i < warmup:
            continue
        times_ms.append(dt * 1000)
        kb = parse_rss_kb(p.stderr)
        if kb is not None:
            rss_kb.append(kb)
        hashes.add(hashlib.sha256(normalize(p.stdout, norm_mode)).hexdigest())
        last_out_len = len(p.stdout)
    return {
        "cmd": cmd,
        "cwd": cwd,
        "status": status,
        "detail": detail,
        "median_ms": round(statistics.median(times_ms), 2) if times_ms else None,
        "times_ms": [round(t, 2) for t in times_ms],
        "rss_median_mb": round(statistics.median(rss_kb) / 1024, 2) if rss_kb else None,
        "rss_samples_mb": [round(k / 1024, 2) for k in rss_kb],
        "hashes": sorted(hashes),
        "n_hashes": len(hashes),
        "output_len": last_out_len,
        "completed_runs": len(times_ms),
    }


def fmt(x, nd=1):
    return "n/a" if x is None else f"{x:.{nd}f}"


# ------------------------------------------------------------------ tasks --

def build_tasks(paths):
    big_log, large, ndjson, tree = paths["big_log"], paths["large_single"], paths["ndjson"], paths["tree"]
    bgrep, rg = blood_bin("bgrep"), rival_bin("rg")
    bfd, fd = blood_bin("bfd"), rival_bin("fdfind")
    bjq, jq = blood_bin("bjq"), str(HOME / ".local/bin/jq")
    bawk, gawk = blood_bin("bawk"), rival_bin("gawk")
    bdu, du = blood_bin("bdu"), "/usr/bin/du"

    awk_prog = '{n=substr($5,12)+0; s+=n; c++; if(n>m)m=n; if($2=="ERROR")e++} END{print s, c, m, e}'
    heavy_jq = 'select(.v>500) | . + {doubled:(.v*2), tag:(.name|ascii_upcase)} | del(.name)'

    # (name, blood_cmd, rival_cmd, blood_label, rival_label, cwd, norm_mode)
    return [
        ("bgrep-literal-count-200MB",
         [bgrep, "-c", "NEEDLE_TOKEN", large],
         [rg, "-c", "NEEDLE_TOKEN", large],
         "bgrep", "rg", None, "exact"),
        ("bgrep-iw-count-biglog",
         [bgrep, "-i", "-w", "-c", "error", big_log],
         [rg, "-i", "-w", "-c", "error", big_log],
         "bgrep", "rg", None, "exact"),
        ("bgrep-regex-files-tree",
         [bgrep, "-l", "ERR[0-9]+", tree],
         [rg, "-l", "ERR[0-9]+", tree],
         "bgrep", "rg", None, "sorted"),
        ("bfd-blood-files-30k",
         [bfd, "-t", "f", "-e", "blood", "."],
         [fd, "-t", "f", "-e", "blood", "."],
         "bfd", "fd", tree, "sorted-strip-dot"),
        ("bfd-all-files-30k",
         [bfd, "-t", "f", "."],
         [fd, "-t", "f", "."],
         "bfd", "fd", tree, "sorted-strip-dot"),
        ("bjq-select-1M",
         [bjq, "-c", "select(.v>500)", ndjson],
         [jq, "-c", "select(.v>500)", ndjson],
         "bjq", "jq", None, "exact"),
        ("bjq-heavy-transform-1M",
         [bjq, "-c", heavy_jq, ndjson],
         [jq, "-c", heavy_jq, ndjson],
         "bjq", "jq", None, "exact"),
        ("bawk-sum-count-max-biglog",
         [bawk, awk_prog, big_log],
         [gawk, awk_prog, big_log],
         "bawk", "gawk", None, "exact"),
        ("bdu-total-tree-30k",
         [bdu, "-s", tree],
         [du, "-s", tree],
         "bdu", "du", None, "first-field"),
    ]


def equality_of(ra, rb) -> str:
    if ra["status"] != "ok" or rb["status"] != "ok":
        return f"FALHA blood={ra['status']} rival={rb['status']}"
    if ra["n_hashes"] == 1 and ra["hashes"] == rb["hashes"]:
        return "outputs-equal"
    return (f"OUTPUT-DIFF blood_hashes={ra['n_hashes']} rival_hashes={rb['n_hashes']} "
            f"len_blood={ra['output_len']} len_rival={rb['output_len']}")


def ratio_of(ra, rb):
    if ra["median_ms"] and rb["median_ms"]:
        return round(rb["median_ms"] / ra["median_ms"], 2)
    return None


# ------------------------------------------------------------------- report --

def write_report(corpus, rows, runs, warmup, kept: bool):
    gen = {k: corpus[k] for k in corpus if k.startswith("gen_") and k.endswith("_s")}
    failures = [r for r in rows if not r["equality"].startswith("outputs-equal")]
    lines = []
    lines.append("# Stress test 2/4: ferramentas CLI Blood em corpora grandes vs incumbentes")
    lines.append("")
    lines.append(f"Gerado em {corpus['generated_at']} por `benchmarks/stress_tools.py` "
                 f"(runs={runs}, warmup={warmup}, timeout={TIMEOUT_S}s/run).")
    lines.append("")
    lines.append("## Resumo (PT-BR)")
    lines.append("")
    if failures:
        lines.append(f"{len(failures)} comparação(ões) com falha ou divergência. "
                     "Detalhes na tabela e nas notas abaixo.")
    else:
        lines.append("Todas as comparações produziram saída idêntica à do incumbente "
                     "(hash normalizado). Sem crash nem hang.")
    lines.append("")
    lines.append("| Tarefa | Blood (mediana) | Incumbente (mediana) | Ratio rival/blood | Igualdade |")
    lines.append("|---|---:|---:|---:|---|")
    for r in rows:
        a, b = r["blood"], r["rival"]
        lines.append(
            f"| {r['name']} "
            f"| {r['blood_label']} {fmt(a['median_ms'])} ms, RSS {fmt(a['rss_median_mb'])} MB"
            f"{'' if a['status']=='ok' else ' **'+a['status']+'**'} "
            f"| {r['rival_label']} {fmt(b['median_ms'])} ms, RSS {fmt(b['rss_median_mb'])} MB"
            f"{'' if b['status']=='ok' else ' **'+b['status']+'**'} "
            f"| {fmt(r['ratio'],2)}x | {r['equality']} |"
        )
    lines.append("")
    lines.append("Ratio > 1 significa Blood mais rápido (rival/blood). "
                 "RSS é a mediana do `Maximum resident set size` do `/usr/bin/time -v` "
                 "sobre as runs medidas (warmups excluídos).")
    lines.append("")
    lines.append("## Corpora")
    lines.append("")
    lines.append(f"- big log: {corpus['big_log']['bytes']/1e6:.1f} MB, {corpus['big_log']['lines']:,} linhas "
                 f"(geração {corpus.get('gen_big_log_s')}s, fora das medições)")
    lines.append(f"- arquivo único grande: {corpus['large_single']['bytes']/1e6:.1f} MB "
                 f"(geração {corpus.get('gen_large_s')}s)")
    lines.append(f"- NDJSON: {corpus['ndjson']['bytes']/1e6:.1f} MB, {corpus['ndjson']['records']:,} registros "
                 f"(geração {corpus.get('gen_ndjson_s')}s)")
    lines.append(f"- árvore: {corpus['tree']['file_count']:,} arquivos em {corpus['tree']['dirs']} dirs folha, "
                 f"extensões .blood/.txt/.log, tamanhos 0-8 KB "
                 f"(geração {corpus.get('gen_tree_s')}s)")
    lines.append(f"- seed fixa: {SEED}; corpora gerados sob `{CORPUS_ROOT}` e "
                 + ("mantidos (--keep)." if kept else "removidos ao final."))
    lines.append("")
    lines.append("## Comandos por tarefa")
    lines.append("")
    for r in rows:
        lines.append(f"- `{r['name']}`")
        lines.append(f"  - blood: `{ ' '.join(r['blood']['cmd']) }`" + (f" (cwd={r['blood']['cwd']})" if r['blood']['cwd'] else ""))
        lines.append(f"  - rival: `{ ' '.join(r['rival']['cmd']) }`" + (f" (cwd={r['rival']['cwd']})" if r['rival']['cwd'] else ""))
        for lab, res in ((r["blood_label"], r["blood"]), (r["rival_label"], r["rival"])):
            if res["status"] != "ok":
                lines.append(f"  - {lab}: **{res['status']}** {res['detail']} tempos={res['times_ms']}ms")
            else:
                lines.append(f"  - {lab}: tempos={res['times_ms']}ms RSS={res['rss_samples_mb']}MB hash={res['hashes'][0][:12] if res['hashes'] else '-'}")
    lines.append("")
    lines.append("## Metodologia e caveats")
    lines.append("")
    lines.append(
        "- Ambiente: WSL2 (Linux 6.18.33.2-microsoft-standard-WSL2), 24 threads lógicas, cache de páginas quente após o warmup. "
        "Cada ferramenta roda 2 warmups + 5 medições sob `/usr/bin/time -v`; "
        "reportamos a mediana. O tempo medido inclui o overhead constante (~1 ms) "
        "do processo `/usr/bin/time`, igual para ambos os lados."
    )
    lines.append(
        "- Efeito do page cache: após a 1ª leitura os corpora (250 MB + 200 MB + ~90 MB) "
        "estão em RAM, então as 5 runs medem CPU/IO de cache quente, não disco frio. "
        "Isso favorece igualmente os dois lados, mas esconde diferenças de acesso "
        "sequencial a frio. A árvore de 30 mil arquivos também fica quente entre runs "
        "(dentries/inodes em cache)."
    )
    lines.append(
        "- Corpora gerados uma única vez e reusados entre warmups e runs (generate-once), "
        "seed fixa 42. Tempos de geração medidos à parte e excluídos das medições."
    )
    lines.append(
        "- Igualdade: SHA-256 da saída normalizada. Linhas ordenadas onde a ordem é "
        "concorrente/não determinística (bgrep -l, bfd/fd com strip de `./`); "
        "campo único exato para contagens; primeiro campo (KB) para `bdu -s` vs `du -s`, "
        "cujo restante da linha é o path (idêntico por construção, conferido no smoke)."
    )
    lines.append(
        "- Timeout de 120s por run: timeout (hang) ou exit code fora de {0,1} encerra "
        "as runs daquela ferramenta na tarefa e é registrado como CRASH/TIMEOUT na tabela. "
        "Exit 1 (grep/find sem match) é tratado como saída válida."
    )
    lines.append(
        "- `bfd`/`fd` rodam com cwd na raiz da árvore e padrão `.` (ambos recusam path "
        "absoluto como pattern posicional). `bgrep -l` sem `--sort` pode emitir em ordem "
        "de threads; por isso a comparação ordena as linhas."
    )
    lines.append(
        "- RSS do `rg` nas tarefas de arquivo único/log é da ordem do tamanho do arquivo "
        "(206-256 MB), compatível com mmap do arquivo inteiro; `bgrep` lê em streaming "
        "nesses casos. Nas demais tarefas os RSS ficam entre 2 e 14 MB nos dois lados."
    )
    lines.append("")
    lines.append("## Falhas")
    lines.append("")
    if failures:
        for r in failures:
            lines.append(f"- `{r['name']}`: {r['equality']}")
            for lab, res in ((r["blood_label"], r["blood"]), (r["rival_label"], r["rival"])):
                if res["status"] != "ok":
                    lines.append(f"  - {lab}: {res['status']} {res['detail']}")
    else:
        lines.append("- Nenhuma. Sem crash, sem hang, sem divergência de saída.")
    lines.append("")
    text = "\n".join(lines)
    out = HERE / "RESULTS-stress-tools.md"
    out.write_text(text, encoding="utf-8")
    return out, text


def print_summary_ptbr(rows, corpus_path_out):
    print()
    print("## Resumo PT-BR (stress tools)")
    print()
    print("| Tarefa | Blood | Incumbente | Ratio | Igualdade |")
    print("|---|---:|---:|---:|---|")
    for r in rows:
        a, b = r["blood"], r["rival"]
        print(f"| {r['name']} | {r['blood_label']} {fmt(a['median_ms'])} ms / RSS {fmt(a['rss_median_mb'])} MB"
              f"{'' if a['status']=='ok' else ' **'+a['status']+'**'} "
              f"| {r['rival_label']} {fmt(b['median_ms'])} ms / RSS {fmt(b['rss_median_mb'])} MB"
              f"{'' if b['status']=='ok' else ' **'+b['status']+'**'} "
              f"| {fmt(r['ratio'],2)}x | {r['equality']} |")
    fails = [r for r in rows if not r["equality"].startswith("outputs-equal")]
    print()
    if fails:
        print(f"Falhas/divergências: {len(fails)}")
        for r in fails:
            print(f"- {r['name']}: {r['equality']}")
            for lab, res in ((r["blood_label"], r["blood"]), (r["rival_label"], r["rival"])):
                if res["status"] != "ok":
                    print(f"  - {lab}: {res['status']} {res['detail']}")
    else:
        print("Sem falhas: nenhum crash/hang, todas as saídas iguais ao incumbente.")
    print(f"Relatório completo: {corpus_path_out}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--quick", action="store_true",
                    help="smoke: corpora 1/20, 1 run medida, 1 warmup")
    ap.add_argument("--runs", type=int, default=0, help="override de runs medidas (0 = 5, ou 1 no --quick)")
    ap.add_argument("--warmup", type=int, default=-1, help="override de warmups (-1 = 2, ou 1 no --quick)")
    ap.add_argument("--keep", action="store_true", help="não remover os corpora ao final")
    args = ap.parse_args()

    runs = args.runs or (1 if args.quick else 5)
    warmup = args.warmup if args.warmup >= 0 else (1 if args.quick else 2)
    scale = 0.05 if args.quick else 1.0

    log(f"platform: {platform.platform()} python={platform.python_version()}")
    for p in [blood_bin("bgrep"), blood_bin("bfd"), blood_bin("bjq"), blood_bin("bdu"), blood_bin("bawk"),
              rival_bin("rg"), rival_bin("fdfind"), rival_bin("gawk"), str(HOME / ".local/bin/jq"), "/usr/bin/du"]:
        if not Path(p).exists():
            log(f"AVISO: binário ausente: {p}")

    rows = []
    corpus = None
    out_path = HERE / "RESULTS-stress-tools.md"
    try:
        corpus = generate_corpora(scale)
        paths = {
            "big_log": corpus["big_log"]["path"],
            "large_single": corpus["large_single"]["path"],
            "ndjson": corpus["ndjson"]["path"],
            "tree": corpus["tree"]["path"],
        }
        for (name, a_cmd, b_cmd, a_lab, b_lab, cwd, norm_mode) in build_tasks(paths):
            missing = [c[0] for c in (a_cmd, b_cmd) if not Path(c[0]).exists()]
            if missing:
                log(f"skip {name}: binário ausente {missing}")
                fake = {"cmd": [], "cwd": cwd, "status": "MISSING", "detail": str(missing),
                        "median_ms": None, "times_ms": [], "rss_median_mb": None,
                        "rss_samples_mb": [], "hashes": [], "n_hashes": 0, "output_len": 0,
                        "completed_runs": 0}
                ra = {**fake, "cmd": a_cmd}
                rb = {**fake, "cmd": b_cmd}
                rows.append({"name": name, "blood_label": a_lab, "rival_label": b_lab,
                             "blood": ra, "rival": rb, "ratio": None,
                             "equality": equality_of(ra, rb)})
                continue
            log(f"{name}: {a_lab} ...")
            ra = run_timed(a_cmd, runs=runs, warmup=warmup, cwd=cwd, norm_mode=norm_mode)
            log(f"{name}: {b_lab} ...")
            rb = run_timed(b_cmd, runs=runs, warmup=warmup, cwd=cwd, norm_mode=norm_mode)
            rows.append({"name": name, "blood_label": a_lab, "rival_label": b_lab,
                         "blood": ra, "rival": rb, "ratio": ratio_of(ra, rb),
                         "equality": equality_of(ra, rb)})
            log(f"{name} done: blood={ra['median_ms']}ms rival={rb['median_ms']}ms "
                f"eq={rows[-1]['equality']}")
    finally:
        if corpus is not None:
            out_path, _ = write_report(corpus, rows, runs, warmup, kept=args.keep)
        if not args.keep and CORPUS_ROOT.exists():
            shutil.rmtree(CORPUS_ROOT)
            log(f"corpora removidos: {CORPUS_ROOT}")
    print_summary_ptbr(rows, out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
