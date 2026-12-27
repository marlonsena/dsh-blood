# REVIEW-code-5: confirmação final (0966c90) vs REVIEW-code-4

Escopo: verificação somente leitura do commit `0966c90` "Fix reviewer-4 N1/N2/N3 + mandatory disclosures" contra os achados N1–N3 e as 6 divulgações obrigatórias de `docs/REVIEW-code-4-2026-12-26.md:51-58`, mais reexecução dos testes pedidos. Este relatório é o único arquivo escrito.

## Veredito: GO condicional para tornar público (com as limitações divulgadas)

N1, N2 e N3 estão corrigidos no código, sem overclaim residual nos caminhos vivos. Não há finding novo de severity medium ou superior no diff `3c1f5f3..0966c90`. O que falta é texto, não código: duas condições de publicação na seção final (virar os textos "private/pre-proof" no ato do flip e acrescentar uma frase sobre a semântica da permissão ACP, que hoje não consta em documento nenhum). Com essas duas edições de texto feitas no commit do flip, GO sem mudança de código.

## 1. N1 (aprovação cega): fixed

- Ordem no consult em modo `client`: incrementa o id, emite o `session/update` `tool_call` e só então escreve o `session/request_permission`; falha de escrita do update nega em vez de pedir às cegas (`src/agent/agent.blood:470-489`).
- O request carrega `toolCall.title` (nome da tool) e `toolCall.rawInput` (`agent.blood:360-376`), e o update live tem o mesmo shape do replay (`agent.blood:337-351`).
- `rawInput` é populado de verdade, não decorativo: `raw_input_json` devolve os arguments verbatim quando parseiam como JSON e cai para `args_summary` truncado em 200 bytes quando não parseiam (`agent.blood:315-330,302-313`). Ressalva de precisão: como `validate_args` roda antes do consult (`agent.blood:548-558`), arguments não-JSON nunca chegam ao consult em produção; o fallback `args_summary` é exercitado pelos testes do builder (`agent.blood:1314-1317`), mas quem popula o `rawInput` real é o ramo verbatim. Não é código morto no efeito (o campo vai ao cliente), é o fallback que fica dormente a jusante da validação.
- Nenhum caminho pede permissão sem o update: o único emissor de produção de `session/request_permission` é `agent.build_permission_request` chamado em `agent.blood:483`, sempre depois do update de `agent.blood:477`. O builder mirror em `src/app/acp.blood:323-339` agora também carrega `title`/`rawInput`, mas não tem caller de produção (só o teste em `acp.blood:1263`); o loop usa a cópia do agent por design (`acp.blood:319-322`). Divergência residual baixa: o replay `acp.tool_call_line` não trunca o fallback não-JSON (`acp.blood:266-270`) onde o agent trunca em 200, e `request_permission_line` aceita o token `rawInput` sem validar. Nenhum dos dois reabre aprovação cega.

## 2. N2 (rollback da policy em erro): fixed

- `run_once_with_policy` retorna `(Result, policy)` nos dois caminhos: o corpo roda em `try`, o `catch` converte os três kinds originais para `RunError` e devolve `policy.clone()` já evoluída, sem nenhuma atribuição de clone pré-turno (`agent.blood:975-980`; tipo em `agent.blood:845-858` aprox.).
- O ACP persiste incondicionalmente: `pol = p2.clone()` antes do match Ok/Err (`acp.blood:684-708`) e `s.policy = pol.clone()` no `handle_line` (`acp.blood:911-912`), incluindo os retornos antecipados de sem-key/prompt-vazio, que partem do clone corrente sem consumir nada (`acp.blood:665-676`).
- Consequências cobertas: `next_request_id` não volta (ids `perm-<n>` monotônicos entre turnos falhos) e `stdin_buf` consumido não é re-despachado, presos pelo teste novo do agent (`agent.blood:1352-1388` aprox.) e pelo do ACP (`acp.blood:1368-1395` aprox.).
- Lacuna de evidência baixa, não de código: os dois testes novos fazem o turno falhar antes de qualquer consult (root de sessão vazio), então prendem a preservação da policy pré-avançada, não a mutação no meio do turno seguida de falha do provider. A inspeção do `try/catch` cobre esse caminho: as atribuições a `policy` dentro do `try` são o que o `catch` devolve.

## 3. N3 (default fail-open): fixed

- Default do campo é `reject_all` (`agent.blood:242-249`), com teste do struct vazio e de `consult_approval` negando (`agent.blood:1336-1349` aprox.).
- Toda rota permissiva nomeia a escolha: `dispatch_in_root` e `dispatch` chamam `agent.allow_all_policy()` com comentário explícito (`agent.blood:575-595`), `run_once` idem (`agent.blood:983-999`), e o print continua atrás da constante `PRINT_POLICY_MODE` com fallback `reject_all_policy` para qualquer outro valor (`src/app/main.blood:73-76,11-16` aprox.).
- Grep nos 12 arquivos de `src/`: nenhum caller de produção para `dispatch`/`dispatch_in_root`/`run_once` fora do próprio `agent.blood`; ACP usa `client_policy` (`acp.blood:79`), print usa a constante nomeada. `deepseek.complete` com `CancelToken {}` zerado continua existindo em transport, agora confessado como risco latente em comentário (`agent.blood:232-236`), e também não tem caller de produção (só `complete_cancellable` é usado, `agent.blood:931`). As entry points legadas seguem públicas e allow-all por nome: é footgun de API documentado no código, não allow silencioso.

## 4. Divulgações (review-4, itens 1–6) em README.md + SECURITY.md

| # review-4 | Estado | Evidência |
|---|---|---|
| 1. Permissão ACP (só `selected`+`allow-once` executa; resto nega) | parcial: código corrigido, texto ausente | Nem README nem SECURITY descrevem a semântica da permissão nem que pedido/update agora carregam título+args. README:61-67 fala de cancel/timeout/print/sandbox; SECURITY:31-41 idem. Falta 1 frase (condição abaixo). |
| 2. Janelas de cancel | carregado | SECURITY.md:31-34 (entre steps, antes do dispatch e na espera; não interrompe stream, sleep de retry nem bash). README.md:61-63 é subconjunto fiel (omite o retry sleep). |
| 3. Espera sem timeout + não pipelinar | carregado | SECURITY.md:35-37 (sem timeout até resposta ou EOF; não pipelinar, linhas alheias são descartadas). README.md:63-64 cobre só o "sem timeout". |
| 4. Print allow-all + exige key + resíduo bash | carregado | SECURITY.md:38-41 (`PRINT_POLICY_MODE` allow-all, exige `DEEPSEEK_API_KEY`, não usar com prompt não confiável) e SECURITY.md:20-25 (bash sai da raiz via `cd`/paths absolutos). README.md:64 repete o allow-all. Só não está escrito o "exit 1 antes de executar", que o código faz (`main.blood:111-118`). |
| 5. Sem sandbox + resíduo do scrub deny-list | carregado | SECURITY.md:20-25 (sem sandbox de SO, privilégios do pai) e SECURITY.md:26-30 (scrub é deny-list, segredo com nome não listado ainda chega ao bash). A lista do SECURITY omite PASSWORD, que o código também filtra (`src/tools/bash.blood:50`); subdeclara o scrub, direção inofensiva. |
| 6. Textos "private/pre-proof" atualizados no ato do público | ainda não | README.md:5-7 continua "private, pre-proof... no compatibility or performance claims", contradizendo os claims medidos de README.md:32-37 e :50-55. SECURITY.md:5-7 continua "This repository is private and pre-release". É a condição de flip abaixo. |

Claims conferidos contra `benchmarks/`, nenhum overstatement substantive:

- Startup/idle: README.md:32-37 (`--version` 1.19 ms vs 172.85 ms; ACP idle 2.4 MB/processo, 20 = 49.8 MB) bate com a tabela medida de `benchmarks/RESULTS-engine-2026-12-26.md` (seção "Update: real ACP idle measurement"), com as ressalvas WSL2/cache/baselines assimétricas declaradas em README.md:36-37.
- Compat de sessão: README.md:53-55 ("lists, stats, and reads") é literalmente o que `benchmarks/verify-session-compat.mjs` faz (list, stat com `formatStatus=current`, read dos 10 eventos em ordem), confirmado na reexecução abaixo.
- O único texto overclaim remanescente é o header velho (README.md:5-10) negando claims que o próprio documento já faz com evidência.

## 5. Reexecução (nesta revisão, env do enunciado, workdir `/home/marlon/dsh-blood`)

- `timeout 600 blood test .` → exit 0: `ok listed=0 picked=107 executed=44 passed=107 failed=0 skipped=0 refused=0 cached=63`. Os 102 do review-4 viraram 107 (+3 no agent: update builder, default reject_all, turno falho preserva policy; +2 no ACP: persistência em erro, cancel de outra sessão).
- `node benchmarks/verify-session-compat.mjs` → exit 0: `PASS: Blood v4 zstd session opened by official DSH reader`, list 1 sessão, stat `current`, read de 10 eventos seq 0..9.
- `python3 benchmarks/live_test.py --mock` → exit 0: `status: PASS`, 2 requests ao mock loopback, `tool_executed_verified: true` (`live-mock-ok`), `secret_leaked: false`, `key_present: false`. O binário `out/dsh-blood` é de 22:36:35, 19s antes do commit `0966c90` (22:36:54): build do próprio código revisado, não binário velho.

Claims do commit `0966c90`: todos confirmados.

## 6. Achados novos no diff `3c1f5f3..0966c90`

Nenhum medium ou superior. Baixos registrados: (a) `tool_call` aparece duas vezes ao cliente, live antes do consult e de novo no replay pós-turno com o mesmo id e status `in_progress` (`acp.blood:254-273,537-572`), duplicação tolerável de notificação; (b) divergências do builder mirror já citadas na seção 1; (c) lacuna de evidência dos testes de N2 já citada na seção 2. O bônus do diff (cancel escopado por sessão em `agent.blood:384-406` e `acp.blood:926-946`, com teste) fecha um dos baixos do review-4 e não introduz regressão visível.

## Condições exatas para o flip público

1. Virar os textos de estado no ato do público: README.md:5-10 (remover "private, pre-proof/not public yet/no claims" ou reconciliar com os claims medidos das linhas 32-37 e 50-55) e SECURITY.md:5-7 (remover "is private and pre-release", manter o canal de reporting).
2. Acrescentar a divulgação que falta do item 1 do review-4, agora no sentido inverso: em ACP toda tool passa por `session/request_permission` antes de executar, só `selected`+`allow-once` executa e todo o resto nega; o pedido e o `session/update` que o precede carregam nome da tool e `rawInput`, então o cliente aprova informado. Uma frase em SECURITY.md (Known posture) basta; espelhar no parágrafo de limitations do README se couber.

Cumpridas essas duas edições de texto, o restante (cancel parcial, espera sem timeout, print allow-all, sem sandbox, resíduo do deny-list) já está divulgado com fidelidade suficiente em SECURITY.md:20-44 e README.md:61-71. Sem elas, o repo público nasceria se contradizendo (condição 1) e sem declarar a semântica da aprovação que é a feature de governança do motor (condição 2).
