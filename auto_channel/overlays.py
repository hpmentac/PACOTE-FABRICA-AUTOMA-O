"""Overlays sincronizados: acha o `trigger_phrase` de cada overlay no SRT da narração
(timestamp exato) e renderiza cada um como clipe Remotion ALPHA (ProRes 4444) que o
editor compõe SOBRE o footage. É o que dá o 'sempre sincronizado com o roteiro'.
"""
from __future__ import annotations

import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9 ]+", " ", s)


def parse_srt(path: Path) -> list[tuple[int, int, str]]:
    """[(start_ms, end_ms, texto)] a partir de um .srt."""
    text = Path(path).read_text(encoding="utf-8")
    out: list[tuple[int, int, str]] = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.strip().splitlines()
        ti = next((i for i, l in enumerate(lines) if "-->" in l), None)
        if ti is None:
            continue
        stamps = re.findall(r"(\d+):(\d+):(\d+)[,.](\d+)", lines[ti])
        if len(stamps) < 2:
            continue

        def _ms(t: tuple[str, str, str, str]) -> int:
            h, m, s, ms = t
            return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(ms)

        txt = " ".join(lines[ti + 1:]).strip()
        out.append((_ms(stamps[0]), _ms(stamps[1]), txt))
    return out


def _word_timeline(entries: list[tuple[int, int, str]]) -> list[tuple[int, str]]:
    """(start_ms, palavra_normalizada) — distribui o tempo do bloco entre suas palavras."""
    words: list[tuple[int, str]] = []
    for start, end, txt in entries:
        ws = _norm(txt).split()
        if not ws:
            continue
        span = max(1, end - start)
        for i, w in enumerate(ws):
            words.append((start + int(span * i / len(ws)), w))
    return words


def find_phrase_ms(entries: list[tuple[int, int, str]], phrase: str, after_ms: int = -1) -> int | None:
    """start_ms onde `phrase` é falada (>= after_ms). Match CONTÍGUO da frase; senão a palavra
    mais distintiva (len>=4). NÃO cai em palavra comum solta (ex.: 'o'/'a'/'de') — esse fallback
    frouxo era a causa de overlay ancorar no tempo ERRADO. Sem âncora confiável -> None (o
    chamador faz a 2ª chance sem ordem; se ainda None, pula o overlay em vez de errar o lugar)."""
    words = _word_timeline(entries)
    pw = _norm(phrase).split()
    if not pw or not words:
        return None
    wl = [w for _, w in words]
    n = len(pw)
    # 1) match contíguo da frase inteira (o mais confiável)
    for i in range(len(wl) - n + 1):
        if words[i][0] <= after_ms:
            continue
        if wl[i:i + n] == pw:
            return words[i][0]
    # 2) palavra distintiva (longa o bastante p/ não ser artigo/preposição comum)
    key = max(pw, key=len)
    if len(key) >= 4:
        for ms, w in words:
            if ms > after_ms and w == key:
                return ms
    return None


def compute_rise_ms(entries: list[tuple[int, int, str]], phrase: str, start_ms: int,
                    *, default_ms: int = 1500, max_ms: int = 3500) -> int:
    """Quanto tempo (ms) a FALA do dado dura a partir de start_ms — p/ as colunas do gráfico
    SUBIREM nesse tempo (sincronizadas com a fala). Casa a frase no stream e mede do início ao
    fim dela. Fallback: default_ms. Clamp em [default_ms, max_ms]."""
    words = _word_timeline(entries)
    pw = _norm(phrase).split()
    if not pw or not words:
        return default_ms
    wl = [w for _, w in words]
    n = len(pw)
    for i in range(len(wl) - n + 1):
        if abs(words[i][0] - start_ms) > 60:
            continue
        if wl[i:i + n] == pw:
            end = words[i + n][0] if i + n < len(words) else words[i + n - 1][0] + 400
            return max(default_ms, min(max_ms, end - start_ms))
    return default_ms


def _compute_item_reveals(entries: list[tuple[int, int, str]], ov) -> None:
    """Para um overlay com `items` (CompareOverlay), calcula quando CADA item deve SUBIR =
    quando seu RÓTULO é falado no SRT (offset em ms relativo ao início do overlay). Assim a
    coluna do 'carro' sobe ao se falar 'carro', a do 'caminhão' ao se falar 'caminhão'. Busca
    em ORDEM (cada rótulo após o anterior, p/ revelar na sequência da fala). Sem match -> stagger
    'premium' de 0.5s. O resultado vai em props.items[i]['revealMs'] (a composição usa)."""
    if not isinstance(ov.props, dict):
        return
    items = ov.props.get("items")
    if not isinstance(items, list) or not items:
        return
    base = ov.start_ms or 0
    window = (ov.end_ms or base) - base
    max_reveal = max(0, window - 1500)   # deixa ~1.5s p/ a barra subir + segurar DENTRO da janela
    after = base - 1500  # o rótulo pode ter sido dito um pouco antes do card entrar
    prev = -800
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            continue
        label = str(it.get("label") or "").strip()
        ms = find_phrase_ms(entries, label, after_ms=after) if label else None
        rel = None
        if ms is not None:
            r = max(0, ms - base)
            if r <= max_reveal and r > prev:     # rótulo DENTRO da janela e após o item anterior
                rel = r
                after = ms
        if rel is None:                          # rótulo fora da janela / não achado -> stagger curto
            rel = min(max_reveal, prev + 800)
        it["revealMs"] = rel
        prev = rel


def sync_overlays(spec, run_dir: Path, *, lead_ms: int = 250, min_dur_ms: int = 5000,
                  gap_ms: int = 400) -> dict:
    """Preenche start_ms/end_ms de cada overlay a partir do SRT. Ancora na frase (lead-in de
    `lead_ms` p/ o card já estar entrando quando o dado é falado), garante `min_dur_ms` na tela
    (não some rápido) e CORTA a duração p/ não invadir o próximo overlay (gap `gap_ms`)."""
    srt = run_dir / (spec.srt_file or "narracao.srt")
    stats = {"synced": 0, "missed": 0}
    if not srt.exists():
        print(f"overlays: SRT não encontrado ({srt}); sem sincronizar", flush=True)
        return stats
    entries = parse_srt(srt)
    # 1) ancora cada overlay (busca estrita; 2ª chance sem ordem; senão pula)
    anchored = []
    last = -1
    for ov in spec.overlays:
        start = find_phrase_ms(entries, ov.trigger_phrase, after_ms=last)
        if start is None:
            start = find_phrase_ms(entries, ov.trigger_phrase, after_ms=-1)
        # CompareOverlay: ancora QUANDO A COMPARAÇÃO COMEÇA (1º item falado) — assim a coluna do
        # 1º item sobe e as seguintes sobem em sequência conforme cada rótulo é dito. Sem isso, se
        # os rótulos foram ditos antes do trigger, as colunas subiriam todas juntas.
        if ov.composition == "CompareOverlay" and isinstance(ov.props, dict):
            its = ov.props.get("items") or []
            if its and isinstance(its[0], dict):
                t0 = find_phrase_ms(entries, str(its[0].get("label") or ""), after_ms=last)
                if t0 is not None and (start is None or t0 < start):
                    start = t0
        if start is None:
            print(f"overlays: trigger '{ov.trigger_phrase[:40]}' não encontrado no SRT; pulando", flush=True)
            stats["missed"] += 1
            continue
        anchored.append((start, ov))
        last = start
    # 2) ordena por tempo real e calcula duração adaptativa (sem invadir o próximo)
    anchored.sort(key=lambda p: p[0])
    for i, (start, ov) in enumerate(anchored):
        rise = compute_rise_ms(entries, ov.trigger_phrase, start)
        s = max(0, start - lead_ms)
        end = s + max(min_dur_ms, int(ov.duration_s * 1000))
        nxt = anchored[i + 1][0] if i + 1 < len(anchored) else None
        if nxt is not None:
            end = min(end, max(s + 1500, nxt - lead_ms - gap_ms))  # nunca < 1.5s visível
        ov.start_ms = s
        ov.end_ms = end
        if isinstance(ov.props, dict):
            ov.props["riseInSeconds"] = round(rise / 1000.0, 2)
            _compute_item_reveals(entries, ov)   # cada coluna sobe quando seu rótulo é falado
        stats["synced"] += 1
        print(f"overlays: '{ov.composition}' @ {start/1000:.1f}s "
              f"({(end-s)/1000:.1f}s, trigger: {ov.trigger_phrase[:36]})", flush=True)
    return stats


def resolve_overlays(spec, run_dir: Path, config: dict) -> dict:
    """Sincroniza + renderiza cada overlay como ProRes alpha (.mov)."""
    try:
        from auto_channel.remotion_runner import render_overlay
    except ImportError:
        from .remotion_runner import render_overlay

    sstats = sync_overlays(spec, run_dir)
    out_dir = run_dir / "overlays"
    theme = (config.get("graphic") or {}).get("theme") or {}
    stats = {"rendered": 0, "skipped": 0, "failed": 0, **sstats}

    # Sincronia (acima) é SERIAL e precisa terminar antes do render — props.durationInSeconds
    # depende de start_ms/end_ms. Aqui em diante é só I/O+CPU isolado por overlay -> paraleliza.
    # 1) prepara as tarefas (skip incremental p/ --from-spec: clip_file já existente)
    tasks: list[tuple[int, object, dict, Path]] = []
    for i, ov in enumerate(spec.overlays):
        if ov.start_ms is None:
            continue  # não sincronizou -> não renderiza
        if ov.clip_file and Path(ov.clip_file).exists():
            stats["skipped"] += 1
            continue
        props = dict(ov.props or {})
        # duração do .mov = a JANELA sincronizada (já cortada p/ não invadir o próximo overlay),
        # não o duration_s bruto do roteiro — senão o clipe fica longo e dois gráficos se sobrepõem.
        dur_ms = (ov.end_ms - ov.start_ms) if ov.end_ms else int(ov.duration_s * 1000)
        props["durationInSeconds"] = round(max(2.0, dur_ms / 1000.0), 2)
        if theme and "theme" not in props:
            props["theme"] = theme
        out = out_dir / f"ov_{i:02d}.mov"
        tasks.append((i, ov, props, out))

    def _render_one(task: tuple[int, object, dict, Path]) -> tuple[object, Path, Exception | None]:
        _, ov_, props_, out_ = task
        print(f"overlays: render {ov_.composition} -> {out_.name}", flush=True)
        try:
            render_overlay(ov_.composition, props_, out_)
            return (ov_, out_, None)
        except Exception as exc:
            return (ov_, out_, exc)

    # 2) renderiza em paralelo. Remotion = Chromium-headless; 4 workers satura sem swap.
    # Sem Lock: agregamos no thread principal a partir dos resultados (mais simples e à prova
    # de race). Prints saem fora de ordem (esperado).
    if tasks:
        with ThreadPoolExecutor(max_workers=4) as pool:
            for fut in as_completed([pool.submit(_render_one, t) for t in tasks]):
                ov_, out_, exc = fut.result()
                if exc is None:
                    ov_.clip_file = str(out_.resolve())
                    stats["rendered"] += 1
                else:
                    print(f"overlays: {ov_.composition} FALHOU {exc}", flush=True)
                    stats["failed"] += 1
    return stats
