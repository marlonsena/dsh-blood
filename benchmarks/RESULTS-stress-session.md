# Stress 3/4 - session writer sob carga sustentada (mock, 200 turnos)

Gerado em 2026-12-27T08:59:24.632743+00:00 por `benchmarks/stress_session.py` (saida reproduzivel; rode o script para regenerar).

## Resumo (PT-BR)

- Veredito principal: **PASS**. Corrupcao/recuperacao: **FAIL/NOT-EXERCISED (truncated file not recovered via binary entrypoint)**.
- 200/200 turnos concluidos na mesma sessao ACP, erros=0, timeouts=0, exit do binario=0.
- Tempo total 17.452 s; por turno mediana 0.0879 s, p95 0.1259 s, min 0.0463 s, max 0.1387 s.
- Sessao no disco: 1 arquivos `session.v4.jsonl.zstd`, 1.855 MB no total, 2001 eventos (linhas zstd menos 1 header/arquivo).
- Leitor oficial DSH: list=1, eventos lidos=2001, tempo de leitura=188 ms, seq contigua em todos=True.
- RSS do processo: inicio 0.79 MB, fim 8.56 MB, crescimento 7.77 MB (limite do teste: 30.0 MB). Amostras a cada 20 turnos na tabela abaixo.
- Mock: 302 requisicoes HTTP ao servidor SSE local (turnos tool = 2 requisicoes, plain = 1), permissoes `allow-once` respondidas=100.
- Ponto que merece atencao: cada prompt ACP grava um arquivo de sessao proprio (`<sessionId>-p<n>`, via `session.open` CreateNew), nao um arquivo unico crescente. E o teste de recuperacao mostra que truncar a cauda nao e reparado pelos entrypoints do binario (ver secao de corrupcao). O writer tem `open_append` com recuperacao, mas nenhum entrypoint CLI/ACP chama esse caminho hoje.

## Numeros

| Metrica | Valor |
|---|---|
| Turnos pedidos / concluidos | 200 / 200 |
| Tempo total (loop) | 17.452 s |
| Mediana por turno | 0.0879 s |
| p95 por turno | 0.1259 s |
| Min / max por turno | 0.0463 s / 0.1387 s |
| Erros / timeouts | 0 / 0 |
| Stop reasons | {"end_turn": 200} |
| Arquivos de sessao | 1 |
| Tamanho total | 1854897 bytes (1.855 MB) |
| Linhas zstd (incl. headers) | 2002 |
| Eventos (excl. headers) | 2001 |
| Leitor oficial: sessoes listadas | 1 |
| Leitor oficial: eventos lidos | 2001 |
| Leitor oficial: tempo de leitura | 188 ms |
| RSS inicio / fim / crescimento | 0.79 MB / 8.56 MB / 7.77 MB |
| Requisicoes ao mock | 302 |
| Permissoes allow-once | 100 |
| Exit code do binario (loop principal) | 0 |

### Amostras de RSS (VmRSS, /proc/<pid>/status)

| Quando | RSS |
|---|---:|
| turn 0 | 0.79 MB |
| turn 20 | 5.78 MB |
| turn 40 | 6.06 MB |
| turn 60 | 6.27 MB |
| turn 80 | 7.5 MB |
| turn 100 | 7.68 MB |
| turn 120 | 7.85 MB |
| turn 140 | 8.03 MB |
| turn 160 | 8.21 MB |
| turn 180 | 8.38 MB |
| turn 200 | 8.56 MB |

## Checks (loop principal)

| Check | Resultado |
|---|---|
| all_turns_completed | PASS |
| zero_errors_timeouts | PASS |
| binary_exit_0 | PASS |
| tool_turns_executed | PASS |
| official_list_matches_files | PASS |
| official_seq_contiguous_all | PASS |
| official_no_torn_tail_main | PASS |
| rss_growth_le_limit | PASS |

## Leitor oficial (JsonlSessionPersistence instalado)

- Pacote: `/home/marlon/.nvm/versions/node/v26.15.1/lib/node_modules/@deepseek-ai/dsh` (mesma fiacao de `benchmarks/verify-session-compat.mjs`: `dsh-session-persistence-jsonl` + `cordis`).
- Root aberto: `/tmp/dsh-blood-stress-session/sessions`.
- list()=1 sessoes; cada sessao foi aberta com stat()+open('read')+read(), seq conferido 0..n-1.
- Tipos de evento observados (primeira sessao): ["turn/start", "step/start", "system/message", "user/message", "request/header", "assistant/message", "tool/call", "tool/result", "step/end", "turn/end"].

## Teste de corrupcao (cauda truncada)

Metodo: copia do root para `/tmp/dsh-blood-stress-session-corrupt/sessions`, truncar 100 bytes do arquivo do ultimo turno (`s-211350-31328064736733-c58cb82dd5d36e6a`), leitura oficial, 1 prompt extra pelo binario contra a copia, nova leitura oficial. Veredito: **FAIL/NOT-EXERCISED (truncated file not recovered via binary entrypoint)**.

| Etapa | Resultado |
|---|---|
| Tamanho original | 1854897 bytes |
| Apos truncar 100 bytes | 1854797 bytes |
| Leitor oficial no arquivo truncado (antes) | events=2000 seq_ok=True formatStatus=current error=None |
| Prompt extra pelo binario | concluidos=1 erros=[] |
| Bytes do arquivo truncado apos prompt extra | 1854797 (recuperado/acrescentado: False) |
| Leitor oficial no arquivo truncado (depois) | events=2000 seq_ok=True formatStatus=current error=None |
| Leitor oficial root completo apos prompt extra | list=2 sessoes, 2 legiveis seq-ok de 2 tentadas |

Detalhe do truncamento: o leitor oficial pode nao levantar erro nesse arquivo truncado; ele devolve o prefixo legivel (seq contigua, formatStatus=current), ou seja, eventos do fim podem sumir em silencio em vez de a leitura falhar (conferir linhas da tabela acima). O prompt extra contra a copia cria sessao nova legivel e nao toca no arquivo truncado se os bytes dele nao mudarem (conferir tabela).

Leitura tecnica: o caminho de recuperacao existe na biblioteca do writer (`session.open_append` em `src/session/session.blood` varre ate o ultimo frame/linha completa, trunca a cauda rasgada e retoma a seq), mas os entrypoints atuais (`print` e ACP) sempre abrem sessao nova com `session.open` (CreateNew) e ids novos; `session/resume` do ACP so vale para sessoes criadas na mesma conexao (memoria). Por isso o arquivo truncado fica orfao: nao envenena escritas novas (a sessao extra le OK no root completo), mas tambem nao e reparado. Nao e um bug do loop de 200 turnos; e uma lacuna de cobertura entre writer e entrypoint, registrada aqui como FAIL/NOT-EXERCISED para esse check especifico.

## Metodo

1. Servidor SSE mock local em 127.0.0.1 (padrao de `benchmarks/live_test.py --mock`): turnos pares texto puro, turnos impares tool call `bash echo tick-<n>` + turno final apos o resultado. Eventos SSE corretos com `data: [DONE]`, delay zero.
2. Binario real `dsh-blood acp`: initialize, session/new uma vez, 200 session/prompt sequenciais na mesma sessao ACP. Cliente responde `session/request_permission` com `allow-once` durante runadas com tool. Timing por turno ate a linha de resultado do prompt; RSS a cada 20 turnos.
3. Fechamento: session/close + EOF no stdin; exit code registrado.
4. Arquivos: soma de bytes sob o root; eventos contados com `zstd -dc` (binario do sistema, sem pip install), linhas menos header.
5. Verificacao oficial: script node temporario em /tmp importando o `JsonlSessionPersistence` instalado; list/stat/read de todas as sessoes, contagem de eventos, tempo de leitura, seq 0..n-1.
6. Corrupcao: copia + truncate de 100 bytes + leitura oficial + 1 turno extra pelo binario contra a copia + releitura.

Ambiente do filho: `DEEPSEEK_BASE_URL=http://127.0.0.1:<porta>`, `DSH_BLOOD_MODEL=mock`, `DSH_BLOOD_SESSION_ROOT=/tmp/dsh-blood-stress-session/sessions`, chave falsa de mock (nunca impressa). Binario: `/home/marlon/dsh-blood/out/dsh-blood` (2843136 bytes). Maquina: Linux-6.18.33.2-microsoft-standard-WSL2-x86_64-with-glibc2.39.

## Caveats

- Carga e mock com delay zero: mede custo de writer/processo/loop, nao latencia de rede nem de modelo real. Se maximo por turno destoa muito do p95, tratar como outlier unico (provavel custo frio pontual de spawn) e nao como tendencia.
- No teste de corrupcao, o leitor oficial tolera a cauda cortada e devolve so o prefixo (ultimo evento perdido em silencio); "sem erro de leitura" nao significa "arquivo integro".
- Cada prompt ACP e uma run nova com arquivo de sessao proprio (`<sessionId>-p<n>`); "sessao unica" aqui e a sessao ACP, e o crescimento medido e a soma dos arquivos sob o root. Um arquivo unico de 200 turnos nao foi exercitado pelo entrypoint ACP atual.
- RSS e VmRSS (WSL2), nao PSS; inclui paginas compartilhadas. Crescimento pequeno nao prova ausencia de vazamento em outros caminhos (ex.: historico nao carregado entre prompts no modo atual).
- O teste de corrupcao trunca exatamente 100 bytes do fim; outros tamanhos de rasgo (frame parcial maior, header danificado) seguem a mesma logica de varredura do writer, mas nao foram exercitados via binario porque o entrypoint nao reabre o arquivo.
- `zstd -dc` em arquivo truncado falha por construcao; a contagem de eventos acima usa somente o root integro do loop principal.
