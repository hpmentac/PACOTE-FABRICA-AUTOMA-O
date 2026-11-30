# auto_channel

Automação parametrizável por **DNA de canal** (1º canal: **Fatos Mecânicos**), no padrão do `fruit_novela`:
cada canal é uma config em `channels/<slug>.json` derivada do `diagnosis.json` da skill de DNA.

Pipeline MVP (do tema a 1 vídeo):

1. **Roteiro** — Claude CLI (`claude -p --json-schema --model claude-sonnet-4-6`) → `VideoSpec` (título + beats + queries de B-roll).
2. **Narração + legenda** — **Dark Planner** (`X-API-Key: dpk_...`): `POST /generate` → poll `GET /status/{id}` → `GET /download/{id}` devolve MP3 + **SRT word-by-word** (já sincronizado) + SRT VEO (8s). **Sem Whisper, sem ASS.** Doc completa na skill `dark-planner`.
3. **Timing dos beats** — casa cada beat com o SRT word do Dark Planner (parser robusto a agrupamento).
4. **B-roll** — Pexels (fallback Pixabay) por query de cada beat, com cache global em `_broll_cache/`.
5. **Montagem** — FFmpeg: corta/loopa o B-roll por beat, concatena, sobrepõe a narração, queima o **SRT** (opcional, via `force_style`).

> Não copia código de outras automações. Importa `flow_auto.py` só na **fase 2** (Flow/Veo para cenas geradas), sem alterá-lo.

## Pré-requisitos

- `claude` CLI, `ffmpeg`/`ffprobe` (já instalados).
- Python: `requests` (já instalado). **`json_repair`** (novo — repara JSON malformado que o
  Claude/Vexira às vezes devolve em respostas longas; usado por `claude_api.py`).
- **`DARKPLANNER_API_KEY`** — gere em app.darkplanner.com.br → "Meu Plano" → "Gerar Chave de API" (mostrada 1x, formato `dpk_...`). `setx DARKPLANNER_API_KEY <key>`
- **`PEXELS_API_KEY`** — grátis em pexels.com/api. `setx PEXELS_API_KEY <key>` (opcional `PIXABAY_API_KEY`).
- **(opcional, só integração Syntax)** `SUPABASE_URL` + `SUPABASE_ANON_KEY` — quando o roteiro
  chega via bridge do Syntax Desktop (`.syntax_meta.json` com o JWT do usuário), a
  `DARKPLANNER_API_KEY` é resolvida em runtime a partir do Supabase `system_settings` em vez do
  `.env` (`supabase_settings.py`). Sem essas vars, cai no fallback `DARKPLANNER_API_KEY` normal.

## Configurar a voz (uma vez)

```powershell
python -m auto_channel.voice --list-voices
```
Copie o `id` de uma voz masculina PT-BR para `voice.voice_id` em `channels/fatos_mecanicos.json`.

## Uso

```powershell
cd "D:\Nova pasta (2)\Nova pasta (2)"

# Só o roteiro (sem custo de Talkify/Pexels) — valida a coerência com o DNA:
python auto_channel\run.py --channel fatos_mecanicos --tema "Por que caminhoes tem tantas marchas" --dry-run

# Vídeo completo:
python auto_channel\run.py --channel fatos_mecanicos --tema "Por que caminhoes tem tantas marchas"
```

Saída por vídeo em `auto_channel/runs/<timestamp_slug>/`: `spec.json`, `roteiro.txt`, `narracao.mp3`,
`narracao.srt`, `narracao.veo.srt`, `video.mp4`.

## Flags

- `--dry-run` — só roteiro + spec.
- `--no-broll` — pula download (usa fallback de cor sólida).
- `--no-subtitles` — não queima a legenda SRT no vídeo (sobrescreve `subtitle.burn_in`).
- `--claude-model` — override do modelo.
- `--output-root` — onde salvar os runs.

## Escala / outros canais

Crie `channels/<novo_slug>.json` (do `diagnosis.json` do canal) e rode `--channel <novo_slug>`. Mesmo código.

## Fase 2 (depois do MVP)

`flow_runner.py` (Flow/Veo via `flow_auto.py`) para beats `kind:"flow"`; gráficos animados (Remotion como clipes);
música de fundo; upload YouTube; scraping Mixkit/Coverr; gerador automático de config a partir do `diagnosis.json`.
