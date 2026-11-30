# Plano 3 — Gráficos Remotion: Sincronia + Animação + Estilo (Implementation Plan)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Os gráficos aparecem e ANIMAM (colunas subindo) exatamente no tempo em que o dado é falado, ancorados no SRT, com visual premium.

**Architecture:** (1) Corrige `find_phrase_ms` (normalização sem acento) para o overlay ancorar no tempo certo. (2) Calcula a duração da FALA do dado e passa como prop (`riseInSeconds`) para a composição animar a subida das colunas nesse tempo. (3) Redesenha as composições de gráfico no Remotion (barras animadas premium). Usa skills `chart-visualization`, `video-motion-graphics`, `remotion-best-practices`.

**Tech Stack:** Python (overlays.py), TypeScript/React (Remotion), pytest.

---

## Pré-requisito
Planos 1 e 2 concluídos (kind `graphic` já sai do plano por bloco). Git: commits opcionais.

## File Structure
- Modify `auto_channel/overlays.py` — `_norm` (sem acento) + `find_phrase_ms` (robustez) + cálculo de `rise_ms`.
- Modify `auto_channel/remotion/src/compositions/*Overlay.tsx` — barras animadas premium, subida amarrada a `riseInSeconds`.
- Modify `auto_channel/remotion_runner.py` — passa `riseInSeconds` nas props (se necessário).
- Create `auto_channel/tests/test_find_phrase.py`.

---

## Task 1: Corrigir a ÂNCORA (find_phrase_ms sem acento) — o bug do overlay no tempo errado

**Files:**
- Modify: `auto_channel/overlays.py` (`_norm`, `find_phrase_ms`)
- Test: `auto_channel/tests/test_find_phrase.py`

- [ ] **Step 1: Escrever o teste que falha (reproduz o bug do LowerThird)**

```python
# auto_channel/tests/test_find_phrase.py
from auto_channel.overlays import find_phrase_ms


def _w(word, start_ms):
    return {"start_ms": start_ms, "end_ms": start_ms + 300, "word": word}


def test_ancora_no_lugar_certo_com_acento_divergente():
    # SRT fala "elevavel" SEM acento (TTS); o trigger tem acento "elevável".
    # "o" aparece de novo lá no fim (152s) -> NÃO pode ancorar lá.
    words = [
        _w("o", 1000), _w("eixo", 1400), _w("elevavel", 1800),   # ~1.8s (o certo)
        _w("e", 5000), _w("muito", 5400),
        _w("o", 152000), _w("freio", 152400),                    # "o" solto lá no fim
    ]
    ms = find_phrase_ms(words, "o eixo elevável", after_ms=0)
    assert ms is not None
    assert abs(ms - 1000) < 50, f"ancorou errado em {ms}ms (esperado ~1000ms)"


def test_distinctive_word_quando_nao_contiguo():
    words = [_w("entao", 1000), _w("a", 1400), _w("suspensao", 1800), _w("pneumatica", 2200)]
    ms = find_phrase_ms(words, "suspensão pneumática", after_ms=0)
    assert ms is not None and abs(ms - 1800) < 50
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `python -m pytest auto_channel/tests/test_find_phrase.py -v`
Expected: FAIL — ancora em 152000ms (o `_norm` mantém acento, então "elevável"≠"elevavel", o contíguo falha e o fallback "any word" pega o "o" em 152s).

- [ ] **Step 3: Corrigir `_norm` (tirar acento) em `overlays.py`**

Substituir a `_norm` atual por uma que normaliza acento para ASCII:

```python
import unicodedata

def _norm(w: str) -> str:
    w = unicodedata.normalize("NFKD", (w or "").lower())
    w = w.encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^0-9a-z]+", "", w)
```

E em `find_phrase_ms`, endurecer o fallback final: se não houver match contíguo nem por palavra
distintiva, escolher a posição que casa o MAIOR número de palavras do trigger (e só então, em
último caso, a 1ª palavra) — nunca uma palavra comum solta. (Garanta `after_ms` respeitado.)

- [ ] **Step 4: Rodar e ver passar**

Run: `python -m pytest auto_channel/tests/test_find_phrase.py -v`
Expected: PASS (2 passed).

- [ ] **Step 5: Rodar a suíte toda**

Run: `python -m pytest auto_channel/tests -v`
Expected: PASS.

- [ ] **Step 6: Commit (opcional)**

```bash
git add auto_channel/overlays.py auto_channel/tests/test_find_phrase.py
git commit -m "fix(auto_channel): ancora de overlay robusta a acento (bug do tempo errado)"
```

---

## Task 2: Animação amarrada ao tempo da fala (riseInSeconds)

**Files:**
- Modify: `auto_channel/overlays.py` (no sync, calcular `rise_ms` e pôr em `props`)
- Test: `auto_channel/tests/test_find_phrase.py` (adiciona um teste de rise)

- [ ] **Step 1: Escrever o teste que falha**

```python
def test_rise_ms_cobre_a_fala_do_dado():
    from auto_channel.overlays import compute_rise_ms
    words = [
        {"start_ms": 1000, "end_ms": 1300, "word": "sao"},
        {"start_ms": 1300, "end_ms": 1700, "word": "cinquenta"},
        {"start_ms": 1700, "end_ms": 2100, "word": "e"},
        {"start_ms": 2100, "end_ms": 2600, "word": "sete"},
        {"start_ms": 2600, "end_ms": 3200, "word": "toneladas"},
    ]
    # gatilho "cinquenta e sete toneladas" começa em 1300 e termina em 3200 -> rise ~1900ms
    rise = compute_rise_ms(words, "cinquenta e sete toneladas", start_ms=1300)
    assert 1500 <= rise <= 2400
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `python -m pytest auto_channel/tests/test_find_phrase.py::test_rise_ms_cobre_a_fala_do_dado -v`
Expected: FAIL — `compute_rise_ms` não existe.

- [ ] **Step 3: Implementar `compute_rise_ms` + injetar nas props**

Em `overlays.py`:

```python
def compute_rise_ms(words, phrase, start_ms, *, default_ms=1500, max_ms=3500):
    """Quanto tempo (ms) a FALA do dado dura, a partir de start_ms — p/ as colunas subirem
    nesse tempo. Casa as palavras do trigger no stream e mede do início ao fim delas."""
    toks = [_norm(t) for t in phrase.split() if _norm(t)]
    if not toks:
        return default_ms
    norm = [(_norm(w["word"]), w) for w in words if _norm(w["word"])]
    # acha a janela contígua que casa toks começando em ~start_ms
    for i in range(len(norm)):
        if norm[i][1]["start_ms"] < start_ms - 50:
            continue
        if [norm[i + k][0] for k in range(len(toks)) if i + k < len(norm)] == toks:
            end = norm[i + len(toks) - 1][1]["end_ms"]
            return max(default_ms, min(max_ms, end - start_ms))
    return default_ms
```

E no `sync_overlays`/`resolve_overlays`, após achar `start_ms`, calcule `rise = compute_rise_ms(...)`
e adicione em `ov.props["riseInSeconds"] = round(rise/1000.0, 2)` antes de renderizar.

- [ ] **Step 4: Rodar e ver passar**

Run: `python -m pytest auto_channel/tests/test_find_phrase.py -v`
Expected: PASS.

- [ ] **Step 5: Commit (opcional)**

```bash
git add auto_channel/overlays.py auto_channel/tests/test_find_phrase.py
git commit -m "feat(auto_channel): riseInSeconds amarra a animação ao tempo da fala"
```

---

## Task 3: Redesign premium das composições de gráfico (Remotion)

**Files:**
- Modify: `auto_channel/remotion/src/compositions/CompareOverlay.tsx`, `StatOverlay.tsx`, `ProcessOverlay.tsx`

> Não é unit-testável (visual). Critério de aceite = render + inspeção de frame. Consulte as skills
> `chart-visualization` (boas práticas de barras/eixos), `video-motion-graphics` (timing de animação)
> e `remotion-best-practices` (Easing, spring, performance) ANTES de codar.

- [ ] **Step 1: Ler as skills de referência**

Invocar (Skill tool): `remotion-best-practices`, `video-motion-graphics`, `chart-visualization`.
Anotar: usar `spring()`/`Easing.bezier` p/ a subida; barras com cantos arredondados, gradiente sutil,
valor "contando" junto com a barra; legibilidade alta.

- [ ] **Step 2: Amarrar a subida das barras a `riseInSeconds`**

Nas 3 composições, ler `props.riseInSeconds` (fallback 1.5) e fazer a barra/contador subir de 0→valor
ao longo de `riseInSeconds * fps` frames (com `Easing.out`), depois segurar. Ex. (CompareOverlay):

```tsx
const rise = (props.riseInSeconds ?? 1.5) * fps;
const p = interpolate(frame, [0, rise], [0, 1], { extrapolateRight: 'clamp', easing: Easing.out(Easing.cubic) });
const barWidth = maxWidth * (value / maxValue) * p;
const shownValue = Math.round(value * p);
```

- [ ] **Step 3: Redesign visual (premium)**

Aplicar: tipografia Sora/Inter (já no projeto), barras com gradiente + sombra suave + cantos
arredondados, número grande contando, kicker em caixa-alta, paleta do tema (accent/accent2),
entrada com `spring`. Manter fundo TRANSPARENTE (overlay) e a posição que não cobre legenda.

- [ ] **Step 4: Render-check (sem gastar geração de cena)**

Renderizar uma composição isolada e extrair frames em ~30%, ~70% e 100% do rise:
```bash
python -c "from auto_channel.remotion_runner import render_overlay; from pathlib import Path; render_overlay('CompareOverlay', {'title':'Diesel por marcha','unit':'%','items':[{'label':'Ideal','value':100},{'label':'Errada','value':140}],'riseInSeconds':1.8,'durationInSeconds':4}, Path('runs/_g/cmp.mov'))"
```
Extrair frames com ffmpeg em 3 tempos e CONFERIR: as barras estão subindo (parcial no meio, cheia no fim) e o visual está premium/legível.

- [ ] **Step 5: Commit (opcional)**

```bash
git add auto_channel/remotion/src/compositions/
git commit -m "feat(remotion): graficos premium com subida amarrada ao tempo da fala"
```

---

## Task 4: Validação end-to-end dos gráficos

- [ ] **Step 1:** Gerar/usar um vídeo de teste com beats `graphic`. Conferir nos frames: o gráfico aparece NO tempo em que o dado é falado (não antes/depois), e as colunas SOBEM enquanto o número é dito.
- [ ] **Step 2:** Conferir que o bug do tempo errado sumiu (todos os overlays no lugar certo).
- [ ] **Step 3:** Conferir legibilidade/estilo premium nos frames.

---

## Self-Review (cobertura vs spec)
- §5.4 sincronia (ancorar no SRT + corrigir bug): **Task 1**.
- §5.4 animação no tempo da fala: **Task 2** + **Task 3 Step 2**.
- §5.4 estilo premium: **Task 3**.
- Tipos consistentes: `_norm`, `find_phrase_ms`, `compute_rise_ms`, prop `riseInSeconds` usados igual no Python e no TSX.
- Dependência: kind `graphic` vem do Plano 2 (skill-plano-visual decide dado→gráfico).
