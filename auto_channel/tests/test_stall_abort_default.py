"""Janela do _StallGuard NUNCA pode ser menor que a fila normal do DP.

Terceira reincidencia do mesmo bug (2026-09-23, canal abandono_it). Log real:

    [13:48:34] FASE 2: 1 videos, ate 30/conta por onda
    [13:48:34] beat 005: video submit job_id=e3461507... (conta thigasconta01)
    [13:48:34] beat 005 [video] status=pending (0s)
    [13:50:34] ALERTA: ... sem nenhum job saindo de 'pending' em 120s

Exatamente 120s. O job estava SAO, so esperando a vez na fila do Veo. Com UM
unico video na lane nao existe outro job pra renovar a prova de vida do
_LaneHealth, entao a janela e o unico limite que importa: 120s < fila normal do
Veo => aborto garantido, 100% das vezes.

As duas correcoes anteriores (2026-08-05 e 2026-08-06) subiram a janela pra 600s
mas MORRERAM na propagacao: o default do codigo continuou 120 e so parte dos
canais recebeu o override. Como o JSON do canal sobrescreve o default, qualquer
canal sem a chave — ou pinado em 120 — volta a morrer sozinho.

Por isso estes testes travam os DOIS lados: o default do codigo E os JSONs dos
canais. Travar so um lado foi o que deixou o bug voltar duas vezes.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from auto_channel.flow_runner_dp import DPFlowConfig, _resolve_config

# Fila do DP gratis despacha em SERIE; job saudavel medido em 200-310s em
# 'pending' (log de 2026-08-05), e video Veo espera mais que imagem. 600s da
# folga de ~2x sobre o pior caso medido e ainda aborta 3x antes do
# video_timeout_s (1800s).
JANELA_MINIMA_S = 600.0

CHANNELS_DIR = Path(__file__).resolve().parent.parent / "channels"


def test_default_da_janela_de_stall_cobre_a_fila_do_veo():
    """Canal que nao configura nada herda uma janela maior que a fila real."""
    assert DPFlowConfig().stall_abort_s >= JANELA_MINIMA_S


def test_canal_sem_a_chave_herda_o_default_seguro():
    """abandono_it nao tinha `stall_abort_s`; caiu no default 120 e morreu."""
    assert _resolve_config({"flow": {}}).stall_abort_s >= JANELA_MINIMA_S


@pytest.mark.parametrize(
    "canal", sorted(p.name for p in CHANNELS_DIR.glob("*.json"))
)
def test_nenhum_canal_pina_janela_menor_que_o_minimo(canal):
    """O JSON sobrescreve o default: um canal pinado em 120 volta a morrer
    mesmo com o codigo corrigido. Foi assim que o fix de 06/08 se perdeu."""
    flow = json.loads((CHANNELS_DIR / canal).read_text(encoding="utf-8")).get("flow") or {}
    if "stall_abort_s" not in flow:
        pytest.skip("sem override: herda o default, ja coberto acima")
    assert float(flow["stall_abort_s"]) >= JANELA_MINIMA_S
