# Exercício settings/credentials/session (2026-12-27)

Fix aplicado em `src/agent/agent.blood`: `run_once_impl` resolve a compressão da sessão num ponto único (`agent.session_compression_mode`): env `DSH_BLOOD_SESSION_COMPRESSION` não vazia vence; sem env, vale `settings.load(cwd).compression` com `DSH_BLOOD_PRESET` aplicado (mesma precedência do `doctor`); falha de load/preset degrada para `zstd` no turno (o app layer já reporta o erro nos caminhos dele). Os dois caminhos de abertura passaram a usar `session.open_with_mode` / `session.open_append_with_mode`, então `print` e o append do ACP (e gateway, via o mesmo núcleo) concordam. `src/app/main.blood` só teve comentários atualizados. Caminho env puro inalterado.

Método: `benchmarks/exercise_config.py` roda o binário `print`/`doctor` contra mock SSE em loopback (padrão `live_test.py --mock`: request 1 pede tool `bash echo`, request 2 devolve o marcador), com HOME e cwd temporários por cenário e chaves fake só via env/.env. As 6 saídas foram varridas pelas chaves fake dos cenários (`leak=False` em todos).

| Cenário | Resultado | Evidência |
|---|---|---|
| 1. Chave só em `<cwd>/.dsh-blood/.env` | PASS | `exit=0 marker=yes requests=2 leak=False sessions=1` |
| 2. User settings `credentials {"ci": {"env": "MY_KEY"}}` | PASS | com `MY_KEY`: `exit=0 ok=True`; sem: `exit=1 named-MY_KEY=True requests=0 leak=False` |
| 3. Ataque project layer | PASS | `print exit=0 PWNED_created=False doctor_clean=True`; credencial de projeto: `exit=1 named-DEEPSEEK=True requests-after-cred=0` |
| 4. Preset `fast` (model + compression none) e preset desconhecido | PASS | `files=['session.v4.jsonl'] plain=True header_json=True doctor_preset=True`; desconhecido: `exit=1 lists-fast=True` |
| 5. Env `none` vence settings `zstd` | PASS | `files=['session.v4.jsonl'] plain=True header_json=True leak=False` |
| 6. `session_root` de settings (user) | PASS | `under-B=1 under-default=0 zstd_magic=True header_decoded=True leak=False` |

Leitura dos cenários:

- Cenário 3 usa hook de projeto com `touch` em caminho absoluto dentro do cwd temporário e `base_url` morta `http://127.0.0.1:9`. O `print` completou pelo mock (env `DEEPSEEK_BASE_URL`), o `doctor` sem env de base mostrou `api.deepseek.com` e nunca `:9`. O mapa de credenciais de projeto apontando para `FOO` foi ignorado: resolução caiu na cadeia default, falhou nomeando `DEEPSEEK_API_KEY` e o mock recebeu 0 requests.
- Cenário 4 é o fix: com `DSH_BLOOD_PRESET=fast` e nenhum env de compressão, a sessão saiu como `.jsonl` puro com header JSON na primeira linha. Preset desconhecido sai com exit 1 listando `fast` como disponível.
- Cenário 6 confirmou a sessão sob o root B de settings, nada sob o default do HOME temporário, e o `zstd -dc` decodificou o header da primeira linha.

Aceitação, nesta ordem:

- `python3 benchmarks/exercise_config.py`: 6/6 PASS, exit 0.
- `blood check .`: ok. `blood test`: 358 passed, 0 failed.
- `node benchmarks/verify-session-compat.mjs`: PASS (`Blood v4 zstd session opened by official DSH reader`), ou seja, o caminho env-only da fixture de compat permanece byte-comportamental.

Escopo: mudanças em `src/agent/agent.blood` (hunk de abertura de sessão + helper), `src/app/main.blood` (comentários), `benchmarks/exercise_config.py` e este arquivo. Sem commit, conforme pedido. `src/session/session.blood`, `src/app/acp.blood` e o caminho ACP não precisaram de toque: o append do ACP passa pelo mesmo `run_once_impl`.
