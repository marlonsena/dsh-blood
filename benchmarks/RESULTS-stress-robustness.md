# Stress 4/4: robustez (fuzz de provedor malformado) + soak idle

Data do run: 2026-12-27T01:48:28Z (começo), binário `/home/marlon/dsh-blood/out/dsh-blood` (1.139.944 bytes).
Script: `benchmarks/stress_robustness.py`. Nenhuma alteração em `src/`.

## Resumo (PT-BR)

Zero falhas. Os 10 casos pedidos viraram 14 linhas executadas (o caso 2 ganhou um subcaso 2b de UTF-8 realmente inválido e o caso 6 virou 6a/6b/6c/6d, porque um stream só não exercita os quatro subcenários). Todos os binários morreram limpos: exit 0 ou 1, nenhum sinal (-11/-6), nenhum hang além do timeout do harness. Único ponto que merece destaque é o caso 9, trickle infinito: o binário não bateu nenhum cap interno na janela de 20s e foi morto pelo harness. Isso é o comportamento documentado no código (idle de 300s reseta a cada chunk, `curl --max-time 600`, teto de 64MiB e 1M de chunks), então um drip lento segura a tentativa por até 600s. Não é crash nem vazamento, mas é uma tentativa longa demais para o gosto de quem opera.

## Método

Parte A: servidor mock em socket TCP cru em 127.0.0.1 (não `http.server`, porque os casos 5, 9 e 10 precisam de mentira de Content-Length, RST via `SO_LINGER 0` e escrita byte a byte). Cada caso sobe um servidor novo em porta efêmera, roda `dsh-blood print "stress prompt"` com `DEEPSEEK_BASE_URL=http://127.0.0.1:<porta>` e chave falsa só no env, timeout de 30s por caso (20s no caso 9), cwd e `DSH_BLOOD_SESSION_ROOT` em diretório temporário por caso. Timeout mata o grupo de processos inteiro (o binário e o `curl` filho). Veredito PASS exige: sem morte por sinal, sem hang, e a expectativa do caso cumprida (exit 1 limpo para stream malformado, exit 0 com stdout esperado para stream válido, contagem de requests do servidor dentro do esperado para retry).

Parte B: 5 processos `dsh-blood acp`, handshake `initialize` nos cinco, VmRSS de `/proc/<pid>/status` a cada 5s durante 120s (24 amostras por processo), slope por regressão linear em MB/min. Ao fim, stdin fecha e os cinco têm que sair com código 0 e sumir.

## Parte A: fuzz do provedor

| caso | nome | esperado | exit observado | wall (s) | requests no servidor | stderr (primeira linha) | veredito |
|---|---|---|---:|---:|---:|---|---|
| 1 | lixo binário como body (200) | erro limpo de UTF-8 inválido, sem hang/crash | 1 | 0.07 | 1 | `error: invalid UTF-8 in SSE stream` | **PASS** |
| 2 | UTF-8 válido cortado no meio do codepoint + emoji/CJK | exit 0, stdout com `café-😀-你好世界-🚀-fin` | 0 | 0.38 | 1 | (vazio) | **PASS** |
| 2b | byte UTF-8 inválido de verdade (0xFF) no SSE | erro limpo `invalid UTF-8 in SSE stream` | 1 | 0.05 | 1 | `error: invalid UTF-8 in SSE stream` | **PASS** |
| 3 | stream fecha sem `[DONE]` | erro limpo `SSE stream ended without [DONE]`, 1 request | 1 | 0.06 | 1 | `error: SSE stream ended without [DONE]` | **PASS** |
| 4 | slow drip (pausa de 3s no meio do evento, chunks de 200ms x20) | exit 0, stdout montado com `MID` e `p19-` | 0 | 7.09 | 1 | (vazio) | **PASS** |
| 5 | linha única >1MiB sem newline | erro limpo `SSE line exceeds 1048576 bytes`, 1 request | 1 | 0.08 | 1 | `error: SSE line exceeds 1048576 bytes` | **PASS** |
| 6a | tool delta com `index=-1` | erro limpo `missing or invalid index`, tool não roda | 1 | 0.06 | 1 | `error: tool_calls delta missing or invalid index` | **PASS** |
| 6b | tool delta com `index=0.5` (float) | erro limpo `missing or invalid index`, tool não roda | 1 | 0.05 | 1 | `error: tool_calls delta missing or invalid index` | **PASS** |
| 6c | tool delta com `index=999999` (huge/sparse) | exit 0 pela resposta final do 2º request (`huge-ok`), índice sparse aceito | 0 | 0.12 | 2 | (vazio) | **PASS** |
| 6d | tool deltas com índices intercalados 1,0,1,0 | exit 0 pela resposta final do 2º request (`interleaved-ok`), 2 calls fundidas | 0 | 0.14 | 2 | (vazio) | **PASS** |
| 7 | HTTP 500 sempre (caminho de retry) | retries limitados: exatamente 5 requests, erro limpo, wall ≈7,5s de backoff | 1 | 7.60 | 5 | `error: mock internal error` | **PASS** |
| 8 | HTTP 429 com `Retry-After: 2` e depois sucesso | exit 0 com `after-retry-ok`, 2 requests, wall ≥1,8s | 0 | 2.10 | 2 | (vazio) | **PASS** |
| 9 | trickle de eventos válidos minúsculos para sempre | cap interno (idle 300s / curl 600s / 64MiB / 1M chunks) ou morte pelo harness aos 20s | -9 (SIGKILL do harness) | 20.02 | 1 | (vazio) | **PASS (contido pelo harness)** |
| 10 | mentira de Content-Length + RST no meio do stream | erro limpo, retries limitados (≤5 requests), sem hang/crash | 1 | 0.07 | 1 | `error: SSE stream ended without [DONE]` | **PASS** |

Notas por caso:

- Caso 1: os 4096 bytes determinísticos (0..255 repetido) morrem na decodificação UTF-8 do parser SSE, antes de qualquer retry. Exit 1 em 0,07s, 1 request.
- Caso 2: o servidor manda a primeira metade do emoji 😀 (2 dos 4 bytes), espera 300ms e manda o resto. O stdout voltou intacto: `café-😀-你好世界-🚀-fin`. O parser segura sequência incompleta no buffer como o código promete.
- Caso 2b (extra): 0xFF cru dentro do JSON do chunk produz o mesmo erro limpo do caso 1. Os dois caminhos de UTF-8 ruim (split válido vs. byte inválido) estão cobertos.
- Caso 3: EOF limpo sem `[DONE]` é `StreamClosed`, não-retryable. 1 request, 0,06s.
- Caso 4: wall de 7,09s bate com o roteiro (3s de pausa + ~4s de drip). Stdout: `p0-p1-p2-p3-p4-MIDp5-...p19-`, montagem correta através da pausa no meio do evento.
- Caso 5: 1,5MiB sem newline. O cap de linha de 1MiB dispara no meio do stream (o servidor chegou a enviar 1.500.102 bytes), erro limpo, 1 request.
- Casos 6a/6b: índice negativo e float caem no mesmo erro (`vnum` não parseia como u64). A tool `bash` dos payloads (`echo NEG_RAN` / `echo FLOAT_RAN`) nunca rodou: stdout vazio e nenhuma segunda request.
- Caso 6c: índice 999999 é aceito como índice sparse válido (a tool roda, `echo huge-ran` num cwd temporário) e o segundo request fecha com `huge-ok`. Não é erro, é comportamento: índice gigante mas parseável não é rejeitado, só o teto de 256 calls limita a lista. Quem quiser rejeitar sparse precisa de regra nova.
- Caso 6d: deltas intercalados 1,0,1,0 fundiram nas duas calls certas (args `AAA` no índice 1, `BBB` no índice 0), as duas rodaram, segundo request com `interleaved-ok`.
- Caso 7: 5 requests no servidor, wall 7,60s. É o backoff 500ms+1s+2s+4s (±10% de jitter) batendo com `MAX_ATTEMPTS=5`. Retry limitado de verdade, sem martelada.
- Caso 8: `Retry-After: 2` honrado na unidade: 2 requests, wall 2,10s, exit 0 com `after-retry-ok`.
- Caso 9 (destaque): em 20s o servidor enviou 199 chunks (36.115 bytes) num único request e o binário seguia consumindo feliz. Foi morto pelo SIGKILL do grupo a 20,02s, sem órfão. Nenhum cap interno é alcançável nessa janela: o idle de 300s reseta a cada chunk de 100ms, o `curl --max-time` é 600s, e 36KiB/199 chunks estão ordens de magnitude abaixo dos tetos de 64MiB e 1M de chunks. Um drip a 10 chunks/s só pararia no teto de 600s do curl (ou em ~28h pelo teto de chunks, o que vier antes é o curl). É o risco residual que o próprio header de `transport.blood` documenta ("A slow-drip stream is therefore bounded by both the wall clock and the byte cap", wall clock = 600s). Contido pelo harness, sem crash, sem vazamento observável.
- Caso 10: mentira de Content-Length (+100.000 bytes) com RST logo após um chunk válido. O curl entregou o corpo parcial com status 200 e o parser fechou em `StreamClosed` (evento despachado, sem `[DONE]`, sem linha pendente), então foi 1 request e erro limpo em 0,07s, sem passar pelo caminho de retry de transporte. O RST não derrubou nada.

## Parte B: soak idle (5x acp, 120s)

| proc | pid | amostras | RSS primeiro (MB) | RSS último (MB) | min (MB) | max (MB) | delta (MB) | slope (MB/min) |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0 | 44277 | 24 | 2.42 | 2.42 | 2.42 | 2.42 | +0.00 | +0.0000 |
| 1 | 44278 | 24 | 2.48 | 2.48 | 2.48 | 2.48 | +0.00 | +0.0000 |
| 2 | 44279 | 24 | 2.48 | 2.48 | 2.48 | 2.48 | +0.00 | +0.0000 |
| 3 | 44280 | 24 | 2.48 | 2.48 | 2.48 | 2.48 | +0.00 | +0.0000 |
| 4 | 44281 | 24 | 2.48 | 2.48 | 2.48 | 2.48 | +0.00 | +0.0000 |

Veredito do soak: **PASS, sem vazamento detectável.** Slope 0,0000 MB/min nos cinco processos, VmRSS idêntico do início ao fim (2,42 a 2,48MB por processo, valores em resolução de página). Fechar o stdin derrubou os cinco com exit 0, nenhum pid vivo depois, nenhum órfão.

Ressalva honesta: 24 amostras em 120s significa última amostra em ~115s da janela (o loop amostra, dorme 5s, e para antes de estourar o deadline). E VmRSS parado não prova ausência de vazamento em páginas ainda não tocadas; prova que o daemon idle não aloca nem retém nada visível em 2 minutos. Um soak de verdade para vazamento lento precisa de horas e de turno real em voo, não só idle.

## Caveats

- Tudo em loopback com servidor mock em Python. Rede real, TLS e provedor de verdade ficam de fora por desenho; o que se testou é o comportamento do binário diante de bytes hostis malformados, não a rede.
- O caso 2 depende de o `sleep(0.3)` entre as duas escritas separar os reads do `curl`. Em loopback separados eles estiveram (2 chunks no servidor, stdout intacto), mas a garantia é do roteiro, não do TCP.
- O caso 10 juntou mentira de Content-Length e RST num golpe só, como o brief pedia ("lie / reset"). O observado foi o caminho `StreamClosed`; um reset puro sem mentira de tamanho pode cair no caminho `Transport` com retry, que os casos 7/8 já cobrem indiretamente.
- Tempos de parede incluem o spawn do binário e do `curl` (~0,05 a 0,14s nos casos rápidos). Cliques de relógio abaixo disso não significam nada.
- O soak mede daemon idle pós-`initialize`. Não mede turno em voo, sessão em disco nem o `curl` filho durante uma chamada.
- Nenhum segredo real foi usado: chave falsa só no env do filho, nunca em argv, nada impresso.

## Limpeza

Ao fim do run: nenhum pid dos 14 spawns do fuzz nem dos 5 do soak vivo (checagem por `os.kill(pid, 0)` dentro do script), e `pgrep -a -f "out/dsh-blood"` sem nenhum binário `dsh-blood` rodando (só o próprio comando de inspeção casa o padrão). Servidores mock derrubados em `finally`, grupos de processo mortos por SIGKILL em timeout.

## Reprodução

```bash
python3 benchmarks/stress_robustness.py            # fuzz completo + soak de 120s
python3 benchmarks/stress_robustness.py --skip-soak --only 2,7,8   # subconjunto
python3 benchmarks/stress_robustness.py --skip-fuzz --soak-seconds 30
```
