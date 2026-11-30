"""Legendas animadas sincronizadas (estilo karaokê): converte o SRT do Dark Planner
(blocos de ~4 palavras, já com timing real) num ASS estilizado — fonte pesada, grande,
centralizado embaixo, com a PALAVRA ATIVA em destaque (accent) conforme é falada.
Burnado pelo FFmpeg no editor.
"""
from __future__ import annotations

from pathlib import Path

try:
    from auto_channel.overlays import parse_srt
except ImportError:
    from .overlays import parse_srt


def _ass_ts(ms: int) -> str:
    ms = max(0, int(ms))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h}:{m:02d}:{s:02d}.{ms // 10:02d}"


def _ass_color(hexstr: str) -> str:
    """#RRGGBB -> &H00BBGGRR (ASS, opaco)."""
    h = (hexstr or "").lstrip("#")
    if len(h) != 6:
        return "&H00FFFFFF"
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H00{b}{g}{r}".upper()


def _word_bounds(start: int, end: int, words: list[str]) -> list[tuple[int, int]]:
    """Distribui [start,end] entre as palavras, proporcional ao tamanho (proxy de duração)."""
    weights = [max(1, len(w)) for w in words]
    total = sum(weights)
    bounds: list[tuple[int, int]] = []
    cur = start
    span = max(1, end - start)
    for w in weights:
        nxt = cur + span * w / total
        bounds.append((int(round(cur)), int(round(nxt))))
        cur = nxt
    bounds[-1] = (bounds[-1][0], end)
    return bounds


def build_captions_ass(srt_path: Path, ass_path: Path, config: dict) -> Path:
    sub = config.get("subtitle", {})
    font = sub.get("caption_font") or "Arial Black"
    size = int(sub.get("caption_size") or 70)
    primary = _ass_color(sub.get("text_color") or "#FFFFFF")
    outline_c = _ass_color(sub.get("outline_color") or "#000000")
    ow = sub.get("outline_width", 4)
    shadow = sub.get("caption_shadow", 2)
    marginv = int(sub.get("caption_margin_v") or 110)
    case = (sub.get("case") or "normal").lower()
    karaoke = sub.get("caption_karaoke", True)
    accent = _ass_color(((config.get("graphic") or {}).get("theme") or {}).get("accent") or "#FF7A45")

    entries = parse_srt(srt_path)
    out: list[str] = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: 1920",
        "PlayResY: 1080",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        ("Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
         "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
         "Alignment, MarginL, MarginR, MarginV, Encoding"),
        (f"Style: Cap,{font},{size},{primary},{primary},{outline_c},&H64000000,-1,0,0,0,100,100,0,0,1,"
         f"{ow},{shadow},2,140,140,{marginv},1"),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for start, end, txt in entries:
        t = " ".join((txt or "").split())
        if not t:
            continue
        if case == "upper":
            t = t.upper()
        words = t.split()
        if not karaoke or len(words) == 1:
            out.append(f"Dialogue: 0,{_ass_ts(start)},{_ass_ts(end)},Cap,,0,0,0,,{{\\fad(70,60)}}{t}")
            continue
        # Karaokê: uma linha por palavra ativa (palavra ativa em accent, resto branco).
        bounds = _word_bounds(start, end, words)
        n = len(words)
        for i, (ws, we) in enumerate(bounds):
            if we <= ws:
                continue
            parts = []
            for j, w in enumerate(words):
                parts.append(f"{{\\1c{accent}}}{w}{{\\r}}" if j == i else w)
            fade = "{\\fad(70,0)}" if i == 0 else ("{\\fad(0,60)}" if i == n - 1 else "")
            out.append(f"Dialogue: 0,{_ass_ts(ws)},{_ass_ts(we)},Cap,,0,0,0,,{fade}{' '.join(parts)}")
    Path(ass_path).parent.mkdir(parents=True, exist_ok=True)
    Path(ass_path).write_text("\n".join(out), encoding="utf-8")
    return Path(ass_path)
