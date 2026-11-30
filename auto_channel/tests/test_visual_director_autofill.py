"""_validate_batch deve AUTO-PREENCHER blocos que o Claude esqueceu (em vez de
abortar o lote inteiro após 3 retries) — causa raiz de 'visual director nao
cobriu blocos [47,48,49,50]' em roteiros longos (2026-07-08).

O bloco faltante vira um still que reusa (clip_ref) o bloco coberto vizinho —
nunca deixa buraco no vídeo, nunca aborta.
"""
from __future__ import annotations

import pytest

from auto_channel.visual_director import _validate_batch


def _still(block, prompt="x"):
    return {"block": block, "kind": "still", "image_prompt": prompt}


def test_lote_completo_passa_intacto():
    raw = {"items": [_still(1), _still(2), _still(3)]}
    out = _validate_batch(raw, {1, 2, 3})
    assert {int(i["block"]) for i in out["items"]} == {1, 2, 3}


def test_bloco_faltante_no_meio_e_preenchido_com_clip_ref_do_anterior():
    raw = {"items": [_still(1), _still(2), _still(4), _still(5)]}  # falta 3
    out = _validate_batch(raw, {1, 2, 3, 4, 5})
    blocks = {int(i["block"]) for i in out["items"]}
    assert blocks == {1, 2, 3, 4, 5}
    b3 = next(i for i in out["items"] if int(i["block"]) == 3)
    assert b3.get("clip_ref") == 2          # reusa o coberto anterior mais próximo
    assert b3.get("kind") == "still"


def test_multiplos_faltantes_consecutivos_apontam_pro_coberto_original():
    raw = {"items": [_still(45), _still(46), _still(51)]}  # faltam 47,48,49,50
    out = _validate_batch(raw, {45, 46, 47, 48, 49, 50, 51})
    blocks = {int(i["block"]) for i in out["items"]}
    assert blocks == {45, 46, 47, 48, 49, 50, 51}
    # todos os faltantes apontam pro 46 (coberto original mais próximo antes),
    # NÃO pra outro fallback (senão o editor não acha o clip_file)
    for b in (47, 48, 49, 50):
        item = next(i for i in out["items"] if int(i["block"]) == b)
        assert item["clip_ref"] == 46


def test_primeiro_bloco_faltante_aponta_pro_proximo_coberto():
    raw = {"items": [_still(2), _still(3)]}  # falta 1 (sem anterior coberto)
    out = _validate_batch(raw, {1, 2, 3})
    b1 = next(i for i in out["items"] if int(i["block"]) == 1)
    assert b1["clip_ref"] == 2              # o coberto mais próximo à frente


def test_nenhum_bloco_coberto_ainda_levanta():
    # se o Claude não cobriu NADA, não há pra onde reusar — falha legítima
    with pytest.raises(ValueError):
        _validate_batch({"items": [{"block": 99, "kind": "still", "image_prompt": "y"}]}, {1, 2, 3})


def test_bloco_fora_do_escopo_ainda_levanta():
    with pytest.raises(ValueError):
        _validate_batch({"items": [_still(1), _still(2), _still(7)]}, {1, 2, 3})
