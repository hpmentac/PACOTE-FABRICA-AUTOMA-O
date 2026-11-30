"""O único formato que atravessa o módulo real_images.

Toda fonte devolve isto e nada mais. Quem consome (verify, resolve) nunca sabe
de qual site veio — é o que permite acrescentar fonte nova sem tocar no resto.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ImageHit:
    url: str                    # de onde baixar os bytes
    caption: str                # texto que a fonte deu ("" quando não há — Yandex)
    width: int | None           # None quando a fonte não informa
    height: int | None
    source: str                 # "wikimedia" | "getty" | "yandex"
    page_url: str               # página de origem, para rastreabilidade e claim
    license: str                # "Public domain" | "CC BY-SA 4.0" | "desconhecida"
