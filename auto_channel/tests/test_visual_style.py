import json

import auto_channel.visual_director as vd
from auto_channel.schemas import VideoSpec
from auto_channel.visual_style import resolve_visual_style


def _config() -> dict:
    return {
        "channel": "Canal Teste",
        "slug": "canal_teste",
        "niche": "teste",
        "sub_niche": "visual",
        "language": "pt-BR",
        "broll": {"base_queries": []},
        "visual_director": {
            "style_card": "OLD PHOTOREALISTIC STYLE CARD",
            "media_mix": {"stock": 0.0, "still": 0.8, "flow": 0.2},
            "allow_scene_text": False,
            "audio_policy": "ambient_only",
        },
    }


def _spec() -> VideoSpec:
    return VideoSpec.from_dict({
        "title": "Teste de estilo",
        "format": "16:9",
        "niche": "teste",
        "sub_niche": "visual",
        "target_duration_seconds": 60,
        "beats": [{
            "order": 1,
            "beat_type": "development",
            "text": "Uma cena de teste",
            "kind": "stock",
            "broll_queries": ["test scene"],
        }],
    })


def _blocks() -> list[vd.VisualBlock]:
    return [vd.VisualBlock(1, 0, 8000, "Uma cena de teste", [1])]


def _custom_skill() -> str:
    return """---
name: skill-visual-canal-teste
description: Estilo cartunizado fixo do canal de teste.
---

# Estilo cartunizado

## Ancora do estilo

hand-drawn 2D editorial cartoon, bold ink outlines, flat warm colors, paper texture

## Imagens

Todas as imagens devem manter desenho 2D e jamais parecer fotografia ou live action.

## Videos

Preserve os mesmos contornos, paleta e design dos personagens durante todo o movimento.
"""


def _write_binding(data_dir, *, active: bool) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "canal_teste.json").write_text(
        json.dumps({"schema_version": 1, "active": active}),
        encoding="utf-8",
    )


def test_sem_cadastro_usa_padrao(tmp_path):
    selected = resolve_visual_style(_config(), data_dir=tmp_path)

    assert selected.status == "default"
    assert selected.slug == "canal_teste"
    assert selected.body == ""
    assert selected.warning == ""


def test_skill_valida_e_ativa_substitui_estilo_padrao(tmp_path):
    _write_binding(tmp_path, active=True)
    (tmp_path / "canal_teste.md").write_text(_custom_skill(), encoding="utf-8")

    selected = resolve_visual_style(_config(), data_dir=tmp_path)

    assert selected.status == "custom"
    assert "hand-drawn 2D editorial cartoon" in selected.body
    assert "hand-drawn 2D editorial cartoon" in selected.anchor
    assert "name: skill-visual" not in selected.body


def test_skill_desativada_fica_guardada_mas_usa_padrao(tmp_path):
    _write_binding(tmp_path, active=False)
    skill_path = tmp_path / "canal_teste.md"
    skill_path.write_text(_custom_skill(), encoding="utf-8")

    selected = resolve_visual_style(_config(), data_dir=tmp_path)

    assert selected.status == "default"
    assert skill_path.exists()
    assert selected.skill_path == skill_path


def test_skill_ativa_ausente_faz_fallback_invalido(tmp_path):
    _write_binding(tmp_path, active=True)

    selected = resolve_visual_style(_config(), data_dir=tmp_path)

    assert selected.status == "invalid"
    assert selected.body == ""
    assert "não encontrada" in selected.warning


def test_skill_ativa_curta_faz_fallback_invalido(tmp_path):
    _write_binding(tmp_path, active=True)
    (tmp_path / "canal_teste.md").write_text("curta", encoding="utf-8")

    selected = resolve_visual_style(_config(), data_dir=tmp_path)

    assert selected.status == "invalid"
    assert "muito curta" in selected.warning


def test_slug_fallback_e_normalizado(tmp_path):
    cfg = _config()
    cfg.pop("slug")
    cfg["channel"] = "Canal Árvore & Ação"

    selected = resolve_visual_style(cfg, data_dir=tmp_path)

    assert selected.slug == "canal_arvore_acao"


def test_prompt_padrao_preserva_style_card_atual(tmp_path):
    selected = resolve_visual_style(_config(), data_dir=tmp_path)

    prompt = vd.build_visual_director_prompt(
        _spec(), _config(), _blocks(), batch_no=1, total_batches=1,
        visual_style=selected,
    )

    assert "CAMADA DE ESTILO VISUAL ATIVA" in prompt
    assert "OLD PHOTOREALISTIC STYLE CARD" in prompt
    assert "PADRAO DO CANAL" in prompt


def test_prompt_custom_ignora_style_card_antigo_e_cobre_imagem_e_video(tmp_path):
    _write_binding(tmp_path, active=True)
    (tmp_path / "canal_teste.md").write_text(_custom_skill(), encoding="utf-8")
    selected = resolve_visual_style(_config(), data_dir=tmp_path)

    prompt = vd.build_visual_director_prompt(
        _spec(), _config(), _blocks(), batch_no=1, total_batches=1,
        visual_style=selected,
    )

    assert "hand-drawn 2D editorial cartoon" in prompt
    assert "OLD PHOTOREALISTIC STYLE CARD" not in prompt
    assert "TODO image_prompt" in prompt
    assert "TODO video_prompt" in prompt


def test_prompt_custom_invalido_cai_no_style_card_atual(tmp_path):
    _write_binding(tmp_path, active=True)
    selected = resolve_visual_style(_config(), data_dir=tmp_path)

    prompt = vd.build_visual_director_prompt(
        _spec(), _config(), _blocks(), batch_no=1, total_batches=1,
        visual_style=selected,
    )

    assert selected.status == "invalid"
    assert "OLD PHOTOREALISTIC STYLE CARD" in prompt


def test_trava_custom_e_anexada_aos_prompts_gerados(tmp_path):
    _write_binding(tmp_path, active=True)
    (tmp_path / "canal_teste.md").write_text(_custom_skill(), encoding="utf-8")
    selected = resolve_visual_style(_config(), data_dir=tmp_path)
    spec = _spec()

    vd.apply_visual_director_plan(
        spec,
        _blocks(),
        {"entities": [], "items": [{
            "block": 1,
            "kind": "flow",
            "image_prompt": "medium shot of a family",
            "video_prompt": "slow push in as they walk",
            "motion": "push_in",
            "role": "emphasis",
        }]},
        flow_cap=1,
    )
    changed = vd.apply_custom_visual_style_lock(spec.beats, selected)

    assert changed == 1
    assert "hand-drawn 2D editorial cartoon" in spec.beats[0].image_prompt
    assert "hand-drawn 2D editorial cartoon" in spec.beats[0].video_prompt
    assert "Preserve the exact custom visual style" in spec.beats[0].video_prompt


def test_pipeline_resolve_custom_uma_vez_e_trava_resultado(monkeypatch, tmp_path):
    _write_binding(tmp_path, active=True)
    (tmp_path / "canal_teste.md").write_text(_custom_skill(), encoding="utf-8")
    selected = resolve_visual_style(_config(), data_dir=tmp_path)
    resolve_calls = []
    prompts = []

    def fake_resolve(config):
        resolve_calls.append(config)
        return selected

    def fake_run(prompt, *, build_fn, **kwargs):
        prompts.append(prompt)
        return build_fn({"entities": [], "items": [{
            "block": 1,
            "kind": "flow",
            "image_prompt": "medium shot of a family",
            "video_prompt": "slow push in as they walk",
            "motion": "push_in",
            "role": "emphasis",
        }]})

    monkeypatch.setattr(vd, "resolve_visual_style", fake_resolve)
    monkeypatch.setattr(vd, "run_claude_json", fake_run)
    spec = _spec()
    stats = vd.plan_visual_director(
        spec,
        _config(),
        """1
00:00:00,000 --> 00:00:08,000
Uma cena de teste
""",
        flow_budget=1,
    )

    assert len(resolve_calls) == 1
    assert len(prompts) == 1
    assert "OLD PHOTOREALISTIC STYLE CARD" not in prompts[0]
    assert stats["custom_style_locked"] == 1
    assert "hand-drawn 2D editorial cartoon" in spec.beats[0].image_prompt
    assert "hand-drawn 2D editorial cartoon" in spec.beats[0].video_prompt
