"""Hook animado: os clipes Veo (kind=flow) devem se concentrar nos primeiros ~60s
do vídeo (a abertura, onde a retenção decide), e o resto do vídeo fica em imagens
(still + Ken Burns). Pedido do usuário: "1 minuto de animação e o restante com as
imagens".

`_cap_flow_beats` com `front_load_ms` mantém só os clipes que COMEÇAM na janela
inicial (espalhados até o budget) e converte todo o resto em still — inclusive
clipes flow que o modelo tenha colocado depois da janela.
"""
from __future__ import annotations

from types import SimpleNamespace

from auto_channel.visual_director import _cap_flow_beats, _flow_front_load_ms


def _b(kind, start_ms, clip_ref=None):
    return SimpleNamespace(kind=kind, start_ms=start_ms, clip_ref=clip_ref,
                           video_prompt="v", motion="push_in")


def test_mantem_so_clipes_na_janela_inicial():
    beats = [
        _b("flow", 5_000),     # 5s  -> dentro
        _b("flow", 40_000),    # 40s -> dentro
        _b("flow", 90_000),    # 90s -> FORA -> vira still
        _b("flow", 600_000),   # 10min -> FORA -> vira still
    ]
    converted = _cap_flow_beats(beats, 7, front_load_ms=60_000)
    assert [b.kind for b in beats] == ["flow", "flow", "still", "still"]
    assert converted == 2
    # clipes convertidos perdem o video_prompt e ganham ken_burns (viram imagem)
    assert beats[2].video_prompt == "" and beats[2].motion == "ken_burns"


def test_respeita_o_budget_dentro_da_janela():
    beats = [_b("flow", i * 8_000) for i in range(7)]  # 0..48s, todos na janela
    converted = _cap_flow_beats(beats, 4, front_load_ms=60_000)
    assert sum(1 for b in beats if b.kind == "flow") == 4
    assert converted == 3


def test_budget_zero_desliga_tudo():
    beats = [_b("flow", 5_000), _b("flow", 10_000)]
    converted = _cap_flow_beats(beats, 0, front_load_ms=60_000)
    assert all(b.kind == "still" for b in beats)
    assert converted == 2


def test_clipes_de_reuso_nao_sao_tocados():
    beats = [_b("flow", 5_000, clip_ref=3)]  # reusa outro clipe; não é geração
    converted = _cap_flow_beats(beats, 7, front_load_ms=60_000)
    assert converted == 0
    assert beats[0].kind == "flow"


def test_sem_front_load_mantem_comportamento_espalhado():
    # 4 flow beats, budget 2, SEM janela -> mantém 1º e último (espalhado, legado)
    beats = [_b("flow", i * 1000) for i in range(4)]
    converted = _cap_flow_beats(beats, 2, front_load_ms=None)
    assert sum(1 for b in beats if b.kind == "flow") == 2
    assert beats[0].kind == "flow" and beats[3].kind == "flow"
    assert converted == 2


# ── leitura da config ─────────────────────────────────────────────────────────
def test_front_load_ms_do_visual_director():
    assert _flow_front_load_ms({"visual_director": {"flow_front_load_seconds": 60}}) == 60_000


def test_front_load_ms_default_zero():
    assert _flow_front_load_ms({}) == 0
    assert _flow_front_load_ms({"visual_director": {}}) == 0


def test_front_load_ms_aceita_top_level():
    assert _flow_front_load_ms({"flow_front_load_seconds": 45}) == 45_000
