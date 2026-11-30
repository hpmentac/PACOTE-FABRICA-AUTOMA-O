# Image Model Fallback Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Blindar o fallback Lite -> 2 -> Pro contra falsos positivos, corridas de primeira sondagem e caminhos de regeneração que ignoram a cadeia.

**Architecture:** Um coordenador privado por run centraliza a seleção do modelo e recebe uma função `attempt(model)` que executa submit, polling e download. A geração inicial e a regeneração de referências compartilham esse coordenador; o beat persiste o modelo vencedor e o banco de assets o usa ao indexar.

**Tech Stack:** Python 3.10, `threading.Condition`, `concurrent.futures`, pytest.

## Global Constraints

- Preservar a ordem `nano_banana_2_lite`, `nano_banana_2`, `nano_banana_pro` configurada no canal.
- Fallback somente em quota/crédito/rate limit explícitos; autenticação, safety, timeout e fila parada continuam falhas reais.
- Não reduzir o paralelismo depois que um modelo obtiver o primeiro sucesso.
- Manter compatibilidade com canais sem `image_model_chain`.
- Textos operacionais em PT-BR e Python 3.10.
- Commits terminam com `Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>`.

---

### Task 1: Classificador estrito de quota

**Files:**
- Modify: `flow_dp_backend.py:48-65`
- Test: `tests/test_flow_model_fallback.py`

**Interfaces:**
- Consumes: `Exception | str` retornado pelo DP.
- Produces: `is_quota_error(exc) -> bool` sem falso positivo por substring de e-mail ou safety.

- [ ] **Step 1: Escrever os testes que falham**

```python
@pytest.mark.parametrize("msg", [
    "Conta creditoia20@gmail.com desconectada",
    "Account creditoia20@gmail.com not logged in",
    "safety limit blocked prompt",
    "invalid model; valid models are nano_banana_2",
])
def test_is_quota_error_nao_confunde_contexto_com_limite(msg):
    assert is_quota_error(msg) is False
```

- [ ] **Step 2: Rodar o teste e confirmar RED**

Run: `python.exe -m pytest auto_channel/tests/test_flow_model_fallback.py -q -p no:cacheprovider`

Expected: os casos com `creditoia20` e `safety limit` falham porque o classificador atual usa substrings genéricas.

- [ ] **Step 3: Implementar a classificação mínima**

```python
_QUOTA_ERROR_PATTERNS = tuple(re.compile(p, re.IGNORECASE) for p in (
    r"\b(?:quota|cota)\b.*\b(?:exceeded|excedid[ao]|esgotad[ao])\b",
    r"\b(?:credit|credits|credito|creditos|crédito|créditos)\b.*\b(?:insufficient|insuficiente|esgotad[ao]|excedid[ao])\b",
    r"\b(?:insufficient|insuficiente|sem)\s+(?:credit|credits|credito|creditos|crédito|créditos)\b",
    r"\bresource[_ ]exhausted\b",
    r"\btoo many requests\b",
    r"\brate[ -]?limit(?:ed|ing)?\b",
    r"\bhttp\s*429\b",
    r"\blimite\s+(?:diario|diário)\b",
    r"\bdaily\s+limit\b",
    r"\bsem\s+gera(?:cao|coes|ção|ções)\b",
))

def is_quota_error(exc) -> bool:
    text = unicodedata.normalize("NFC", str(exc or ""))
    return bool(text) and any(p.search(text) for p in _QUOTA_ERROR_PATTERNS)
```

- [ ] **Step 4: Rodar os testes direcionados e confirmar GREEN**

Run: `python.exe -m pytest auto_channel/tests/test_flow_model_fallback.py -q -p no:cacheprovider`

Expected: todos os testes do classificador passam.

### Task 2: Coordenador single-flight por conta/modelo

**Files:**
- Modify: `flow_runner_dp.py:30-120`
- Test: `tests/test_flow_model_fallback.py`

**Interfaces:**
- Consumes: cadeia de modelos, contas e callback `attempt(model) -> tuple[str, Path]`.
- Produces: `_ImageFallbackCoordinator.generate(account_id, attempt) -> tuple[str, Path, str]`.

- [ ] **Step 1: Escrever o teste concorrente que falha**

```python
def test_fallback_single_flight_sonda_lite_uma_vez(monkeypatch, tmp_path):
    dp = FakeDPSlowQuota(esgotados={"nano_banana_2_lite"}, quota_delay=0.05)
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    beats = [_flow_beat(i, f"cena {i}") for i in range(1, 9)]
    stats = F.resolve_flow(
        _spec(beats), tmp_path,
        {"flow": {"image_model_chain": CHAIN}}, images_only=True,
    )
    assert dp.models_used.count("nano_banana_2_lite") == 1
    assert dp.models_used.count("nano_banana_2") == 8
    assert stats["failed"] == 0
```

- [ ] **Step 2: Confirmar RED**

Expected: implementação atual submete o Lite várias vezes antes de o primeiro worker marcá-lo como esgotado.

- [ ] **Step 3: Implementar o coordenador**

```python
class _ImageFallbackCoordinator:
    def __init__(self, models, accounts, on_fallback=None):
        self.models = tuple(models)
        self._states = {
            acc: {"exhausted": set(), "proven": set(), "probing": set()}
            for acc in accounts
        }
        self._condition = threading.Condition()
        self._on_fallback = on_fallback

    def generate(self, account_id, attempt):
        last_exc = None
        for model in self.models:
            probing = False
            with self._condition:
                state = self._states.setdefault(
                    account_id,
                    {"exhausted": set(), "proven": set(), "probing": set()},
                )
                while model in state["probing"] and model not in state["proven"]:
                    self._condition.wait()
                if model in state["exhausted"]:
                    continue
                if model not in state["proven"]:
                    state["probing"].add(model)
                    probing = True
            try:
                job_id, path = attempt(model)
            except DPError as exc:
                quota = is_quota_error(exc)
                newly_exhausted = False
                with self._condition:
                    state["probing"].discard(model)
                    if quota and model not in state["exhausted"]:
                        state["exhausted"].add(model)
                        state["proven"].discard(model)
                        newly_exhausted = True
                    self._condition.notify_all()
                if not quota:
                    raise
                if newly_exhausted and self._on_fallback:
                    self._on_fallback(account_id, model, exc)
                last_exc = exc
                continue
            with self._condition:
                if probing:
                    state["probing"].discard(model)
                    state["proven"].add(model)
                    self._condition.notify_all()
            return job_id, path, model
        raise DPError(
            f"todos os modelos de imagem esgotaram o limite na conta {account_id} "
            f"(cadeia: {', '.join(self.models)}). Último erro: {last_exc}"
        )
```

- [ ] **Step 4: Integrar `_do_image` ao coordenador e confirmar GREEN**

O `attempt` de `_do_image` deve executar `submit_image_job` e `poll_and_download`. Somente depois do retorno, persistir `image_job_id`, `flow_account_id` e o modelo vencedor.

### Task 3: Persistência do modelo real e banco de assets

**Files:**
- Modify: `schemas.py:66-145`
- Modify: `asset_bank.py:192-210`
- Test: `tests/test_flow_model_fallback.py`
- Test: `tests/test_asset_bank.py`

**Interfaces:**
- Produces: `Beat.image_model: str | None`, serializado em `spec.json`.
- Consumes: `Beat.image_model` em `register_generated`; fallback para o parâmetro legado `model`.

- [ ] **Step 1: Escrever testes RED de round-trip e registro**

```python
def test_beat_persiste_modelo_vencedor():
    beat = _flow_beat(1, "cena")
    beat.image_model = "nano_banana_pro"
    assert Beat.from_dict(beat.to_dict()).image_model == "nano_banana_pro"

def test_register_generated_prefere_modelo_real_do_beat(tmp_path):
    beat = _beat(1, "cena")
    beat.image_file = str(_mk_src(tmp_path))
    beat.image_model = "nano_banana_pro"
    bank = AssetBank(tmp_path / "b.sqlite3", tmp_path / "store")
    register_generated(bank, [beat], set(), channel="historias", model="nano_banana_2_lite", aspect="16:9")
    assert bank.has(bank_key(channel="historias", kind="image", prompt="cena", model="nano_banana_pro", aspect="16:9"))
```

- [ ] **Step 2: Confirmar RED**

Expected: `Beat.from_dict` perde `image_model` e o banco registra a chave do Lite.

- [ ] **Step 3: Implementar campos e modelo efetivo**

Adicionar `image_model` ao dataclass, `from_dict` e `to_dict`. Em `register_generated`:

```python
actual_model = getattr(b, "image_model", None) or model
k = bank_key(channel=channel, kind="image", prompt=prompt, model=actual_model, aspect=aspect)
bank.register(
    key=k, channel=channel, kind="image", src_path=img,
    prompt=prompt, model=actual_model, aspect=aspect,
)
```

- [ ] **Step 4: Confirmar GREEN nos testes de schema/banco**

### Task 4: Fallback na regeneração de referência do Veo

**Files:**
- Modify: `flow_runner_dp.py:690-820`
- Test: `tests/test_flow_model_fallback.py`

**Interfaces:**
- Consumes: coordenador do Task 2.
- Produces: `_resubmit_ref(beat, pid, acc, on_progress=None) -> str` com imagem concluída, baixada e persistida.

- [ ] **Step 1: Escrever o teste RED**

```python
def test_regeneracao_de_ref_tambem_faz_fallback(monkeypatch, tmp_path):
    dp = FakeDPQuota(esgotados={"nano_banana_2_lite"})
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    beat = _flow_beat(1, "cena", "movimento")
    image = tmp_path / "flow_images" / "beat_001.jpg"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"antiga")
    beat.image_file = str(image)
    beat.image_job_id = None
    stats = F.resolve_flow(
        _spec([beat]), tmp_path,
        {"flow": {"image_model_chain": CHAIN}},
    )
    assert stats["failed"] == 0
    assert beat.image_model == "nano_banana_2"
    assert dp.video_submits
```

- [ ] **Step 2: Confirmar RED**

Expected: `_resubmit_ref` atual chama apenas `opts.image_model` e o vídeo termina em falha.

- [ ] **Step 3: Reutilizar o coordenador**

O callback de `_resubmit_ref` submete a imagem, aguarda e baixa para `flow_images/beat_NNN.jpg`. Atualiza `image_job_id`, `image_file`, `image_model` e `flow_account_id` antes de submeter o vídeo.

- [ ] **Step 4: Adicionar cobertura de quota no polling**

Criar um FakeDP que aceita o submit do Lite e levanta `DPError("quota exceeded")` em `poll_and_download`. Confirmar que o job seguinte usa `nano_banana_2`.

- [ ] **Step 5: Rodar o arquivo de fallback e confirmar GREEN**

Run: `python.exe -m pytest auto_channel/tests/test_flow_model_fallback.py -q -p no:cacheprovider`

### Task 5: Verificação e entrega

**Files:** todos os arquivos modificados acima.

**Interfaces:** nenhuma nova.

- [ ] **Step 1: Rodar a suíte completa**

Run: `python.exe -m pytest auto_channel/tests/ -q -p no:cacheprovider`

Expected: zero falhas.

- [ ] **Step 2: Verificar diff e whitespace**

Run: `git diff --check` e `git status --short`.

- [ ] **Step 3: Commitar a implementação**

```bash
git add flow_dp_backend.py flow_runner_dp.py schemas.py asset_bank.py tests/test_flow_model_fallback.py tests/test_asset_bank.py docs/superpowers/plans/2026-07-18-image-model-fallback-hardening.md
git commit -m "fix(flow): blinda fallback de modelos de imagem" \
  -m "Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
```

- [ ] **Step 4: Aplicar os commits verificados ao repositório operacional**

Buscar os commits da cópia isolada, aplicar na branch `f1-flow-lanes`, rodar novamente a suíte no repositório real e enviar `f1-flow-lanes` e `f1-flow-lanes:master`.
