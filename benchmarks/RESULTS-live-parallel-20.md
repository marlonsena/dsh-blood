# Live parallel N=20: PSS after tool calls, back to idle?

Script: `benchmarks/exercise_live_parallel20.py`. Date: 2026-12-28 20:55 -03. Codeword seeded in notes.txt: `PELICAN-7391` (assert target, not a secret). Question: does PSS drop back after all 20 agents made tool calls and went idle?

## Method

- Binary: `/home/marlon/dsh-blood/out/dsh-blood` (4360584 bytes, mtime 2026-12-28 20:52 -03; rebuilt this run via `blood build . --release -o out/dsh-blood` with BLOOD_CC=/tmp/clang18/root/usr/lib/llvm-18/bin/clang (clang-18.1.3 extracted from apt .debs under /tmp/clang18; the /tmp/bloodtest/clang path from the task env no longer exists)).
- N=20 concurrent ACP clients (threads driving `dsh-blood acp` stdio NDJSON, auto allow-once on session/request_permission), workspace `/tmp/exercise-live20/ws` fresh: real AGENTS.md copied from ~/.dsh/AGENTS.md (7907 bytes), notes.txt with codeword, code.blood sample, real skill `business-research` symlinked from `/home/marlon/marlon-brain/skills/business-research` (2689 bytes).
- Provider: live OpenCode Go (responses flavor, muse-ember-1.1 via https://opencode.ai/inference/openai/v1). Key loaded in-memory only from ~/.dsh/.credentials.yaml (never printed; asserted absent from outputs).
- Prompts per client (4 turns, all real tool calls): P1 bash `printf 'marker-<i>' && pwd`; P2 read notes.txt (codeword); P5 write out-<i>.txt with `hello-<i>`; P6 read out-<i>.txt back.
- Memory: VmRSS (/proc/<pid>/status) + PSS (/proc/<pid>/smaps_rollup) summed over each client process tree. Pristine = barrier snapshot after all session/new, before any prompt. Loaded = max-PSS sample from 1 s poll while prompts in flight. Idle-after = snapshots at +5/+15/+30 s after the last client finished, all 20 still alive at a gate.

## Phases (per-proc PSS and VmRSS, MB)

| Phase | N alive | PSS sum | PSS mean | PSS min | PSS max | VmRSS sum | VmRSS mean | VmRSS min | VmRSS max |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| pristine idle (pre-prompt) | 20 | 7.2 | 0.36 | 0.3 | 0.4 | 80.6 | 4.03 | 3.9 | 4.1 |
| loaded (max sample, mid-prompt) | 20 | 105.3 | 5.26 | 4.2 | 5.6 | 406.6 | 20.33 | 17.8 | 20.7 |
| idle_after +5s | 20 | 46.1 | 2.31 | 2.2 | 2.5 | 143.8 | 7.19 | 7.1 | 7.4 |
| idle_after +15s | 20 | 46.1 | 2.31 | 2.2 | 2.5 | 143.8 | 7.19 | 7.1 | 7.4 |
| idle_after +30s | 20 | 46.1 | 2.31 | 2.2 | 2.5 | 143.8 | 7.19 | 7.1 | 7.4 |

Loaded samples collected: 20 (1 s poll). Wall: 56.6 s.

## Comparison with N=5 (RESULTS-exercise-live-parallel.md)

- N=5: loaded 6.5 MB PSS/proc (sum 32.6, max sample), idle_after 2.5 MB/proc (sum 12.3).
- N=20 pristine: 0.36 MB PSS/proc (sum 7.2 MB); loaded: 5.26 MB PSS/proc (sum 105.3 MB); idle+30s: 2.31 MB PSS/proc (sum 46.1 MB).
- Loaded -> idle+30s retention: 44% of loaded PSS per proc; idle+30s vs pristine: x6.4 pristine PSS/proc.

## Verdict

Yes, PSS drops back most of the way: from 5.26 MB/proc loaded to 2.31 MB/proc at +30s idle, but it does not return to the 0.36 MB/proc pristine level; about 2.0 MB/proc (38.9 MB summed over 20) stays retained. Size the server on idle+30s per-proc PSS, not pristine.

## Per-prompt assertions

| Client | Prompt | Pass | Time (s) | StopReason | Evidence (sanitized snippet) |
|---:|---|:-:|---:|---|---|
| 0 | P1 | PASS | 14.58 | end_turn | Running it now. marker-0 /tmp/exercise-live20/ws marker-0 /tmp/exercise-live20/ws |
| 0 | P2 | PASS | 1.92 | end_turn | ercise_live_parallel20.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 0 | P5 | PASS | 2.54 | end_turn | file content: 'hello-0' |
| 0 | P6 | PASS | 2.46 | end_turn | Lendo o arquivo agora. 1: hello-0 (End of file - total 1 lines) hello-0 |
| 1 | P1 | PASS | 16.64 | end_turn | : field 'description' must be non-empty marker-1 /tmp/exercise-live20/ws marker-1 /tmp/exercise-live20/ws |
| 1 | P2 | PASS | 2.4 | end_turn | ercise_live_parallel20.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 1 | P5 | PASS | 2.16 | end_turn | file content: 'hello-1' |
| 1 | P6 | PASS | 2.18 | end_turn | Reading out-1.txt now. 1: hello-1 (End of file - total 1 lines) hello-1 |
| 2 | P1 | PASS | 15.73 | end_turn | Running that command now. marker-2 /tmp/exercise-live20/ws marker-2 /tmp/exercise-live20/ws |
| 2 | P2 | PASS | 2.14 | end_turn | ercise_live_parallel20.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 2 | P5 | PASS | 2.24 | end_turn | file content: 'hello-2' |
| 2 | P6 | PASS | 2.72 | end_turn | Lendo `out-2.txt` agora. 1: hello-2 (End of file - total 1 lines) hello-2 |
| 3 | P1 | PASS | 14.57 | end_turn | Running it exactly as requested. marker-3 /tmp/exercise-live20/ws marker-3 /tmp/exercise-live20/ws |
| 3 | P2 | PASS | 2.23 | end_turn | ercise_live_parallel20.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 3 | P5 | PASS | 1.95 | end_turn | file content: 'hello-3' |
| 3 | P6 | PASS | 1.98 | end_turn | -3.txt` e retornar o conteúdo exato. 1: hello-3 (End of file - total 1 lines) hello-3 |
| 4 | P1 | PASS | 15.04 | end_turn | marker-4 ativo — executando seu comando. marker-4 /tmp/exercise-live20/ws marker-4 /tmp/exercise-live20/ws |
| 4 | P2 | PASS | 2.22 | end_turn | ercise_live_parallel20.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 4 | P5 | PASS | 2.1 | end_turn | file content: 'hello-4' |
| 4 | P6 | PASS | 2.15 | end_turn | Reading out-4.txt. 1: hello-4 (End of file - total 1 lines) hello-4 |
| 5 | P1 | PASS | 15.63 | end_turn | Running your command now. marker-5 /tmp/exercise-live20/ws marker-5 /tmp/exercise-live20/ws |
| 5 | P2 | PASS | 2.19 | end_turn | ercise_live_parallel20.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 5 | P5 | PASS | 2.22 | end_turn | file content: 'hello-5' |
| 5 | P6 | PASS | 2.15 | end_turn |  e reproduzir o conteúdo exatamente. 1: hello-5 (End of file - total 1 lines) hello-5 |
| 6 | P1 | PASS | 15.08 | end_turn | Running it now. marker-6 /tmp/exercise-live20/ws marker-6 /tmp/exercise-live20/ws |
| 6 | P2 | PASS | 2.3 | end_turn | ercise_live_parallel20.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 6 | P5 | PASS | 2.42 | end_turn | file content: 'hello-6' |
| 6 | P6 | PASS | 1.99 | end_turn | Lendo o arquivo agora. 1: hello-6 (End of file - total 1 lines) hello-6 |
| 7 | P1 | PASS | 13.31 | end_turn | Rodando o comando para você. marker-7 /tmp/exercise-live20/ws marker-7 /tmp/exercise-live20/ws |
| 7 | P2 | PASS | 2.61 | end_turn | ercise_live_parallel20.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 7 | P5 | PASS | 1.92 | end_turn | file content: 'hello-7' |
| 7 | P6 | PASS | 2.84 | end_turn | Lendo o arquivo agora. 1: hello-7 (End of file - total 1 lines) hello-7 |
| 8 | P1 | PASS | 15.4 | end_turn | Running that command. marker-8 /tmp/exercise-live20/ws marker-8 /tmp/exercise-live20/ws |
| 8 | P2 | PASS | 3.67 | end_turn | ercise_live_parallel20.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 8 | P5 | PASS | 1.99 | end_turn | file content: 'hello-8' |
| 8 | P6 | PASS | 2.19 | end_turn | Lendo o arquivo agora. 1: hello-8 (End of file - total 1 lines) hello-8 |
| 9 | P1 | PASS | 13.96 | end_turn | Running it now. marker-9 /tmp/exercise-live20/ws marker-9 /tmp/exercise-live20/ws |
| 9 | P2 | PASS | 2.06 | end_turn | ercise_live_parallel20.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 9 | P5 | PASS | 2.06 | end_turn | file content: 'hello-9' |
| 9 | P6 | PASS | 2.38 | end_turn | Reading out-9.txt now. 1: hello-9 (End of file - total 1 lines) hello-9 |
| 10 | P1 | PASS | 14.68 | end_turn | Running that command now. marker-10 /tmp/exercise-live20/ws marker-10 /tmp/exercise-live20/ws |
| 10 | P2 | PASS | 2.24 | end_turn | ercise_live_parallel20.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 10 | P5 | PASS | 2.13 | end_turn | file content: 'hello-10' |
| 10 | P6 | PASS | 2.48 | end_turn | Reading it now. 1: hello-10 (End of file - total 1 lines) hello-10 |
| 11 | P1 | PASS | 15.42 | end_turn | Running that command. marker-11 /tmp/exercise-live20/ws ``` marker-11 /tmp/exercise-live20/ws ``` |
| 11 | P2 | PASS | 2.04 | end_turn | ercise_live_parallel20.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) Codeword: PELICAN-7391 |
| 11 | P5 | PASS | 2.14 | end_turn | file content: 'hello-11' |
| 11 | P6 | PASS | 1.83 | end_turn | Lendo o arquivo agora. 1: hello-11 (End of file - total 1 lines) hello-11 |
| 12 | P1 | PASS | 15.08 | end_turn | Rodando o comando pedido. marker-12 /tmp/exercise-live20/ws marker-12 /tmp/exercise-live20/ws |
| 12 | P2 | PASS | 3.4 | end_turn | ercise_live_parallel20.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 12 | P5 | PASS | 1.85 | end_turn | file content: 'hello-12' |
| 12 | P6 | PASS | 1.91 | end_turn | Lendo o arquivo agora. 1: hello-12 (End of file - total 1 lines) hello-12 |
| 13 | P1 | PASS | 14.39 | end_turn | Running it exactly as requested. marker-13 /tmp/exercise-live20/ws marker-13 /tmp/exercise-live20/ws |
| 13 | P2 | PASS | 2.38 | end_turn | ercise_live_parallel20.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 13 | P5 | PASS | 2.25 | end_turn | file content: 'hello-13' |
| 13 | P6 | PASS | 2.64 | end_turn | 3.txt, but no results were obtained. 1: hello-13 (End of file - total 1 lines) hello-13 |
| 14 | P1 | PASS | 14.86 | end_turn | Running it exactly as requested. marker-14 /tmp/exercise-live20/ws marker-14 /tmp/exercise-live20/ws |
| 14 | P2 | PASS | 2.15 | end_turn | ercise_live_parallel20.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 14 | P5 | PASS | 5.81 | end_turn | file content: 'hello-14' |
| 14 | P6 | PASS | 2.36 | end_turn | Lendo o arquivo agora. 1: hello-14 (End of file - total 1 lines) hello-14 |
| 15 | P1 | PASS | 14.36 | end_turn | marker-15 rodando agora. marker-15 /tmp/exercise-live20/ws marker-15 /tmp/exercise-live20/ws |
| 15 | P2 | PASS | 1.78 | end_turn | ercise_live_parallel20.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 15 | P5 | PASS | 3.39 | end_turn | file content: 'hello-15' |
| 15 | P6 | PASS | 2.0 | end_turn | Lendo o arquivo agora. 1: hello-15 (End of file - total 1 lines) hello-15 |
| 16 | P1 | PASS | 14.21 | end_turn | Running it now. marker-16 /tmp/exercise-live20/ws marker-16 /tmp/exercise-live20/ws |
| 16 | P2 | PASS | 2.23 | end_turn | ercise_live_parallel20.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 16 | P5 | PASS | 2.26 | end_turn | file content: 'hello-16' |
| 16 | P6 | PASS | 2.11 | end_turn |  para reproduzir seu conteúdo exato. 1: hello-16 (End of file - total 1 lines) hello-16 |
| 17 | P1 | PASS | 14.39 | end_turn | Running that command now. marker-17 /tmp/exercise-live20/ws marker-17 /tmp/exercise-live20/ws |
| 17 | P2 | PASS | 2.78 | end_turn | ercise_live_parallel20.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 17 | P5 | PASS | 2.38 | end_turn | file content: 'hello-17' |
| 17 | P6 | PASS | 1.88 | end_turn | Lendo `out-17.txt` agora. 1: hello-17 (End of file - total 1 lines) hello-17 |
| 18 | P1 | PASS | 14.5 | end_turn | Running it now. marker-18 /tmp/exercise-live20/ws marker-18 /tmp/exercise-live20/ws |
| 18 | P2 | PASS | 2.09 | end_turn | ercise_live_parallel20.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 18 | P5 | PASS | 2.15 | end_turn | file content: 'hello-18' |
| 18 | P6 | PASS | 2.2 | end_turn | vo para reproduzir o conteúdo exato. 1: hello-18 (End of file - total 1 lines) hello-18 |
| 19 | P1 | PASS | 14.92 | end_turn | Running that check now. marker-19 /tmp/exercise-live20/ws marker-19 /tmp/exercise-live20/ws |
| 19 | P2 | PASS | 2.88 | end_turn | ercise_live_parallel20.py) 2: codeword: PELICAN-7391 3: another marker line: banana-42 (End of file - total 3 lines) PELICAN-7391 |
| 19 | P5 | PASS | 3.47 | end_turn | file content: 'hello-19' |
| 19 | P6 | PASS | 1.95 | end_turn | Lendo o arquivo agora. 1: hello-19 (End of file - total 1 lines) `hello-19` |

Score: 80/80 prompt assertions PASS. Real-tool-call turns passed: 80/80 (P1 bash, P2 read, P5 write, P6 read-back; every client ran all 4).

## Cleanup / secrets

Orphan check after teardown (own pids + /proc cmdline scan for /tmp/exercise-live20): none remaining. The teardown scan caught pid 479633 already exiting; seconds later /proc/479633 was gone and zero `dsh-blood acp` processes remained. Only own process groups signalled.

Secret assertion: script asserts loaded key and oc_sk_/sk- patterns absent from this file and the results JSON before exit. Post-run grep for the actual loaded key value over this file, the results JSON and the script: absent (only the regex pattern literals match).

## Receipt

- Build: `blood build . --release -o out/dsh-blood` (BLOOD_CC=/tmp/clang18/root/usr/lib/llvm-18/bin/clang, clang-18.1.3 extracted from apt .debs under /tmp/clang18 because the task-env /tmp/bloodtest/clang no longer exists): exit 0, `ok: built app.main -> out/dsh-blood`. First attempt with the task-env BLOOD_CC failed (clang missing at that path); that is why the /tmp/clang18 prefix was used.
- Run 1 of the script: exit 1, discarded (sampler AttributeError gave 0 loaded samples; NameError in payload). Numbers from run 1 are not used above.
- Run 2 (reported): `python3 benchmarks/exercise_live_parallel20.py`: exit 0, wall 56.6 s, 20 loaded samples, 80/80 assertions PASS.
- Paths: benchmarks/exercise_live_parallel20.py, benchmarks/RESULTS-live-parallel-20.md, /tmp/exercise-live20/results.json, /tmp/exercise-live20/logs/, workspace /tmp/exercise-live20/ws. Not committed (lead commits).

