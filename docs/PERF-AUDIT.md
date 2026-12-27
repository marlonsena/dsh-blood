# Performance audit (other hot paths) — dsh-blood @ 806d87f

Date: 2026-12-27. Scope: read-only audit plus this report. No code changed.
Out of scope on purpose: the session-reread fix owned by the parallel agent
(session writer append path, `src/agent/agent.blood:3335` area). Where a
finding overlaps that work it is marked "coordinate with the session fixer"
instead of duplicated.

State check at audit time (2026-12-27 ~05:35 -03:00): `git status` showed only
the parallel fixer's in-flight changes (`M src/session/session.blood`,
`?? src/session/zzprof.blood`). `src/gateway/gateway.blood` was untouched, so
at audit time the gateway follow path had **not** been included in that fix.
Re-check `git diff --stat` before starting item 1 below.

## Resumo PT-BR (top 5)

1. O follow do gateway é o pior custo por segundo: a cada 20 ms ele relê e
   decodifica o arquivo de sessão inteiro e faz parse JSON de todas as linhas,
   mesmo sem evento novo. Num arquivo real de 1,86 MB comprimidos (5,6 MB
   abertos), só o decode Blood já custa ~20 ms por volta. Ou seja, com um
   follow aberto o loop satura perto de 1 core só para não dizer nada.
2. O spawn ACP de ~13 ms é real e quiescente, mas não é o binário: é o poll de
   10 ms da line queue, que vira piso de latência do handshake e do EOF. O
   `--version` mede 1,6 ms em máquina quieta. O número de 13 ms da regressão
   era spawn ACP, não exec puro.
3. Idle ACP custa pouco por processo (0,17 CPU-s em 30 s, 5 processos), mas
   escala linear: 500 processos parados viram ~2,8 cores queimados em poll de
   10 ms. Backoff exponencial quando idle resolve sem tocar no caminho de turno.
4. `session_search` e o `scan_sessions` do gateway leem e dobram (fold) todas
   as sessões a cada chamada, com cópia em maiúsculas por entrada na busca.
   Em raiz com 200 sessões o custo é centenas de ms por chamada, e no gateway
   isso roda por RPC, não só por ferramenta explícita.
5. Catálogo é o menor problema: parse completo custa ~56 µs medido em Blood
   nativo, uma vez por turno. Vale trocar por match gerado ou scan sem montar
   o Vec, mas diferente do follow, não dói em tempo real.

## Method and caveats

Measured (this machine, WSL2, 24 cores, load average 0.2 to 1.0 during the
runs; a parallel agent's `blood test` overlapped only the first spawn batch):

- Spawn medians via Python `subprocess` + `perf_counter_ns`, n=30 for
  `--version`, n=15 for ACP spawn.
- Idle CPU: 5 real `app acp` processes after a real `initialize`, utime+stime
  from `/proc/<pid>/stat` over a 30 s window, RSS from `/proc/<pid>/status`.
- Catalog parse: standalone Blood program in `/tmp/perf-blood` copying the
  current `src/ai/catalog.blood` verbatim, release build, loops of 1000.
- Session decode: standalone Blood program in `/tmp/perf-read` replicating
  the exact zstd branch of `session.read_lines` (`src/session/session.blood:648`),
  against the real stress artifact
  `/tmp/dsh-blood-stress-session/.../session.v4.jsonl.zstd`
  (1,856,104 bytes compressed, 5,596,003 bytes plain, 2002 lines, 10 reps).

Python proxies (labeled as such, never presented as Blood numbers):
`zstandard` streaming decode of all concatenated frames, plus `json.loads`
per line, used to size the components Blood adds on top (JSON seq parse in
the gateway tail, fold JSON in search). The synthetic 2x file used for the
"11 MB" row is repetitive, so its decode-only time is a floor, not a forecast.

Not measured end to end: `session_search` through a mock provider turn (needs
a tool-call turn), and gateway follow CPU with a live WebSocket client (the
per-poll components are measured separately instead).

## Hot spots

Cost class key: per-poll = repeats at a fixed timer rate while idle/open;
per-turn = once per prompt turn; per-step = per provider step inside a turn;
per-call = per tool/RPC invocation; per-spawn = process creation.

| # | Hot spot | Evidence (measured or code ref) | Cost class | Fix sketch | Priority |
|---|---|---|---|---|---|
| 1 | Gateway `session/follow` tail re-reads the whole session file every poll and JSON-parses every line, including seqs already sent | `gateway.tail_streams` at `src/gateway/gateway.blood:1465` calls `read_session_lines` (1474) then parses each line for `seq` from line 1 every time; the mux loop calls it unconditionally every iteration and sleeps 20 ms at `gateway.blood:1693`, i.e. 50 polls/s per open socket. Measured Blood decode of the real 1.86 MB compressed / 5.6 MB plain artifact: ~20 ms per `read_lines` (read+decode 10 ms, byte-copy loop 9 ms, split 1 to 5 ms). Python proxy for decode+split+JSON-seq over the same file: 60 ms median; x2 plain (11.2 MB): 108 ms, already above the 20 ms interval. Cost grows linearly with file size while delivering zero new events | per-poll, O(file) per poll | Byte-offset incremental tail: stat size first and skip the read when unchanged; decode only new zstd frames from the last good offset (frames are concatenated appends, so frame boundaries are the resume points; hold a torn tail frame undecodable until it completes); track position by offset, not by re-parsing seq from line 1. Gate with mtime+size so an idle follow costs one stat per poll | P0 |
| 2 | `session.read_lines` zstd branch copies the decoded buffer one byte at a time | `src/session/session.blood:653` loops `bytes.push_byte(plain.get_cloned(i))` over every decoded byte. Measured in the `/tmp/perf-read` replica: 9 ms of the ~20 ms total (about 45%) for 5.6 MB plain. Every caller in the tree pays this (see site table below) | per-read, O(bytes) with a large constant | Bulk conversion from `Vec<u8>` to `Bytes`/str in stdlib (validate/own in one pass) instead of the per-byte push loop. Single-point fix inside `read_lines`, benefits all callers | P1 (coordinate with the session fixer, same function) |
| 3 | Gateway `scan_sessions` full-reads and folds every session, then folds again for the title; `find_session` rescans everything per RPC | `gateway.scan_sessions` at `src/gateway/gateway.blood:742` reads all lines per session, folds at 783, then `session.title_from_lines` at `src/session/title.blood:148` folds the same lines again. `find_session` (808) rescans all sessions and is called per RPC at 988, 1012, 1059, 1404. Comment in code admits "full reads per session" (741). Cost: O(sessions x size) per gateway RPC, paid before the actual request work | per-call (gateway RPC), O(root) | One pass: reuse the fold for title/blank/last_seq. Cache `SessionInfo` keyed by (path, size, mtime) in the gateway server; locate by directory segment first (session id is the dir name) before any scan; only stat, do not decode, for list summaries beyond header + last line | P1 |
| 4 | ACP spawn + initialize latency ~13 ms quiescent, versus 1.6 ms for `--version` | Measured n=15: ACP spawn+initialize median 12.98 ms; ACP with stdin at EOF (exit path) median 13.07 ms; `doctor` (settings + credential resolution) median 1.85 ms; `--version` median 1.60 ms in the first quiescent batch (load 0.22), 2.2 to 2.5 ms in later batches under parallel-agent load. Mechanism in code: the main loop polls the reader line queue and sleeps 10 ms between polls (`src/app/acp.blood:1370`), so the first line dispatch and EOF detection each wait up to one slice. Reader thread spawn and queue-dir creation add the rest. Conclusion: the regression run's "spawn ~13 ms vs ~2 ms" is real for ACP mode, but it is poll granularity, not binary size or settings load | per-spawn | Short first-poll slice (1 to 2 ms) with backoff to 10 ms while waiting, or a wakeup pipe/condvar from the reader thread. Keep 10 ms only inside permission consults where deadline checks need it (`src/agent/agent.blood:1575`) | P1 for spawn-heavy use (density), P3 steady-state |
| 5 | Idle ACP processes burn CPU in a 10 ms line-queue poll | Measured: 5 idle `acp` processes (post-initialize, 2 threads each) used 0.16 to 0.18 CPU-s each over 30 s (0.87 CPU-s total across 5), RSS 3.52 to 3.65 MB each. Cause: `agent.lineq_poll` (`src/agent/agent.blood:869`) does up to 2 `exists()` syscalls per poll, called every 10 ms from the ACP loop (`src/app/acp.blood:1341` + sleep at 1370). Extrapolation: 500 idle processes at this rate is about 2.8 cores. The prior density run's idle N=50 figure (1.3 CPU-s) is consistent with this rate over its shorter window | per-poll while idle, O(processes) | Exponential backoff while idle and between prompts (10 ms to 250 ms cap); reset to 10 ms on first line activity and during an active turn/consult. No protocol change, cancel latency during a turn is unaffected | P2 |
| 6 | `session_search` reads, folds and upper-cases every session on every call | `session_query.search_at` at `src/tools/session_query.blood:259`: collect up to 500 recent files (268), then per file `read_lines` (282) + `fold_lines` (291, full JSON parse of every event via the projection fold) + `ascii_upper_str(haystack(e))` per entry (299, allocates an upper-cased copy of the entry text per entry) + title derivation. Early exit only triggers when the hit cap is reached (296). Lower-bound proxy: 200 decodes of a small real session file in Python took 15 ms decode-only; the fold JSON parse of one 5.6 MB / 2002-line session took 51 ms in Python. End-to-end Blood search over a 200-session root is estimated at hundreds of ms (not measured, needs a mock tool turn); label: estimate, components measured | per-call (explicit tool), O(sessions x size) | Search raw lines first (substring on the decoded line, case-insensitive without allocating a full upper copy per entry); run the fold only on files with a raw hit, or only on hit entries. Longer term: append-time sidecar index (title, seq range, byte offsets) written by the session writer. Also `recent_files` stats every file (110) and selects by repeated max O(cap x n); fine at 500 cap, not the bottleneck | P1 when search latency matters, else P2 |
| 7 | ACP per-prompt double full read: line count, then replay (adjacent to the parallel fixer's scope) | `acp.existing_line_count` (`src/app/acp.blood:458`) does a full `read_lines` just to return `lines.len()`, called before each prompt at 734; `acp.updates_from_log` (503) then reads the whole file again to replay the new prompt's events. `session/list` titles do a third pattern: full read + fold per session at 478/900. Each read pays the item-2 byte loop plus full zstd decode | per-prompt / per-list (coordinate with session fixer) | Return the line count from the writer open path (append already resumes seq; `Writer.seq` is in memory) instead of counting lines by reading. Replay can start from the byte offset captured at prompt start. Listed here for completeness; implementation belongs with the session-reread fix to avoid two owners on `read_lines` | P1 (coordinate) |
| 8 | Per-step token-budget guard deep-clones the whole message list and re-estimates from scratch | `context.apply_token_budget` (`src/context/context.blood:94`) clones all messages (95), then each truncating iteration re-clones and re-estimates the entire list (102) and rebuilds the whole Vec to replace one entry (splice by reconstruction, noted in code). Called on every provider step at `src/agent/agent.blood:3499` and 3538. Estimate itself is cheap (`len/4`, context.blood:30); the clones are the cost. A long tool turn pays O(steps x history bytes) in copies, and an over-budget turn pays it per truncation iteration | per-step, growing with history (quadratic over a long turn) | Maintain a running token estimate in the loop (add the new message's estimate on append, subtract on truncation) and only rebuild/truncate when over budget; replace-by-index when the Vec API allows, or keep the reconstruction but only on the truncate path. No behavior change to the budget rule itself | P2 |
| 9 | Catalog re-parses the full TABLE on every `flavor_for_model` call | `catalog.all()` (`src/ai/catalog.blood:54`) splits the whole TABLE string (281 rows, 11,600 decoded bytes) and builds 281 `Entry` structs with 4 cloned fields each, per call. `flavor_for_model` (85) calls `all()` once, then clones the entries Vec up to 3 times on miss paths (90, 99, 104). Measured in a standalone Blood replica (`/tmp/perf-blood`, release): `all()` x1000 = 56 ms (56 µs/call); exact hit x1000 = 62 ms; qualified miss path x1000 = 70 ms. Call frequency: once per `run_once_impl` via `provider.cfg_for` (`src/ai/provider.blood:162`, call site `src/agent/agent.blood:3418`), i.e. once per prompt turn plus once per in-process subagent child turn. At ~0.06 ms/turn this is negligible against provider latency; it matters only multiplied by many subagent/workflow spawns, and as allocation churn | per-turn (once per run_once), O(281) allocations x3 on miss | Options compatible with Blood as written: (a) resolve flavor once at server/job construction and thread the resulting `ProviderCfg` through `RunCtx` (cfg is already built once per run; the table is immutable for the process; no lazy static needed); (b) generate ordered match arms / if-chain in `benchmarks/gen_catalog.py` (the generator already owns row order, precedence semantics preserved by arm order, zero runtime parse); (c) scan TABLE by offsets comparing the model field in place without building `Entry` Vecs, returning only the flavor slice. (b) is the smallest change with zero per-call allocation; (a) also removes the per-child re-resolution | P3 perf, P2 cleanliness |
| 10 | System context rebuilt from disk on every turn | `build_system_context` (`src/context/context.blood:357`) per `run_once` (`src/agent/agent.blood:3310`): walks the cwd dir chain reading instruction files (each up to the 8 MB cap at context.blood:15) and `skills.discover_from` scans skill dirs under cwd and home. In a long-lived ACP/gateway server this repeats identical work per prompt and per subagent child | per-turn | Cache the built system text in the ACP `Server` / gateway job keyed by (cwd, home); invalidate on mtime change of the instruction files if freshness is required, or accept process-lifetime caching with a note. Skills list rarely changes mid-process | P3 |
| 11 | `session_export` fallback locate reads every session file, then re-reads the target | `session_query.locate` (`src/tools/session_query.blood:408`): directory-segment hit is cheap, but on miss it `read_lines` every file (421) to parse headers, then `export_at` reads the found file again (458) | per-call, only on the miss path | Single read: return the lines (or the parsed header id) from `locate`, or index by scanning only header frames. Miss path only, so impact is bounded | P3 |
| 12 | Gateway WS loop also lists the approvals mailbox dir every 20 ms when a `$$events` stream is open | `emit_pending_waterfalls` (`src/gateway/gateway.blood:1516`) lists `<root>/.approvals` on every loop iteration (called at 1688, same 20 ms cadence as item 1), plus an `exists()` per request and a linear `sent` scan per entry (O(pending^2) in the number of pending requests, tiny in practice). Cheap when the dir is empty; it shares the loop with item 1, so fixing the loop cadence fixes this too | per-poll (only with `$$events` open) | Stat-gate the directory (mtime/size) or fold into the same backoff as the tail fix; keep the per-request handling unchanged | P3 |
| 13 | Binary growth 775 KB to 2.81 MB is code, not data; spawn cost is not explained by size | `size` on `app` (2,812,160 bytes, stripped): `.text` 2,489,088 bytes (0x262200), `.rodata` 115,572, `.blood_loc` 100,672, `.blood_blame` 78,712. Source at HEAD: 39 files, 38,556 lines, 1,801,855 bytes; at the Phase 1+2 commit (`676167b`, the 775 KB baseline per benchmarks/RESULTS-engine-2026-12-26.md): 12 files, ~134 KB source. Catalog TABLE is 11.6 KB decoded (0.4% of the binary), so it is not a size driver. Top source contributors at HEAD: `src/agent/agent.blood` 5,697 lines / 319,710 bytes, `src/app/acp.blood` 1,991 / 100,618, `src/gateway/gateway.blood` 2,018 / 85,386, `src/settings/settings.blood` 1,663 / 80,786, `src/tools/lsp.blood` 1,778 / 79,041. Note large inline `test` blocks live in the same files; whether release builds compile test bodies into `.text` was not verified (hypothesis only). Counter-evidence on size-vs-spawn: `bgrep` binary is 3.8 MB yet `--version` medians 2.3 ms; official `dsh --version` medians 193 ms (n=15, Node runtime). RSS growth 2.48 to 3.71 MB/proc is consistent with the larger text footprint being paged in, not a leak (soak slope 0.0 MB/min in the regression run) | per-spawn (page-in), one-time | No action recommended on size alone; it does not explain the ACP 13 ms (item 4 does). If size ever matters for distribution, check whether test blocks are stripped in release and whether `.blood_loc`/`.blood_blame` can be excluded from release builds | P3 (informational) |

## `read_lines` call-site classification (all sites in `src/`)

Definition is `session.read_lines` at `src/session/session.blood:648`.
Gateway reaches it through the wrapper `gateway.read_session_lines`
(`src/gateway/gateway.blood:707`), which swallows errors to an empty Vec.

| Site | Caller context | Classification | Notes |
|---|---|---|---|
| `src/agent/agent.blood:3335` | `run_once_impl`, append turns: fold prior log to re-derive plan/goal state | per-turn (append prompts only) | Parallel fixer's scope; excluded from recommendations here |
| `src/app/acp.blood:460` (`existing_line_count`, called at 734) | Full read solely to count lines before a prompt appends | per-prompt | See item 7; count should come from the writer |
| `src/app/acp.blood:478` (`session_title`, called at 900) | Full read + fold per listed session for the heuristic title | per-list-call, per-session | List cost grows with root size and session sizes |
| `src/app/acp.blood:503` (`updates_from_log`) | Full read after each prompt to replay committed events from `from_line` | per-prompt (append sessions) | Reads lines before `from_line` too, then skips them; offset-based replay avoids re-decode of prior turns |
| `src/app/acp.blood:1892`, `src/app/acp.blood:1946` | Test blocks only | test-only | No production cost |
| `src/tools/session_query.blood:282` (`search_at`) | Read per candidate session file during search | per-call, per-session (up to 500) | Item 6; folds right after reading |
| `src/tools/session_query.blood:421` (`locate` fallback) | Read per file until the session id matches a header | per-call, miss path only | Item 11 |
| `src/tools/session_query.blood:458` (`export_at`) | Read the one target session to render transcript/jsonl | per-call, single file | Necessary read; only waste is the double read after a fallback locate |
| `src/gateway/gateway.blood:710` via wrapper (707) | All gateway reads below | (wrapper) | Error-swallowing variant; same decode cost |
| `src/gateway/gateway.blood:762` (`scan_sessions`) | Read + fold + title-fold per session in the root | per-RPC-that-scans, O(root) | Item 3 |
| `src/gateway/gateway.blood:997` (session/get-like handler) | Read target file to build records page | per-call, single file | Acceptable; preceded by a full scan via `find_session` |
| `src/gateway/gateway.blood:1016` (session/prompt admission) | Read + fold target file to count prior user turns (`turn_no`) | per-prompt-RPC, single file | Could reuse `SessionInfo.last_seq`/user count from a cached scan |
| `src/gateway/gateway.blood:1411` (`session/follow` open) | Read target file for the initial snapshot | per-follow-open, single file | Necessary once; the problem is the repeated tail reads |
| `src/gateway/gateway.blood:1474` (`tail_streams`) | Read whole file on every 20 ms loop iteration while a follow stream is open | **per-poll, O(file) every 20 ms** | Item 1, the only per-poll reader in the tree |
| `src/session/session.blood:703, 738, 817, 827, 859, 894` | Test blocks only | test-only | No production cost |

No other `read_lines` sites exist in `src/` at 806d87f. Equivalent
whole-file work hides in two helpers worth knowing: `session.fold_lines`
(`src/session/projection.blood:351`, JSON-parses every line; called after
reads in gateway scan/prompt, session search/export rendering, and title
derivation) and `session.title_from_lines` (`src/session/title.blood:148`,
which folds again instead of taking a fold result).

## Suggested order of work

1. Item 1 (gateway follow incremental tail), after confirming the parallel
   session fix did not already land it. Largest CPU win per line changed,
   and it also fixes item 12's cadence problem.
2. Item 2 (bulk byte conversion in `read_lines`), coordinated with the
   session fixer since it is the same function. Multiplies the benefit of
   every remaining whole-file read.
3. Item 3 (gateway scan cache + single fold), then item 7 (writer-reported
   line counts / offset replay) with the session fixer.
4. Item 4+5 together (ACP poll backoff with a short first slice): fixes both
   spawn latency and idle CPU with one mechanism.
5. Item 6 (search raw-line prefilter), item 8 (running token estimate),
   item 9 (catalog match arms or cfg threading) as time allows; none are
   user-visible regressions today.

## Raw numbers collected in this audit

- `--version` spawn, dsh-blood `app` (n=30): median 1.60 ms, min 1.34, p90
  2.49 (first batch, load 0.22). Later batches under parallel load: 2.20 and
  2.48 ms median. `out/dsh-blood` (2,817,664 bytes): median 1.57 ms.
- `--version` spawn, bgrep (3.8 MB binary): median 2.30 ms (n=30).
- `--version` spawn, official dsh (Node): median 192.9 ms (n=15).
- ACP spawn+initialize: median 12.98 ms, min 12.35, max 13.99 (n=15).
  ACP stdin-EOF exit: median 13.07 ms (n=15). `doctor`: median 1.85 ms (n=20).
  Same ACP numbers with `DSH_BLOOD_SESSION_ROOT=/tmp/perf-acp-root`:
  12.55 ms median, so queue-dir location is not the cause.
- Idle ACP (5 procs, post-initialize): 0.16 to 0.18 CPU-s each over 30 s,
  2 threads each, RSS 3.52 to 3.65 MB each, all exit 0 on stdin close.
- Catalog (Blood replica, release): `all()` 56 ms per 1000 calls; exact-hit
  `flavor_for_model` 62 ms per 1000; qualified (`provider/model`) 70 ms per
  1000; miss 62 ms per 1000. TABLE: 281 rows, 11,600 decoded bytes
  (openai 132, responses 92, anthropic 53, deepseek 4).
- `read_lines` zstd branch replica (Blood, release, real 1,856,104-byte
  artifact, 10 reps): read+decode 10 to 14 ms, per-byte copy 9 to 12 ms,
  to_str+lines 1 to 5 ms; plain size 5,596,003 bytes, 2002 lines.
- Python proxy decode (zstandard, all frames): 14.6 ms median for the same
  artifact; decode+utf8+splitlines 23.9 ms; JSON parse of its 2002 lines
  51.0 ms median; full tail-poll proxy 60.4 ms; 200 small-session decodes
  15.2 ms.
- Source/binary sizes: HEAD src 39 files / 38,556 lines / 1,801,855 bytes;
  commit `676167b` src 12 files / ~134,016 bytes. Binary sections via `size`
  and `readelf -W -S`: text 2,803,223 (size) / `.text` section 2,489,088,
  `.rodata` 115,572, `.blood_loc` 100,672, `.blood_blame` 78,712.
  `app` = 2,812,160 bytes (sha256 a274c45b...), `out/dsh-blood` = 2,817,664
  bytes; both are the 2.7 to 2.8 MB binaries from the regression run.
- Regression-run context (from benchmarks/RESULTS-exercise-regression.md, not
  re-measured here): per-process RSS 2.48 to 3.71 MB (+50%), idle RSS 3.6 MB,
  soak slope 0.0 MB/min (no leak), binary 775 KB (Phase 1) to 2,815,616 at
  `b9598de`.
