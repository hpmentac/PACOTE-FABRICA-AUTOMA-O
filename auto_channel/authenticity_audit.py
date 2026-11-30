from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

try:
    from .schemas import VideoSpec, load_spec
    from .visual_audit import audit_spec
except ImportError:  # pragma: no cover
    from auto_channel.schemas import VideoSpec, load_spec
    from auto_channel.visual_audit import audit_spec


POLICY_SOURCES = [
    "https://support.google.com/youtube/answer/14328491",
    "https://support.google.com/youtube/answer/1311392",
]


def _ratio(part: int | float, total: int | float) -> float:
    return round(float(part) / float(total), 3) if total else 0.0


def _auth_config(config: dict[str, Any] | None) -> dict[str, Any]:
    return dict((config or {}).get("authenticity") or {})


def _requires_ai_disclosure(config: dict[str, Any] | None, visual_audit: dict[str, Any]) -> bool:
    auth = _auth_config(config)
    if "requires_ai_disclosure" in auth:
        return bool(auth.get("requires_ai_disclosure"))
    generated = int(visual_audit.get("estimated_nano_banana_images") or 0)
    veo = int(visual_audit.get("estimated_veo_clips") or 0)
    return generated > 0 or veo > 0


def audit_authenticity(
    spec: VideoSpec,
    config: dict[str, Any] | None = None,
    visual_audit: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a local YouTube authenticity/disclosure checklist.

    This is not a policy verdict. It turns the current plan into measurable
    signals so the upload flow does not rely on memory or vibes.
    """
    visual = dict(visual_audit or audit_spec(spec))
    auth = _auth_config(config)
    total = int(visual.get("total_shots") or len(spec.beats) or 0)
    words = int(spec.word_count or 0)
    minutes = max(1.0, float(spec.target_duration_seconds or 0) / 60.0)
    words_per_minute = round(words / minutes, 1)
    clip_ref_ratio = float(visual.get("clip_ref_ratio") or 0)
    stock_ratio = _ratio(int(visual.get("new_stock_beats") or 0), total)
    generated_ratio = _ratio(
        int(visual.get("new_still_beats") or 0) + int(visual.get("new_flow_beats") or 0),
        total,
    )

    min_wpm = float(auth.get("min_narrative_words_per_minute", 80))
    max_clip_ref_ratio = float(auth.get("max_clip_ref_ratio", 0.65))
    max_stock_ratio = float(auth.get("max_stock_ratio", 0.70))

    issues: list[dict[str, Any]] = []
    if words_per_minute < min_wpm:
        issues.append({
            "id": "low_narrative_density",
            "severity": "warn",
            "message": (
                f"Narracao curta para a duracao alvo ({words_per_minute} wpm). "
                "Pode parecer slideshow/template com pouco valor original."
            ),
        })
    if clip_ref_ratio > max_clip_ref_ratio:
        issues.append({
            "id": "high_visual_reuse",
            "severity": "warn",
            "message": (
                f"Reuso visual alto ({round(clip_ref_ratio * 100, 1)}%). "
                "Revise se os masters nao deixam o video repetitivo."
            ),
        })
    if stock_ratio > max_stock_ratio:
        issues.append({
            "id": "high_stock_ratio",
            "severity": "warn",
            "message": (
                f"Stock alto ({round(stock_ratio * 100, 1)}%). Garanta narracao/comentario "
                "original e montagem transformativa."
            ),
        })

    requires_disclosure = _requires_ai_disclosure(config, visual)
    checklist = [
        {
            "id": "youtube_ai_use_yes",
            "required": requires_disclosure,
            "label": "Marcar uso de IA: SIM" if requires_disclosure else "Marcar uso de IA: nao necessario",
            "reason": (
                "Ha imagens/videos realistas gerados por IA no plano visual."
                if requires_disclosure else
                "A auditoria nao encontrou cenas geradas por IA no plano visual."
            ),
        },
        {
            "id": "description_disclosure",
            "required": requires_disclosure,
            "label": "Incluir aviso curto de dramatizacao/IA na descricao",
            "reason": "Ajuda o espectador a entender que cenas historicas sao reconstituicoes visuais.",
        },
        {
            "id": "original_storyline",
            "required": True,
            "label": "Confirmar que roteiro/narracao sao originais e especificos deste video",
            "reason": "Mitiga risco de conteudo produzido em massa com molde repetido.",
        },
    ]

    status = "warn" if issues else "ok"
    return {
        "title": spec.title,
        "status": status,
        "requires_ai_disclosure": requires_disclosure,
        "words": words,
        "words_per_target_minute": words_per_minute,
        "clip_ref_ratio": clip_ref_ratio,
        "stock_ratio": stock_ratio,
        "generated_visual_ratio": generated_ratio,
        "issues": issues,
        "upload_checklist": checklist,
        "policy_sources": POLICY_SOURCES,
    }


def format_authenticity_audit(audit: dict[str, Any]) -> str:
    lines = [
        "Auditoria de autenticidade",
        f"Titulo: {audit.get('title') or '(sem titulo)'}",
        f"Status: {audit.get('status', 'ok')}",
        (
            "IA realista/sintetica: "
            f"{'exige declaracao' if audit.get('requires_ai_disclosure') else 'nao detectada'}"
        ),
        f"Densidade narrativa: {audit.get('words_per_target_minute', 0)} palavras/min alvo",
        f"Reuso visual: {round(float(audit.get('clip_ref_ratio') or 0) * 100, 1)}%",
        f"Stock novo: {round(float(audit.get('stock_ratio') or 0) * 100, 1)}%",
    ]
    for issue in audit.get("issues") or []:
        lines.append(f"Atenção: {issue.get('message')}")
    for item in audit.get("upload_checklist") or []:
        if item.get("required"):
            lines.append(f"Checklist: {item.get('label')}")
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Audita sinais de autenticidade/IA de um spec.json sem chamar IA ou YouTube."
    )
    parser.add_argument("spec", type=Path, help="caminho para spec.json")
    parser.add_argument("--json", action="store_true", help="imprime JSON em vez do resumo humano")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    spec = load_spec(args.spec)
    visual = audit_spec(spec)
    audit = audit_authenticity(spec, {}, visual)
    if args.json:
        print(json.dumps(audit, ensure_ascii=False, indent=2))
    else:
        print(format_authenticity_audit(audit))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
