# Editor-IA (shot-list) — montagem profissional sincronizada — Design

**Objetivo:** trocar a segmentação mecânica (1 clipe por bloco de tempo ~fixo) por uma montagem
estilo editor sênior: cortes motivados pelo conteúdo, planos de duração variável que "respiram"
(sem loop/congelar), visual casando frase-a-frase com o SRT. Que pareça feito por um humano.

## Arquitetura
roteiro → narração + SRT palavra-a-palavra → **Editor-IA (shot-list)** → geração por plano →
**Montador (encaixa/respira)** → overlays sincronizados → vídeo.

## Unidade: Shot (estende o `Beat` atual — sem quebrar o resto do pipeline)
Campos novos no Beat: `motion` (push_in|pan|ken_burns|slowmo|hold), `role`
(establish|detail|emphasis), `narration_span` (palavras exatas do intervalo), `clip_ref`
(reusar clipe de outro shot/entidade). Já existentes: order, start_ms, end_ms, kind
(flow|still|stock), image_prompt, video_prompt, broll_queries, clip_file.
- Shots **ladrilham** a narração inteira: contíguos (`shot[i].end == shot[i+1].start`), cobrindo
  0..fim, sem buraco/sobreposição. Validador conserta (snap) se a IA escorregar.
- Duração **variável** ~1.5s (insert de ênfase) a ~13s (plano explicativo). Sem cadência fixa.

## Editor-IA (`shot_planner.py`, substitui `build_blocks` + papel do `visual_planner`)
Entrada: roteiro + SRT com timestamps por palavra + biblioteca de entidades (consistência).
Saída: shot-list. O Claude decide, como um editor sênior:
- **Onde cortar:** só por motivação — pausa real no SRT, palavra/número de ênfase, virada de
  assunto, detalhe novo citado. NUNCA por relógio. As fronteiras saem de timestamps reais de
  palavras → sincronia nativa com o SRT.
- **O que mostrar:** ilustra as palavras daquele intervalo (entidades fixas p/ consistência).
- **Como respira / papel:** motion + role; densidade varia com a energia (clímax corta mais).
- Reuso: pode marcar `clip_ref` p/ reaproveitar um clipe já planejado (gera 1x) em trecho
  NÃO-adjacente (adjacente seria loop — proibido).
- Roteiro grande: planeja em lotes paralelos por faixa de tempo (reusa infra de chunking).

## Montador (`editor.py`) — realiza a shot-list, fazendo o clipe respirar
Por shot, `D = end_ms - start_ms`:
- `flow` (clipe Veo nativo ~8s): `D ≤ clip` → corta p/ D + push-in lento; `D > clip` → slow-mo
  (setpts, fator até ~1.7x) + push-in. Acima de ~1.7x o planner não deve emitir um flow único
  (guia: divida em 2 ângulos).
- `still` → ken-burns (zoom+pan) cobrindo D.
- `stock` → corta p/ D; slow-mo leve se o footage for mais curto que D.
- `motion` sempre aplicado (push_in/pan/ken_burns/slowmo/hold-com-drift). **Nunca** `-stream_loop`
  nem tpad-freeze. Corte seco na fronteira; `transition: dissolve` curto (5-8 frames) opcional
  entre planos do mesmo assunto.
- Áudio: narração como trilha mestre; shots ladrilham exatamente → sync quadro-a-quadro.

## Fallback / erros
- Geração de um shot falha → cai p/ stock (query do subject) ou still; sem SRT → erro (precisa).
- Shot-list com buraco/sobreposição/durações fora da faixa → validador repara (snap contíguo,
  clamp de duração) antes de gerar.

## Testes
TDD na lógica pura: validação/contiguidade da shot-list, math de encaixe (clip_len + D → trim vs
fator de slow-mo), mapeamento de motion→filtro FFmpeg. Render smoke + vídeo de teste ao vivo (120s).

## Fora de escopo (depois)
Música de fundo (cortar no beat), upload YouTube, transições avançadas.
