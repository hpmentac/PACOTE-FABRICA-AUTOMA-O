from __future__ import annotations

from auto_channel.schemas import VideoSpec
from auto_channel.visual_audit import audit_spec, format_audit


def _spec() -> VideoSpec:
    return VideoSpec.from_dict({
        "title": "Auditoria visual",
        "format": "16:9",
        "niche": "historias",
        "sub_niche": "vinganca historica",
        "target_duration_seconds": 180,
        "beats": [
            {
                "order": 1,
                "beat_type": "development",
                "text": "A casa aparece.",
                "kind": "still",
                "image_prompt": "colonial house at night",
                "start_ms": 0,
                "end_ms": 5000,
            },
            {
                "order": 2,
                "beat_type": "development",
                "text": "O mesmo corredor volta.",
                "kind": "still",
                "clip_ref": 1,
                "start_ms": 5000,
                "end_ms": 10000,
            },
            {
                "order": 3,
                "beat_type": "development",
                "text": "A prova aparece.",
                "kind": "flow",
                "image_prompt": "evidence on wooden table",
                "video_prompt": "slow push in",
                "start_ms": 10000,
                "end_ms": 18000,
            },
            {
                "order": 4,
                "beat_type": "development",
                "text": "A estrada real surge.",
                "kind": "stock",
                "broll_queries": ["dirt road sunrise", "colonial road"],
                "start_ms": 18000,
                "end_ms": 24000,
            },
            {
                "order": 5,
                "beat_type": "development",
                "text": "Prompt duplicado sem clip_ref.",
                "kind": "still",
                "image_prompt": "evidence on wooden table",
                "start_ms": 24000,
                "end_ms": 30000,
            },
        ],
    })


def test_audit_spec_counts_true_visual_generation_cost():
    audit = audit_spec(_spec())

    assert audit["total_shots"] == 5
    assert audit["clip_refs"] == 1
    assert audit["generation_beats"] == 4
    assert audit["new_still_beats"] == 2
    assert audit["new_flow_beats"] == 1
    assert audit["new_stock_beats"] == 1
    assert audit["unique_image_prompts"] == 2
    assert audit["estimated_nano_banana_images"] == 2
    assert audit["estimated_veo_clips"] == 1
    assert audit["duplicate_image_prompt_groups"][0]["orders"] == [3, 5]
    assert audit["clip_ref_ratio"] == 0.2


def test_audit_flags_when_unique_images_exceed_budget():
    audit = audit_spec(_spec(), image_budget=1)
    text = format_audit(audit)

    assert audit["image_budget"] == 1
    assert audit["image_budget_status"] == "over"
    assert audit["image_budget_over_by"] == 1
    assert "Orcamento de imagens: acima (2/1, +1)" in text


def test_format_audit_is_human_readable():
    text = format_audit(audit_spec(_spec()))

    assert "Cenas totais: 5" in text
    assert "Mídia nova: 4" in text
    assert "Nano Banana estimado: 2 imagens" in text
    assert "Veo estimado: 1 clipes" in text
    assert "Duplicações exatas de prompt: 1 grupo" in text
