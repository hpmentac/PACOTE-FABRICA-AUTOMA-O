from __future__ import annotations

from auto_channel.authenticity_audit import audit_authenticity, format_authenticity_audit
from auto_channel.schemas import VideoSpec
from auto_channel.visual_audit import audit_spec


def _spec() -> VideoSpec:
    return VideoSpec.from_dict({
        "title": "A Costureira que Escondeu a Prova na Barra do Vestido",
        "format": "16:9",
        "niche": "historias",
        "sub_niche": "vinganca historica",
        "target_duration_seconds": 360,
        "beats": [
            {
                "order": 1,
                "beat_type": "development",
                "text": " ".join(["narração original"] * 120),
                "kind": "still",
                "image_prompt": "photorealistic colonial kitchen at night",
                "start_ms": 0,
                "end_ms": 8000,
            },
            {
                "order": 2,
                "beat_type": "development",
                "text": " ".join(["conflito narrativo"] * 120),
                "kind": "flow",
                "image_prompt": "photorealistic evidence on wooden table",
                "video_prompt": "slow push in",
                "start_ms": 8000,
                "end_ms": 16000,
            },
            {
                "order": 3,
                "beat_type": "development",
                "text": " ".join(["retorno visual"] * 120),
                "kind": "still",
                "clip_ref": 1,
                "start_ms": 16000,
                "end_ms": 24000,
            },
        ],
    })


def test_authenticity_audit_requires_ai_disclosure_for_generated_realistic_visuals():
    spec = _spec()
    visual = audit_spec(spec, image_budget=110)

    audit = audit_authenticity(spec, {}, visual)
    text = format_authenticity_audit(audit)

    assert audit["requires_ai_disclosure"] is True
    assert audit["status"] == "ok"
    assert any(item["id"] == "youtube_ai_use_yes" for item in audit["upload_checklist"])
    assert "Marcar uso de IA: SIM" in text


def test_authenticity_audit_warns_on_mass_template_signals():
    spec = VideoSpec.from_dict({
        "title": "Historia 001",
        "format": "16:9",
        "niche": "historias",
        "sub_niche": "vinganca",
        "target_duration_seconds": 1800,
        "beats": [
            {
                "order": 1,
                "beat_type": "development",
                "text": "curto demais",
                "kind": "still",
                "image_prompt": "same template image",
                "start_ms": 0,
                "end_ms": 8000,
            },
            {
                "order": 2,
                "beat_type": "development",
                "text": "curto demais",
                "kind": "still",
                "clip_ref": 1,
                "start_ms": 8000,
                "end_ms": 16000,
            },
            {
                "order": 3,
                "beat_type": "development",
                "text": "curto demais",
                "kind": "still",
                "clip_ref": 1,
                "start_ms": 16000,
                "end_ms": 24000,
            },
        ],
    })
    visual = audit_spec(spec, image_budget=110)

    audit = audit_authenticity(spec, {}, visual)

    assert audit["status"] == "warn"
    ids = {issue["id"] for issue in audit["issues"]}
    assert "low_narrative_density" in ids
    assert "high_visual_reuse" in ids
