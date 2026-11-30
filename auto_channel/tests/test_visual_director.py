import auto_channel.visual_director as vd
from auto_channel.schemas import Beat, VideoSpec


def _spec():
    return VideoSpec.from_dict({
        "title": "teste visual director",
        "format": "16:9",
        "niche": "automotivo",
        "sub_niche": "caminhoes",
        "target_duration_seconds": 120,
        "beats": [
            {"order": 1, "beat_type": "development", "text": "texto base", "kind": "stock", "broll_queries": ["q"]}
        ],
    })


def _cfg():
    return {
        "channel": "X",
        "niche": "n",
        "sub_niche": "s",
        "language": "pt-BR",
        "claude_model": "m",
        "broll": {"base_queries": ["semi truck highway"]},
        "flow": {"visual_style": "fallback style"},
        "visual_director": {
            "enabled": True,
            "style_card": "LOCKED STYLE CARD",
            "media_mix": {"stock": 0.5, "still": 0.35, "flow": 0.15},
            "allow_scene_text": False,
            "audio_policy": "ambient_only",
        },
    }


def test_parse_srt_veo_blocks():
    srt = """1
00:00:00,000 --> 00:00:07,500
Primeiro bloco

2
00:00:07,500 --> 00:00:15,000
Segundo bloco
"""
    blocks = vd.parse_srt_veo_blocks(srt)
    assert len(blocks) == 2
    assert blocks[0].start_ms == 0
    assert blocks[1].end_ms == 15000
    assert blocks[0].text == "Primeiro bloco"


def test_merge_short_trailing_block_into_previous():
    blocks = [
        vd.VisualBlock(1, 0, 7600, "um bloco longo", [1]),
        vd.VisualBlock(2, 7660, 8500, "curto", [2]),
    ]
    merged = vd.merge_short_blocks(blocks, min_ms=2500)
    assert len(merged) == 1
    assert merged[0].text == "um bloco longo curto"
    assert merged[0].end_ms == 8500
    assert merged[0].source_indices == [1, 2]


def test_visual_director_single_batch_mockado(monkeypatch):
    spec = _spec()
    prompts = []
    labels = []
    srt = """1
00:00:00,000 --> 00:00:05,000
Um caminhao sobe a serra

2
00:00:05,000 --> 00:00:10,000
O motor precisa de torque
"""

    def fake_run(prompt, *, build_fn, label, **kw):
        prompts.append(prompt)
        labels.append(label)
        return build_fn({"entities": [{"id": "truck", "type": "subject", "description": "fixed"}], "items": [
            {"block": 1, "kind": "stock", "broll_queries": ["semi truck mountain highway"], "motion": "hold", "role": "establish"},
            {"block": 2, "kind": "flow", "image_prompt": "cinematic diesel engine cutaway", "video_prompt": "slow push in, torque moves through gears", "motion": "push_in", "role": "detail"},
        ]})

    monkeypatch.setattr(vd, "run_claude_json", fake_run)
    stats = vd.plan_visual_director(spec, _cfg(), srt, flow_budget=10)
    assert labels == ["visual_director_1"]
    assert "LOCKED STYLE CARD" in prompts[0]
    assert stats["shots"] == 2
    assert stats["stock"] == 1
    assert stats["flow"] == 1
    assert spec.beats[0].start_ms == 0
    assert spec.beats[0].end_ms == spec.beats[1].start_ms
    assert spec.visual_entities[0].eid == "truck"


def test_visual_director_accepts_clip_ref_reuse_items(monkeypatch):
    spec = _spec()
    srt = """1
00:00:00,000 --> 00:00:05,000
A casa grande aparece pela primeira vez

2
00:00:05,000 --> 00:00:10,000
A narrativa volta para o mesmo corredor
"""

    def fake_run(prompt, *, build_fn, label, **kw):
        return build_fn({"entities": [], "items": [
            {"block": 1, "kind": "still", "image_prompt": "colonial mansion hallway at night", "motion": "ken_burns", "role": "establish"},
            {"block": 2, "clip_ref": 1, "motion": "pan", "role": "detail"},
        ]})

    monkeypatch.setattr(vd, "run_claude_json", fake_run)
    stats = vd.plan_visual_director(spec, _cfg(), srt, flow_budget=10)

    assert stats["shots"] == 2
    assert stats["clip_refs"] == 1
    assert spec.beats[1].clip_ref == 1
    assert spec.beats[1].kind == "still"
    assert spec.beats[1].image_prompt == ""


def test_visual_director_auto_converts_reuse_key_repeats_to_clip_ref(monkeypatch):
    spec = _spec()
    srt = """1
00:00:00,000 --> 00:00:05,000
O corredor da casa grande aparece

2
00:00:05,000 --> 00:00:10,000
Ela volta ao mesmo corredor em silencio

3
00:00:10,000 --> 00:00:15,000
A prova surge na mesa
"""

    def fake_run(prompt, *, build_fn, label, **kw):
        return build_fn({"entities": [], "items": [
            {"block": 1, "kind": "still", "reuse_key": "hallway", "image_prompt": "colonial hallway first shot", "motion": "ken_burns", "role": "establish"},
            {"block": 2, "kind": "still", "reuse_key": "hallway", "image_prompt": "colonial hallway second generated shot", "motion": "pan", "role": "detail"},
            {"block": 3, "kind": "still", "reuse_key": "evidence_table", "image_prompt": "evidence on wooden table", "motion": "push_in", "role": "emphasis"},
        ]})

    monkeypatch.setattr(vd, "run_claude_json", fake_run)
    stats = vd.plan_visual_director(spec, _cfg(), srt, flow_budget=10)

    assert stats["clip_refs"] == 1
    assert stats["auto_clip_refs"] == 1
    assert stats["generation_beats"] == 2
    assert spec.beats[1].clip_ref == 1
    assert spec.beats[1].image_prompt == ""
    assert spec.beats[2].clip_ref is None


def test_visual_director_prompt_includes_unique_image_budget():
    spec = _spec()
    config = _cfg()
    config["visual_director"]["unique_image_budget"] = 4
    blocks = [
        vd.VisualBlock(i, (i - 1) * 5000, i * 5000, f"bloco {i}", [i])
        for i in range(1, 11)
    ]

    prompt = vd.build_visual_director_prompt(
        spec,
        config,
        blocks,
        batch_no=1,
        total_batches=1,
    )

    assert "ORCAMENTO DE IMAGENS UNICAS" in prompt
    assert "no maximo 4" in prompt
    assert "6 bloco(s)" in prompt


def test_visual_director_enforces_unique_image_budget_with_clip_refs(monkeypatch):
    spec = _spec()
    config = _cfg()
    config["visual_director"]["unique_image_budget"] = 2
    srt = """1
00:00:00,000 --> 00:00:05,000
A senzala aparece em silencio

2
00:00:05,000 --> 00:00:10,000
Ela observa a porta da cozinha

3
00:00:10,000 --> 00:00:15,000
O bilhete fica escondido na manga

4
00:00:15,000 --> 00:00:20,000
A prova muda tudo naquela noite

5
00:00:20,000 --> 00:00:25,000
O corredor volta a ficar vazio
"""

    def fake_run(prompt, *, build_fn, label, **kw):
        return build_fn({"entities": [], "items": [
            {"block": 1, "kind": "still", "image_prompt": "slave quarters at night", "motion": "ken_burns", "role": "establish"},
            {"block": 2, "kind": "still", "image_prompt": "kitchen doorway tense detail", "motion": "pan", "role": "detail"},
            {"block": 3, "kind": "still", "image_prompt": "hidden note in sleeve", "motion": "push_in", "role": "detail"},
            {"block": 4, "kind": "still", "image_prompt": "dramatic evidence reveal", "motion": "push_in", "role": "emphasis"},
            {"block": 5, "kind": "still", "image_prompt": "empty colonial corridor", "motion": "pan", "role": "detail"},
        ]})

    monkeypatch.setattr(vd, "run_claude_json", fake_run)
    stats = vd.plan_visual_director(spec, config, srt, flow_budget=10)

    generated = [b for b in spec.beats if b.clip_ref is None and b.kind in {"still", "flow"}]
    assert len(generated) == 2
    assert stats["image_budget_converted_to_clip_ref"] == 3
    assert stats["clip_refs"] == 3
    assert stats["generation_beats"] == 2
    assert all(b.clip_ref is None or b.clip_ref < b.order for b in spec.beats)
    assert all(not b.image_prompt for b in spec.beats if b.clip_ref is not None)


def test_visual_director_batches_75_and_carries_last3(monkeypatch):
    spec = _spec()
    prompts = []
    labels = []
    blocks = []
    for i in range(76):
        blocks.append(f"{i+1}\n00:00:{i:02d},000 --> 00:00:{i:02d},900\ntexto {i+1}")
    srt = "\n\n".join(blocks)

    def fake_run(prompt, *, build_fn, label, **kw):
        prompts.append((label, prompt))
        labels.append(label)
        if label == "visual_director_1":
            items = [
                {"block": i, "kind": "still", "image_prompt": f"image {i}", "motion": "ken_burns", "role": "detail"}
                for i in range(1, 76)
            ]
        else:
            # continuidade nova: TEXTO CRU dos ultimos blocks do lote anterior
            # (nao mais os image_prompt planejados)
            assert "texto 73" in prompt and "texto 75" in prompt
            items = [{"block": 76, "kind": "stock", "broll_queries": ["truck dashboard"], "motion": "hold", "role": "detail"}]
        return build_fn({"entities": [], "items": items})

    monkeypatch.setattr(vd, "run_claude_json", fake_run)
    stats = vd.plan_visual_director(spec, _cfg(), srt, batch=75, short_block_ms=0, flow_budget=10, max_workers=1)
    assert sorted(labels) == ["visual_director_1", "visual_director_2"]
    assert len(prompts) == 2
    assert stats["batches"] == 2
    assert stats["shots"] == 76
    assert [b.order for b in spec.beats] == list(range(1, 77))


def test_cap_flow_beats_converte_excedente_em_still():
    beats = [
        Beat(order=i, beat_type="development", text="t", broll_queries=[], kind="flow",
             image_prompt="img", video_prompt="vid")
        for i in range(1, 11)
    ]
    converted = vd._cap_flow_beats(beats, 3)
    assert converted == 7
    assert sum(1 for b in beats if b.kind == "flow") == 3
    assert sum(1 for b in beats if b.kind == "still") == 7
    assert all(b.video_prompt == "" for b in beats if b.kind == "still")
