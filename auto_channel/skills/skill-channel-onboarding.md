# Channel Onboarding Skill (Claude no chat)

## Quando usar

Use SEMPRE que o usuario disser que vai **mapear / configurar / criar / onboardar** um canal
novo do `auto_channel`. Sinais: "vamos configurar um canal", "preciso instalar canal X",
"quero criar um canal de [nicho]", "mapeia esse canal aqui no chat", "vamos fazer o setup".

NAO use pra rodar / gerar video / debugar pipeline.

## Por que aqui no chat e nao no `setup_wizard.py`

O wizard CLI (`python -m auto_channel.run setup --channel X`) faz as mesmas 7 perguntas mas
SO armazena o que o usuario digita literalmente. Aqui no chat voce pode (a) refinar o Style
Card iterativamente, (b) sugerir media_mix baseado no nicho, (c) traduzir referencias visuais
em descritores cinematicos precisos, (d) validar coerencia entre as respostas. Resultado final
muito superior ao wizard cru. Custo: zero da API Vexira (so o plano do chat).

## O fluxo (espelha o agente Visual Director do DarkPlanner)

### Passo 1 — Diga ao usuario que vai conduzir o intake

Mensagem inicial (PT-BR, direta, sem floreio):
> Vamos mapear o canal. Vou te fazer 7 perguntas no estilo do agente Visual Director do
> DarkPlanner. Ao final, gero o JSON completo do canal pra voce colar em
> `auto_channel/channels/<slug>.json`. Responda quantas quiser de uma vez — eu compilo.

### Passo 2 — As 7 perguntas (espelham o intake DP v1.2)

NUMERE e mantenha exatamente esses topicos. Aceite respostas parciais e re-pergunte o que
faltar. NUNCA invente respostas — se o usuario nao deu o dado, pergunte de novo.

1. **Referencia visual**: estilo (cinematografico / anime / 3D / pintura / outro), paleta,
   iluminacao, lente, mood, textura, composicao. Ou: cole imagem/print pra eu analisar.
2. **Tipo de saida**: (a) apenas videos Veo, (b) apenas imagens stills, (c) misto.
3. **Proporcao** (se misto): 70/30 stock-vs-gerado, 50/50, 30/70, ou "voce decide".
4. **Personagem ou objeto recorrente**: existe? descreva (ex: caminhao Scania R450 branco com
   faroes LED) OU envie referencia. Se nao houver, pergunte que tipo de consistencia o usuario
   quer (ex: sempre o mesmo motorista? sempre o mesmo caminhao?).
5. **Audio nos clipes Veo**: ambient_only (so ambiente, sem falas — padrao) ou with_sfx
   (ambiente + SFX livres). Falas sao bloqueadas via negative prompt no padrao.
6. **Texto em cena**: sim/nao. Se sim, sera escrito no idioma do roteiro.
7. **Idioma do roteiro**: pt-BR / en-US / es-ES / outro.

### Passo 3 — Compile o Style Card travado

A partir das respostas, escreva um **Style Card de UMA linha** que sera reusado VERBATIM em
todo prompt visual desse canal. Formato:

```
<estilo+lente> + <paleta+luz+mood> + <textura+composicao> + <descritores anti-look-genico>
```

Exemplos validados (use como referencia de qualidade — adapte ao nicho):

- **Fatos Mecanicos (caminhoes/engenharia)**:
  `gritty photorealistic mechanical detail, dramatic warm workshop lighting with deep shadows, subtle teal-and-orange cinematic color grade, shallow depth of field, premium cinematic 4k render, realistic Brazilian highway and truck culture, no videogame look`
- **Documentario contemplativo (natureza)**:
  `documentary cinematic 35mm, natural golden hour light, muted earth-tone palette, deep shadow + warm highlights, organic textures, wide aspect framing, anamorphic flare, no animation look`
- **VSL ostentacao (prosperidade)**:
  `luxurious editorial fashion photography, golden hour with hard rim light, rich navy + gold palette, mirror-polished surfaces, shallow depth of field, premium architectural composition, no cartoon look, no AI-render look`

Regras do Style Card:
- INGLES (modelos visuais respondem melhor em EN).
- **Mencione lente** (35mm, anamorphic, telephoto, macro).
- **Mencione luz** especifica (golden hour, hard rim, soft north light, workshop tungsten).
- **Mencione paleta** com 2-3 cores nomeadas (teal-and-orange, navy + gold).
- **Mencione textura/material** (gritty, polished, organic, glossy).
- **Sempre inclua um descritor "anti-"**: `no videogame look`, `no AI-render look`, `no cartoon`, etc.
- Maximo ~50 palavras. NAO vire paragrafo.

### Passo 4 — Compile media_mix

Mapeie a resposta 2+3 pra:

```json
"media_mix": {"stock": 0.X, "still": 0.X, "flow": 0.X}
```

Tabela de mapeamento:
- Apenas videos: `{stock: 0.40, still: 0.0, flow: 0.60}` (flow alto; stock como fallback de cenas humanas reais)
- Apenas imagens: `{stock: 0.0, still: 0.85, flow: 0.15}` (still domina; flow so em heros)
- Misto 70/30 stock-vs-gerado: `{stock: 0.70, still: 0.20, flow: 0.10}`
- Misto 50/50: `{stock: 0.50, still: 0.35, flow: 0.15}`
- Misto 30/70: `{stock: 0.30, still: 0.55, flow: 0.15}`
- "voce decide": comece com `{stock: 0.50, still: 0.35, flow: 0.15}` (default validado em Fatos Mecanicos)

### Passo 5 — Compile character_descriptors

Liste em INGLES, formato compacto. Cada descritor = 1 linha que sera repetida verbatim sempre
que aquele sujeito aparecer num prompt.

Bom: `"truck Scania R450 white cab, LED headlights, chrome grille, mud-flap with hero logo"`
Ruim: `"o caminhao do video, branco"` (vago, em PT)

### Passo 6 — Monte o JSON FINAL

Entregue ao usuario o JSON completo do canal, no formato exato pra colar em
`auto_channel/channels/<slug>.json`. Use [fatos_mecanicos.json](../channels/fatos_mecanicos.json)
como referencia da estrutura. Campos obrigatorios:

```json
{
  "channel": "Nome bonito do canal",
  "slug": "slug_kebab_case",
  "niche": "...",
  "sub_niche": "...",
  "language": "pt-BR",
  "format": "16:9",
  "target_duration_seconds": 600,
  "claude_model": "claude-sonnet-4-6",
  "voice": {
    "provider": "darkplanner",
    "voice_id": "<PRECISA SER PREENCHIDO PELO USUARIO via `python -m auto_channel.voice --list-voices`>",
    "speed": 1.2
  },
  "broll": {
    "base_queries": ["query EN 1", "query EN 2", "query EN 3"]
  },
  "subtitle": {"burn_in": true, "words_per_line": 3},
  "flow": {
    "provider": "dp_desktop",
    "image_model": "Nano Banana 2",
    "video_model": "Veo 3.1 Lite",
    "video_aspect": "16:9",
    "video_quality": "720p",
    "dp_token_file": "..."
  },
  "visual_director": {
    "enabled": true,
    "style_card": "<o Style Card travado>",
    "media_mix": {"stock": 0.X, "still": 0.X, "flow": 0.X},
    "character_descriptors": ["..."],
    "reference_notes": "<descricao/URL da referencia que o usuario passou>",
    "audio_policy": "ambient_only",
    "allow_scene_text": false
  }
}
```

NAO invente o `voice_id` — peca pro usuario rodar `python -m auto_channel.voice --list-voices`
(precisa `DARKPLANNER_API_KEY` inline) e escolher uma voz.

Se o usuario nao especificou alguns campos (ex: `target_duration_seconds`, `format`), use
defaults sensatos (`600s`, `16:9`) mas AVISE que mudou.

### Passo 7 — Sanity check antes de fechar

Confira em voz alta:

1. Style Card em INGLES, ~50 palavras, com lente+luz+paleta+textura+anti-descritor.
2. media_mix soma ~1.0.
3. character_descriptors em INGLES (se houver).
4. broll.base_queries em INGLES (3 queries genericas do nicho).
5. JSON valido (sem virgula sobrando, aspas duplas).
6. `language` casa com a resposta da pergunta 7.

Se OK, entregue assim:

> Cola isso em `auto_channel/channels/<slug>.json`. Depois preencha o `voice_id` rodando
> `python -m auto_channel.voice --list-voices` e atualizando o campo. Pronto pra gerar
> videos com `python -m auto_channel.run --channel <slug> --script-file roteiro.txt`.

## NAO fazer

- Nao acione a API Vexira durante o onboarding (e o oposto do ponto — onboarding e gratis
  no chat, run e que queima a key).
- Nao invente `voice_id` nem `dp_token_file`.
- Nao escreva Style Card em portugues.
- Nao deixe o JSON sem `claude_model` (padrao: `claude-sonnet-4-6`).
- Nao salve direto no filesystem — peca pro usuario colar (ele revisa antes).
