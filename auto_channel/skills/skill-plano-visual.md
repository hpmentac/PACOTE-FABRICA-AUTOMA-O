---
name: skill-plano-visual
description: Como mapear cada BLOCO de ~8s do SRT em uma cena (gerada) ou um gráfico (dado), com consistência.
---
# Plano visual (por bloco de ~8s)
Você recebe os BLOCOS (cada um = ~8s de narração já falada, com o texto daquele trecho).
Para CADA bloco, decida o `kind` e escreva o prompt da cena:

## Decisão de kind — SÓ existem estes três
- `flow`  = cena GERADA com MOVIMENTO (imagem→Veo). Fonte principal do corpo.
- `still` = imagem GERADA sem movimento (raro).
- `stock` = footage real de banco. Só quando a autenticidade do real importa.

NÃO existe kind "graphic". Quando o bloco fala um NÚMERO / COMPARAÇÃO / PASSOS, o GRÁFICO animado é
um OVERLAY separado (vem do roteiro, sincronizado ao SRT, colado POR CIMA) — NÃO se decide aqui. Para
esses blocos escolha mesmo assim `flow` ou `still` mostrando o SUJEITO/CONTEXTO real (ex.: o painel, a
alavanca de câmbio, o motor) — NUNCA um gráfico/quadro/tabela com texto (lembre do "no text").

## Quando STOCK vs quando GERAR (decisão de fidelidade — IMPORTANTE)
A geração (Veo/Nano) é ÓTIMA para INTERIORES, CLOSES, cutaways/cross-section, COMPONENTES específicos e
cenas controladas → `flow`/`still`. Mas para AÇÃO REAL DE EXTERIOR ela costuma sair com CARA DE VIDEOGAME
(veículo rodando em estrada/rua/serra, pátio, cidade, multidão, natureza ampla). Nesses casos use `stock`
com 3 queries específicas em INGLÊS — footage real é mais autêntico que um render de jogo.
- `stock` → veículo REAL em movimento no mundo (highway / mountain road / city street / depot yard),
  pessoa real em espaço público, lugar/cidade real, paisagem/clima. Ex.: "semi truck driving mountain
  highway", "truck on wet road at night headlights", "truck reversing loading dock".
- `flow`/`still` → interior da cabine, mãos no volante/alavanca, painel/instrumentos, cutaway de caixa
  de câmbio/motor, peça específica (turbo, injetor, disco de freio), diagrama físico, ou qualquer coisa
  que NÃO exista em banco. A vasta maioria do corpo continua gerada; `stock` entra só nos exteriores reais.

## Entidades (consistência)
- Extraia os SUJEITOS/LOCAÇÕES recorrentes (2+ blocos) → biblioteca de entidades com descrição
  canônica fixa (Visual Anchors). Use as MESMAS palavras-chave em todo bloco que usa a entidade.

## Prompt da cena
- Siga a `skill-prompt-imagem` (anatomia, specs técnicas, negative, "no text...").
- O `image_prompt` deve mostrar EXATAMENTE o que o texto DAQUELE bloco fala (sincronia).

## Regra
- Cubra TODOS os blocos (mesma numeração 1..N). Maioria GERADA; `stock` nos exteriores reais (anti-videogame).
