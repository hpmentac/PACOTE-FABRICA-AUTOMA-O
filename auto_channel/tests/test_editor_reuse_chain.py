"""_resolve_source deve seguir a CADEIA de clip_ref (A reusa B, B reusa C, C tem
imagem) até achar o clipe real — em vez de olhar só 1 nível e cair em footage
genérico. Causa raiz de '57 cenas SEM clipe próprio' quando o budget de imagens
rebaixa um master a reuso sem re-apontar os dependentes (2026-07-08).
"""
from __future__ import annotations

from types import SimpleNamespace

from auto_channel.editor import _resolve_source


def _beat(order, clip_ref=None, clip_file=None):
    return SimpleNamespace(order=order, clip_ref=clip_ref, clip_file=clip_file, kind="still")


def test_reuso_direto_um_nivel(tmp_path):
    img = tmp_path / "m.jpg"
    img.write_bytes(b"x")
    master = _beat(3, clip_file=str(img))
    a = _beat(1, clip_ref=3)
    assert _resolve_source(a, {1: a, 3: master}, []) == str(img)


def test_segue_cadeia_de_reuso_ate_o_master(tmp_path):
    img = tmp_path / "master.jpg"
    img.write_bytes(b"x")
    c = _beat(37, clip_file=str(img))         # master real
    b = _beat(38, clip_ref=37)                # reusa 37 (sem imagem própria)
    a = _beat(41, clip_ref=38)                # reusa 38 -> deve chegar em 37
    by_order = {37: c, 38: b, 41: a}
    assert _resolve_source(a, by_order, []) == str(img)


def test_cadeia_ciclica_nao_trava_cai_no_fallback(tmp_path):
    stock = tmp_path / "banco.mp4"
    stock.write_bytes(b"s")
    a = _beat(1, clip_ref=2)
    b = _beat(2, clip_ref=1)                  # ciclo A->B->A, nenhum tem imagem
    out = _resolve_source(a, {1: a, 2: b}, [str(stock)])
    assert out == str(stock)                  # não trava, usa o banco


def test_proprio_clip_file_quando_sem_ref(tmp_path):
    img = tmp_path / "own.jpg"
    img.write_bytes(b"x")
    a = _beat(5, clip_file=str(img))
    assert _resolve_source(a, {5: a}, []) == str(img)
