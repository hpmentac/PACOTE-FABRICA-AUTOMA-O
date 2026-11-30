"""Beat `still` com imagem no disco mas SEM clip_file vira copia do vizinho.

Incidente 2026-09-23 (abandono_it). Na FASE 1 o beat so entra em
`pending_image_beats` se NAO tiver imagem pronta (flow_runner_dp, o filtro
"pula beats que ja tem imagem aprovada do --gate-images"). Quem e filtrado ali
nunca chega na linha que faz `beat.clip_file = <imagem>` pra kind='still'.

Resultado: o still fica com `image_file` valido e `clip_file` vazio ->
`missing_media_beats` o considera SEM MIDIA -> `cobrir_cenas_sem_midia` o
transforma em copia do vizinho. O run termina com exit 0, sem um unico aviso, e
o MP4 sai com a cena errada — a imagem certa estava no disco o tempo todo.

Cai nisso qualquer run que retome imagens de um `--gate-images` anterior, ou um
spec editado a mao. A FASE 2 tem o tratamento equivalente pra kind='flow'
(`pending_video_beats`); pra 'still' nao existia nenhum.
"""
from __future__ import annotations

from pathlib import Path

from auto_channel import flow_runner_dp as F
from auto_channel.media_gate import missing_media_beats
from auto_channel.schemas import Beat

from auto_channel.tests.test_flow_runner_dp import FakeDP, _spec


def _still_com_imagem_no_disco(tmp_path: Path, order: int = 1) -> Beat:
    img = tmp_path / "flow_images" / f"beat_{order:03d}.jpg"
    img.parent.mkdir(parents=True, exist_ok=True)
    img.write_bytes(b"\x00")
    return Beat(
        order=order, beat_type="development", text=f"texto {order}",
        broll_queries=[], kind="still", image_prompt=f"prompt {order}",
        image_file=str(img),   # imagem pronta...
        clip_file=None,        # ...mas ninguem ligou uma coisa na outra
    )


def test_still_com_imagem_pronta_adota_ela_como_clip(tmp_path, monkeypatch):
    """A imagem no disco E o clip do still (Ken Burns no editor)."""
    dp = FakeDP()
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    beat = _still_com_imagem_no_disco(tmp_path)
    spec = _spec([beat])

    F.resolve_flow(spec, tmp_path, {"flow": {}})

    assert beat.clip_file, "still ficou sem clip_file mesmo com a imagem no disco"
    assert Path(beat.clip_file).resolve() == Path(beat.image_file).resolve()


def test_still_com_imagem_pronta_nao_regera_nada(tmp_path, monkeypatch):
    """Adotar a imagem nao pode custar um submit novo no DP."""
    dp = FakeDP()
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    spec = _spec([_still_com_imagem_no_disco(tmp_path)])

    F.resolve_flow(spec, tmp_path, {"flow": {}})

    assert dp.image_submits == [], dp.image_submits


def test_still_com_imagem_pronta_nao_vira_copia_do_vizinho(tmp_path, monkeypatch):
    """A consequencia que o usuario ve: sem o clip_file, o gate de midia declara
    a cena vazia e ela e substituida pela do vizinho, calado, com exit 0."""
    dp = FakeDP()
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    spec = _spec([_still_com_imagem_no_disco(tmp_path, order=o) for o in (1, 2)])

    F.resolve_flow(spec, tmp_path, {"flow": {}})

    assert missing_media_beats(spec) == []
    assert [b.clip_ref for b in spec.beats] == [None, None]
