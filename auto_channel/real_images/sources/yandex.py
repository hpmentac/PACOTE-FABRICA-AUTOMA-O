"""Yandex Images — ULTIMO RECURSO da cascata.

MEDIDO EM 2026-08-12: HTTP 200 em ~1,9s, sem captcha, ~60 candidatos. E:

  - NAO devolve legenda nenhuma utilizavel. Por isso toda candidata daqui depende
    do degrau 3 (visao) para ser aceita. Sem vision_enabled, esta fonte so sabe
    descartar.
  - O resultado e a web aberta, sem curadoria: a primeira imagem de "pablo
    escobar" veio de i3.guns.ru/forums/icons/forum_pictures/.
  - O HTML e INSTAVEL entre respostas: numa das sondas veio uma pagina-casca com
    titulo "Yandex Images" e zero campos. parse() devolvendo [] e resultado
    NORMAL, nao defeito — e a razao de esta fonte ser a ultima da fila.

ACHADO NA FIXTURE REAL (2026-08-12), mesma classe de defeito da fonte Getty
(Tarefa 9) so que um nivel mais fundo: o `img_url=` vem de um blob JSON que
primeiro foi HTML-escapado (`&` -> `&amp;`) e SO DEPOIS teve o `&` restante
convertido pra percent-encoding (`&` -> `%26`) ao virar valor de query string
-- o HTML carrega a sequencia literal "...GA%3D%3D%26amp%3Brs%3D...". Um unico
`urllib.parse.unquote()` decodifica isso pra STRING "&amp;" (5 caracteres
crus: & a m p ;), nao pra um "&" solto -- a entidade sobrevive ESCONDIDA atras
do percent-encoding, e so aparece DEPOIS do unquote. 2 das 30 URLs distintas da
fixture real (as duas variantes de thumbnail do YouTube, `i.ytimg.com/.../
oar2.jpg` e `.../maxresdefault.jpg`) tem esse defeito. `html.unescape()` depois
do `unquote()` resolve -- confirmado por A/B contra a rede real: a URL com
"&amp;" cru ainda baixa neste CDN especifico (ytimg tolera parametro
desconhecido), mas devolve bytes DIFERENTES (o `sqp=` de recorte/qualidade
nunca e aplicado porque "rs"/"usqp" viram parte de uma chave "amp;rs" que o
servidor ignora) -- e nada garante que o proximo host da web aberta sera tao
tolerante quanto este (o CDN do Getty nao foi: HTTP 400 direto).
"""
from __future__ import annotations

import gzip
import io
import re
import urllib.parse
import urllib.request
from html import unescape

from ..types import ImageHit

BUSCA = "https://yandex.com/images/search?text="
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36")

_IMG_URL = re.compile(r"img_url=([^&\"'\s]+)")


def montar_url(query: str) -> str:
    return BUSCA + urllib.parse.quote(query)


def _fetch_rede(url: str, timeout_s: float) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept-Language": "en;q=0.9", "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=timeout_s) as r:
        raw = r.read()
        if (r.headers.get("Content-Encoding") or "") == "gzip":
            raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
    return raw.decode("utf-8", "replace")


def parse(html: str) -> list[ImageHit]:
    hits: list[ImageHit] = []
    vistos: set[str] = set()
    for bruto in _IMG_URL.findall(html or ""):
        # unescape DEPOIS do unquote, nunca antes: a entidade HTML esta
        # escondida DENTRO do percent-encoding (ver nota no topo do arquivo) --
        # decodificar primeiro revela o "&amp;" cru, so entao da pra desescapar
        # pra "&". Sem isto, a URL sai com "&amp;" literal no query string.
        url = unescape(urllib.parse.unquote(bruto))
        if not url.startswith("http") or url in vistos:
            continue
        vistos.add(url)
        hits.append(ImageHit(url=url, caption="", width=None, height=None,
                             source="yandex", page_url="", license="desconhecida"))
    return hits


def search(query: str, *, n: int = 8, kind: str = "pessoa",
           timeout_s: float = 25.0, fetch=None) -> list[ImageHit]:
    buscar = fetch or _fetch_rede
    try:
        # a guarda mora DENTRO do try (mesmo padrao ja corrigido em getty.py e
        # wikimedia.py): query nao-string levantaria AttributeError em
        # ".strip()" antes de chegar no fetch -- "nunca levanta" tem que
        # cobrir entrada malformada, nao so rede fora do ar ou HTML instavel.
        if not (query or "").strip():
            return []
        html = buscar(montar_url(query), timeout_s)
        # parse() tambem entra no try: HTML com forma inesperada (ex.: nao e
        # string) quebraria o findall() com TypeError, e isso tem que virar
        # lista vazia igual qualquer outra falha -- nunca escapar de search().
        return parse(html)[:n]
    except Exception:
        return []
