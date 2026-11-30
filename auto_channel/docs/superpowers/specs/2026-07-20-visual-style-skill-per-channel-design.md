# Skill de estilo visual por canal

## Objetivo

Permitir que cada canal use opcionalmente uma skill de estilo visual própria. Sem uma skill
personalizada válida e ativa, a Fábrica deve continuar usando exatamente o comportamento visual
atual. Uma skill inválida ou ausente nunca pode interromper a geração: o pipeline volta ao padrão.

## Arquitetura

O Visual Director continua universal e sempre ativo. Ele mantém o contrato JSON, fidelidade ao SRT,
continuidade, escolha entre stock/still/flow, áudio e regras de segurança. A nova skill personalizada
substitui somente a camada estética que hoje vem de `visual_director.style_card`.

A seleção fica em dados locais não gerenciados pelo atualizador:

```text
user_data/visual_skills/
  <slug>.md
  <slug>.json
```

O `.md` guarda a skill. O sidecar `.json` usa schema 1 e informa se ela está ativa. Como
`user_data/` não entra no manifesto da Fábrica, upgrades do Syntax preservam esses arquivos mesmo
quando a automação está instalada em uma pasta diferente.

## Resolução em runtime

1. Obter o slug por `config.slug`; se ausente, normalizar `config.channel`.
2. Se o sidecar não existir ou tiver `active: false`, usar o Style Card atual.
3. Se estiver ativo, carregar `<slug>.md`, remover o frontmatter e validar conteúdo mínimo.
4. Se o arquivo estiver ausente, ilegível ou inválido, emitir aviso uma vez e usar o Style Card atual.
5. Quando a skill personalizada estiver ativa, não injetar o Style Card antigo, evitando conflito
   entre, por exemplo, uma skill cartunizada e um card fotorealista.
6. Instruir explicitamente o planejador a aplicar a camada ativa em todo `image_prompt` e em todo
   `video_prompt`, preservando o meio visual durante image-to-video.

## Interface

O detalhe de cada canal no Syntax ganha um card `Estilo visual`:

- status `Padrão`, `Personalizada` ou `Inválida — usando padrão`;
- editor Markdown;
- `Carregar skill` para importar `.md`, `.markdown` ou `.txt`;
- `Salvar e ativar`;
- `Voltar ao padrão`, que desativa sem apagar o arquivo;
- prévia local da pilha aplicada, sem chamar IA nem gastar créditos.

O processo principal do Electron encontra a automação da Fábrica pela porta 5582, resolve o canal
local pelo mesmo tipo de chave tolerante usada pela bridge e realiza toda leitura/escrita. O renderer
não recebe acesso genérico ao sistema de arquivos.

## Compatibilidade e segurança

- Canais atuais não precisam ser migrados.
- O formato atual de `channels/<slug>.json` não muda.
- Skills personalizadas ficam fora do snapshot e do conjunto de arquivos gerenciados pelo updater.
- Slugs são normalizados e os caminhos de gravação são fixos, sem aceitar caminhos relativos do
  conteúdo importado.
- Escritas usam arquivo temporário seguido de rename/replace.
- Skills grandes demais, vazias ou sem conteúdo útil são rejeitadas.
- Se a Fábrica não estiver cadastrada ou o canal não tiver config local, o card explica o problema e
  não oferece uma operação destrutiva.

## Verificação

- Testes Python cobrem padrão, personalizada ativa, desativada e fallback inválido.
- Testes Node cobrem descoberta do canal, persistência, desativação sem exclusão e importação segura.
- Typecheck e build validam preload/IPC/renderer.
- A suíte completa da Fábrica permanece verde.
