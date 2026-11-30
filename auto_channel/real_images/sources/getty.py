"""Getty Images — GET simples na pagina de busca. Sem navegador.

MEDIDO EM 2026-08-12: a busca e renderizada no SERVIDOR. Nao existe XHR de busca
(o unico XHR da pagina e /purchase/carts/contains-assets?ids=..., com os IDs que
JA vieram no HTML). Um GET com User-Agent de Chrome devolve HTTP 200 em ~800ms,
sem bot-wall, com 122 URLs media.gettyimages.com distintas.

A LEGENDA E LIDA DE DOIS LUGARES DE PROPOSITO: o atributo alt e o texto bom, mas
morre quando o markup muda; o slug dentro da propria URL da imagem e feio porem
estruturalmente estavel, porque faz parte do endereco. Se um sair do ar, o outro
segura — e o teste de fumaça da Tarefa 12 avisa quando os dois sairem.

Imagem de preview: 612px no lado maior. A assinatura `c=` da URL valida o tamanho,
entao NAO adianta trocar o parametro por um numero maior (da HTTP 400) — quem
resolve isso e o upscale no framing.py.

REVERTIDO (2026-08-13): a URL de 1024 do `og:image` existe, e assinada e baixa
(HTTP 200) — mas vem COM MARCA D'AGUA atravessada ("gettyimages / credit:
<fotografo>"), ao contrario da preview de 612 da grade, que e limpa. 612 e o
teto utilizavel do Getty. Verificado olhando as duas imagens em 2026-08-13
(a versao anterior deste modulo trocava a URL do grid pela do og:image
quando o id batia, medindo so' "2.8x mais pixel" sem nunca abrir a imagem
resultante — NAO reintroduzir sem olhar o arquivo final).

⚠️ As assinaturas do Getty EXPIRAM. Uma URL de 612px capturada de manha ja
devolve 400 a tarde. Isto so funciona porque o download acontece logo depois
da busca (mesmo request/response) — NUNCA persistir uma URL do Getty pra usar
depois.

ACHADO DA REVISAO (2026-08-12): o HTML escapa o `&` do query string como
`&amp;` por obrigacao da especificacao, entao TODA URL extraida do `src=` sai
com `&amp;` literal (`...jpg?s=612x612&amp;w=0&amp;k=20&amp;c=...`). A mesma
assinatura `c=` do paragrafo acima que rejeita tamanho trocado tambem rejeita
URL com entidade sobrando: o CDN valida a URL EXATA e devolve HTTP 400. Sem
desescapar, a fonte passava na busca e na conferencia de legenda e perdia
100% no download, em silencio (o `except` de `resolve.py` so soma
`descartes`). O mesmo problema ataca a legenda: um nome com apostrofo
("O'Brien") vira `&#x27;` no `alt`, e o `&#x27;` CRU gera um token espurio
("x27") entre as duas metades do nome quando `verify.normalizar` tokeniza —
quebra o casamento por sequencia consecutiva para qualquer consulta que
precise das duas metades adjacentes. `html.unescape()` (stdlib, sem
dependencia nova) resolve os dois em UM lugar: a URL antes de guardar em
`vistos`/`ImageHit.url`, e o `alt` antes de virar legenda.
"""
from __future__ import annotations

import gzip
import io
import re
import urllib.parse
import urllib.request
from html import unescape

from ..types import ImageHit

BUSCA = "https://www.gettyimages.com/search/2/image?phrase="
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36")

# <img ... src="https://media.gettyimages.com/..." ... alt="..."> em qualquer ordem
_IMG = re.compile(r"<img\b[^>]*>", re.I)
_SRC = re.compile(r'src="(https://media\.gettyimages\.com/[^"]+)"', re.I)
_ALT = re.compile(r'alt="([^"]*)"', re.I)
_SLUG = re.compile(r"/id/\d+/[^/]+/[^/]+/([^/?\"']+)", re.I)


def montar_url(query: str) -> str:
    """Busca no acervo EDITORIAL: foto de arquivo jornalistico, datada e legendada.

    O Getty separa `editorial` (cobertura de fato real -- imprensa, arquivo
    historico) de `creative` (foto de estudio/banco pra publicidade) e de
    ilustracao/vetor. Documentario quer a primeira; sem o filtro vinham as tres
    misturadas, e as duas familias de defeito que sobraram na validacao de
    2026-08-13 sairam exatamente dai:

      "Yugoslavia map 1991"        -> um MAPA DESENHADO dos anos 40
      "Croatian Serbian communities" -> um GRAFICO com as duas bandeiras
      "Ljubljana airport 1991"     -> o aeroporto de HOJE, terminal de vidro
      "Yugoslav republics capitals"-> Belgrado com o predio bombardeado em 1999

    A conferencia por legenda nao pega nenhum desses: as PALAVRAS batem. O que
    nao bate e o genero (nao e fotografia) e a epoca.

    MEDIDO nas 7 consultas (5 ruins + 2 boas de controle), com e sem o filtro:
      Ljubljana airport 1991        12 -> 12, mas o topo vira "Slovene soldiers
                                    ... territorial army" de 1991
      Yugoslav republics capitals    9 ->  4, topo vira Tito
      Croatian Serbian communities  17 -> 14, topo vira gente real com nome
      Yugoslavia map 1991            0 ->  0  } sem foto editorial: DEGRADA pro
      Yugoslav crisis 1980s          1 ->  0  } Flow, que e o certo pros dois
      Josip Broz Tito (controle)    60 -> 60  } nenhuma perda onde ja funcionava
      Tito death May 1980 (controle)60 -> 60  }

    Ou seja: o filtro nao troca cobertura por precisao — ele tira o que nao
    deveria estar la e nao mexe no que ja servia.
    """
    return BUSCA + urllib.parse.quote(query) + "&family=editorial"


def _fetch_rede(url: str, timeout_s: float) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip",
    })
    with urllib.request.urlopen(req, timeout=timeout_s) as r:
        raw = r.read()
        if (r.headers.get("Content-Encoding") or "") == "gzip":
            raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
    return raw.decode("utf-8", "replace")


def _legenda_do_slug(url: str) -> str:
    m = _SLUG.search(url)
    if not m:
        return ""
    bruto = re.sub(r"\.(jpe?g|png|webp)$", "", m.group(1), flags=re.I)
    return bruto.replace("-", " ").strip()


def parse(html: str) -> list[ImageHit]:
    if "bot-wall" in (html or "")[:20000].lower():
        return []
    hits: list[ImageHit] = []
    vistos: set[str] = set()
    for tag in _IMG.findall(html or ""):
        m = _SRC.search(tag)
        if not m:
            continue
        # unescape ANTES de guardar/devolver: o HTML manda "&amp;" no lugar de
        # "&" no query string, e o CDN do Getty rejeita (HTTP 400) qualquer URL
        # com a entidade crua sobrando -- ver nota no topo do arquivo.
        url = unescape(m.group(1))
        if url in vistos:
            continue
        vistos.add(url)
        # mesmo motivo no alt: "O&#x27;Brien" sem unescape vira um token "x27"
        # solto na normalizacao de verify.py e quebra o casamento consecutivo
        # de nomes com apostrofo.
        alt = (unescape(_ALT.search(tag).group(1)) if _ALT.search(tag) else "").strip()
        legenda = alt or _legenda_do_slug(url)
        if not legenda:
            continue  # sem nenhum texto nao da pra conferir; nao vale o download
        hits.append(ImageHit(
            url=url, caption=legenda, width=None, height=None, source="getty",
            page_url=url, license="getty (licenciada)",
        ))
    return hits


def search(query: str, *, n: int = 8, kind: str = "pessoa",
           timeout_s: float = 20.0, fetch=None) -> list[ImageHit]:
    buscar = fetch or _fetch_rede
    try:
        # a guarda mora DENTRO do try: query nao-string (ex.: None escapou do
        # "or ''" porque um chamador passou 123) levantaria AttributeError em
        # ".strip()" e isso tem que virar lista vazia igual qualquer outra
        # falha -- "search nunca levanta" vale pra entrada malformada tambem,
        # nao so pra rede fora do ar.
        if not (query or "").strip():
            return []
        html = buscar(montar_url(query), timeout_s)
        return parse(html)[:n]
    except Exception:
        # "nunca levanta" vale para o PARSE tambem: payload/HTML com forma
        # inesperada explodiria aqui e abortaria o video inteiro.
        return []
