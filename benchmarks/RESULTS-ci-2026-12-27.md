# CI verification: marlonsena/dsh-blood (2026-12-27)

Verdict: CI is red, and it did run. 25 runs on `main`, 25 failures. The
current failure is in the Test step on both OSes. Lint, which dominated
runs 2 to 16, is currently masked because GitHub skips it after Test fails.

Repo: private `marlonsena/dsh-blood`, workflow `.github/workflows/ci.yml`
(ubuntu-latest + macos-latest, `fail-fast: false`). Actions permissions:
`enabled: true`, `allowed_actions: all`. Triggers are fine (push to `main`
plus pull_request); every push to `main` produced a run within seconds.

## Runs

All 25 runs: status `completed`, conclusion `failure`, event `push`,
branch `main`. Duration from `gh run list` (total wall time).

| Run | ID | Started (UTC) | Duration | ubuntu-latest | macos-latest |
|---:|---:|---|---:|---|---|
| 25 | 52084883033 | 2026-12-27T08:59:54Z | 1m13s | failure (Test) | failure (Test) |
| 24 | 52058478056 | 2026-12-27T04:44:50Z | 1m24s | failure (Test) | failure (Test) |
| 23 | 52052942300 | 2026-12-27T03:50:20Z | 1m27s | failure (Test) | failure (Test) |
| 22 | 52051808431 | 2026-12-27T03:39:05Z | 1m24s | failure (Test) | failure (Test) |
| 21 | 52050647715 | 2026-12-27T03:28:01Z | 1m28s | failure (Test) | failure (Test) |
| 20 | 52049592473 | 2026-12-27T03:17:49Z | 1m27s | failure (Test) | failure (Test) |
| 19 | 52047549343 | 2026-12-27T02:58:32Z | 1m19s | failure (Test) | failure (Test) |
| 18 | 52046357404 | 2026-12-27T02:46:31Z | 1m12s | failure (Lint) | failure (Test) |
| 17 | 52045412347 | 2026-12-27T02:37:18Z | 1m4s | failure (Lint) | failure (Test) |
| 16 | 52044491911 | 2026-12-27T02:28:43Z | 42s | failure (Lint) | failure (Lint) |
| 15 | 52043609464 | 2026-12-27T02:20:21Z | 38s | failure (Lint) | failure (Lint) |
| 14 | 52043144721 | 2026-12-27T02:16:00Z | 51s | failure (Lint) | failure (Lint) |
| 13 | 52042361861 | 2026-12-27T02:08:49Z | 41s | failure (Lint) | failure (Lint) |
| 12 | 52041819537 | 2026-12-27T02:03:47Z | 57s | failure (Lint) | failure (Lint) |
| 11 | 52040595139 | 2026-12-27T01:51:57Z | 44s | failure (Lint) | failure (Lint) |
| 10 | 52039833383 | 2026-12-27T01:44:41Z | 42s | failure (Lint) | failure (Lint) |
| 9 | 52039162692 | 2026-12-27T01:38:20Z | 38s | failure (Lint) | failure (Lint) |
| 8 | 52039017065 | 2026-12-27T01:36:58Z | 38s | failure (Lint) | failure (Lint) |
| 7 | 52038582463 | 2026-12-27T01:32:50Z | 26s | failure (Install Blood toolchain) | failure (Lint) |
| 6 | 52037937257 | 2026-12-27T01:26:41Z | 42s | failure (Lint) | failure (Lint) |
| 5 | 52037492940 | 2026-12-27T01:22:31Z | 38s | failure (Lint) | failure (Lint) |
| 4 | 52036839689 | 2026-12-27T01:16:29Z | 34s | failure (Lint) | failure (Lint) |
| 3 | 52036342456 | 2026-12-27T01:11:56Z | 42s | failure (Lint) | failure (Lint) |
| 2 | 52035665214 | 2026-12-27T01:05:41Z | 40s | failure (Lint) | failure (Lint) |
| 1 | 52034406127 | 2026-12-27T00:54:05Z | 32s | failure (Check) | failure (Check) |

(`gh run view --log-failed` returned empty in this environment; logs below
came from `gh api repos/.../actions/jobs/<id>/logs`, per job.)

### Latest run 25 (52084883033, head `2c489ff`)

Step pattern on both jobs: checkout ok, clang+lld (Linux only) ok, Blood
install ok, `blood check .` ok, `blood test` failed, `blood lint .` skipped.

- ubuntu-latest job: 09:00:04Z to 09:01:07Z (63s). Blood 0.0.25
  (`linux-x86_64`), apt clang `1:21.1.6-71`. Test: `listed=0 picked=363
  executed=363 passed=361 failed=2`. Failing asserts:
  - `agent.dispatch pwsh tools answer named error without binary and
    thread persistent session` (`src/agent/agent.blood:5719`)
  - `pwsh_persistent.pwsh persistent persists Set-Location and env when
    pwsh available, else named error` (`src/tools/pwsh.blood:1073`)
- macos-latest job: 09:00:00Z to 09:00:55Z (55s). Blood 0.0.25
  (`macos-arm64`). Test: `passed=350 failed=13`. The same 2 pwsh asserts,
  plus: `agent.dispatch jobs tools ... dispatch_full`
  (`src/agent/agent.blood:5195`), `agent.dispatch_with_terminals ...`
  (`src/agent/agent.blood:5479`), 5 `jobs.jobs` cases (echo 1068, nonzero
  exit 1099, timeout `"failed" != "timeout"` 1152, sleep/kill 1119, empty
  command/workdir escape 1229), 3 `terminal.terminal` cases (817, 840,
  872), and 1 timeout after 30000 ms in `agent.dispatch workflow and
  ralph ...`.

### Earlier failure modes (already fixed or masked)

- Run 1: Check failed on both OSes (fixed by later pushes; Check passes now).
- Runs 2-16: Lint failed on both OSes. Sample first real lines (run 2,
  ubuntu): `warning lint[clone_in_loop] ... copy of std.json.Value allocates
  on every loop iteration` and `advice lint[needless_clone] ... copy of str
  passed to a read-borrow parameter`, ending in
  `##[error]Process completed with exit code 1`. Same pattern in run 16
  (e.g. `src/tools/web.blood:255:38: warning lint[needless_clone]`).
- Run 7 ubuntu only: installer download failed,
  `curl: (22) The requested URL returned error: 503`, exit 22. Transient,
  but it shows the install step has no retry.
- Runs 17-18: mixed Lint (ubuntu) and Test (macos); from run 19 on, Test
  fails first on both, so Lint is never reached in runs 19-25.

## Local simulation (clean clone, Linux)

Setup: `git clone /home/marlon/dsh-blood /tmp/ci-sim` at `2c489ff`, clean
tree. Install steps pre-satisfied locally with divergences:

- Blood: `~/.blood/bin/blood` is **0.0.24**, while CI installs **0.0.25**
  from the HEAD installer. Not the same compiler.
- Clang/lld: `/tmp/bloodtest/llvm/usr/lib/llvm-18/bin` (**clang 18.1.3**),
  while CI apt-installs clang/lld **21.1.6** on ubuntu-latest.
- `pwsh` is absent locally (`which pwsh` finds nothing).

Commands exactly as in `ci.yml`, timed with `/usr/bin/time -f`:

| Step | Result | Exit | Time | Output tail |
|---|---|---:|---:|---|
| `blood check .` | pass | 0 | 1.81s | `ok: check` |
| `blood test` | pass | 0 | 30.26s | `ok listed=0 picked=363 executed=363 passed=363 failed=0 skipped=0` |
| `blood lint .` | fail | 1 | 0.92s | 5623 lines: 3896 advice + 1725 warning lines (rest is the time wrapper) |

Local test passes 363/363, including the 2 pwsh cases that fail in CI.
Two candidate causes, not separated by this run: (a) Blood 0.0.24 vs 0.0.25
behavior difference, (b) environment: GitHub runners appear to provide
`pwsh`, so the "pwsh available" branch runs in CI while only the
"named error without binary" branch runs locally. First diagnostic for the
fix owner: add `which pwsh; pwsh --version` to the workflow, or rerun the
2 cases locally with a stub `pwsh` on PATH.

`git status` in `/tmp/ci-sim` stayed clean after all three steps.

### Does lint fail CI on advice?

No. `blood lint --help` (0.0.24) states: exit 0 when clean or advice-only,
1 on warnings. Locally there are 1725 warning lines, so exit 1 comes from
warnings, not from the 3896 advice lines. There is no `blood-lint.json` in
the repo, so no rule is allowed or downgraded. Matches CI runs 2-16.

## Workflow risks (from reading ci.yml + logs)

1. **Unpinned Blood (main reproducibility risk).** Line 30 fetches
   `install.sh` from `raw/HEAD` of anomalyco/blood, and the installer then
   installs latest release (0.0.25 in run 25). Any upstream release can
   turn CI red (or green) without a commit here. The 0.0.24 local vs
   0.0.25 CI test divergence above is exactly this class of problem.
2. **No retry on install.** Run 7 died on a transient `curl 503`.
3. **macOS assumptions.** No clang/lld install step on macOS (Linux-only
   step): the job relies on the runner's Xcode CLT clang and on Blood
   bundling what it needs. This worked mechanically (install picked
   `macos-arm64`, check passed, tests executed), but `macos-latest` is a
   moving target (now ARM64), and the 11 extra macOS-only test failures
   (jobs/terminal process spawning, 1 timeout) are untested anywhere else.
   Pin `macos-15` (or similar) and print `clang --version` in CI.
4. **Lint is a hard gate with 1725 warnings.** Once Test is fixed, Lint
   becomes the next red step, as in runs 2-16.
5. **Node 20 deprecation warning** for `actions/checkout@v4` (forced to
   Node 24). Warning only, but bump to `actions/checkout@v5` when convenient.
6. `/usr/bin/time` is not used in CI, so no portability issue there.

## Exact fixes for a green first public push (report only, not applied)

1. Pin Blood: fetch the installer from a fixed tag/commit and install a
   fixed version (e.g. env `BLOOD_VERSION: 0.0.25` passed to the installer,
   or `blood toolchain install`), matching the version used locally.
   Bump deliberately, in its own commit.
2. Add retry around the curl/install step (e.g. `curl --retry 3`).
3. Fix the 2 pwsh tests hermetically: control pwsh presence via a stubbed
   PATH inside the test (both branches), or install a pinned pwsh in CI and
   fix the persistent-session path. Verify with the same Blood version as CI.
4. Fix or explicitly gate the macOS jobs/terminal tests (11 extra failures
   plus the 30s timeout). Consider running macOS as a separate
   non-required job until green if public-push deadline matters.
5. Lint decision (pick one, deliberately):
   a. clean the 1725 warnings, or
   b. add `blood-lint.json` with `allow` for the noisy rules
      (`needless_clone`, `clone_in_loop`) and a burn-down plan, or
   c. make Lint `continue-on-error: true` temporarily. Advice alone does
      not fail the build, so (b)/(c) only need to address warnings.
6. Pin the macOS runner label, bump `actions/checkout` to v5, and log
   `blood --version`, `clang --version`, `which pwsh` in CI for diagnosis.

Until 3, 4 and 5 are addressed, the first public push will show a red CI
badge on both ubuntu-latest and macos-latest, with Test failing first.

## Resolution (2026-12-27, later runs)

Final green run: **52101415226** (`1e6d1e2`), both jobs success,
Check + Test + Lint green, `passed=365 failed=0` on ubuntu-latest
and macos-latest (363 original cases + 2 from the workflow split).

Iteration runs: 52100374977 (pin 0.0.24; ubuntu 361/363, macos
350/363) -> 52100870766 (5ff52b6 quoting + kill-0 liveness + script
probe; ubuntu green, macos 357/363) -> 52101151415 (e66429a ps-state
liveness; macos 362/363, only the workflow timeout left) ->
52101415226 (1e6d1e2 pwsh snapshot + workflow split; green).

Per failure class:

1. pwsh (2 tests, both OS): runners have pwsh, so the stdin-pipe repl
   ran for real and never completed its marker protocol. Quoting
   (`$env:FOO = "bar42"`) fixed ubuntu but the repl stayed fragile.
   Fixed by switching `pwsh_persistent` to STATE-SNAPSHOT emulation
   (`1e6d1e2`, src/tools/pwsh.blood): each run is a fresh
   `pwsh -Command` seeded with the persisted cwd + `$env:` pairs from
   the Session struct, then dumps cwd + full env + `$LASTEXITCODE`
   between random-token markers. Limits documented in the module
   header: background jobs/functions/aliases do not persist; `exit`
   ends the session. Verified locally both branches (absent: named
   error; present via a stub pwsh implementing the protocol: 8/8).
2. macOS jobs (5 tests): no /proc on Darwin. First fix (`kill -0`
   probe) still failed: a detached leader that exits stays a zombie
   of the test process and `kill -0` succeeds on zombies, so jobs
   stuck "alive" until a bogus timeout stamp (run 52100870766,
   `"timeout" != "completed"`). Final fix (`e66429a`): liveness via
   `/bin/ps -o state= -p <pid>`, state `Z` counts dead, mirroring the
   /proc zombie check; pid-reuse guard degrades to existence on
   Darwin (documented).
3. macOS terminal (3 tests): BSD `script(1)` has no `-c`. Fixed in
   `5ff52b6` (src/tools/terminal.blood): probe `script -qec true
   /dev/null` once per spawn; on failure use the BSD form
   `script -q /dev/null /bin/bash --norc -i` (file first, then
   command argv).
4. macOS workflow test timeout (30s runner-side): split into 3 cases
   (`1e6d1e2`, src/agent/agent.blood): validation (depth/empty/
   read-only/no-ctx/ralph-arg checks, no spawns), workflow
   dead-provider steps, and ralph dead-provider. The two
   dead-provider cases carry `@timeout(ms: 120000)` (Blood supports
   the attribute since 0.0.24 docs); each case is well under the
   limit on macos-latest.

Local: `blood check .` ok, `blood test .` 367 passed 0 failed
(includes 2 extra cases from parallel WIP in the tree at the time;
365 in CI at `1e6d1e2`).

5. pwsh function restore (ubuntu+macos, runs 52124976408 batch3a /
   52126081470 cascade): the only failing test was
   `pwsh persistent persists Set-Location and env...` at
   pwsh.blood:1386 (`hi-bar42` missing after restore). Root cause
   (`6994011`): `FunctionInfo.Definition` is the scriptblock body
   WITHOUT outer braces, so the fn dump emitted invalid
   `function Get-Greeting "hi-..."` text; the seed
   `Invoke-Expression` threw a parameter-binding error swallowed by
   `catch {}`, and the restored function never existed. Fix: dump
   re-wraps as `function <name> {<definition>}`. Verified with real
   pwsh 7.4.6: gated test 3/3 with pwsh on PATH, full suite 413
   passed with and without pwsh on PATH. CI 52126700028: gated test
   green on ubuntu+macos (ubuntu Test fully green; macos 412/413).
   Remaining red is pre-existing/outside pwsh.blood: macos
   `telemetry.flush_test` loopback assert (telemetry.blood:570,
   also failing in 52126081470) and ubuntu Lint warnings in
   agent/settings/tools/lsp (newly exposed once Test passed;
   pwsh.blood itself is lint-clean).
