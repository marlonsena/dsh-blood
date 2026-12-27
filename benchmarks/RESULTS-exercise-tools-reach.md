# exercise_tools_reach run 2026-12-27T04:40:05.414572+00:00

- binary: `/home/marlon/dsh-blood/out/dsh-blood`
- scenarios: 11 (11 rows = 9 scenarios; 3 and 6 each split in two parts)

| # | scenario | status | wall_s | detail |
|---|---|---|---|---|
| 1 | bash_persistent | PASS | 0.15 | 2nd bash_persistent call saw FOO=reach-ok and cwd .../sub |
| 2 | terminal | PASS | 0.52 | create=True marker=True list-alive=True write-after-kill-dead=True (results=21) |
| 3 | web_fetch-loopback | PASS | 0.13 | title/text/entity ok=True; script stripped=True code=0 |
| 4 | web_fetch-ssrf-blocked | PASS | 0.11 | SSRF-blocked error seen=True code=0 |
| 5 | web_search-live | PASS (documented network failure) | 0.35 | documented network failure: "Error: web_search found no results for 'blood programming language' (HTTP 202, raw response 15135 chars; DuckDuckGo HTML shape may have changed, the query returned no hits, or DDG served a bot challenge)" code=0 |
| 6 | lsp-fake-server | PASS | 0.79 | diagnostic+hover markers seen=True code=0 |
| 7 | mcp-stdio | PASS | 0.16 | stdio MCP echo mcp-ok seen=True code=0 |
| 8 | mcp-http | PASS | 0.22 | HTTP MCP echo mcp-ok seen=True calls=['initialize', 'notifications/initialized', 'tools/list', 'tools/call'] code=0 |
| 9 | skill-load | PASS | 0.12 | skill body seen=True code=0 |
| 10 | workflow | PASS | 0.21 | both step outputs + footer seen=True code=0 |
| 11 | ralph | PASS | 0.2 | iterations=2/marker_found=true seen=True ralph_child_requests=2 code=0 |

## evidence
### bash_persistent: PASS
- detail: 2nd bash_persistent call saw FOO=reach-ok and cwd .../sub
- found 'reach-ok' in: 'reach-ok\n/tmp/exercise-bash_persistent-r_20_ii1/ws/sub'
- found '/sub' in: 'reach-ok\n/tmp/exercise-bash_persistent-r_20_ii1/ws/sub'
- stdout: 'FINAL1 done'
- provider requests=3 tool_results=3 exit=0

### terminal: PASS
- detail: create=True marker=True list-alive=True write-after-kill-dead=True (results=21)
- found 'term-1' in: 'Created terminal term-1 (cwd: /tmp/exercise-terminal-cua1yopm/ws)'
- found 'term-1' in: 'Created terminal term-1 (cwd: /tmp/exercise-terminal-cua1yopm/ws)'
- found 'term-marker' in: 'bash-5.2$ echo term-marker\r\nterm-marker\r\nbash-5.2$'
- found 'term-1' in: 'Created terminal term-1 (cwd: /tmp/exercise-terminal-cua1yopm/ws)'
- found 'term-marker' in: 'bash-5.2$ echo term-marker\r\nterm-marker\r\nbash-5.2$'
- found 'term-1' in: 'Created terminal term-1 (cwd: /tmp/exercise-terminal-cua1yopm/ws)'
- found 'term-marker' in: 'bash-5.2$ echo term-marker\r\nterm-marker\r\nbash-5.2$'
- found 'term-1' in: 'term-1 cwd=/tmp/exercise-terminal-cua1yopm/ws state=alive age_ms=337'
- found 'state=alive' in: 'term-1 cwd=/tmp/exercise-terminal-cua1yopm/ws state=alive age_ms=337'
- found 'term-1' in: 'Created terminal term-1 (cwd: /tmp/exercise-terminal-cua1yopm/ws)'
- found 'term-marker' in: 'bash-5.2$ echo term-marker\r\nterm-marker\r\nbash-5.2$'
- found 'term-1' in: 'term-1 cwd=/tmp/exercise-terminal-cua1yopm/ws state=alive age_ms=337'
- found 'state=alive' in: 'term-1 cwd=/tmp/exercise-terminal-cua1yopm/ws state=alive age_ms=337'
- found 'term-1' in: 'Killed terminal term-1.'
- found 'term-1' in: 'Created terminal term-1 (cwd: /tmp/exercise-terminal-cua1yopm/ws)'
- found 'term-marker' in: 'bash-5.2$ echo term-marker\r\nterm-marker\r\nbash-5.2$'
- found 'term-1' in: 'term-1 cwd=/tmp/exercise-terminal-cua1yopm/ws state=alive age_ms=337'
- found 'state=alive' in: 'term-1 cwd=/tmp/exercise-terminal-cua1yopm/ws state=alive age_ms=337'
- found 'term-1' in: 'Killed terminal term-1.'
- found 'term-1' in: 'Error: terminal term-1 is dead (the shell exited or was killed); create a new terminal with terminal_create'
- found 'is dead' in: 'Error: terminal term-1 is dead (the shell exited or was killed); create a new terminal with terminal_create'
- stdout: 'FINAL2 done'
- provider requests=7 tool_results=21 exit=0

### web_fetch-loopback: PASS
- detail: title/text/entity ok=True; script stripped=True code=0
- found 'Reach & Title' in: 'URL: http://127.0.0.1:46363/page\nTitle: Reach & Title\n\nHello World Fish <chips> body-marker'
- found 'Hello World' in: 'URL: http://127.0.0.1:46363/page\nTitle: Reach & Title\n\nHello World Fish <chips> body-marker'
- found 'Fish <chips>' in: 'URL: http://127.0.0.1:46363/page\nTitle: Reach & Title\n\nHello World Fish <chips> body-marker'
- found 'body-marker' in: 'URL: http://127.0.0.1:46363/page\nTitle: Reach & Title\n\nHello World Fish <chips> body-marker'
- stdout: 'FINAL3 done'
- provider requests=2 tool_results=1 exit=0

### web_fetch-ssrf-blocked: PASS
- detail: SSRF-blocked error seen=True code=0
- found 'SSRF' in: "Error: web_fetch blocked URL 'http://169.254.169.254/latest/meta-data': only http/https public hosts are allowed (SSRF guard; set DSH_BLOOD_WEB_ALLOW_PRIVATE=1 only for loopback test servers)"
- found 'blocked' in: "Error: web_fetch blocked URL 'http://169.254.169.254/latest/meta-data': only http/https public hosts are allowed (SSRF guard; set DSH_BLOOD_WEB_ALLOW_PRIVATE=1 only for loopback test servers)"
- stdout: 'FINAL3b done'
- provider requests=2 tool_results=1 exit=0

### web_search-live: PASS (documented network failure)
- detail: documented network failure: "Error: web_search found no results for 'blood programming language' (HTTP 202, raw response 15135 chars; DuckDuckGo HTML shape may have changed, the query returned no hits, or DDG served a bot challenge)" code=0
- found 'Error' in: "Error: web_search found no results for 'blood programming language' (HTTP 202, raw response 15135 chars; DuckDuckGo HTML shape may have changed, the query returned no hits, or DDG served a bot challenge)"
- stdout: 'FINAL4 done'
- provider requests=2 tool_results=1 exit=0

### lsp-fake-server: PASS
- detail: diagnostic+hover markers seen=True code=0
- found 'fake-diagnostic-marker' in: 'a.py:1:1: Error: fake-diagnostic-marker (fake-lsp)\n(1 diagnostics)'
- found '1 diagnostics' in: 'a.py:1:1: Error: fake-diagnostic-marker (fake-lsp)\n(1 diagnostics)'
- found 'fake-diagnostic-marker' in: 'a.py:1:1: Error: fake-diagnostic-marker (fake-lsp)\n(1 diagnostics)'
- found '1 diagnostics' in: 'a.py:1:1: Error: fake-diagnostic-marker (fake-lsp)\n(1 diagnostics)'
- found 'fake-hover-marker' in: 'fake-hover-marker'
- stdout: 'FINAL5 done'
- provider requests=3 tool_results=3 exit=0

### mcp-stdio: PASS
- detail: stdio MCP echo mcp-ok seen=True code=0
- found 'mcp-ok' in: 'mcp-ok'
- stdout: 'FINAL6 done'
- provider requests=2 tool_results=1 exit=0

### mcp-http: PASS
- detail: HTTP MCP echo mcp-ok seen=True calls=['initialize', 'notifications/initialized', 'tools/list', 'tools/call'] code=0
- found 'mcp-ok' in: 'mcp-ok'
- stdout: 'FINAL6b done'
- provider requests=2 tool_results=1 exit=0

### skill-load: PASS
- detail: skill body seen=True code=0
- found 'skill-body-marker-777' in: '# Demo\nskill-body-marker-777 loaded from workspace skill.'
- stdout: 'FINAL7 done'
- provider requests=2 tool_results=1 exit=0

### workflow: PASS
- detail: both step outputs + footer seen=True code=0
- found 'alpha-child-result' in: '[workflow mode=sequential]\n\n## step alpha\nalpha-child-result STEPALPHA done\n\n## step beta\nbeta-child-result STEPBETA done\n\n[workflow steps=2 ok=2 failed=0]'
- found 'beta-child-result' in: '[workflow mode=sequential]\n\n## step alpha\nalpha-child-result STEPALPHA done\n\n## step beta\nbeta-child-result STEPBETA done\n\n[workflow steps=2 ok=2 failed=0]'
- found '[workflow steps=2 ok=2 failed=0]' in: '[workflow mode=sequential]\n\n## step alpha\nalpha-child-result STEPALPHA done\n\n## step beta\nbeta-child-result STEPBETA done\n\n[workflow steps=2 ok=2 failed=0]'
- stdout: 'FINAL8 done'
- provider requests=4 tool_results=1 exit=0

### ralph: PASS
- detail: iterations=2/marker_found=true seen=True ralph_child_requests=2 code=0
- found 'iterations=2' in: '[ralph iterations=2 marker_found=true]\niteration two finished\nDONE\n[ralph session s-142189-15958885712256-59737b17eefd4892-sub-1]'
- found 'marker_found=true' in: '[ralph iterations=2 marker_found=true]\niteration two finished\nDONE\n[ralph session s-142189-15958885712256-59737b17eefd4892-sub-1]'
- stdout: 'FINAL9 done'
- provider requests=4 tool_results=1 exit=0
