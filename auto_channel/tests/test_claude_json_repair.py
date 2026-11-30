"""_extract_json_object deve tolerar JSON malformado do LLM (vírgula faltando,
trailing comma, cercas markdown) via json_repair — a causa raiz do
'Visual Director lote N falhou: Expecting , delimiter' (2026-07-07).
"""
from __future__ import annotations

import pytest

from auto_channel.claude_api import _extract_json_object, ClaudeApiError


def test_json_valido_passa_intacto():
    assert _extract_json_object('{"a": 1, "b": [2, 3]}') == {"a": 1, "b": [2, 3]}


def test_virgula_faltando_entre_itens_e_reparada():
    # exatamente a classe de erro que derrubou o lote 3 do Visual Director
    malformado = '{"shots": [{"order": 1, "kind": "still"} {"order": 2, "kind": "flow"}]}'
    out = _extract_json_object(malformado)
    assert [s["order"] for s in out["shots"]] == [1, 2]


def test_trailing_comma_reparada():
    assert _extract_json_object('{"a": 1, "b": 2,}') == {"a": 1, "b": 2}


def test_cerca_markdown_e_texto_em_volta():
    envelope = 'Aqui está:\n```json\n{"ok": true, "n": 5}\n```\nfim.'
    assert _extract_json_object(envelope) == {"ok": True, "n": 5}


def test_texto_sem_json_ainda_levanta():
    with pytest.raises(ClaudeApiError):
        _extract_json_object("desculpa, não consegui gerar")


def test_vazio_levanta():
    with pytest.raises(ClaudeApiError):
        _extract_json_object("   ")
