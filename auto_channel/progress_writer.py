"""Progresso do job, num contrato que o Syntax lê.

O Syntax nunca escreve nem apaga nada aqui — esta automação é dona do ciclo de
vida do arquivo: cria ao iniciar o job, atualiza a cada beat, apaga ao terminar.

Best-effort de ponta a ponta: nenhuma falha de escrita pode derrubar um render
que já está em andamento.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

_PROGRESS_DIRNAME = "_progress"


def progress_path(run_root: Path, pipeline_item_id: str) -> Path:
    return Path(run_root) / "runs" / _PROGRESS_DIRNAME / f"{pipeline_item_id}.json"


def write_progress(
    run_root: Path,
    pipeline_item_id: str,
    *,
    job_id: str | None,
    stage: str,
    beats_done: int,
    beats_total: int,
) -> None:
    if not pipeline_item_id:
        return  # job fora do fluxo Syntax (ex.: --title standalone): nada a reportar
    target = progress_path(run_root, pipeline_item_id)
    payload = {
        "pipeline_item_id": pipeline_item_id,
        "job_id": job_id,
        "stage": stage,
        "beats_done": int(beats_done),
        "beats_total": int(beats_total),
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(target)  # rename atômico: o Syntax nunca lê arquivo pela metade
    except OSError:
        pass


def clear_progress(run_root: Path, pipeline_item_id: str) -> None:
    if not pipeline_item_id:
        return
    try:
        progress_path(run_root, pipeline_item_id).unlink(missing_ok=True)
    except OSError:
        pass


def sweep_orphan_progress(
    run_root: Path,
    live_job_ids: Iterable[str],
    *,
    min_age_s: float = 60.0,
) -> int:
    """Apaga progresso de job que não está mais rodando. Devolve quantos apagou.

    O `finally` do worker cobre saída normal, falha e Ctrl+C — mas não cobre
    morte do processo (crash, logoff, queda de energia), e aí o arquivo fica pra
    trás desenhando barra num card que não está sendo produzido. O Syntax só
    ignora o arquivo depois de 6h, então até lá a tela mente.

    Quem manda é a fila: `live_job_ids` são os jobs em `running/`. Arquivo cujo
    `job_id` não está lá é lixo. Conservador de propósito — arquivo sem `job_id`
    (não deveria existir) e arquivo tocado nos últimos `min_age_s` ficam, pra
    nunca competir com um job que acabou de começar.
    """
    live = {str(j) for j in live_job_ids if j}
    directory = Path(run_root) / "runs" / _PROGRESS_DIRNAME
    removed = 0
    try:
        entries = list(directory.glob("*.json"))
    except OSError:
        return 0
    now = time.time()
    for entry in entries:
        try:
            if now - entry.stat().st_mtime < min_age_s:
                continue
            job_id = json.loads(entry.read_text(encoding="utf-8")).get("job_id")
        except (OSError, ValueError):
            continue  # meio escrito ou ilegível: deixa a próxima varredura pegar
        if not job_id or str(job_id) in live:
            continue
        try:
            entry.unlink(missing_ok=True)
            removed += 1
        except OSError:
            pass
    return removed
