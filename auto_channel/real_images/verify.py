"""Os degraus baratos da conferência: regras de tamanho e casamento de legenda.

O degrau 3 (visão) mora em vision.py e só é chamado quando isto aqui não decidiu.

POR QUE TOKENS E NÃO REGEX: o name-detector.js do BBB usava \\b, que em
JavaScript NÃO casa acento na borda — "Álvarez" dava NULL e o capitão do México
sumia da tela enquanto a narração falava dele. A correção foi casar sequência de
tokens normalizados dos DOIS lados. A lição já foi paga uma vez.
"""
from __future__ import annotations

import re
import unicodedata

from .types import ImageHit

_NAO_ALNUM = re.compile(r"[^a-z0-9]+")


def normalizar(texto: str) -> list[str]:
    """'Álvarez, Édson!' -> ['alvarez', 'edson']"""
    t = unicodedata.normalize("NFKD", texto or "")
    t = t.encode("ascii", "ignore").decode("ascii").lower()
    return [p for p in _NAO_ALNUM.split(t) if p]


_ANO = re.compile(r"^(1[0-9]{3}|20[0-9]{2})$")
# Ano em qualquer lugar do texto (o _ANO acima ancora, porque testa UM token).
_ANO_SOLTO = re.compile(r"\b(1[89][0-9]{2}|20[0-9]{2})\b")


TOLERANCIA_ANOS_PADRAO = 12


def epoca_bate(consulta: str, legenda: str, *, tolerancia: int = TOLERANCIA_ANOS_PADRAO):
    """A foto é da época que a consulta pediu? True / False / None ('não declara').

    A conferência de legenda valida as PALAVRAS. Ela não sabe dizer que
    "Ljubljana airport 1991" trouxe o aeroporto de hoje, nem que "Yugoslav
    republics capitals" trouxe Belgrado com o prédio bombardeado em 1999 — as
    palavras batem nos dois casos. Num documentário isso é grave de um jeito
    específico: a imagem não está só fraca, ela está CONTANDO OUTRA COISA.

    Três estados, e o terceiro é o que importa: **legenda sem ano devolve None**,
    não False. Boa parte das legendas não data a foto (medido no acervo editorial
    do Getty: 37 de 60 na consulta do funeral do Tito, 20 de 60 na do Tito), e
    tratar "não declara" como "não bate" jogaria fora metade do acervo bom para
    resolver um problema de minoria — trocar um defeito visível por uma perda
    silenciosa maior. Quem chama decide o que fazer com o None.

    `tolerancia` de 12 anos, não zero: o visual director escreve o ano do FATO
    ("Kosovo protests 1981") e a legenda costuma trazer o ano da FOTO, que pode
    ser de uma cobertura próxima. Uma década de folga separa "mesma era" de
    "outro mundo" — 1991 contra 2015 é o caso que existe para barrar.
    """
    anos_consulta = [int(a) for a in _ANO_SOLTO.findall(consulta or "")]
    if not anos_consulta:
        return None                      # a consulta não pediu época nenhuma
    anos_legenda = [int(a) for a in _ANO_SOLTO.findall(legenda or "")]
    if not anos_legenda:
        return None                      # a legenda não declara: NÃO é reprovação
    return any(abs(c - l) <= tolerancia for c in anos_consulta for l in anos_legenda)


def sequencias(consulta: list[str], legenda: list[str]):
    """Gera (i, j, k): trecho de `k` tokens que começa em consulta[i] e aparece
    CONSECUTIVO na legenda a partir de legenda[j]. Entradas minúsculas e curtas;
    força bruta é de sobra."""
    for i in range(len(consulta)):
        for j in range(len(legenda)):
            k = 0
            while (i + k < len(consulta) and j + k < len(legenda)
                   and consulta[i + k] == legenda[j + k]):
                k += 1
            if k:
                yield i, j, k


def maior_sequencia(consulta: list[str], legenda: list[str]) -> int:
    """Maior nº de tokens consecutivos da consulta presentes consecutivos na legenda."""
    return max((k for _, _, k in sequencias(consulta, legenda)), default=0)


def token_que_distingue(consulta: list[str]) -> str | None:
    """O ÚLTIMO token que não é ano — o que efetivamente identifica o sujeito.

    É ele que separa "Dom Pedro II" de "Dom Pedro I" e "Maria de Souza" de
    "Maria de Almeida". Ano fica de fora de propósito: o visual director escreve
    ano para desambiguar a BUSCA, e a legenda da foto quase nunca repete o ano.
    """
    for token in reversed(consulta):
        if not _ANO.match(token):
            return token
    return None


def tokens_proprios(consulta: str) -> set[str]:
    """Os tokens que vêm de palavra com inicial MAIÚSCULA na consulta original.

    "Slovenia flag raising 1991" -> {"slovenia"}. É o nome próprio que amarra a
    foto ao assunto; "flag", "raising", "capitals", "crisis" são o que qualquer
    foto do mundo pode ter na legenda.
    """
    proprios = set()
    for bruto in re.split(r"[\s,;/]+", consulta or ""):
        bruto = bruto.strip("\"'()[[]{}.!?-")
        if not bruto or not bruto[:1].isupper():
            continue
        proprios.update(normalizar(bruto))
    return proprios


def casa_legenda(consulta: str, legenda: str) -> bool:
    """Aceita quando existe um trecho consecutivo que cumpre DUAS condições:

    1. tem pelo menos 2 tokens (ou 1, se a consulta só tem 1) — o piso é o que
       separa "Getulio Vargas" de "Mario Vargas Llosa": sobrenome solto em comum
       não prova nada;
    2. CONTÉM o token que distingue. Sem esta segunda condição, "Dom Pedro II"
       casaria com uma legenda de "Dom Pedro I" — dois imperadores diferentes,
       e foto de pessoa errada num documentário não volta atrás.

    A função NÃO é simétrica: o piso e o token que distingue saem da CONSULTA.
    Chame sempre `casa_legenda(consulta, legenda)`, nessa ordem.
    """
    c = normalizar(consulta)
    l = normalizar(legenda)
    if not c or not l:
        return False
    piso = min(2, len(c))
    # O ALVO tem que ser o token que amarra a foto ao ASSUNTO. `token_que_distingue`
    # pega o ULTIMO não-ano, o que vale pra nome de pessoa ("Josip Broz Tito",
    # "Dom Pedro II") e falha quando a consulta TERMINA em palavra comum: em
    # "Slovenia flag raising 1991" o último é "raising", e foi assim que uma
    # guarda de honra ROMENA com bandeira da OTAN entrou num documentário sobre a
    # Iugoslávia de 1991 -- a legenda tinha "flag raising", que é o que qualquer
    # cerimônia do mundo tem. Mesmo buraco em "...republics capitals" (alvo
    # "capitals") e "...crisis 1980s" (alvo "crisis").
    #
    # Os DOIS critérios, e não um OU outro -- cada um cobre o buraco do outro:
    #   - o token que distingue separa "Dom Pedro II" de "Dom Pedro I" e
    #     "Maria de Souza" de "Maria de Almeida" (trocar isto por nome próprio
    #     quebrou essas duas travas na primeira tentativa: "dom pedro" já casa
    #     dois nomes próprios e o ordinal ficava de fora);
    #   - o nome próprio amarra a foto ao ASSUNTO quando a consulta TERMINA em
    #     palavra comum, caso em que o token que distingue é genérico e não
    #     distingue nada.
    # Exigir os dois é estritamente mais rigoroso que a regra antiga: nada que
    # ela recusava passa a ser aceito.
    alvo = token_que_distingue(c)
    proprios = tokens_proprios(consulta) & set(c)
    for i, _, k in sequencias(c, l):
        if k < piso:
            continue
        trecho = set(c[i:i + k])
        if alvo is not None and alvo not in trecho:
            continue
        if proprios and not (trecho & proprios):
            continue
        return True
    return False


def filtra_baratas(hits: list[ImageHit], *, min_lado_maior: int = 500,
                   max_proporcao: float = 4.0,
                   urls_vistas: set[str]) -> list[ImageHit]:
    """Degrau 1: joga fora o que não precisa de conferência nenhuma para ser
    rejeitado.

    `min_lado_maior` olha o lado MAIOR: descarta imagem pequena no geral. Barrar
    pelo lado MENOR rejeitaria uma foto 600x400, que presta — por isso o nome
    diz lado maior, e não "lado mínimo".

    `max_proporcao` mata a tira (ex.: 5000x50): ela passa no teste de tamanho e
    vira recorte lixo no enquadramento.

    Dimensão desconhecida PASSA — é conferida depois do download.
    """
    out: list[ImageHit] = []
    for h in hits:
        if h.url in urls_vistas:
            continue
        if h.width and h.height:
            maior, menor = max(h.width, h.height), min(h.width, h.height)
            if maior < min_lado_maior:
                continue
            if maior / menor > max_proporcao:
                continue
        out.append(h)
    return out
