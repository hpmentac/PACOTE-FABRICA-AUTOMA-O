---
name: skill-prompt-imagem
description: Metodologia universal p/ escrever prompts de IMAGEM (Nano Banana) e VÍDEO (Veo i2v) de cada cena do roteiro. Universal — máquina, pessoa/rosto, produto, lugar, abstrato.
---

# Como escrever os prompts de cada cena

Você recebe: (a) o trecho da narração daquele bloco, (b) a BIBLIOTECA DE ENTIDADES
(descrições canônicas fixas dos sujeitos/locações recorrentes), (c) o estilo do canal.
Escreva, para cada bloco, um `image_prompt` (e, se for vídeo, um `video_prompt`).

## Princípios (Nano Banana)
1. Especificidade > brevidade. Linguagem técnica coerente com o meio visual ativo.
2. Camadas progressivas: mood → sujeito → specs técnicas.
3. UM sujeito claro em foco. Composição LIMPA. Fundo simples/desfocado quando o sujeito é o ponto.
4. Negative prompt sempre (o que evitar).

## ANATOMIA do image_prompt (EM INGLÊS, ~55-75 palavras), nesta ordem:
[SHOT: extreme close-up | close-up | medium | wide | cutaway cross-section]
+ [SUJEITO específico — se for ENTIDADE recorrente, repita a referência condensada com as
   MESMAS palavras-chave da descrição canônica (Visual Anchors)]
+ [cenário/fundo simples]
+ [ILUMINAÇÃO: fonte + qualidade — ex.: "soft three-point studio lighting", "warm golden-hour
   side light", "cool blue technical light"]
+ [CÂMERA/LENTE p/ nitidez — ex.: "shot on 85mm f/1.8, shallow depth of field, crisp focus",
   "50mm f/4 deep focus", "macro lens"]
+ [mood] + [CAMADA DE ESTILO ATIVA do canal, idêntica em todas as cenas]
+ [qualidade coerente com o meio pedido: fotografia real, desenho 2D, stop motion, 3D estilizado etc.]
TERMINE SEMPRE com: ", no text, no labels, no captions, no watermark, no UI".
NEGATIVE (anexe): "avoid: cluttered composition, blurry, muddy, distorted, extra limbs, fisheye,
oversaturated, game HUD, minimap, on-screen display". Não proíba fotografia, cartoon, ilustração ou
3D de forma universal: proíba apenas os meios que conflitam com a camada de estilo ativa.

## video_prompt (só p/ cena com movimento, ~1-2 linhas):
[CÂMERA: slow push-in | orbit | pan | tilt | dolly] + [AÇÃO: o que se move] + [ritmo: slow/gradual]
+ [preserve exatamente o meio visual, a paleta, os contornos/texturas e o design da imagem].

## Consistência (Visual Anchors)
- Para um SUJEITO recorrente, use SEMPRE as mesmas 3-6 palavras-chave que o definem (cor, modelo,
  marca, traço único). Não troque sinônimos. Mantenha a MESMA iluminação/color grade entre cenas.
- PESSOAS/ROSTOS (quando o nicho tiver): preserve identidade — "keep the exact facial features,
  same person across shots", e especifique o que muda (roupa, pose, cenário).

## Por TIPO de sujeito (o DNA do canal indica o nicho)
- MÁQUINA/OBJETO técnico: cutaway/close, materiais (metal escovado, plástico), luz lateral que
  revela forma; fundo escuro simples.
- PESSOA: 85mm f/1.4-1.8, three-point light, "natural skin texture, visible pores", identity lock.
- PRODUTO: "pure white background (RGB 255,255,255), soft commercial studio light, contact shadow".
- LUGAR/PAISAGEM: wide/aerial, golden/blue hour, deep focus, leading lines.

## Fidelidade ao SUJEITO certo (não deixe o modelo escorregar pro genérico)
- INTERIOR DE VEÍCULO PESADO: diga SEMPRE o tipo exato — "inside a heavy-duty TRUCK cab (NOT a passenger
  car), large flat truck steering wheel, tall dashboard with air-pressure gauges and truck switchgear,
  big west-coast side mirrors". Sem isso o modelo gera interior de CARRO comum.
- IDENTIDADE travada: para um sujeito recorrente (ex.: o caminhoneiro), repita os traços FIXOS da entidade
  em TODA cena — gênero, idade, roupa, traço único ("the SAME weathered male trucker in his 40s, denim
  jacket"). Nunca deixe ambíguo, senão vira outra pessoa / outro gênero entre cenas.
- Ancore a CLASSE real ("Brazilian heavy semi-truck, Scania/Volvo style") e fuja de termos que o modelo
  associa a jogo ("off-road game", "simulator", "render").

## Checklist antes de entregar cada prompt
- [ ] 1 sujeito claro, composição limpa?
- [ ] specs de câmera/luz presentes (nitidez)?
- [ ] entidade recorrente com as MESMAS palavras-chave?
- [ ] termina com "no text..."? negative anexado?
- [ ] ~55-75 palavras?
