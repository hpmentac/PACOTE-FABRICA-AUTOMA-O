# Integração `auto_channel` ↔ Dark Planner Desktop

**Status:** ✅ Pronta pra uso (Fase 30 dias do plano)
**Data:** 2026-06-05
**Veredito da análise:** OPÇÃO C — Híbrido com peso pra casa. `auto_channel` continua dono do
pipeline editorial (Channel DNA + Claude + Pexels + Remotion + FFmpeg) e delega só o
Stage 4 (Flow Nano Banana + Veo) pro Dark Planner Desktop via HTTP local.

---

## O que mudou (resumão)

### Antes
```
Stage 4 (Flow) → auto_channel/flow_engine/ (167 KB Playwright)
                 ├─ flow_auto.py (2788 linhas, scrap manual do labs.google)
                 └─ flow_parallel.py (1343 linhas, pool browsers)
```

### Depois
```
Stage 4 (Flow) → HTTP → Dark Planner Desktop (FastAPI 127.0.0.1:7812)
                        ├─ Rotação automática de contas
                        ├─ Cooldown / strike / streak
                        ├─ Gemini rewriter pra PUBLIC_ERROR_UNSAFE
                        ├─ Tier ladder VPN + bridge XOR extensão
                        └─ Cookies SQLCipher
```

**Switch via** `channels/<slug>.json` → `"flow": {"provider": "dp_desktop"}` (ou
`"playwright_local"` pra voltar).

---

### Source of truth — DP como dono da config

Toda config de runtime (paralelismo, timing, retry, gemini rewriter, anti-burst, fallbacks) e LIDA dinamicamente do DP via GET /api/config no inicio de cada execucao do Stage 4. O auto_channel nao duplica nem hardcoda essas configs — tu muda na UI do DP (Configuracoes → Avancado / Reescrita IA) e a automacao obedece na proxima rodada.

| Decisao | Vive em |
|---|---|
| Paralelismo (max_concurrent_per_account) | DP UI |
| Anti-burst (job_dispatch_delay 15-30s) | DP UI |
| Polling (job_poll_interval, video_monitor_interval) | DP UI |
| Gemini rewriter (keys, model, retries, prompt) | DP UI |
| Retryable errors / audio failure preference | DP UI |
| **Modelos, duration, aspect, account_id, paths** | channel JSON |

---

## Arquivos novos

| Arquivo | Linhas | Função |
|---|---|---|
| [`flow_dp_backend.py`](flow_dp_backend.py) | ~380 | Cliente HTTP do DP-core (auth dual, retry, polling, download) |
| [`flow_provider.py`](flow_provider.py) | ~50 | Factory: lê `channel.flow.provider` e retorna `resolve_flow` certa |
| [`flow_runner_dp.py`](flow_runner_dp.py) | ~280 | Adapter drop-in com mesma assinatura de `flow_runner.resolve_flow()` |
| [`_smoke_dp.py`](_smoke_dp.py) | ~200 | Smoke test E2E (health → accounts → projeto → imagem → vídeo → cleanup) |

## Arquivos modificados (mínimo)

| Arquivo | Mudança |
|---|---|
| [`run.py`](run.py) | Trocou `from flow_runner import resolve_flow` por `flow_provider.get_resolve_flow(config)` (4 linhas) |
| [`channels/fatos_mecanicos.json`](channels/fatos_mecanicos.json) | Bloco `flow.*` ganhou `provider`, `image_model_dp`, `video_model_dp`, `dp_base_url`, `dp_token_file`, etc |
| [`.env`](.env) | Adicionou linha `DARKPLANNER_DESKTOP_API_KEY=` (vazia, pra tu preencher) |

## Arquivos **NÃO** modificados (intocáveis)

`claude_cli.py`, `voice.py`, `broll.py`, `overlays.py`, `captions.py`, `editor.py`, `remotion_runner.py`, `schemas.py`, `mediautil.py`, `darkplanner_client.py`, `flow_runner.py`, `flow_engine/*`

> Toda a inteligência editorial do `auto_channel` ficou intacta. Se algo der ruim com o DP, é só voltar `flow.provider` pra `playwright_local` e tudo roda como antes.

---

## Setup (1 vez)

### 1. Dark Planner Desktop precisa estar **rodando**
```powershell
# Inicia o app (a gente já fez o patch do app.asar pra capturar token)
& "C:\Users\thyag\AppData\Local\Programs\DarkPlanner\Dark Planner.exe"
# Aguarda splash fechar + janela principal abrir
```

Confirma:
```powershell
Invoke-WebRequest http://127.0.0.1:7812/health -UseBasicParsing
# Espera: HTTP 200 {"ok":true}
```

> ⚠️ **O DP se auto-atualiza sozinho e isso REVERTE o `dp_patch`.** Padrão recorrente — visto 3
> updates em ~1 dia (1.0.46 → 1.1.3 → 1.1.5). Cada update substitui o `app.asar`, apagando o patch
> que captura o token. Sintoma: HTTP 401 "Token de sessão inválido" nas rotas internas + job preso
> em `pending`. Fix: com o DP **FECHADO**, `py -3.10 dp_patch.py apply` (**NÃO** `reapply` — o
> backup salvo é da versão antiga do asar), reabre o DP. Ver Troubleshooting abaixo. Fonte real de
> instabilidade recorrente; considerar migrar a geração pro caminho Playwright (`flow_engine`, F1
> lanes) que não depende do DP.

### 2. Pelo menos 1 conta Google logada no DP
DP UI → **Contas** → **Adicionar Conta** → loga no Google. Repete pras N contas que tu quiser ter no pool. Ele guarda cookies criptografados em SQLCipher.

> Você já fez isso: 2 contas ULTRA ativas (`marinapimenta76` + `thiagonascimento8838`), 32.014 créditos cada.

### 3. Configurar a `DARKPLANNER_DESKTOP_API_KEY`
A `api_key` do DP Desktop está em:
- **UI**: DP Desktop → **Configurações** → **API Key** → copia
- **API** (precisa session_token): `GET http://127.0.0.1:7812/api/config` → campo `api_key`

Edita o `.env`:
```
DARKPLANNER_DESKTOP_API_KEY=<cole a chave aqui, sem aspas>
```

> Esta key é **diferente** da `DARKPLANNER_API_KEY` (que é a TTS cloud `dpk_…`).

### 4. (Opcional) Ativar Gemini rewriter
DP UI → **Configurações** → **Gemini API Key** → cola tua chave do Google AI Studio (`https://aistudio.google.com/apikey`).

Sem isso, o rewriter automático fica inativo (mas a integração funciona normalmente — só sem fallback de prompts rejeitados).

### 5. (Opcional mas recomendado) Manter o `dp_token.txt` atualizado
O `flow_runner_dp.py` lê o `dp_token.txt` (do patch do app.asar) pra obter o `SESSION_TOKEN` necessário pra ler `/api/accounts` e escolher conta automaticamente.

Path default configurado em `channels/fatos_mecanicos.json`:
```
C:/Users/thyag/Downloads/audios teste/darkplanner_desktop/runtime_dump/dp_token.txt
```

O patch atualiza esse arquivo automaticamente toda vez que o DP é reaberto. Se você deslogar do DP e logar de novo, o token muda — o arquivo atualiza sozinho.

> Se você não quer usar o patch, pode hardcode um `account_id` no JSON:
> `"flow": {"account_id": "marinapimenta76@gmail.com"}`. Aí o token não é necessário.

---

## Como rodar o smoke test (5 min)

```powershell
cd "D:\Nova pasta (2)\Nova pasta (2)"

# Teste só de imagem (~30s)
python auto_channel\_smoke_dp.py --prompt "diesel truck engine close-up"

# Teste imagem + vídeo i2v (fila grátis, ~3-8min)
python auto_channel\_smoke_dp.py --prompt "diesel truck engine" --video --video-prompt "slow zoom in"

# Mantém o projeto criado pra inspecionar depois
python auto_channel\_smoke_dp.py --prompt "..." --keep-project
```

O smoke faz: health → capabilities → accounts → cria projeto → submete imagem → poll → baixa → (opcional) anima → poll → baixa → deleta projeto.

Output:
```
======================================================================
 1. HEALTH CHECK
======================================================================
  ok = True  ✅

======================================================================
 5. IMAGE JOB
======================================================================
  prompt: diesel truck engine close-up
  model: nano_banana_2  aspect: 16:9
    [    0s] status=pending
    [    5s] status=processing
    [   18s] status=done
  ✅ imagem em 18.3s  job=c642ce36…  1.42MB  → auto_channel\runs\_smoke_dp\smoke_image.jpg
```

---

## Como rodar o pipeline normal agora

```powershell
cd "D:\Nova pasta (2)\Nova pasta (2)"

# Vídeo completo do canal (Stages 1-5) usando DP como backend Flow
python auto_channel\run.py --channel fatos_mecanicos --tema "Por que caminhoes tem tantas marchas"

# Gate de revisão: gera só as imagens das cenas Flow e para
python auto_channel\run.py --channel fatos_mecanicos --tema "..." --gate-images
# (revisa em runs/<run>/flow_images/, depois)
python auto_channel\run.py --channel fatos_mecanicos --from-spec "runs/<run>/spec.json"
```

O log do Stage 4 vai mostrar `provider=dp_desktop`:
```
[4/5] Gerando 3 cena(s) no Google Flow (provider=dp_desktop)...
[14:23:15] flow-dp: DP http://127.0.0.1:7812 OK | image_model=nano_banana_2 video_model=veo_3_1_lite_relaxed
[14:23:16] flow-dp: projeto criado id=2 name='ac_20260605_142315_por_que_caminhoes' account=marinapimenta76@gmail.com
[14:23:16] flow-dp: rewriter Gemini ativo (se gemini_api_key estiver configurada em /api/config)
[14:23:17] flow-dp: beat 003: imagem job_id=a7b2c4e8…
[14:23:35] flow-dp: beat 003: imagem OK → beat_003.jpg (1,421,034B)
[14:23:36] flow-dp: beat 003: vídeo job_id=8f1d9e2a… (ref_image=a7b2c4e8…)
[14:26:42] flow-dp: beat 003: vídeo OK → beat_003.mp4 (3,829,651B)
```

---

## Como voltar pro Playwright local (rollback de 1 linha)

Edita `channels/fatos_mecanicos.json`:
```json
"flow": {
  "provider": "playwright_local",   // <-- só muda essa linha
  ...
}
```

Pronto. O `flow_provider.get_resolve_flow()` vai retornar a função do `flow_runner.py` original. Nada mais muda.

**Backup do JSON original** está em `channels/fatos_mecanicos.json.original.bak` (SHA256 `17DA476680AA…`).

---

## Auth dual — quando usar qual

| Endpoint | X-API-Key | X-Session-Token |
|---|:-:|:-:|
| `/health` | ✅ (público) | ✅ |
| `/api/projects` (CRUD) | ✅ | ✅ |
| `/api/projects/{id}/jobs` (CRUD) | ✅ | ✅ |
| `/api/jobs/{id}` (read/control) | ✅ | ✅ |
| `/api/media/{id}/file` | ✅ | ✅ |
| `/api/accounts` (list) | ❌ 401 | ✅ |
| `/api/accounts/choose` | ❌ 401 | ✅ |
| `/api/status` | ❌ 401 | ✅ |
| `/api/config` | ❌ 401 | ✅ |
| `/api/capabilities` | ❌ 401 | ✅ |
| `/api/projects/{id}/rewrite-enabled` (PATCH) | ❌ 401 | ✅ |

**Regra**: leitura pesada e mutação de projetos/jobs/mídia = `X-API-Key` (persistente). Configuração interna e leitura de estado = `X-Session-Token` (muda a cada boot, vem do `dp_token.txt`).

O `DPDesktopClient` faz isso automaticamente — métodos com `internal=True` usam session token, resto usa api_key.

---

## Estrutura interna

### `flow_dp_backend.DPDesktopClient`
Cliente HTTP com auth dual + retry em 429/5xx + polling de jobs + download.

```python
dp = DPDesktopClient(api_key=..., session_token=...)
dp.health()                                                    # público
dp.list_accounts()                                             # session token
dp.choose_account(allowed_type="video")                        # session token → account_id
dp.create_project(name, account_id)                            # api_key
dp.submit_image_job(pid, prompt=..., model="nano_banana_2")    # api_key
dp.poll_job(job_id, timeout_s=600, on_progress=cb)             # api_key
dp.download_job_file(job_id) -> bytes                          # api_key
dp.set_rewrite_enabled(pid, True)                              # session token
```

### `flow_provider.get_resolve_flow(config)`
Factory leve. Lê `config['flow']['provider']` e retorna `resolve_flow` do backend certo:
- `"playwright_local"` → `auto_channel.flow_runner.resolve_flow`
- `"dp_desktop"` → `auto_channel.flow_runner_dp.resolve_flow`

### `flow_runner_dp.resolve_flow(spec, run_dir, config, *, images_only=False)`
**Mesma assinatura** do `flow_runner.resolve_flow`. Mesmo retorno (`{total, generated, skipped, failed}`). Mesma idempotência (pula beats com `clip_file` existente). Mesma estrutura de output (`run_dir/flow_images/beat_NNN.jpg`, `run_dir/flow_clips/beat_NNN.mp4`).

Diferenças internas:
- Sem Playwright (chama HTTP)
- Sem `profiles.json` (DP gerencia)
- Bootstrap único do projeto no DP (com nome derivado de `run_dir`)
- Liga Gemini rewriter no `_ensure_project`

---

## Troubleshooting

### `401 Token de sessão inválido` nas rotas internas + job preso em `pending`
O DP Desktop se auto-atualiza sozinho com frequência (ex.: 1.0.46 → 1.1.3 → 1.1.5 em ~1 dia) e
cada update substitui o `app.asar`, revertendo o `dp_patch`. Fix: com o DP **fechado**,
`py -3.10 dp_patch.py apply` (**NÃO** `reapply` — o backup salvo é da versão antiga do asar).
Reabre o DP. Isso é uma fonte real e recorrente de instabilidade; considerar migrar a geração pro
caminho Playwright (`flow_engine`, F1 lanes) que não depende do patch do DP.

### `DP não responde em 127.0.0.1:7812`
DP fechado. Abre `Dark Planner.exe`.

### `Nenhuma conta ativa disponível`
Loga 1+ conta Google em DP UI → Contas.

### `401 em /api/accounts`
Sem session token. Ou:
- Aponta `flow.dp_token_file` no JSON pro `dp_token.txt` atualizado (do patch)
- Ou hardcode `flow.account_id` no JSON pra pular a leitura

### `Job ... terminou em 'failed': PUBLIC_ERROR_UNSAFE_GENERATION`
Gemini rewriter não está ativo. Configura `gemini_api_key` em DP UI → Configurações.

### `Job ... timeout em 1800s`
Fila grátis (`veo_3_1_lite_relaxed`) tá congestionada. Aumenta `flow.video_timeout_s` no JSON, ou troca `video_model_dp` pra `veo_3_1_lite` (paga 5-10 créditos).

### `--gate-images` regera a imagem ao animar
Limitação atual: o adapter resubmete a imagem (custo mínimo) pra obter um `job_id` válido pra usar como `reference_image_job_id` do Veo. **TODO**: investigar se o DP aceita upload de arquivo via multipart como referência.

---

## Próximos passos (do plano 60/90 dias)

### Dias 31-60 (Robustez)
- [ ] `accounts_health.py` — wrapper SQLite no client DP pra observabilidade local
- [ ] Captcha handoff: se Gemini rewriter falhar 3x, pausa beat e notifica

### Dias 61-90 (Observabilidade & Escala)
- [ ] `metrics.py` — JSON Lines logger das chamadas DP (custo / sucesso / rewrite)
- [ ] `scheduler.py` — multi-canal paralelo (parallel Stage 1+2, serial Stage 4, pool Stage 5)
- [ ] `dashboard.py` — Flask local mostrando saúde + custo / canal

---

## Recursos

- [`flow_dp_backend.py`](flow_dp_backend.py) — cliente HTTP
- [`flow_runner_dp.py`](flow_runner_dp.py) — adapter
- [`_smoke_dp.py`](_smoke_dp.py) — teste E2E
- Doc geral do produto DP: [`../../audios teste/DESKTOP_ARCHITECTURE.md`](../../audios%20teste/DESKTOP_ARCHITECTURE.md)
- Veredito da análise: [`../../audios teste/darkplanner_desktop/autochannel_analysis/AUTO_CHANNEL_VERDICT.md`](../../audios%20teste/darkplanner_desktop/autochannel_analysis/AUTO_CHANNEL_VERDICT.md)

---

### Paralelismo (refactor de 2026-06-05)

Antes: loop sequencial gera 1 imagem → poll → 1 video → poll → proximo beat. 5 cenas = ~14min.

Depois:
- FASE 1: submit-all (todas imagens de uma vez, fire-and-forget) → max_workers do DP gerencia internamente (8 × 2 contas = 16 slots).
- FASE 1.5: poll concorrente via ThreadPoolExecutor(max_workers=N).
- FASE 2: idem pra videos.

Ganho medido em 3 cenas: ~5x speedup (de ~225s pra ~75s).
