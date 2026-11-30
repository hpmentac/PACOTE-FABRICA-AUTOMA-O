"""Entrega à prova de 'vídeo perdido': quando o payload do Syntax NÃO traz
canal_pasta (canal sem 'Pasta local' cadastrada), o vídeo NÃO pode ficar preso
em runs/ — cai numa pasta padrão por canal. Incidente real: 6 vídeos gerados
ficaram invisíveis porque o canal 'historias' estava sem Pasta local.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from auto_channel import syntax_delivery
from auto_channel.syntax_delivery import _target_path, _fallback_base, _resolve_canal_pasta


def test_usa_canal_pasta_do_payload_quando_tem(tmp_path):
    meta = {"payload": {"canal_pasta": str(tmp_path / "CanalX"), "titulo": "Meu Vídeo"}, "ciclo": "C1"}
    p = _target_path(meta)
    assert Path(str(tmp_path / "CanalX" / "C1" / "prontos")) == p.parent
    assert p.name == "Meu Vídeo.mp4"


def test_fallback_por_canal_quando_sem_pasta(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTO_CHANNEL_DELIVERY_BASE", str(tmp_path / "Base"))
    meta = {"payload": {"titulo": "Sem Pasta"}}
    job = {"channel": "historias"}
    p = _target_path(meta, job)
    # cai em <base>/historias/prontos/ (NUNCA None -> nunca perdido no runs/)
    assert p.parent == tmp_path / "Base" / "historias" / "prontos"
    assert p.name == "Sem Pasta.mp4"


def test_fallback_base_respeita_env(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTO_CHANNEL_DELIVERY_BASE", str(tmp_path / "X"))
    assert _fallback_base() == tmp_path / "X"


def test_target_sempre_resolve_mesmo_sem_canal(monkeypatch, tmp_path):
    # sem env, sem D:\Canais garantido -> ainda assim retorna um Path (nunca None)
    monkeypatch.delenv("AUTO_CHANNEL_DELIVERY_BASE", raising=False)
    p = _target_path({"payload": {"titulo": "X"}}, {"channel": "hist"})
    assert p is not None and p.name == "X.mp4"


@pytest.mark.parametrize(
    ("numero_video", "expected"),
    [
        (5, "video 5 - História com AÇÃO.mp4"),
        ("5", "video 5 - História com AÇÃO.mp4"),
        (None, "História com AÇÃO.mp4"),
        ("", "História com AÇÃO.mp4"),
        ("abc", "História com AÇÃO.mp4"),
        (0, "História com AÇÃO.mp4"),
        (-2, "História com AÇÃO.mp4"),
    ],
)
def test_nome_final_respeita_configuracao_de_numeracao(
    monkeypatch, tmp_path, numero_video, expected
):
    monkeypatch.setenv("AUTO_CHANNEL_DELIVERY_BASE", str(tmp_path))
    meta = {"title": "História com AÇÃO", "numero_video": numero_video}
    assert _target_path(meta, {"channel": "historias"}).name == expected


def test_nome_final_remove_so_caracteres_invalidos_e_normaliza_espacos(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTO_CHANNEL_DELIVERY_BASE", str(tmp_path))
    meta = {"title": '  História:  ação/vingança?  "final"  '}
    assert _target_path(meta, {"channel": "historias"}).name == "História açãovingança final.mp4"


def test_nome_final_usa_fallback_quando_limpeza_remove_todo_o_titulo(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTO_CHANNEL_DELIVERY_BASE", str(tmp_path))
    assert _target_path({"title": ":::???"}, {"channel": "historias"}).name == "video.mp4"


def test_nome_final_limita_nome_base_a_200_caracteres(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTO_CHANNEL_DELIVERY_BASE", str(tmp_path))
    path = _target_path({"title": "Á" * 250}, {"channel": "historias"})
    assert path.stem == "Á" * 200


# --- canal_pasta independente de drive (PC do sócio pode não ter D:) -----------
# O `local_folder` vem do Supabase COMPARTILHADO entre as máquinas. Numa máquina
# sem o disco D:, o mkdir da entrega estourava e o card ficava preso em Áudio.

def test_canal_pasta_existente_e_respeitada(tmp_path):
    real = tmp_path / "Canais" / "historias"
    real.mkdir(parents=True)
    assert _resolve_canal_pasta(str(real)) == real


def _so_esta_base(monkeypatch, base: Path) -> None:
    """Isola o resolver dos discos REAIS da máquina que roda o teste (senão o
    D:\\Canais do dono venceria e o teste viraria loteria de hardware)."""
    monkeypatch.setattr(syntax_delivery, "_canais_bases", lambda: [base])


def test_canal_pasta_de_outro_drive_acha_pasta_de_mesmo_nome(monkeypatch, tmp_path):
    # a máquina NÃO tem o drive do path original, mas tem a pasta do canal aqui
    _so_esta_base(monkeypatch, tmp_path)
    (tmp_path / "historias").mkdir()
    assert _resolve_canal_pasta("Q:/Canais/historias") == tmp_path / "historias"


def test_canal_pasta_de_outro_drive_sem_pasta_cai_na_base_local(monkeypatch, tmp_path):
    # drive inexistente e canal ainda não extraído -> cria sob a base DESTA máquina
    _so_esta_base(monkeypatch, tmp_path)
    assert _resolve_canal_pasta("Q:/Canais/historias") == tmp_path / "historias"


def test_primeira_entrega_no_drive_que_existe_mantem_o_path(monkeypatch, tmp_path):
    # pasta ainda não existe, mas o drive sim -> honra o path (o mkdir cria)
    _so_esta_base(monkeypatch, tmp_path / "Canais")
    alvo = tmp_path / "CanalNovo"
    assert _resolve_canal_pasta(str(alvo)) == alvo


def test_entrega_completa_em_maquina_sem_o_drive(monkeypatch, tmp_path):
    _so_esta_base(monkeypatch, tmp_path)
    meta = {"payload": {"canal_pasta": "Q:/Canais/historias", "titulo": "Meu Vídeo"}, "ciclo": "C1"}
    p = _target_path(meta)
    assert p.parent == tmp_path / "historias" / "C1" / "prontos"
