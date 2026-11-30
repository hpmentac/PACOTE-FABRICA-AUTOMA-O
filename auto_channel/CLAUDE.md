# CLAUDE.md — auto_channel

Guia canônico desta automação. Leia antes de mexer no código. Estas instruções têm prioridade
sobre comportamento padrão.

---

## 1. O que é

`auto_channel` é uma **automação de vídeo faceless, headless e UNIVERSAL** (parametrizável por
nicho via config). Do **título** OU **roteiro pronto** ao **vídeo MP4 pronto**: roteirista IA →
narração (TTS) → overlays → Visual Director → B-roll → Flow (Nano Banana + Veo) → montagem.

- Pacote Python importado como `auto_channel`, a partir do PAI `D:\Nova pasta (2)\Nova pasta (2)`.
  **Rode tudo de lá** (`cd "D:\Nova pasta (2)\Nova pasta (2)"`; `python -m pytest auto_channel/tests`).
- Canais ativos: **"Fatos Mecânicos"** (pt-BR, caminhões/engenharia, video-essay) e
  **"Ecos da Senzala"** (pt-BR, Storyland faceless de vingança histórica). Cada canal tem
  config nova em `channels/<slug>.json` + skill própria de roteiro (`skills/skill-roteiro-<slug>.md`).
- Duas portas de entrada: `--script-file <path.txt>` (roteiro pronto) OU `--title "..."` (IA gera
  via `script_writer` + skill do canal). São mutuamente exclusivos.
- **Escala horizontal**: fila de jobs file-based (`jobs/pending|running|done|failed/<id>.json`) +
  workers daemon (`w1..w4`) + UI CustomTkinter pra gerenciar tudo. Ver §10A.
- NÃO é um repo git. Os passos de "commit" de planos/skills são pulados.

---

## 2. Pipeline (orquestrado por `run.py:main`)

```
[1] roteiro:
    (a) --script-file <path.txt>   ← roteiro PT-BR pronto
    (b) --title "..."              ← roteirista IA (Claude+skill do canal) gera o roteiro
      → (dry-run para aqui)
  → [2] narração+SRT (DP TTS, single-chunk obrigatório p/ SRT VEO)
  → [2.5] Overlay Planner (Claude API, lê roteiro+SRT, emite overlays com trigger_phrase verbatim)
  → [2bc] Visual Director (Claude API, batches de 30 EM PARALELO, Style Card travado por canal)
  → [3] B-roll (Pexels/Pixabay para kind="stock") — downloads EM PARALELO (Tier 1)
  → [4] Flow DP Desktop (Nano Banana + Veo i2v) → (gate-images para aqui)
  → [4b] overlays sync + Remotion (.mov ProRes alpha) — render EM PARALELO (Tier 1)
  → [5] montagem FFmpeg → video.mp4 — `_render_shot` EM PARALELO (Tier 1)
```

1. **Roteiro** — duas portas (mutuamente exclusivas, validadas pelo `argparse` mutex):
   - `--script-file <path.txt>`: roteiro PT-BR pronto. `voice.build_spec_from_script` cria um
     `VideoSpec` minimal (1 Beat por parágrafo). Cap de 100k chars (single-chunk exigido p/ SRT VEO).
   - `--title "..."`: dispara `script_writer.write_script(channel, title)` que carrega
     `skills/skill-roteiro-<canal>.md` (fallback `skill-roteiro-default.md`) + config do canal
     (`script_template`) + chama Claude API. Resultado vai pelo mesmo caminho do script-file.
2. **Narração + SRT** — `voice.synthesize` (Dark Planner TTS, cloud). Gera `narracao.mp3` +
   `narracao.srt` (word-level) + `narracao.veo.srt` (~8s blocks). Custa 1 crédito.
3. **[2.5] Overlay Planner** — `plan_overlays.plan_overlays`: chama Claude API 1x com
   `skill-overlay-planner`, lê roteiro+SRT word-level, emite overlays (StatOverlay/Compare/Process/
   LowerThird/Title) com `trigger_phrase` substring verbatim de 2-5 palavras. Validação: descarta os
   overlays cuja phrase `overlays.find_phrase_ms` não acha no SRT.
4. **[2bc] Visual Director** — `visual_director.plan_visual_director`: lê SRT VEO (~8s blocks),
   chama Claude API em batches de 30 blocks **em paralelo** (ThreadPoolExecutor, ~8 workers). Cada
   batch recebe o Style Card travado, media_mix, character_descriptors, e os 3 últimos block-texts
   do lote anterior (janela contextual estática). Substitui `spec.beats` por shots. Ver §5.
5. **B-roll** — `broll.resolve_broll` (Pexels/Pixabay) para beats `kind="stock"`.
6. **Flow** — `flow_provider.get_resolve_flow` → `flow_runner_dp` (provider `dp_desktop`): Nano
   Banana (imagem) + Veo i2v (vídeo) para beats `flow`/`still`. Ver §7.
7. **[4b] Overlays** — `overlays.resolve_overlays`: sincroniza ao SRT + renderiza ProRes alpha.
8. **Montagem** — `editor.assemble` (FFmpeg): cada shot vira clipe respirando (trim/slow-mo/
   ken-burns), compõe overlays + legendas karaokê + narração → `video.mp4`. Ver §9.

`--dry-run` para após o roteiro. `--gate-images` para após Nano Banana (revisar antes do Veo).
`--from-spec <spec.json>` reusa um spec (idempotente). `--replan` força refazer overlays + shot-list.
`--no-overlays` pula só os overlays. Setup do canal: `python -m auto_channel.run setup --channel X`.

---

## 3. Módulos

| Arquivo | Papel |
|---|---|
| `run.py` | Orquestrador CLI (argparse). Subcomandos `run` (default) e `setup`. Sem ramos legados — só Visual Director. |
| `claude_api.py` | **`run_claude_json`** — chokepoint HTTP provider-agnóstico. Env vars `CLAUDE_PROVIDER`/`CLAUDE_API_KEY`/`CLAUDE_BASE_URL`/`CLAUDE_MODEL`. Retry com backoff. Reusa `_extract_json_object` p/ tolerar envelopes (`result`/`content`/`structured_output`); **ganhou fallback com `json_repair`** (lib nova) — JSON malformado do Claude/Vexira (ex.: vírgula faltando num payload de ~30k chars) é reparado em vez de estourar `Expecting ',' delimiter` (era a causa raiz de "Visual Director lote N falhou"). |
| `script_writer.py` | **Roteirista IA**: `write_script(channel, title)` — resolve a skill (`config.script_skill` → `skill-roteiro-<canal>` → `default`, **flat ou pasta**), headless-guard (sem perguntas + JSON). **Single-shot** por default; **multi-pass** quando `config.script_passes > 1` (roteiro ~30min): CANON (fatos fixos) → N atos (canon+tail) → revisão opcional. `_target_words` (clamp por `target_word_count_min/max`). Ver §6.1. Trunca em 95k. Acionado por `--title`. |
| `visual_director.py` | **Cérebro editorial**: `plan_visual_director` (batches de 30 EM PARALELO via ThreadPool, reduzido de 50 — lote menor cobre melhor e gera menos JSON malformado), `build_visual_director_prompt` (Style Card + media_mix + character_descriptors + janela contextual estática), `parse_srt_veo_blocks`, `merge_short_blocks`, `_items_to_beats`, `_cap_flow_beats`, `_style_anchor` (fallback), **`_validate_batch`/`_nearest_covered`** (auto-preenche bloco que o Claude esqueceu com still `clip_ref` pro coberto vizinho, em vez de abortar o lote após 3 retries — só aborta se NENHUM bloco foi coberto). |
| `visual_style.py` | **Camada estética opcional por canal**: resolve `user_data/visual_skills/<slug>.json|.md`; custom válida substitui somente o Style Card, custom ausente/inválida cai no padrão sem interromper o vídeo. Extrai âncora curta e trava os prompts finais de Nano Banana + Veo. |
| `plan_overlays.py` | `plan_overlays` — lê roteiro+SRT word-level, chama Claude API com `skill-overlay-planner`, valida cada overlay via `find_phrase_ms` (descarta sem âncora). |
| `setup_wizard.py` | `run_setup(channel_slug, channels_dir)` — intake interativo de 7 perguntas, popula `visual_director.*` em `channels/<slug>.json`. |
| `job_queue.py` | Fila file-based: `enqueue`, `claim_next` (atomic via `os.rename`), `complete`, `fail`, `list_pending/running/done/failed`, `counts`, `cleanup_stale` (PIDs mortos). Aceita `script_file=""` quando `args` tem `--title`. |
| `enqueue.py` | CLI thin wrapper: `python -m auto_channel.enqueue --channel X --script-file Y.txt` OU `--title "..."` (mutex). |
| `worker.py` | Daemon `python -m auto_channel.worker --id wN`. Loop: `claim_next → run subprocess auto_channel.run → complete/fail`. Detecta `--title` em args e NÃO injeta `--script-file` no cmd (evita argparse mutex). |
| `tray_app.py` | Tray icon (`pystray` + `PIL`): badge `P/R/D/F`, menu "Abrir UI completa", start/stop dos 4 workers. Usa `jobs/.ui.lock` (PID) pra trazer UI existente pro foreground. |
| `ui/` | CustomTkinter: `app.py` (window + lazy view loader), `sidebar.py`, `theme.py` (paleta warm cinematic), `components/` (StatCard/JobCard/Toggle/LiveLog), `views/` (dashboard, batch_new, queue, workers, logs, channels, **skills**, settings — mapping PT-BR no sidebar → arquivos em inglês via `VIEW_MODULES`). |
| `ui/views/skills.py` | **Editor de skill de roteiro por canal** (`SkillsView`): dropdown de canais (+`default`), textbox markdown, salva em `skills/skill-roteiro-<slug>.md` (UTF-8/LF) + `skill_loader.clear_cache()`, valida frontmatter (`name`/`description`), buffers por slug (não perde edição ao trocar), importar `.md`/`.txt`, abrir externo. |
| `env_loader.py` | `ensure_env_loaded()` — carrega `auto_channel/.env` automaticamente (python-dotenv + fallback manual; não sobrescreve quem já está no ambiente). Chamado no topo de `run/worker/enqueue/ui/claude_api`. |
| `editor.py` | Montagem FFmpeg: `assemble`, `_render_shot` (`_fit_plan`: trim vs slow-mo), `_resolve_source` (reuso via `clip_ref`; agora segue a CADEIA via **`_follow_ref_chain`** — A reusa B, B reusa C, C tem imagem — até achar o clipe real, com guard anti-ciclo por `order`; antes olhava só 1 nível e caía em footage genérico), `_ken_burns_vf`, composição de overlays + burn de legendas. |
| `overlays.py` | `parse_srt`, `find_phrase_ms`, `compute_rise_ms`, `_compute_item_reveals` (revelação por item), `sync_overlays`, `resolve_overlays`. |
| `voice.py` | `synthesize` (Dark Planner), `build_spec_from_script` (roteiro do usuário → VideoSpec minimal), `parse_srt_words`, `parse_srt`, `probe_duration_ms`. |
| `supabase_settings.py` | **Chave DarkPlanner via Supabase** (novo — integração Syntax): `get_darkplanner_key(access_token, refresh_token)` faz GET `system_settings?key=eq.darkplanner_api_key` autenticado como o usuário (JWT), com refresh do token em 401 (espelha `webhook-server.js` do BBB). `resolve_darkplanner_key(script_file)` acha o `.syntax_meta.json` irmão do roteiro (payload do Syntax gravado pelo bridge), extrai `user_access_token`/`user_refresh_token`, chama `get_darkplanner_key`. Plugado em `run.py` [2/5] antes de `voice.synthesize`. Aditivo: sem meta/JWT (modo standalone) → `None` → cai no `DARKPLANNER_API_KEY` do env. Ver §11. |
| `broll.py` | `resolve_broll`, `fetch_clips` (Pexels/Pixabay). |
| `flow_runner_dp.py` / `flow_dp_backend.py` | Backend Flow via DP Desktop (HTTP 127.0.0.1:7812): `DPDesktopClient`, recuperação de token/api_key. |
| `schemas.py` | `Beat` (Shot), `Overlay`, `VisualEntity`, `VideoSpec`; constantes `BEAT_TYPES`, `BROLL_KINDS`, `MOTIONS`, `SHOT_ROLES`, `OVERLAY_COMPOSITIONS`; `save_spec`/`load_spec`/`slugify`. |
| `skill_loader.py` | `load_skill(name)` — carrega skill **flat** (`skills/<name>.md`) OU **em pasta** estilo Anthropic (`<name>/SKILL.md` + `references/*.md` INLINADOS no corpo, pq o pipeline é headless e o modelo não abre arquivo). Cacheia, tira frontmatter, CRLF→LF. Resolve em `skills/` e na raiz do pacote. |
| `remotion_runner.py` | `render_overlay` — renderiza uma composição Remotion como `.mov` ProRes 4444 alpha. |
| `remotion/src/compositions/` | `neon.ts` (design system) + `StatOverlay`/`CompareOverlay`/`ProcessOverlay`/`LowerThird`/`TitleOverlay`.tsx + `theme/fonts/anim/ui` + `Root.tsx`. |
| `captions.py` | `build_captions_ass` — SRT → ASS karaokê (palavra ativa destacada). |
| `mediautil.py` | `run_ff` (wrapper FFmpeg), `FFmpegError`. |

---

## 4. Config do canal (`channels/<slug>.json`) = o DNA

Tudo que muda por nicho mora aqui. Campos principais:
- `channel`, `niche`, `sub_niche`, `format` (16:9/9:16/1:1), `target_duration_seconds`, `language`.
- `claude_model` (ex.: `claude-sonnet-4-6`); override em runtime via env `CLAUDE_MODEL`.
- `voice`: provider `darkplanner`, `voice_id`, `speed` (ritmo é feito no /generate da plataforma,
  NÃO no FFmpeg — mudar speed = nova geração = 1 crédito).
- **`visual_director`** (o coração do estilo do canal, populado via `setup` ou edição manual):
  ```json
  "visual_director": {
    "enabled": true,
    "style_card": "documentary cinematic 35mm, golden hour, warm orange/teal",
    "media_mix": {"stock": 0.50, "still": 0.35, "flow": 0.15},
    "character_descriptors": ["caminhao Scania R450 branco, faroes LED"],
    "reference_notes": "url ou texto descritivo da referencia visual",
    "audio_policy": "ambient_only",
    "allow_scene_text": false
  }
  ```
- `broll.base_queries` (EN), `editor`, `subtitle` (legenda queimada/karaokê), `flow` (modelos DP,
  paths/auth).
- **Modo enxuto** (opcional, ver §10): `lean_mode` (bool; auto se duração > 600s), `flow_budget`
  (teto de clipes Veo).

### Skill de estilo visual opcional (fixa por canal)

- O padrão continua sendo o `visual_director.style_card` atual; nenhum canal existente precisa migrar.
- O Syntax Desktop administra a personalizada no card **Estilo visual** do detalhe do canal.
- Arquivos locais: `user_data/visual_skills/<slug>.md` + sidecar `<slug>.json` (`schema_version: 1`,
  `active: true|false`). `Voltar ao padrão` só grava `active:false`; o Markdown não é apagado.
- `user_data/` NÃO entra no snapshot/manifesto oficial. O updater preserva a skill personalizada na
  pasta instalada em cada máquina.
- Resolução: custom ativa+válida → substitui só a estética; ausente/desativada/inválida → Style Card
  padrão. O Visual Director técnico (`skill-visual-director`) permanece sempre ativo.
- A âncora da custom é anexada deterministicamente a cada `image_prompt` e `video_prompt`, incluindo
  instrução de `no style drift` no Veo. Isso impede que vídeo cartunizado derive para live action.
- **Calibração de volume** (`visual_director.unique_image_budget` = nº de IMAGENS únicas geradas —
  o resto reusa via `clip_ref`/Ken Burns; `flow_budget` = nº de CLIPES Veo i2v): os clipes Veo são
  o GARGALO real (minutos cada na fila grátis; 30 clipes = horas). Regra prática: calibrar
  `unique_image_budget` ao dinamismo desejado (~1 troca de imagem a cada 20-40s) e `flow_budget` a
  5-10 clipes-chave. O `ecosdasenzala` roda com 110 imagens + 30 clipes em produção
  (`PLANO-ESCALA-E-INTEGRACAO-SYNTAX.md` §2A); o vídeo de validação ponta-a-ponta de 2026-07-08
  (§15) usou uma calibração reduzida (60 imagens + 0 clipes) só pra esse teste.

Canal novo — **2 caminhos** (escolha pela qualidade desejada):

1. **Preferencial — onboarding aqui no chat com Claude (Opus)**: peça ao Claude pra "mapear/
   configurar um canal novo". A skill `skill-channel-onboarding.md` conduz as 7 perguntas (igual
   ao agente Visual Director do DarkPlanner), refina o Style Card iterativamente, sugere
   `media_mix` baseado no nicho, valida coerência, e entrega o JSON COMPLETO pronto pra colar em
   `channels/<slug>.json`. **Custo: $0 da API Vexira** (só usa o plano do chat). Resultado
   superior — Claude refina o Style Card em vez de só armazenar texto cru.
2. **Fallback CLI rápido — `python -m auto_channel.run setup --channel <slug>`**: wizard
   interativo no terminal que faz as 7 perguntas e grava direto em `channels/<slug>.json`. Útil
   se você está scriptando ou não quer abrir o chat. Resultado: estrutura igual, Style Card
   mais cru (só o texto que você digitou, sem refino).

`fatos_mecanicos.json` (10 min real), `fatos_mecanicos_test.json` (120s, validações rápidas).

---

## 5. Visual Director (o cérebro editorial — `visual_director.py`)

A unidade do pipeline é o **Shot** (= `Beat` com timing): `start_ms/end_ms` (do SRT VEO ~8s),
`kind` (`flow`|`still`|`stock`), prompts EN, `motion` (`push_in`/`pan`/`ken_burns`/`slowmo`/`hold`),
`role` (`establish`/`detail`/`emphasis`), `narration_span`, `clip_ref` (reuso).

`plan_visual_director` (espelha o agente Visual Director do DarkPlanner):
1. Lê `narracao.veo.srt` (blocos ~8s) e funde cues curtos (<2.5s).
2. Divide em batches de até **30 blocks** (reduzido de 50 em 2026-07-08 — lote menor = Claude
   cobre melhor + menos JSON malformado no retorno).
3. Dispara TODOS os batches **EM PARALELO** (ThreadPoolExecutor, ~8 workers) via Claude API. Cada
   batch recebe: Style Card travado, media_mix, character_descriptors, reference_notes, audio_policy,
   allow_scene_text, base_queries do canal, e os **3 últimos block-texts do lote anterior**
   (continuidade narrativa via janela contextual estática — sem dependência inter-batch).
4. **Valida cobertura** (`_validate_batch`): blocos que o Claude esqueceu de gerar são
   AUTO-PREENCHIDOS via `_nearest_covered` (cria um still com `clip_ref` pro bloco coberto vizinho)
   em vez de abortar o lote após 3 retries — só aborta se NENHUM bloco do lote foi coberto.
5. Consolida entities por id e cria o `Beat` final via `_items_to_beats` (substitui `spec.beats`).
6. Aplica `_cap_flow_beats` (teto Veo do modo enxuto).

Metodologia editável em `skills/skill-visual-director.md` (regras de mídia stock/still/flow, prompts
EN, fidelidade ao SRT, Style Card, queries stock específicas, continuidade).

**Decisão stock vs gerar** (no system prompt): stock = exterior real, estrada, pátio, oficina real,
cabine real, ações humanas reais; still = explicações visuais, cutaways estáticos, diagramas;
flow = momentos-herói, cutaways mecânicos impossíveis em banco, movimento técnico crucial.

---

## 6. Roteiro do usuário (`--script-file <path.txt>`)

O roteiro vem pronto, escrito por humano ou por outra ferramenta. Não tem geração de roteiro via
LLM no pipeline (era o gargalo das antigas passadas 1 e longform).

- `voice.build_spec_from_script` lê o `.txt`, split por parágrafos (`\n\n`), cria 1 `Beat` de
  `development` por parágrafo. Esses beats são **só pra chunkar TTS** — o Visual Director substitui
  por shots reais a partir do SRT VEO.
- **Cap de 100k chars** (ValueError se ultrapassar): o SRT VEO só é gerado em **single-chunk TTS** do
  DP; se o roteiro estourar e gerar múltiplos chunks, o SRT VEO não vem e o Visual Director quebra.
  Para 10+ min de vídeo, isso fica em ~10-15k chars (folgado).
- Title vem do `--script-file` filename (stem, com `_`→espaço, title-case). Override via spec.json.

### 6.1 Roteirista IA por TÍTULO (`--title`) + skill por canal

Em modo `--title`, `script_writer.write_script` gera o roteiro. A skill é resolvida por:
1. `config["script_skill"]` — override explícito. Aceita **nome flat** (`skills/<x>.md`) OU **pasta**
   estilo Anthropic (`<x>/SKILL.md` + `references/`, inlinados pelo `skill_loader`). É como o canal
   usa uma skill que mora FORA de `skills/` sem instalar cópia (ex.: `ecosdasenzala` →
   `roteiro-historia-viral`).
2. Convenção `skill-roteiro-<canal>` (flat ou pasta).
3. Fallback `skill-roteiro-default`.
- **Headless-guard** (topo do prompt, prioridade sobre a metodologia): proíbe perguntas (assume
  idioma/cenário default) e força saída JSON `{"script": ...}` mesmo a skill dizendo "só texto".
- **Multi-pass** (`config["script_passes"] = N`): single-shot do modelo COMPRIME roteiro longo
  (~14-22min observado, teto ~3500 palavras/chamada). Multi-pass gera em N passadas sequenciais
  (`_write_script_multipass`) pra atingir ~30min. Fluxo (canal `ecosdasenzala`, **4 chamadas**):
  1. **CANON** (passada 0, `build_canon_prompt`): deriva os fatos FIXOS (cenário, **linha_do_tempo**,
     protagonista + **destino único de cada parente**, vilão, **vítima_do_desfecho**, arma, prova +
     **um local fixo**, autoridade, aliados + **parentesco exato da criança**, provérbio). Injetada
     INTEIRA em toda passada → mata contradições de identidade/destino entre atos.
  2. **N atos** (`_build_parts`): `passes=3` (DEFAULT, arco de vingança em 3 atos tailored: Hook+Ato1+
     Prova / Obstáculos+Evento+Clímax / Justiça+CTA) ou `passes=5` (arco de 5). Cada ato recebe a
     CANON + o **tail** do texto já escrito (`_TAIL_CHARS`, não o roteiro inteiro — bound de input).
     **Menos atos = menos emendas = menos contradição nativa** (3 < 5 seams).
  3. **Revisão** (opcional, `config["script_revise"]`, default OFF p/ ecosdasenzala): editor que lê o
     roteiro inteiro + CANON e corrige contradições/duplicação/idades/datas (`build_revision_prompt`).
     Fallback de segurança: se encurtar <80%, mantém o pré-revisão. Era a passada mais cara (~120s).
- **Alvo de palavras** (`_target_words`): `duração × wpm` CLAMPADO por `target_word_count_min/max`
  do `script_template` (antes decorativos, agora guarda-corpo/piso). `wpm_target` é a taxa EFETIVA
  (já inclui o speed do TTS — NÃO multiplicar por speed). O modelo entrega ~75-90% do alvo por ato,
  então o piso é setado ~30% acima do alvo cru pra compensar (ex.: piso 6300 → ~4900 reais → ~30min).
  `CLAUDE_MAX_TOKENS=16000` no `.env` evita corte de token na saída.

---

## 7. Geração visual (Dark Planner Desktop — `flow_*`)

Backend `dp_desktop`: app Dark Planner rodando em **127.0.0.1:7812** como servidor HTTP. Gera
imagem (**Nano Banana 2**) e vídeo (**Veo 3.1 Lite**, fila grátis) i2v. 16 slots (8/conta × 2 contas).
- Pré-requisito: DP aberto + 1+ conta Google logada. Se cair, o estágio Flow falha (`DPError`).
- O `DARKPLANNER_DESKTOP_API_KEY` é **recuperado em runtime** via `GET /api/config` com header
  `X-Session-Token` (lido de `dp_token_file`). Ver §11 (segredos).
- Veo Lite é grátis mas a fila é o GARGALO de escala: ~300+ clipes num vídeo longo afogam a fila
  (jobs ficam `pending`, estouram 1800s, falham). Por isso o **modo enxuto** (§10).

**⚠️ LANES — usar TODAS as contas em paralelo (`_ensure_projects`, default = ON):** no DP, um
PROJETO pertence a UMA conta e TODOS os jobs dele rodam NESSA conta — o `account_id` por-job é
**IGNORADO** (testado ao vivo: forçar um job pra conta 2 ainda roda na conta do projeto). Por isso,
com 1 projeto a 2ª conta NUNCA era usada (ficava em `processed_count: 0` pra sempre). Agora cria-se
**1 projeto por conta ativa** (`lanes`), contas **ordenadas por `account_id`** e projeto nomeado pela
CONTA (slug), não por índice (reuso idempotente). Cada cena vai pra UMA lane; a lane é **PERSISTIDA
no beat** (`beat.flow_account_id`, schemas) quando a imagem é gerada — o **vídeo i2v sempre roda na
conta que gerou a imagem** (o `ref_image_job_id` é por-conta; cross-account = inválido). A atribuição
fresca é por **POSIÇÃO entre os beats DP-bound** (still+flow), NÃO `order % n` (stock beats não chegam
ao DP → `order % n` desbalancearia). **Cada conta roda seu PRÓPRIO loop de ondas EM PARALELO** (lanes
independentes via ThreadPoolExecutor por conta) — a conta mais rápida NÃO espera a mais lenta (antes uma
barreira de onda combinada deixava uma conta ociosa, parecendo serial). Cada lane mantém até
`per_lane_slots` (= `window // n_contas`) em voo na sua conta. `stats`/`save_spec` serializados por lock;
`abort` compartilhado propaga stall entre lanes. `_StallGuard` é **por-lane** (uma conta morta não é
mascarada por uma viva). Dedup é DENTRO de cada lane. Resume
(`--from-spec`) roteia pela lane persistida → estável mesmo se o conjunto de contas mudar; conta sumida
→ re-gera na lane atual (`stats['regen_refs']`, logado). `flow.account_id` pinado ou 1 conta → 1 lane.

**Otimizações de geração (`flow_runner_dp.py`, default = ON, saída idêntica):**
- **Dedup de imagens** (`flow.dedupe_images`, default `true`): beats com `image_prompt` IDÊNTICO
  geram **1 imagem só** (mapeada por `prompt_to_job`); todos os beats que dividem o prompt apontam
  pro mesmo arquivo/`image_job_id`. Saída idêntica, menos chamadas Nano Banana. Desliga com
  `dedupe_images: false`.
- **Persistência do `image_job_id`** (campo novo no `Beat`, sempre ligado): a FASE 1.5 grava o
  `job_id` da imagem no `spec.json`. Na FASE 2 (animação i2v) e em resume/`--gate-images`, o ref é
  reusado **sem re-submeter** a imagem (era ~80s + 1 Nano Banana por beat). Fallback seguro: se o
  ref persistido ficou stale (DP fez GC do job), re-submete a imagem 1x e tenta de novo.
- **Workers ciente de slots** (`flow.max_poll_workers`, default auto): o poll+download concorrente
  usa `_poll_workers` = `min(n_jobs, total_slots)` (teto = slots REAIS do DP, sem piso-16 antigo que
  competia com o dispatcher e piorava o flood). Com backpressure por ondas, `n_jobs`/onda já vem
  ≤ slots. Override explícito por `max_poll_workers: N`.

---

## 8. Overlays / gráficos animados (`plan_overlays.py` + `overlays.py` + Remotion)

Gráficos são **OVERLAYS alpha** (ProRes 4444) compostos SOBRE o footage, ancorados a uma frase da
narração — NÃO são cenas de tela cheia. 5 composições: `StatOverlay`, `CompareOverlay`,
`ProcessOverlay`, `LowerThird`, `TitleOverlay` (em `OVERLAY_COMPOSITIONS`).

- `plan_overlays.plan_overlays` (chamada após `synthesize`, antes do Visual Director) lê o roteiro
  + SRT word-level e chama Claude API 1x com `skill-overlay-planner` p/ decidir frases-âncora. Cada
  overlay vem com `trigger_phrase` VERBATIM (substring contígua de 2-5 palavras). Validação local
  via `find_phrase_ms` descarta overlays sem âncora confiável no SRT.
- `sync_overlays`: acha o `start_ms` pela frase (`find_phrase_ms` — match contíguo ou palavra
  distintiva ≥4 letras; NUNCA palavra comum solta — era a causa de overlay no tempo errado), aplica
  **lead-in** (~250ms), duração mínima 5s e CORTA p/ não invadir o próximo overlay.
- `riseInSeconds` (de `compute_rise_ms`) = quanto a fala do dado dura → as colunas sobem nesse tempo.
- **Revelação por item** (`_compute_item_reveals`): num `CompareOverlay`, cada coluna sobe QUANDO
  seu rótulo é falado no SRT (acha "carro"/"caminhão" em ordem → `props.items[i].revealMs`). O
  Compare ANCORA no 1º item (senão sobem juntas). O `revealMs` é CLAMPADO à janela do overlay (se o
  rótulo é falado fora, stagger curto — senão a coluna nunca aparece).
- `resolve_overlays` renderiza o `.mov` na **janela cortada** (não no `duration_s` bruto — senão 2
  overlays se sobrepõem).
- **Design NEON** (`remotion/src/compositions/neon.ts`): paleta ciano `#00E5FF` / magenta `#FF2EC4`,
  fundo quase preto, glow/bloom (`neonGlowShadow`/`neonTextGlow`), Sora. As 5 composições importam
  de `neon.ts` (consistência). Itere com STILL renderizado (não vídeo inteiro) antes de aprovar.

---

## 9. Montagem (`editor.assemble`)

Cada Shot vira 1 clipe na duração EXATA, RESPIRANDO, sem loop/congelar (`_render_shot` + `_fit_plan`):
- vídeo curto p/ a janela → **slow-mo** (setpts, até ~3x); vídeo longo → trim (janela); imagem →
  **ken-burns**; sem fonte → cor de fallback (ou um clipe do banco). `tpad` clone só segura sobra de
  arredondamento (<~1s), NUNCA `-stream_loop` nem congelamento longo.
- `_resolve_source` reusa o clipe de outro shot via `clip_ref` (gera 1x).
- Compõe overlays (deslocados p/ `start_ms`) + legendas karaokê queimadas + narração numa passada só.

---

## 10. MODO ENXUTO (vídeo longo / escala)

Liga automático quando `target_duration_seconds > 600` (ou `lean_mode: true`). Objetivo: **gerar
MENOS** (a geração de vídeo é o gargalo de custo/tempo).
- Bias a `stock`/`still`/reuso no `visual_director.media_mix`; `flow` (Veo) só nos momentos-herói.
- **Teto determinístico de Veo** (`visual_director._cap_flow_beats`): o excedente de `flow` vira
  `still` (imagem + ken-burns, barato), mantendo os flow ESPAÇADOS. `flow_budget` (default
  `dur//120`, ~1 Veo a cada 2 min). Foi o que faltou no v1 — ~340 clipes Veo afogaram a fila.

---

## 10A. ESCALA: Tier 1 (paralelo intra-vídeo) + Tier 2 (fila/workers/UI)

**Tier 1 — paralelização dentro de 1 vídeo** (sem custo extra, sem tier de plano):
- `broll.resolve_broll`: download Pexels/Pixabay em `ThreadPoolExecutor(8)` — 146 stocks em
  ~6min em vez de ~50min (Pexels free = 200 req/h, 8 workers calibrados pra não estourar).
- `editor.assemble`: `_render_shot` de cada beat em `ThreadPoolExecutor(min(8, cpu))` — 334 shots
  em ~3min em vez de ~18min. Reagrega ordem via dict indexado por `beat.order`.
- `overlays.resolve_overlays`: render Remotion em `ThreadPoolExecutor(4)` — 4 Chromium headless
  simultâneos (>4 satura RAM <16GB). Agrega resultados na thread principal sem Lock.
- `visual_director.plan_visual_director`: batches de 30 blocks em paralelo (já era v8; reduzido de
  50/75 em 2026-07-08 — ver §5). Continuidade via janela contextual estática (sem dependência
  inter-future).
- **Resultado**: vídeo de 45min sai em ~1h21 (era 2h30 antes do Tier 1).

**Tier 2 — escala horizontal entre vídeos** (file-based queue + workers):
- Fila em `auto_channel/jobs/{pending,running,done,failed}/<job_id>.json` + `logs/<job_id>.log`.
  Atomic claim via `os.rename(pending/X → running/X)` (NTFS-safe). Sem Redis, sem Celery.
- Workers `python -m auto_channel.worker --id wN`. Cada worker: loop `claim_next → subprocess
  auto_channel.run → complete()`. SIGINT graceful.
- **⚠️ USE 1 WORKER, NÃO 4 (com 1 DP / 2 contas).** Gotcha gravado a ferro: rodar N workers em
  paralelo NÃO acelera nada — todos disputam os MESMOS 16 slots do DP (8/conta × 2). Pior: N vídeos
  × ~160 imagens **AFOGAM a fila do DP** (anti-burst 7-18s/job) → as imagens estouram o
  `image_timeout_s` (600s) presas em `pending` e FALHAM em massa → vídeos quebrados. **1 worker =
  1 vídeo por vez = fila saudável = MESMA velocidade real (o DP é o teto), zero falha.** `iniciar_workers.bat`
  sobe 1 worker de propósito. Pra escalar de verdade: **+ contas Google no DP** (mais slots), e só
  então `+1 worker por ~2 contas`.
- Schema do JSON em cada estado: ver `job_queue.py:241+`. Campos chave: `channel`, `script_file`
  (vazio em modo `--title`), `args` (extras pro run.py), `priority`, timestamps, `worker_id/pid`.
- UI CustomTkinter (`pythonw -m auto_channel.ui`) é a porta principal: dashboard, fila, workers,
  logs (live tail), canais, **skills** (editor de skill de roteiro por canal), settings. Tema warm
  cinematic (`#1a1612` + âmbar `#C8814A`).
- Atalhos `.bat` em `auto_channel/`: `abrir_ui.bat`, `abrir_tray.bat`, `iniciar_workers.bat`
  (duplo clique do Explorer; cada `.bat` faz `cd /d "%~dp0.."` antes pra rodar como pacote).
- **Throughput real (2 contas DP, 1 worker serial)**: ~10 vídeos em ~8h (gargalo é o Nano Banana
  do DP Desktop, ~3.76 img/min total — ~135-160 imagens por vídeo). +1 worker NÃO ajuda (mesmo DP);
  + contas DP ajuda (dobra slots → ~2x).
- **Recuperação (retomar vídeo parcial sem re-gastar TTS):** `run.py --channel X --from-spec
  <run>/spec.json` — idempotente: reusa roteiro/narração/visual plan e só re-gera os beats sem
  `image_file`/`clip_file`. Útil quando um lote falhou no Flow (ex.: flood). Rode SERIAL (1 por vez).

**5 flags novas no `run.py` (v9, conectam toggles da UI ao pipeline)**:
- `--no-motion` → `config['editor']['motion'] = False` (still cover estático em vez de ken-burns).
- `--target-duration N` → override de `target_duration_seconds` (afeta lean_mode + flow_budget).
- `--quality 720p|1080p` → override de `flow.quality`.
- `--aspect 16:9|9:16|1:1` → override de `format`.
- `--flow-budget N` → override do teto Veo do `_cap_flow_beats`.

### Hardening v10 (blindagem pós-incidente flood/RAM — tudo aditivo, default seguro)

Auditoria de confiabilidade fechou os buracos que se compunham no desastre real
(4 workers → flood do DP → vídeo-lixo entregue como sucesso → ffmpeg órfão comendo RAM):

- **1 worker é ESTRUTURAL, não conselho.** `job_queue.safe_worker_count()` (default **1**, env
  `AUTO_CHANNEL_WORKERS` clampa 1–8) é a fonte ÚNICA; UI/tray/dashboard leem dela (antes a UI tinha
  "Start all 4" + tray "Start 4 workers" + dashboard com flag errada `--worker-id` → 3 botões que
  afogavam o DP). Escale só com `AUTO_CHANNEL_WORKERS=N` **depois** de + contas Google no DP.
- **Backpressure anti-flood** (`flow_runner_dp`): imagens/vídeos submetidos em **ONDAS** de
  `flow.max_in_flight` (default = slots reais do DP) — submete → baixa → próxima onda. Mantém a fila
  do DP rasa, nenhum job fica preso 600s. `_poll_workers` capado nos slots reais (sem piso-16 antigo).
  Dedup-first (agrupa por prompt ANTES de submeter) também mata a re-tentativa N× de prompt rejeitado.
- **StallGuard** (`flow.stall_abort_s`, default **600s** — era 120s até 2026-08-06, curto demais: o
  DP grátis parqueia job SAUDÁVEL em `pending` por 200-310s e o guard matava run com a conta viva;
  stall de fila também deixou de aposentar modelo da cadeia, só re-tenta o mesmo): se NENHUM job sai de `pending` no prazo, aborta
  a onda cedo com `DPError` claro (DP afogado/fora) em vez de esperar 600s por beat.
- **Refresh de token 401** (`flow_dp_backend`): token stale (DP auto-atualizou) re-lê o `dp_token.txt`
  e re-tenta 1x, em vez de derrubar o vídeo. 401/403 entram no caminho de refresh.
- **Gate de falha** (`run.py`): se o Flow falha ≥50% (`flow.fail_abort_ratio`), **aborta ANTES de
  montar** — não gera mais vídeo-lixo com stock aleatório reportado como sucesso. Escape: `--allow-partial-flow`.
- **ffmpeg nunca órfão** (`mediautil.run_ff`): `Popen` + grupo de processo + `atexit`/timeout matam a
  ÁRVORE. Stop da UI/tray/worker usa `job_queue.kill_proc_tree` (taskkill /T) → mata run.py + ffmpeg
  netos. Pool de render por **RAM** (`editor._render_pool_size`, teto 4 se <16GB). `_edit/` é limpo no
  fim (`--keep-temp` mantém). `filter_complex` vai pra arquivo (`-filter_complex_script`) — não estoura
  a linha de comando do Windows com muitos overlays.
- **Pausa que pausa**: o worker LÊ `jobs/.paused` (`job_queue.is_paused`) no topo do loop (antes a UI
  escrevia mas ninguém lia). **Requeue de órfãos**: `cleanup_stale` devolve job de worker morto pra
  `pending/` com `attempts` (cap `AUTO_CHANNEL_MAX_ATTEMPTS`, default 1) em vez de morrer em `failed/`.
- **Cancel cirúrgico**: worker grava `run_pid` (`job_queue.annotate_running`); a UI cancela SÓ o job
  (mata o run.py) sem derrubar o worker.
- **Resume sem re-TTS**: `run.py` recupera `narracao.mp3` por convenção se o spec não registrou
  (crash entre gerar o mp3 e salvar). `save_spec` é **atômico** (tmp + `os.replace`).
- **Guard de SRT VEO**: `voice.synthesize` aborta ANTES do 1º TTS se o roteiro gera multi-chunk (o SRT
  VEO só sai single-chunk) — não gasta crédito pra descobrir tarde. Override: `voice.allow_multichunk`.
- **Claude retry distingue permanente** (`claude_api`): 400/401/403 (`ClaudeApiPermanentError`) NÃO
  são re-tentados (chave inválida = abortar na hora). `max_tokens` por-chamada (atos/revisão longos).

### Frente 1 v11 (confiabilidade 24/7 — sobrevive a logoff/sleep e falha transitória de DP)

Fecha as falhas de AMBIENTE dos 7 failed reais de 15/jun (Windows dormiu/deslogou de
madrugada: exit 0xC000026B / 0x40010004). Tudo aditivo; ver `PLANO-ESCALA-E-INTEGRACAO-SYNTAX.md` §3.

- **Anti-sleep durante job** (`worker._set_keep_awake`): `SetThreadExecutionState(ES_CONTINUOUS |
  ES_SYSTEM_REQUIRED)` via ctypes na main thread enquanto o job roda; libera no idle. Display
  pode apagar; a máquina não dorme. No-op fora do Windows. NÃO cobre logoff manual — isso é o sweep.
- **Auto-resume de falha de ambiente** (`job_queue.sweep_environment_failures`): no boot do worker
  E periodicamente no idle, varre `jobs/failed/` por exit codes de ambiente (allowlist
  `_ENV_EXIT_CODES`: 0xC000026B, 0x40010004, 0xC0000142, 0xC000013A) e re-enfileira. Se o run já
  tem `spec.json` (achado via `parse_run_dir_from_log` — run.py imprime `Run dir:` no log), o job
  vira resume `--from-spec` (idempotente, NÃO re-gasta TTS/roteiro; `_rewrite_args_for_resume`
  tira `--title`/`--script-file` dos args e zera `script_file` pro worker não re-injetar). Sem
  spec → requeue com args originais. Guard de idade: só falhas dos últimos 3 dias (boot não
  ressuscita fila antiga em massa); `--sweep-all` ignora.
- **Requeue de falha transitória** (`job_queue.is_transient_error` + `requeue_running`): quando o
  run.py falha e o tail do log casa padrões transitórios (`_TRANSIENT_ERROR_PATTERNS`: StallGuard,
  timeout, WinError 10061, HTTP 429/5xx, overloaded...), o worker re-enfileira direto de running/
  → pending/ (com conversão pra `--from-spec` se houver spec) em vez de `fail()`. Erro permanente
  (ValueError, KeyError, roteiro >100k...) NÃO casa → failed/ como antes.
- **Cap próprio**: `job_queue.retry_attempts_cap()` — env `AUTO_CHANNEL_RETRY_ATTEMPTS`, default
  **2**, clamp [0,5], 0 desliga. Separado do `AUTO_CHANNEL_MAX_ATTEMPTS` do cleanup_stale (worker
  morto) de propósito: semânticas e caps independentes.
- **Watchdog one-shot**: `python -m auto_channel.worker --id sweep --sweep` (ou `varredura.bat`;
  `--sweep-all` pra falhas antigas) — roda cleanup_stale + sweep e sai. Agendável no Task
  Scheduler, mas o worker já se auto-cura no boot/idle.

---

## 11. SEGREDOS

Chaves moram em `auto_channel/.env` (gitignored, nunca commitar). Os entry points
(`run.py`, `worker.py`, `enqueue.py`, `ui/app.py`, `claude_api.py`) chamam
`env_loader.ensure_env_loaded()` no topo — `.env` é carregado automaticamente, sem
precisar exportar no PowerShell. Vars já presentes em `os.environ` têm prioridade
(quem exportou no shell ganha do `.env`).

Conteúdo típico do `.env`:
```
# IA Claude (UNICO PROVIDER: Vexira, shortcut Anthropic-compat)
CLAUDE_API_KEY=csk-...
CLAUDE_MODEL=claude-sonnet-4-6
# CLAUDE_BASE_URL=  # opcional, default: https://api.vexira.org/anthropic/v1/messages

# TTS narracao (Dark Planner cloud)
DARKPLANNER_API_KEY=dpk_...

# B-roll
PEXELS_API_KEY=...

# Supabase (opcional — so quando o roteiro chega via bridge do Syntax; ver supabase_settings.py)
# SUPABASE_URL=https://ueovchqynmrsgfmvvoxo.supabase.co
# SUPABASE_ANON_KEY=...
```

- **`DARKPLANNER_API_KEY` (TTS) via Supabase quando vem do Syntax** (novo, `supabase_settings.py`):
  `resolve_darkplanner_key(script_file)` acha o `.syntax_meta.json` irmão do roteiro (gravado pelo
  `webhook-bridge.js`), extrai o JWT do usuário (`user_access_token`/`user_refresh_token`) e busca
  `system_settings.darkplanner_api_key` no Supabase (RLS `authenticated`-only, refresh em 401,
  espelha o `webhook-server.js` do BBB). Plugado em `run.py` [2/5] antes de `voice.synthesize`.
  Aditivo: sem meta/JWT (modo standalone via `--title`/CLI direta) → `None` → cai no
  `DARKPLANNER_API_KEY` do `.env` normal. Exige `SUPABASE_URL`+`SUPABASE_ANON_KEY` (a anon key é
  pública por design — a RLS que protege).
- **Claude API**: provider **único é Vexira** (gateway Anthropic-compat com header
  `x-api-key + anthropic-version`). **NÃO usamos API direta da Anthropic.**
  `claude_api.py` tem default fixo no Vexira; `CLAUDE_BASE_URL` só serve pra
  apontar pra outro endpoint Anthropic-compat se um dia precisar.
- **`DARKPLANNER_DESKTOP_API_KEY` (Flow)**: NÃO vai no `.env`. **Recuperado em runtime**
  via `GET http://127.0.0.1:7812/api/config` com `X-Session-Token` (de `dp_token.txt`,
  em `flow.dp_token_file`). Nunca persistido.
- Regra: `.env` nunca versionado. Confirme que `.env` está no `.gitignore` antes de
  qualquer commit (este projeto não é repo git, mas a regra vale se virar).

---

## 12. Rodar

```powershell
cd "D:\Nova pasta (2)\Nova pasta (2)"
# 1) setup do canal (1 vez): intake de 7 perguntas, popula visual_director.*
python -m auto_channel.run setup --channel <slug>

# 2) chaves inline (todas):
$env:CLAUDE_API_KEY = '...'; $env:CLAUDE_BASE_URL = '...'; $env:CLAUDE_MODEL = '...'
$env:DARKPLANNER_API_KEY = '...'; $env:PEXELS_API_KEY = '...'

# 3) dry-run (so o spec, sem TTS/IA):
python -m auto_channel.run --channel fatos_mecanicos_test --script-file roteiro.txt --dry-run

# 4a) video completo a partir de roteiro pronto (precisa DP Desktop aberto p/ Flow):
python -u -m auto_channel.run --channel fatos_mecanicos_test --script-file roteiro.txt

# 4b) video completo a partir de TITULO (roteirista IA gera o roteiro):
python -u -m auto_channel.run --channel ecosdasenzala --title "A ESCRAVA que serviu CALDO de COBRA: o Veneno que nao Sai Fervendo"

# 5) retomar / re-planejar um spec existente (sem refazer narracao):
python -u -m auto_channel.run --channel <slug> --from-spec "<run>\spec.json" --replan

# 6) com overrides editoriais (v9):
python -u -m auto_channel.run --channel <slug> --title "..." \
  --quality 1080p --aspect 16:9 --target-duration 1800 --flow-budget 22 --no-motion
```
Flags úteis: `--gate-images`, `--no-flow`, `--no-broll`, `--no-overlays`, `--no-subtitles`,
`--no-visual-plan`, `--no-motion`, `--replan`, `--target-duration`, `--quality`, `--aspect`,
`--flow-budget`, `--claude-model`, `--claude-timeout`, `--output-root`. Saída em
`auto_channel/runs/<timestamp_slug>/` (roteiro.txt, narracao.*, spec.json, flow_clips/, flow_images/,
overlays/, _edit/, video.mp4).

### Interface UI (recomendado pro fluxo diário)

Atalhos `.bat` em `auto_channel/` (duplo clique do Explorer — fazem `cd /d "%~dp0.."` antes):
- **`abrir_ui.bat`** → janela principal CustomTkinter (porta principal pro user).
- **`abrir_tray.bat`** → tray icon com badge P/R/D/F + menu "Abrir UI completa".
- **`iniciar_workers.bat`** → sobe **1 worker** (serial; mais de 1 afoga o DP — ver §10A).

Camadas operacionais (todas escrevem/leem o mesmo `jobs/` file-queue):

```powershell
# Janela principal: dashboard, fila, workers, logs, canais, config.
pythonw -m auto_channel.ui

# Tray icon — foca UI existente via jobs/.ui.lock (PID) em vez de abrir nova.
pythonw -m auto_channel.tray_app

# Worker daemon (USE 1 SO com 1 DP/2 contas — mais afoga a fila do DP; ver §10A).
python -m auto_channel.worker --id w1

# Enfileirar um job pela CLI (alternativa ao botao "Nova" na UI):
python -m auto_channel.enqueue --channel ecosdasenzala --title "Por que..."
python -m auto_channel.enqueue --channel ecosdasenzala --script-file roteiro.txt
```

**Fluxo do dia (10 vídeos)**:
1. (1x por canal novo) "Skills" → escolhe o canal → cola/edita a metodologia de roteiro → "Salvar".
2. Abre `iniciar_workers.bat` (**1 worker** idle — NÃO suba mais, afoga o DP, ver §10A).
3. Abre `abrir_ui.bat` → "Nova" → modo "Gerar via IA" → cola 10 títulos → "Enfileirar 10 jobs".
4. O worker processa **1 vídeo por vez** (serial) → ~8h pra 10 vídeos (gargalo = Nano Banana do DP).
5. Acompanha pelas telas "Dashboard" (macro), "Fila" (job a job), "Logs" (tail em real-time).
6. Quando done, botão "▶ Abrir vídeo" no card abre o `runs/<ts>/video.mp4` no player Windows.

---

## 13. Testes

`python -m pytest auto_channel/tests -q` (de `D:\Nova pasta (2)\Nova pasta (2)`). **169 testes** em verde:
- Visual Director (parse SRT VEO, merge curto, batches, `_cap_flow_beats`).
- Encaixe do montador (`_fit_plan` com warning slowmo >18.8%).
- Sincronia de overlays (âncora, clamp, reveal por item).
- Skills (injeção + fallback `skill-roteiro-default`).
- Roteirista IA (`test_script_writer.py`: fallback skill, truncate cap 95k, mutex
  `--title` × `--script-file`, `script_skill` override, multi-pass (canon+atos+revisão) × single-shot,
  tail-não-texto-inteiro, `_target_words` clamp, revisão fallback/skip).
- Skill loader em pasta (`test_skill_loader.py`: SKILL.md + references inlinados, sem references,
  bundle real `roteiro-historia-viral`).
- Fila + worker (`test_job_queue.py`: 13 testes — enqueue/claim atomic/complete/fail + 5 testes
  pós-fix v9 cobrindo title-mode no `worker._run_job`).
- **Geração Flow (`test_flow_runner_dp.py`: 17 testes)** — `_poll_workers` (cap nos slots reais),
  dedup de imagens por prompt idêntico (on/off), persistência do `image_job_id` (resume sem
  re-submit + fallback), **backpressure por ondas** (todos os beats geram), **StallGuard** (aborta DP
  afogado), **lanes multi-conta** (2 contas → 2 projetos, distribuídas/balanceadas; account_id pinado →
  1 lane; **balance por posição** com stock interleaved; **resume roteia pela conta persistida** sem
  re-gerar; **resume re-gera quando a conta da imagem sumiu** (não usa ref cross-account); **reuso de
  projeto valida a conta**).
- **Hardening v10 (`test_hardening.py`: 14 testes)** — `safe_worker_count`/`configured_worker_ids`
  (default 1 + env clamp + fallback), `kill_proc_tree` no-op, `is_paused`, `cleanup_stale` requeue com
  attempts cap (+ `MAX_ATTEMPTS=0` desliga), `annotate_running` grava `run_pid`, claude retry permanente
  × transitório, `_dedup_paragraphs`, piso do validador de ato, broll pula query vazia, `save_spec`
  atômico, **stock:0 hard enforce** (`_enforce_no_stock` converte stock vazado → still gerado).
- **Frente 1 v11 (`test_frente1.py`: 19 testes)** — sweep de falha de ambiente (requeue como
  `--from-spec`, ignora exit não-ambiente, requeue raw sem spec, cap de attempts, guard de idade
  3 dias + `--sweep-all`), `retry_attempts_cap` (default 2 + clamp + fallback), `is_transient_error`
  (4 positivos × 4 negativos), `requeue_running` (converte pra from-spec, respeita cap),
  `parse_run_dir_from_log` (última ocorrência), `_set_keep_awake` no-op seguro, `--sweep` CLI one-shot.
- **Robustez Visual Director/editor 2026-07-08** — `test_claude_json_repair.py` (6: fallback
  `json_repair` pra JSON malformado do Claude/Vexira em `_extract_json_object`),
  `test_visual_director_autofill.py` (6: `_validate_batch`/`_nearest_covered` auto-preenche blocos
  esquecidos, batch de 30, só aborta se nenhum bloco foi coberto), `test_editor_reuse_chain.py`
  (4: `_resolve_source`/`_follow_ref_chain` segue cadeia multi-nível de `clip_ref` com guard
  anti-ciclo por `order`).
- **Chave DarkPlanner via Supabase** (`test_supabase_settings.py`: 11) — `get_darkplanner_key`
  autenticado por JWT + refresh em 401, `resolve_darkplanner_key` via `.syntax_meta.json` irmão,
  fallback pro `DARKPLANNER_API_KEY` do env quando não há meta/JWT.
Render visual é validado por smoke-render + frames (não unit test). UI é validada por import
+ instanciação (não smoke visual).

---

## 14. Convenções e gotchas

- **`run_claude_json` é o único ponto de IA.** Agora é HTTP (`claude_api.py`), provider-agnóstico
  via env vars `CLAUDE_PROVIDER`/`CLAUDE_API_KEY`/`CLAUDE_BASE_URL`/`CLAUDE_MODEL`. Retry com
  backoff exponencial. Latência: segundos por call (vs 3-5 min do antigo CLI).
- Para descobrir modelos disponíveis no provider: `python -m auto_channel.claude_api list-models`.
  Para smoke test rápido: `python -m auto_channel.claude_api smoke "ola"`.
- **Batches do Visual Director rodam EM PARALELO** (ThreadPoolExecutor, ~8 workers). Continuidade
  entre lotes é via janela contextual ESTÁTICA (3 últimos block-texts do lote anterior, pré-
  computados antes do paralelismo) — sem dependência inter-future.
- **Roteiro: duas portas** (mutuamente exclusivas no `argparse`):
  - `--script-file <path.txt>` (roteiro pronto). Cap de 100k chars (single-chunk TTS).
  - `--title "..."` (roteirista IA via `script_writer` + `skill-roteiro-<canal>.md`). Cap de 95k
    chars no output (TTS limite 100k).
- **Mutex --title × --script-file** (gotcha gravado a ferro pra não voltar): `worker._run_job`
  detecta `--title` em `extra_args` e NÃO injeta `--script-file` no cmd. `job_queue.enqueue`
  aceita `script_file=""` quando args tem `--title`. `enqueue.py` CLI usa `mutually_exclusive_group`.
  Bug histórico: passar ambos faz `run.py` cuspir `argument --title: not allowed with...`.
- **`CREATE_NO_WINDOW` em todos os subprocess Windows** (ffmpeg, ffprobe, remotion/npx, worker
  spawn). Sem isso, Tier 1 paralelo abria 8 janelas CMD piscando ao mesmo tempo. Padrão:
  `creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0`. Aplicado em
  `mediautil.py`, `editor.py`, `remotion_runner.py`, `tray_app.py`.
- `skill_loader` faz CRLF→LF (Windows) e tira frontmatter.
- Logs `1>` em PowerShell saem em UTF-16 com BOM (chars espaçados); decodifique com `Get-Content`.
- `PEXELS`/`DARKPLANNER` keys: ver §11. `Remove-Item` em paths do projeto pode ser bloqueado pelo
  sandbox — use Python (`os.remove`/`shutil.rmtree`) para limpar temporários.
- Remotion pin 4.0.429; compositions são overlays alpha (fundo transparente), fora da zona da
  legenda (bottom ~22%). `remotion_runner` resolve o path do props.
- **UI**: janela cabe em laptop 1366×768 (mínimo `1100×680`, auto-centraliza, força foco). Mapping
  PT-BR no sidebar (`nova/fila/canais/config`) → arquivo em inglês (`batch_new/queue/channels/settings`)
  via `VIEW_MODULES` em `ui/app.py`. Não renomear arquivos sem atualizar o mapping.
- Skills de metodologia (markdown) são editáveis SEM tocar no código — é o mecanismo de
  universalidade. Externas instaladas em `.agents/skills/` (`remotion-best-practices`, `motion-design`)
  são referência de design, locais (não global).
- **DP Desktop se auto-atualiza e REVERTE o patch do token** (padrão recorrente, visto 3 updates
  em ~1 dia: 1.0.46→1.1.3→1.1.5). Cada update substitui o `app.asar` e apaga o `dp_patch`.
  Sintoma: HTTP 401 "Token de sessão inválido" nas rotas internas + job preso em `pending`. Fix:
  DP **fechado** → `py -3.10 dp_patch.py apply` (NÃO `reapply` — o backup é da versão antiga) →
  reabre o DP. Detalhe completo em `DP_INTEGRATION.md`. Fonte real de instabilidade recorrente;
  considerar migrar a geração pro caminho Playwright (`flow_engine`, F1 lanes) que não depende do DP.

---

## 15. Estado / roadmap

**Marco 2026-07-08 — primeiro vídeo completo ponta-a-ponta:** `video.mp4` (34min, 1920x1080 h264,
canal `ecosdasenzala`, drama histórico) validou a cadeia inteira pela primeira vez: áudio Dark
Planner (TTS) → roteiro Vexira/`claude-sonnet-4-6` → Visual Director → 60 imagens no DP Desktop →
overlays Remotion → montagem FFmpeg. **0 cenas com footage genérico**, qualidade profissional
(legenda karaokê laranja + overlays StatOverlay animados). Chegou lá depois de **3 fixes de
robustez** commitados na sessão:
- **`claude_api.py` (commit `20f4a1b`)**: `_extract_json_object` ganhou fallback com `json_repair`
  (lib nova, adicionada ao `requirements.txt`) — quando o Claude/Vexira devolve JSON malformado
  (vírgula faltando num JSON de ~30k chars), em vez de falhar, repara e parseia. Era a causa raiz
  de "Visual Director lote N falhou: Expecting ',' delimiter". Testes:
  `tests/test_claude_json_repair.py` (6).
- **`visual_director.py` (commit `c14f51e`)**: (a) `_validate_batch` AUTO-PREENCHE blocos que o
  Claude esqueceu de gerar (`_nearest_covered`) — cria um still com `clip_ref` pro bloco coberto
  vizinho, em vez de abortar o lote após 3 retries (era "visual director nao cobriu blocos
  [47,48,49,50]"). Só aborta se NENHUM bloco foi coberto. (b) batch reduzido de 50→**30** blocos
  por lote (`chunk_blocks`/`plan_visual_director`) — lotes menores = Claude cobre melhor + menos
  JSON malformado. Testes: `tests/test_visual_director_autofill.py` (6).
- **`editor.py` (commit `ff958dc`)**: `_resolve_source` agora segue a CADEIA de `clip_ref` via
  `_follow_ref_chain` (A reusa B, B reusa C, C tem imagem) até achar o clipe real, com guard
  anti-ciclo por `order`. Antes olhava só 1 nível e caía em footage genérico — era a causa de "57
  cenas flow/still SEM clipe próprio" quando o enforcement do `unique_image_budget` rebaixa um
  master a reuso sem re-apontar os dependentes. O aviso de fallback do editor também usa
  `_follow_ref_chain` agora. Testes: `tests/test_editor_reuse_chain.py` (4).

Suíte total: **169 passed**.

**Também nesta sessão — `supabase_settings.py` (novo, commit `6c053aa`):** a chave de TTS
DarkPlanner (`darkplanner_api_key`) passa a poder vir do Supabase (`system_settings`, protegida
por RLS `authenticated`-only) via o JWT do payload do Syntax, em vez de só do `.env` local —
`resolve_darkplanner_key(script_file)` acha o `.syntax_meta.json` irmão do roteiro,
`get_darkplanner_key` faz o GET autenticado com refresh de token em 401 (espelha o padrão do
`webhook-server.js` do BBB). Plugado em `run.py` [2/5] antes de `voice.synthesize`; aditivo — sem
meta/JWT (modo standalone) cai no `DARKPLANNER_API_KEY` do env como sempre. Exige
`SUPABASE_URL`+`SUPABASE_ANON_KEY` no `.env`. Testes: `tests/test_supabase_settings.py` (11). Isso
confirma e fecha o modelo de integração Syntax↔auto_channel = modelo BBB (Syntax manda só o TEXTO
do roteiro + `voice_id`/`voice_effects`/`canal_pasta`/JWT via webhook; quem gera o áudio é a
automação) — ver `PLANO-ESCALA-E-INTEGRACAO-SYNTAX.md` §5.

Construído e testado (ver `memory/auto-channel-v2-srt-driven.md` para o histórico v2→v7,
`a-parada-o-clever-pizza.md` para o pivot v8):
- **v9 (atual):** Roteirista IA (`--title` + `script_writer` + skill por canal); fila file-based
  (`job_queue`) + workers daemon (`worker.py`); UI completa CustomTkinter com 7 telas +
  componentes reutilizáveis (`StatCard`, `JobCard`, `LiveLog`, `LabeledToggle`); tray icon
  (`tray_app`); Tier 1 paralelo (broll/editor/overlays); 5 flags novas no `run.py`
  (`--no-motion`, `--quality`, `--aspect`, `--target-duration`, `--flow-budget`); atalhos `.bat`;
  provider Vexira validado end-to-end (`csk-...` + `https://api.vexira.org/anthropic/v1/messages`);
  canal `ecosdasenzala` com skill Storyland destilada de 5 roteiros reais do nicho (43k a 106k
  views); `CREATE_NO_WINDOW` em todos os subprocess Windows; mutex `--title` × `--script-file`
  blindado em 4 arquivos.
- v8: Roteiro do usuário (`--script-file`); Visual Director DP-style com Style Card por canal;
  Claude API HTTP provider-agnóstico (substitui CLI 3-5 min/call); batches do Visual Director em
  paralelo; Overlay Planner separado; legados removidos.
- v2→v7: Pipeline SRT-driven, montador que respira, overlays sincronizados, design NEON.

Pendente / em discussão:
- **Smoke E2E real com 1 vídeo Storyland completo via UI** (queima crédito DP; depende do user).
- **Style Card por imagem de referência** (Claude com vision extrai automático em vez de texto).
- **Música de fundo no ritmo dos cortes; upload YouTube.**
- **Mais contas DP** (escala Nano Banana além das 2 atuais → quebra teto de ~10 vídeos/dia).
- **Gemini Image API** como alternativa ao Nano Banana DP (ilimitado mas pago, ~$5/vídeo).
