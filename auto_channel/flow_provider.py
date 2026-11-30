"""Factory: escolhe entre flow_runner.py (Playwright local) ou flow_runner_dp.py
(Dark Planner Desktop como backend) baseado em channels/<slug>.json:flow.provider.

Configuração no channel.json:
    "flow": {
      "provider": "dp_desktop",     # ou "playwright_local"
      "image_model": "nano_banana_2",
      "video_model": "veo_3_1_lite_relaxed",
      "aspect": "16:9",
      "duration": 8,
      ...
    }

Default = "playwright_local" (comportamento original do auto_channel).

Uso no run.py:
    from auto_channel.flow_provider import get_resolve_flow
    resolve_flow = get_resolve_flow(config)
    stats = resolve_flow(spec, run_dir, config, images_only=args.gate_images)
"""
from __future__ import annotations

from typing import Any, Callable


def get_resolve_flow(config: dict[str, Any]) -> Callable:
    """Retorna a função `resolve_flow(spec, run_dir, config, *, images_only=False) -> dict`
    do backend configurado em config['flow']['provider'].

    Providers suportados:
      - "playwright_local" / "playwright" / "local" (default): Playwright bundled,
        usa flow_engine/ próprio (flow_auto.py + flow_parallel.py).
      - "dp_desktop" / "darkplanner" / "dp": delega pro Dark Planner Desktop rodando
        em http://127.0.0.1:7812 via HTTP. Exige DP rodando + 1+ conta logada + (opcional)
        gemini_api_key configurado pra ativar rewriter automático.
    """
    flow_cfg = (config.get("flow") or {})
    provider = str(flow_cfg.get("provider", "playwright_local")).strip().lower()

    if provider in ("playwright_local", "playwright", "local", ""):
        try:
            from .flow_runner import resolve_flow as _resolve
        except ImportError:
            from auto_channel.flow_runner import resolve_flow as _resolve
        return _resolve

    if provider in ("dp_desktop", "darkplanner", "dp"):
        try:
            from .flow_runner_dp import resolve_flow as _resolve
        except ImportError:
            from auto_channel.flow_runner_dp import resolve_flow as _resolve
        return _resolve

    raise ValueError(
        f"channel.flow.provider desconhecido: {provider!r}. "
        f"Esperado: 'playwright_local' ou 'dp_desktop'."
    )
