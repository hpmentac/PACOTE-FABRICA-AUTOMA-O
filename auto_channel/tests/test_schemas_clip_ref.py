from __future__ import annotations

import pytest

from auto_channel.schemas import SpecValidationError, VideoSpec


def _spec_with_ref(ref: int) -> VideoSpec:
    return VideoSpec.from_dict({
        "title": "Teste clip ref",
        "format": "16:9",
        "niche": "historias",
        "sub_niche": "vinganca",
        "target_duration_seconds": 60,
        "beats": [
            {
                "order": 1,
                "beat_type": "development",
                "text": "master",
                "kind": "still",
                "image_prompt": "master image",
            },
            {
                "order": 2,
                "beat_type": "development",
                "text": "reuse",
                "kind": "still",
                "clip_ref": ref,
            },
        ],
    })


def test_validate_rejects_missing_clip_ref_target():
    spec = _spec_with_ref(99)

    with pytest.raises(SpecValidationError, match="unknown clip_ref"):
        spec.validate()


def test_validate_rejects_forward_clip_ref():
    spec = VideoSpec.from_dict({
        "title": "Teste clip ref",
        "format": "16:9",
        "niche": "historias",
        "sub_niche": "vinganca",
        "target_duration_seconds": 60,
        "beats": [
            {
                "order": 1,
                "beat_type": "development",
                "text": "reuse cedo demais",
                "kind": "still",
                "clip_ref": 2,
            },
            {
                "order": 2,
                "beat_type": "development",
                "text": "master atrasado",
                "kind": "still",
                "image_prompt": "late master image",
            },
        ],
    })

    with pytest.raises(SpecValidationError, match="must reference an earlier beat"):
        spec.validate()
