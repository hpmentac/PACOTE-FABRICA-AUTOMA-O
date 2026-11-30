"""Pack de motion graphics de ÉPOCA (canal de drama histórico).

O canal de drama estava herdando o pack de explainer neon do Fatos Mecânicos
(StatOverlay/ProcessOverlay/CompareOverlay) — 41 infográficos corporativos num
drama de vingança do século 19 (tonalmente catastrófico). Estes testes travam:

1. o GATE por-canal (`overlays.style`) que escolhe o planner;
2. a REDE DE SEGURANÇA do planner de época — mesmo que o Claude devolva um
   StatOverlay, o validador só deixa passar PeriodCard com variante válida,
   capado em N. Nenhum infográfico sobrevive, por construção.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from auto_channel.plan_overlays import (
    overlay_style,
    _validate_period_overlays,
    plan_overlays_auto,
    PERIOD_COMPOSITION,
    PERIOD_VARIANTS,
)


# ── GATE por-canal ────────────────────────────────────────────────────────────
def test_overlay_style_default_e_explainer():
    # canal sem config de overlay => mantém o comportamento antigo (Fatos Mecânicos)
    assert overlay_style({}) == "explainer"


def test_overlay_style_period():
    assert overlay_style({"overlays": {"style": "period"}}) == "period"


def test_overlay_style_none_case_insensitive():
    assert overlay_style({"overlays": {"style": "NONE"}}) == "none"


def test_overlay_style_desconhecido_cai_no_default():
    assert overlay_style({"overlays": {"style": "cyberpunk"}}) == "explainer"


# ── REDE DE SEGURANÇA do validador de época ──────────────────────────────────
def test_descarta_qualquer_coisa_que_nao_seja_periodcard():
    raw = {"overlays": [
        {"trigger_phrase": "40 corpos", "composition": "StatOverlay", "props": {"value": 40, "unit": "corpos"}},
        {"trigger_phrase": "cura da carne", "composition": "ProcessOverlay", "props": {"steps": ["a", "b"]}},
        {"trigger_phrase": "vale do paraiba", "composition": "PeriodCard",
         "props": {"variant": "open", "title": "Ecos da Senzala", "subtitle": "Vale do Paraíba, 1888"}},
    ]}
    out = _validate_period_overlays(raw)
    assert len(out) == 1
    assert out[0]["composition"] == PERIOD_COMPOSITION
    assert out[0]["props"]["variant"] == "open"


def test_variante_invalida_e_descartada():
    raw = {"overlays": [
        {"trigger_phrase": "x", "props": {"variant": "stat"}},           # variante inválida -> fora
        {"trigger_phrase": "a terra devolve", "props": {"variant": "moral", "title": "a terra devolve o que enterram"}},
    ]}
    out = _validate_period_overlays(raw)
    assert [o["props"]["variant"] for o in out] == ["moral"]


def test_variante_aceita_todas_as_validas():
    raw = {"overlays": [
        {"trigger_phrase": "abre", "props": {"variant": v, "title": v}}
        for v in PERIOD_VARIANTS
    ]}
    out = _validate_period_overlays(raw)
    assert {o["props"]["variant"] for o in out} == set(PERIOD_VARIANTS)


def test_capa_a_contagem():
    raw = {"overlays": [
        {"trigger_phrase": f"trecho {i}", "props": {"variant": "act", "title": str(i)}}
        for i in range(12)
    ]}
    out = _validate_period_overlays(raw, max_count=6)
    assert len(out) == 6


def test_forca_composition_periodcard_mesmo_com_label_errado():
    # Claude rotula errado mas manda variante válida -> tratamos como PeriodCard
    raw = {"overlays": [
        {"trigger_phrase": "a ceia", "composition": "TitleOverlay",
         "props": {"variant": "act", "title": "A Ceia de Natal"}},
    ]}
    out = _validate_period_overlays(raw)
    assert out[0]["composition"] == PERIOD_COMPOSITION


def test_sem_periodcard_valido_levanta():
    with pytest.raises(ValueError):
        _validate_period_overlays({"overlays": [
            {"trigger_phrase": "x", "composition": "StatOverlay", "props": {"value": 1}},
        ]})


# ── DISPATCHER ────────────────────────────────────────────────────────────────
def test_auto_style_none_nao_chama_claude(monkeypatch, tmp_path):
    import auto_channel.plan_overlays as mod
    chamadas = {"explainer": 0, "period": 0}
    monkeypatch.setattr(mod, "plan_overlays",
                        lambda *a, **k: chamadas.__setitem__("explainer", chamadas["explainer"] + 1) or [])
    monkeypatch.setattr(mod, "plan_period_overlays",
                        lambda *a, **k: chamadas.__setitem__("period", chamadas["period"] + 1) or [])
    spec = SimpleNamespace(srt_file="narracao.srt", script_text="", title="t")
    out = plan_overlays_auto(spec, tmp_path, {"overlays": {"style": "none"}})
    assert out == []
    assert chamadas == {"explainer": 0, "period": 0}


def test_auto_style_period_chama_planner_de_epoca(monkeypatch, tmp_path):
    import auto_channel.plan_overlays as mod
    chamadas = {"explainer": 0, "period": 0}
    monkeypatch.setattr(mod, "plan_overlays",
                        lambda *a, **k: chamadas.__setitem__("explainer", chamadas["explainer"] + 1) or [])
    monkeypatch.setattr(mod, "plan_period_overlays",
                        lambda *a, **k: chamadas.__setitem__("period", chamadas["period"] + 1) or ["OK"])
    spec = SimpleNamespace(srt_file="narracao.srt", script_text="", title="t")
    out = plan_overlays_auto(spec, tmp_path, {"overlays": {"style": "period"}})
    assert out == ["OK"]
    assert chamadas == {"explainer": 0, "period": 1}


def test_auto_style_default_chama_explainer(monkeypatch, tmp_path):
    import auto_channel.plan_overlays as mod
    chamadas = {"explainer": 0, "period": 0}
    monkeypatch.setattr(mod, "plan_overlays",
                        lambda *a, **k: chamadas.__setitem__("explainer", chamadas["explainer"] + 1) or ["EXP"])
    monkeypatch.setattr(mod, "plan_period_overlays",
                        lambda *a, **k: chamadas.__setitem__("period", chamadas["period"] + 1) or [])
    spec = SimpleNamespace(srt_file="narracao.srt", script_text="", title="t")
    out = plan_overlays_auto(spec, tmp_path, {})  # sem overlays.style
    assert out == ["EXP"]
    assert chamadas == {"explainer": 1, "period": 0}
