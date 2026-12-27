# Perf session: antes/depois (2026-12-27)

HEAD base `806d87f`. Veredito em 1 frase: o custo por turno era leitura completa repetida (RSS +51,1 MB, mediana 0,258 s); depois das correcoes, RSS +6 a 8 MB e mediana 0,109 s em 200 turnos, com `blood test` 361/361.

## Perfil (antes, arquivo de teste com 2000 eventos, 287.715 bytes comprimidos, 2001 linhas)

Medido em teste Blood temporario (removido apos a coleta), tempos de 20 repeticoes:

| operacao | x20 | por chamada |
|---|---:|---:|
| `session.open_append` (recovery scan) | 2736 ms | ~137 ms |
| `session.read_lines` | 2379 ms | ~119 ms |
| `session.fold_lines` | 1784 ms | ~89 ms |
| decode zstd cru (referencia) | 592 ms | ~30 ms |

Leitura do perfil: o decode cru e a parte barata. O custo estava nas copias em loop Blood byte a byte (`read_lines` copia o plain inteiro para `Bytes`; o scan antigo copiava cada frame byte a byte e criava um `Decoder` por frame) e na retencao: cada turno fazia ate 4 leituras completas (contagem de linhas no ACP, recovery no `open_append`, derivacao no agent, replay no ACP), cada uma retendo linhas + valores JSON + entries clonadas. O `stdin_buf` do ACP foi descartado como causa: ele e reconstruido so com o resto nao consumido a cada dispatch.

Bug encontrado no caminho: o parse do `seq` no recovery cortava o primeiro digito (`at + 7` num marcador de 6 chars), entao a prova rapida por frame falhava sempre e caia no decode completo. Corrigido para `at + 6`.

## Depois

| metrica | antes (regressao) | depois | meta |
|---|---:|---:|---|
| `open_append` por chamada (arquivo de 2001 frames) | ~137 ms | ~4,5 ms (x20 = 89 ms) | - |
| `zstd_good_prefix` (walk + verify do ultimo frame) | incluso acima | ~0,7 ms (x20 = 14 ms) | - |
| scan so de headers (referencia) | - | ~0,45 ms (x20 = 9 ms) | - |
| RSS stress_session (200 turnos) | 3,11 -> 54,21 MB (+51,1 MB) | +6,19 MB e +7,78 MB (2 runs) | < 15 MB |
| mediana por turno | 0,258 s | 0,1085 s | < 0,15 s |
| p95 por turno | 0,4269 s | 0,1564 s | - |
| tempo total do loop | 53,263 s | 21,767 s | - |

Verificacoes: `blood check .` ok; `blood test .` 361/361 (358 anteriores + 3 novos); `stress_session.py` MAIN PASS (limite duro do script: crescimento 30 MB); `stress_acp_cancel.py` PASS; `smoke_gateway.py` SMOKE PASS; `verify-session-compat.mjs` PASS. O veredito CORRUPT do stress_session segue FAIL/NOT-EXERCISED como no baseline (nenhum entrypoint recupera arquivo truncado de outra sessao; nao mudou).

## O que mudou

- Recovery sem descompressao (`src/session/session.blood`): `zstd_good_prefix` anda so com headers (`scan_frame`, skip por tamanho de bloco), descompacta e verifica (checksum) somente o ultimo frame, andando para tras enquanto frames finais falham. O `seq` retoma do campo `seq` do ultimo frame quando o invariante um frame por linha e provado (`seq == indice do frame - 1`); qualquer outro formato cai no decode completo antigo. Tradeoff documentado no codigo: corrupcao de payload no MEIO do arquivo nao e pega pelo append-open (o leitor oficial pega na leitura); cauda rasgada, o caso do crash, continua truncada igual (testes de torn-tail verdes).
- Leitura em streaming: `session.LineCursor` anda frame a frame decodificando em lotes de ate 64 frames com um so `Decoder` (criar um decoder por frame custava ~100 ms por turno no fim; a primeira versao do cursor reproduziu isso e a mediana ficou em 0,195 s, o lote derrubou para 0,109 s). `session.read_lines_from_byte` le so o sufixo a partir de um limite de frame (frames pulados nao sao descompactados), com fallback para o arquivo inteiro quando o offset nao e mais fronteira. `session.fold_one_line` em `projection.blood` expoe o fold de uma linha para quem anda em streaming.
- ACP (`src/app/acp.blood`): o cursor de replay virou (offset em bytes, ultimo seq) via stat + walk de headers, sem decodificar o arquivo so para contar linhas. O replay le so o sufixo do prompt atual; fallback filtra por `seq > anterior`.
- Agent (`src/agent/agent.blood`): a derivacao de plan/goal em turnos anexados anda pelo cursor, filtra `tool/result` por substring antes de parsear e retem so a entry corrente mais os dois estados derivados (ambos sao last-machine-line-wins; uma sonda com estado sentinela preserva a semantica exata do fold em lote).
- Gateway (`src/gateway/gateway.blood`): o tail de `session/follow` guarda `byte_offset` no stream e cada poll le so o sufixo; offset invalido (truncamento) reseta para o EOF novo com o filtro por seq evitando reenvio.

## Custos O(n) por turno que restam

- A derivacao plan/goal ainda varre o historico inteiro a cada turno anexado: IO e inflate O(n), memoria O(lote + maior frame + arquivo comprimido). Quem sabe parar cedo e quem varrer de tras para frente a partir do EOF; nao implementado, fica como proxima alavanca se a mediana voltar a subir.
- O `open_append` ainda le o arquivo comprimido inteiro (memoria O(comprimido)) para andar os headers. Sem `read_at` de header nao ha como saber o tamanho do ultimo frame sem ler o arquivo; o custo hoje e ~0,7 ms em 2000 frames.
- Leitores frios seguem em lote O(n) de memoria por desenho: titulo em `session/list`, `scan_sessions`/`session/page`/`session/prompt` (contagem de turnos) no gateway e `session_query`. Nao estao no caminho quente medido pelo stress.
- Um `fsync` por batch gravado continua: e o contrato de durabilidade do formato, nao foi tocado.
