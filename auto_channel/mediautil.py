from __future__ import annotations

import atexit
import os
import shutil
import signal
import subprocess
import threading
from pathlib import Path


def _resolve(name: str, fallback: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    if Path(fallback).exists():
        return fallback
    return name  # let subprocess raise a clear error


FFMPEG = _resolve("ffmpeg", r"C:\ffmpeg\bin\ffmpeg.exe")
FFPROBE = _resolve("ffprobe", r"C:\ffmpeg\bin\ffprobe.exe")

# Windows: CREATE_NO_WINDOW = 0x08000000 — esconde a janela do CMD que o subprocess
# abriria por padrao. Sem isso, cada ffmpeg/ffprobe pisca uma janela preta na tela
# (e com Tier 1 paralelo, sao 8 piscando ao mesmo tempo — irritante).
_SUBPROC_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


class FFmpegError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Ciclo de vida dos processos ffmpeg (anti-ORFAO).
#
# INCIDENTE REAL: matar a montagem (Ctrl-C / fechar UI / OOM) deixava os ffmpeg
# FILHOS vivos no Windows (nao recebem sinal), virando zumbis que comiam RAM —
# multiplicado por 8 threads do pool. Agora cada ffmpeg roda em Popen com grupo
# de processo proprio, e e morto (com toda a sua arvore) em timeout, erro,
# cancelamento OU na saida do interpretador (atexit).
# ---------------------------------------------------------------------------
_LIVE_PROCS: "set[subprocess.Popen]" = set()
_LIVE_LOCK = threading.Lock()


def _spawn_flags() -> int:
    flags = _SUBPROC_FLAGS
    if os.name == "nt":
        # CREATE_NEW_PROCESS_GROUP: permite matar a arvore sem afetar o pai.
        flags |= subprocess.CREATE_NEW_PROCESS_GROUP
    return flags


def _kill_proc_tree(proc: subprocess.Popen) -> None:
    """Mata o processo E todos os filhos (ffmpeg pode spawnar sub-processos)."""
    if proc.poll() is not None:
        return
    pid = proc.pid
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, creationflags=_SUBPROC_FLAGS)
        else:
            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except Exception:
                proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _kill_all_live() -> None:
    """atexit: nao deixa nenhum ffmpeg vivo quando o processo Python termina."""
    with _LIVE_LOCK:
        procs = list(_LIVE_PROCS)
    for p in procs:
        _kill_proc_tree(p)


atexit.register(_kill_all_live)


def run_ff(args: list[str], *, timeout: float | None = None) -> None:
    """Roda ffmpeg, matando a arvore do processo em timeout/erro/cancelamento/saida.

    `timeout` (s) opcional aborta um encode travado em vez de pendurar pra sempre.
    Sem o tree-kill, matar a montagem deixava ffmpeg ORFAO comendo RAM (incidente)."""
    proc = subprocess.Popen(
        [FFMPEG, "-hide_banner", "-y", *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
        creationflags=_spawn_flags(),
    )
    with _LIVE_LOCK:
        _LIVE_PROCS.add(proc)
    try:
        try:
            _out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_proc_tree(proc)
            try:
                proc.communicate(timeout=10)
            except Exception:
                pass
            raise FFmpegError(f"ffmpeg estourou timeout de {timeout}s:\n" + " ".join(args))
        except BaseException:
            # cancelamento do future / KeyboardInterrupt: nao deixa ffmpeg orfao
            _kill_proc_tree(proc)
            raise
        if proc.returncode != 0:
            raise FFmpegError("ffmpeg falhou:\n" + " ".join(args) + "\n\n" + (err or "")[-2000:])
    finally:
        with _LIVE_LOCK:
            _LIVE_PROCS.discard(proc)


def probe_duration_ms(path: Path) -> int:
    try:
        proc = subprocess.run(
            [FFPROBE, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=_SUBPROC_FLAGS, timeout=60,
        )
    except subprocess.TimeoutExpired:
        return 0
    try:
        return int(round(float(proc.stdout.strip()) * 1000))
    except (ValueError, AttributeError):
        return 0


def has_audio_stream(path: Path) -> bool:
    try:
        proc = subprocess.run(
            [FFPROBE, "-v", "error", "-select_streams", "a", "-show_entries",
             "stream=index", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=_SUBPROC_FLAGS, timeout=60,
        )
    except subprocess.TimeoutExpired:
        return False
    return bool((proc.stdout or "").strip())


def concat_audio(parts: list[Path], out_path: Path) -> Path:
    """Concatenate MP3 parts in order (re-encode for safe timestamps)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if len(parts) == 1:
        shutil.copyfile(parts[0], out_path)
        return out_path
    list_file = out_path.parent / "_audio_concat.txt"
    list_file.write_text(
        "\n".join(f"file '{p.resolve().as_posix()}'" for p in parts), encoding="utf-8"
    )
    run_ff(["-f", "concat", "-safe", "0", "-i", str(list_file),
            "-c:a", "libmp3lame", "-q:a", "2", str(out_path)])
    return out_path


# ---------------------------------------------------------------- encoder final
_NVENC: bool | None = None


def nvenc_disponivel() -> bool:
    """A GPU NVIDIA desta maquina consegue encodar H.264? Sondado UMA vez.

    Nao basta o ffmpeg listar `h264_nvenc`: o build pode ter o encoder e a maquina
    nao ter placa (ou o driver estar fora de sync). Entao a sonda ENCODA de
    verdade 1 frame preto e olha o codigo de saida.
    """
    global _NVENC
    if _NVENC is not None:
        return _NVENC
    if os.environ.get("AUTO_CHANNEL_FORCE_CPU"):
        _NVENC = False
        return _NVENC
    try:
        r = subprocess.run(
            [FFMPEG, "-hide_banner", "-y", "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.1",
             "-c:v", "h264_nvenc", "-f", "null", "-"],
            capture_output=True, text=True, timeout=60,
        )
        _NVENC = r.returncode == 0
    except Exception:
        _NVENC = False
    return _NVENC


def args_encoder_final(w: int, h: int, fps: int = 30) -> list[str]:
    """Args de video do passo FINAL do editor (queimar legenda no video inteiro).

    Por que so aqui e nao nos shots: medido nesta maquina, com material real.
    - shot de 6s com Ken Burns: NVENC 1.08x (ruido). O gargalo la e o `zoompan`,
      que roda na CPU e a GPU nao acelera. Trocar so aumentaria o arquivo.
    - passo final, video de 37 min: NVENC 2.05x. Aqui e encode longo e continuo,
      sem filtro pesado competindo, e a GPU ganha.

    O modo e VBR com ALVO DE BITRATE, nao qualidade fixa. Medido lado a lado no
    mesmo trecho: `-cq` engorda o arquivo (23% a 200% conforme o valor), enquanto
    2400k a 1080p bate os 18.2 MB/min do libx264 crf20 quase na mosca (18.5) na
    METADE do tempo. Arquivo igual, tempo pela metade — sem trade-off pra esconder.

    O alvo escala com a resolucao (~0.04 bit por pixel por frame) pra 9:16 e 4K
    nao herdarem um numero calibrado em 1080p.
    """
    if not nvenc_disponivel():
        return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]
    kbps = max(800, int(w * h * fps * 0.04 / 1000))
    return ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr",
            "-b:v", f"{kbps}k", "-maxrate", f"{int(kbps*1.7)}k", "-bufsize", f"{kbps*3}k"]


ARGS_CPU_FINAL = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]

