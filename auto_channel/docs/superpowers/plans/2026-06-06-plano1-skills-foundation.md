# Plano 1 — Fundação de Skills + Qualidade de Imagem (Implementation Plan)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Extrair a metodologia de prompt de imagem para um arquivo de skill editável e injetá-lo no gerador de prompts, deixando as imagens nítidas/profissionais e universais (máquina, pessoa, produto, lugar).

**Architecture:** Refator incremental do `auto_channel` existente. Cria um `skill_loader` que lê arquivos markdown de `auto_channel/skills/`; o `visual_planner` passa a injetar o conteúdo da `skill-prompt-imagem.md` no prompt do plano visual (em vez de regras hardcoded). Headless preservado — o `run.py` continua rodando sozinho.

**Tech Stack:** Python 3.10, pytest. Sem dependências novas.

---

## Roadmap (3 planos)
- **Plano 1 (este):** skill_loader + `skill-prompt-imagem.md` (qualidade de imagem). Base.
- **Plano 2:** pipeline SRT-driven (narração→SRT→plano por bloco), `skill-roteiro.md` + `skill-plano-visual.md`, lotes paralelos, heartbeat.
- **Plano 3:** gráficos Remotion (ancorar no SRT + animação no tempo da fala + redesign).

## Notas de ambiente
- **Git:** `auto_channel` NÃO é repo git hoje. Os passos de `commit` são **opcionais** — rode `git init` em `D:\Nova pasta (2)\Nova pasta (2)\auto_channel` se quiser versionar; senão, pule os commits.
- **pytest:** se não estiver instalado, `python -m pip install pytest`. Rodar testes a partir de `D:\Nova pasta (2)\Nova pasta (2)` (a raiz que contém o pacote `auto_channel`).
- **Fontes da metodologia** (já lidas/instaladas): `prompt.txt` (raiz do projeto do usuário), skill `nano-banana-prompt` (instalada em `~\.agents\skills\nano-banana-prompt`), skill `prosperity-reel-prompts`.

---

## File Structure
- Create `auto_channel/skill_loader.py` — carrega/cacheia arquivos `.md` de `auto_channel/skills/`. Responsabilidade única: I/O + cache de skills.
- Create `auto_channel/skills/skill-prompt-imagem.md` — metodologia UNIVERSAL de prompt de imagem (Nano Banana) + vídeo (Veo i2v).
- Create `auto_channel/tests/__init__.py` (vazio).
- Create `auto_channel/tests/test_skill_loader.py` — testes do loader.
- Create `auto_channel/tests/test_visual_planner_skill.py` — testa a injeção da skill no prompt.
- Modify `auto_channel/visual_planner.py` — `build_visual_plan_prompt` injeta a `skill-prompt-imagem`.

---

## Task 1: skill_loader (carregar skills de metodologia)

**Files:**
- Create: `auto_channel/skill_loader.py`
- Create: `auto_channel/tests/__init__.py`
- Test: `auto_channel/tests/test_skill_loader.py`

- [ ] **Step 1: Escrever o teste que falha**

```python
# auto_channel/tests/test_skill_loader.py
import pytest
from auto_channel import skill_loader


def test_load_skill_returns_content(tmp_path, monkeypatch):
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    (skills_dir / "demo.md").write_text("# Demo\nregra X", encoding="utf-8")
    monkeypatch.setattr(skill_loader, "SKILLS_DIR", skills_dir)
    skill_loader.clear_cache()
    assert "regra X" in skill_loader.load_skill("demo")


def test_load_skill_strips_frontmatter(tmp_path, monkeypatch):
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    (skills_dir / "fm.md").write_text(
        "---\nname: fm\ndescription: y\n---\nCORPO AQUI", encoding="utf-8")
    monkeypatch.setattr(skill_loader, "SKILLS_DIR", skills_dir)
    skill_loader.clear_cache()
    out = skill_loader.load_skill("fm")
    assert out.strip() == "CORPO AQUI"
    assert "description:" not in out


def test_load_skill_missing_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(skill_loader, "SKILLS_DIR", tmp_path)
    skill_loader.clear_cache()
    with pytest.raises(skill_loader.SkillNotFound):
        skill_loader.load_skill("naoexiste")
```

- [ ] **Step 2: Rodar o teste e ver falhar**

Run: `python -m pytest auto_channel/tests/test_skill_loader.py -v`
Expected: FAIL — `ModuleNotFoundError: auto_channel.skill_loader` (ainda não existe).

- [ ] **Step 3: Implementar o módulo mínimo**

```python
# auto_channel/skill_loader.py
"""Carrega arquivos de metodologia (skills) markdown de auto_channel/skills/ e
injeta no prompt do Claude CLI. Mantém o pipeline headless: editar a metodologia
= editar o .md, sem mexer em código."""
from __future__ import annotations

import re
from pathlib import Path

SKILLS_DIR = Path(__file__).resolve().parent / "skills"
_CACHE: dict[str, str] = {}

_FRONTMATTER = re.compile(r"^---\s*\n.*?\n---\s*\n", re.DOTALL)


class SkillNotFound(FileNotFoundError):
    """Skill de metodologia não encontrada em SKILLS_DIR."""


def clear_cache() -> None:
    _CACHE.clear()


def load_skill(name: str) -> str:
    """Retorna o corpo (sem frontmatter) do arquivo SKILLS_DIR/<name>.md."""
    if name in _CACHE:
        return _CACHE[name]
    path = SKILLS_DIR / f"{name}.md"
    if not path.exists():
        raise SkillNotFound(f"skill de metodologia não encontrada: {path}")
    text = path.read_text(encoding="utf-8")
    text = _FRONTMATTER.sub("", text, count=1).strip()
    _CACHE[name] = text
    return text
```

- [ ] **Step 4: Rodar o teste e ver passar**

Run: `python -m pytest auto_channel/tests/test_skill_loader.py -v`
Expected: PASS (3 passed).

- [ ] **Step 5: Commit (opcional — só se git init feito)**

```bash
git add auto_channel/skill_loader.py auto_channel/tests/
git commit -m "feat(auto_channel): skill_loader p/ metodologia em markdown"
```

---

## Task 2: skill-prompt-imagem.md (metodologia universal de prompt)

**Files:**
- Create: `auto_channel/skills/skill-prompt-imagem.md`
- Test: `auto_channel/tests/test_skill_loader.py` (adiciona um teste de marcador)

- [ ] **Step 1: Escrever o teste que falha**

Adicione ao final de `auto_channel/tests/test_skill_loader.py`:

```python
def test_skill_prompt_imagem_existe_e_tem_secoes():
    from auto_channel import skill_loader as sl
    sl.clear_cache()
    # usa o SKILLS_DIR real do pacote (não o tmp)
    import importlib
    importlib.reload(sl)
    body = sl.load_skill("skill-prompt-imagem")
    for marca in ("SHOT", "ILUMINAÇÃO", "Visual Anchors", "video_prompt", "no text"):
        assert marca in body, f"faltou seção/marcador: {marca}"
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `python -m pytest auto_channel/tests/test_skill_loader.py::test_skill_prompt_imagem_existe_e_tem_secoes -v`
Expected: FAIL — `SkillNotFound` (arquivo ainda não existe).

- [ ] **Step 3: Criar o arquivo de skill com o conteúdo abaixo**

Crie `auto_channel/skills/skill-prompt-imagem.md` com EXATAMENTE este conteúdo (metodologia universal — fusão de `prompt.txt` + `nano-banana-prompt` + `prosperity-reel`):

````markdown
---
name: skill-prompt-imagem
description: Metodologia universal p/ escrever prompts de IMAGEM (Nano Banana) e VÍDEO (Veo i2v) de cada cena do roteiro. Universal — máquina, pessoa/rosto, produto, lugar, abstrato.
---

# Como escrever os prompts de cada cena

Você recebe: (a) o trecho da narração daquele bloco, (b) a BIBLIOTECA DE ENTIDADES
(descrições canônicas fixas dos sujeitos/locações recorrentes), (c) o estilo do canal.
Escreva, para cada bloco, um `image_prompt` (e, se for vídeo, um `video_prompt`).

## Princípios (Nano Banana)
1. Especificidade > brevidade. Linguagem TÉCNICA de fotografia.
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
+ [mood] + [ESTILO DO CANAL idêntico em todas as cenas]
+ [qualidade: "sharp focus, high detail, 8k, clean composition"]
TERMINE SEMPRE com: ", no text, no labels, no captions, no watermark, no UI".
NEGATIVE (anexe): "avoid: cluttered composition, blurry, muddy, distorted, extra limbs, fisheye, oversaturated".

## video_prompt (só p/ cena com movimento, ~1-2 linhas):
[CÂMERA: slow push-in | orbit | pan | tilt | dolly] + [AÇÃO: o que se move] + [ritmo: slow/gradual].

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

## Checklist antes de entregar cada prompt
- [ ] 1 sujeito claro, composição limpa? 
- [ ] specs de câmera/luz presentes (nitidez)?
- [ ] entidade recorrente com as MESMAS palavras-chave?
- [ ] termina com "no text..."? negative anexado?
- [ ] ~55-75 palavras?
````

- [ ] **Step 4: Rodar e ver passar**

Run: `python -m pytest auto_channel/tests/test_skill_loader.py -v`
Expected: PASS (todos).

- [ ] **Step 5: Commit (opcional)**

```bash
git add auto_channel/skills/skill-prompt-imagem.md auto_channel/tests/test_skill_loader.py
git commit -m "feat(auto_channel): skill-prompt-imagem universal (qualidade/nitidez)"
```

---

## Task 3: Injetar a skill no build_visual_plan_prompt

**Files:**
- Modify: `auto_channel/visual_planner.py` (função `build_visual_plan_prompt`)
- Test: `auto_channel/tests/test_visual_planner_skill.py`

- [ ] **Step 1: Escrever o teste que falha**

```python
# auto_channel/tests/test_visual_planner_skill.py
import json
from pathlib import Path
from auto_channel.schemas import VideoSpec
from auto_channel.visual_planner import build_visual_plan_prompt


def _spec():
    return VideoSpec.from_dict({
        "title": "Teste de eixos do caminhao",
        "format": "16:9", "niche": "automotivo", "sub_niche": "caminhoes",
        "target_duration_seconds": 120,
        "beats": [{"order": 1, "beat_type": "development", "text": "um texto qualquer do beat"}],
    })


def test_prompt_injeta_skill_prompt_imagem():
    cfg = {"channel": "X", "format": "16:9", "script_template": {}, "broll": {}, "flow": {}}
    prompt = build_visual_plan_prompt(_spec(), cfg)
    # marcadores que SÓ existem na skill-prompt-imagem.md:
    assert "Visual Anchors" in prompt
    assert "no text, no labels" in prompt
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `python -m pytest auto_channel/tests/test_visual_planner_skill.py -v`
Expected: FAIL — o prompt ainda não contém o conteúdo da skill.

- [ ] **Step 3: Modificar `build_visual_plan_prompt` para injetar a skill**

Em `auto_channel/visual_planner.py`, no topo do arquivo adicione o import:

```python
try:
    from .skill_loader import load_skill, SkillNotFound
except ImportError:
    from auto_channel.skill_loader import load_skill, SkillNotFound
```

Dentro de `build_visual_plan_prompt`, logo após calcular `style_anchor`, carregue a skill (com fallback seguro p/ não quebrar o headless se o arquivo sumir):

```python
    try:
        metodologia_imagem = load_skill("skill-prompt-imagem")
    except SkillNotFound:
        metodologia_imagem = ""
```

E injete `metodologia_imagem` no corpo do prompt — substitua o bloco da "ANATOMIA do image_prompt" hardcoded por:

```python
== COMO ESCREVER OS PROMPTS DE CADA CENA (siga ESTA metodologia) ==
{metodologia_imagem}
```

(mantendo o resto do prompt: roteiro, entidades, distribuição, FORMATO DE SAÍDA).

- [ ] **Step 4: Rodar e ver passar**

Run: `python -m pytest auto_channel/tests/test_visual_planner_skill.py -v`
Expected: PASS.

- [ ] **Step 5: Rodar TODA a suíte (nada quebrou)**

Run: `python -m pytest auto_channel/tests -v`
Expected: PASS (skill_loader + visual_planner_skill).

- [ ] **Step 6: Commit (opcional)**

```bash
git add auto_channel/visual_planner.py auto_channel/tests/test_visual_planner_skill.py
git commit -m "feat(auto_channel): visual_planner injeta skill-prompt-imagem"
```

---

## Task 4: Validação de fumaça (dry-run, sem gastar crédito)

**Files:** nenhum (validação manual).

- [ ] **Step 1: Compilar tudo**

Run: `python -c "import ast,glob; [ast.parse(open(f,encoding='utf-8').read()) for f in ['auto_channel/skill_loader.py','auto_channel/visual_planner.py']]; print('OK')"`
Expected: `OK`.

- [ ] **Step 2: Confirmar que o prompt do plano carrega a skill**

Run:
```bash
python -c "import json; from auto_channel.schemas import VideoSpec; from auto_channel.visual_planner import build_visual_plan_prompt; s=VideoSpec.from_dict({'title':'t de teste','format':'16:9','niche':'automotivo','sub_niche':'c','target_duration_seconds':120,'beats':[{'order':1,'beat_type':'development','text':'x'}]}); p=build_visual_plan_prompt(s,{'channel':'X','format':'16:9','script_template':{},'broll':{},'flow':{}}); print('skill injetada:', 'Visual Anchors' in p and 'no text, no labels' in p, '| len', len(p))"
```
Expected: `skill injetada: True | len <número>`.

- [ ] **Step 3 (opcional, gasta serviço): re-planejar um spec existente**

Se quiser ver o efeito real na qualidade dos prompts (sem gerar vídeo), rode o planejador sobre um spec já existente e inspecione os `image_prompt` gerados — devem ter specs de câmera/luz + "no text...". (Usa o claude CLI; não gera imagem/vídeo.)

---

## Self-Review (cobertura vs spec)
- Spec §5.1 (skills de metodologia, headless): **Task 1** (loader) + **Task 2** (skill-prompt-imagem) + **Task 3** (injeção). `skill-roteiro`/`skill-plano-visual` → Plano 2.
- Spec §5.3 (qualidade visual: specs técnicas + negative prompts + Visual Anchors): **Task 2** (conteúdo da skill).
- Universalidade (máquina/pessoa/produto/lugar): **Task 2**, seção "Por TIPO de sujeito".
- Sem placeholders; tipos consistentes (`load_skill`, `SkillNotFound`, `SKILLS_DIR`, `clear_cache` usados igual em todos os passos).
- Fora deste plano (Plano 2/3): reorder SRT-driven, skill-roteiro, skill-plano-visual, lotes paralelos, gráficos.
