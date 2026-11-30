"""Contrato run.py -> worker: o marcador FINAL_VIDEO=<path>.

Bug real: o run.py imprimia "Video final: <path>" mas o worker procurava
"FINAL_VIDEO=<path>" (_extract_final_video). Formatos desalinhados => o worker
nunca achava o vídeo => deliver_output era pulado => o kanban NUNCA passava de
Áudio (audio_finalize) pra Edição (editing). Estes testes travam o contrato.
"""
from __future__ import annotations

from auto_channel.worker import _extract_final_video, _FINAL_VIDEO_PREFIX


def _log(tmp_path, *lines):
    p = tmp_path / "run.log"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def test_extrai_final_video_do_marcador(tmp_path):
    path = r"D:\Canais\Historias\ciclo\prontos\video.mp4"
    log = _log(tmp_path,
               "[5/5] Montando video (FFmpeg)...",
               "Video final: " + path,
               _FINAL_VIDEO_PREFIX + path)
    assert _extract_final_video(log) == path


def test_marcador_com_path_com_espacos(tmp_path):
    # Path do usuário tem espaços ("Nova pasta (2)"): o strip só tira das bordas.
    path = r"D:\Nova pasta (2)\out\a escrava costureira.mp4"
    log = _log(tmp_path, _FINAL_VIDEO_PREFIX + path)
    assert _extract_final_video(log) == path


def test_pega_o_ultimo_marcador(tmp_path):
    # _extract_final_video lê de trás pra frente: o último FINAL_VIDEO= vence.
    log = _log(tmp_path,
               _FINAL_VIDEO_PREFIX + r"C:\velho.mp4",
               "...",
               _FINAL_VIDEO_PREFIX + r"C:\novo.mp4")
    assert _extract_final_video(log) == r"C:\novo.mp4"


def test_regressao_so_video_final_nao_e_achado(tmp_path):
    # O formato ANTIGO ("Video final:") sozinho NÃO deve ser achado — prova que o
    # prefixo importa e que o run.py PRECISA emitir FINAL_VIDEO=.
    log = _log(tmp_path, "Video final: C:\\video.mp4")
    assert _extract_final_video(log) is None


def test_log_inexistente_retorna_none(tmp_path):
    assert _extract_final_video(tmp_path / "nao_existe.log") is None
