from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .darkplanner_client import DarkPlannerClient
from .mediautil import concat_audio, probe_duration_ms
from .schemas import Beat, VideoSpec

# Dark Planner's per-audio cap is huge (150k no plano pro, 200k no Plus — check
# GET /usage), so a ~10-min script fits in ONE job (1 credit). Chunking stays only
# as a safety net for very long scripts. Override per channel via voice.max_chars_per_job.
# O cap efetivo vem de usage() (_resolve_max_chars); este é só o fallback quando a
# leitura de usage falha — alinhado ao plano pro (150k) pra não rejeitar roteiro que
# a conta aguenta.
DEFAULT_MAX_CHARS = 150_000

_SRT_TIME = re.compile(r"(\d\d):(\d\d):(\d\d)[,.](\d\d\d)")


def _srt_ms(token: str) -> int:
    m = _SRT_TIME.search(token)
    if not m:
        return 0
    h, mm, s, ms = (int(x) for x in m.groups())
    return ((h * 60 + mm) * 60 + s) * 1000 + ms


def parse_srt_words(srt: str, offset_ms: int = 0) -> list[dict[str, Any]]:
    """Parse an SRT into a per-WORD stream [{start_ms, end_ms, word}].

    Robust to cue granularity: Dark Planner's srt_url is word-by-word, but if a cue
    ever holds several words, its [start,end] span is interpolated evenly across them
    so the positional beat alignment below still gets one entry per spoken word.
    """
    words: list[dict[str, Any]] = []
    blocks = re.split(r"\n\s*\n", srt.strip())
    for block in blocks:
        lines = [l for l in block.splitlines() if l.strip()]
        if len(lines) < 2:
            continue
        time_line = next((l for l in lines if "-->" in l), None)
        if not time_line:
            continue
        start_raw, _, end_raw = time_line.partition("-->")
        text = " ".join(l for l in lines if "-->" not in l and not l.strip().isdigit())
        text = re.sub(r"<[^>]+>", "", text).strip()  # strip any <font>/<b> tags
        if not text:
            continue
        start = _srt_ms(start_raw) + offset_ms
        end = _srt_ms(end_raw) + offset_ms
        toks = text.split()
        if len(toks) <= 1:
            words.append({"start_ms": start, "end_ms": end, "word": text})
            continue
        span = max(0, end - start)
        step = span / len(toks)
        for k, tok in enumerate(toks):
            ws = int(start + step * k)
            we = end if k == len(toks) - 1 else int(start + step * (k + 1))
            words.append({"start_ms": ws, "end_ms": we, "word": tok})
    return words


def _norm(w: str) -> str:
    return re.sub(r"[^0-9a-zà-ú]+", "", w.lower())


def assign_beat_timings(spec: VideoSpec, words: list[dict[str, Any]]) -> None:
    """Positionally align each beat's text to the SRT word stream by word count."""
    if not words:
        return
    cursor = 0
    total = len(words)
    for beat in spec.beats:
        n = len([t for t in beat.text.split() if _norm(t)])
        if n <= 0:
            continue
        start_idx = min(cursor, total - 1)
        end_idx = min(cursor + n - 1, total - 1)
        beat.start_ms = words[start_idx]["start_ms"]
        beat.end_ms = words[end_idx]["end_ms"]
        cursor = end_idx + 1
    # Make sure the last beat extends to the end of the audio.
    if spec.beats:
        spec.beats[-1].end_ms = max(spec.beats[-1].end_ms or 0, words[-1]["end_ms"])


def _split_paragraphs(text: str) -> list[str]:
    """Split o roteiro cru do usuario em paragrafos nao vazios."""
    paras = [p.strip() for p in re.split(r"\n\s*\n+", text) if p.strip()]
    if paras:
        return paras
    # fallback: 1 paragrafo so com tudo
    cleaned = text.strip()
    return [cleaned] if cleaned else []


def _split_long_paragraph(para: str, max_chars: int) -> list[str]:
    """Quebra paragrafo gigante em pedacos por sentenca <= max_chars."""
    if len(para) <= max_chars:
        return [para]
    sentences = re.split(r"(?<=[.!?])\s+", para)
    out: list[str] = []
    cur = ""
    for s in sentences:
        s = s.strip()
        if not s:
            continue
        if cur and len(cur) + 1 + len(s) > max_chars:
            out.append(cur)
            cur = s
        else:
            cur = f"{cur} {s}".strip()
    if cur:
        out.append(cur)
    return out or [para[:max_chars]]


def build_spec_from_script(
    script_text: str,
    config: dict[str, Any],
    *,
    title: str | None = None,
    max_chars_per_beat: int = 50_000,
) -> VideoSpec:
    """Cria um VideoSpec MINIMAL a partir do roteiro cru do usuario.

    Cada paragrafo vira 1 Beat de `development` (texto preservado VERBATIM). Esses
    beats sao SOMENTE para chunkar a sintese TTS — o Visual Director substitui por
    shots reais a partir do SRT VEO depois.

    Title: vem do `title` explicito; senao da 1a linha; senao do nicho.
    """
    text = (script_text or "").strip()
    if not text:
        raise ValueError("script vazio")
    # Teto alinhado ao cap do plano pro (DEFAULT_MAX_CHARS=150k). O SRT VEO só sai em
    # TTS single-chunk; acima disso o synthesize aborta ANTES de gastar crédito (guard
    # multi-chunk). Este limite é a rejeição precoce pra roteiro que não caberia em 1
    # job de jeito nenhum. Amarrado à constante pra não dessincronizar.
    if len(text) > DEFAULT_MAX_CHARS:
        raise SystemExit(
            f"roteiro com {len(text):,} chars > {DEFAULT_MAX_CHARS // 1000}k (cap do plano "
            "pro): o SRT VEO só sai em single-chunk TTS; reduza ou divida em vídeos menores."
        )
    paragraphs: list[str] = []
    for para in _split_paragraphs(text):
        paragraphs.extend(_split_long_paragraph(para, max_chars_per_beat))

    derived_title = title
    if not derived_title:
        first_line = text.splitlines()[0].strip()
        derived_title = first_line[:80] if len(first_line) >= 8 else (
            f"{config.get('niche') or 'video'} {config.get('sub_niche') or ''}".strip()
        )
    fmt = str(config.get("format") or "16:9")
    spec = VideoSpec(
        title=derived_title,
        format=fmt,
        niche=str(config.get("niche") or ""),
        sub_niche=str(config.get("sub_niche") or ""),
        target_duration_seconds=int(config.get("target_duration_seconds") or 600),
        beats=[
            Beat(order=i, beat_type="development", text=p, broll_queries=[], kind="stock")
            for i, p in enumerate(paragraphs, 1)
        ],
    )
    return spec


def _chunk_script(spec: VideoSpec, max_chars: int) -> list[str]:
    """Group consecutive beats into TTS chunks under max_chars (1 credit each)."""
    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for beat in spec.beats:
        t = beat.text.strip()
        if not t:
            continue
        add = len(t) + 2
        if cur and cur_len + add > max_chars:
            chunks.append("\n\n".join(cur))
            cur, cur_len = [], 0
        cur.append(t)
        cur_len += add
    if cur:
        chunks.append("\n\n".join(cur))
    return chunks or [spec.script_text]


def list_voices(api_key: str | None = None) -> list[dict]:
    return DarkPlannerClient(api_key).list_voices()


def _resolve_max_chars(voice_cfg: dict[str, Any], client: DarkPlannerClient) -> int:
    override = int(voice_cfg.get("max_chars_per_job") or 0)
    if override > 0:
        return override
    try:
        cap = int(client.usage().get("max_characters_per_audio") or 0)
    except Exception:
        cap = 0
    return cap if cap > 0 else DEFAULT_MAX_CHARS


def synthesize(spec: VideoSpec, run_dir: Path, config: dict[str, Any],
               api_key: str | None = None) -> VideoSpec:
    """Generate narration MP3 + word SRT via Dark Planner, and fill beat timings."""
    voice_cfg = config.get("voice", {})
    voice_id = voice_cfg.get("voice_id")
    if not voice_id:
        raise RuntimeError(
            "voice.voice_id vazio na config do canal. Rode "
            "`python -m auto_channel.voice --list-voices` (com DARKPLANNER_API_KEY) "
            "e preencha channels/<slug>.json."
        )
    sub_cfg = config.get("subtitle", {})
    is_multivoice = bool(voice_cfg.get("is_multivoice"))

    # Generation knobs (all optional; omitted when absent so the API uses its defaults).
    gen_opts: dict[str, Any] = {}
    if voice_cfg.get("speed") is not None:
        gen_opts["speed"] = voice_cfg["speed"]
    if voice_cfg.get("volume") is not None:
        gen_opts["volume"] = voice_cfg["volume"]
    if sub_cfg.get("words_per_line") is not None:
        gen_opts["subtitle_words"] = sub_cfg["words_per_line"]
    if sub_cfg.get("case") is not None:
        gen_opts["subtitle_case"] = sub_cfg["case"]
    if sub_cfg.get("natural_break") is not None:
        gen_opts["subtitle_natural_break"] = sub_cfg["natural_break"]
    if is_multivoice:
        gen_opts["is_multivoice"] = True

    client = DarkPlannerClient(api_key)
    run_dir.mkdir(parents=True, exist_ok=True)
    parts_dir = run_dir / "_audio_parts"
    parts_dir.mkdir(exist_ok=True)

    max_chars = _resolve_max_chars(voice_cfg, client)
    chunks = _chunk_script(spec, max_chars)

    # GUARD anti-desperdicio: o SRT VEO (base do Visual Director) so sai em TTS
    # SINGLE-CHUNK. Se o roteiro gera 2+ chunks, o SRT VEO nunca vem e o Visual
    # Director quebra DEPOIS de ja ter gasto o credito do TTS. Aborta AGORA, antes
    # do primeiro create_job (1 credito), com erro claro. (allow_multichunk=true no
    # voice do canal libera o caso raro sem Visual Director.)
    if len(chunks) > 1 and not voice_cfg.get("allow_multichunk"):
        total = sum(len(c) for c in chunks)
        raise RuntimeError(
            f"Roteiro gera {len(chunks)} chunks de TTS (cap {max_chars:,} chars/chunk; "
            f"total ~{total:,} chars). O SRT VEO (base do Visual Director) so sai em TTS "
            f"SINGLE-CHUNK — multi-chunk quebraria o pipeline DEPOIS de gastar credito. "
            f"Reduza o roteiro pra caber em 1 chunk (<{max_chars:,} chars) e rode de novo. "
            f"Abortei ANTES do TTS pra NAO gastar credito a toa."
        )

    mp3_parts: list[Path] = []
    all_words: list[dict[str, Any]] = []
    raw_srt_single: str | None = None
    veo_single: str | None = None
    offset_ms = 0

    for i, chunk in enumerate(chunks, 1):
        job_id = client.create_job(
            chunk, voice_id, title=f"{spec_title_slug(spec)}_{i:02d}", **gen_opts
        )
        client.poll_job(job_id)
        urls = client.get_download(job_id)

        mp3 = parts_dir / f"part_{i:02d}.mp3"
        mp3.write_bytes(client.download_audio(urls))
        mp3_parts.append(mp3)

        try:
            srt = client.download_srt(urls)
            if srt:
                if len(chunks) == 1:
                    raw_srt_single = srt
                all_words.extend(parse_srt_words(srt, offset_ms=offset_ms))
        except Exception as exc:
            # SRT é a fonte da verdade do tempo (plano visual SRT-driven). Se falhar, AVISA
            # — senão o run.py aborta depois com um erro opaco de "SRT ausente".
            print(f"  AVISO: SRT do chunk {i} indisponível ({exc}); se nenhum chunk tiver "
                  f"SRT, o plano visual SRT-driven ficará bloqueado.", flush=True)
        if len(chunks) == 1:
            try:
                veo_single = client.download_srt_veo(urls)
            except Exception:
                veo_single = None
        offset_ms += probe_duration_ms(mp3)

    audio_path = run_dir / "narracao.mp3"
    concat_audio(mp3_parts, audio_path)
    spec.audio_file = audio_path.name

    if all_words:
        srt_path = run_dir / "narracao.srt"
        # Single chunk: keep the provider's exact SRT (preserves its grouping/casing).
        # Multi-chunk: re-emit word cues with cumulative offsets so the timeline is right.
        srt_path.write_text(raw_srt_single or _words_to_srt(all_words), encoding="utf-8")
        spec.srt_file = srt_path.name
        assign_beat_timings(spec, all_words)
    else:
        _equal_split_timings(spec, probe_duration_ms(audio_path))

    # SRT VEO (8s blocks) for phase-2 generated scenes — saved when single chunk.
    if veo_single:
        veo_path = run_dir / "narracao.veo.srt"
        veo_path.write_text(veo_single, encoding="utf-8")
        spec.srt_veo_file = veo_path.name

    return spec


def _equal_split_timings(spec: VideoSpec, total_ms: int) -> None:
    """Fallback: split the audio duration across beats proportional to word count."""
    weights = [max(1, len(b.text.split())) for b in spec.beats]
    s = sum(weights) or 1
    t = 0
    for beat, w in zip(spec.beats, weights):
        dur = int(total_ms * w / s)
        beat.start_ms = t
        beat.end_ms = t + dur
        t += dur
    if spec.beats:
        spec.beats[-1].end_ms = total_ms


def _words_to_srt(words: list[dict[str, Any]]) -> str:
    def fmt(ms: int) -> str:
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    out = []
    for i, w in enumerate(words, 1):
        out.append(f"{i}\n{fmt(w['start_ms'])} --> {fmt(w['end_ms'])}\n{w['word']}\n")
    return "\n".join(out)


def spec_title_slug(spec: VideoSpec) -> str:
    from .schemas import slugify
    return slugify(spec.title, "video")[:40]


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Lista vozes do Dark Planner (precisa DARKPLANNER_API_KEY).")
    ap.add_argument("--list-voices", action="store_true")
    ap.add_argument("--gender", default=None, help="filtra por substring (ex.: male, female)")
    args = ap.parse_args()
    if args.list_voices:
        for v in list_voices():
            line = f"{v.get('id')}  {v.get('name')}  {v.get('gender', '')}  {v.get('preview_url', '')}"
            if not args.gender or args.gender.lower() in line.lower():
                print(line)
