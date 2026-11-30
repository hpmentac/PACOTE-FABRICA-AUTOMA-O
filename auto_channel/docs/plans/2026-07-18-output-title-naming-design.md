# Nome do arquivo final conforme o Syntax

**Data:** 2026-07-18  
**Projeto:** Fábrica (`auto_channel`)  
**Branch operacional:** `f1-flow-lanes`

## Problema

O Syntax já controla a nomeação final por canal com a opção **Numerar arquivo**:

- ligada: envia `numero_video` no webhook;
- desligada: omite `numero_video`.

A automação BBB respeita esse contrato e entrega `video N - Título.mp4` ou
`Título.mp4`. A Fábrica recebe os mesmos campos, mas atualmente converte o nome
para `01_titulo_sem_acentos.mp4`. Por isso o resultado da Fábrica não corresponde
à configuração exibida no Syntax.

## Contrato aprovado

Na cópia final para a pasta `prontos`:

- `numero_video` inteiro e maior que zero: `video N - Título.mp4`;
- `numero_video` ausente, vazio, inválido ou não positivo: `Título.mp4`.

O nome deve seguir o comportamento já usado pelo BBB:

- preservar maiúsculas, minúsculas, espaços e acentos;
- remover somente os caracteres proibidos em nomes de arquivo no Windows:
  `< > : " / \\ | ? *`;
- reduzir sequências de espaços a um único espaço;
- remover espaços nas extremidades;
- limitar o nome-base a 200 caracteres;
- usar `video` se, depois da limpeza, o nome ficar vazio.

Exemplos:

| Payload | Nome final |
|---|---|
| `titulo = "O melhor momento da semana"`, `numero_video = 5` | `video 5 - O melhor momento da semana.mp4` |
| `titulo = "O melhor momento da semana"`, sem `numero_video` | `O melhor momento da semana.mp4` |
| `titulo = "História: ação/vingança?"`, `numero_video = 2` | `video 2 - História açãovingança.mp4` |

## Escopo

A mudança será feita na resolução do caminho de entrega em
`syntax_delivery.py`. O arquivo intermediário do FFmpeg dentro de `runs`
continuará como `video.mp4`; ele é um artefato interno e não a saída destinada
ao usuário.

Não será necessário alterar o Syntax, a bridge, o worker, o Supabase ou o BBB.
O Syntax já envia corretamente o título e inclui/omite `numero_video` conforme a
opção do canal.

## Fluxo

1. O Syntax envia `titulo` e, quando a numeração está ligada, `numero_video`.
2. A bridge persiste o payload em `.syntax_meta.json`.
3. O worker conclui o render e chama `deliver_output`.
4. A entrega monta o nome conforme este contrato e copia o MP4 para `prontos`.
5. O caminho entregue continua registrado no job e no arquivo de metadados.

## Compatibilidade e falhas

- A pasta de destino, o ciclo, o fallback entre discos e o PATCH do Kanban não
  mudam.
- Uma execução retomada usa os mesmos metadados e produz o mesmo nome.
- Se já existir um arquivo com o mesmo nome, permanece o comportamento atual:
  a nova entrega substitui o arquivo anterior.
- Metadados antigos com número em formato textual, como `"5"`, continuam
  aceitos.

## Verificação

Os testes automatizados devem cobrir:

1. nome numerado no formato exato `video N - Título.mp4`;
2. nome sem numeração contendo somente o título;
3. preservação de acentos, espaços e caixa;
4. remoção de caracteres inválidos do Windows;
5. número ausente, inválido, zero ou negativo sem prefixo;
6. limite de 200 caracteres no nome-base;
7. entrega completa continuando a registrar o caminho final.

