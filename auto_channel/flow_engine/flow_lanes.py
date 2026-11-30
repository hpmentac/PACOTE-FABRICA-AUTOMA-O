"""flow_lanes.py — F1: geração multi-aba POR CONTA no Google Flow.

Camada de orquestração por cima de flow_parallel.run_two_phase_in_project:
  - LaneGovernor: árbitro anti-burst POR CONTA (N abas compartilham 1 governor)
  - build_asset_units / slice_round_robin: helpers puros de unidade de trabalho
  - run_account_lanes: N abas (threads) da MESMA conta consumindo fatias

IMPORT LEVE de propósito: nada de playwright/flow_auto no import do módulo —
run_two_phase_in_project entra por import tardio (_run_two_phase), o que permite
testar governor/helpers sem browser e monkeypatchar o engine nos testes.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable


class LaneGovernor:
    """Árbitro anti-burst POR CONTA, compartilhado pelas N abas (threads).

    Garante, conta-wide:
      - gap mínimo entre submissões consecutivas (min_gap_s)
      - teto de submissões numa janela deslizante de 60s (max_per_min)

    acquire() RESERVA o próximo slot sob lock e dorme até ele FORA do lock —
    duas threads nunca reservam o mesmo instante, e o burst agregado das abas
    fica limitado mesmo com cada aba tendo seu próprio relógio de delay.
    """

    def __init__(self, *, min_gap_s: float = 4.0, max_per_min: int = 10,
                 time_fn: Callable[[], float] = time.monotonic,
                 sleep_fn: Callable[[float], None] = time.sleep) -> None:
        self.min_gap_s = max(0.0, float(min_gap_s))
        self.max_per_min = max(1, int(max_per_min))
        self._time = time_fn
        self._sleep = sleep_fn
        self._lock = threading.Lock()
        self._next_free = float("-inf")
        self._recent: deque[float] = deque()  # instantes RESERVADOS na janela 60s

    def acquire(self) -> float:
        """Reserva o próximo slot de submissão e dorme até ele.
        Retorna quantos segundos dormiu (0.0 se o slot era imediato)."""
        with self._lock:
            now = self._time()
            at = max(now, self._next_free)
            while self._recent and at - self._recent[0] >= 60.0:
                self._recent.popleft()
            if len(self._recent) >= self.max_per_min:
                at = max(at, self._recent[0] + 60.0)
                while self._recent and at - self._recent[0] >= 60.0:
                    self._recent.popleft()
            self._recent.append(at)
            self._next_free = at + self.min_gap_s
            wait = max(0.0, at - now)
        if wait > 0:
            self._sleep(wait)
        return wait


def build_asset_units(flow_beats: list[Any], still_beats: list[Any]) -> list[dict[str, Any]]:
    """Converte beats pendentes em unidades de geração pro lote 2-fases.

    flow  -> 1 unidade por beat (img + vid). SEM dedupe aqui: cada i2v ancora
             na própria imagem; dedupe cross-beat de flow é assunto do bank (F3).
    still -> dedupe por image_prompt IDÊNTICO (whitespace colapsado): 1 unidade
             líder gera a imagem; beats de mesmo prompt entram como followers.
    """
    units: list[dict[str, Any]] = []
    for b in flow_beats:
        units.append({"beat": b, "img": b.image_prompt, "vid": b.video_prompt,
                      "followers": []})
    leaders: dict[str, dict[str, Any]] = {}
    for b in still_beats:
        key = " ".join(str(b.image_prompt).split())
        if key in leaders:
            leaders[key]["followers"].append(b)
            continue
        unit = {"beat": b, "img": b.image_prompt, "vid": None, "followers": []}
        leaders[key] = unit
        units.append(unit)
    return units


def slice_round_robin(units: list[Any], n: int) -> list[list[Any]]:
    """Fatia em n listas round-robin (algumas podem sair vazias)."""
    n = max(1, int(n))
    return [units[i::n] for i in range(n)]


def _run_two_phase(*args: Any, **kwargs: Any) -> list[Path]:
    """Import tardio: mantém `import flow_lanes` leve (sem playwright) e dá um
    ponto único de monkeypatch pros testes."""
    from flow_parallel import run_two_phase_in_project
    return run_two_phase_in_project(*args, **kwargs)


def run_account_lanes(tasks: list[Any], units: list[dict[str, Any]], out_dir: Path, *,
                      inflight_total: int = 2, governor: "LaneGovernor | None" = None,
                      on_image_done: "Callable[[dict, Path], Path | None] | None" = None,
                      on_done: "Callable[[dict, Path], None] | None" = None,
                      keep_images: bool = True,
                      log_fn: Callable[[str], None] = print) -> dict[str, Any]:
    """Roda as unidades em N abas (threads) da MESMA conta.

    tasks: 1 ChainTask por aba (mesma conta, project_url DISTINTO por aba).
    units: saída de build_asset_units (fatiadas round-robin entre as abas).
    inflight_total: ALVO de vídeos Veo em voo na conta, dividido entre as
        abas com mínimo de 1 por aba — com mais abas ativas que o alvo, o
        total efetivo pode chegar a 1×abas (teto DURO por conta exigiria
        coordenação entre abas; fica pra F2/calibração). A fila do Veo é
        server-side POR CONTA, não por aba.
    Callbacks recebem a UNIDADE (dict com beat/followers), não o índice local.
    Exceção numa aba não derruba as outras (loga e segue).
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    slices = slice_round_robin(units, len(tasks))
    active = [(task, sl) for task, sl in zip(tasks, slices) if sl]
    if not active:
        return {"videos": [], "tabs": 0}
    per_tab_inflight = max(1, int(inflight_total) // len(active))
    videos: list[Path] = []
    videos_lock = threading.Lock()

    def _lane(task: Any, sl: list[dict[str, Any]]) -> list[Path]:
        pairs = [(u["img"], u["vid"]) for u in sl]

        def _img_cb(i: int, img_path: Path):
            if on_image_done is None:
                return None
            return on_image_done(sl[i], Path(img_path))

        def _vid_cb(i: int, vid_path) -> None:
            if on_done is not None:
                on_done(sl[i], Path(vid_path))

        return _run_two_phase(task, pairs, out_dir, per_tab_inflight, _vid_cb,
                              on_image_done=_img_cb, keep_images=keep_images,
                              governor=governor)

    log_fn(f"lanes: {len(active)} aba(s), {len(units)} unidade(s), "
           f"inflight {per_tab_inflight}/aba (alvo {inflight_total}/conta)")
    with ThreadPoolExecutor(max_workers=len(active)) as ex:
        futs = {ex.submit(_lane, task, sl): task for task, sl in active}
        for fut in as_completed(futs):
            task = futs[fut]
            try:
                res = fut.result()
                with videos_lock:
                    videos.extend(res or [])
            except Exception as exc:  # noqa: BLE001 — 1 aba não derruba o lote
                log_fn(f"lane T{getattr(task, 'task_id', '?')} EXCEPTION: "
                       f"{type(exc).__name__}: {exc}")
    return {"videos": videos, "tabs": len(active)}
