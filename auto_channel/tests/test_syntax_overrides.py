"""syntax_overrides_for_script: title real + voice_id do payload do Syntax.

No fluxo Syntax, a voz e o título vêm no payload (gravado pela bridge no
`.syntax_meta.json` irmão do roteiro). Antes o pipeline ignorava o voice_id
(usava só a config do canal) e derivava o título do nome do arquivo (com
timestamp). Estes testes travam que os overrides são lidos corretamente.
"""
from __future__ import annotations

import json

from auto_channel.syntax_delivery import syntax_overrides_for_script


def _write(tmp_path, meta: dict) -> str:
    script = tmp_path / "20260101T000000Z_roteiro.txt"
    script.write_text("roteiro qualquer", encoding="utf-8")
    (tmp_path / "20260101T000000Z_roteiro.syntax_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False), encoding="utf-8"
    )
    return str(script)


def test_le_title_e_voice_id_do_payload(tmp_path):
    sf = _write(tmp_path, {
        "title": "Álvarez Marca de Bicicleta",
        "payload": {"titulo": "Álvarez Marca de Bicicleta",
                    "voice_id": "voz-123-abc"},
    })
    ov = syntax_overrides_for_script(sf)
    assert ov["title"] == "Álvarez Marca de Bicicleta"
    assert ov["voice_id"] == "voz-123-abc"


def test_sem_voice_id_nao_retorna_a_chave(tmp_path):
    # Payload sem voz (ex.: Retomar) -> só title; o pipeline cai na voz da config.
    sf = _write(tmp_path, {"title": "Sem Voz", "payload": {"titulo": "Sem Voz"}})
    ov = syntax_overrides_for_script(sf)
    assert ov.get("title") == "Sem Voz"
    assert "voice_id" not in ov


def test_sem_meta_retorna_vazio(tmp_path):
    script = tmp_path / "solto.txt"
    script.write_text("roteiro", encoding="utf-8")
    assert syntax_overrides_for_script(str(script)) == {}


def test_none_nao_quebra():
    assert syntax_overrides_for_script(None) == {}


def test_title_do_meta_tem_prioridade_sobre_payload(tmp_path):
    sf = _write(tmp_path, {
        "title": "Título do Meta",
        "payload": {"titulo": "Título do Payload", "voice_id": " voz-x "},
    })
    ov = syntax_overrides_for_script(sf)
    assert ov["title"] == "Título do Meta"
    assert ov["voice_id"] == "voz-x"  # trim aplicado
