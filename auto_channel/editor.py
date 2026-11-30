from __future__ import annotations

import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from .mediautil import (ARGS_CPU_FINAL, FFPROBE, FFmpegError, args_encoder_final,
                        nvenc_disponivel, run_ff)
from .schemas import ASPECT_SIZES, VideoSpec

FALLBACK_COLOR = "0x0E2A5E"  # brand deep blue, used when a beat has no clip
# Quando clip_file é uma IMAGEM, o editor anima com Ken Burns (zoom/pan) — tier "still".
_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}

_DUR_CACHE: dict[str, float] = {}


def _probe_dur(path: str) -> float:
    """Duração real (s) de um clipe, via ffprobe (cacheada). 0.0 se falhar."""
    if path in _DUR_CACHE:
        return _DUR_CACHE[path]
    d = 0.0
    try:
        # CREATE_NO_WINDOW (Windows): esconde janela CMD do ffprobe (Tier 1 paralelo
        # abria 8 ao mesmo tempo, super irritante visualmente).
        # Usa o FFPROBE resolvido (cobre C:\ffmpeg\bin) — antes usava "ffprobe" cru,
        # que falhava silenciosamente se nao estivesse no PATH -> dur=0 quebrava o
        # encaixe de TODOS os clipes de video.
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        out = subprocess.run(
            [FFPROBE, "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=30,
            creationflags=flags,
        ).stdout.strip()
        d = float(out)
    except Exception:
        d = 0.0
    _DUR_CACHE[path] = d
    return d


def _is_video_file(p: str | None) -> bool:
    return bool(p) and Path(p).exists() and Path(p).suffix.lower() not in _IMAGE_EXTS


def _beat_seconds(beat) -> float:
    if beat.start_ms is None or beat.end_ms is None:
        return 0.0
    return max(0.8, (beat.end_ms - beat.start_ms) / 1000.0)


# ── RITMO: um plano por FRASE, nao por bloco de 8s ───────────────────────────
# Piso e teto de um plano. O piso evita corte epiletico; o teto e o que mata a
# monotonia -- foto parada por 8s le como slideshow.
PLANO_MIN_S = 2.6
PLANO_MAX_S = 5.5

_TEMPO_SRT = re.compile(
    r"(\d\d):(\d\d):(\d\d)[,.](\d+)\s*-->\s*(\d\d):(\d\d):(\d\d)[,.](\d+)")


def _cortes_da_legenda(srt_path) -> list[float]:
    """Instantes (s) em que uma fala termina -- os pontos naturais de corte.

    Vem do SRT de LEGENDA (palavra a palavra), nao do SRT VEO. Medido em
    2026-08-13 no mesmo run: o VEO tem 54 blocos com mediana 7,81s e 44 deles
    entre 7,5 e 8,5s -- ele e uniforme POR DESENHO, porque existe pra gerar
    clipe de 8s. O de legenda tem 227 blocos, mediana 1,66s, de 0,14s a 3,33s.
    E ali que esta o ritmo do texto.
    """
    try:
        txt = Path(srt_path).read_text(encoding="utf-8", errors="replace")
    except Exception:
        return []
    def _s(h, m, sec, frac):
        return int(h) * 3600 + int(m) * 60 + int(sec) + int(frac.ljust(3, "0")[:3]) / 1000
    return [_s(*m.groups()[4:]) for m in _TEMPO_SRT.finditer(txt)]


def subdividir(inicio_s: float, dur_s: float, cortes: list[float]) -> list[float]:
    """Quebra UM plano em varios, cortando nas viradas de frase.

    Devolve a lista de duracoes; a SOMA e sempre exatamente `dur_s`, porque a
    sincronia conquistada em `duracoes_dos_planos` nao pode ser gasta aqui.

    Sem cortes utilizaveis (SRT ausente, plano ja curto), devolve [dur_s] -- o
    comportamento de antes.
    """
    if dur_s <= PLANO_MAX_S or not cortes:
        return [dur_s]
    fim_s = inicio_s + dur_s
    dentro = [c for c in cortes if inicio_s + PLANO_MIN_S <= c <= fim_s - PLANO_MIN_S]
    if not dentro:
        return [dur_s]
    planos, ini = [], inicio_s
    for c in dentro:
        if c - ini >= PLANO_MIN_S and (fim_s - c) >= PLANO_MIN_S:
            # so corta se o pedaco que sobra tambem for viavel
            if c - ini >= PLANO_MAX_S or (fim_s - ini) > PLANO_MAX_S:
                planos.append(c - ini)
                ini = c
    planos.append(fim_s - ini)
    # Piso duro: arredondamento nao pode gerar plano de 0.2s
    if any(p < PLANO_MIN_S * 0.8 for p in planos):
        return [dur_s]
    return planos


def duracoes_dos_planos(beats, audio_dur: float | None = None) -> dict[int, float]:
    """Duração de cada plano: até o INÍCIO do plano seguinte — não até o fim da fala.

    O SRT VEO tem GAP DE SILÊNCIO entre blocos (o respiro da narração). Medir o
    plano por `end_ms - start_ms` monta o vídeo só com os trechos FALADOS e joga
    os silêncios fora. E como os planos são CONCATENADOS (não posicionados em
    timestamp absoluto), o erro ACUMULA: a imagem vai adiantando em relação ao
    áudio até passar de uma cena inteira.

    MEDIDO em 2026-08-13, nos 4 vídeos de produção mais recentes -- comparando o
    MP4 entregue com a narração que ele deveria cobrir:

        narração 2116s -> vídeo 2064s   (52s)
        narração 2410s -> vídeo 2357s   (53s)
        narração 1748s -> vídeo 1700s   (48s)
        narração 2444s -> vídeo 2385s   (59s)

    Dois estragos ao mesmo tempo, e o segundo é o pior: (a) a imagem troca cada
    vez mais cedo que a narração -- ~2s no meio do vídeo, ~7s no fim de um vídeo
    de 5 min; (b) o vídeo TERMINA quando os planos acabam, então esses ~50s são
    narração que o espectador NUNCA vê. O fecho e a chamada final de todo vídeo
    que a fábrica já entregou foram cortados, sem erro nenhum no log.

    O último plano vai até o fim do ÁUDIO (não da última fala): sem isso o
    silêncio final ficaria sem imagem e o corte voltaria, menor.

    O encaixe em si já estava certo -- `_render_shot` entrega a duração EXATA
    pedida, com slow-mo pra clipe curto e janela pra clipe longo. O defeito era
    só o alvo que ele recebia.
    """
    validos = [b for b in beats if b.start_ms is not None and b.end_ms is not None]
    validos.sort(key=lambda b: (b.start_ms, b.order))
    out: dict[int, float] = {}
    for i, beat in enumerate(validos):
        if i + 1 < len(validos):
            fim_ms = validos[i + 1].start_ms
        elif audio_dur and audio_dur * 1000.0 > beat.start_ms:
            fim_ms = audio_dur * 1000.0
        else:
            fim_ms = beat.end_ms
        # O piso de 0.8s do _beat_seconds continua valendo: bloco relâmpago vira
        # frame único e o concat engasga. Aqui ele quase nunca morde, porque a
        # janela agora inclui o silêncio seguinte.
        out[beat.order] = max(0.8, (fim_ms - beat.start_ms) / 1000.0)
    return out


def _ken_burns_vf(w: int, h: int, frames: int, variation: int) -> str:
    """Ken Burns com 4 movimentos diferentes (por `variation`) — pra reusos da MESMA
    imagem nunca repetirem o mesmo movimento (anti-loop)."""
    up = (f"scale={w*2}:{h*2}:force_original_aspect_ratio=increase,crop={w*2}:{h*2}")
    v = variation % 4
    if v == 0:        # zoom in, centro
        z, x, y = "min(zoom+0.0008,1.18)", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    elif v == 1:      # zoom out, centro (começa 1.18 -> 1.0)
        z, x, y = "if(eq(on,0),1.18,max(zoom-0.0008,1.0))", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    elif v == 2:      # zoom in + pan p/ direita
        z = "min(zoom+0.0007,1.16)"
        x, y = f"iw/2-(iw/zoom/2)+(on/{frames})*0.06*iw", "ih/2-(ih/zoom/2)"
    else:             # zoom in + pan p/ cima
        z = "min(zoom+0.0007,1.16)"
        x, y = "iw/2-(iw/zoom/2)", f"ih/2-(ih/zoom/2)-(on/{frames})*0.05*ih"
    return f"{up},zoompan=z='{z}':d={frames}:x='{x}':y='{y}':fps=30:s={w}x{h},setsar=1"


_SLOWMO_WARN_FACTOR = 1.20  # ~18.8% (igual ao limite do DP Desktop "lev. notavel"); >isto = lerdo visivel


def _fit_plan(dur: float, clip_dur: float, *, max_factor: float = 3.0,
              shot_label: str | None = None) -> tuple[str, float, float]:
    """Decide como encaixar um clipe de `clip_dur`s num plano de `dur`s, SEM loop/congelar:
    - clipe >= plano  -> ('trim', in_point, 1.0): lê uma janela do tamanho do plano (in-point
      no miolo p/ pegar o movimento);
    - clipe <  plano  -> ('slowmo', 0.0, fator): desacelera p/ preencher (fator limitado por
      max_factor p/ não ficar lerdo demais; sobra mínima o tpad segura).

    `shot_label` (opcional) -> usado SO em warning quando slowmo passa de 18.8% (igual ao
    limite do DP Desktop). Identifica o shot pra voce re-gerar se ficar lerdo demais."""
    if clip_dur <= 0:
        return ("trim", 0.0, 1.0)
    if dur <= clip_dur + 0.04:
        in_point = max(0.0, min((clip_dur - dur) / 2.0, clip_dur * 0.3))
        return ("trim", in_point, 1.0)
    factor = min(max_factor, dur / clip_dur)
    if factor > _SLOWMO_WARN_FACTOR:
        pct = (factor - 1.0) * 100.0
        label = shot_label or f"clipe {clip_dur:.1f}s -> plano {dur:.1f}s"
        print(f"[editor] AVISO slowmo {pct:.1f}% ({label}) — pode ficar lerdo; "
              f"considere re-gerar com video mais longo ou cortar o bloco SRT VEO.", flush=True)
    return ("slowmo", 0.0, factor)


def _render_shot(source: str | None, dur: float, w: int, h: int, out: Path, variation: int,
                 shot_label: str | None = None, *, motion: bool = True) -> Path:
    """Renderiza UM plano com a duração EXATA `dur`, fazendo o clipe RESPIRAR sem loop nem
    congelar: vídeo curto -> slow-mo; vídeo longo -> janela (trim); imagem -> Ken Burns; sem
    fonte -> cor de fallback. `tpad` clone só segura sobra de arredondamento (<~1s).
    `shot_label` (opcional) -> propagado pro warning de slowmo extremo em _fit_plan.
    `motion=False` -> desliga ken-burns em imagens (vira still cover estatica)."""
    common = ["-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
              "-pix_fmt", "yuv420p", "-t", f"{dur:.3f}", str(out)]
    cover = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps=30,setsar=1"
    if not (source and Path(source).exists()):
        run_ff(["-f", "lavfi", "-i", f"color=c={FALLBACK_COLOR}:s={w}x{h}:r=30:d={dur:.3f}",
                "-vf", "setsar=1", *common])
        return out
    if Path(source).suffix.lower() in _IMAGE_EXTS:
        frames = max(1, int(round(dur * 30)))
        if motion:
            run_ff(["-loop", "1", "-i", source,
                    "-vf", _ken_burns_vf(w, h, frames, variation), *common])
        else:
            # Still cover estatica (sem zoompan) — preserva aspect via crop e mantem 30fps.
            run_ff(["-loop", "1", "-i", source, "-vf", cover, *common])
        return out
    mode, in_point, factor = _fit_plan(dur, _probe_dur(source) or dur, shot_label=shot_label)
    if mode == "slowmo":
        vf = f"setpts={factor:.4f}*PTS,{cover},tpad=stop_mode=clone:stop_duration=1"
        run_ff(["-i", source, "-vf", vf, *common])
    else:
        vf = f"{cover},tpad=stop_mode=clone:stop_duration=1"
        run_ff(["-ss", f"{in_point:.2f}", "-i", source, "-vf", vf, *common])
    return out


def _follow_ref_chain(beat, by_order: dict[int, Any]) -> str | None:
    """Segue a CADEIA de clip_ref (A reusa B, B reusa C...) até achar um shot com
    clip_file real. Guard anti-ciclo por `order` visitado. Necessário porque o
    enforcement do budget de imagens pode rebaixar um master a reuso sem re-apontar
    os dependentes — daí clip_ref aponta pra um beat que também é reuso."""
    seen: set[int] = set()
    cur = beat
    while cur is not None:
        order = getattr(cur, "order", None)
        if order in seen:
            return None  # ciclo
        seen.add(order)
        own = getattr(cur, "clip_file", None)
        if own and Path(own).exists():
            return own
        ref = getattr(cur, "clip_ref", None)
        cur = by_order.get(ref) if ref else None
    return None


# Beats destes kinds deveriam ter clip_file PRÓPRIO (Flow gerou, ou a busca de
# foto real achou uma) -- se caem no fallback de stock/cor, é degradação
# SILENCIOSA que merece o aviso do editor. "real" entrou aqui na revisão
# final (item da lista "também leve"): só "flow"/"still" eram checados, então
# um beat kind=="real" resolvido (arquivo existia quando resolve_real rodou)
# cujo arquivo sumisse do disco depois caía num clipe de banco rotativo sem
# NENHUM aviso -- a foto real planejada virava footage genérico calado. Stock
# puro fica de fora de propósito: usa footage de banco POR DESIGN, não por falha.
_KINDS_COM_CLIPE_PROPRIO_ESPERADO = ("flow", "still", "real")


def _resolve_source(beat, by_order: dict[int, Any], stock_pool: list[str]) -> str | None:
    """Fonte do plano: reusa o clipe do shot `clip_ref` (gerado 1x, seguindo a cadeia)
    se houver; senão o próprio clip_file; senão um clipe do banco (rotativo) p/ não
    cair numa tela de cor."""
    chained = _follow_ref_chain(beat, by_order)
    if chained:
        return chained
    if beat.clip_file and Path(beat.clip_file).exists():
        return beat.clip_file
    if stock_pool:
        return stock_pool[beat.order % len(stock_pool)]
    return None


def _escape_sub_path(p: Path) -> str:
    # ffmpeg subtitles filter on Windows needs escaped backslashes and colon.
    s = str(p.resolve()).replace("\\", "/")
    return s.replace(":", "\\:")


def _ass_color(hexstr: str) -> str:
    """#RRGGBB -> ASS &HAABBGGRR (opaque). Used for SRT burn force_style."""
    h = (hexstr or "").lstrip("#")
    if len(h) != 6:
        return "&H00FFFFFF"
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H00{b}{g}{r}".upper()


def _force_style(sub_cfg: dict[str, Any]) -> str:
    """Build an ffmpeg `subtitles=...:force_style=` string from the channel config."""
    parts: list[str] = []
    if sub_cfg.get("font_name"):
        parts.append(f"FontName={sub_cfg['font_name']}")
    if sub_cfg.get("font_size"):
        parts.append(f"Fontsize={sub_cfg['font_size']}")
    if sub_cfg.get("text_color"):
        parts.append(f"PrimaryColour={_ass_color(sub_cfg['text_color'])}")
    if sub_cfg.get("outline_color"):
        parts.append(f"OutlineColour={_ass_color(sub_cfg['outline_color'])}")
    if sub_cfg.get("outline_width") is not None:
        parts.append(f"Outline={sub_cfg['outline_width']}")
    if sub_cfg.get("alignment"):
        parts.append(f"Alignment={sub_cfg['alignment']}")
    return ",".join(parts)


def _render_pool_size() -> int:
    """Quantos ffmpeg de render rodar em paralelo.

    Override explicito por env AUTO_CHANNEL_RENDER_WORKERS. Senao: min(8, cpu),
    mas REDUZIDO pela RAM disponivel quando da pra medir (psutil) — cada ffmpeg
    pesado (zoompan/scale 2x) usa ~1-1.5GB e 8 simultaneos estouravam maquinas
    <16GB (incidente). Sem psutil mantem min(8,cpu) (o teto de 1 worker ja removeu
    o multiplicador principal do incidente)."""
    env = os.environ.get("AUTO_CHANNEL_RENDER_WORKERS")
    if env:
        try:
            return max(1, int(env))
        except ValueError:
            pass
    cap = min(8, os.cpu_count() or 4)
    try:
        import psutil  # type: ignore
        vm = psutil.virtual_memory()
        avail_gb = vm.available / (1024 ** 3)
        total_gb = vm.total / (1024 ** 3)
        cap = min(cap, max(1, int(avail_gb // 1.5)))  # ~1.5GB de folga por ffmpeg
        if total_gb < 16:
            cap = min(cap, 4)                          # maquinas pequenas: teto 4
    except Exception:
        pass
    return max(1, cap)


def assemble(spec: VideoSpec, run_dir: Path, config: dict[str, Any]) -> Path:
    fmt = spec.format if spec.format in ASPECT_SIZES else "16:9"
    w, h = ASPECT_SIZES[fmt]
    if not spec.audio_file:
        raise FFmpegError("spec.audio_file ausente — rode a etapa de narração antes da montagem.")
    audio_path = run_dir / spec.audio_file
    if not audio_path.exists():
        raise FFmpegError(f"narração não encontrada: {audio_path}")

    work = run_dir / "_edit"
    work.mkdir(parents=True, exist_ok=True)

    # 0) BANCO de fallback (só stock): usado quando um plano não tem clipe (geração falhou) —
    #    melhor um footage neutro on-niche que uma tela de cor. Se faltar, puxa do Pexels.
    stock_pool: list[str] = []
    has_stock_beats = False
    for b in spec.beats:
        if getattr(b, "kind", "") == "stock":
            has_stock_beats = True
            for c in [b.clip_file] + list(getattr(b, "extra_clips", []) or []):
                if _is_video_file(c):
                    stock_pool.append(c)
    stock_pool = list(dict.fromkeys(stock_pool))
    # Top-up do Pexels SO se o canal usa stock. Canal all-generated (media_mix stock=0)
    # nao deve bater no Pexels nem pra fallback — senao toma 429 a toa (cota 200/h).
    if has_stock_beats and len(stock_pool) < 3:
        try:
            try:
                from .broll import fetch_clips
            except ImportError:
                from auto_channel.broll import fetch_clips
            extra = fetch_clips((config.get("broll") or {}).get("base_queries", []), config, 6)
            stock_pool = list(dict.fromkeys(stock_pool + [str(c) for c in extra if _is_video_file(str(c))]))
        except Exception as exc:
            print(f"  [editor] top-up do banco falhou (ignorado): {exc}", flush=True)

    # 1) cada SHOT -> 1 clipe na duração EXATA, respirando (trim / slow-mo / ken-burns), sem loop.
    #    Os CORTES já foram decididos pelo Editor-IA (shot-list); aqui só realizamos cada plano.
    #    PARALELO: cada shot vira 1 processo FFmpeg em thread separada (CPU+IO bound).
    #    ThreadPool cap=8 evita afogar disco/CPU; saída reagregada por beat.order p/ manter ordem.
    motion_enabled = bool((config.get("editor") or {}).get("motion", True))
    by_order = {b.order: b for b in spec.beats}

    # Monta a lista de tarefas (ordem preservada via beat.order); pula beats sem duração.
    tasks: list[tuple[int, Path, str | None, float, str]] = []
    fallback_beats: list[int] = []  # beats flow/still SEM clipe proprio (geração falhou)
    # Duração POR PLANO cobrindo o silêncio até o próximo bloco — ver
    # duracoes_dos_planos. Sem isto o vídeo sai ~50s mais curto que a narração
    # num vídeo de 30 min, e a imagem adianta progressivamente.
    duracoes = duracoes_dos_planos(spec.beats, _probe_dur(str(audio_path)))
    # RITMO: os cortes saem do SRT de LEGENDA (frase a frase), nao do VEO (8s
    # fixos). Ausente -> subdividir() devolve o plano inteiro e nada muda.
    cortes = _cortes_da_legenda(run_dir / spec.srt_file) if spec.srt_file else []
    if cortes:
        print(f"  [editor] ritmo por frase: {len(cortes)} pontos de corte no SRT de legenda",
              flush=True)
    for beat in spec.beats:
        dur = duracoes.get(beat.order, 0.0)
        if dur <= 0:
            continue
        src = _resolve_source(beat, by_order, stock_pool)
        # Detecta fallback SILENCIOSO: um beat flow/still/real deveria ter clipe
        # proprio (gerado pelo Flow, ou achado pela busca de foto real); se nao
        # tem, _resolve_source o preenche com um clipe do banco de stock
        # (rotativo) ou tela de cor — cena ERRADA. Stock beats usam stock por
        # design, entao so contamos flow/still/real. (O run.py ja aborta em
        # falha EM MASSA via gate; isto avisa as falhas PARCIAIS, antes mudas.)
        # segue a cadeia de clip_ref (mesma lógica do _resolve_source) — um beat só é
        # fallback de verdade se NEM ele NEM a cadeia de reuso chega num clipe real.
        if beat.kind in _KINDS_COM_CLIPE_PROPRIO_ESPERADO and not _follow_ref_chain(beat, by_order):
            fallback_beats.append(beat.order)
        # Um beat pode virar VARIOS planos: mesma imagem, enquadramentos
        # diferentes. Nao custa midia nenhuma -- o que muda e so o ritmo.
        pedacos = subdividir((beat.start_ms or 0) / 1000.0, dur, cortes)
        for k, d in enumerate(pedacos):
            ordem = beat.order * 100 + k          # preserva a ordem do concat
            out = work / f"shot_{ordem:05d}.mp4"
            label = (f"beat {beat.order}.{k} [{beat.kind}] "
                     f"{Path(src).name if src else 'fallback'}")
            tasks.append((ordem, out, src, d, label))

    if not tasks:
        raise FFmpegError("nenhum beat com duração válida para montar.")

    if fallback_beats:
        shown = ", ".join(str(o) for o in fallback_beats[:20])
        more = f" (+{len(fallback_beats) - 20})" if len(fallback_beats) > 20 else ""
        print(f"  [editor] AVISO: {len(fallback_beats)} cena(s) flow/still/real SEM clipe proprio "
              f"-> caíram em footage de banco/cor (geração falhou nesses beats: {shown}{more}). "
              f"Essas cenas terao footage generico, NAO o conteudo planejado.", flush=True)

    max_workers = _render_pool_size()
    rendered: dict[int, Path] = {}
    task_by_order = {order: (out, src, dur, label) for (order, out, src, dur, label) in tasks}
    render_fallbacks: list[int] = []
    print(f"  [editor] render paralelo: {len(tasks)} shots em {max_workers} workers", flush=True)
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        future_to_order = {
            ex.submit(_render_shot, src, dur, w, h, out, order, label,
                      motion=motion_enabled): order
            for (order, out, src, dur, label) in tasks
        }
        for fut in as_completed(future_to_order):
            order = future_to_order[fut]
            try:
                rendered[order] = fut.result()
            except Exception as exc:
                # 1 shot ruim (fonte corrompida, ffmpeg) NAO joga fora os outros 333.
                # Renderiza um fallback de cor pra aquele plano e segue. Se ate o
                # fallback falhar (disco cheio), aí sim aborta.
                out_p, _src, dur_p, label_p = task_by_order[order]
                print(f"  [editor] shot {order} falhou ({exc}); fallback de cor", flush=True)
                rendered[order] = _render_shot(None, dur_p, w, h, out_p, order, label_p, motion=False)
                render_fallbacks.append(order)
    if render_fallbacks:
        print(f"  [editor] {len(render_fallbacks)} shot(s) renderizados como fallback de cor "
              f"(render falhou): {render_fallbacks[:20]}", flush=True)

    # Reagrega na ORDEM CORRETA (ordem dos tasks = ordem dos beats no spec).
    normalized: list[Path] = [rendered[order] for (order, *_rest) in tasks]

    # 2) concat silent beats (same codec/params → safe stream copy)
    concat_file = work / "concat.txt"
    concat_file.write_text(
        "\n".join(f"file '{p.resolve().as_posix()}'" for p in normalized), encoding="utf-8"
    )
    silent = work / "silent.mp4"
    run_ff(["-f", "concat", "-safe", "0", "-i", str(concat_file), "-c", "copy", str(silent)])

    # 3) compõe OVERLAYS sincronizados + (opcional) legendas + narração — uma passada só.
    #    Cada overlay alpha (.mov) é deslocado p/ start_ms (setpts) e composto no footage.
    final = run_dir / (spec.final_output or "video.mp4")
    sub_cfg = config.get("subtitle", {})

    overlays = [o for o in getattr(spec, "overlays", [])
                if o.clip_file and Path(o.clip_file).exists() and o.start_ms is not None]
    overlays.sort(key=lambda o: o.start_ms or 0)

    inputs: list[str] = ["-i", str(silent)]
    for o in overlays:
        inputs += ["-i", o.clip_file]
    inputs += ["-i", str(audio_path)]
    audio_idx = 1 + len(overlays)

    parts: list[str] = []
    cur = "0:v"
    for idx, o in enumerate(overlays, start=1):
        st = max(0.0, (o.start_ms or 0) / 1000.0)
        parts.append(f"[{idx}:v]setpts=PTS+{st:.3f}/TB[ov{idx}]")
        nxt = f"vb{idx}"
        parts.append(f"[{cur}][ov{idx}]overlay=eof_action=pass:repeatlast=0[{nxt}]")
        cur = nxt

    burn = bool(sub_cfg.get("burn_in")) and spec.srt_file and (run_dir / spec.srt_file).exists()
    if burn:
        # Legendas animadas sincronizadas: SRT -> ASS estilizado (pop/fade) -> burn.
        try:
            from auto_channel.captions import build_captions_ass
        except ImportError:
            from .captions import build_captions_ass
        ass_path = build_captions_ass(run_dir / spec.srt_file, run_dir / "captions.ass", config)
        sub_esc = _escape_sub_path(ass_path)
        parts.append(f"[{cur}]subtitles='{sub_esc}'[vout]")
        cur = "vout"

    if parts:
        # filtergraph VAI PRA ARQUIVO (-filter_complex_script), nao pra linha de comando.
        # Um video de 30-45min pode ter dezenas/centenas de overlays -> a string do
        # filter_complex estourava o limite de ~32k chars da linha de comando do Windows
        # e o ffmpeg falhava. Em arquivo nao tem esse teto.
        graph_file = work / "filtergraph.txt"
        graph_file.write_text(";\n".join(parts), encoding="utf-8")
        # Passo mais caro da montagem: re-codifica o video INTEIRO (37 min, medido)
        # pra queimar legenda/overlays. Era 9.2 min so aqui — os "~9 minutos sem
        # explicacao" do levantamento de hoje eram exatamente este `run_ff`.
        #
        # A GPU corta pela metade AQUI (2.05x medido) e nao corta nos shots (1.08x),
        # porque la o gargalo e o Ken Burns, que e CPU. Ver `args_encoder_final`.
        base = [*inputs, "-filter_complex_script", str(graph_file),
                "-map", f"[{cur}]", "-map", f"{audio_idx}:a:0"]
        cauda = ["-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                 "-movflags", "+faststart", "-shortest", str(final)]
        try:
            run_ff([*base, *args_encoder_final(w, h), *cauda])
        except FFmpegError as exc:
            # Driver fora de sync, sessao NVENC ocupada, placa que sumiu: o video
            # nao pode morrer por causa do encoder. Cai pra CPU, que sempre existe.
            if not nvenc_disponivel():
                raise
            print(f"  [editor] NVENC falhou ({str(exc)[:160]}); refazendo na CPU", flush=True)
            run_ff([*base, *ARGS_CPU_FINAL, *cauda])
    else:
        run_ff(["-i", str(silent), "-i", str(audio_path),
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart", "-shortest", str(final)])

    # Limpeza dos temporarios: _edit/ tem 1 shot full-res por beat (334 shots = GBs).
    # Sem isto vazava dezenas de GB/dia com 10 videos. So apaga se o final saiu OK.
    # Mantem com --keep-temp / env AUTO_CHANNEL_KEEP_TEMP=1 (debug).
    keep_temp = (bool((config.get("editor") or {}).get("keep_temp"))
                 or bool(os.environ.get("AUTO_CHANNEL_KEEP_TEMP")))
    if not keep_temp and final.exists() and final.stat().st_size > 0:
        shutil.rmtree(work, ignore_errors=True)
    return final
