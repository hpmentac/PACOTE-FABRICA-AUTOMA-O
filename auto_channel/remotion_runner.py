"""Renderiza graficos animados (beats kind=='graphic') via Remotion.

Cada cena vira um clipe mp4 (H.264 1080p) que o editor.py encaixa como qualquer
outro clipe. A duracao da cena = duracao do beat (narracao), entao a animacao
casa com a fala. As composicoes ficam em remotion/src/compositions/.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
from pathlib import Path
from typing import Any

REMOTION_DIR = Path(__file__).resolve().parent / "remotion"

# Windows: esconde janela CMD do node/npx (Remotion). Tier 1 paraleliza render
# de ate 4 overlays simultaneamente — sem essa flag, 4 janelas pretas piscam.
_SUBPROC_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
ENTRY = "src/index.ts"
VALID_COMPOSITIONS = {"StatCallout", "CompareBars", "ProcessSteps", "TitleCard"}
OVERLAY_COMPOSITIONS = {"StatOverlay", "CompareOverlay", "ProcessOverlay", "LowerThird", "TitleOverlay", "PeriodCard"}
_BROWSER_READY = False
_BROWSER_LOCK = threading.Lock()


class RemotionError(RuntimeError):
    """Raised when a Remotion render fails."""


def _npx() -> str:
    return "npx.cmd" if os.name == "nt" else "npx"


def _ensure_browser_ready(*, timeout_s: int = 600) -> None:
    """Baixa/verifica o Chrome do Remotion uma vez antes do fan-out.

    Cada ``remotion render`` roda em um processo Node separado. Sem este
    aquecimento serial, quatro overlays da primeira execucao disputam o mesmo
    ZIP do Chrome e os perdedores podem receber ENOENT quando o vencedor o
    remove depois de extrair.
    """
    global _BROWSER_READY
    if _BROWSER_READY:
        return
    with _BROWSER_LOCK:
        if _BROWSER_READY:
            return
        cmd = ["cmd", "/c", _npx(), "remotion", "browser", "ensure", "--log=error"]
        proc = subprocess.run(
            cmd, cwd=str(REMOTION_DIR), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout_s,
            creationflags=_SUBPROC_FLAGS,
        )
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "").strip()[-1500:]
            raise RemotionError(
                f"preparo do navegador do Remotion falhou (rc={proc.returncode}): {tail}"
            )
        _BROWSER_READY = True


def render_graphic(composition: str, props: dict[str, Any], out_path: Path, *, timeout_s: int = 600) -> Path:
    """Renderiza UMA composicao Remotion -> mp4 com as props dadas."""
    if composition not in VALID_COMPOSITIONS:
        raise RemotionError(f"composition desconhecida: {composition!r} (use {sorted(VALID_COMPOSITIONS)})")
    _ensure_browser_ready(timeout_s=timeout_s)
    out_path = Path(out_path).resolve()  # absoluto: Remotion roda com cwd=REMOTION_DIR
    out_path.parent.mkdir(parents=True, exist_ok=True)
    props_file = out_path.with_name(out_path.stem + ".props.json")
    props_file.write_text(json.dumps(props, ensure_ascii=False), encoding="utf-8")
    cmd = [
        "cmd", "/c", _npx(), "remotion", "render", ENTRY, composition, str(out_path),
        "--codec=h264", f"--props={props_file}", "--log=error",
    ]
    proc = subprocess.run(
        cmd, cwd=str(REMOTION_DIR), capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout_s,
        creationflags=_SUBPROC_FLAGS,
    )
    if proc.returncode != 0 or not out_path.exists():
        tail = (proc.stderr or proc.stdout or "").strip()[-1500:]
        raise RemotionError(f"render {composition} falhou (rc={proc.returncode}): {tail}")
    return out_path


def render_overlay(composition: str, props: dict[str, Any], out_path: Path, *, timeout_s: int = 600) -> Path:
    """Renderiza UMA composição de OVERLAY como ProRes 4444 com ALPHA (.mov) — fundo
    transparente p/ o FFmpeg compor sobre o footage."""
    if composition not in OVERLAY_COMPOSITIONS:
        raise RemotionError(f"overlay desconhecido: {composition!r} (use {sorted(OVERLAY_COMPOSITIONS)})")
    _ensure_browser_ready(timeout_s=timeout_s)
    out_path = Path(out_path).resolve()  # absoluto: Remotion roda com cwd=REMOTION_DIR
    out_path.parent.mkdir(parents=True, exist_ok=True)
    props_file = out_path.with_name(out_path.stem + ".props.json")
    props_file.write_text(json.dumps(props, ensure_ascii=False), encoding="utf-8")
    cmd = [
        "cmd", "/c", _npx(), "remotion", "render", ENTRY, composition, str(out_path),
        "--codec=prores", "--prores-profile=4444", "--pixel-format=yuva444p10le",
        "--image-format=png", f"--props={props_file}", "--log=error",
    ]
    proc = subprocess.run(
        cmd, cwd=str(REMOTION_DIR), capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout_s,
        creationflags=_SUBPROC_FLAGS,
    )
    if proc.returncode != 0 or not out_path.exists():
        tail = (proc.stderr or proc.stdout or "").strip()[-1500:]
        raise RemotionError(f"render overlay {composition} falhou (rc={proc.returncode}): {tail}")
    return out_path


def resolve_graphics(spec, run_dir: Path, config: dict) -> dict:
    """Renderiza todos os beats kind=='graphic' -> clip_file. Idempotente (pula prontos)."""
    run_dir = Path(run_dir)
    out_dir = run_dir / "graphics"
    theme = (config.get("graphic") or {}).get("theme") or {}
    stats = {"total": 0, "generated": 0, "skipped": 0, "failed": 0}
    pending = [b for b in spec.beats if b.kind == "graphic"]
    stats["total"] = len(pending)
    for beat in pending:
        if beat.clip_file and Path(beat.clip_file).exists():
            stats["skipped"] += 1
            continue
        g = beat.graphic or {}
        comp = str(g.get("composition") or "").strip()
        if comp not in VALID_COMPOSITIONS:
            print(f"graphic: beat {beat.order}: composition invalida {comp!r}; pulando", flush=True)
            stats["failed"] += 1
            continue
        props = dict(g.get("props") or {})
        # Duracao da cena = duracao do beat (narracao). Fallback: props ou 5s.
        if beat.start_ms is not None and beat.end_ms is not None:
            props["durationInSeconds"] = round(max(2.5, (beat.end_ms - beat.start_ms) / 1000.0), 2)
        else:
            props.setdefault("durationInSeconds", 5.0)
        if theme and "theme" not in props:
            props["theme"] = theme
        out_path = out_dir / f"beat_{beat.order:03d}.mp4"
        print(f"graphic: beat {beat.order}: render {comp} ({props['durationInSeconds']}s)...", flush=True)
        try:
            render_graphic(comp, props, out_path)
            beat.clip_file = str(out_path.resolve())
            stats["generated"] += 1
            print(f"graphic: beat {beat.order}: OK -> {out_path.name}", flush=True)
        except Exception as exc:
            print(f"graphic: beat {beat.order}: FALHOU {exc}", flush=True)
            stats["failed"] += 1
    return stats
