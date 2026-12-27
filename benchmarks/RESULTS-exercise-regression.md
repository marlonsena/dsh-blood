# Regression re-run, suite de stress completa, 2026-12-27

HEAD `b9598de` (Review-tail fixes: catalog precedence, session root, cancel sentinel). Build fresh executado antes da suite com o env indicado (`PATH` llvm-18 + `~/.blood/bin`, `LD_LIBRARY_PATH`, `BLOOD_CC=/tmp/bloodtest/clang`, `blood build . --release -o out/dsh-blood`): saiu 2.815.616 bytes, sha256 `41ac4bd2...558ea9`.

Veredito em 1 frase: 9/10 scripts verdes; a regressao real e a sessao (step 4 FAIL reproduzido 2x), e o resto do vermelho e custo fixo maior por processo (RSS +50%, spawn ~13 ms) ou artefato de escala/load.

## Resumo PT-BR (verde/vermelho por script)

- `blood test` (step 1): VERDE. 358/358, exit 0, 29,3 s.
- `stress_density` (step 2): VERDE com ressalva. Exit 0, cap N=500 sem falhas no re-run de confirmacao; RSS/processo 3,71 MB vs 2,48 MB baseline (+50%) e spawn mediano ~13 ms vs ~2 ms baseline vermelhos como custo fixo.
- `stress_tools --quick` (step 3): VERDE. 9/9 outputs-equal, exit 0. Escala 1/20, comparacao absoluta com o baseline full nao vale (ver nota).
- `stress_session` (step 4): VERMELHO. Exit 1, MAIN FAIL nas 2 execucoes (formal + confirmacao isolada, mesma binary). RSS +51 MB em 200 turnos (limite do script: 30 MB), mediana/turno +140%.
- `stress_robustness` (step 5): VERDE. 14/14 PASS, soak slope 0,0 MB/min nos 5 processos, exit 0.
- `smoke_gateway` (step 6): VERDE. 27 PASS + `SMOKE PASS`, exit 0.
- `stress_acp_cancel` (step 7): VERDE. PASS, prompt settle 0,06 s apos cancel, exit 0.
- `acp_idle_bench --quick` (step 8): VERDE com ressalva. Exit 0, RSS idle 3,6 MB/processo vs 2,4 MB baseline (+50%).
- `tools_bench --quick` (step 9): VERDE com ressalva. Exit 0, saidas iguais; 2 tarefas >20% vs baseline 2026-12-26, mas o repo cresceu entre as medicoes.
- `verify-session-compat.mjs` (step 10): VERDE. PASS, leitor oficial leu a sessao Blood v4, exit 0.

Piores regressoes (as 3): (1) sessao: RSS fim 54,21 MB vs 3,53 MB baseline, crescimento +51,1 MB vs +1,39 MB (37x, acima do limite de 30 MB do script), mediana 0,258 s vs 0,0997 s (+159%), p95 +203%; (2) density/idle: RSS por processo 3,71 MB vs 2,48 MB (+50%) consistente em density full, idle-bench e soak (3,64 a 3,77 MB); (3) spawn ACP ~13 ms vs 1,7 a 2,4 ms baseline (~6x) e idle CPU N=50 de 1,3 a 1,84 CPU-s vs 0,0 baseline (piso de resolucao: <0,5 CPU-s no pior caso).

## Tabela de resultados

| script | exit | wall | numeros de manchete | vs baseline |
|---|---:|---:|---|---|
| 1. `blood test .` (`BLOOD_NO_VERDICT_CACHE=1`) | 0 | 29,3 s | picked=358 executed=358 passed=358 failed=0 | sem baseline numerico anterior; 3 relatos exercise do mesmo dia tambem 358/358 |
| 2. `stress_density.py` (default, sem `--quick`) | 0 | 41,7 s (confirmacao 32 s) | N=200 ok=200 failed=0; medRSS 3,71 MB; spawn_med ~0,013 s; idle N=50 = 1,3 CPU-s; breaking formal falhou no intento 362 (TimeoutError 10 s), confirmacao isolada: `peak_concurrent_ok=500 failures=0`, breaking point > 500, sumRSS 1.855,4 MB | RSS +50% vs 2,48 MB; spawn ~6x vs ~2 ms; breaking >500 igual ao baseline; falha formal atribuida a load concorrente (builds de agentes irmaos durante o step) |
| 3. `stress_tools.py --quick` | 0 | 4,2 s | 9/9 outputs-equal; ratios quick: bgrep-literal 1,04x, bgrep-iw 2,12x, bgrep-regex-tree 0,62x, bfd 2,89x/1,86x, bjq 4,17x/3,40x, bawk 2,06x, bdu 1,00x | quick = corpora 1/20 do baseline full (RESULTS-stress-2026-12-26: ratios 2,10x a 6,60x); bgrep-regex 0,62x e bdu 1,00x sao artefato de escala, nao regressao comprovada. Zero crash/hang |
| 4. `stress_session.py` | 1 | 55,8 s (confirmacao 53 s, exit 1) | 200/200 turnos, erros=0, exit binario=0; total 53,263 s (conf. 49,816 s); mediana 0,2579 s (conf. 0,2394 s), p95 0,4269 s; RSS 3,11 -> 54,21 MB (+51,1 MB, conf. +51,69 MB); 1 arquivo, 1.855.414 bytes, 2001 eventos; leitor oficial list=1, 2001 eventos em 166 ms, seq ok; mock 302 reqs; corrupt FAIL/NOT-EXERCISED (igual ao baseline) | FAIL novo: `rss_growth_le_limit` era PASS (crescimento 1,39 MB); mediana +159%, p95 +203%, total +125%. Mudanca estrutural: baseline gravava 200 arquivos (`<sessionId>-p<n>`, 521.512 bytes, 2200 eventos, leitura oficial 1472 ms); agora 1 arquivo crescente (2001 eventos, leitura 166 ms, -89%). Leitura oficial continua seq-contigua |
| 5. `stress_robustness.py` | 0 | 158,1 s | 14/14 PASS (casos 1,2,2b,3,4,5,6a-6d,7,8,9,10); walls iguais ao baseline (case 4: 7,12 s vs 7,09 s; case 7: 7,74 s, 5 reqs; case 9: kill do harness aos 20,03 s, sem cap interno, como documentado); soak 5x120 s slope +0,0000 MB/min, RSS 3,64 a 3,77 MB estavel, exit 0 nos 5 | verde igual ao baseline (14/14, slope 0); unico delta: nivel de RSS do soak 3,64-3,77 MB vs 2,42-2,48 MB (+50%), sem vazamento detectavel |
| 6. `smoke_gateway.py` | 0 | 9,1 s | 27 PASS + `SMOKE PASS` (boot inject, traversal/symlink confinados, envelope Typert, WS upgrade/ping-fragmentado/unmasked-close-1002, approvals approve/reject, token 401/302-cookie/Bearer) | sem baseline numerico anterior; nenhum FAIL |
| 7. `stress_acp_cancel.py` | 0 | 1,2 s | PASS; `wall=0.63s`; settle 0,06 s apos cancel; shape `{"stopReason": "cancelled"}`; servidor vivo apos cancel (initialize + session/list ok); mock em cancel: 2/24 chunks | sem baseline numerico anterior; nenhum FAIL |
| 8. `acp_idle_bench.py --quick` | 0 | 2,2 s | N=1: 3,6 MB; N=5: soma 18,4 MB, mediana 3,6 MB (min 3,6, max 3,8); exit codes todos 0 | +50% vs update Phase 4 do RESULTS-engine (2,4 MB/processo, N=5 soma 12,2 MB) |
| 9. `tools_bench.py --quick` | 0 | 13,2 s | tarefas: grep-literal-repo bgrep 49,1 ms (0,71x), grep-i-word 42,4 ms (0,92x), grep-count-log 21,3 ms (2,48x), find-blood-files 13,4 ms (1,93x), jq-filter 372,9 ms (4,05x), du-repo 18,0 ms (2,07x, baseline fraco), awk-sum-log 54,3 ms (6,66x); todas outputs-equal exceto du (formato difere, esperado); startup bgrep 3,40 ms, demais 1,30 a 2,52 ms | vs RESULTS-2026-12-26: jq +2,5%, awk -3%, grep-i -8%, grep-literal +12% (dentro de 20%); grep-count-log +21% (21,3 vs 17,6 ms, limiar); find-blood-files +38% (13,4 vs 9,7 ms) e du-repo +48% (18,0 vs 12,2 ms) com repo visivelmente maior hoje; startup bgrep 3,40 ms vs 1,62 ms (+110%, recebido sob load concorrente) |
| 10. `node verify-session-compat.mjs` | 0 | 3,6 s | fixture 1 passed; list=1 sessao; read 10 eventos em ordem, seq 0..9; shapes v4 conferem; `PASS: Blood v4 zstd session opened by official DSH reader` | igual ao comportamento baseline (RESULTS-live/session: leitor oficial abre o formato v4) |

## Binary size

| momento | bytes | nota |
|---|---:|---|
| Phase 1 (RESULTS-engine-2026-12-26) | 775 KB | baseline pedida |
| build fresh desta sessao (b9598de limpo, 01:35) | 2.815.616 (2,7 MB) | sha256 `41ac4bd24e67d244cd6da959a1602f220b40dc1e9455457e0f225d6b5b238ea9` |
| binary que rodou steps 3-10 e confirmacoes | 2.817.664 (2,7 MB) | sha256 `0cdda100ebe2006fee8b6f546bbc283f4b1000ed7d372fab1ff532ba5b39ab7b`, mtime 01:37:18 |

Vs 775 KB da Phase 1: 2.817.664 / 793.600 = 3,55x (+255%) se KB=1024, ou /775.000 = 3,64x com KB=1000. Vs binary do baseline de density (1.139.944 bytes): 2,47x. Ver "Caveats de execucao" para a troca de binary no meio da suite.

## Achados (report-only, nenhum script editado)

1. `stress_density.py` nao tem argparse: nao existe `--quick` (nem `--help`). Qualquer argumento e ignorado e o script roda o default inteiro, incluindo o probe de breaking ate N=500. Evidencia: a chamada de inspecao com `--help` executou a suite completa (N=1..200 + breaking + JSON) e saiu 0. O step 2 formal rodou sem flag, pelo default, como instruido ("report N=500 line if run": na confirmacao, `breaking: peak_concurrent_ok=500 failures=0 ... breaking point > 500`).
2. Passo 4 (sessao) e a unica regressao funcional nova com FAIL de script: o writer agora mantem 1 arquivo de sessao unico e crescente (2001 eventos) em vez de 1 arquivo por prompt (200 arquivos, 2200 eventos no baseline). Junto vem retencao em memoria: RSS cresce linearmente turno a turno (amostras: 3,11 MB no turno 0, 10,75 no 20, 31,49 no 100, 54,21 no 200) e a mediana por turno sobe de turnos tool vs plain porque o historico cresce. O teste de corrupcao segue FAIL/NOT-EXERCISED como no baseline (arquivo truncado nao e recuperado pelo entrypoint; prompt extra cria sessao nova e nao toca no truncado). Nao e quebra de script: o script detectou o comportamento novo (`rss_growth_le_limit` FAIL, exit 1) nas 2 execucoes.
3. Nenhum script quebrou por assinatura nova. Os 10 rodaram com os comandos pedidos; os unicos exits nao-zero sao o step 4 (FAIL de comportamento, item 2). Density e session sobrescrevem seus proprios RESULTS quando rodam com default (`RESULTS-stress-tools.md`, `RESULTS-stress-session.md`); os baselines foram restaurados apos a suite (ver caveats), entao o unico arquivo novo/deixado por esta tarefa e este RESULTS.

## Caveats de execucao (leitura obrigatoria antes de citar numeros)

- Agentes irmaos rodaram em paralelo na mesma maquina durante toda a suite: 2 servidores `dsh-blood serve` estrangeiros (pids 93865 e 93947) ficaram vivos do inicio ao fim e aparecem em todo `pgrep`, builds/testes concorrentes de outros agentes (evidencia no `pgrep` apos o step 1: `blood build`/`blood test` de outro processo). Walls carregam esse load; RSS e contagens, nao.
- A binary foi reconstruida por um agente irmao as 01:37:18, no meio dos steps 1-2 (mtime e sha mudaram de `41ac4bd2...`/2.815.616 para `0cdda100...`/2.817.664; HEAD permaneceu `b9598de`, arvore suja com edicoes irmaas em `src/agent`, `src/app/main`, gateway e tools). Steps 3-10 e as confirmacoes rodaram estaveis na binary `0cdda100...` (sha conferido antes/depois de cada confirmacao). A falha de breaking do step 2 formal (intento 362, timeout de handshake 10 s) nao se repetiu na confirmacao isolada; trato como transiente de load, nao como regressao.
- Primeira tentativa do runner morreu com exit 125 nos 10 steps (`timeout timeout`, bug do harness de execucao desta tarefa, nao dos scripts); a suite formal e o re-run corrigido. Logs completos em `/tmp/regression-logs/` (step1..step10 + confirmacoes step2/step4) e resumo em `/tmp/regression-logs/summary.txt`, fora do repo.
- Orfaos: apos cada step, o `pgrep -af out/dsh-blood` so listou os 2 `serve` estrangeiros pre-existentes (e, no step 1, processos transitórios do agente irmao). Nenhum orfao dos steps desta suite; a limpeza do density reporta `ours_alive=[]`.
- Baselines em `RESULTS-stress-2026-12-26.md` (consolidado), `RESULTS-engine-2026-12-26.md` (775 KB Phase 1; idle real Phase 4: 2,4 MB) e `RESULTS-live-2026-12-26.md` (mock PASS, sem numeros de stress), alem dos relatorios por trilha (`RESULTS-stress-density/session/tools/robustness.md`, restaurados apos os runs que os sobrescrevem).
- WSL2, cache de paginas quente, VmRSS soma paginas compartilhadas (superestima memoria unica). Mock providers nao medem latencia de modelo real.
- Nenhum codigo alterado por esta tarefa. Escrita apenas neste arquivo.
