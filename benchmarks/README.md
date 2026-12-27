# Benchmarks

How the numbers in `RESULTS-2026-12-26.md` (immutable pre-port baseline) were
measured, and how to reproduce or extend them. `tools_bench.py` is the
formalized version of the original ad-hoc script (`/tmp/bloodtest/bench.py`):
same tasks, same warm-up/median method, paths now come from config instead
of literals.

## How to run

```bash
cd dsh-blood
python3 benchmarks/tools_bench.py                     # full: 5-7 runs/task, 30 startup runs
python3 benchmarks/tools_bench.py --quick             # smoke: 3 runs/task, 10 startup runs
python3 benchmarks/tools_bench.py --quick --json     # + raw JSON under benchmarks/raw/ (gitignored)
python3 benchmarks/tools_bench.py --filter jq         # only rows matching a substring
python3 benchmarks/tools_bench.py --json benchmarks/raw/run-2026-12-26.json
```

stdout is paste-ready markdown tables. Progress and skips go to stderr.
Pipe stdout into a dated `RESULTS-<date>.md`; never edit an existing dated
record. Raw JSON (every sample time, RSS sample, output hash, resolved
config, machine string, corpus sizes) lands in `benchmarks/raw/`, which is
gitignored: keep only the markdown summary in git.

### Configuration

Precedence: CLI arg > `BENCH_*` env var > default. Defaults are the
2026-12-26 measurement box exactly:

| Setting | CLI | Env | Default |
|---|---|---|---|
| Blood tools dir (`bgrep bfd bjq bdu bawk2`) | `--blood-bin` | `BENCH_BLOOD_BIN` | `/tmp/bloodtest/bin` |
| Rivals dir (`rg fdfind gawk`) | `--rivals-bin` | `BENCH_RIVALS_BIN` | `/tmp/bloodtest/rivals/root/usr/bin` |
| jq binary | `--jq` | `BENCH_JQ` | `~/.local/bin/jq` |
| 98 MB log corpus | `--biglog` | `BENCH_BIGLOG` | `/tmp/bloodtest/big.log` |
| 27 MB NDJSON corpus | `--ndjson` | `BENCH_NDJSON` | `/tmp/bloodtest/data.ndjson` |
| Blood repo corpus | `--repo` | `BENCH_REPO` | `/tmp/bloodtest/blood-repo` |
| GNU time binary | `--time-bin` | `BENCH_TIME_BIN` | `/usr/bin/time` |
| dust binary (bdu incumbent) | `--dust` | `BENCH_DUST` | `$PATH` lookup, else GNU `du` fallback |

Useful run controls: `--runs N` (override measured runs per task),
`--warmup N`, `--startup-runs N`, `--startup-warmup N`.

The Blood tools are also installed at `~/.local/bin/{bgrep,bfd,bjq,bdu,bawk}`
(installed `bawk`, not `bawk2`); point `--blood-bin ~/.local/bin` there if
you want the installed copies. Note `bawk` vs `bawk2` naming: the harness
looks for `bawk2` first in task rows, `bawk` in startup.

A missing binary or corpus skips that row with a stderr warning and a
`skipped` entry in the JSON. It never aborts the run.

## What each row measures

Startup table: `--version` only, median after warm-up runs, no
`/usr/bin/time`. This is process creation plus entry-point dispatch. It
understates full load for both runtimes (no profile, no plugin graph, no
corpus). The size column is the on-disk binary size, not resident memory.

Task table: median wall time and median peak RSS. Every run (warm-up
included) executes under `/usr/bin/time -v`, so timing includes a constant
~1 ms harness overhead on both sides of every row; ratios are unaffected
in practice, absolute ms are not pure tool time. Times are wall clock via
`perf_counter`, not CPU time.

| Row | Blood command | Incumbent | What it stresses |
|---|---|---|---|
| `grep-literal-repo` | `bgrep -c std.Unsafe <repo>` | `rg -c std.Unsafe <repo>` | Literal substring count over a ~301 MB tree, many files |
| `grep-i-word-repo` | `bgrep -i -w -c retry <repo>` | `rg -i -w -c retry <repo>` | Case-insensitive whole-word matching over the same tree |
| `grep-count-log` | `bgrep -c ERROR <big.log>` | `rg -c ERROR <big.log>` | Single large file (98 MB); mmap vs streaming shows up here in RSS |
| `find-blood-files` | `bfd -e blood .` (cwd=repo) | `fdfind -t f -e blood .` (cwd=repo) | Directory walk + extension filter |
| `jq-filter` | `bjq -c 'select(.v>500)' <data.ndjson>` | `jq -c 'select(.v>500)' <data.ndjson>` | Parse/filter/re-emit 300k JSON records (27 MB) |
| `du-repo` | `bdu -d 0 <repo>` | `dust <repo>` if found, else `du -sh <repo>` | Tree size aggregation. Output equality NOT checked: formats differ by design |
| `awk-sum-log` | `bawk2 '{s+=$3} END{print s}' <big.log>` | `gawk '{s+=$3} END{print s}' <big.log>` | Field split + numeric accumulation over 98 MB of text |

Equality: for every row except `du-repo`, stdout is normalized (leading
`./` stripped, lines sorted; this absorbs `bfd`/`fd` prefix and ordering
differences) and SHA-256 hashed on each measured run. A row reports
`outputs-equal` only if each tool produced exactly one hash across runs
and the hashes match. Anything else prints `OUTPUT-DIFF` with both hash
counts and output lengths, so a mismatch is visible in the table instead
of hiding in a log. Exit code 1 from a tool counts as valid (grep-style
"no match"); any other non-zero marks the run not-ok in JSON.

RSS is `Maximum resident set size` from GNU time, median in MB. It is
peak RSS of the measured process (plus GNU time itself is not counted,
only reported by it). For `rg` on the single-file row this includes the
mmap window over the 98 MB log, which the kernel can reclaim under
pressure; bgrep streams, so its RSS stays flat. Compare RSS trends, not
single-row absolutes.

## Caveats

- WSL2 only. Numbers from the 2026-12-26 baseline are WSL2 on the
  maintainer workstation (kernel `6.18.33.2-microsoft-standard-WSL2`).
  They do not transfer to bare metal or macOS (no GNU `time -v` there;
  use `--time-bin` or accept `n/a` RSS). Re-run on target hardware
  before any public claim.
- Warm cache. All corpora are warm in page cache after warm-up runs.
  Nothing here measures cold-start I/O, and WSL2's virtualized filesystem
  path (`/tmp`, `~`) behaves differently from a native disk.
- `du` vs `dust`. bdu's stated baseline is dust. Where dust is absent the
  harness falls back to GNU `du -sh`, which is a weak baseline: the
  2026-12-26 `du-repo` ratio (2.95x) is indicative only, not a dust claim.
  On the baseline box dust was not installed, so treat that row as such.
  Install dust and re-run `--filter du` to get the real comparison.
- Medians hide variance. JSON keeps every sample; check spread before
  quoting a ratio under ~1.1x as a win. Ratios near 1.0x are a wash.
- Tool builds move. Baseline: Blood tools from `anomalyco/blood@dev`
  commit `d6fefb6`, Blood 0.0.24, Clang 18. Rebuilds change numbers;
  record commit/toolchain next to any new dated results file.

## TODO: engine-level benchmarks (not implemented)

Phase 1 binary (`dsh-blood`) does not exist yet, so these are planned
commands only. The question they answer is different from the tool rows:
not "is one native CLI faster than another" (2026-12-26 answer: native vs
native startup is a wash, 1-2 ms) but "what does the lighter engine save
end to end": startup with full profile load, idle memory, and memory
under parallel subagent load, `dsh` (Node host) vs `dsh-blood`.

Planned commands, exact form to implement later as
`benchmarks/engine_bench.py` reusing this harness's timing/RSS/JSON plumbing:

```bash
# 1. Startup with full profile load (not --version): time to first useful output.
#    Boot the same profile headless on a trivial prompt, median of N, discard warmup.
/usr/bin/time -v dsh        --profile web headless "reply with: ok"   # Node host today
/usr/bin/time -v dsh-blood --profile web headless "reply with: ok"   # phase 1 binary, once it exists

# 2. Idle RSS: boot, wait for quiescence (no turn running), sample peak + resident set.
#    Report Maximum resident set size from time -v, plus a post-boot /proc/<pid>/status VmRSS sample.
/usr/bin/time -v dsh        --profile web            # then sample while idle; kill after sample
/usr/bin/time -v dsh-blood --profile web            # same drill

# 3. Parallel subagent memory: 20 concurrent subagents on the same trivial task,
#    measure wall time to all-complete and summed peak RSS across the tree.
#    Planned shape: launch 20 headless workers in parallel, wait, sum time -v RSS per worker.
/usr/bin/time -v bash -c 'seq 1 20 | xargs -P20 -I{} dsh        --profile web headless "reply with: ok"'
/usr/bin/time -v bash -c 'seq 1 20 | xargs -P20 -I{} dsh-blood --profile web headless "reply with: ok"'
```

Acceptance for that future bench: same machine, same profile, same prompt,
warm cache stated explicitly, medians with all samples in JSON under
`benchmarks/raw/`, results in a new dated `RESULTS-<date>.md`. Until the
phase 1 binary exists, nothing in this section produces numbers.
