from __future__ import annotations

from pathlib import Path


def missing_media_beats(spec) -> list[int]:
    """Lista beats cuja mídia final, direta ou herdada por clip_ref, não existe."""
    by_order = {beat.order: beat for beat in spec.beats}
    missing: list[int] = []
    for beat in spec.beats:
        current = beat
        visited: set[int] = set()
        while current.clip_ref is not None:
            if current.order in visited:
                current = None
                break
            visited.add(current.order)
            current = by_order.get(current.clip_ref)
            if current is None:
                break
        clip_file = getattr(current, "clip_file", None) if current is not None else None
        if not clip_file or not Path(clip_file).exists():
            missing.append(beat.order)
    return missing


def cobrir_cenas_sem_midia(spec) -> int:
    """Cenas que o Flow recusou reusam a midia do vizinho, em vez de abortar o video.

    Incidente 26/08 (Battle of Moscow): 349 imagens prontas, 2 prompts bloqueados
    pelo filtro do Google (`UNSAFE_GENERATION`). O gate de 50% olhava so esta
    onda (2/4) e matava o MP4. Aqui a cena sem arquivo aponta pra anterior que
    tem; se e a primeira, copia o arquivo da proxima. Sem vizinho com arquivo,
    nao inventa nada — o gate de midia ausente continua valendo.
    """
    by_order = {beat.order: beat for beat in spec.beats}
    cobertas = 0
    for order in missing_media_beats(spec):
        beat = by_order.get(order)
        if beat is None:
            continue
        anterior = None
        for candidato in range(order - 1, 0, -1):
            vizinho = by_order.get(candidato)
            arquivo = getattr(vizinho, "clip_file", None) if vizinho is not None else None
            if arquivo and Path(arquivo).exists():
                anterior = candidato
                break
        if anterior is not None:
            beat.clip_ref = anterior
            beat.clip_file = None
            cobertas += 1
            continue
        posterior = None
        for candidato in sorted(o for o in by_order if o > order):
            vizinho = by_order[candidato]
            arquivo = getattr(vizinho, "clip_file", None)
            if arquivo and Path(arquivo).exists():
                posterior = vizinho
                break
        if posterior is None:
            continue
        beat.clip_ref = None
        beat.clip_file = posterior.clip_file
        if getattr(posterior, "image_file", None):
            beat.image_file = posterior.image_file
        cobertas += 1
    return cobertas
