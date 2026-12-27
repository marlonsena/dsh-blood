# Exercicio de ferramentas core (mock SSE roteirizado)

- binario: `/home/marlon/dsh-blood/out/dsh-blood`
- workspace temp: `/tmp/exercise-tools-core-z_qtjjoz`
- requests ao mock: 43; erros do mock: nenhum

| # | cenario | resultado | evidencia |
|---|---------|-----------|-----------|
| 1 | write+read+edit | PASS | server saw read result containing 'alpha line'/'beta core line': 'e>\\n<content>\\nCreated file\\n</content>\\n1: alpha line\\n2: beta core line\\n\\n(End of file - total 2 lines)\\n<path>/tmp/exercise-tools-core-z_qtjjo |
| 2 | bash | PASS | out.txt content='core-bash-ok' |
| 3 | grep+glob | PASS | grep hit: 'tree/sub/deep.txt:2>second has NEEDLE-CORE-42 here\\n(1 matches)\\ntree/sub/deep.txt:2>second has NEEDLE-CORE-42 here\\n(1 matches)\\ntree/a.blood\\ntree/sub/b.blood\\n(2 files)' |
| 4 | todo | PASS | todo renders both items |
| 5 | plan | PASS | write denied in plan mode (counts PASS): ".\\nError: tool 'write' is not allowed in plan mode (current mode: plan). Allowed in plan mode: read, grep, glob, todo, enter_plan, propose_plan, exit_plan, web_fetch, web_search |
| 6 | goal | PASS | goal_start renders objective: 'goal-state\|active\|0\|20\|exercise goal core\\nGoal: active (round 0 of 20)\\nObjective:\\n  exercise goal core\\ngoal-state\|active\|0\|20\|exercise goal core\\nGoal: active (round 0 of 2 |
| 7 | task explore | PASS | child write denied read-only (counts PASS): "'write' is not allowed: this session is read-only (subagent type 'explore' cannot use mutating tools: write, edit, bash, bash_persistent, job_start, terminal_create, terminal_ |
| 8 | jobs | PASS | job job-s-141801-15948251694721-86d69939c228782a completed: '141801-15948251694721-86d69939c228782a: completed (exit 0) (pid 141804, started_ms 1798346394098, ended_ms 1798346394173, age_ms 75)\\njoblog\\n\\njob job-s-14 |
| 9 | schedule | PASS | schedule_add+list render: '8597656280-6d551a4bc9fdd549 added (name=sched-echo, cron=* * * * *, next_run_ms=1798346400000, enabled=true)\\nschedule sch-s-141818-15948597656280-6d551a4bc9fdd549 added (name=sched-echo, cron |
| 10 |  session_search/export | PASS | search/export renders contain marker: '43b03144f1b seq=6 tool_call: {"query": "core-bash-ok"}\\ns-141724-15947085675695-207fc96ff8504927 "SCENARIO:bash"\\ns-141724-15947085675695-207fc96ff8504927 seq=5 assistant: \\ns-14 |
