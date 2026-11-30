# PLANO — 20 vídeos/dia + Integração com o Syntax Desktop

Data: 2026-07-04 (rev. 4 — incorpora a pesquisa Remotion dos 11 vídeos, valida os artefatos
Syntax encontrados). Baseado em análise dos runs/logs reais do `auto_channel`, do pacote operacional
do Syntax Desktop (contrato de webhook, lifecycle de automações), do monorepo novo `syntax`, da
política atual do YouTube e dos docs `remotion-claude-code-*-2026-07-04.md`.

Artefatos Syntax encontrados em disco:

- `D:\Pacote-Socio-Syntax-Desktop`: pacote operacional/documentado que descreve o Syntax Desktop
  usado no dia a dia com automações locais via webhook (`/webhook/roteiro`) e Kanban.
- `D:\Pacote-Socio-Syntax-Desktop\automacao-bbb-v0.15.0.zip`: automação antiga funcional; contém
  o contrato prático do webhook, batching Talkify, cópia para `prontos/` e PATCH Supabase.
- `C:\Users\thyag\Downloads\syntax`: monorepo novo/scaffolding de plataforma. Tem web/desktop/API,
  schemas de TTS, SRT VEO, R2 e Flow worker, mas não é o contrato operacional BBB/Kanban já usado.
  Útil como referência de produto futuro, não como base imediata da ponte AutoChannel.

---

## 1. Diagnóstico (números reais, não estimativa)

Evidência dos logs de 15/jun (canal `ecosdasenzala`, vídeos de ~30min):

| Fase | Tempo medido | Fonte |
|---|---|---|
| Roteiro multi-pass (canon + 3 atos) | ~2min | log `3jjmgi`: 17.7s + 40.5s + 38.5s + 26.7s |
| Overlay Planner | ~23s | idem |
| Visual Director (3 batches paralelos) | ~51s | idem |
| **Imagens Nano Banana (FASE 1)** | **~37min p/ 129 únicas (~3.5 img/min)** | `17:10 → 17:47` |
| Veo i2v (FASE 2, fila grátis) | variável (fila relaxed) | 15 clipes |
| TTS + montagem + overlays | ~15-20min | job done total 70min |
| **Total por vídeo** | **~70-90min, serial** | job `3jjmgi`: 20:02→21:12 |

**O problema estrutural:** no run mais recente (config atual, `stock: 0.0`), o spec tem
**233 beats = 233 prompts de imagem ÚNICOS, com ZERO reuso** (`clip_ref` nunca emitido pelo
Visual Director). A 3.5 img/min, só as imagens custam **~63min/vídeo**. Para 20 vídeos/dia
isso dá ~21h só de Nano Banana — matematicamente impossível no DP atual (2 contas), mesmo
24/7 sem nenhuma falha.

**As falhas da fila (7 failed):** `exit=3221226091` (0xC000026B — logoff/desligamento do
Windows no meio do run) e `exit=1073807364` (0x40010004 — processo terminado). Ou seja: a
máquina dormiu/deslogou durante a madrugada e os jobs morreram. O último log mostra beats
presos em `status=pending` (DP afogado ou já sem sessão). Nenhuma dessas falhas é do
pipeline em si — são falhas de ambiente sem recuperação automática.

**Achado-bônus:** o mecanismo de reuso JÁ EXISTE de ponta a ponta e está ocioso:
`schemas.Beat.clip_ref` + `editor._resolve_source` (reusa a fonte) + `editor._ken_burns_vf`
com 4 movimentos por `variation` (docstring literal: *"pra reusos da MESMA imagem"*). Falta
só o Visual Director emitir os refs.

---

## 2. A matemática da meta (20 vídeos/dia de 20-30min)

| Cenário | Imagens únicas/vídeo | Tempo imagens | Total/vídeo | Capacidade/dia (serial, 24/7) |
|---|---|---|---|---|
| Hoje | ~233 | ~63min | ~85-100min | ~14-16 (sem folga, falha mata) |
| + Reuso agressivo (Frente 2A) | ~90-110 | ~26-31min | ~50-55min | ~24-26 |
| + Reuso + 2 contas DP extras (4 total) | ~90-110 | ~13-16min | ~35-40min | ~35+ |

Conclusão: **reuso de imagem é a alavanca nº 1** (custo zero, só prompt/skill/config) e
**+2 contas Google no DP é a nº 2** (custo zero, ação sua, escala linear — as lanes
multi-conta já estão implementadas e testadas). Gemini Image API pago (~$5/vídeo ≈ $100/dia
em 20 vídeos) fica só como transbordo opcional, não como caminho principal.

---

## 3. Frente 1 — Confiabilidade (pré-requisito de tudo)

Sem isso, qualquer meta diária morre numa madrugada. Tudo aditivo, seguindo o padrão do
hardening v10:

1. **Anti-sleep durante job** (`worker.py`): `SetThreadExecutionState(ES_CONTINUOUS |
   ES_SYSTEM_REQUIRED)` via ctypes enquanto há job rodando; libera no idle. Mata a causa
   raiz dos 7 failed (máquina dormiu).
2. **Auto-resume no boot do worker**: ao subir, o worker varre `jobs/failed/` procurando
   jobs com `spec.json` parcial no run correspondente e exit codes de ambiente (0xC000026B,
   0x40010004, etc.) e re-enfileira como `--from-spec <run>/spec.json` (idempotente — reusa
   roteiro/TTS/plan e só re-gera beats sem `image_file`/`clip_file`). Hoje isso é manual
   (§10A do CLAUDE.md); vira automático com allowlist de exit codes de ambiente.
3. **`AUTO_CHANNEL_MAX_ATTEMPTS=2` como default** para falha transitória de DP (StallGuard,
   timeout) — o requeue com cap já existe (`cleanup_stale`), só é usado para worker morto.
   Estender ao `fail()` quando o erro casar com padrões transitórios.
4. **Watchdog de fim de dia**: tarefa agendada leve que confere `counts()` e, se houver
   failed re-enfileirável, dispara o resume. (Posso montar via scheduled task do Windows ou
   um `--sweep` no worker.)

Critério de aceite: derrubar o DP no meio de um job de teste + simular logoff → o vídeo
termina sozinho depois, sem intervenção e sem re-gastar TTS.

---

## 4. Frente 2 — Throughput

### 2A. Reuso de imagem no Visual Director (a grande alavanca)

Mudança em `skills/skill-visual-director.md` + `visual_director.py` (validação), sem mexer
no editor (já pronto):

- **Banco de locações por vídeo**: o prompt do VD passa a exigir um bloco `locations` (ex.:
  cozinha da casa grande, senzala, salão do baile, quarto da sinhá, pátio) com UMA imagem
  master por locação. Beats de contexto/retorno à locação emitem `clip_ref` para o beat
  master em vez de prompt novo. O editor aplica Ken Burns com `variation` diferente por
  shot → mesma imagem vira 3-4 planos visualmente distintos (zoom in centro, zoom out, pan
  direita, pan cima).
- **Personagens recorrentes**: idem para o rosto do vilão/vítima em momentos de "reação" —
  1 retrato master por personagem + reusos com movimento diferente. (O canal já tem
  `character_descriptors` e `VisualEntity` no schema; hoje sub-usados.)
- **Regra no prompt**: só gerar imagem nova quando a cena introduz elemento novo (ação,
  objeto, revelação). Meta explícita no prompt: ≤ N imagens únicas (N derivado de
  `flow_budget`/duração, ex. `dur_s // 18`).
- **Validação dura** em `_items_to_beats`: se o batch estourar o teto de prompts únicos,
  converter os excedentes de menor `role` em `clip_ref` do master da mesma locação
  (fallback determinístico, espelhando o `_cap_flow_beats`).
- **Merge de blocos calmos**: `merge_short_blocks` hoje só funde <2.5s; adicionar merge de
  blocos consecutivos na MESMA locação sem ação nova (teto ~14s por shot). Menos shots =
  menos imagens e ritmo mais contemplativo, que combina com o canal.

Medição: contador `unique_prompts` no log do run; alvo ≤110 num vídeo de 30min.

**Status 2026-07-04:** primeira fatia implementada e testada.

- `visual_director.py` agora aceita item com `clip_ref`, preserva no `Beat` e não exige
  `image_prompt`/`video_prompt`/`broll_queries` quando o shot é reuso.
- `schemas.VideoSpec.validate` aceita `clip_ref` válido sem exigir mídia própria no beat.
- `flow_runner_dp.flow_beats/still_beats` pulam beats com `clip_ref`; eles não entram no Nano
  Banana/Veo.
- `broll.resolve_broll` pula beats stock com `clip_ref`; eles não batem Pexels/Pixabay.
- `skill-visual-director.md` e o prompt runtime foram atualizados para incentivar `clip_ref` e
  `reuse_key`.
- `reuse_key`/`visual_key`/`location_id`/`entity_id`: quando dois itens usam a mesma chave, o
  primeiro vira master e os seguintes são convertidos automaticamente em `clip_ref`.
- `visual_audit.py`: ferramenta local para auditar qualquer `spec.json` sem chamar Claude, TTS, DP,
  Nano Banana, Veo ou bancos de mídia:
  `python -m auto_channel.visual_audit <run>\spec.json`.
- `run.py` agora salva automaticamente `visual_audit.json` logo após o Visual Director e imprime o
  placar no console. O próximo vídeo já dirá, no próprio log, quantas imagens Nano Banana e clipes
  Veo ainda serão necessários.
- Nova flag operacional: `--gate-visual-plan`. Ela roda até o Visual Director + `visual_audit.json`
  e para antes de B-roll/Flow. É o modo correto para replanejar/auditar um vídeo real sem gastar
  Nano Banana, Veo ou quota de banco de mídia.
- A tela `Nova Geração em Lote` da UI agora tem o toggle **Parar após auditoria visual**, que envia
  essa flag para os jobs. Assim a validação de orçamento visual fica disponível no fluxo sem terminal.
- `visual_audit.json` agora inclui `image_budget`, `image_budget_status` (`ok`/`over`) e
  `image_budget_over_by`. O `run.py` passa o orçamento explícito do canal
  (`unique_image_budget`/`max_unique_images`) quando existir; caso contrário, a auditoria usa a
  duração do spec.
- `run.py` também ignora `clip_ref` ao decidir se há cenas pendentes de Flow. Reuso não chama o DP.
- `schemas.VideoSpec.validate` passou a rejeitar `clip_ref` inexistente ou apontando para uma cena
  futura; erro de referência quebra cedo, antes da montagem.
- `visual_director.py` agora injeta `ORCAMENTO DE IMAGENS UNICAS` no prompt. O teto vem de
  `visual_director.unique_image_budget` / `max_unique_images` quando configurado; senão deriva da
  duração (`target_duration_seconds // 18`) ou do tamanho do lote. A skill também manda tratar esse
  teto como regra editorial, não sugestão decorativa.
- `channels/ecosdasenzala.json` agora fixa `visual_director.unique_image_budget = 110` e
  `visual_director.enforce_image_budget = true`. Ou seja: esse canal passa a ter um teto real de
  imagens Nano Banana por vídeo, não apenas uma recomendação no prompt.
- `run.py` agora aplica um gate antes de B-roll/Flow: se a auditoria vier acima do orçamento e o
  canal estiver com `enforce_image_budget`, o run aborta cedo com uma mensagem clara, sem gastar
  fila do DP em um plano visual caro demais.
- `visual_director.py` também ganhou uma rede de segurança determinística: depois de receber todos
  os lotes, ele preserva masters visuais dentro do teto e converte imagens excedentes em `clip_ref`
  para cenas anteriores. O gate do `run.py` fica como proteção final, não como primeira resposta.
- Baseline confirmado com o run
  `runs/20260615_205609_a_costureira_forrou_o_corpete_da_sinha_c/spec.json`: 233 cenas, 0 `clip_ref`,
  233 imagens Nano Banana estimadas, 30 clipes Veo, 0 duplicações exatas de prompt.
- Testes: `126 passed` com pytest; `node --check bridge/webhook-bridge.js`; `node --test`
  com `5 passed`. Aviso residual: o pytest não consegue escrever `.pytest_cache`
  na pasta pai por permissão, mas isso não afeta os testes.

Ainda falta para fechar a meta de throughput: rodar um próximo Visual Director já com `clip_ref` /
`reuse_key`, auditar o novo `spec.json` com `visual_audit.py` e confirmar se os
`estimated_nano_banana_images` caem para ≤110. Se ainda ficar alto, o gargalo deixa de ser ausência
de reuso e passa a ser qualidade editorial do agrupamento visual; aí ajustamos o Style Card/regras
de master por locação, não a proteção técnica.

**Status 2026-07-08:** primeiro vídeo completo ponta-a-ponta usando o sistema de reuso, e um bug
de robustez do próprio reuso corrigido no caminho.

- `video.mp4` (34min, canal `ecosdasenzala`) saiu com 60 imagens únicas (calibração de teste —
  `unique_image_budget` reduzido de 110→60 e `flow_budget` de 30→0 só pra essa rodada, ver
  `CLAUDE.md` §4) e **0 cenas com footage genérico**.
- Bug achado e corrigido: `editor._resolve_source` só seguia `clip_ref` 1 nível. Quando o
  enforcement do `unique_image_budget` rebaixava um master a reuso (A referencia B) e B por sua
  vez também virava reuso de outro beat (B referencia C), o editor não achava a imagem de C e
  caía em footage genérico — era a causa das "57 cenas flow/still SEM clipe próprio" vistas no
  diagnóstico. Fix: `_follow_ref_chain` (commit `ff958dc`) segue a cadeia completa até achar o
  clipe real, com guard anti-ciclo por `order`. Testes: `tests/test_editor_reuse_chain.py` (4).
- Dois outros fixes de robustez do Visual Director na mesma sessão (batch 50→30 blocks +
  auto-preenchimento de blocos esquecidos via `_nearest_covered`, e fallback `json_repair` pra
  JSON malformado do Claude/Vexira) — detalhe completo em `CLAUDE.md` §15. Suíte: 169 passed.

### 2B. Mais contas DP (ação sua, ganho linear)

+2 contas Google no DP Desktop → 32 slots. As lanes por conta já rodam em paralelo com
loop próprio (§7 do CLAUDE.md, 17 testes). Com 4 contas + reuso: ~13-16min de imagens por
vídeo. É a diferença entre "20/dia apertado" e "20/dia com folga pra falhar e re-tentar".

### 2C. Cache e disciplina do b-roll (quando stock voltar a ser usado)

O log mostra tempestade de 429 do Pexels (cota 200 req/h). Para `ecosdasenzala` hoje é
irrelevante (`stock: 0`), mas para outros canais e para a Frente 4 (texturas de época):
rate limiter global compartilhado entre workers + cache por query normalizada em
`_broll_cache` com TTL, e Pixabay como primário quando o Pexels estiver em cooldown.

### 2D. (Opcional, decidir depois) Transbordo Gemini

Só se, medido após 2A+2B, ainda faltar capacidade: rotear o excedente de imagens para a
Gemini Image API quando a fila DP passar de um limiar. Custo estimado ~$5/vídeo — caro
como padrão, aceitável como válvula de escape em dia de pico.

---

## 5. Frente 3 — Integração com o Syntax Desktop

Modelo aprovado: **auto_channel vira uma automação registrada no Syntax**, como BBB (5580),
espiritualidade (5581). Divisão de trabalho: **Syntax gera o roteiro** (kanban, agentes,
skills, Vexira/Gemini/Qwen) → **auto_channel faz TTS + visual + montagem**.

### Contrato (confirmado no pacote operacional do Syntax/automação BBB)

O pacote operacional usa o modelo: Syntax/Desktop/Browser envia POST para uma automação local em
`http://localhost:<porta>/webhook/roteiro`. A automação antiga BBB confirma este payload mínimo:
`titulo`, `roteiro` (texto completo), `contexto`, `idioma`, `canal_pasta`, `ciclo`,
`numero_video`, `pipeline_item_id`, `batch`, além de campos já presentes no código da v0.15.0:
`voice_id`, `voice_effects`, `user_access_token` e `user_refresh_token` para PATCH Supabase com
renovação em 401. O Syntax espera da automação: `POST /webhook/roteiro`, `GET /status`,
`GET /health`, resposta rápida no POST e, ao final, PATCH do card para a etapa editada.

O monorepo novo `C:\Users\thyag\Downloads\syntax` já tem conceitos compatíveis (TTS API, SRT
word-level, SRT VEO, R2, Flow worker e desktop API local em 7812), mas ainda está em scaffolding e
não contém o `fireChannelWebhook`/contrato Kanban operacional. Portanto, a primeira integração deve
mirar o contrato BBB comprovado; o monorepo novo vira fonte para uma integração v2 quando ele for o
produto ativo.

### Peça nova: bridge Node fina dentro do auto_channel

`auto_channel/bridge/webhook-bridge.js` (Node puro, zero deps, porta **5582**):

- `POST /webhook/roteiro` → valida payload → grava `roteiro` em
  `runs/_syntax_inbox/<ts>_<slug>.txt` → enfileira via
  `python -m auto_channel.enqueue --channel <slug> --script-file <txt>`, com um
  `syntax_meta.json` ao lado (pipeline_item_id, tokens, canal_pasta, ciclo, numero_video)
  → responde 200 imediato (fila é assíncrona por natureza).
- `GET /status` → lê `jobs/{pending,running,done,failed}/` direto do disco (fila é
  file-based — o Node lê os JSONs sem chamar Python) e devolve o shape que a UI do Syntax
  já consegue consumir (`pending`, `running`, `done`, `failed`, `current_render`, `jobs`).
- **Nome do entry de propósito `webhook-bridge.js`** (não `webhook-server.js`): evita confundir o
  AutoChannel com a automação BBB e deixa claro que esta ponte só traduz o contrato do Syntax para a
  fila file-based do AutoChannel. Se a versão ativa do Syntax exigir `webhook-server.js`, criar um
  wrapper fino com esse nome que apenas importa o bridge, sem copiar a lógica BBB.
- Atalho Windows: `abrir_bridge_syntax.bat` sobe a ponte com `node bridge\webhook-bridge.js`.
- Config exemplo: `bridge/bridge-config.example.json` com porta, Python, canal padrão, mapa de
  canais, `extraArgs`, `manageWorker` e `workerId`.

**Status 2026-07-04:** primeira fatia implementada e testada.

- `bridge/webhook-bridge.js`: `POST /webhook/roteiro`, `GET /status`, `GET /health`, tradução
  `canal_pasta` → slug do AutoChannel, gravação de roteiro e `syntax_meta`, chamada ao
  `auto_channel.enqueue`.
- `bridge.createWorkerSupervisor`: quando `manageWorker=true`, sobe
  `python -m auto_channel.worker --id w1 --jobs-dir <jobs>`; `/status` expõe
  `worker.enabled/running/pid`. Default desligado para evitar worker duplicado quando UI/tray já
  estiver controlando a fila.
- `bridge/webhook-bridge.test.js`: cobre payload válido, payload sem roteiro e leitura da fila.
- Validação: `node --check bridge\webhook-bridge.js`, `node --test bridge\webhook-bridge.test.js`
  e `pytest auto_channel/tests -q` passaram (`117 passed` no Python; 5 testes Node na ponte).

### Fechamento do ciclo (lado Python)

Hook de conclusão no `worker._run_job`: se o job tem `syntax_meta`, ao completar copia
`runs/<ts>/video.mp4` para `<canal_pasta>/<ciclo>/prontos/` com a numeração combinada e, se houver
credenciais, atualiza o card no Supabase para `stage='editing'`, `status='on_track'`.

**Status 2026-07-04:** cópia local + PATCH Supabase implementados e testados.

- `syntax_delivery.py`: lê `<roteiro>.syntax_meta.json`, resolve `canal_pasta`/`ciclo`/`numero_video`,
  copia o MP4 final para `prontos/` e grava `delivered_video` de volta no meta.
- `syntax_delivery.patch_syntax_card`: replica o contrato da automação BBB antiga:
  `PATCH {SUPABASE_URL}/rest/v1/pipeline_items?id=eq.<pipeline_item_id>` com
  `{stage: "editing", status: "on_track"}` usando `SUPABASE_ANON_KEY` +
  `user_access_token`. Se o PATCH voltar 401 e houver `user_refresh_token`, renova em
  `/auth/v1/token?grant_type=refresh_token` e tenta o PATCH mais uma vez.
- `worker.py`: no sucesso (`exit_code == 0` + `FINAL_VIDEO=...` no log), chama `deliver_output` antes
  de `job_queue.complete`; se entregar, o job final em `jobs/done` também carrega
  `syntax_delivered_video`.
- O PATCH é **best-effort**: falha de API fica registrada em `syntax_meta.syntax_patch`, mas não
  transforma MP4 pronto em job falho.
- Validação: `tests/test_syntax_delivery.py`; suíte Python `117 passed`.

### Chave DarkPlanner via Supabase — fecha o último "segredo" hardcoded (confirmado 2026-07-08)

Confirmado por investigação do código dos dois lados (Syntax + auto_channel): o Syntax Desktop
**não gera áudio** — ele manda só o TEXTO do roteiro + `voice_id` + `voice_effects` +
`canal_pasta` + `user_access_token` (JWT) via `fireChannelWebhook`. Quem gera o áudio (Dark
Planner TTS) é a AUTOMAÇÃO, igual o BBB. Faltava a automação buscar a `darkplanner_api_key` do
Supabase em vez de depender só do `.env` local — resolvido com `supabase_settings.py`:

- `get_darkplanner_key(access_token, refresh_token)`: GET
  `system_settings?key=eq.darkplanner_api_key` autenticado como o usuário (JWT do payload), com
  refresh de token em 401 (protegido por RLS `authenticated`-only) — espelha o padrão do
  `webhook-server.js` do BBB.
- `resolve_darkplanner_key(script_file)`: acha o `.syntax_meta.json` irmão do roteiro (gravado
  pelo `webhook-bridge.js`), extrai `user_access_token`/`user_refresh_token`, chama
  `get_darkplanner_key`.
- Plugado em `run.py` [2/5] antes de `voice.synthesize`. Aditivo: sem meta/JWT (modo standalone
  via `--title`/CLI direta) → `None` → cai no `DARKPLANNER_API_KEY` do `.env` como sempre.
- Exige `SUPABASE_URL` + `SUPABASE_ANON_KEY` no `.env` do auto_channel (a anon key é pública por
  design — a RLS que protege). Testes: `tests/test_supabase_settings.py` (11).

Com isso, a ponte Syntax→auto_channel fica **zero-chave-manual multi-máquina**: qualquer máquina
com o bundle do auto_channel + as 2 vars públicas do Supabase consegue gerar áudio sem copiar a
`dpk_...` local — mesmo modelo que o Syntax já usa pro BBB.

### Mapeamento canal Syntax → canal auto_channel

`bridge/bridge-config.json`: `{ "Ecos da Senzala": "ecosdasenzala" }`. O canal do Syntax
carrega pasta/webhook/numeração; o slug do auto_channel carrega o DNA visual. A voz continua
a do `channels/<slug>.json` (o `voice_id` do payload é logado; se divergir, avisa — decidir
depois se passa a valer o do Syntax).

### Registro no Syntax (config, sem código novo no Syntax)

Settings → automações → nova entry: pasta `D:\Nova pasta (2)\Nova pasta (2)\auto_channel`,
entry `bridge/webhook-bridge.js`, porta 5582. No canal "Ecos da Senzala" do Supabase:
`webhook_url = http://127.0.0.1:5582/webhook/roteiro`. Fluxo do dia vira: colar 20 títulos
no kanban → gerar roteiros (provider que preferir) → selecionar → "Enviar ao editor" →
acompanhar na tela Automações e/ou na UI do auto_channel.

Limitação assumida: exige Python na máquina (a sua já tem). Empacotar pro sócio (estilo
bundle-extractor) fica pra uma fase futura, igual ao plano do qwen-server.

### O que o `--title` do auto_channel vira

Continua existindo como porta alternativa (UI própria/CLI), mas o caminho principal passa a
ser o roteiro do Syntax. Zero remoção de código.

---

## 6. Frente 4 — Qualidade e autenticidade (YouTube)

O que a política diz hoje (oficial, atualização 15/jul/2025 que renomeou "conteúdo
repetitivo" → **"conteúdo inautêntico"**): monetiza quem tem conteúdo original, não
produzido em massa com molde; o critério literal é *"se o espectador médio percebe
claramente que o conteúdo difere de vídeo pra vídeo, está ok — mesma intro/outro pode,
desde que o miolo varie"*. O que derruba: template repetido em escala, slideshow com
narração mínima, variação só de título. A onda de enforcement de 2026 está atingindo
exatamente canais faceless de "AI slop" — imagem parada, voz sintética genérica, estrutura
idêntica.

Posição do canal: **forte no roteiro** (histórias originais multi-pass, cada uma com canon
próprio) e **médio no visual** (still + Ken Burns dominante pode ler como slideshow
sofisticado). Plano:

1. **Rótulo de conteúdo alterado/sintético**: cenas históricas realistas geradas por IA
   exigem a marcação "conteúdo alterado ou sintético" no upload. Custo zero, obrigatório,
   e protege o canal. (Vira checklist do upload; se um dia automatizarmos o upload, vai no
   payload da API.)
2. **Biblioteca Remotion "colonial"** — virou frente própria (Frente 5, abaixo), atualizada
   com as lições da pesquisa dos 11 vídeos de Remotion+IA.
3. **Música ambiente com ducking**: portar a abordagem do BBB 0.25.0 (pasta `music/`
   opt-in por canal, uma trilha sorteada por vídeo, `amix` com volume baixo sob a
   narração). Preenche o "silêncio de slideshow" e diferencia vídeos entre si.
4. **Variação entre vídeos do mesmo dia**: com 20/dia no MESMO canal, o risco de "mass-
   produced" é real. Mitigações baratas: seed de variação no Style Card por vídeo (hora do
   dia, estação, clima — mantendo o DNA), rotação de trilha, thumbnails com composição
   variada, descrição única por vídeo (o roteirista já pode gerar). Recomendação honesta:
   avaliar 2 canais de ~10/dia em vez de 1 de 20 — mesma produção, metade do risco de
   flag por frequência.
5. **Motion em 100% dos shots** já é garantido pelo editor (anti-loop, ken-burns, slow-mo);
   manter o `--no-motion` só pra debug.

**Status 2026-07-04:** primeira auditoria local implementada.

- `authenticity_audit.py`: audita um `spec.json` sem chamar IA/YouTube e gera sinais objetivos:
  necessidade de declarar uso de IA, densidade narrativa, proporção de reuso visual, proporção de
  stock e checklist de upload.
- `run.py` grava `authenticity_audit.json` logo após `visual_audit.json`, inclusive no modo
  `--gate-visual-plan`. O checkpoint de replanejamento agora mostra custo visual e riscos de
  autenticidade antes de gastar B-roll/Nano Banana/Veo.
- O checklist marca `youtube_ai_use_yes` quando há imagens/vídeos realistas gerados por IA e sugere
  aviso curto de dramatização/IA na descrição. Isso espelha a exigência oficial de disclosure para
  conteúdo realista gerado/alterado por IA.
- Testes focados: `10 passed` para auditoria visual + autenticidade + integração no run.

---

## 6B. Frente 5 — Biblioteca Remotion "colonial" (o polimento do vídeo perfeito)

Decisões tomadas com base na pesquisa dos 11 vídeos (docs `remotion-claude-code-*`):

**Papel do Remotion (decidido): tudo que é gráfico/overlay é Remotion; o corpo do vídeo
continua no FFmpeg.** É o modelo que os próprios vídeos convergem ("inserts/overlays, não
editor final") e o único compatível com 20/dia — o `editor.py` monta 334 shots em ~3min,
enquanto full-Remotion via Chromium não escala. E o auto_channel já está NA FRENTE dos 11
vídeos num ponto: renderiza ProRes 4444 com **alpha real** headless, sem green screen nem
blend Screen no editor manual.

**Princípio central extraído da pesquisa: direção de motion em DEV-TIME, não em runtime.**
Os vídeos mostram refino interativo cena a cena (~45min/peça) — isso não escala. Aqui, o
refino fino (frames, easing, entrada/saída, "escadinha", px) acontece UMA vez, quando cada
componente é construído comigo; em produção o pipeline headless só injeta props. A
qualidade fica "assada" no componente, determinística.

### Catálogo v1 (aprovado completo — 8 componentes)

Todos em tema `colonial.ts` (design tokens: paleta âmbar/pergaminho/sépia + sangue-seco,
Cormorant Garamond — a mesma serifada das legendas —, texturas de pergaminho/grão de
filme, vinheta de vela), ao lado do `neon.ts` existente:

| Componente | Uso no vídeo | Âncora de colocação |
|---|---|---|
| `TitleCard` | Cartão do cold open com o título dramático | Início (0-8s) |
| `ChapterCard` | Transição entre os 3 atos | Fronteiras dos atos (o multi-pass JÁ conhece as emendas) |
| `CharacterIntro` | Lower-third "Joaquina, a costureira" | 1ª menção do personagem no SRT |
| `LocationStamp` | Selo "Recôncavo, 1858" | Estabelecimento de cena |
| `QuoteCard` | Provérbio/frase moral em destaque | `anchor_phrases.morals` do config, achadas no SRT |
| `LegendCard` | Cartão de epílogo "lenda local" | Bloco final (`outro`) |
| `TransitionInk` | Transição alpha (tinta/vinheta/sopro de vela) | Junto com ChapterCard nas fronteiras |
| `SubscribeCTA` | Like/inscrição estilizado de época | `anchor_phrases.cta_final` |

### Implementação

1. **Tema + componentes**: `remotion/src/compositions/colonial.ts` + os 8 `.tsx` importando
   dele (mesmo padrão do `neon.ts` atual). Config do canal ganha `overlays.theme:
   "colonial"`; `OVERLAY_COMPOSITIONS` estendido em `schemas.py`.
2. **Colocação barata (pouco LLM)**: TitleCard, ChapterCard, LegendCard e SubscribeCTA são
   posicionáveis por estrutura determinística — início do vídeo, fronteiras dos atos (o
   multi-pass já conhece as emendas), bloco `outro` e `anchor_phrases.cta_final` do config.
   Zero chamada extra de LLM. Só CharacterIntro, LocationStamp e QuoteCard precisam de
   âncora no SRT — e usam a máquina que JÁ existe (`find_phrase_ms` + skill do Overlay
   Planner estendida com os 3 tipos novos), sem chamada adicional (mesma chamada única do
   plano de overlays).
3. **Assets nomeados do tema** (lição dos "brand assets" do vídeo 6): pasta
   `remotion/public/colonial/` com texturas de pergaminho, grão de filme, ornamentos,
   vinheta de vela — arquivos fixos referenciados POR NOME pelos componentes. A
   consistência visual vem dos assets versionados, não de prompt.
4. **Dev-time com referência visual + versionamento** (lições dos vídeos 4 e 9): cada
   componente é construído UMA vez comigo a partir de imagem de referência (Pinterest /
   Nano Banana), com direção técnica precisa (frames, easing, px, "escadinha"); revisão
   cria `ComponentV2.tsx` em vez de sobrescrever — rollback barato. Em produção o pipeline
   headless só injeta props (qualidade "assada" no componente, determinística).
5. **SFX ancorado aos overlays** (extensão barata da Frente 4.3): whoosh de tinta / pena
   riscando / sopro de vela no `start_ms` de cada overlay, mixado no `amix` da montagem
   junto com a trilha ambiente. Pasta `sfx/` por tema, sorteio determinístico por seed do
   vídeo. Preenche o "silêncio de slideshow" nos momentos gráficos.
6. **Validação por STILL**: cada componente é aprovado por frame renderizado
   (`npx remotion still`) antes de entrar no catálogo — nunca por vídeo inteiro (regra que
   o `neon.ts` já segue, mantida).

---

## 7. Ordem de execução

1. **Frente 1 — Confiabilidade** (anti-sleep, auto-resume, requeue transitório, sweep).
   Pré-requisito de qualquer meta diária.
2. **Frente 2A — Reuso de imagem no Visual Director** (alavanca nº 1 de throughput) +
   reintrodução de ~15% stock no mix do `ecosdasenzala` (cutaways sensoriais; download
   instantâneo) com cache/rate-limiter do 2C.
3. **Frente 2B — +2 contas Google no DP** (ação do Thiago, ganho linear).
4. **Frente 5 — Biblioteca Remotion colonial** (8 componentes, dev-time comigo).
5. **Frente 3 — Bridge Syntax** (webhook-bridge.js porta 5582 + hook de conclusão).
6. **Frente 4 — Autenticidade** (rótulo sintético no upload, música+ducking, variação
   entre vídeos, avaliar 2 canais de 10/dia).

Critério de aceite global: 1 vídeo de 30min sai end-to-end em ≤40min com 4 contas DP,
sobrevive a logoff/sleep no meio, e visualmente não lê como slideshow (motion 100%,
overlays temáticos, música, SFX).

> Nota: seções 6B.2-6 e 7 reconstruídas em 2026-07-04 após truncamento do arquivo
> original, já incorporando a análise completa dos 3 docs da pesquisa Remotion
> (`remotion-claude-code-{pesquisa,analise-detalhada,transcricoes}-2026-07-04.md`).
