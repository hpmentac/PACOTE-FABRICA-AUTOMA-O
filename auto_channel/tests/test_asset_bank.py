"""Banco de assets CROSS-VÍDEO (F3): reusa imagens/clipes já gerados entre vídeos
do mesmo canal, pra não gerar "várias e várias" a mesma atmosfera.

Política ANTI-STRIKE (o usuário é firme: YouTube pune repetição — ver
feedback-sem-placeholder-so-jogadores): nunca 2× no mesmo vídeo, teto de usos por
asset, e fração máxima do vídeo vinda do banco (o resto SEMPRE material fresco).
"""
from __future__ import annotations

import json
from pathlib import Path

from types import SimpleNamespace

from auto_channel.asset_bank import (
    AssetBank, BankPolicy, bank_key, apply_bank_reuse, register_generated,
)


def _mk_src(tmp_path, name="src.jpg", data=b"img"):
    p = tmp_path / name
    p.write_bytes(data)
    return p


# ── chave ─────────────────────────────────────────────────────────────────────
def test_bank_key_determinista_e_normaliza():
    a = bank_key(channel="ecos", kind="image", prompt="Candle  FLAME  in dark", model="nano_banana_2", aspect="16:9")
    b = bank_key(channel="ecos", kind="image", prompt="candle flame in dark", model="nano_banana_2", aspect="16:9")
    assert a == b  # whitespace + case normalizados


def test_bank_key_muda_por_canal_kind_aspect():
    base = dict(kind="image", prompt="x", model="m", aspect="16:9")
    assert bank_key(channel="a", **base) != bank_key(channel="b", **base)
    assert bank_key(channel="a", kind="clip", prompt="x", model="m", aspect="16:9") != bank_key(channel="a", **base)
    assert bank_key(channel="a", kind="image", prompt="x", model="m", aspect="9:16") != bank_key(channel="a", **base)


# ── register + lookup roundtrip ───────────────────────────────────────────────
def test_register_copia_e_lookup_acha(tmp_path):
    src = _mk_src(tmp_path)
    bank = AssetBank(tmp_path / "bank.sqlite3", tmp_path / "store")
    k = bank_key(channel="ecos", kind="image", prompt="candle", model="m", aspect="16:9")
    stored = bank.register(key=k, channel="ecos", kind="image", src_path=src, prompt="candle", model="m", aspect="16:9")
    assert Path(stored).exists()               # copiou pro storage do banco
    hit = bank.lookup(k, video_id="v1", used_this_video=set(), bank_used=0, total_planned=10)
    assert hit == stored


def test_lookup_miss_quando_nao_registrado(tmp_path):
    bank = AssetBank(tmp_path / "bank.sqlite3", tmp_path / "store")
    assert bank.lookup("naoexiste", video_id="v1", used_this_video=set(), bank_used=0, total_planned=10) is None


# ── política ──────────────────────────────────────────────────────────────────
def test_nunca_reusa_no_mesmo_video(tmp_path):
    src = _mk_src(tmp_path)
    bank = AssetBank(tmp_path / "bank.sqlite3", tmp_path / "store")
    k = bank_key(channel="ecos", kind="image", prompt="candle", model="m", aspect="16:9")
    bank.register(key=k, channel="ecos", kind="image", src_path=src, prompt="candle", model="m", aspect="16:9")
    assert bank.lookup(k, video_id="v1", used_this_video={k}, bank_used=1, total_planned=10) is None


def test_teto_de_usos(tmp_path):
    src = _mk_src(tmp_path)
    bank = AssetBank(tmp_path / "bank.sqlite3", tmp_path / "store", policy=BankPolicy(max_uses=2, max_fraction=1.0))
    k = bank_key(channel="ecos", kind="image", prompt="candle", model="m", aspect="16:9")
    bank.register(key=k, channel="ecos", kind="image", src_path=src, prompt="candle", model="m", aspect="16:9")
    bank.record_use(k, "v1")
    bank.record_use(k, "v2")   # 2 usos = teto
    assert bank.lookup(k, video_id="v3", used_this_video=set(), bank_used=0, total_planned=10) is None


def test_fracao_maxima_por_video(tmp_path):
    src = _mk_src(tmp_path)
    bank = AssetBank(tmp_path / "bank.sqlite3", tmp_path / "store", policy=BankPolicy(max_uses=99, max_fraction=0.4))
    k = bank_key(channel="ecos", kind="image", prompt="candle", model="m", aspect="16:9")
    bank.register(key=k, channel="ecos", kind="image", src_path=src, prompt="candle", model="m", aspect="16:9")
    # 60 cenas planejadas, cap 0.4 => 24 do banco no máximo
    assert bank.lookup(k, video_id="v1", used_this_video=set(), bank_used=23, total_planned=60) is not None
    assert bank.lookup(k, video_id="v1", used_this_video=set(), bank_used=24, total_planned=60) is None


def test_record_use_incrementa(tmp_path):
    src = _mk_src(tmp_path)
    bank = AssetBank(tmp_path / "bank.sqlite3", tmp_path / "store")
    k = bank_key(channel="ecos", kind="image", prompt="candle", model="m", aspect="16:9")
    bank.register(key=k, channel="ecos", kind="image", src_path=src, prompt="candle", model="m", aspect="16:9")
    assert bank.uses(k) == 0
    bank.record_use(k, "v1")
    assert bank.uses(k) == 1


def test_disabled_nunca_da_hit(tmp_path):
    src = _mk_src(tmp_path)
    bank = AssetBank(tmp_path / "bank.sqlite3", tmp_path / "store", enabled=False)
    k = bank_key(channel="ecos", kind="image", prompt="candle", model="m", aspect="16:9")
    bank.register(key=k, channel="ecos", kind="image", src_path=src, prompt="candle", model="m", aspect="16:9")
    assert bank.lookup(k, video_id="v1", used_this_video=set(), bank_used=0, total_planned=10) is None


# ── helpers de integração (pré-passo reuso + pós-passo registro) ──────────────
def _beat(order, prompt, kind="still"):
    return SimpleNamespace(order=order, kind=kind, image_prompt=prompt,
                           image_file=None, clip_file=None)


def test_apply_bank_reuse_copia_marca_e_pula_sem_hit(tmp_path):
    src = _mk_src(tmp_path, "banked.jpg", b"BANKED")
    bank = AssetBank(tmp_path / "b.sqlite3", tmp_path / "store")
    k = bank_key(channel="ecos", kind="image", prompt="candle", model="m", aspect="16:9")
    bank.register(key=k, channel="ecos", kind="image", src_path=src, prompt="candle", model="m", aspect="16:9")
    beats = [_beat(1, "candle"), _beat(2, "prompt nunca visto")]
    n, hits = apply_bank_reuse(bank, beats, channel="ecos", model="m", aspect="16:9",
                               video_id="vX", target_dir=tmp_path / "out")
    assert n == 1 and hits == {1}
    assert beats[0].image_file and Path(beats[0].image_file).read_bytes() == b"BANKED"
    assert beats[0].clip_file == beats[0].image_file          # still: clip = imagem
    assert beats[1].image_file is None                        # sem hit -> gera fresco


def test_register_generated_indexa_so_os_gerados(tmp_path):
    gen = _mk_src(tmp_path, "gen.jpg", b"GEN")
    bank = AssetBank(tmp_path / "b.sqlite3", tmp_path / "store")
    beats = [_beat(1, "atmosfera nova"), _beat(2, "veio do banco")]
    for b in beats:
        b.image_file = str(gen)
    n = register_generated(bank, beats, hit_orders={2}, channel="ecos", model="m", aspect="16:9")
    assert n == 1  # order=2 veio do banco, não re-registra
    assert bank.has(bank_key(channel="ecos", kind="image", prompt="atmosfera nova", model="m", aspect="16:9"))
    assert not bank.has(bank_key(channel="ecos", kind="image", prompt="veio do banco", model="m", aspect="16:9"))


def test_register_generated_prefere_modelo_real_do_beat(tmp_path):
    gen = _mk_src(tmp_path, "gen-pro.jpg", b"PRO")
    bank = AssetBank(tmp_path / "b.sqlite3", tmp_path / "store")
    beat = _beat(1, "atmosfera pro")
    beat.image_file = str(gen)
    beat.image_model = "nano_banana_pro"

    n = register_generated(
        bank, [beat], hit_orders=set(), channel="historias",
        model="nano_banana_2_lite", aspect="16:9",
    )

    assert n == 1
    assert bank.has(bank_key(
        channel="historias", kind="image", prompt="atmosfera pro",
        model="nano_banana_pro", aspect="16:9",
    ))
    assert not bank.has(bank_key(
        channel="historias", kind="image", prompt="atmosfera pro",
        model="nano_banana_2_lite", aspect="16:9",
    ))


def test_roundtrip_video1_registra_video2_reusa(tmp_path):
    gen = _mk_src(tmp_path, "g.jpg", b"ATMO")
    bank = AssetBank(tmp_path / "b.sqlite3", tmp_path / "store")
    v1 = [_beat(5, "candle flame flickering")]
    v1[0].image_file = str(gen)
    register_generated(bank, v1, set(), channel="ecos", model="m", aspect="16:9")
    v2 = [_beat(9, "candle flame flickering")]  # outro vídeo, MESMA atmosfera
    n, hits = apply_bank_reuse(bank, v2, channel="ecos", model="m", aspect="16:9",
                               video_id="v2", target_dir=tmp_path / "o2")
    assert n == 1 and v2[0].image_file and Path(v2[0].image_file).read_bytes() == b"ATMO"


# ── backfill (indexa runs existentes, só o nicho certo) ──────────────────────
def test_backfill_registra_so_o_nicho_certo(tmp_path):
    from auto_channel.backfill_bank import backfill

    runs = tmp_path / "runs"
    r1 = runs / "run_escrava" / "flow_images"
    r1.mkdir(parents=True)
    (r1 / "beat_001.jpg").write_bytes(b"A")
    (runs / "run_escrava" / "spec.json").write_text(json.dumps({
        "niche": "historia", "sub_niche": "escravidao-colonial-brasil",
        "beats": [{"order": 1, "image_prompt": "candle", "image_file": str(r1 / "beat_001.jpg")}],
    }), encoding="utf-8")
    (runs / "run_caminhao").mkdir(parents=True)
    (runs / "run_caminhao" / "spec.json").write_text(json.dumps({
        "niche": "mecanica", "sub_niche": "caminhoes",
        "beats": [{"order": 1, "image_prompt": "engine", "image_file": "naoexiste"}],
    }), encoding="utf-8")

    bank = AssetBank(tmp_path / "b.sqlite3", tmp_path / "store")
    stats = backfill(runs, bank, channel="ecos", model="nano_banana_2", aspect="16:9", niche_sub="escrav")
    assert stats["registered"] == 1  # só o run do nicho certo
    assert bank.has(bank_key(channel="ecos", kind="image", prompt="candle", model="nano_banana_2", aspect="16:9"))
    assert not bank.has(bank_key(channel="ecos", kind="image", prompt="engine", model="nano_banana_2", aspect="16:9"))
