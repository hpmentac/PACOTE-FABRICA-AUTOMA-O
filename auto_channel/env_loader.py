"""Carrega `.env` da raiz do auto_channel ou do diretorio pai automaticamente.

Idempotente. Chamado nos entry points (worker.py, ui/app.py, enqueue.py, run.py)
para que o user nao precise mais ficar exportando `$env:CLAUDE_API_KEY = '...'`
no PowerShell toda vez. Variaveis ja presentes em `os.environ` tem prioridade
(nao sobrescreve quem foi exportado de proposito).

Uso:
    from auto_channel.env_loader import ensure_env_loaded
    ensure_env_loaded()  # no topo do entry point, antes de qualquer outro import
"""
from __future__ import annotations

import os
from pathlib import Path

_LOADED = False


def _candidate_paths() -> list[Path]:
    here = Path(__file__).resolve().parent  # .../auto_channel/
    return [here / ".env", here.parent / ".env"]


def _manual_load(path: Path) -> int:
    """Parser minimo de KEY=VALUE quando python-dotenv nao esta instalado."""
    count = 0
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val
            count += 1
    return count


def ensure_env_loaded(verbose: bool = False) -> Path | None:
    """Carrega o primeiro `.env` encontrado. Retorna o path usado, ou None."""
    global _LOADED
    if _LOADED:
        return None
    for path in _candidate_paths():
        if not path.exists():
            continue
        try:
            from dotenv import load_dotenv  # type: ignore
            load_dotenv(path, override=False)
            if verbose:
                print(f"[env] carregado: {path}", flush=True)
        except Exception:
            n = _manual_load(path)
            if verbose:
                print(f"[env] fallback manual carregou {n} var(s): {path}", flush=True)
        _LOADED = True
        return path
    _LOADED = True  # marca como tentado pra nao reprocessar
    return None
