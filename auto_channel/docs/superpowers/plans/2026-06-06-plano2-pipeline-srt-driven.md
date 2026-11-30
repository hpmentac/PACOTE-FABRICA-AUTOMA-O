# Plano 2 — Pipeline SRT-driven (Sincronia) (Implementation Plan)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Reordenar o pipeline para a NARRAÇÃO vir antes do plano visual, e a segmentação visual ser derivada do SRT (blocos de ~8s) — cada cena nasce colada no tempo exato da fala.

**Architecture:** Depois da narração, o `auto_channel` re-segmenta o vídeo em BLOCOS de ~8s a partir do SRT palavra-a-palavra (sempre disponível). Cada bloco vira um "beat" com `start_ms`/`end_ms` REAIS + o texto falado. O `plan_visuals` (em LOTES paralelos, usando `skill-plano-visual`) decide cena/gráfico e escreve o prompt por bloco. A montagem já concatena beats na duração deles → alinha com o áudio. Headless preservado.

**Tech Stack:** Python 3.10, pytest. Reusa `voice.parse_srt_words`, `schemas.Beat`, `skill_loader` (Plano 1).

---

## Pré-requisito
Plano 1 concluído (`skill_loader.py` existe). Git: commits opcionais (ver Plano 1).

## File Structure
- Create `auto_channel/visual_blocks.py` — agrupa o stream de palavras do SRT em blocos de ~8s e converte em `Beat`s. Responsabilidade única: segmentação temporal.
- Create `auto_channel/skills/skill-roteiro.md` — metodologia do roteiro (narração).
- Create `auto_channel/skills/skill-plano-visual.md` — metodologia de mapear bloco→cena/gráfico.
- Create `auto_channel/tests/test_visual_blocks.py`.
- Modify `auto_channel/claude_cli.py` — `build_script_prompt` injeta `skill-roteiro`; runner ganha heartbeat.
- Modify `auto_channel/visual_planner.py` — `plan_visuals` em lotes paralelos + injeta `skill-plano-visual`.
- Modify `auto_channel/run.py` — nova ordem (narração → blocos → plano).

---

## Task 1: visual_blocks — segmentar o SRT em blocos de ~8s

**Files:**
- Create: `auto_channel/visual_blocks.py`
- Test: `auto_channel/tests/test_visual_blocks.py`

- [ ] **Step 1: Escrever o teste que falha**

```python
# auto_channel/tests/test_visual_blocks.py
from auto_channel.visual_blocks import build_blocks, blocks_to_beats


def _words(n, ms_per_word=400):
    # n palavras, cada uma de ms_per_word, contíguas
    out = []
    t = 0
    for i in range(n):
        out.append({"start_ms": t, "end_ms": t + ms_per_word, "word": f"w{i}"})
        t += ms_per_word
    return out


def test_blocos_proximos_de_8s():
    # 40 palavras * 400ms = 16s -> ~2 blocos de ~8s
    blocks = build_blocks(_words(40), block_seconds=8.0, min_seconds=4.0)
    assert len(blocks) == 2
    for b in blocks:
        dur = (b["end_ms"] - b["start_ms"]) / 1000.0
        assert 4.0 <= dur <= 12.0
    # cobertura contígua e total
    assert blocks[0]["start_ms"] == 0
    assert blocks[-1]["end_ms"] == 40 * 400
    assert blocks[0]["text"].startswith("w0")


def test_bloco_curto_final_funde():
    # 22 palavras * 400ms = 8.8s -> 1 bloco (o resto de 0.8s não vira bloco solto)
    blocks = build_blocks(_words(22), block_seconds=8.0, min_seconds=4.0)
    assert len(blocks) == 1


def test_blocks_to_beats():
    blocks = build_blocks(_words(40), block_seconds=8.0, min_seconds=4.0)
    beats = blocks_to_beats(blocks)
    assert [b.order for b in beats] == [1, 2]
    assert beats[0].start_ms == 0 and beats[0].end_ms is not None
    assert beats[0].kind == "stock"  # default; o planejador reatribui depois
    assert beats[0].text.startswith("w0")
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `python -m pytest auto_channel/tests/test_visual_blocks.py -v`
Expected: FAIL — `ModuleNotFoundError: auto_channel.visual_blocks`.

- [ ] **Step 3: Implementar `visual_blocks.py`**

```python
# auto_channel/visual_blocks.py
"""Segmentação SRT-driven: agrupa o stream de PALAVRAS (com timing real do SRT do
Dark Planner) em BLOCOS de ~8s — a unidade visual do pipeline. Cada bloco vira 1
cena gerada (~1 clipe Veo de 8s), colada no seu tempo exato. Fim da estimativa."""
from __future__ import annotations

from typing import Any

try:
    from .schemas import Beat
except ImportError:
    from auto_channel.schemas import Beat


def build_blocks(words: list[dict[str, Any]], *, block_seconds: float = 8.0,
                 min_seconds: float = 4.0) -> list[dict[str, Any]]:
    """Agrupa palavras consecutivas em blocos de ~block_seconds. Retorna
    [{start_ms, end_ms, text}]. Funde um bloco final curto (< min_seconds) no anterior."""
    if not words:
        return []
    blocks: list[dict[str, Any]] = []
    cur: list[dict[str, Any]] = []
    for w in words:
        if not cur:
            cur = [w]
            continue
        dur = (w["end_ms"] - cur[0]["start_ms"]) / 1000.0
        if dur > block_seconds:
            blocks.append(cur)
            cur = [w]
        else:
            cur.append(w)
    if cur:
        blocks.append(cur)
    # funde bloco final curto
    if len(blocks) >= 2:
        last = blocks[-1]
        if (last[-1]["end_ms"] - last[0]["start_ms"]) / 1000.0 < min_seconds:
            blocks[-2].extend(blocks.pop())
    return [
        {
            "start_ms": grp[0]["start_ms"],
            "end_ms": grp[-1]["end_ms"],
            "text": " ".join(str(w["word"]).strip() for w in grp if str(w["word"]).strip()),
        }
        for grp in blocks
    ]


def blocks_to_beats(blocks: list[dict[str, Any]]) -> list[Beat]:
    """Converte blocos em Beats (kind 'stock' por padrão; o planejador reatribui)."""
    beats: list[Beat] = []
    for i, b in enumerate(blocks, 1):
        beats.append(Beat(
            order=i, beat_type="development", text=b["text"], broll_queries=[],
            kind="stock", start_ms=int(b["start_ms"]), end_ms=int(b["end_ms"]),
        ))
    return beats
```

- [ ] **Step 4: Rodar e ver passar**

Run: `python -m pytest auto_channel/tests/test_visual_blocks.py -v`
Expected: PASS (3 passed).

- [ ] **Step 5: Commit (opcional)**

```bash
git add auto_channel/visual_blocks.py auto_channel/tests/test_visual_blocks.py
git commit -m "feat(auto_channel): visual_blocks segmenta SRT em blocos de 8s"
```

---

## Task 2: skill-roteiro.md + skill-plano-visual.md + injeção

**Files:**
- Create: `auto_channel/skills/skill-roteiro.md`
- Create: `auto_channel/skills/skill-plano-visual.md`
- Modify: `auto_channel/claude_cli.py` (build_script_prompt injeta skill-roteiro)
- Test: `auto_channel/tests/test_visual_planner_skill.py` (adiciona asserts)

- [ ] **Step 1: Criar `auto_channel/skills/skill-roteiro.md`**

````markdown
---
name: skill-roteiro
description: Como escrever a NARRAÇÃO (passada 1). Só texto falado + estrutura + gatilhos de gráfico. NADA de visual.
---
# Roteiro (só narração)
- Escreva A NARRAÇÃO FALADA, fluida e conectada, no tom do canal (ver DNA).
- NÃO decida visual aqui (cena/imagem/gráfico vem depois, do SRT). Foque no texto.
- Marque gatilhos de gráfico: quando a fala citar um NÚMERO/COMPARAÇÃO/PASSO/termo importante,
  garanta que a frase exista LITERALMENTE no texto (o gráfico vai ancorar nela no SRT).
- Arco (ver DNA do canal): cold_open → hook → soft_cta → premise → development(vários) → climax → outro.
- Cada "text" de beat = um trecho corrido de narração, sem marcações de cena.
````

- [ ] **Step 2: Criar `auto_channel/skills/skill-plano-visual.md`**

````markdown
---
name: skill-plano-visual
description: Como mapear cada BLOCO de ~8s do SRT em uma cena (gerada) ou um gráfico (dado), com consistência.
---
# Plano visual (por bloco de ~8s)
Você recebe os BLOCOS (cada um = ~8s de narração já falada, com o texto daquele trecho).
Para CADA bloco, decida o `kind` e escreva o prompt da cena:

## Decisão de kind
- `flow`  = cena GERADA com MOVIMENTO (imagem→Veo). Fonte principal do corpo.
- `still` = imagem GERADA sem movimento (raro; prefira gráfico p/ dado).
- `stock` = footage real de banco. Só quando a autenticidade do real importa.
- `graphic` = quando o bloco fala um NÚMERO / COMPARAÇÃO / PASSOS / termo-conceito → vira GRÁFICO
  Remotion (não imagem). Marque `graphic` e descreva os dados (ver formato de overlay).

## Entidades (consistência)
- Extraia os SUJEITOS/LOCAÇÕES recorrentes (2+ blocos) → biblioteca de entidades com descrição
  canônica fixa (Visual Anchors). Use as MESMAS palavras-chave em todo bloco que usa a entidade.

## Prompt da cena
- Siga a `skill-prompt-imagem` (anatomia, specs técnicas, negative, "no text...").
- O `image_prompt` deve mostrar EXATAMENTE o que o texto DAQUELE bloco fala (sincronia).

## Regra
- Cubra TODOS os blocos (mesma numeração 1..N). Vasta maioria gerada; stock pontual.
````

- [ ] **Step 3: Escrever o teste que falha (injeção do skill-roteiro)**

Adicione a `auto_channel/tests/test_visual_planner_skill.py`:

```python
def test_build_script_prompt_injeta_skill_roteiro():
    from auto_channel.claude_cli import build_script_prompt
    cfg = {"channel": "X", "niche": "n", "sub_niche": "s", "format": "16:9",
           "target_duration_seconds": 120, "wpm_target": 170,
           "script_template": {"beats_outline": []}, "titles": {}}
    p = build_script_prompt(tema="t", config=cfg)
    assert "só narração" in p.lower() or "narração falada" in p.lower()
```

- [ ] **Step 4: Rodar e ver falhar**

Run: `python -m pytest auto_channel/tests/test_visual_planner_skill.py::test_build_script_prompt_injeta_skill_roteiro -v`
Expected: FAIL.

- [ ] **Step 5: Injetar skill-roteiro em `build_script_prompt`**

Em `auto_channel/claude_cli.py`, importe o loader no topo:

```python
try:
    from .skill_loader import load_skill, SkillNotFound
except ImportError:
    from auto_channel.skill_loader import load_skill, SkillNotFound
```

Dentro de `build_script_prompt`, carregue e injete (com fallback):

```python
    try:
        metodologia = load_skill("skill-roteiro")
    except SkillNotFound:
        metodologia = ""
```

E inclua `metodologia` no corpo do prompt (seção "METODOLOGIA DO ROTEIRO:\n{metodologia}").

- [ ] **Step 6: Rodar e ver passar + suíte toda**

Run: `python -m pytest auto_channel/tests -v`
Expected: PASS.

- [ ] **Step 7: Commit (opcional)**

```bash
git add auto_channel/skills/skill-roteiro.md auto_channel/skills/skill-plano-visual.md auto_channel/claude_cli.py auto_channel/tests/
git commit -m "feat(auto_channel): skills roteiro/plano-visual + injeção"
```

---

## Task 3: plan_visuals em LOTES paralelos + injeta skill-plano-visual

**Files:**
- Modify: `auto_channel/visual_planner.py`
- Test: `auto_channel/tests/test_plan_chunking.py`

- [ ] **Step 1: Escrever o teste que falha (lógica de lotes)**

```python
# auto_channel/tests/test_plan_chunking.py
from auto_channel.visual_planner import chunk_beats


def test_chunk_beats_divide_em_lotes():
    orders = list(range(1, 23))  # 22 beats
    lotes = chunk_beats(orders, batch=10)
    assert [len(x) for x in lotes] == [10, 10, 2]
    # cobertura total e sem perda
    flat = [o for lote in lotes for o in lote]
    assert flat == orders
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `python -m pytest auto_channel/tests/test_plan_chunking.py -v`
Expected: FAIL — `chunk_beats` não existe.

- [ ] **Step 3: Implementar `chunk_beats` + paralelizar `plan_visuals`**

Em `auto_channel/visual_planner.py` adicione:

```python
def chunk_beats(orders: list[int], *, batch: int = 10) -> list[list[int]]:
    """Divide a lista de orders em lotes de tamanho `batch` (mantém a ordem)."""
    return [orders[i:i + batch] for i in range(0, len(orders), batch)]
```

E refatore `plan_visuals`: (a) injeta `skill-plano-visual` + `skill-prompt-imagem` no prompt; (b)
faz a 1ª chamada para extrair APENAS a biblioteca de entidades (output pequeno); (c) dispara os
lotes em PARALELO (ThreadPoolExecutor), cada um recebendo a biblioteca de entidades + os textos
dos beats do lote, e devolvendo os prompts daquele lote; (d) junta os resultados e aplica via
`apply_visual_plan`. Cada lote é um subprocesso `claude` (assinatura do usuário) via `run_claude_json`.

```python
from concurrent.futures import ThreadPoolExecutor

# esqueleto:
def plan_visuals(spec, config, *, claude_cmd="claude", claude_model=None,
                 timeout_s=600, cwd=None, attempts=3, batch=10, max_parallel=3):
    # 1) entidades (1 chamada pequena)
    entities = _extract_entities(spec, config, claude_cmd, claude_model, timeout_s, cwd, attempts)
    # 2) lotes em paralelo
    orders = [b.order for b in spec.beats]
    lotes = chunk_beats(orders, batch=batch)
    results = {}
    def _do(lote):
        return _plan_batch(spec, config, entities, lote, claude_cmd, claude_model, timeout_s, cwd, attempts)
    with ThreadPoolExecutor(max_workers=max_parallel) as ex:
        for part in ex.map(_do, lotes):
            results.update(part)  # {order: {kind, image_prompt, ...}}
    plan = {"entities": entities, "beats": [results[o] | {"order": o} for o in orders if o in results]}
    return apply_visual_plan(spec, plan)
```

(`_extract_entities` e `_plan_batch` chamam `run_claude_json` com prompts derivados de
`build_visual_plan_prompt`, agora quebrado em "prompt de entidades" e "prompt de lote". Mantenha a
validação por lote: cada beat do lote tem kind + campos do kind.)

- [ ] **Step 4: Rodar e ver passar**

Run: `python -m pytest auto_channel/tests/test_plan_chunking.py -v`
Expected: PASS.

- [ ] **Step 5: Commit (opcional)**

```bash
git add auto_channel/visual_planner.py auto_channel/tests/test_plan_chunking.py
git commit -m "feat(auto_channel): plano visual em lotes paralelos + skills"
```

---

## Task 4: Heartbeat no runner do Claude CLI

**Files:**
- Modify: `auto_channel/claude_cli.py` (`run_claude_json` / `_run_claude_once`)

- [ ] **Step 1: Implementar heartbeat**

Em `_run_claude_once`, em vez de `proc.communicate(input=prompt, timeout=timeout_s)` puro, leia o
stdout numa thread e imprima um heartbeat a cada ~15s ("  [claude] gerando... {N}s, {tokens?}")
enquanto não termina. Mantém o kill-limpo no timeout. Objetivo: NÃO parecer travado.

```python
# dentro de _run_claude_once, após Popen:
import threading, time
done = threading.Event()
def _beat():
    s = 0
    while not done.wait(15):
        s += 15
        print(f"  [{'claude'}] gerando... {s}s", flush=True)
threading.Thread(target=_beat, daemon=True).start()
try:
    out, err = proc.communicate(input=prompt, timeout=timeout_s)
    return proc.returncode, out, err
finally:
    done.set()
```

- [ ] **Step 2: Validar (sem rede)**

Run: `python -c "import ast; ast.parse(open('auto_channel/claude_cli.py',encoding='utf-8').read()); print('OK')"`
Expected: `OK`.

- [ ] **Step 3: Commit (opcional)**

```bash
git add auto_channel/claude_cli.py
git commit -m "feat(auto_channel): heartbeat de progresso no claude CLI"
```

---

## Task 5: Reordenar o pipeline no run.py (narração → blocos → plano)

**Files:**
- Modify: `auto_channel/run.py`

- [ ] **Step 1: Reordenar os estágios**

Nova ordem em `main()`:
1. `[1]` roteiro (`generate_video_spec`) — narração + estrutura + overlays (sem visual). (já é assim)
2. `[2]` narração (`synthesize`) — agora roda ANTES do plano. Salva spec.
3. `[2b]` blocos visuais: ler o SRT, montar o stream de palavras e segmentar:
   ```python
   from auto_channel.voice import parse_srt_words
   from auto_channel.visual_blocks import build_blocks, blocks_to_beats
   srt_text = (run_dir / spec.srt_file).read_text(encoding="utf-8")
   words = parse_srt_words(srt_text)
   blocks = build_blocks(words, block_seconds=8.0, min_seconds=4.0)
   spec.beats = blocks_to_beats(blocks)        # substitui os beats do roteiro pelos blocos do SRT
   save_spec(spec, run_dir / "spec.json")
   print(f"[2b] {len(spec.beats)} blocos visuais de ~8s a partir do SRT")
   ```
4. `[2c]` plano visual (`plan_visuals`) — agora SOBRE os blocos. (era o [1b])
5. `[3]` B-roll, `[4]` geração, `[4b]` overlays, `[5]` montagem — inalterados (cada beat-bloco já tem start/end reais).

Remover a chamada antiga de `plan_visuals` em [1b] e o `assign_beat_timings` deixa de ser
necessário p/ os blocos (eles já vêm com timing do SRT). `--from-spec` continua pulando o que já existe.

- [ ] **Step 2: Validar import/sintaxe**

Run: `python -c "import ast; ast.parse(open('auto_channel/run.py',encoding='utf-8').read()); print('OK')"`
Expected: `OK`.

- [ ] **Step 3: Commit (opcional)**

```bash
git add auto_channel/run.py
git commit -m "feat(auto_channel): pipeline SRT-driven (narração->blocos->plano)"
```

---

## Task 6: Validação end-to-end (1 vídeo de teste)

- [ ] **Step 1:** Rodar `run.py` com um tema (chaves inline + DP Desktop no ar). Conferir: `[2b] N blocos`, plano em lotes, geração 1 clipe/bloco, montagem.
- [ ] **Step 2:** Extrair frames em vários timestamps e conferir que **a cena bate com a fala** daquele instante (ler o SRT no mesmo tempo).
- [ ] **Step 3:** Conferir que NÃO há clipe fora de contexto nem loop.

---

## Self-Review (cobertura vs spec)
- §4 Pipeline SRT-driven (ordem nova): **Task 1** (blocos) + **Task 5** (reorder).
- §5.2 plano chunked paralelo + entidades compartilhadas: **Task 3**.
- §5.1 skill-roteiro/skill-plano-visual: **Task 2**.
- §5.5 roteiro robusto (menor + lotes + heartbeat): **Task 2** (roteiro só narração já existe) + **Task 3** (lotes) + **Task 4** (heartbeat).
- Tipos consistentes: `build_blocks`/`blocks_to_beats`/`chunk_beats`/`load_skill`/`SkillNotFound` usados igual.
- Gráficos (kind=graphic + animação) → Plano 3.
