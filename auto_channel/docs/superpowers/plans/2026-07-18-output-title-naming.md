# Syntax Output Title Naming Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fazer a Fábrica entregar o MP4 com `video N - Título.mp4` quando o Syntax enviar `numero_video`, ou `Título.mp4` quando não enviar.

**Architecture:** Manter o render interno como `video.mp4` e concentrar a regra de nome público em `syntax_delivery.py`. Um sanitizador compatível com o BBB preservará caixa, espaços e acentos, removendo apenas caracteres inválidos do Windows antes de `_target_path` construir o destino em `prontos`.

**Tech Stack:** Python 3.10, `pathlib`, expressões regulares da biblioteca padrão, pytest.

## Global Constraints

- Preservar maiúsculas, minúsculas, espaços e acentos do título.
- Com `numero_video` inteiro maior que zero, usar exatamente `video N - Título.mp4`.
- Sem número válido e positivo, usar exatamente `Título.mp4`.
- Remover `< > : " / \\ | ? *`, reduzir espaços consecutivos, aparar extremidades e limitar o nome-base a 200 caracteres.
- Usar `video` quando a sanitização produzir uma string vazia.
- Não alterar pasta de destino, ciclo, fallback entre discos, PATCH do Kanban ou o `video.mp4` interno.
- Preservar a substituição atual quando já existir um arquivo com o mesmo nome.

---

### Task 1: Aplicar o contrato de nome da saída Syntax

**Files:**
- Modify: `tests/test_delivery_fallback.py`
- Modify: `tests/test_syntax_delivery.py`
- Modify: `syntax_delivery.py`

**Interfaces:**
- Consumes: `meta["title"]`, `meta["numero_video"]` e os equivalentes dentro de `meta["payload"]`.
- Produces: `_sanitize_filename(value: str, fallback: str = "video", max_length: int = 200) -> str` e `_target_path(meta, job) -> Path` com o novo contrato de nome.

- [ ] **Step 1: Escrever os testes que reproduzem a divergência**

Em `tests/test_delivery_fallback.py`, substituir a expectativa antiga de slug e acrescentar a matriz do contrato:

```python
import pytest


def test_usa_canal_pasta_do_payload_quando_tem(tmp_path):
    meta = {"payload": {"canal_pasta": str(tmp_path / "CanalX"), "titulo": "Meu Vídeo"}, "ciclo": "C1"}
    p = _target_path(meta)
    assert Path(str(tmp_path / "CanalX" / "C1" / "prontos")) == p.parent
    assert p.name == "Meu Vídeo.mp4"


def test_fallback_por_canal_quando_sem_pasta(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTO_CHANNEL_DELIVERY_BASE", str(tmp_path / "Base"))
    meta = {"payload": {"titulo": "Sem Pasta"}}
    job = {"channel": "historias"}
    p = _target_path(meta, job)
    assert p.parent == tmp_path / "Base" / "historias" / "prontos"
    assert p.name == "Sem Pasta.mp4"


def test_target_sempre_resolve_mesmo_sem_canal(monkeypatch, tmp_path):
    monkeypatch.delenv("AUTO_CHANNEL_DELIVERY_BASE", raising=False)
    p = _target_path({"payload": {"titulo": "X"}}, {"channel": "hist"})
    assert p is not None and p.name == "X.mp4"


@pytest.mark.parametrize(
    ("numero_video", "expected"),
    [
        (5, "video 5 - História com AÇÃO.mp4"),
        ("5", "video 5 - História com AÇÃO.mp4"),
        (None, "História com AÇÃO.mp4"),
        ("", "História com AÇÃO.mp4"),
        ("abc", "História com AÇÃO.mp4"),
        (0, "História com AÇÃO.mp4"),
        (-2, "História com AÇÃO.mp4"),
    ],
)
def test_nome_final_respeita_configuracao_de_numeracao(monkeypatch, tmp_path, numero_video, expected):
    monkeypatch.setenv("AUTO_CHANNEL_DELIVERY_BASE", str(tmp_path))
    meta = {"title": "História com AÇÃO", "numero_video": numero_video}
    assert _target_path(meta, {"channel": "historias"}).name == expected


def test_nome_final_remove_so_caracteres_invalidos_e_normaliza_espacos(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTO_CHANNEL_DELIVERY_BASE", str(tmp_path))
    meta = {"title": '  História:  ação/vingança?  "final"  '}
    assert _target_path(meta, {"channel": "historias"}).name == "História açãovingança final.mp4"


def test_nome_final_usa_fallback_quando_limpeza_remove_todo_o_titulo(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTO_CHANNEL_DELIVERY_BASE", str(tmp_path))
    assert _target_path({"title": ":::???"}, {"channel": "historias"}).name == "video.mp4"


def test_nome_final_limita_nome_base_a_200_caracteres(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTO_CHANNEL_DELIVERY_BASE", str(tmp_path))
    path = _target_path({"title": "Á" * 250}, {"channel": "historias"})
    assert path.stem == "Á" * 200
```

Em `tests/test_syntax_delivery.py`, trocar o caminho esperado da entrega completa:

```python
expected = canal / "Ciclo 01" / "prontos" / "video 7 - A Costureira e o Corpete.mp4"
```

- [ ] **Step 2: Rodar os testes e confirmar o estado RED**

Run:

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
& 'C:\Users\thyag\AppData\Local\Programs\Python\Python310\python.exe' -m pytest auto_channel\tests\test_delivery_fallback.py auto_channel\tests\test_syntax_delivery.py -q -p no:cacheprovider
```

Expected: FAIL mostrando nomes atuais como `05_historia_com_acao.mp4`, `historia_acao_vinganca_final.mp4` e `07_a_costureira_e_o_corpete.mp4` em vez do contrato aprovado.

- [ ] **Step 3: Implementar o sanitizador e usá-lo no caminho final**

Em `syntax_delivery.py`, manter `_slugify` para pastas/fallbacks e adicionar um sanitizador exclusivo para o arquivo público:

```python
def _sanitize_filename(value: str, fallback: str = "video", max_length: int = 200) -> str:
    value = re.sub(r'[<>:"/\\|?*]', "", str(value or ""))
    value = re.sub(r"\s+", " ", value).strip()
    return value[:max_length] or fallback
```

Substituir apenas a montagem do nome em `_target_path`:

```python
    title = str(meta.get("title") or payload.get("titulo") or payload.get("title") or "video")
    raw_number = meta.get("numero_video") or payload.get("numero_video")
    try:
        number = int(raw_number)
    except (TypeError, ValueError):
        number = 0
    base_name = f"video {number} - {title}" if number > 0 else title
    target_dir = root / str(ciclo) / "prontos" if ciclo else root / "prontos"
    return target_dir / f"{_sanitize_filename(base_name)}.mp4"
```

- [ ] **Step 4: Rodar os testes focados e confirmar o estado GREEN**

Run: o mesmo comando do Step 2.

Expected: todos os testes de `test_delivery_fallback.py` e `test_syntax_delivery.py` passam.

- [ ] **Step 5: Rodar a suíte completa**

Run:

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
& 'C:\Users\thyag\AppData\Local\Programs\Python\Python310\python.exe' -m pytest auto_channel\tests -q -p no:cacheprovider
```

Expected: pelo menos 263 testes existentes mais os novos casos, todos passando, sem falhas.

- [ ] **Step 6: Revisar o diff e commitar**

Run:

```powershell
git diff --check
git diff -- syntax_delivery.py tests/test_delivery_fallback.py tests/test_syntax_delivery.py docs/plans/2026-07-18-output-title-naming-design.md docs/superpowers/plans/2026-07-18-output-title-naming.md
git status --short
```

Expected: somente os cinco arquivos planejados, sem erros de whitespace.

Commit:

```text
fix(entrega): nomeia video final conforme o Syntax

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>
```

### Task 2: Integrar e publicar na branch operacional

**Files:**
- Modify: repositório operacional por fast-forward do commit validado.

**Interfaces:**
- Consumes: commit criado na cópia isolada, com a suíte verde.
- Produces: `f1-flow-lanes` e `master` remotas apontando para o mesmo commit.

- [ ] **Step 1: Confirmar que o repositório operacional está limpo e no commit-base esperado**

Run:

```powershell
git -C 'D:\Nova pasta (2)\Nova pasta (2)\auto_channel' status --short
git -C 'D:\Nova pasta (2)\Nova pasta (2)\auto_channel' branch --show-current
git -C 'D:\Nova pasta (2)\Nova pasta (2)\auto_channel' rev-parse --short HEAD
```

Expected: status limpo, branch `f1-flow-lanes`, base `fadb580` ou um descendente compatível.

- [ ] **Step 2: Integrar por fast-forward a partir da cópia isolada**

Run:

```powershell
git -C 'D:\Nova pasta (2)\Nova pasta (2)\auto_channel' pull --ff-only 'C:\Users\thyag\OneDrive\Área de Trabalho\syntax-desktop\.codex-worktrees\output-title-naming\auto_channel' f1-flow-lanes
```

Expected: fast-forward para o commit da correção, sem merge commit.

- [ ] **Step 3: Repetir a suíte completa no repositório operacional**

Run a partir de `D:\Nova pasta (2)\Nova pasta (2)`:

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
& 'C:\Users\thyag\AppData\Local\Programs\Python\Python310\python.exe' -m pytest auto_channel\tests -q -p no:cacheprovider
```

Expected: a mesma contagem da cópia isolada, todos passando.

- [ ] **Step 4: Publicar as duas branches operacionais**

Run:

```powershell
git -C 'D:\Nova pasta (2)\Nova pasta (2)\auto_channel' push origin f1-flow-lanes f1-flow-lanes:master
```

Expected: `origin/f1-flow-lanes` e `origin/master` atualizadas para o commit validado.
