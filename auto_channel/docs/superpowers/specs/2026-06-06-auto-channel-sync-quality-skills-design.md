# auto_channel — Sincronia SRT-driven, Qualidade Visual, Gráficos Sincronizados e Skills de Metodologia

**Data:** 2026-06-06
**Status:** Design aprovado (sujeito a refinamento posterior — "depois a gente mexe mais")
**Autor:** brainstorming (superpowers) com o usuário

---

## 1. Contexto

`auto_channel` é uma automação faceless de vídeo, **parametrizável por canal (DNA)** e **headless/cron-able**. Pipeline atual:

`roteiro (Claude CLI)` → `narração (Dark Planner)` → `B-roll (Pexels)` → `geração de cenas (Flow via Dark Planner Desktop: imagem Nano Banana + vídeo Veo i2v)` → `overlays (Remotion)` → `montagem (FFmpeg)`.

### O que JÁ funciona (NÃO mexer)
- Integração **Flow + Dark Planner Desktop** (geração de imagem/vídeo) — validada, geração concorrente (16 slots / 2 contas).
- **Voz Dark Planner** (TTS + SRT palavra-a-palavra + SRT-VEO de blocos ~8s).
- **Montagem FFmpeg**, legendas **karaokê**, overlays alpha compostos sobre o footage.
- Editor anti-loop (clipe não repete em corte adjacente).

### Problemas a resolver
1. **Sincronia**: as cenas não batem com a fala. Raiz: o plano visual roda ANTES da narração e ESTIMA o tempo (contagem de palavras); o editor preenchia beats longos com clipes de outros beats (fora de contexto).
2. **Qualidade das imagens**: cenas geradas embaçadas / pouco profissionais — principalmente os "diagramas/still".
3. **Gráficos Remotion**: não animados/sincronizados como o canal de referência (colunas subindo no tempo exato da fala); bug de overlay caindo no tempo errado (ex.: LowerThird).
4. **Roteiro no Claude CLI**: trava/estoura timeout em outputs grandes (janela ruim do serviço, agravada por muitos beats).
5. **Falta modularidade**: a metodologia de cada etapa está embutida no código (prompts hardcoded), difícil de melhorar e de reusar entre nichos.

---

## 2. Objetivos / Critérios de sucesso
- Cada cena na tela **bate com o que a narração fala naquele instante** (sincronia real, derivada do SRT — não estimada).
- Imagens **nítidas e profissionais**; dados/conceitos viram **gráficos limpos**, não imagens embaçadas.
- Gráficos animados (colunas subindo) **ancorados e animados no tempo do SRT**, em estilo premium.
- Roteiro gerado de forma **robusta** no Claude CLI (assinatura do usuário), sem travar.
- Metodologia de cada etapa **modularizada em skills universais** (reusáveis entre nichos), mantendo o pipeline **headless**.

---

## 3. Abordagem
**Refator incremental.** Não reescrever o que funciona (Flow / Dark Planner / voz / montagem). Consertar sincronia, qualidade e gráficos; modularizar a metodologia em skills.

---

## 4. Arquitetura — Pipeline SRT-driven (nova ordem)

A **fonte da verdade do tempo passa a ser o SRT** (palavra-a-palavra + blocos-VEO de ~8s do Dark Planner). Fim da estimativa por contagem de palavras.

```
1. Roteiro          (Claude CLI + skill-roteiro)      → narração + estrutura + gatilhos de gráfico. SEM visual.
2. Narração         (Dark Planner)                    → áudio + SRT palavra-a-palavra + SRT-VEO (blocos ~8s)
3. Plano visual     (Claude CLI + skill-plano-visual) → para CADA bloco do SRT-VEO: decide cena (gerada) ou
                     EM LOTES paralelos                  gráfico (dado) e escreve o prompt (skill-prompt-imagem).
                                                         Biblioteca de entidades fixas compartilhada entre lotes.
4. Geração          (Dark Planner Desktop)            → 1 clipe por bloco (imagem Nano Banana → Veo i2v)
5. Gráficos         (Remotion)                        → ancorados no SRT palavra-a-palavra; animação amarrada
                                                         à duração da fala daquele trecho.
6. Montagem         (FFmpeg)                           → cada clipe colado no start_ms EXATO do seu bloco; karaokê.
```

**Por que resolve a sincronia:** cada unidade visual nasce de um bloco real do SRT (~8s de áudio com `start`/`end` reais). O clipe é gerado para aquele bloco e colado no `start_ms` dele. Não há mais estimativa nem preenchimento fora de contexto.

---

## 5. Componentes

### 5.1 Skills de metodologia (universais, headless)
Arquivos markdown em `auto_channel/skills/`, **lidos e injetados nos prompts do Claude CLI** pelo `run.py`. Editáveis sem mexer em código; reusáveis entre canais; o **DNA do canal** parametriza (nicho, tom, estilo).

- **`skill-roteiro.md`** — arco narrativo, gatilhos de gráfico, tom; parametrizado pelo DNA.
- **`skill-plano-visual.md`** — mapeia cada bloco do SRT → **cena** (foto-real gerada) vs **gráfico** (dado/número/conceito); mantém a **biblioteca de entidades** (Visual Anchors) p/ consistência; decide flow/still/stock. Base: `prompt.txt` + `prosperity-reel`.
- **`skill-prompt-imagem.md`** — **UNIVERSAL**: sabe fazer máquina, **pessoa/rosto (identity preservation)**, produto, lugar, abstrato. Fusão de:
  - `prompt.txt` (do usuário) — estrutura script→cenas, entidades fixas, variação de planos.
  - `giulioco/nano-banana-prompt` (instalada) — specs técnicas de câmera/lente/luz/film stock, **negative prompts**, **Visual Anchors**, identity preservation. → é o que dá **nitidez/profissionalismo**.
  - `prosperity-reel-prompts` (instalada) — par **imagem (Nano Banana) → vídeo (Veo i2v)**.
  - O DNA do canal seleciona estilo/sujeito por nicho.

> Nota: a automação é **universal** — não só caminhão. A `skill-prompt-imagem` precisa cobrir qualquer nicho (incl. pessoas/rostos/produtos), por isso a amplitude da `nano-banana-prompt` é desejada.

### 5.2 Pipeline SRT-driven (reorder)
- `voice.synthesize` roda **antes** do plano visual e expõe os 2 SRTs (palavra + VEO-blocos).
- Novo estágio lê o **SRT-VEO** e produz a lista de **blocos visuais** (cada um com `start_ms`/`end_ms` reais + o texto falado naquele bloco).
- **Plano visual chunked**: lotes paralelos de blocos; a **biblioteca de entidades é criada 1x** (primeira chamada) e compartilhada entre os lotes → consistência mantida, prompts independentes.

### 5.3 Qualidade visual
- `skill-prompt-imagem` com **specs técnicas + negative prompts** → imagens nítidas.
- **Divisão**: cena = imagem/vídeo gerado (foto-real limpo); **dado/número/conceito = gráfico Remotion** (não imagem embaçada). Os "still/diagrama" embaçados somem.
- **Consistência**: entidades fixas (Visual Anchors). **Fase 2**: gerar 1 imagem-referência por entidade e reusar como âncora i2v.

### 5.4 Gráficos Remotion sincronizados + bonitos
- **Âncora**: cada gráfico casa uma `trigger_phrase` verbatim no **SRT palavra-a-palavra** → `start_ms` exato. Corrigir `find_phrase_ms` (bug do LowerThird caindo no tempo errado).
- **Animação**: a animação interna (colunas subindo) **amarrada à duração da fala daquele trecho** do dado, não a um tempo fixo.
- **Estilo**: redesign das composições com `chart-visualization` + `video-motion-graphics` + `remotion-best-practices` — premium, nível do canal de referência.
- Como **dado→gráfico**, os gráficos ficam mais **frequentes e centrais** (carregam os números/comparações/passos).

### 5.5 Roteiro no Claude CLI (robusto)
- Roteiro = **só narração** (~1.500 palavras) → chamada menor e mais rápida (o visual saiu da passada 1).
- Plano visual **picado em lotes paralelos** (subprocessos `claude`, **assinatura do usuário**), entidades compartilhadas.
- **Heartbeat** de progresso no stdout (não parecer travado).
- Mantém: `--strict-mcp-config`, kill limpo da árvore no timeout, retry 3x.
- Fallback de destrava (quando o serviço está numa janela muito ruim): autorar `spec.json` à mão + `--from-spec` (não fura a automação).

---

## 6. Fluxo de dados (resumo)
`tema` → `spec(roteiro)` → `spec + audio + SRTs` → `spec + blocos-visuais + prompts (+ entidades)` → `spec + clips` → `spec + overlays` → `video.mp4`

---

## 7. Fora de escopo (fase 2)
- Imagem-referência reusada como âncora i2v (consistência máxima do sujeito entre cenas).
- Upload YouTube + thumbnail + música de fundo.

---

## 8. Validação
- Vídeo de teste **por nicho**; conferir frames vs SRT (a cena bate com a fala naquele instante).
- Conferir **gráficos** aparecendo/animando no tempo exato do dado.
- Conferir **nitidez/clareza** das imagens.
- Roteiro + plano **sem timeout** (chamadas menores + lotes).

---

## 9. Skills / recursos
| Fonte | Papel |
|---|---|
| `prompt.txt` (do usuário) | Espinha dorsal da metodologia visual (roteiro→cenas, entidades, estrutura) |
| `giulioco/nano-banana-prompt` (instalada) | Qualidade de imagem universal (câmera/luz, negative prompts, Visual Anchors, identity) |
| `prosperity-reel-prompts` (instalada) | Par imagem (Nano Banana) → vídeo (Veo i2v) |
| `chart-visualization` + `video-motion-graphics` + `remotion-best-practices` | Gráficos animados premium |
| `dark-planner` (skill) | API de voz + SRT (palavra + VEO-blocos) |
| ~~`domingo-play-frame-analysis`~~ | **Descartada** (pedido do usuário) |
