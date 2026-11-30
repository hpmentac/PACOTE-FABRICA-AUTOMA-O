"""Regressoes do aquecimento do Chrome usado pelo Remotion.

Quatro overlays podem iniciar juntos. Se cada processo ``remotion render``
tentar baixar o Chrome pela primeira vez, eles disputam o mesmo ZIP e alguns
falham com ENOENT quando o primeiro processo remove o arquivo apos extrai-lo.
"""
from __future__ import annotations

import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from auto_channel import remotion_runner as rr


def test_overlays_concorrentes_aquecem_browser_uma_vez_antes_do_render(
    monkeypatch, tmp_path: Path
):
    calls: list[str] = []
    calls_lock = threading.Lock()
    monkeypatch.setattr(rr, "_BROWSER_READY", False, raising=False)

    def fake_run(cmd, **_kwargs):
        is_ensure = "browser" in cmd and "ensure" in cmd
        with calls_lock:
            calls.append("ensure" if is_ensure else "render")
        if is_ensure:
            # Aumenta a janela em que as outras threads tentariam iniciar outro
            # download se o aquecimento nao fosse serializado.
            time.sleep(0.05)
        else:
            Path(cmd[7]).write_bytes(b"mov")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(rr.subprocess, "run", fake_run)

    def render(index: int):
        return rr.render_overlay(
            "PeriodCard",
            {"durationInSeconds": 2},
            tmp_path / f"ov_{index:02d}.mov",
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        outputs = list(pool.map(render, range(4)))

    assert calls.count("ensure") == 1
    assert calls[0] == "ensure"
    assert calls.count("render") == 4
    assert all(path.exists() for path in outputs)
