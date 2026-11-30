from __future__ import annotations

import json
from pathlib import Path

from auto_channel import run
from auto_channel.schemas import Beat, VideoSpec


class _Args:
    no_visual_plan = False
    replan = False
    claude_model = None
    claude_timeout = 30
    flow_budget = None


def _config() -> dict:
    return {
        "channel": "ecosdasenzala",
        "target_duration_seconds": 120,
        "lean_mode": False,
        "visual_director": {
            "media_mix": {"stock": 0.0, "still": 0.8, "flow": 0.2},
            "style_card": "cinematic candlelight",
            "unique_image_budget": 1,
        },
    }


def _spec() -> VideoSpec:
    return VideoSpec(
        title="Teste de auditoria no run",
        format="16:9",
        niche="historias",
        sub_niche="vinganca historica",
        target_duration_seconds=120,
        srt_veo_file="narracao.veo.srt",
        beats=[
            Beat(
                order=1,
                beat_type="development",
                text="texto base",
                kind="stock",
                broll_queries=["fallback"],
            )
        ],
    )


def test_run_visual_planning_writes_visual_audit_after_planning(tmp_path, monkeypatch, capsys):
    spec = _spec()
    (tmp_path / "narracao.veo.srt").write_text(
        "1\n00:00:00,000 --> 00:00:05,000\nCena um\n",
        encoding="utf-8",
    )

    def fake_plan_visual_director(spec_arg, *_args, **_kwargs):
        spec_arg.beats = [
            Beat(
                order=1,
                beat_type="development",
                text="master",
                kind="still",
                broll_queries=[],
                image_prompt="colonial hallway",
                start_ms=0,
                end_ms=5000,
            ),
            Beat(
                order=2,
                beat_type="development",
                text="reuse",
                kind="still",
                broll_queries=[],
                clip_ref=1,
                start_ms=5000,
                end_ms=10000,
            ),
        ]
        spec_arg.repair()
        return {
            "shots": 2,
            "batches": 1,
            "avg_dur_s": 5,
            "flow": 0,
            "still": 2,
            "stock": 0,
            "entities": 0,
            "flow_cap": 10,
            "clip_refs": 1,
            "generation_beats": 1,
        }

    monkeypatch.setattr(run, "plan_visual_director", fake_plan_visual_director)

    run._run_visual_planning(_Args(), spec, tmp_path, _config())

    audit_path = tmp_path / "visual_audit.json"
    assert audit_path.exists()
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    assert audit["total_shots"] == 2
    assert audit["clip_refs"] == 1
    assert audit["estimated_nano_banana_images"] == 1
    assert audit["image_budget"] == 1
    out = capsys.readouterr().out
    assert "Nano Banana estimado: 1 imagens" in out
    assert "Orcamento de imagens: ok (1/1, +0)" in out
    authenticity_path = tmp_path / "authenticity_audit.json"
    assert authenticity_path.exists()
    authenticity = json.loads(authenticity_path.read_text(encoding="utf-8"))
    assert authenticity["requires_ai_disclosure"] is True
    assert any(item["id"] == "youtube_ai_use_yes" for item in authenticity["upload_checklist"])


def test_flow_pending_beats_ignore_clip_refs():
    spec = VideoSpec(
        title="Teste flow pending",
        format="16:9",
        niche="historias",
        sub_niche="vinganca",
        target_duration_seconds=120,
        beats=[
            Beat(
                order=1,
                beat_type="development",
                text="master",
                kind="still",
                broll_queries=[],
                image_prompt="master image",
            ),
            Beat(
                order=2,
                beat_type="development",
                text="reuse",
                kind="still",
                broll_queries=[],
                clip_ref=1,
            ),
        ],
    )

    pending = run._flow_pending_beats(spec)

    assert [beat.order for beat in pending] == [1]


def test_visual_budget_gate_aborts_when_config_enforces():
    audit = {
        "image_budget_status": "over",
        "estimated_nano_banana_images": 12,
        "image_budget": 8,
        "image_budget_over_by": 4,
    }
    config = {"visual_director": {"enforce_image_budget": True}}

    try:
        run._enforce_visual_budget_gate(audit, config)
    except SystemExit as exc:
        assert "orcamento visual" in str(exc).lower()
        assert "12/8" in str(exc)
    else:
        raise AssertionError("esperava abortar quando o budget visual estoura")


def test_visual_budget_gate_allows_when_not_enforced():
    audit = {
        "image_budget_status": "over",
        "estimated_nano_banana_images": 12,
        "image_budget": 8,
        "image_budget_over_by": 4,
    }
    config = {"visual_director": {"enforce_image_budget": False}}

    assert run._enforce_visual_budget_gate(audit, config) is None


def test_gate_visual_plan_stops_before_media_generation(tmp_path, monkeypatch):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "narracao.mp3").write_bytes(b"mp3")
    (run_dir / "narracao.veo.srt").write_text(
        "1\n00:00:00,000 --> 00:00:05,000\nCena um\n",
        encoding="utf-8",
    )
    spec = VideoSpec(
        title="Teste gate visual",
        format="16:9",
        niche="historias",
        sub_niche="vinganca",
        target_duration_seconds=120,
        audio_file="narracao.mp3",
        srt_veo_file="narracao.veo.srt",
        beats=[
            Beat(
                order=1,
                beat_type="development",
                text="Cena um",
                kind="stock",
                broll_queries=["colonial corridor"],
            )
        ],
    )
    run.save_spec(spec, run_dir / "spec.json")

    calls = {"visual": 0}

    def fake_visual_planning(args, spec_arg, run_dir_arg, config_arg):
        calls["visual"] += 1
        assert args.gate_visual_plan is True
        assert run_dir_arg == run_dir

    def fail_after_visual(*_args, **_kwargs):
        raise AssertionError("o gate visual deveria parar antes de gerar midia")

    monkeypatch.setattr(run, "_load_env_file", lambda: None)
    monkeypatch.setattr(run, "load_channel_config", lambda _ch: _config())
    monkeypatch.setattr(run, "_run_visual_planning", fake_visual_planning)
    monkeypatch.setattr(run, "resolve_broll", fail_after_visual)
    monkeypatch.setattr(run, "assemble", fail_after_visual)

    rc = run.main([
        "--channel", "ecosdasenzala",
        "--from-spec", str(run_dir / "spec.json"),
        "--no-overlays",
        "--gate-visual-plan",
    ])

    assert rc == 0
    assert calls["visual"] == 1
