# Visual Style Skill per Channel Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Adicionar uma skill estética opcional e fixa por canal, editável no Syntax Desktop, com fallback automático para o visual atual.

**Architecture:** O Visual Director universal permanece obrigatório. Um resolvedor Python lê uma skill estética persistente em `user_data/visual_skills`; o Electron administra os mesmos arquivos por IPC e oferece um card no detalhe do canal. Arquivos personalizados ficam fora do manifesto de atualização.

**Tech Stack:** Python 3.10, pytest, Electron 33, TypeScript, React, Node test runner.

## Global Constraints

- Sem skill personalizada ativa e válida, preservar exatamente o Style Card atual.
- Skill personalizada substitui apenas estética, nunca regras técnicas do Visual Director.
- Falha da skill personalizada faz fallback e não interrompe o vídeo.
- Dados personalizados devem sobreviver ao updater da Fábrica.
- UI e mensagens em PT-BR.
- Não tocar em `.env` nem expor segredos.
- A Fábrica é executada e testada a partir de `D:\Nova pasta (2)\Nova pasta (2)`.

---

### Task 1: Resolvedor Python da camada estética

**Files:**
- Create: `auto_channel/visual_style.py`
- Create: `auto_channel/tests/test_visual_style.py`

**Interfaces:**
- Consumes: config do canal com `slug`/`channel` e o diretório `auto_channel/user_data/visual_skills`.
- Produces: `resolve_visual_style(config, data_dir=None) -> VisualStyleSelection` e helpers de path compartilháveis em testes.

- [ ] **Step 1: Write the failing tests**

Criar testes para: ausência de sidecar retorna `default`; sidecar ativo + Markdown válido retorna
`custom`; `active:false` mantém o arquivo mas retorna `default`; sidecar ativo com arquivo ausente ou
curto retorna `invalid` com corpo padrão vazio; slug com caracteres especiais é normalizado.

- [ ] **Step 2: Run tests to verify they fail**

Run: `py -3.10 -m pytest auto_channel/tests/test_visual_style.py -q`
Expected: FAIL com `ModuleNotFoundError: auto_channel.visual_style`.

- [ ] **Step 3: Write minimal implementation**

Implementar `VisualStyleSelection(status, slug, body, skill_path, warning)`, leitura defensiva do
sidecar schema 1, remoção de frontmatter e limite de 512 KiB. O diretório default é
`Path(__file__).parent / "user_data" / "visual_skills"`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `py -3.10 -m pytest auto_channel/tests/test_visual_style.py -q`
Expected: PASS.

### Task 2: Integração no Visual Director

**Files:**
- Modify: `auto_channel/visual_director.py`
- Modify: `auto_channel/skills/skill-visual-director.md`
- Modify: `auto_channel/skills/skill-prompt-imagem.md`
- Test: `auto_channel/tests/test_visual_style.py`

**Interfaces:**
- Consumes: `resolve_visual_style` da Task 1.
- Produces: prompt com `CAMADA DE ESTILO VISUAL ATIVA` e fallback não bloqueante.

- [ ] **Step 1: Write the failing prompt tests**

Adicionar teste que verifica o Style Card antigo quando não há custom; custom ativo presente no
prompt e Style Card antigo ausente; instrução explícita para aplicar em `image_prompt` e
`video_prompt`; custom inválido cai no padrão.

- [ ] **Step 2: Run the targeted tests**

Run: `py -3.10 -m pytest auto_channel/tests/test_visual_style.py -q`
Expected: FAIL nas asserções da camada de prompt.

- [ ] **Step 3: Implement prompt composition**

Importar o resolvedor, compor uma camada default a partir de `_style_card(config)` ou a camada
custom a partir do Markdown e manter `skill-visual-director` sempre injetada. Atualizar a metodologia
universal para não tratar cartoon como erro fixo e para exigir preservação de estilo no Veo.

- [ ] **Step 4: Emit one runtime warning and keep fallback**

Resolver a seleção uma vez antes dos batches, registrar `[vd] AVISO` quando `status == "invalid"` e
passar a seleção pré-resolvida para todos os prompts sem reler disco por lote.

- [ ] **Step 5: Run Visual Director tests**

Run: `py -3.10 -m pytest auto_channel/tests/test_visual_style.py auto_channel/tests/test_visual_director.py auto_channel/tests/test_visual_director_autofill.py -q`
Expected: PASS.

### Task 3: Serviço TypeScript de persistência

**Files:**
- Create: `src/main/automations/factory-visual-style.ts`
- Create: `src/main/automations/factory-visual-style.test.ts`
- Modify: `src/shared/types.ts`

**Interfaces:**
- Consumes: pasta registrada da Fábrica e nome do canal do Syntax.
- Produces: `getFactoryVisualStyle`, `saveFactoryVisualStyle`, `disableFactoryVisualStyle`, `importFactoryVisualStyle`.

- [ ] **Step 1: Write failing Node tests**

Cobrir descoberta tolerante pelo campo `channel`, criação atômica do `.md` e sidecar, desativação
sem apagar o Markdown, skill ativa ausente como `invalid`, e rejeição de import maior que 512 KiB.

- [ ] **Step 2: Run tests to verify they fail**

Run: `node --disable-warning=MODULE_TYPELESS_PACKAGE_JSON --experimental-strip-types --test src/main/automations/factory-visual-style.test.ts`
Expected: FAIL porque o módulo ainda não existe.

- [ ] **Step 3: Implement the service**

Usar `fs/promises`, normalização NFD, match canônico de `channels/*.json`, paths fixos em
`user_data/visual_skills`, frontmatter automático para import sem cabeçalho, validação e escrita
temporária seguida de rename.

- [ ] **Step 4: Run service tests**

Run: o mesmo comando do Step 2.
Expected: PASS.

### Task 4: IPC seguro e API do preload

**Files:**
- Modify: `src/shared/events.ts`
- Modify: `src/preload/index.ts`
- Modify: `src/main/ipc/automations.ts`

**Interfaces:**
- Consumes: serviço da Task 3 e a entry da Fábrica na porta 5582.
- Produces: `window.api.visualStyle.get/saveAndActivate/importSkill/useDefault`.

- [ ] **Step 1: Add typed IPC channels and preload methods**

Adicionar `VisualStyle.Get`, `Save`, `Import` e `UseDefault`, usando os tipos compartilhados.

- [ ] **Step 2: Register main handlers**

Resolver a Fábrica com `resolveFactoryAutomation(loadSettings().automations)`, retornar estado
`unavailable` em vez de lançar para configuração ausente e nunca expor leitura arbitrária ao renderer.

- [ ] **Step 3: Run Node typecheck**

Run: `npm run typecheck:node`
Expected: PASS.

### Task 5: Card Estilo visual no canal

**Files:**
- Modify: `src/renderer/src/pages/ChannelDetail.tsx`

**Interfaces:**
- Consumes: `window.api.visualStyle` da Task 4 e `channel.name`.
- Produces: editor/importador/ativador com status e prévia local.

- [ ] **Step 1: Add the card component**

Criar `ChannelVisualStyleCard` com loading, status, textarea Markdown, importar via `pickFile`, salvar
e ativar, voltar ao padrão e painel recolhível de prévia da pilha aplicada.

- [ ] **Step 2: Add clear failure states**

Desabilitar ações quando a Fábrica/canal local não puder ser resolvido e exibir a mensagem retornada
pelo main. Confirmar antes de voltar ao padrão quando houver custom ativa.

- [ ] **Step 3: Run renderer typecheck and build**

Run: `npm run typecheck && npm run build`
Expected: PASS.

### Task 6: Documentação, bundle e regressão

**Files:**
- Modify: `auto_channel/AGENTS.md`
- Modify: `auto_channel/CLAUDE.md`
- Modify: `package.json`
- Regenerate: `resources/automations/fabrica/**`

**Interfaces:**
- Consumes: implementação completa das Tasks 1-5.
- Produces: snapshot instalável preservando `user_data/visual_skills` em upgrades.

- [ ] **Step 1: Document resolution and persistence**

Registrar os três estados, paths, fallback e o fato de o updater não gerenciar `user_data/`.

- [ ] **Step 2: Add the Node service test to release verification**

Incluir `factory-visual-style.test.ts` no script `test:fabrica-updater`.

- [ ] **Step 3: Run complete Factory tests**

Run: `py -3.10 -m pytest auto_channel/tests -q`
Expected: todas passando.

- [ ] **Step 4: Run desktop release checks**

Run: `npm run test:fabrica-updater && npm run typecheck:node && npm run typecheck:web && npm run build`
Expected: todos passando.

- [ ] **Step 5: Regenerate and verify snapshot**

Run: `npm run snapshot-fabrica && npm run test:fabrica-snapshot`
Expected: snapshot novo contém código/skills oficiais e não contém `user_data/visual_skills`.

- [ ] **Step 6: Inspect diffs and managed-file behavior**

Confirmar que `.env`, `jobs`, `runs`, marker local e skills personalizadas não foram tocados; revisar
`git diff --check` nos dois repositórios.
