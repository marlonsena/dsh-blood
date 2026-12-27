# Stress test 2/4: ferramentas CLI Blood em corpora grandes vs incumbentes

Gerado em 2026-12-27T01:48:05.756481+00:00 por `benchmarks/stress_tools.py` (runs=5, warmup=2, timeout=120s/run).

## Resumo (PT-BR)

Todas as comparações produziram saída idêntica à do incumbente (hash normalizado). Sem crash nem hang.

| Tarefa | Blood (mediana) | Incumbente (mediana) | Ratio rival/blood | Igualdade |
|---|---:|---:|---:|---|
| bgrep-literal-count-200MB | bgrep 29.3 ms, RSS 6.0 MB | rg 84.5 ms, RSS 206.0 MB | 2.88x | outputs-equal |
| bgrep-iw-count-biglog | bgrep 46.7 ms, RSS 6.0 MB | rg 308.1 ms, RSS 256.1 MB | 6.60x | outputs-equal |
| bgrep-regex-files-tree | bgrep 50.0 ms, RSS 8.3 MB | rg 139.1 ms, RSS 7.8 MB | 2.78x | outputs-equal |
| bfd-blood-files-30k | bfd 8.4 ms, RSS 4.5 MB | fd 19.0 ms, RSS 9.7 MB | 2.28x | outputs-equal |
| bfd-all-files-30k | bfd 11.4 ms, RSS 4.5 MB | fd 24.5 ms, RSS 13.3 MB | 2.15x | outputs-equal |
| bjq-select-1M | bjq 1112.6 ms, RSS 4.5 MB | jq 5086.5 ms, RSS 2.4 MB | 4.57x | outputs-equal |
| bjq-heavy-transform-1M | bjq 2948.1 ms, RSS 4.7 MB | jq 12229.4 ms, RSS 2.4 MB | 4.15x | outputs-equal |
| bawk-sum-count-max-biglog | bawk 908.7 ms, RSS 3.9 MB | gawk 1912.3 ms, RSS 3.7 MB | 2.10x | outputs-equal |
| bdu-total-tree-30k | bdu 14.0 ms, RSS 3.8 MB | du 92.2 ms, RSS 1.9 MB | 6.57x | outputs-equal |

Ratio > 1 significa Blood mais rápido (rival/blood). RSS é a mediana do `Maximum resident set size` do `/usr/bin/time -v` sobre as runs medidas (warmups excluídos).

## Corpora

- big log: 262.2 MB, 2,411,000 linhas (geração 11.29s, fora das medições)
- arquivo único grande: 209.7 MB (geração 0.35s)
- NDJSON: 90.1 MB, 1,000,000 registros (geração 0.89s)
- árvore: 30,000 arquivos em 300 dirs folha, extensões .blood/.txt/.log, tamanhos 0-8 KB (geração 3.38s)
- seed fixa: 42; corpora gerados sob `/tmp/dsh-blood-stress-tools` e removidos ao final.

## Comandos por tarefa

- `bgrep-literal-count-200MB`
  - blood: `/home/marlon/.local/bin/bgrep -c NEEDLE_TOKEN /tmp/dsh-blood-stress-tools/large.txt`
  - rival: `/tmp/bloodtest/rivals/root/usr/bin/rg -c NEEDLE_TOKEN /tmp/dsh-blood-stress-tools/large.txt`
  - bgrep: tempos=[29.6, 29.34, 28.99, 29.76, 29.09]ms RSS=[5.82, 6.01, 6.02, 5.83, 5.98]MB hash=7b0d98ba3f8a
  - rg: tempos=[74.11, 72.33, 101.58, 91.35, 84.51]ms RSS=[206.09, 206.02, 205.97, 205.92, 206.09]MB hash=7b0d98ba3f8a
- `bgrep-iw-count-biglog`
  - blood: `/home/marlon/.local/bin/bgrep -i -w -c error /tmp/dsh-blood-stress-tools/big.log`
  - rival: `/tmp/bloodtest/rivals/root/usr/bin/rg -i -w -c error /tmp/dsh-blood-stress-tools/big.log`
  - bgrep: tempos=[52.44, 45.23, 50.0, 41.64, 46.72]ms RSS=[6.02, 6.05, 5.95, 6.02, 6.05]MB hash=ebea9c18cfec
  - rg: tempos=[329.26, 308.14, 266.57, 250.29, 321.09]ms RSS=[256.22, 256.11, 256.13, 256.2, 256.11]MB hash=ebea9c18cfec
- `bgrep-regex-files-tree`
  - blood: `/home/marlon/.local/bin/bgrep -l ERR[0-9]+ /tmp/dsh-blood-stress-tools/tree`
  - rival: `/tmp/bloodtest/rivals/root/usr/bin/rg -l ERR[0-9]+ /tmp/dsh-blood-stress-tools/tree`
  - bgrep: tempos=[52.41, 49.99, 48.99, 50.33, 50.03]ms RSS=[8.29, 8.29, 8.64, 8.31, 8.64]MB hash=bd92b045c8c6
  - rg: tempos=[149.35, 139.11, 139.11, 141.49, 138.29]ms RSS=[7.36, 7.82, 7.74, 7.81, 7.92]MB hash=bd92b045c8c6
- `bfd-blood-files-30k`
  - blood: `/home/marlon/.local/bin/bfd -t f -e blood .` (cwd=/tmp/dsh-blood-stress-tools/tree)
  - rival: `/tmp/bloodtest/rivals/root/usr/bin/fdfind -t f -e blood .` (cwd=/tmp/dsh-blood-stress-tools/tree)
  - bfd: tempos=[8.36, 8.32, 9.32, 9.23, 8.2]ms RSS=[4.49, 4.58, 4.5, 4.48, 4.51]MB hash=801df4babc32
  - fd: tempos=[19.43, 19.04, 18.61, 18.24, 19.74]ms RSS=[11.43, 8.22, 10.15, 9.68, 9.0]MB hash=801df4babc32
- `bfd-all-files-30k`
  - blood: `/home/marlon/.local/bin/bfd -t f .` (cwd=/tmp/dsh-blood-stress-tools/tree)
  - rival: `/tmp/bloodtest/rivals/root/usr/bin/fdfind -t f .` (cwd=/tmp/dsh-blood-stress-tools/tree)
  - bfd: tempos=[11.4, 14.8, 9.48, 11.06, 12.59]ms RSS=[4.39, 4.46, 4.64, 4.41, 4.5]MB hash=44da34cb220c
  - fd: tempos=[22.16, 25.77, 24.52, 24.99, 23.25]ms RSS=[13.3, 12.47, 13.86, 14.24, 12.93]MB hash=44da34cb220c
- `bjq-select-1M`
  - blood: `/home/marlon/.local/bin/bjq -c select(.v>500) /tmp/dsh-blood-stress-tools/data.ndjson`
  - rival: `/home/marlon/.local/bin/jq -c select(.v>500) /tmp/dsh-blood-stress-tools/data.ndjson`
  - bjq: tempos=[1249.22, 1112.58, 1137.72, 1095.8, 1111.12]ms RSS=[4.53, 4.71, 4.54, 4.37, 4.56]MB hash=6ca773d699c5
  - jq: tempos=[5064.39, 5086.46, 5216.7, 5226.7, 5013.52]ms RSS=[2.41, 2.41, 2.41, 2.41, 2.41]MB hash=6ca773d699c5
- `bjq-heavy-transform-1M`
  - blood: `/home/marlon/.local/bin/bjq -c select(.v>500) | . + {doubled:(.v*2), tag:(.name|ascii_upcase)} | del(.name) /tmp/dsh-blood-stress-tools/data.ndjson`
  - rival: `/home/marlon/.local/bin/jq -c select(.v>500) | . + {doubled:(.v*2), tag:(.name|ascii_upcase)} | del(.name) /tmp/dsh-blood-stress-tools/data.ndjson`
  - bjq: tempos=[2975.13, 2988.67, 2778.63, 2882.83, 2948.11]ms RSS=[4.7, 4.78, 4.7, 4.71, 4.75]MB hash=4cbf06a1dfb6
  - jq: tempos=[12529.19, 12252.21, 12120.31, 12229.35, 12075.77]ms RSS=[2.41, 2.41, 2.41, 2.41, 2.41]MB hash=4cbf06a1dfb6
- `bawk-sum-count-max-biglog`
  - blood: `/home/marlon/.local/bin/bawk {n=substr($5,12)+0; s+=n; c++; if(n>m)m=n; if($2=="ERROR")e++} END{print s, c, m, e} /tmp/dsh-blood-stress-tools/big.log`
  - rival: `/tmp/bloodtest/rivals/root/usr/bin/gawk {n=substr($5,12)+0; s+=n; c++; if(n>m)m=n; if($2=="ERROR")e++} END{print s, c, m, e} /tmp/dsh-blood-stress-tools/big.log`
  - bawk: tempos=[925.7, 827.77, 908.71, 908.4, 916.77]ms RSS=[3.86, 4.08, 3.89, 3.94, 3.85]MB hash=8331091b21dd
  - gawk: tempos=[2005.73, 1897.14, 1818.15, 1912.3, 2012.19]ms RSS=[3.72, 3.72, 3.64, 3.75, 3.72]MB hash=8331091b21dd
- `bdu-total-tree-30k`
  - blood: `/home/marlon/.local/bin/bdu -s /tmp/dsh-blood-stress-tools/tree`
  - rival: `/usr/bin/du -s /tmp/dsh-blood-stress-tools/tree`
  - bdu: tempos=[14.26, 14.12, 14.04, 13.13, 13.72]ms RSS=[3.93, 3.7, 3.95, 3.77, 3.73]MB hash=286e5eb94315
  - du: tempos=[92.2, 86.45, 92.78, 97.27, 87.55]ms RSS=[1.93, 1.94, 1.93, 1.93, 1.93]MB hash=286e5eb94315

## Metodologia e caveats

- Ambiente: WSL2 (Linux 6.18.33.2-microsoft-standard-WSL2), 24 threads lógicas, cache de páginas quente após o warmup. Cada ferramenta roda 2 warmups + 5 medições sob `/usr/bin/time -v`; reportamos a mediana. O tempo medido inclui o overhead constante (~1 ms) do processo `/usr/bin/time`, igual para ambos os lados.
- Efeito do page cache: após a 1ª leitura os corpora (250 MB + 200 MB + ~90 MB) estão em RAM, então as 5 runs medem CPU/IO de cache quente, não disco frio. Isso favorece igualmente os dois lados, mas esconde diferenças de acesso sequencial a frio. A árvore de 30 mil arquivos também fica quente entre runs (dentries/inodes em cache).
- Corpora gerados uma única vez e reusados entre warmups e runs (generate-once), seed fixa 42. Tempos de geração medidos à parte e excluídos das medições.
- Igualdade: SHA-256 da saída normalizada. Linhas ordenadas onde a ordem é concorrente/não determinística (bgrep -l, bfd/fd com strip de `./`); campo único exato para contagens; primeiro campo (KB) para `bdu -s` vs `du -s`, cujo restante da linha é o path (idêntico por construção, conferido no smoke).
- Timeout de 120s por run: timeout (hang) ou exit code fora de {0,1} encerra as runs daquela ferramenta na tarefa e é registrado como CRASH/TIMEOUT na tabela. Exit 1 (grep/find sem match) é tratado como saída válida.
- `bfd`/`fd` rodam com cwd na raiz da árvore e padrão `.` (ambos recusam path absoluto como pattern posicional). `bgrep -l` sem `--sort` pode emitir em ordem de threads; por isso a comparação ordena as linhas.
- RSS do `rg` nas tarefas de arquivo único/log é da ordem do tamanho do arquivo (206-256 MB), compatível com mmap do arquivo inteiro; `bgrep` lê em streaming nesses casos. Nas demais tarefas os RSS ficam entre 2 e 14 MB nos dois lados.

## Falhas

- Nenhuma. Sem crash, sem hang, sem divergência de saída.
