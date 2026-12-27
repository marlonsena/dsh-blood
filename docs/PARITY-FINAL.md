# PARITY-FINAL: auditoria final de paridade motor (DSH upstream vs Blood)

Data: 2026-12-27. Commit auditado: `46fa195492a1fdc72fd4dea539d4b0ef68745ae6`.
Baseline: `docs/GAP-MOTOR.md` seções 2.1-2.16 + plano de fases (seção 3), mais os itens do objetivo
(context/compaction, goals/plan/todo/hooks/skills, terminal PTY+LSP, web, subagents+jobs+schedule,
multi-provider, credentials seam, Typert/GUI, sandbox seam). Método: cada afirmação verificada em
código `src/**/*.blood` (arquivo:linha), não em doc/comentário de intenção. Comentários só contam
quando descrevem comportamento que o código ao lado implementa.

Vereditos: DONE = paridade comportamental; PARTIAL = subconjunto usável; MISSING = ausente;
DIVERGED-BY-DESIGN = divergência deliberada e documentada no código.

## Verificação executada

- `blood check .` -> `ok: check` (exit 0).
- `timeout 900 blood test .` (env LLVM 18 conforme instrução) -> exit 0:
  `listed=0 picked=413 executed=178 passed=413 failed=0 skipped=0 refused=0 cached=235`.
  Nota: 413 testes aprovados no total reportado; 235 vieram de cache, 178 executados nesta rodada.
- `node benchmarks/verify-session-compat.mjs` -> PASS: sessão v4 zstd do Blood aberta pelo reader
  oficial do DSH (`picked=1 passed=1`, exit 0).
- `python3 benchmarks/smoke_gateway.py` -> PASS (SMOKE PASS, exit 0): boot injetado, assets,
  confinamento de traversal/symlink, unary session/*, WebSocket ping/pong/heartbeat, aprovações
  via mailbox e todo o bloco de token/cookie/Bearer.
- Total de código: 46.292 linhas em `src/**/*.blood` (inclui testes inline).

## 2.1 context + compaction -> PARTIAL (0,65)

Presente e verificado:

- Instruções: `context.load_instructions` (`src/context/context.blood:218`) descobre, por diretório
  da raiz até o cwd, `AGENTS.md`, `CLAUDE.md` e `.dsh-blood/instructions.md`
  (`src/context/context.blood:224-226`), nearest-last, cap total de 32KB com marcador de
  truncamento (`src/context/context.blood:14,21`). Renderização em `# Project instructions`
  (`src/context/context.blood:266`), logada como conteúdo do `system/message` (o loop monta
  `system_text` via `context.build_system_context` antes do primeiro provider call).
- Estimador de tokens `ceil(bytes/4)` (`src/context/context.blood:30`) e budget guard com constante
  `TOKEN_BUDGET=200000` (`src/context/context.blood:16`), aplicado no loop em
  `src/agent/agent.blood:4261`.
- Compaction: threshold e decisão em `src/context/compaction.blood:56,62`; prompt de resumo limitado
  (`build_summary_prompt`, `src/context/compaction.blood:115`); aplicação em memória
  (`apply_summary`, `src/context/compaction.blood:180`); payload v4 validado (`summary_data`,
  `src/context/compaction.blood:211`). No loop: chamada ao provider com UMA chamada de resumo
  (`src/agent/agent.blood:4190-4207`), config com `max_tokens=SUMMARY_MAX_TOKENS`
  (`src/agent/agent.blood:4200`), trio `compaction/start|summary|end` logado
  (`src/agent/agent.blood:4216`), fallback para truncamento por budget em falha
  (`src/agent/agent.blood:4221`).

Parcial/subtilezas confirmadas:

- **Limite da chamada de resumo não é configurável**: `SUMMARY_MAX_TOKENS=2048` é constante
  (`src/context/compaction.blood:27`), sem knob em settings.
- **Threshold não é configurável**: `DEFAULT_COMPACT_THRESHOLD=150000` é constante
  (`src/context/compaction.blood:23`) usada direto no loop (`src/agent/agent.blood:4190`); nenhum
  campo de compaction existe em `src/settings/settings.blood`.
- **Fontes de instrução do upstream além das três do Blood**: upstream
  (`packages/context/agent-instructions/src/config.ts:12-13`) usa candidatos `AGENTS.md`/`CLAUDE.md`
  **mais overlays locais** `AGENTS.local.md`/`CLAUDE.local.md`, **mais o global do usuário**
  `$DSH_HOME/AGENTS.md` (`files.ts:520`, `config.ts:19`), com dedup por conteúdo trimado entre
  irmãos, marcador de raiz por `.git` e reconciliação mid-session (arquivo nested/mudado/removido
  entra na inbox). Nada disso existe no Blood: sem `.local`, sem global, sem dedup, sem reconciliação.
- **Time-context ausente**: upstream injeta timestamp por turno com request-zone
  (`packages/context/time-context/src/index.ts:104`); no Blood não há bloco de tempo no system text.
- **file-reference/session-reference/tmux-context ausentes**: nenhum código em `src/context/` ou
  `src/agent/` para `@file`, referência a sessão ou contexto tmux.
- **Pruner dedicado ausente**: a truncagem é o `apply_token_budget` genérico em memória; não há o
  plugin `compaction-tool-result-pruner` nem o comando `/compact` como tal.

## 2.2 goal + plan + todo -> PARTIAL (0,85)

Presente e verificado:

- Todo: spec `todo` em `src/tools/todo.blood:319`, dispatch no loop.
- Plan: specs `enter_plan`/`propose_plan`/`exit_plan` (`src/tools/plan.blood:284,293,302`), gate
  read-only no dispatch (`src/agent/agent.blood:2517-2522`, `plan.allows` em
  `src/tools/plan.blood:209`).
- Goal: máquina de estados completa em `src/tools/goal.blood`, incluindo throttle de bloqueio
  (`block_goal_with_threshold`, `src/tools/goal.blood:230`), cap de rounds com transição para
  `blocked` (`src/tools/goal.blood:190`).
- **paused/clear/resume estão ligados no dispatch** (não são só funções): arms `goal_pause`,
  `goal_resume`, `goal_clear` em `src/agent/agent.blood:2760-2775`, com specs registradas
  (`src/tools/goal.blood:602,611,620`) e teste de dispatch ponta a ponta
  (`src/agent/agent.blood:6702,6716,6726`).
- **Resume a partir de blocked funciona**: `resume_goal` aceita `paused|blocked`
  (`src/tools/goal.blood:255`), exceto quando o budget de rounds acabou (`rounds >= max_rounds`
  rejeita, `src/tools/goal.blood:257`); `clear_goal` volta qualquer estado a `none`
  (`src/tools/goal.blood:267`).
- **Loop reminder para paused: corretamente NÃO dispara.** `goal.system_reminder` retorna vazio
  para none/paused/complete/blocked e só injeta para `active`
  (`src/tools/goal.blood:355-367`, teste em `src/tools/goal.blood:796`); a injeção no loop está em
  `src/agent/agent.blood:4272`.

Parcial/subtilezas:

- O reminder **não é logado**: é splice em memória no `messages[0]` do turno, no máximo 1x/turno
  (`src/agent/agent.blood:4267-4272` declara a limitação); o bump de `record_round` também é só em
  memória (`src/agent/agent.blood:4054-4075`). Casa com o princípio model-visible-implies-logged de
  forma imperfeita: o texto chega ao modelo sem evento correspondente no log.
- Sem `goal edit` (upstream tem create/edit/pause/resume/complete/clear no serviço de goal) e sem
  comando `/goal` no lado motor; o driver de rounds é o reminder + `record_round`, não um
  round-driver dedicado.

## 2.3 hooks -> PARTIAL (0,80)

Todos os eventos do subset Claude Code estão **ligados no loop**, não só definidos em
`src/hooks/hooks.blood`:

- `SessionStart`: `src/agent/agent.blood:3970` (additionalContext entra no system text logado).
- `UserPromptSubmit`: `src/agent/agent.blood:4017`, bloqueio falha o turno antes do provider
  (`src/agent/agent.blood:4020`, teste `:5668`).
- `Stop`: `src/agent/agent.blood:4325`, com continuações limitadas
  (`MAX_STOP_CONTINUATIONS`, `src/agent/agent.blood:8-11`) e aceitação após o bound (`:4342`).
- `SubagentStart`/`SubagentStop`: `src/agent/agent.blood:1928,1947` dentro de `run_child_turn`.
- `PreToolUse` externo: `src/agent/agent.blood:2560-2576` (fail-closed); `PostToolUse`:
  `src/agent/agent.blood:3112` (append-only no resultado). Payloads em
  `src/hooks/hooks.blood:203-228`; runners em `src/hooks/hooks.blood:686,727,785`.
- Hooks internos de dispatch (seam da fase 0) coexistem: `src/agent/agent.blood:606-621`.

Parcial/subtilezas:

- **Só existe a bridge Claude Code** (`src/hooks/hooks.blood:2-4` declara "full Claude Code
  protocol subset"); a bridge Codex do upstream não tem nenhum código (grep `codex` em
  `src/hooks/` e nos settings: zero).
- Fontes de `SessionStart` `resume`/`clear`/`compact` nunca disparam (`src/hooks/hooks.blood:170-171`);
  só `startup`.
- `SubagentStop` com block é ignorado em v1, vira nota no texto final (`src/agent/agent.blood:1951`).
- `PostToolUse` com `continue:false` não bloqueia nada retrofitado (`src/hooks/hooks.blood:44-45`).

## 2.4 skill -> DONE (0,90)

Verificado ponta a ponta:

- Descoberta por raiz mais próxima com precedência nearest-wins e fallback `~/.dsh-blood/skills`
  (`src/skills/skills.blood:257-296`, `discover_from`/`discover`).
- Listagem nome+descrição no contexto do sistema (`src/context/context.blood` renderiza a seção
  Available skills com cap de 4096 bytes, `:20,308-331`) e teste de que, sem skills, o texto fica
  byte-idêntico ao de só-instruções (`src/context/context.blood:511`).
- Tool `skill` com spec (`src/skills/skills.blood:407-411`) **e dispatch real**:
  arm `"skill"` em `src/agent/agent.blood:2717` chama `skills.run_arguments_at(root, HOME, args)`.
  Body com frontmatter removido, cap de 64KB (`src/skills/skills.blood:334`), nome desconhecido
  retorna erro listando disponíveis (`src/skills/skills.blood:326`).

Divergência menor (por isso 0,90 e não 1,0): raízes são fixas em `.dsh-blood/skills` subindo do
cwd; upstream usa lista de raízes configurável via settings/preset. Sem knob de raízes no Blood.

## 2.5 terminal -> PARTIAL (0,70)

Presente e verificado:

- Tools `terminal_create/write/read/kill/list/resize` com specs (`src/tools/terminal.blood:1016-1047`)
  e dispatch dedicado (`src/agent/agent.blood:2636-2643`).
- **Resize funciona**, mas via injeção de `stty cols/rows` no shell, não via ioctl de PTY:
  `do_resize` em `src/tools/terminal.blood:558,579`, token de confirmação não vaza no resultado
  (teste `src/tools/terminal.blood:1176-1184`).

Parcial/subtilezas:

- **PTY por utilitário `script`, com limitações declaradas no código**: o header documenta que
  `pkg/pty` do Blood não é acessível a não-root (capabilities root-only), então o caminho é
  `script -q -c` via pipes quando `script` está no PATH (`src/tools/terminal.blood:26-35,500-514`).
  Fallback sem `script` = bash em pipes **sem PTY** (`src/tools/terminal.blood:34-35`). BSD `script`
  (macOS) sem `-c` degrada para invocação alternativa (`src/tools/terminal.blood:472-475,505-514`).
  Não há resize de janela real de PTY nem alocação própria.
- **Registry morre no fim do turno (loop-owned, não server-owned)**: `terms` nasce vazio dentro de
  `run_once_impl` (`src/agent/agent.blood:3850`) e é fechado com `terminal.close_all` ao fim do
  turno nos dois caminhos (`src/agent/agent.blood:4461`). O estado do servidor ACP
  (`src/app/acp.blood:100`, `sessions: Vec<SessionRec>`) não guarda registry de terminais: cada
  `session/prompt` ACP chama `run_once` novo, então **sessões de terminal não persistem entre
  prompts ACP** (nem entre turnos de print). Filhos subagente ganham registry próprio vazio
  (documentado em `src/agent/agent.blood:3850-3856`).
- Ids não reutilizados e mortos listados só até o fim do turno (`src/tools/terminal.blood:49-50,1036`).

## 2.6 lsp -> PARTIAL (0,70)

Presente e verificado:

- Registry persistente **dentro do turno**: `lsps` threaded pelo dispatch
  (`src/agent/agent.blood:2494-2501,2661`), reuso de uma única inicialização com `didOpen` uma vez
  e `didChange` nas trocas (`src/tools/lsp.blood:1273,1281-1306`), teste de reuso e de respawn
  (`src/tools/lsp.blood:2125,2184`).
- Tools `lsp_diagnostics`/`lsp_hover`/`lsp_definition` com specs e dispatch
  (`src/agent/agent.blood:2661`, ops validadas em `src/tools/lsp.blood:1387`).

Parcial/subtilezas:

- **Mesma vida útil do terminal**: registry criado por `run_once_impl`
  (`src/agent/agent.blood:3871`), fechado no fim do turno (`lsp.close_all`,
  `src/agent/agent.blood:4464`). Não é server-owned no ACP: **não sobrevive entre prompts ACP**.
- Tool de **references ausente**: upstream `tool-lsp` expõe diagnostics/hover/definition/references;
  o Blood só tem as três primeiras (`src/tools/lsp.blood:1387,1595`).
- Resolução de servidor é por binário default por linguagem ou `DSH_BLOOD_LSP_ARGV_JSON`, sem
  config por workspace do tipo upstream.

## 2.7 web -> PARTIAL (0,75)

Presente e verificado:

- `web_fetch`: SSRF guard antes de qualquer spawn, sobre a string literal da URL (scheme
  http/https, rejeita userinfo/`%`/backslash/colchetes na authority, IPs privados/loopback/
  link-local/metadata 169.254, encodings numéricos ambíguos, `localhost`/`*.local`)
  (`src/tools/web.blood:12-20,409`), aplicado em fetch e search (`src/tools/web.blood:1035,1065`).
  HTML->texto com título, URL final e caps (`src/tools/web.blood:1040-1052`).
- `web_search` sobre endpoint DuckDuckGo HTML montado pelo próprio código
  (`src/tools/web.blood:1055-1065`), com o mesmo guard sobre a URL construída.
- Inclui marcação de resultado e caps por `max_chars`/`clamp_max_results`.

Residuais documentados no código (verificado, não escondido):

- **DNS rebinding/TOCTOU não fechado**: o guard não pré-checa o IP resolvido; hostname público que
  resolve para endereço privado ainda chega lá (`src/tools/web.blood:24-31`).
- **Redirect para host privado não re-checado** (`-L` dentro do curl, `src/tools/web.blood:29-31`).
- Override `DSH_BLOOD_WEB_ALLOW_PRIVATE=1` só para testes com mock loopback
  (`src/tools/web.blood:20-23,93-101`); nunca levanta o allowlist de scheme.

Divergência: provider de search é DuckDuckGo HTML (grátis, sem key) em vez de
DeepSeek/Exa/Perplexity do upstream. Comportamento de tool equivalente, fonte trocada.

## 2.8 subagent -> PARTIAL (0,85)

Drivers presentes e verificados:

- **In-process**: `run_child_turn` roda um loop filho completo via `run_once_impl`
  (`src/agent/agent.blood:1938`), com `SubagentStart/Stop` hooks (`:1928,1947`), policy de filho
  com depth cap e read-only forçado para `explore` (`src/agent/agent.blood:1832-1836`).
- **ACP client**: módulo dedicado `src/subagent/acp_client.blood` (initialize/session-new/prompt,
  fold de chunks, auto-answer de permissões, cancel/close) e driver `run_acp_subagent`
  (`src/agent/agent.blood:2113,2825`).
- **CLI (claude-code/codex)**: templates default `claude -p {prompt}` e
  `codex exec -C {root} {prompt}` (`src/agent/agent.blood:2280-2286`), override por env JSON argv
  (`:2298-2335`), spawn via seam de subprocess com env scrubbed (`:2385`), detecção de binário
  ausente (`:2393`). Dispatch por `agent_type` em `src/agent/agent.blood:2825,2850`.

Parcial/subtilezas:

- **Driver DSH-SDK ausente**: upstream tem `subagent-dsh-sdk` (559 LOC); no Blood não há nenhum
  driver/sdk correspondente (grep `dsh-sdk`/`sdk` driver em `src/agent/` e `src/subagent/`: zero).
  Quem cobre esse papel hoje é o driver ACP genérico.
- Sem variantes fork/spawn in-process como tipos separados do upstream; há um único caminho
  in-process. Runs de subagente são síncronos no `task`; background é via jobs separados.
- Workflows/top-level: `task` só no nível top (subagente não chama workflow, ver 2.9).

## 2.9 workflow + jobs + schedule/webhook -> PARTIAL (0,70)

Presente e verificado:

- Jobs: `job_start/poll/list/kill` (`src/jobs/jobs.blood:576,724,741,793`) com specs
  (`src/jobs/jobs.blood:989-1027`) e dispatch (`src/agent/agent.blood:2728`). `bash` em background
  do upstream é coberto por `job_start` (ferramentas separadas, não flag do bash).
- Schedule: cron próprio com parser completo (`src/schedule/schedule.blood:211-349`), storage por
  arquivo com escrita atômica (`src/schedule/schedule.blood:9-20`), tools add/list/remove
  (`src/agent/agent.blood:2779-2781`).
- **Schedule due roda no início do loop**: a cada `run_once_impl` (inclusive print single-turn),
  `schedule.due(cwd, now)` dispara o que venceu como job e `mark_ran` avança
  (`src/agent/agent.blood:4080-4098`). Poll-driven, sem daemon; runs perdidos são pulados, nunca
  recuperados (documentado em `src/agent/agent.blood:4085-4087`).
- Workflow: `workflow` + `ralph` (`src/workflow/workflow.blood:8,501`), steps sequenciais com
  substituição `{{steps.N}}`, cap 25 (`src/workflow/workflow.blood:513`). `ralph` com marker de
  parada e iterações (`src/workflow/workflow.blood:426-465`).

Parcial/subtilezas:

- **Parallel só sob `allow_all` e só in-process**: o header declara a restrição
  (`src/workflow/workflow.blood:14-15`); request parallel fora disso (ou com step `acp`) cai para
  sequencial com header registrando o fallback (`src/workflow/workflow.blood:43,470-488,513`).
- **Webhook ausente**: grep `webhook` em `src/`: zero. Não há listener HTTP de ingresso nem
  `webhook-github`.
- Workflow executa pelo contrato de tools via subagentes, não num realm JS com `agent()` restrito
  do upstream (`src/workflow/workflow.blood:5` declara a troca). É DIVERGED-BY-DESIGN assumida no
  GAP-MOTOR, mas conta como partial contra paridade literal (sem isolamento de realm).

## 2.10 credentials -> PARTIAL (0,75)

Presente e verificado:

- Resolução nomeada: env do processo > `<root>/.dsh-blood/.env` > `<cwd>/.env`, com o mapa de
  credenciais nomeadas em settings (`src/settings/credentials.blood:2-12,267-316`), parser `.env`
  próprio com erro tipado nomeando arquivo:linha sem ecoar valores (`:203-244`).
- Sem credencial nomeada cai para `DEEPSEEK_API_KEY` (teste `:426-431`).
- Scrub de env consistente com o subprocess seam: `is_secret_env_name` espelha
  `subprocess.env_name_denied` por contrato testado (`src/settings/credentials.blood:455,483-487`).

Parcial/subtilezas:

- **Sem cofre no upstream também**: grep `onecli` em todo `packages/` do DSH = zero ocorrências.
  O modelo de credenciais do DSH é o credentials service (provider env/.env + página Models da
  web gravando chaves), sem vault externo — OneCLI pertence ao ecossistema NanoClaw, não ao DSH.
  Nosso seam nome->env var/.env espelha esse modelo; o delta real é o records store persistido
  (bullet seguinte), não um cofre ausente.
- Sem records file persistido de segredos (o `credentials-local` JSON do upstream não existe; aqui
  são só arquivos `.env` + env).
- Sem fluxos OAuth/login (ver 2.14) e sem capability `authorization` além da denylist de nomes:
  a decisão de quais nomes chegam ao filho é por substring, não por policy declarada.

## 2.11 interaction -> PARTIAL (0,60)

Presente e verificado:

- Permissão ACP completa: consult com round-trip ao cliente, timeout e cancel
  (`consult_approval`, `src/agent/agent.blood:1486`; deadline `:1658`), updates `tool_call`
  antes do pedido (`:1609-1616`).
- Policies nomeadas de transporte: `allow_all_policy`/`reject_all_policy`/`client_policy`/
  `gateway_policy` (`src/agent/agent.blood:844-862`) e aprovações via gateway mailbox testadas no
  smoke (`benchmarks/smoke_gateway.py` PASS no bloco approval approve/reject).

Missing/parcial (o miolo que falta):

- **Tool `ask_user` ausente**: grep `ask_user`/`ask-user` em `src/`: zero. O upstream tem
  `tool-ask-user` (o modelo pergunta ao humano mid-turn) e `user-questions` (perguntas
  estruturadas); no Blood o modelo só tem o canal de permissão (aprovar/denegar ação), que não é
  pergunta aberta. Em print mode não há canal nenhum (allow-all por constante).
- **Permission presets ausentes**: os `presets` de settings são presets de agente (model/effort/
  prompt/tools), não matrizes allow/ask/deny por tool do tipo strict/standard/permissive do
  upstream. Não há allow-always persistido entre chamadas/sessões.
- **Commands registry ausente no motor**: nada de `commands` em `src/agent/`; do lado gateway,
  `commands/execute` e `commands/list` retornam erro "not implemented in gateway v1"
  (`src/gateway/gateway.blood`, ver seção Typert). `/compact`, `/goal` etc. não têm onde morar.

## 2.12 settings + preset -> PARTIAL (0,85 motor; GUI stubada)

Presente e verificado (lado motor):

- Layers user/projeto com precedência por campo, paths canônicos
  (`src/settings/settings.blood:430,435`), parser estrito com chaves desconhecidas nomeadas
  (`:448,803`), trust rules: projeto não define hooks/sandbox/base_url/credentials
  (`:1071-1108`, testes `:1530-1581`).
- Presets nomeados sobrepostos por campo via `with_preset`, erro listando disponíveis
  (`src/settings/settings.blood:1194-1200`), selecionáveis por env `DSH_BLOOD_PRESET`
  (`src/app/main.blood:109-117`) e pelo loop (`src/agent/agent.blood:3605-3610`).

Parcial/subtilezas:

- **GUI de settings/credentials é stub**: `settings/describe` devolve `{}` com comentário
  "Thin stub" (`src/gateway/gateway.blood:1262-1265`). Não existem `settings/update/replace/mutate`
  nem `credentials/describe/set/unset` no gateway (ver seção Typert/GUI). A gestão existe via
  arquivo/env, não via GUI.
- Preset não carrega prompt/tools/plugin list como o `agent-presets` do upstream; carrega escalares
  de config. Presets de permissão (2.11) também não.

## 2.13 guard -> DONE (0,95)

Verificado (upstream tem só dois plugins aqui: repeat-tool-reminder e timeout-policy):

- Repeat detection: ring de chamadas recentes no policy, `repeat_streak`
  (`src/agent/agent.blood:753`), reminder anexado ao resultado na 3ª chamada idêntica consecutiva
  (`src/agent/agent.blood:3129`), teste de dispatch na 3ª chamada (`:5546-5565`).
- Timeout policy unificada por tool: tabela consultada via `tool_timeout_ms`
  (`src/agent/agent.blood:713-718`), com teste de valores (`:5456`) e uso nos runners
  (ex.: bash em `:2684`).
- Ordem no dispatch confirmada: internal hooks -> external PreToolUse -> executa -> external
  PostToolUse -> guard reminder (`src/agent/agent.blood:2554-2568,3112-3129`).

Ressalva menor: o reminder viaja dentro do texto do tool result, não como evento dedicado
(o próprio código marca como follow-up em `src/agent/agent.blood:3126`). Nenhum outro guard plugin
existe no upstream além desses dois, então não há cauda escondida aqui.

## 2.14 llm multi-provider -> PARTIAL (0,80)

Presente e verificado:

- Quatro sabores de wire com request build + SSE translate próprios: deepseek (base), openai
  completions genérico (`build_openai_request`, `src/ai/provider-deepseek/flavors.blood:274`),
  anthropic (`build_anthropic_request` `:379`, estado SSE `:762`) e responses
  (`build_responses_request` `:549`, SSE `:948`), despachados por `build_request_for` (`:706`).
- Seleção de flavor com precedência env > heurística base_url > catálogo > openai
  (`src/ai/provider.blood:137-162`), marker terminal por sabor (`src/ai/provider.blood:203-207`).
- **Catálogo: 8.806 entradas** (contagem direta da TABLE em `src/ai/catalog.blood`, excluída a
  linha de header), 315 providers, gerado de models.dev por `benchmarks/gen_catalog.py`
  (header do arquivo `src/ai/catalog.blood:1-13`). Distribuição por flavor: openai 7.954,
  responses 479, anthropic 369, deepseek 4 (mais a linha-header). É fallback: flavor do catálogo
  só vale com envs unset e base_url não-deepseek (`src/ai/provider.blood:15-18`).

Ausente/parcial (confirmado):

- **Google Generative AI não tem flavor**: modelos `@ai-sdk/google` caem para openai como fallback
  documentado (`benchmarks/gen_catalog.py:43-44,107-108`; header de `src/ai/catalog.blood:24-25`).
- **Bedrock e Vertex pulados**: `amazon-bedrock` é skip explícito "unsupported-bedrock" sem wire
  AWS (`benchmarks/gen_catalog.py:90-92`); Vertex entra no mesmo saco de sem-flavor. Azure só vira
  responses quando o npm também diz openai (`gen_catalog.py`, ver header do catálogo).
- **Sem mistral-conversations** e sem os gates de compat de pi-ai além de flavor/contexto (sem
  `supportsStore`, `maxTokensField`, thinking formats por modelo).
- **Sem login/OAuth**: grep `oauth`/`login` em `src/ai/` e `src/settings/`
  zero. Copilot/Codex OAuth, Vertex ADC e discovery de modelos em runtime do pi-ai não existem;
  a chave vem do seam de credentials (2.10).
- Token counting é estimador bytes/4 (`src/context/context.blood:30`), não tokenizer nem
  token-meter por provider.

## 2.15 fs policy / shell / subprocess (+ sandbox seam) -> PARTIAL (0,80); sandbox DIVERGED-BY-DESIGN

Presente e verificado:

- FS: read/write/edit rootados com recusa de escape, `grep`/`glob` como tools próprias
  (`src/tools/tools.blood:848,853`), spill-to-file de output truncado
  (`src/tools/bash.blood:210,273`, linha `[spilled: ...]` `:187`).
- Shell: bash foreground + `bash_persistent` com sessão viva no turno, `pwsh` e
  `pwsh_persistent` com specs próprias (`src/tools/pwsh.blood:280,1217`) e sessão persistent
  threaded no loop (`src/agent/agent.blood:2623-2634`). pwsh roda chamando o binário `pwsh` do
  PATH quando presente; em Linux sem pwsh, erro nomeado.
- Subprocess seam compartilhado: um único caminho de spawn com env scrubbed, kill de process
  group/tree e caps, usado por bash/LSP/terminal/drivers.
- **Sandbox seam (decisão DIVERGED-BY-DESIGN)**: `sandbox_cmd` string-template do layer **user**
  (nunca de projeto/preset de projeto, `src/settings/settings.blood:984-1006,1326-1345`) consumido
  pelo seam como wrapper externo (ex.: bwrap) (`src/subprocess/subprocess.blood:23-59`). Falha de
  wrapper = erro tipado `sandbox`, sem fallback silencioso para rodar sem sandboxed
  (`src/subprocess/subprocess.blood:33-35`). Não há confinamento in-process, syscall filtering nem
  fs jail próprios, e os campos `sandbox_permissions`/`justification` do schema upstream não são
  anunciados (decisão registrada no GAP-MOTOR 2.15).

Parcial: sem modos de fs policy (read-only/sandbox como capability composta), sem pwsh-sandbox/
bash-sandbox do upstream, sem spill fora do bash tool, sem Windows (ACL/win32-process).

## 2.16 session titles/projections/telemetry -> PARTIAL (0,80)

Presente e verificado:

- Fold/projeção: `session.fold_lines`/`fold_one_line` derivam histórico do log
  (`src/session/projection.blood:330,367,382`), base de plan/goal derivation suffix-scoped com
  retomada entre processos (`src/agent/agent.blood:3626-3651`).
- Títulos: heurístico do primeiro prompt (`src/session/title.blood:163,187`) + título LLM com
  prompt (`:203`) e limpeza (`:254`), persistido como evento `session/title` v4
  (`src/session/title.blood:284`), chamado no turno 1 com cap de tokens e thinking off
  (`src/agent/agent.blood:4389-4428`), gated por settings `title_llm` confiável (`:4396-4411`).
  `session/list` do ACP enriquece com título armazenado sobre o heurístico
  (`src/app/acp.blood:586-599,1070-1073`).
- Telemetria OTLP/HTTP JSON: endpoint env > settings user-layer (`src/telemetry/telemetry.blood:177-182`),
  payload de spans (`:157`), export fire-and-forget via curl detached (`flush`, `:245`). O loop
  faz flush **uma vez no fim do turno** com os eventos enfileirados
  (`src/agent/agent.blood:3694`, `flush_telemetry` no fechamento do turno).
- Bônus fora da seção: `session_search`/`session_export` existem como tools
  (`src/tools/session_query.blood`, dispatch `src/agent/agent.blood:2710-2715`).

Parcial/subtilezas:

- Telemetria é **turn-end batch apenas**: sem streaming por span em tempo real, sem métricas/logs
  OTLP além de traces, sem exporter configurável além de endpoint curl.
- Sem projection-cache, session-stats, turn-outline nem checkpoint-policy como plugins separados;
  o fold é recomputado por derivação. Stats/outline aparecem só dentro de telemetria/título.

## Extras do objetivo (fora das 16 seções, auditados mesmo assim)

### MCP -> PARTIAL (0,80)

Tools, resources e prompts sobre stdio e HTTP: `tools/list`+`tools/call` (`src/mcp/mcp_client.blood:1390,1481`),
resources list/read (`:1516,1533`), prompts list/get (`:1559,1576`), enrichment pós-discovery
(`:1611-1665`), specs geradas com caps e notas de truncamento (`:1819-1931`). **Sampling e roots
ausentes**: grep `sampling`/`roots` em `mcp_client.blood`: zero ocorrências funcionais; o cliente
não responde a `sampling/createMessage` nem anuncia lista de roots. Prompts expandem como texto,
não como mensagens de conversa do upstream (`src/mcp/mcp_client.blood:56-60`). Registry também é
per-turn (conecta no início do turno, fecha no fim: `src/agent/agent.blood:2482-2491,3924,4463`).

### Attachments/imagens -> PARTIAL (0,60)

ACP: ingestão de blocos `image` base64 com validação de mime (png/jpeg/gif/webp), cap de 5MiB/imagem
e 10 imagens/prompt (`src/app/acp.blood:468-515`), `promptCapabilities.image=true` anunciado
(`src/app/acp.blood:830`), dimensões extraídas para o evento (`:515`). Subtilezas: o **sabor
deepseek ignora imagens** no wire (`src/wire/assembler.blood:102-108`) — imagem só é
modelo-visível em flavor com suporte (anthropic/openai/responses conforme o request build);
**print mode não tem caminho de imagem** (grep `image` em `src/app/main.blood`: zero; CLI só aceita
texto). Áudio e embeddedContext anunciados como false.

### Typert/GUI -> PARTIAL baixo (ver quantificação abaixo)

O Blood não tem typert nem Cordis: fala o protocolo na mão em `src/gateway/gateway.blood`
(envelope unary ok/err `:616-625`, dispatch `:1102`, streams sobre o mesmo servidor).

## Typert/GUI quantificado

Upstream: 78 métodos `@Remote` no total, **63 GUI-facing em produção**
(`docs/SPIKE-typert.md:223`, contagem reproduzida). No Blood, `gateway.dispatch_rpc` tem **13 arms
nominais** (contagem direta do match em `src/gateway/gateway.blood:1102-1315`):

`session/list`, `session/create`, `session/page`, `session/prompt`, `session/cancel`,
`session/updateQueue`, `session/rename`, `session/selectModel`, `session/modelCatalog`,
`settings/describe`, `commands/execute`, `commands/list`, `$$events/result`.

Nem todo arm é implementação de verdade:

- `session/prompt`: no dispatch é erro; quem trata é o serve loop interceptando o POST
  (`src/gateway/gateway.blood`, comentário no arm) — funcional via loop.
- `session/cancel`: stub que responde `accepted:true` sem fiar cancelamento (`:1198`).
- `session/updateQueue`: stub `accepted:true` (`:1203`).
- `session/selectModel`: ecoa provider/model de volta sem persistir seleção (`:1244`).
- `session/modelCatalog`: hardcoded só-deepseek com o model configurado (`:1252`).
- `settings/describe`: `{}` stub (`:1262-1265`).
- `commands/execute`/`commands/list`: erro `gateway/internal` "not implemented in gateway v1".

Funcionais de verdade (unary): `session/list`, `session/create`, `session/page`, `session/rename`,
`$$events/result` (mailbox de aprovação), `session/prompt` (via serve loop) = **6**, mais
`session/selectModel`/`session/modelCatalog` rasos = **8 nominais-funcionais**. Streams à parte:
`session/follow`, `session/control`, `workspace/follow` tratados no mux
(`src/gateway/gateway.blood:1567,1604,1609`).

Conta: 8/63 = **13% dos unary GUI-facing com implementação real**; somando os 3 streams
funcionais, 11/63 = **17% dos endpoints GUI-facing**. Os 13 arms nominais são 21% no papel, mas
incluem 2 erros não implementados e 3 stubs rasos. Fora completamente: workspace mutations
(create/rename/delete/archive), goals service, agentPresets, credentials GUI, llm
listProviders/discoverModels, directoryPicker, fileReferences/sessionReferenceResolver, skills
list. O smoke do gateway passa porque ele testa exatamente esse subset (list/create/page,
aprovações, auth) — não é evidência de paridade GUI maior que isso.

## Parity %

### Motor: ~78%

Denominador definido: as 16 seções do GAP-MOTOR (2.1-2.16), peso igual por seção, nota fracionária
por seção conforme a tabela de vereditos acima (DONE inteira/subs = 0,9-0,95; PARTIAL conforme
cobertura verificada; MISSING=0 — nenhuma seção está totalmente missing). Soma das notas:
0,65+0,85+0,80+0,90+0,70+0,70+0,75+0,85+0,70+0,75+0,60+0,85+0,95+0,80+0,80+0,80 = 12,45/16 = **77,8%
≈ 78%**. Peso por LOC do upstream mudaria pouco a ordem (as seções grandes 2.8/2.14 estão entre as
melhores), mas peso igual é a definição usada aqui por ser auditável seção a seção. Nenhuma seção
motor está MISSING; o resíduo é qualidade de borda (knobs, roots, persistência cross-turn, bridges).

### GUI: ~17%

Denominador: os 63 endpoints `@Remote` GUI-facing de produção do upstream
(`docs/SPIKE-typert.md:223`). Numerador: 11 endpoints funcionais (8 unary reais/rasos + 3 streams)
= 17%. Se contar só unary cheios, 6/63 ≈ 10%. O restante da paridade GUI (client React inteiro)
não existe no Blood por escopo: o gateway serve um diretório GUI estático externo com boot
injetado; não há reimplementação da UI upstream.

## O que falta para 1:1 literal

### (a) Quick wins, menos de 1 dia cada

1. **Knobs de compaction em settings**: campos `compact_threshold`/`summary_max_tokens` ligando
   `DEFAULT_COMPACT_THRESHOLD` (`src/context/compaction.blood:23`) e `SUMMARY_MAX_TOKENS` (`:27`)
   ao loop (`src/agent/agent.blood:4190,4200`). É o partial mais barato do 2.1.
2. **Overlays `.local` + global de usuário nas instruções**: incluir `AGENTS.local.md`/
   `CLAUDE.local.md` e `~/.dsh-blood/AGENTS.md` (espelho do `$DSH_HOME/AGENTS.md` upstream) na lista
   de nomes de `load_instructions` (`src/context/context.blood:224-226`). Dedup por conteúdo é o
   passo seguinte, também pequeno.
3. **Bloco de tempo no system text**: header timestamp por turno estilo time-context usando o
   clock que o loop já tem; versão mínima sem request-zone de browser.
4. **`lsp_references`**: reaproveitar `exchange_persistent` (`src/tools/lsp.blood:1287`) com a op
   nova; o plumbing de registry já existe.
5. **`settings/describe` real no gateway**: trocar `{}` (`src/gateway/gateway.blood:1262`) por um
   payload derivado de `settings.summary()` (`src/settings/settings.blood:405`), que já renderiza
   nomes/fontes sem segredos.
6. **`commands/list` estático + `commands/execute` mínimo**: listar os slash commands que já
   existem como tools (compact/goal/plan) e despachar para os runners existentes; tira o erro
   "not implemented" do caminho feliz da GUI.
7. **Allow-always em memória de sessão para aprovações**: cache por tool+args-hash no policy,
   sem persistência em disco; fecha o buraco mais visível do 2.11 sem o registry novo.
8. **Print-mode image flag**: aceitar caminho de imagem na CLI reusando a validação de
   `src/app/acp.blood:487-515`; hoje print não tem como anexar (ver extras).

### (b) Big rocks

1. **Registries cross-turn (terminal/LSP/MCP)**: hoje nascem e morrem dentro de `run_once_impl`
   (terminais `src/agent/agent.blood:3850,4461`; LSP `:3871,4464`; MCP per-turn `:2489`). Paridade
   literal exige registry por sessão no servidor ACP/gateway, sobrevivendo a prompts, com dono e
   cleanup definidos. É refatoração de threading do loop inteiro — a maior dívida estrutural do
   motor no estado atual.
2. **PTY real**: substituir `script` (`src/tools/terminal.blood:26-35`) por PTY próprio quando a
   capability `pty` ficar acessível sem root, com resize por ioctl de verdade (hoje `stty` injetado).
3. **Multi-provider completo**: flavor Google, Bedrock SigV4, Vertex ADC, Mistral shape, azure
   responses pleno, gates de compat pi-ai por modelo e fluxos de login OAuth (Copilot/Codex/
   Anthropic). Hoje várias dessas superfícies são skip/fallback documentado
   (`benchmarks/gen_catalog.py:90-92,107-108`).
4. **Credentials records persistido**: paridade com o store de records do credentials service
   do upstream (a página Models grava chaves nomeadas), em vez de só env/.env como hoje em
   `src/settings/credentials.blood`. (Sem vault externo no DSH: nada de OneCLI a integrar.)
5. **Interaction completa**: tool `ask_user` + perguntas estruturadas (`user-questions`),
   permission presets (matrizes strict/standard/permissive), allow-always persistido e commands
   registry de verdade no motor (hoje: só permissão ACP/mailbox, 2.11).
6. **Driver DSH-SDK de subagente** e paridade de fork/spawn in-process (hoje: in-process único +
   ACP + CLI claude/codex, 2.8).
7. **Webhook ingress**: listener HTTP roteando eventos para sessões (grep em `src/`: zero) e
   workflow em realm isolado se o isolamento do upstream for requisito (hoje subprocesso via
   contrato de tools, paralelo só sob allow_all).
8. **Hooks Codex bridge + fontes extras de SessionStart** (resume/clear/compact) e block real em
   SubagentStop/PostToolUse (hoje degradados, 2.3).
9. **Contexto completo**: file-reference `@file`, session-reference, tmux-context, reconciliação
   mid-session de instruções e dedup (2.1); pruner dedicado e `/compact` como comando.
10. **GUI até os 63**: workspace mutations, goals service, agentPresets, credentials/settings
    completos, llm discovery, directoryPicker, @-references e a UI em si (hoje 11/63 endpoints,
    seção Typert quantificada).
11. **Telemetria contínua**: export por span em tempo real, métricas/logs OTLP, projection-cache,
    stats/outline/checkpoint-policy (hoje batch turn-end, 2.16).
12. **Sampling/roots de MCP** e prompts como mensagens (hoje texto): fecha o protocolo MCP cliente
    (ver extras).

## Resumo executivo

O motor está funcionalmente completo no miolo e aprovada em teste: `blood check` ok, 413 testes
passando (178 executados + 235 cache), sessão v4 aceita pelo reader oficial e gateway smoke PASS.
As 16 seções têm implementação real em todas; não há seção MISSING. O resíduo para 1:1 literal se
concentra em persistência de estado entre turnos (registries), superfícies de compat de terceiros
(Codex hooks, DSH-SDK, OAuth/Bedrock/Vertex, webhook), interação com humano além de
permissão (ask_user/presets/commands) e a cauda GUI (11 de 63 endpoints). Estimativa: **motor ≈78%
(12,45/16 seções, peso igual), GUI ≈17% (11/63)**.
