from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import requests

from .schemas import VideoSpec, slugify

PEXELS_SEARCH = "https://api.pexels.com/videos/search"
PIXABAY_SEARCH = "https://pixabay.com/api/videos/"

# Global B-roll cache (reused across videos → cheaper at scale).
CACHE_DIR = Path(__file__).resolve().parent / "_broll_cache"


class BrollError(RuntimeError):
    pass


def _pexels_best_mp4(video: dict, min_h: int = 720) -> str | None:
    files = [f for f in video.get("video_files", []) if f.get("file_type") == "video/mp4"]
    if not files:
        return None
    # prefer the smallest file whose height >= min_h (saves disk, enough for 1080p timeline)
    tall = sorted([f for f in files if (f.get("height") or 0) >= min_h], key=lambda f: f.get("height") or 0)
    chosen = tall[0] if tall else sorted(files, key=lambda f: f.get("height") or 0, reverse=True)[0]
    return chosen.get("link")


def _search_pexels(query: str, key: str, orientation: str, *, max_retries: int = 3) -> str | None:
    """Busca no Pexels. Trata 429 (rate limit, free=200 req/h) com backoff em vez de
    confundir com 'sem resultado' (antes um 429 caia em fallback de cor, silencioso)."""
    backoff = 5.0
    for attempt in range(max_retries):
        try:
            r = requests.get(
                PEXELS_SEARCH,
                headers={"Authorization": key},
                params={"query": query, "orientation": orientation, "per_page": 5, "size": "medium"},
                timeout=30,
            )
        except requests.RequestException:
            return None
        if r.status_code == 429:
            wait = r.headers.get("Retry-After")
            try:
                wait_s = float(wait) if wait else backoff
            except (TypeError, ValueError):
                wait_s = backoff
            wait_s = min(max(wait_s, 1.0), 60.0)
            print(f"  [broll] Pexels 429 (rate limit) em '{query}'; aguardando {wait_s:.0f}s "
                  f"(tentativa {attempt + 1}/{max_retries})", flush=True)
            time.sleep(wait_s)
            backoff = min(backoff * 2, 60.0)
            continue
        if r.status_code != 200:
            return None
        for video in r.json().get("videos", []):
            link = _pexels_best_mp4(video)
            if link:
                return link
        return None
    print(f"  [broll] Pexels segue em 429 apos {max_retries} tentativas em '{query}' "
          f"(cota de 200 req/h estourada — esse beat vai cair em fallback)", flush=True)
    return None


def _search_pixabay(query: str, key: str) -> str | None:
    r = requests.get(
        PIXABAY_SEARCH,
        params={"key": key, "q": query, "per_page": 5, "video_type": "film"},
        timeout=30,
    )
    if r.status_code != 200:
        return None
    for hit in r.json().get("hits", []):
        vids = hit.get("videos", {})
        for q in ("large", "medium", "small"):
            url = (vids.get(q) or {}).get("url")
            if url:
                return url
    return None


def _download(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with requests.get(url, stream=True, timeout=120) as r:
        r.raise_for_status()
        with open(dest, "wb") as fh:
            for chunk in r.iter_content(chunk_size=1 << 16):
                if chunk:
                    fh.write(chunk)
    return dest


def fetch_clips(queries: list[str], config: dict[str, Any], n_wanted: int = 1, *,
                pexels_key: str | None = None, pixabay_key: str | None = None) -> list[Path]:
    """Baixa até n_wanted clipes DISTINTOS (1 por query), cacheando por slug.
    Várias queries -> vários clipes -> o editor corta entre eles dentro do beat."""
    broll = config.get("broll", {})
    orientation = broll.get("orientation", "landscape")
    pexels_key = pexels_key or os.environ.get("PEXELS_API_KEY")
    pixabay_key = pixabay_key or os.environ.get("PIXABAY_API_KEY")
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

    out: list[Path] = []
    seen: set[str] = set()
    for query in queries:
        if len(out) >= n_wanted:
            break
        if not (query or "").strip():
            continue  # query vazia -> Pexels devolve resultado arbitrario/irrelevante
        cached = CACHE_DIR / f"{slugify(query)}.mp4"
        if cached.exists() and cached.stat().st_size > 0:
            if str(cached) not in seen:
                out.append(cached)
                seen.add(str(cached))
            continue
        link = None
        if pexels_key:
            link = _search_pexels(query, pexels_key, orientation)
        if not link and pixabay_key:
            link = _search_pixabay(query, pixabay_key)
        if link:
            try:
                p = _download(link, cached)
                if str(p) not in seen:
                    out.append(p)
                    seen.add(str(p))
            except Exception:
                continue
    return out


def fetch_clip(queries: list[str], config: dict[str, Any], *,
               pexels_key: str | None = None, pixabay_key: str | None = None) -> Path | None:
    """Compat: 1 clipe (o primeiro que resolver)."""
    clips = fetch_clips(queries, config, 1, pexels_key=pexels_key, pixabay_key=pixabay_key)
    return clips[0] if clips else None


def resolve_broll(spec: VideoSpec, config: dict[str, Any], *,
                  pexels_key: str | None = None, pixabay_key: str | None = None) -> dict[str, int]:
    """Preenche clip_file + extra_clips de cada beat stock. Returns {found, missing}.

    Downloads run in parallel (I/O bound). max_workers=8 é um teto conservador
    pra nao estourar o rate limit free do Pexels (200 req/h) — cada beat pode
    disparar 1-3 buscas + downloads. O cache em CACHE_DIR (slug por query) ja
    deduplica chamadas repetidas entre beats.
    """
    bcfg = config.get("broll", {})
    base_q = bcfg.get("base_queries", [])
    clips_per_beat = max(1, int(bcfg.get("clips_per_beat", 3)))

    stock_beats = [b for b in spec.beats if b.kind == "stock" and getattr(b, "clip_ref", None) is None]
    if not stock_beats:
        return {"found": 0, "missing": 0}

    # Cada thread baixa o(s) clipe(s) do seu proprio beat e devolve o resultado.
    # Sem estado compartilhado: a mutacao do beat e local (1 thread por beat)
    # e a agregacao de {found, missing} acontece DEPOIS, na thread principal.
    def _work(beat):
        queries = list(beat.broll_queries) + base_q
        clips = fetch_clips(queries, config, clips_per_beat,
                            pexels_key=pexels_key, pixabay_key=pixabay_key)
        return beat, clips

    found = missing = 0
    max_workers = min(8, len(stock_beats))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(_work, b) for b in stock_beats]
        for fut in as_completed(futures):
            beat, clips = fut.result()
            if clips:
                beat.clip_file = str(clips[0].resolve())
                beat.extra_clips = [str(c.resolve()) for c in clips[1:]]
                found += 1
            else:
                missing += 1
    return {"found": found, "missing": missing}
