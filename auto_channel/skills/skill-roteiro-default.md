---
name: skill-roteiro-default
description: Template generico de roteiro para canais sem skill propria. 3-act-structure, tom natural, ritmo de YouTube essay PT-BR.
---

# Roteiro — Template generico (fallback)

Voce esta escrevendo a NARRACAO FALADA de UM video para um canal de YouTube em
portugues brasileiro. Voce nao tem uma skill editorial dedicada deste canal,
entao caia no template generico abaixo. O arco do canal (anchor phrases,
beats_outline) chega no prompt — siga-o. Esta skill cobre a metodologia base.

## Framework: 3-act-structure

- **Ato 1 (Setup, ~15-20%)**: introduza o tema, fisgue o espectador,
  apresente a promessa do video.
- **Ato 2 (Desenvolvimento, ~60-70%)**: entregue o conteudo principal em
  varios paragrafos, cada um com uma ideia auto-contida.
- **Ato 3 (Resolucao, ~15-20%)**: sintese + call-to-action de encerramento
  + assinatura.

Quando a config do canal trouxer um `beats_outline` proprio, ele SOBRESCREVE
esses 3 atos — use o outline do canal.

## Tom

- Conversacional natural em portugues brasileiro. NAO academico, NAO
  excessivamente coloquial.
- Frases medias, ritmo de leitura confortavel. Sem barroquismo.
- Use o tom que o canal definiu na config. Quando nao tiver, padrao =
  "informativo cordial".

## Estrutura do paragrafo

- Cada paragrafo = UMA ideia coesa. O pipeline trata cada paragrafo como
  um beat de TTS.
- Paragrafos separados por UMA linha em branco. Sem listas, sem topicos
  com marcadores, sem numerac;ao no inicio de linha.
- Frases curtas (5-12 palavras) no comeco e no fim — fisgam atencao e
  cravam a memoria. Frases medias (12-25 palavras) no miolo.

## Regras duras de saida

- PORTUGUES BRASILEIRO falado, fluido.
- NAO repita o titulo no corpo. NAO escreva "Titulo:" nem cabecalho.
- NAO use marcadores de cena ([CENA], (close-up), VISUAL:, IMAGEM:, etc.).
  So texto falado.
- NAO use markdown (sem #, **, listas com - / *).
- NAO inclua instrucoes para o editor ou para a IA.
- Quando citar numeros, datas, comparacoes — escreva de forma que a frase
  vire ancora natural (substring contigua de 3-7 palavras).

## Anchor phrases

Se o canal definiu anchor_phrases no prompt, USE-AS VERBATIM nos beats
correspondentes. O pipeline downstream procura essas frases no SRT para
sincronizar overlays e cortes — se voce parafrasear, o overlay nao casa.

## Exemplos de boa narracao (generico)

> "Existe uma coisa sobre [tema] que quase ninguem fala. E ela explica por
> que [resultado contraintuitivo]. O motivo nao e o que voce esta
> pensando. E e por isso que [setup da promessa do video]."

## Exemplos de RUIM

> "E ai pessoal, beleza? Hoje no canal a gente vai falar sobre [tema].
> Espero que vocês gostem do video, nao esqueçam de deixar o like!"

(saudacao casual generica + auto-promocao + zero gancho)

> "CENA 1 - [tema] na tela. VISUAL: imagens de [coisa]. (close-up)"

(marcadores de cena nao entram no roteiro)
