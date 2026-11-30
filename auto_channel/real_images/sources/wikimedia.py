"""Wikimedia Commons — API pública, sem chave, sem navegador.

Medido em 2026-08-12: 561-1097 ms por consulta. Devolve dimensão, licença e
descrição em texto — é a fonte com o melhor material para a conferência, e a
única sem risco de direito autoral.
"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from html import unescape

from ..types import ImageHit

API = "https://commons.wikimedia.org/w/api.php"
UA = "SyntaxDocBot/0.1 (automacao de canal; contato via repositorio)"

_TAG = re.compile(r"<[^>]+>")
_ESPACO = re.compile(r"\s+")
_ESPACO_ANTES_DE_PONTUACAO = re.compile(r"\s+([,.;:!?)])")


def _limpar(texto: str) -> str:
    """Tira HTML, desescapa entidade e normaliza espaço. A descrição do
    Commons vem com <a>, <div> E entidade (&amp;, &#x27;) — é HTML de
    verdade, não texto puro.

    Cada tag vira um espaço (não vira ""), porque duas tags coladas sem espaço
    no HTML original ("<b>Foo</b><i>Bar</i>") não podem grudar as palavras
    ("FooBar"). O preço é a pontuação que ficava colada no fechamento da tag
    ("Vargas</a>, 1930" -> "Vargas , 1930") — corrigido no passo seguinte.

    unescape() roda DEPOIS de tirar a tag, nunca antes: um "&lt;script&gt;" no
    texto original não é uma tag de verdade (não tem os caracteres < e >
    literais — _TAG não casa nele). Se desescapássemos ANTES, viraria
    "<script>" de verdade bem a tempo de ser comido pelo _TAG.sub deste mesmo
    passo, trocando texto visível por espaço. Achado da revisão da fonte
    Getty (2026-08-12): a entidade crua sobrevivia até a legenda final e
    quebrava o casamento por sequência consecutiva do verify.py para
    qualquer nome com apóstrofo ("O'Brien" chegava como "O&#x27;Brien").
    """
    sem_tag = _TAG.sub(" ", texto or "")
    sem_entidade = unescape(sem_tag)
    normalizado = _ESPACO.sub(" ", sem_entidade).strip()
    return _ESPACO_ANTES_DE_PONTUACAO.sub(r"\1", normalizado)


def _titulo_como_legenda(titulo: str) -> str:
    """'File:Getúlio Vargas - 1930.jpg' -> 'Getúlio Vargas - 1930'.

    O nome do arquivo costuma ser a melhor pista de quem está na foto, e às
    vezes é a ÚNICA (descrição vazia). Entra na legenda junto com a descrição.
    """
    t = titulo[5:] if titulo.startswith("File:") else titulo
    return re.sub(r"\.(jpe?g|png|gif|tiff?|webp)$", "", t, flags=re.I).replace("_", " ").strip()


def montar_url(query: str, *, n: int) -> str:
    params = {
        "action": "query", "format": "json", "formatversion": "2",
        "generator": "search", "gsrsearch": f'filetype:bitmap "{query}"',
        "gsrnamespace": "6", "gsrlimit": str(max(1, int(n))),
        "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata",
        "iiurlwidth": "2000",
    }
    return API + "?" + urllib.parse.urlencode(params)


def _fetch_rede(url: str, timeout_s: float) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout_s) as r:
        return json.loads(r.read())


def parse(payload: dict) -> list[ImageHit]:
    hits: list[ImageHit] = []
    for page in ((payload or {}).get("query") or {}).get("pages") or []:
        infos = page.get("imageinfo") or []
        if not infos:
            continue  # página sem imageinfo: o generator devolve isso às vezes
        info = infos[0]
        url = info.get("url")
        if not url:
            continue
        meta = info.get("extmetadata") or {}
        desc = _limpar((meta.get("ImageDescription") or {}).get("value", ""))
        titulo = _titulo_como_legenda(page.get("title") or "")
        legenda = " ".join(p for p in (titulo, desc) if p)
        hits.append(ImageHit(
            url=url,
            caption=legenda,
            width=info.get("width"),
            height=info.get("height"),
            source="wikimedia",
            page_url=info.get("descriptionurl") or "",
            license=_limpar((meta.get("LicenseShortName") or {}).get("value", "")) or "desconhecida",
        ))
    return hits


def search(query: str, *, n: int = 8, kind: str = "pessoa",
           timeout_s: float = 20.0, fetch=None) -> list[ImageHit]:
    """Busca e devolve até `n` hits. NUNCA levanta: fonte fora do ar é lista vazia,
    e quem chama simplesmente tenta a próxima fonte da cascata."""
    buscar = fetch or _fetch_rede
    try:
        # a guarda mora DENTRO do try (achado da revisão da fonte Getty,
        # 2026-08-12): query não-string levantaria AttributeError em
        # ".strip()" antes de chegar no fetch — "nunca levanta" tem que
        # cobrir entrada malformada, não só rede fora do ar.
        if not (query or "").strip():
            return []
        payload = buscar(montar_url(query, n=n), timeout_s)
        # parse() tambem entra no try: um payload com forma inesperada
        # (ex.: "query" nao e um dict) quebra o .get() com AttributeError,
        # e isso tem que virar lista vazia igual uma falha do fetch — nunca
        # escapar de search().
        return parse(payload)[:n]
    except Exception:
        return []
