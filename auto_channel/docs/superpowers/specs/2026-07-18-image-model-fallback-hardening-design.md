# Blindagem do fallback de modelo de imagem

**Data:** 2026-07-18  
**Escopo:** `auto_channel`, provider `dp_desktop`, canal `historias`

## Objetivo

Garantir que toda geração de imagem use a cadeia
`nano_banana_2_lite -> nano_banana_2 -> nano_banana_pro` sem trocar de modelo
por erros que não sejam de quota e sem perder o fallback nos caminhos de
recuperação do Veo.

## Decisões

### Classificação de quota

O classificador deixa de procurar fragmentos genéricos como `credit` e `limit`.
Ele normaliza acentos e reconhece somente expressões completas de quota, crédito
esgotado, `RESOURCE_EXHAUSTED`, `HTTP 429` e rate limit. Erros de autenticação,
conta desconectada, safety filter, timeout, fila parada e modelo inválido não
acionam fallback.

Quando o DP passar a expor um código estruturado, esse código deverá ter
prioridade. Até lá, a compatibilidade será feita por expressões regulares com
fronteiras de palavra e casos reais/simulados travados em testes.

### Unidade única de geração com fallback

Uma classe pequena e privada em `flow_runner_dp.py` será responsável por:

- escolher o primeiro modelo disponível da cadeia para uma conta;
- submeter, aguardar e baixar a imagem por meio de callbacks injetados;
- marcar um modelo como esgotado somente em erro confirmado de quota;
- devolver `job_id`, caminho e modelo vencedor;
- contabilizar uma transição de fallback uma única vez por conta/modelo/run.

A geração inicial e a regeneração de referências do Veo usarão essa mesma
unidade. Assim não existirá um segundo caminho que volte diretamente ao Lite.

### Concorrência

Cada conta terá um estado por modelo: `available`, `probing` ou `exhausted`.
Somente um worker poderá sondar um modelo ainda não classificado. Os demais
workers aguardarão a conclusão dessa sondagem:

- sucesso: o modelo permanece disponível e os workers seguem usando-o;
- quota: o modelo vira `exhausted` e todos avançam para o próximo;
- erro não relacionado a quota: o erro é propagado e o modelo volta a
  `available`, sem contaminar os outros jobs.

Esse single-flight ocorre apenas na transição inicial de cada modelo. Depois do
primeiro sucesso, o paralelismo normal do DP permanece intacto.

### Metadados

O modelo vencedor será persistido no beat quando o schema permitir campo
dinâmico e será usado no registro do banco de assets. Quando um run usar mais de
um modelo, cada imagem será indexada com seu modelo real; não como se todas
tivessem sido geradas pelo Lite.

## Alternativas consideradas

1. **Repetir o loop de fallback em cada call site:** menor diff, mas mantém
   duplicação e já causou a falha na regeneração do Veo. Rejeitada.
2. **Coordenador compartilhado por run e conta:** uma implementação reutilizada,
   testável e sem corrida na primeira sondagem. Escolhida.
3. **Persistir quota entre vídeos/máquinas:** evitaria testar o Lite em cada novo
   run, mas exigiria relógio de expiração e estado distribuído sem sinal confiável
   do DP. Rejeitada por complexidade e porque a prioridade deve voltar ao Lite em
   cada vídeo novo.

## Fluxo de erro

1. Tentar o primeiro modelo não esgotado.
2. Em sucesso, devolver o job vencedor.
3. Em quota confirmada, marcar o modelo na conta e avançar.
4. Em erro não quota, propagar sem tentar outro modelo.
5. Se toda a cadeia esgotar, devolver erro claro contendo conta, cadeia e último
   erro, permitindo que o gate existente aborte antes de produzir vídeo-lixo.

## Testes de aceitação

- E-mail `creditoia20@gmail.com` em erro de conta não é quota.
- `safety limit blocked prompt` não é quota.
- Falha terminal de quota durante polling avança Lite -> 2.
- Oito workers concorrentes geram no máximo uma sondagem falha do Lite antes de
  migrarem para o modelo 2.
- Regeneração de referência do Veo usa a cadeia quando o Lite está esgotado.
- Erro não quota na regeneração não cai para outro modelo.
- Banco de assets recebe o modelo realmente vencedor.
- Suíte completa permanece verde em Python 3.10.

## Distribuição

Após os testes, os commits serão aplicados à branch `f1-flow-lanes`, enviados
também para `master` e o pacote do sócio poderá ser regenerado. O ZIP contém
segredos e não será recriado nem enviado sem necessidade operacional explícita.
