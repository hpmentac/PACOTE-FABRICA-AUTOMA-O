"""Limpeza opt-in de marcas d'agua em fotos reais via Dark Planner Desktop.

Politica de seguranca editorial:

* so edita quando a visao responde SIM de forma exata;
* nunca sobrescreve a foto de origem;
* so troca o plano quando a marca sumiu E a identidade/conteudo ainda confere;
* roda em serie, mantendo a ordem dos jobs no Creator do Dark Planner;
* persiste spec + auditoria para retomar e desfazer sem adivinhacao.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .flow_dp_backend import DPError, descobrir_base_url
from .flow_runner_dp import (
    _active_accounts,
    _ensure_projects,
    _make_client,
    _resolve_config,
)
from .real_images.vision import montar_detector_marca, montar_verificador_edicao
from .real_images.vision_transport import VisionSession
from .schemas import VideoSpec, save_spec


class WatermarkCleanupError(RuntimeError):
    """A limpeza estrita nao conseguiu produzir uma substituta validada."""


_STATS_ZERO = {
    "scanned": 0,
    "detected": 0,
    "cleaned": 0,
    "uncertain": 0,
    "failed": 0,
    "skipped": 0,
}

_PROMPT = """Remova a marca d'agua da imagem. Preserve a fotografia completa, sem outras alteracoes.
DO NOT CROP. DO NOT ZOOM. DO NOT REFRAME."""


def _cleanup_config(config: dict) -> dict:
    real = (config or {}).get("real_images") or {}
    if not isinstance(real, dict):
        return {}
    raw = real.get("watermark_cleanup") or {}
    return raw if isinstance(raw, dict) else {}


def _model_chain(config: dict) -> list[str]:
    wc = _cleanup_config(config)
    raw = wc.get("model_chain")
    if not isinstance(raw, (list, tuple)) or not raw:
        raw = ((config or {}).get("flow") or {}).get("image_model_chain")
    if not isinstance(raw, (list, tuple)) or not raw:
        opts = _resolve_config(config or {})
        raw = opts.image_model_chain or [opts.image_model]
    out: list[str] = []
    for item in raw:
        model = str(item).strip()
        if model and model not in out:
            out.append(model)
    return out or ["nano_banana_2"]


def _source_aspect(path: Path, fallback: str) -> str:
    """Escolhe o ratio DP mais proximo da fonte; jamais decide por recorte."""
    ratios = {
        "16:9": 16 / 9,
        "9:16": 9 / 16,
        "1:1": 1.0,
        "3:4": 3 / 4,
        "4:3": 4 / 3,
    }
    try:
        from PIL import Image

        with Image.open(path) as image:
            width, height = image.size
        if width > 0 and height > 0:
            actual = width / height
            return min(ratios, key=lambda key: abs(ratios[key] - actual))
    except Exception:
        pass
    return fallback if fallback in ratios else "16:9"


def _resolve_existing_path(raw: str | None, run_dir: Path) -> Path | None:
    if not raw:
        return None
    path = Path(raw)
    candidates = [path]
    if not path.is_absolute():
        candidates.extend((
            Path.cwd() / path,
            run_dir / path,
            run_dir / path.name,
            run_dir / "watermark_cleaned" / path.name,
        ))
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return None


def _write_audit(run_dir: Path, items: list[dict[str, Any]]) -> None:
    path = run_dir / "watermark_cleanup.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "policy": {
            "only_explicit_watermark": True,
            "originals_overwritten": False,
            "requires_watermark_absent": True,
            "requires_identity_match": True,
            "requires_reference_match": True,
            "crop_allowed": False,
        },
        "items": items,
    }
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _read_audit(run_dir: Path) -> dict[int, dict[str, Any]]:
    path = run_dir / "watermark_cleanup.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return {}
    indexed: dict[int, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            order = int(item.get("beat_order"))
        except (TypeError, ValueError):
            continue
        indexed[order] = item
    return indexed


def _production_context(config: dict, run_dir: Path):
    opts = _resolve_config(config)
    dp = _make_client(opts)
    try:
        health = dp.health()
        if not health.get("ok"):
            raise DPError(f"/health nao OK: {health!r}")
    except Exception as exc:
        found = descobrir_base_url(opts.dp_base_url)
        if not found:
            raise WatermarkCleanupError(
                "Dark Planner Desktop nao esta respondendo. Abra o app e mantenha "
                f"a conta logada antes da limpeza de marca d'agua. ({exc})"
            ) from exc
        opts.dp_base_url = found
        dp = _make_client(opts)

    active = _active_accounts(dp, opts)
    lanes = _ensure_projects(dp, run_dir, opts, active)
    if not lanes:
        raise WatermarkCleanupError("Dark Planner nao devolveu uma lane ativa")
    wanted = opts.video_account_id or opts.account_id
    lane = next((item for item in lanes if item[1] == wanted), lanes[0])
    return dp, lane, opts


def resolve_watermarks(
    spec: VideoSpec,
    run_dir: str | Path,
    config: dict,
    *,
    detector: Callable[[str], bool | None] | None = None,
    identity_verifier: Callable[[str, str, str], bool | None] | None = None,
    dp=None,
    lane: tuple[int, str] | None = None,
    vision_session: VisionSession | None = None,
) -> dict[str, int]:
    """Detecta e limpa marcas em fotos reais ja resolvidas.

    ``dp`` e ``lane`` sao pontos de injecao para testes/offline. Em producao o
    proprio estagio descobre a porta, valida a conta e cria/reusa o projeto.
    """
    run_dir = Path(run_dir)
    stats = dict(_STATS_ZERO)
    wc = _cleanup_config(config)
    if not wc.get("enabled", False):
        stats["skipped"] = len(spec.beats)
        return stats

    strict = bool(wc.get("strict", True))
    if detector is None:
        detector = (
            montar_detector_marca(config, session=vision_session)
            if vision_session is not None
            else montar_detector_marca(config)
        )
    reference_verifier = None
    if identity_verifier is None:
        reference_verifier = (
            montar_verificador_edicao(config, session=vision_session)
            if vision_session is not None
            else montar_verificador_edicao(config)
        )
    if detector is None:
        raise WatermarkCleanupError(
            "Limpeza de marca d'agua ligada, mas o detector visual nao foi construido"
        )
    if identity_verifier is None and reference_verifier is None:
        raise WatermarkCleanupError(
            "Limpeza de marca d'agua exige real_images.vision_enabled=true para "
            "comparar a foto original com a editada"
        )

    previous_audit = _read_audit(run_dir)
    audit_items: list[dict[str, Any]] = []
    candidates: list[tuple[Any, Path, dict[str, Any]]] = []

    for beat in sorted(spec.beats, key=lambda item: item.order):
        if beat.watermark_cleaned:
            stats["skipped"] += 1
            # Uma remontagem passa novamente por este estagio. Preserve a
            # trilha paga (tentativas, upload e gates) em vez de reduzi-la aos
            # campos vencedores que ficaram no spec.
            previous = previous_audit.get(beat.order)
            item = dict(previous) if isinstance(previous, dict) else {}
            item.update({
                "beat_order": beat.order,
                "status": "already_cleaned",
                "query": beat.real_query,
                "source": beat.real_fonte,
                "source_url": beat.real_url_origem,
                "license": beat.real_licenca,
                "original_file": beat.watermark_original_file,
                "clean_file": beat.image_file,
                "model": beat.watermark_cleanup_model,
                "job_id": beat.watermark_cleanup_job_id,
            })
            audit_items.append(item)
            continue
        if beat.kind != "real" or beat.clip_ref is not None:
            stats["skipped"] += 1
            continue
        original = _resolve_existing_path(
            beat.watermark_original_file or beat.image_file, run_dir
        )
        if original is None:
            stats["skipped"] += 1
            audit_items.append({
                "beat_order": beat.order,
                "status": "missing_source",
                "original_file": beat.watermark_original_file or beat.image_file,
            })
            continue

        previous = previous_audit.get(beat.order) or {}
        previous_attempts = previous.get("attempts")
        item = {
            "beat_order": beat.order,
            "query": beat.real_query,
            "source": beat.real_fonte,
            "source_url": beat.real_url_origem,
            "license": beat.real_licenca,
            "original_file": str(original),
            "attempts": (
                [dict(attempt) for attempt in previous_attempts if isinstance(attempt, dict)]
                if isinstance(previous_attempts, list)
                else []
            ),
        }
        if beat.watermark_detected is True:
            verdict = True
        elif beat.watermark_detected is False:
            stats["skipped"] += 1
            item["status"] = "no_watermark"
            audit_items.append(item)
            continue
        else:
            stats["scanned"] += 1
            verdict = detector(str(original))

        if verdict is False:
            beat.watermark_detected = False
            save_spec(spec, run_dir / "spec.json")
            item["status"] = "no_watermark"
            audit_items.append(item)
            continue
        if verdict is not True:
            stats["uncertain"] += 1
            item["status"] = "uncertain"
            audit_items.append(item)
            continue

        stats["detected"] += 1
        beat.watermark_detected = True
        beat.watermark_original_file = beat.watermark_original_file or str(original)
        save_spec(spec, run_dir / "spec.json")
        item["status"] = "detected"
        audit_items.append(item)
        candidates.append((beat, original, item))

    _write_audit(run_dir, audit_items)
    if not candidates:
        return stats

    opts = _resolve_config(config)
    if dp is None or lane is None:
        dp, lane, opts = _production_context(config, run_dir)
    project_id, account_id = lane
    models = _model_chain(config)
    attempts_dir = run_dir / "watermark_cleaned"
    attempts_dir.mkdir(parents=True, exist_ok=True)

    def validate_output(beat, original: Path, output: Path, attempt: dict) -> bool:
        watermark_verdict = detector(str(output))
        attempt["watermark_absent"] = watermark_verdict is False
        if watermark_verdict is not False:
            attempt["status"] = (
                "watermark_remains"
                if watermark_verdict is True
                else "watermark_uncertain"
            )
            return False
        if reference_verifier is not None:
            reference_verdict = reference_verifier(str(original), str(output))
            attempt["content_match"] = reference_verdict is True
        else:
            # Compatibilidade para testes/callers que injetam o gate antigo.
            reference_verdict = identity_verifier(
                str(output), beat.real_query, beat.real_kind
            )
        attempt["identity_match"] = reference_verdict is True
        if reference_verdict is not True:
            attempt["status"] = "reference_rejected"
            return False
        return True

    for beat, original, item in candidates:
        winner: tuple[str, str, Path] | None = None

        # Um run interrompido pode ja ter pago por uma saida boa. Revalida com
        # as regras ATUAIS antes de fazer upload/submeter outro job.
        for attempt in item["attempts"]:
            output = _resolve_existing_path(attempt.get("output_file"), run_dir)
            model = str(attempt.get("model") or "").strip()
            job_id = str(attempt.get("job_id") or "").strip()
            if output is None or not model or not job_id:
                continue
            try:
                if validate_output(beat, original, output, attempt):
                    attempt["status"] = "approved_revalidated"
                    winner = (model, job_id, output)
                    break
            except Exception as exc:
                attempt["status"] = "revalidation_error"
                attempt["error"] = str(exc)

        if winner is None:
            ingredient_name = f"wm_original_beat_{beat.order:03d}"
            try:
                upload_job_id, media_id = dp.upload_reference_and_wait(
                    project_id,
                    original,
                    account_id,
                    ingredient_name=ingredient_name,
                    timeout_s=min(max(opts.image_timeout_s, 60.0), 600.0),
                )
                item["upload_job_id"] = upload_job_id
                item["upload_media_id"] = media_id
            except Exception as exc:
                stats["failed"] += 1
                item["status"] = "failed"
                item["error"] = f"upload: {exc}"
                save_spec(spec, run_dir / "spec.json")
                _write_audit(run_dir, audit_items)
                if strict:
                    raise WatermarkCleanupError(
                        f"Nao consegui subir a foto do beat {beat.order} no Dark Planner: {exc}"
                    ) from exc
                continue

            aspect = _source_aspect(original, str(config.get("format") or opts.aspect))
            extension = original.suffix.lower() if original.suffix else ".jpg"
            first_index = len(item["attempts"]) + 1

            for offset, model in enumerate(models):
                index = first_index + offset
                output = attempts_dir / (
                    f"beat_{beat.order:03d}_attempt_{index:02d}_{model}{extension}"
                )
                attempt: dict[str, Any] = {
                    "model": model,
                    "output_file": str(output),
                }
                item["attempts"].append(attempt)
                try:
                    job_id = dp.submit_image_job(
                        project_id,
                        prompt=(
                            _PROMPT
                            if media_id
                            else f"[{ingredient_name}] {_PROMPT}"
                        ),
                        model=model,
                        aspect=aspect,
                        account_id=account_id,
                        reference_image_ids=([media_id] if media_id else None),
                        source_images=(
                            [f"grid:{upload_job_id}"] if not media_id else None
                        ),
                        outputs=1,
                    )
                    attempt["job_id"] = job_id
                    dp.poll_and_download(
                        job_id,
                        output,
                        timeout_s=opts.image_timeout_s,
                        interval=opts.poll_interval,
                        fila_timeout_s=opts.fila_timeout_s,
                    )
                    if not validate_output(beat, original, output, attempt):
                        _write_audit(run_dir, audit_items)
                        continue
                    attempt["status"] = "approved"
                    winner = (model, job_id, output)
                    break
                except Exception as exc:
                    attempt["status"] = "error"
                    attempt["error"] = str(exc)
                    _write_audit(run_dir, audit_items)

        if winner is None:
            stats["failed"] += 1
            beat.watermark_cleaned = False
            item["status"] = "failed"
            save_spec(spec, run_dir / "spec.json")
            _write_audit(run_dir, audit_items)
            if strict:
                raise WatermarkCleanupError(
                    f"Nenhum modelo removeu e validou a marca d'agua do beat {beat.order}; "
                    "o original foi preservado e continua selecionado"
                )
            continue

        model, job_id, output = winner
        beat.watermark_cleaned = True
        beat.watermark_cleanup_job_id = job_id
        beat.watermark_cleanup_model = model
        beat.image_file = str(output)
        beat.clip_file = str(output)
        item["status"] = "cleaned"
        item["clean_file"] = str(output)
        item["model"] = model
        item["job_id"] = job_id
        stats["cleaned"] += 1
        save_spec(spec, run_dir / "spec.json")
        _write_audit(run_dir, audit_items)

    return stats
