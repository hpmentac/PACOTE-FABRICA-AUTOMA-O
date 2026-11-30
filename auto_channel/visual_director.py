"""Visual Director: SRT VEO driven visual planning for scalable production.

This planner replaces the old word-window shot planner as the default path. It
uses Dark Planner's SRT VEO blocks as the fixed timing surface, asks Claude for
one visual decision per block in batches of up to 75, then writes normal Beat
objects so the existing B-roll, Flow, overlay and editor stages keep working.
"""
from __future__ import annotations

import json
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    from .claude_api import run_claude_json
    from .schemas import (Beat, VideoSpec, VisualEntity, BROLL_KINDS, MOTIONS, SHOT_ROLES,
                          REAL_KINDS, REAL_KINDS_PADRAO, SINONIMOS_REAL_KIND)
    from .skill_loader import load_skill, SkillNotFound
    from .visual_style import VisualStyleSelection, resolve_visual_style
except ImportError:  # pragma: no cover
    from auto_channel.claude_api import run_claude_json
    from auto_channel.schemas import (Beat, VideoSpec, VisualEntity, BROLL_KINDS, MOTIONS, SHOT_ROLES,
                                      REAL_KINDS, REAL_KINDS_PADRAO, SINONIMOS_REAL_KIND)
    from auto_channel.skill_loader import load_skill, SkillNotFound
    from auto_channel.visual_style import VisualStyleSelection, resolve_visual_style


def _style_anchor(config: dict[str, Any]) -> str:
    """Fallback de style descriptor quando o canal nao definiu visual_director.style_card."""
    return ((config.get("flow") or {}).get("visual_style") or "").strip() \
        or "photorealistic, cinematic, shallow depth of field, sharp intricate detail"


_SRT_TIME = re.compile(r"(\d\d):(\d\d):(\d\d)[,.](\d\d\d)")


@dataclass
class VisualBlock:
    index: int
    start_ms: int
    end_ms: int
    text: str
    source_indices: list[int]

    @property
    def duration_ms(self) -> int:
        return max(0, self.end_ms - self.start_ms)

    def to_prompt_dict(self) -> dict[str, Any]:
        return {
            "block": self.index,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "text": self.text,
        }


def _srt_ms(token: str) -> int:
    m = _SRT_TIME.search(token)
    if not m:
        return 0
    h, mm, s, ms = (int(x) for x in m.groups())
    return ((h * 60 + mm) * 60 + s) * 1000 + ms


def parse_srt_veo_blocks(srt_text: str) -> list[VisualBlock]:
    """Parse Dark Planner SRT VEO into timed visual blocks."""
    blocks: list[VisualBlock] = []
    for raw in re.split(r"\n\s*\n", srt_text.strip()):
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        if not lines:
            continue
        time_line = next((line for line in lines if "-->" in line), "")
        if not time_line:
            continue
        start_raw, _, end_raw = time_line.partition("-->")
        text = " ".join(
            line for line in lines
            if "-->" not in line and not line.strip().isdigit()
        ).strip()
        if not text:
            continue
        blocks.append(VisualBlock(
            index=len(blocks) + 1,
            start_ms=_srt_ms(start_raw),
            end_ms=_srt_ms(end_raw),
            text=text,
            source_indices=[len(blocks) + 1],
        ))
    return blocks


def merge_short_blocks(blocks: list[VisualBlock], *, min_ms: int = 2500) -> list[VisualBlock]:
    """Merge very short cues into the nearest usable block.

    In practice Dark Planner often emits a trailing one-word VEO cue. Merging it
    backward preserves semantic continuity and avoids one-word visual prompts. If
    the first cue is short, it is merged into the next block.
    """
    merged: list[VisualBlock] = []
    i = 0
    while i < len(blocks):
        cur = blocks[i]
        if cur.duration_ms >= min_ms:
            merged.append(VisualBlock(
                index=len(merged) + 1,
                start_ms=cur.start_ms,
                end_ms=cur.end_ms,
                text=cur.text,
                source_indices=list(cur.source_indices),
            ))
            i += 1
            continue

        if merged:
            prev = merged[-1]
            prev.end_ms = max(prev.end_ms, cur.end_ms)
            prev.text = f"{prev.text} {cur.text}".strip()
            prev.source_indices.extend(cur.source_indices)
            i += 1
            continue

        if i + 1 < len(blocks):
            nxt = blocks[i + 1]
            merged.append(VisualBlock(
                index=1,
                start_ms=cur.start_ms,
                end_ms=max(cur.end_ms, nxt.end_ms),
                text=f"{cur.text} {nxt.text}".strip(),
                source_indices=list(cur.source_indices) + list(nxt.source_indices),
            ))
            i += 2
            continue

        merged.append(VisualBlock(
            index=1,
            start_ms=cur.start_ms,
            end_ms=cur.end_ms,
            text=cur.text,
            source_indices=list(cur.source_indices),
        ))
        i += 1

    for idx, block in enumerate(merged, 1):
        block.index = idx
    return merged


# Um bloco VEO dura ~8s por CONSTRUCAO: o SRT VEO existe pra fatiar a narracao em
# clipes de Veo, que sao de 8s. Usar esse mesmo corte como cadencia visual faz TODO
# vídeo do canal ter uma imagem nova a cada 8 segundos, sempre -- foi exatamente a
# monotonia reclamada em 14/08 ("padronizacao de 8 segundos em todos os videos").
# Medido no Athina: 54 blocos VEO / 422s = 7,8s por imagem.
#
# O ritmo de verdade esta no SRT de LEGENDA, que segue a fala (mediana 1,66s por cue
# no mesmo video). Aqui um bloco longo vira N blocos que TERMINAM ONDE A FRASE
# TERMINA -- cada um com o seu proprio texto, entao o planejador escreve um
# image_prompt proprio e o video ganha IMAGEM nova, nao um reenquadramento da mesma.
#
# Cortar so no editor (subdividir(), 6c25bce) nao resolve: os dois pedacos mostram a
# MESMA foto e a troca le como corte seco no meio do plano, nao como cena nova.
BLOCO_ALVO_MS = 4200
BLOCO_MIN_MS = 2600
BLOCO_MAX_MS = 5500

_FIM_DE_FRASE = (".", "!", "?", "…", ":", ";")


def parse_srt_cues(srt_text: str) -> list[tuple[int, int, str]]:
    """(inicio_ms, fim_ms, texto) de um SRT comum — o de LEGENDA, nao o VEO."""
    cues: list[tuple[int, int, str]] = []
    for raw in re.split(r"\n\s*\n", (srt_text or "").strip()):
        linhas = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        tempo = next((ln for ln in linhas if "-->" in ln), "")
        if not tempo:
            continue
        ini, _, fim = tempo.partition("-->")
        texto = " ".join(
            ln for ln in linhas if "-->" not in ln and not ln.strip().isdigit()
        ).strip()
        cues.append((_srt_ms(ini), _srt_ms(fim), texto))
    return cues


def _cortes_candidatos(cues: list[tuple[int, int, str]], ini_ms: int, fim_ms: int,
                       *, so_frase: bool) -> list[int]:
    """Fins de cue utilizaveis como corte dentro de [ini, fim]."""
    pontos: list[int] = []
    for c_ini, c_fim, texto in cues:
        if c_fim <= ini_ms or c_fim >= fim_ms:
            continue
        if c_ini < ini_ms:
            continue
        if so_frase and not texto.rstrip().endswith(_FIM_DE_FRASE):
            continue
        pontos.append(c_fim)
    return sorted(set(pontos))


def _texto_entre(cues: list[tuple[int, int, str]], ini_ms: int, fim_ms: int) -> str:
    """Texto da narracao no intervalo, pelas cues cujo INICIO cai dentro dele.

    Pelo inicio (nao por sobreposicao) pra nenhuma frase entrar em dois pedacos: o
    planejador receberia a mesma frase duas vezes e escreveria dois prompts iguais,
    devolvendo a repeticao que esta funcao existe pra tirar.
    """
    return " ".join(t for (ci, _cf, t) in cues if ini_ms <= ci < fim_ms and t).strip()


def _fatiar(ini_ms: int, fim_ms: int, pontos: list[int]) -> list[tuple[int, int]]:
    """Corta [ini, fim] em pedacos EQUILIBRADOS, usando os `pontos` disponiveis.

    Equilibrado, nao guloso. O guloso ("acumule ate ALVO, entao corte") descarta o
    corte bom por pouco: no bloco 1 do Athina (7,9s) o unico fim de frase util caia
    em 3,94s -- 0,26s abaixo do alvo --, entao o bloco inteiro ficava com 7,9s. Aqui
    a divisao mira `dur/n` e pega o ponto MAIS PERTO, que naquele caso da 3,9s + 4,0s.
    """
    dur = fim_ms - ini_ms
    if dur <= BLOCO_MAX_MS:
        return [(ini_ms, fim_ms)]
    uteis = sorted({p for p in pontos if ini_ms < p < fim_ms})
    if not uteis:
        return [(ini_ms, fim_ms)]

    n = min(round(dur / BLOCO_ALVO_MS), dur // BLOCO_MIN_MS)
    if n < 2:
        return [(ini_ms, fim_ms)]

    cortes = sorted({
        min(uteis, key=lambda p, alvo=ini_ms + dur * k / n: abs(p - alvo))
        for k in range(1, int(n))
    })

    aceitos: list[int] = []
    cursor = ini_ms
    for p in cortes:
        if p - cursor >= BLOCO_MIN_MS and fim_ms - p >= BLOCO_MIN_MS:
            aceitos.append(p)
            cursor = p
    bordas = [ini_ms, *aceitos, fim_ms]
    return [(bordas[i], bordas[i + 1]) for i in range(len(bordas) - 1)]


def dividir_blocos_por_frase(blocks: list[VisualBlock],
                             cues: list[tuple[int, int, str]]) -> list[VisualBlock]:
    """Quebra blocos longos no fim das frases. Sem cues, devolve os blocos intactos.

    Conservadora de proposito: se a divisao nao render texto pra algum pedaco, o
    bloco fica inteiro. Um pedaco sem texto viraria um `image_prompt` inventado do
    nada, e imagem que nao corresponde a fala e pior que imagem repetida.
    """
    if not cues:
        return blocks

    saida: list[VisualBlock] = []
    for bloco in blocks:
        if bloco.duration_ms <= BLOCO_MAX_MS:
            saida.append(bloco)
            continue

        fatias: list[tuple[int, int]] = []
        for so_frase in (True, False):
            pontos = _cortes_candidatos(cues, bloco.start_ms, bloco.end_ms,
                                        so_frase=so_frase)
            fatias = _fatiar(bloco.start_ms, bloco.end_ms, pontos)
            if all(f - i <= BLOCO_MAX_MS for i, f in fatias):
                break

        if len(fatias) <= 1:
            saida.append(bloco)
            continue

        textos = [_texto_entre(cues, i, f) for i, f in fatias]
        if not all(textos):
            saida.append(bloco)
            continue

        for (i, f), texto in zip(fatias, textos):
            saida.append(VisualBlock(
                index=0,
                start_ms=i,
                end_ms=f,
                text=texto,
                source_indices=list(bloco.source_indices),
            ))

    for idx, bloco in enumerate(saida, 1):
        bloco.index = idx
    return saida


# ── SINCRONIA: a cena entra QUANDO o assunto dela e falado ───────────────────
# Medido em 14/08 no Athina (106 cenas, 31 nomes proprios casados com a fala): a
# imagem entrava em MEDIANA 3,31s antes da palavra que ela ilustra, e em 8 casos a
# palavra so era dita DEPOIS da cena ter acabado. A foto da Christina Onassis
# entrava em 43,46s e o nome era falado em 48,16s -- com a tela ja em Buenos Aires.
#
# Nao e deriva de render: os cortes do MP4 batem com o previsto dentro de 50ms e
# nao acumulam (inicio -0,030s / meio -0,048s / fim -0,054s). Nao e texto trocado:
# o texto da cena bate com a fala da janela com similaridade mediana 1,00.
#
# E a ANCORA. A cena comeca no inicio do preambulo e o assunto dela e nomeado no
# FIM -- em 91% da cena, medido, e igual nas duas familias (cena que fecha na fala
# 89,8%, cena que termina no meio de uma cue 91,3%; foi o que derrubou a hipotese
# de que o transbordo de texto explicava o atraso). Frase de narracao poe o nucleo
# informativo antes da pausa, e a pausa e onde o corte cai.
#
# A correcao move o INICIO da cena pro instante em que o assunto e falado; o plano
# anterior segura o preambulo, que e como um documentario corta. A primeira versao,
# ancorada so no inicio da cue, levou -3,31s -> -1,47s. A versao atual interpola a
# palavra dentro da cue (mesma regra de voice.parse_srt_words): no spec final do
# Athina, 29 assuntos localizaveis ficaram com mediana 0,00s e nenhum >=2s cedo,
# sem cena abaixo do piso nem mudanca no inicio/fim do video.
#
# Deliberadamente CONSERVADORA: so mexe onde da pra PROVAR onde o assunto e falado,
# usando o assunto que o proprio planejador declarou em `real_query`. Sem prova, a
# cena fica onde esta -- imagem no lugar errado e pior que imagem adiantada.

# Palavras de `real_query` que descrevem o TRATAMENTO, nao o assunto: nao servem
# de ancora. A query e escrita em ingles e a narracao e em portugues, entao o que
# casa de verdade e nome proprio -- que e exatamente o gatilho que o espectador ouve.
_ASSUNTO_GENERICO = {
    "photorealistic", "documentary", "photograph", "photo", "archival", "style",
    "portrait", "cinematic", "natural", "light", "sharp", "intricate", "detail",
    "period", "accurate", "real", "subject", "scene", "shot", "view", "image",
    "young", "old", "elderly", "man", "woman", "girl", "boy", "male", "female",
    "with", "and", "the", "her", "his", "cityscape", "landscape", "urban", "aerial",
    "modern", "vintage", "era", "circa", "close", "wide", "medium", "background",
    "foreground", "overlay", "text", "none", "historic", "historical", "vertical",
}


def _sem_acento(txt: str) -> str:
    decomposto = unicodedata.normalize("NFD", txt or "")
    return "".join(c for c in decomposto if unicodedata.category(c) != "Mn").lower()


def _tokens_normalizados(txt: str) -> list[str]:
    return re.findall(r"[\w]+", _sem_acento(txt or ""), re.UNICODE)


def _frase_ancora_valida(frase: str, contexto: str) -> bool:
    """A ancora precisa ser um trecho curto e literal da narracao do bloco."""
    alvo = _tokens_normalizados(frase)
    texto = _tokens_normalizados(contexto)
    if not alvo or len(alvo) > 6 or len(alvo) > len(texto):
        return False
    return any(texto[i:i + len(alvo)] == alvo for i in range(len(texto) - len(alvo) + 1))


def _reparar_frase_ancora(frase: str, contexto: str) -> str:
    """Recorta a maior parte literal da ancora contextual dentro deste bloco."""
    if _frase_ancora_valida(frase, contexto):
        return str(frase).strip()
    if not str(frase or "").strip():
        return ""

    originais = re.findall(r"[\wÀ-ÿ]+", contexto or "", re.UNICODE)
    texto = [_sem_acento(token) for token in originais]
    alvo = _tokens_normalizados(frase)
    for tamanho in range(min(6, len(texto), len(alvo)), 0, -1):
        for inicio in range(len(texto) - tamanho + 1):
            trecho = texto[inicio:inicio + tamanho]
            if any(
                alvo[j:j + tamanho] == trecho
                for j in range(len(alvo) - tamanho + 1)
            ):
                return " ".join(originais[inicio:inicio + tamanho])
    return " ".join(originais[:6])


def _termos_do_assunto(beat) -> set[str]:
    """Termos da busca usados somente por specs antigas, sem frase-ancora."""
    bruto = str(getattr(beat, "real_query", "") or "")
    return {t for w in re.findall(r"[A-Za-zÀ-ÿ]{4,}", bruto)
            if (t := _sem_acento(w)) not in _ASSUNTO_GENERICO}


def _palavras_cronometradas(ini_ms: int, fim_ms: int,
                            txt: str) -> list[tuple[int, str]]:
    """Interpola cada palavra dentro de uma cue agrupada do DarkPlanner.

    E a mesma regra usada por `voice.parse_srt_words` para alinhar os beats do
    roteiro. O canal pede seis palavras por cue para a LEGENDA, mas a ancora
    precisa do instante da palavra, nao do instante em que o grupo comecou.
    """
    tokens = re.findall(r"[\wÀ-ÿ]+", txt or "")
    if not tokens:
        return []
    passo = max(0, fim_ms - ini_ms) / len(tokens)
    return [(int(ini_ms + passo * k), _sem_acento(token))
            for k, token in enumerate(tokens)]


def _instante_da_frase_ancora(
    frase: str,
    cues: list[tuple[int, int, str]],
) -> int | None:
    """Localiza a frase literal completa nas palavras cronometradas.

    A busca e contigua, pode atravessar a fronteira entre duas cues e preserva
    palavras curtas (``Rio``, ``ONU``). Assim ``Christina`` dito antes nao basta
    para disparar uma ancora ``Christina Onassis``.
    """
    alvo = _tokens_normalizados(frase)
    if not alvo:
        return None
    cronometradas = [
        item
        for ini_ms, fim_ms, txt in sorted(cues, key=lambda cue: cue[0])
        for item in _palavras_cronometradas(ini_ms, fim_ms, txt)
    ]
    palavras = [palavra for _, palavra in cronometradas]
    for inicio in range(len(palavras) - len(alvo) + 1):
        if palavras[inicio:inicio + len(alvo)] == alvo:
            return cronometradas[inicio][0]
    return None


def ancorar_no_assunto(beats, cues: list[tuple[int, int, str]],
                       *, piso_ms: int = BLOCO_MIN_MS) -> int:
    """Move o inicio de cada cena pro instante em que o assunto dela e falado.

    Devolve quantas cenas foram reancoradas. Muda SO o timing -- o texto que virou
    `image_prompt` fica intacto de proposito: a janela de PLANEJAMENTO e a de
    EXIBICAO sao coisas diferentes. Reescrever o texto pela janela nova poria o
    assunto de volta no fim dela e o defeito se reproduziria sozinho.

    Invariantes que o editor depende (ver `duracoes_dos_planos`): a primeira cena
    nao sai do lugar, o fim do video nao muda, nao abre buraco entre cenas, nenhuma
    cena fica abaixo do piso e nenhuma cena anda pra tras.
    """
    timed = sorted([b for b in beats
                    if getattr(b, "start_ms", None) is not None
                    and getattr(b, "end_ms", None) is not None],
                   key=lambda b: b.start_ms)
    if len(timed) < 2 or not cues:
        return 0

    fim_total = timed[-1].end_ms
    n = len(timed)
    # O piso so vale se o layout ATUAL o respeita; um bloco VEO curto que ja nasceu
    # abaixo dele nao pode tornar o rearranjo inviavel e cancelar a correcao toda.
    piso = min(piso_ms, min(b.end_ms - b.start_ms for b in timed))
    if fim_total - timed[0].start_ms < n * piso:
        return 0                                # nao cabe: nao mexe em nada

    desejados = [timed[0].start_ms]              # o concat comeca em t=0
    for beat in timed[1:]:
        alvo = beat.start_ms
        atribuidas = [(ci, cf, txt) for (ci, cf, txt) in cues
                      if beat.start_ms <= ci < beat.end_ms and txt]
        frase_ancora = str(getattr(beat, "anchor_phrase", "") or "").strip()
        if frase_ancora:
            instante = _instante_da_frase_ancora(frase_ancora, atribuidas)
            if instante is not None:
                alvo = instante
        else:
            # Compatibilidade com specs antigas: antes de `anchor_phrase`, a busca
            # Getty tambem servia de heuristica temporal por palavras individuais.
            termos = _termos_do_assunto(beat)
            achou = False
            for ci, cf, txt in atribuidas:
                for instante, palavra in _palavras_cronometradas(ci, cf, txt):
                    if palavra not in termos:
                        continue
                    alvo = instante
                    achou = True
                    break
                if achou:
                    break
        desejados.append(alvo)

    # Uma passada, com piso pra tras e espaco reservado pra cauda. A conta fecha por
    # construcao: `teto[i-1] + piso == teto[i]`, entao o piso nunca estoura o teto e
    # nenhuma cena precisa de uma segunda correcao que desfaca a primeira.
    alvos = [desejados[0]]
    for i in range(1, n):
        piso_i = alvos[i - 1] + piso
        teto_i = fim_total - (n - i) * piso
        alvos.append(max(piso_i, min(desejados[i], teto_i)))

    movidas = 0
    for i, beat in enumerate(timed):
        if alvos[i] != beat.start_ms:
            movidas += 1
        beat.start_ms = alvos[i]
        beat.end_ms = alvos[i + 1] if i + 1 < len(alvos) else fim_total
    return movidas


def chunk_blocks(blocks: list[VisualBlock], *, batch: int = 30) -> list[list[VisualBlock]]:
    return [blocks[i:i + batch] for i in range(0, len(blocks), batch)]


def _skill(name: str) -> str:
    try:
        return load_skill(name)
    except SkillNotFound:
        return ""


def _visual_director_config(config: dict[str, Any]) -> dict[str, Any]:
    return dict(config.get("visual_director") or {})


def _style_card(config: dict[str, Any]) -> str:
    vdcfg = _visual_director_config(config)
    return str(vdcfg.get("style_card") or _style_anchor(config)).strip()


def _visual_style_layer(
    config: dict[str, Any],
    selection: VisualStyleSelection,
) -> tuple[str, str]:
    """Retorna (origem, instrucoes) sem misturar custom e Style Card antigo."""
    if selection.is_custom:
        return (
            f"SKILL PERSONALIZADA DO CANAL ({selection.skill_path.name})",
            selection.body,
        )
    suffix = ""
    if selection.status == "invalid":
        suffix = " (fallback seguro: personalizada invalida)"
    return f"PADRAO DO CANAL{suffix}", _style_card(config)


def _media_mix(config: dict[str, Any]) -> dict[str, float]:
    raw = (_visual_director_config(config).get("media_mix") or {})
    default = {"stock": 0.50, "still": 0.35, "flow": 0.15, "real": 0.0}
    out: dict[str, float] = {}
    for key, fallback in default.items():
        try:
            out[key] = float(raw.get(key, fallback))
        except (TypeError, ValueError, AttributeError):
            out[key] = fallback
    return out


# REAL_KINDS, REAL_KINDS_PADRAO e SINONIMOS_REAL_KIND moraram aqui ate a
# Tarefa 13 (rodada 6): descrevem o Beat, nao o planejador, entao desceram pro
# schemas.py -- ao lado do BROLL_KINDS, que e a mesma categoria de coisa -- e
# sao importados dali (topo do arquivo). Ficam so a leitura de CONFIG
# (_real_kinds(), abaixo) e as descricoes/exemplos de PROMPT (so usados aqui).

# Descricao curta e termo de busca de exemplo por tipo -- usados so pra montar o
# texto do prompt (real_hint, mais abaixo). Nao tem efeito no gate de
# resolve.py, que le REAL_KINDS/_real_kinds direto.
_REAL_KIND_DESCRICAO = {
    "pessoa": "pessoa com nome",
    "lugar": "lugar",
    "evento": "evento datado",
    "objeto": "objeto especifico",
}
_REAL_KIND_EXEMPLO_QUERY = {
    "pessoa": "Getulio Vargas 1930",
    "lugar": "Avenida Paulista Sao Paulo",
    "evento": "Copa do Mundo 1970 final",
    "objeto": "Cristo Redentor estatua",
}


def _real_kinds(config: dict[str, Any]) -> list[str]:
    raw = _visual_director_config(config).get("real_kinds")
    if not isinstance(raw, list):
        return list(REAL_KINDS_PADRAO)
    limpos = [str(k).strip().lower() for k in raw if str(k).strip()]
    validos = [k for k in limpos if k in REAL_KINDS]
    return validos or list(REAL_KINDS_PADRAO)


def _consulta_pesquisavel(consulta: str, contexto: str) -> bool:
    """Aceita entidade específica e recusa descrição genérica capitalizada."""
    tokens = [
        p.strip("\"'()[]{}.,;:!?-")
        for p in re.split(r"\s+", (consulta or "").strip())
        if p.strip("\"'()[]{}.,;:!?-")
    ]
    if not tokens:
        return False
    capitalizados = [p for p in tokens if p[:1].isupper() and not p.isdigit()]
    if len(capitalizados) >= 2:
        return True
    if capitalizados and any(any(ch.isdigit() for ch in p) for p in tokens):
        return True
    if len(capitalizados) != 1:
        return False
    entity = capitalizados[0]
    return re.search(
        rf"(?<!\w){re.escape(entity)}(?!\w)",
        contexto or "",
        re.IGNORECASE,
    ) is not None


def _tem_nome_proprio(consulta: str) -> bool:
    """Wrapper compatível com imports históricos sem contexto de narração."""
    return _consulta_pesquisavel(consulta, consulta or "")


def _real_em_todos(config: dict[str, Any]) -> bool:
    """`visual_director.real_em_todos`: TODO bloco tenta foto real, sem o modelo
    escolher quais merecem.

    O modo normal pede ao modelo que marque `kind="real"` so onde a IDENTIDADE
    importa (nome proprio, assunto especifico). Medido em 2026-08-13 num roteiro
    de producao: com `media_mix.real=0.45` o modelo marcou 6 de 41 cenas (15%) --
    conservador, e o gargalo real da feature nao era a busca, era quantas cenas
    chegavam a pedir uma foto.

    Aqui a escolha sai do modelo: todo bloco vira `kind="real"` e quem decide e a
    CASCATA, que ja degrada pro Flow sozinha quando nao acha. A pergunta muda de
    "esta cena merece foto real?" (juizo, antes de saber se a foto existe) para
    "existe foto real desta cena?" (fato, medido depois de procurar).

    Continua valendo tudo que protege: `real_kinds` (o canal decide quais TIPOS
    podem ser buscados) e a conferencia de legenda. Ligar isto NAO afrouxa
    nenhuma das duas -- so aumenta quantos beats passam por elas.
    """
    return bool(_visual_director_config(config).get("real_em_todos", False))


def _flow_cap(config: dict[str, Any], total_blocks: int, flow_budget: int | None = None) -> int:
    if flow_budget is not None:
        return max(0, int(flow_budget))
    if config.get("flow_budget") is not None:
        return max(0, int(config["flow_budget"]))
    ratio = max(0.0, _media_mix(config).get("flow", 0.15))
    return max(1, round(total_blocks * ratio)) if total_blocks else 0


def _real_duration_s(blocks) -> int:
    """Duracao REAL do video, medida no fim do ultimo bloco da legenda.

    Os blocos vem do SRT da narracao, que ja foi sintetizada quando o Visual
    Director roda — entao aqui existe o tempo de verdade, nao uma estimativa.
    Tolerante a bloco sem `end_ms` (0 nao entra na conta).
    """
    if not blocks:
        return 0
    try:
        fim = max(int(getattr(b, "end_ms", 0) or 0) for b in blocks)
    except (TypeError, ValueError):
        return 0
    return max(0, fim // 1000)


def _unique_image_budget(config: dict[str, Any], total_blocks: int, blocks=None) -> int:
    vdcfg = _visual_director_config(config)
    raw = vdcfg.get("unique_image_budget")
    if raw is None:
        raw = vdcfg.get("max_unique_images")
    if raw is not None:
        try:
            return max(1, min(total_blocks, int(raw)))
        except (TypeError, ValueError):
            pass

    # A duracao REAL manda; `target_duration_seconds` e so o plano.
    #
    # Incidente 06/08 (maquina do socio): o canal estava em 600s, mas o roteiro
    # que chegou rendeu ~40 min de narracao. O orcamento saia 600//18 = 33
    # imagens para 319 cenas -> 89,7% de reuso, o video inteiro repetindo as
    # mesmas imagens (o proprio log alertou). Pior: quando UMA geracao falha,
    # todas as cenas que reusavam aquele master caem junto — foi assim que 2
    # falhas viraram 9 cenas com footage generico.
    #
    # O alvo configurado e uma intencao que o roteiro pode nao cumprir; o fim do
    # ultimo bloco da legenda e o que o espectador vai assistir de fato. Medir
    # em vez de confiar no plano faz o orcamento acompanhar o video real —
    # naquele caso, ~140 imagens em vez de 33.
    #
    # MAIOR dos dois, nao a duracao real pura: se o video sair mais CURTO que o
    # alvo, usar a medida encolheria o orcamento e deixaria o video mais
    # repetitivo do que a configuracao prometia — o oposto do que se quer. A
    # regra so acrescenta imagem quando o video passou do planejado; nunca tira.
    #
    # Só entra quando o canal declarou um alvo: sem alvo, a regra proporcional
    # abaixo já dimensiona pelo numero de cenas e nao precisa de relogio.
    alvo = int(config.get("target_duration_seconds") or 0)
    if alvo > 0:
        return max(1, min(total_blocks, max(_real_duration_s(blocks), alvo) // 18))
    return max(1, round(total_blocks * 0.55)) if total_blocks else 0


def _blocks_for_prompt(blocks: list[VisualBlock]) -> str:
    return "\n".join(
        f"{b.index}. [{b.start_ms}..{b.end_ms} ms] {b.text}"
        for b in blocks
    )


def build_visual_director_prompt(
    spec: VideoSpec,
    config: dict[str, Any],
    blocks: list[VisualBlock],
    *,
    batch_no: int,
    total_batches: int,
    previous_block_texts: list[str] | None = None,
    visual_style: VisualStyleSelection | None = None,
) -> str:
    selected_style = visual_style or resolve_visual_style(config)
    style_source, style_instructions = _visual_style_layer(config, selected_style)
    vdcfg = _visual_director_config(config)
    mix = _media_mix(config)
    base_queries = ", ".join((config.get("broll") or {}).get("base_queries", []))
    descriptors = json.dumps(vdcfg.get("character_descriptors") or [], ensure_ascii=False)
    refs = str(vdcfg.get("reference_notes") or "").strip() or "(none)"
    allow_text = bool(vdcfg.get("allow_scene_text", False))
    audio_policy = str(vdcfg.get("audio_policy") or "ambient_only")
    previous_json = json.dumps(previous_block_texts or [], ensure_ascii=False, indent=2)
    blocks_json = json.dumps([b.to_prompt_dict() for b in blocks], ensure_ascii=False, indent=2)
    want = ", ".join(str(b.index) for b in blocks)
    anchor_example = " ".join(re.findall(r"[\wÀ-ÿ]+", blocks[0].text)[:6])
    reuse_target = max(0, round(len(blocks) * 0.35))
    unique_budget = _unique_image_budget(config, len(blocks), blocks)
    reuse_needed = max(0, len(blocks) - unique_budget)

    # REUSO/ORCAMENTO: os dois blocos existem para economizar GERACAO de imagem
    # (Nano Banana/Veo). Foto real nao e gerada -- e um download --, entao no modo
    # `real_em_todos` os dois deixam de fazer sentido e sairiam cobrando reuso de
    # uma midia que nao custa nada. Medido em 2026-08-13: reuse_target de 35% +
    # teto de 1 imagem a cada 18s produziram 44% de cenas repetidas num video de
    # 5 min (a mesma foto 4x, e uma delas 3x em 16 segundos).
    if _real_em_todos(config):
        reuso_block = (
            "== REUSO VISUAL ==\n"
            "NAO use clip_ref neste lote. Cada bloco tem a sua propria imagem.\n"
            "O motivo do reuso e economizar geracao de imagem, e aqui a midia principal e FOTO\n"
            "REAL baixada da web, que nao custa geracao. Repetir a mesma foto e so repeticao.\n"
            "Voltar a uma locacao/personagem ja mostrado: escreva uma real_query nova para o\n"
            "MESMO assunto, com outro enquadramento ou outro momento.\n"
        )
    else:
        reuso_block = (
            "== REUSO VISUAL / ESCALA ==\n"
            "Este pipeline fica lento quando cada bloco vira uma nova imagem. Use `clip_ref` sempre"
            " que o bloco\n"
            "voltar a uma locacao, personagem, objeto, atmosfera ou quadro ja estabelecido. Meta"
            " orientativa para\n"
            f"este lote: pelo menos {reuse_target} item(ns) com clip_ref se a narracao permitir.\n"
            "Um item com clip_ref deve conter: block, clip_ref, motion, role. Nao inclua"
            " image_prompt,\n"
            "video_prompt ou broll_queries nesse item. O editor vai reutilizar a midia do plano"
            " referenciado com\n"
            "movimento diferente.\n"
            "Ao introduzir uma locacao/personagem/objeto recorrente, inclua `reuse_key` curta e"
            " estavel\n"
            '(ex.: "cozinha_casa_grande", "senzala_noite", "retrato_vilao", "prova_mesa"). Se a'
            " mesma\n"
            "reuse_key aparecer em outro item, o pipeline pode converter automaticamente em"
            " clip_ref.\n"
            "\n"
            "== ORCAMENTO DE IMAGENS UNICAS ==\n"
            f"Neste lote, use no maximo {unique_budget} image_prompt(s) novo(s). Os outros"
            f" {reuse_needed} bloco(s)\n"
            "devem preferir clip_ref/reuse_key quando a continuidade permitir. Gere imagem nova so"
            " para\n"
            "locacao/personagem/objeto/revelacao realmente nova; retorno a ambiente, reacao,"
            " suspense e respiro\n"
            "editorial devem reutilizar midia ja estabelecida com outro motion/role.\n"
        )

    # Quando o canal e stock:0 (all-generated), o media_mix sozinho NAO basta — o
    # modelo ignora e classifica ~30% como stock. Regra DURA no prompt + rede de
    # seguranca deterministica (apply_visual_director_plan converte stock vazado).
    #
    # real_frac so aparece quando o canal declarou real>0: sem isso, o resumo
    # numerico ("stock/still/flow") e o pedido de ~N% real na secao FOTO REAL
    # discordariam entre si (o modelo derrapa quando o mix nao soma 1 — mesmo
    # comentario acima, para stock). Vazio para os canais que nao pediram real,
    # entao esta linha sai byte-identica a antes para eles.
    real_frac = f"; real: {mix['real']:.2f}" if mix.get("real", 0) > 0 else ""
    if _real_em_todos(config):
        mix_block = (
            "stock: 0.00 (PROIBIDO); still: 0.00 (PROIBIDO); flow: 0.00 (PROIBIDO); real: 1.00\n"
            "Este modo e ACERVO PRIMEIRO: TODO bloco deve sair como kind=\"real\" e ganhar uma\n"
            "consulta propria. A busca decide depois se existe foto; somente quando nao encontrar,\n"
            "o pipeline usa o image_prompt do MESMO bloco como fallback gerado.\n"
            "Nao emita kind=stock, kind=still, kind=flow, clip_ref ou reuse_key."
        )
    elif mix.get("stock", 0) <= 0.0:
        mix_block = (
            f"stock: 0.00 (PROIBIDO); still: {mix['still']:.2f}; flow: {mix['flow']:.2f}{real_frac}\n"
            "Este canal NAO usa stock de banco (Pexels). E TERMINANTEMENTE PROIBIDO emitir kind=\"stock\".\n"
            "Para CADA cena que normalmente seria stock (exterior real, estrada, patio, acao humana real),\n"
            "use kind=\"still\" com um image_prompt RICO e 100% fiel ao Style Card — o Nano Banana gera tudo.\n"
            "Use flow apenas para momentos-heroi / reveals / movimento tecnico crucial."
        )
    else:
        mix_block = (
            f"stock: {mix['stock']:.2f}; still: {mix['still']:.2f}; flow: {mix['flow']:.2f}{real_frac}\n"
            "Use stock video como primeira escolha para exterior real, estrada, patio, cabine real, oficina real e\n"
            "acoes humanas reais. Use still para explicacoes visuais e quadros contemplativos. Use flow apenas para\n"
            "momentos-heroi, reveals, cutaways mecanicos impossiveis de achar em banco ou movimento tecnico crucial.\n"
            f"Base queries do canal para stock: {base_queries}"
        )

    # HOOK ANIMADO (condicional): nudge pro modelo concentrar os clipes flow na
    # abertura. O cap determinístico (_cap_flow_beats) garante a restrição; isto só
    # ajuda a PREENCHER o hook. Vazio quando o canal não usa front-load.
    _fl_ms = _flow_front_load_ms(config)
    flow_front_hint = (
        f"\n== HOOK ANIMADO ==\n"
        f"Concentre os itens kind=flow (clipes Veo, movimento real) nos blocos da ABERTURA — os que\n"
        f"comecam nos primeiros {_fl_ms // 1000}s de narracao. O hook animado prende o espectador.\n"
        f"DEPOIS dessa janela, prefira still/clip_ref (imagem com Ken Burns); nao gaste flow no corpo.\n"
        if _fl_ms and not _real_em_todos(config) else ""
    )

    # FOTO REAL (condicional): aparece quando o canal declarou a fatia real OU
    # quando o flag duro acervo-primeiro veio de uma config antiga/incompleta.
    # Canal que nao pediu nenhum dos dois nunca ve "real_query" no prompt.
    if mix.get("real", 0) > 0 or _real_em_todos(config):
        # So oferece os tipos que ESTE canal permite (_real_kinds) -- nunca os 4
        # tipos fixos. "pessoa" fica de fora por padrao (REAL_KINDS_PADRAO), entao
        # o exemplo tem que seguir a mesma lista: mostrar "pessoa" aqui ensinaria o
        # modelo a fazer exatamente o que a frase seguinte proibe.
        tipos_permitidos = _real_kinds(config)
        descricoes = ", ".join(_REAL_KIND_DESCRICAO.get(k, k) for k in tipos_permitidos)
        enum_kind = "|".join(tipos_permitidos)
        exemplo_kind = tipos_permitidos[0]
        exemplo_query = _REAL_KIND_EXEMPLO_QUERY.get(exemplo_kind, "Avenida Paulista Sao Paulo")
        exemplo = (
            f'{{"block": 4, "kind": "real", "real_query": "{exemplo_query}",\n'
            f'"real_kind": "{exemplo_kind}", "image_prompt": "photorealistic archival-style\n'
            'photograph, accurate to the real subject", "motion": "ken_burns", "role": "establish"}\n'
        )
        if _real_em_todos(config):
            exemplo = (
                f'{{"block": {blocks[0].index}, "kind": "real", '
                f'"real_query": "{exemplo_query}", "real_kind": "{exemplo_kind}",\n'
                f'"anchor_phrase": "{anchor_example}", "image_prompt": '
                '"photorealistic archival-style photograph, accurate to the real subject", '
                '"motion": "ken_burns", "role": "establish"}\n'
            )
            real_hint = (
                "\n== FOTO REAL (kind=real) — TODOS OS BLOCOS ==\n"
                "TODO bloco deve sair como kind=real. Nao existe julgamento\n"
                "aqui: voce NAO decide se a cena 'merece' foto real. Quem decide e a busca, depois,\n"
                "e ela ja cai pra imagem gerada sozinha quando nao acha.\n"
                f"Tipos permitidos neste canal: {descricoes}.\n"
                "COMO ESCREVER a real_query: pegue o assunto MAIS ESPECIFICO que a frase permite,\n"
                "em INGLES quando o assunto for internacional. Prefira nome proprio quando existir\n"
                "('Josip Broz Tito', 'Sarajevo'). Quando a frase for abstrata ('a inflacao corroeu\n"
                "a poupanca'), NAO invente nome: use o assunto concreto mais proximo do tema do\n"
                "video ('Yugoslav dinar banknotes', 'Belgrade street 1991'). Consulta curta, 2 a 5\n"
                "palavras -- consulta longa nao acha nada.\n"
                "anchor_phrase e OBRIGATORIA: copie literalmente de 1 a 6 palavras DESTE bloco que\n"
                "nomeiam o assunto mostrado. Ela fica no idioma da narracao e define o instante do\n"
                "corte; real_query fica livre para ser a melhor busca em ingles.\n"
                "O image_prompt continua OBRIGATORIO em todos: e o que sera gerado quando a busca\n"
                "nao achar a foto, o que vai acontecer numa boa parte dos blocos.\n"
                f"Campos por bloco: kind=real + real_query + real_kind ({enum_kind}) + "
                "anchor_phrase + image_prompt.\n"
                f"Exemplo: {exemplo}"
            )
        else:
            real_hint = (
                "\n== FOTO REAL (kind=real) ==\n"
                f"Cerca de {round(mix['real'] * 100)}% dos blocos deste video devem usar kind=real:\n"
                f"assuntos APENAS destes tipos: {descricoes}.\n"
                "Assunto de qualquer outro tipo (fora desta lista) NAO pode virar kind=real -- vira\n"
                "still (imagem gerada), mesmo que o assunto exista e seja fotografavel de verdade.\n"
                "CRITERIO OBRIGATORIO PRA real_query: tem que conter um NOME PROPRIO -- de pessoa,\n"
                "lugar, obra, instituicao ou evento datado. 'Avenida Paulista', 'Muro de Berlim',\n"
                "'Getulio Vargas', 'Copa de 1970' servem. 'um banco de praca', 'uma sala de aula\n"
                "vazia', 'um relatorio policial' NAO servem -- sao TIPOS de coisa, nao coisas\n"
                "especificas. Sem nome proprio, use still: a imagem gerada faz isso melhor, porque\n"
                "pode ser exatamente a cena que a narracao descreve, enquanto a foto real seria so\n"
                "uma sala de aula qualquer. Foto real so ganha da imagem gerada quando a IDENTIDADE\n"
                "importa: pra 'uma sala de aula vazia' a gerada e melhor (feita sob medida pra\n"
                "cena); pra 'Avenida Paulista' a real e insubstituivel (e um lugar especifico, nao\n"
                "qualquer avenida).\n"
                "Campos: real_query (o termo de busca, em INGLES quando o assunto for internacional;\n"
                "nome proprio e OBRIGATORIO, ver criterio acima; ano quando ajudar) + real_kind\n"
                f"({enum_kind}) + image_prompt.\n"
                "O image_prompt E OBRIGATORIO tambem no kind=real: e o que sera gerado se a busca\n"
                "nao achar a foto. Nao use kind=real para conceito abstrato ('a inflacao corroeu a\n"
                "poupanca') — isso e still.\n"
                f"Exemplo: {exemplo}"
            )
    else:
        real_hint = ""

    if _real_em_todos(config):
        output_examples = (
            f'  {{"block": {blocks[0].index}, "kind": "real", '
            f'"real_query": "{exemplo_query}", "real_kind": "{exemplo_kind}", '
            f'"anchor_phrase": "{anchor_example}", '
            '"image_prompt": "English fallback prompt", "motion": "ken_burns", '
            '"role": "establish"}'
        )
        output_fields = (
            f'Unico kind permitido: real. Todo item exige real_query + real_kind '
            f'({enum_kind}) + anchor_phrase literal + image_prompt. '
            'clip_ref e reuse_key sao proibidos.'
        )
        reuse_fields = ""
    else:
        output_examples = (
            f'  {{"block": {blocks[0].index}, "kind": "stock", "broll_queries": '
            '["specific English query 1", "specific English query 2", '
            '"specific English query 3"], "motion": "hold", "role": "establish"}},\n'
            f'  {{"block": {blocks[0].index}, "kind": "still", "image_prompt": '
            '"English prompt", "motion": "ken_burns", "role": "detail"}},\n'
            f'  {{"block": {blocks[0].index}, "kind": "flow", "image_prompt": '
            '"English image prompt", "video_prompt": "English Veo prompt", '
            '"motion": "push_in", "role": "emphasis"}'
        )
        output_fields = (
            "Campos por kind: stock=broll_queries; still=image_prompt; "
            "flow=image_prompt+video_prompt."
        )
        reuse_fields = (
            "\nCampos por reuso: clip_ref aponta para um bloco/plano anterior que ja gerou a midia. "
            "Exemplo:\n"
            '{"block": 7, "clip_ref": 3, "motion": "pan", "role": "detail"}.\n'
            "Campo opcional para masters reutilizaveis: reuse_key (curta, em snake_case, igual em "
            "retornos ao\nmesmo local/personagem/objeto)."
        )

    return f"""
Voce e o Visual Director do canal "{config.get('channel')}". Planeje prompts visuais escalaveis a
partir de blocos SRT VEO ja temporizados. Responda apenas JSON.

{_skill('skill-visual-director')}

== VIDEO ==
Titulo: {spec.title}
Nicho: {config.get('niche')} / {config.get('sub_niche')}
Formato: {spec.format}
Idioma do roteiro: {config.get('language', 'pt-BR')}

== CAMADA DE ESTILO VISUAL ATIVA ==
Origem: {style_source}
{style_instructions}

REGRA DE APLICACAO OBRIGATORIA: aplique esta camada em TODO image_prompt e TODO video_prompt.
No Nano Banana e no Veo image-to-video, preserve exatamente o mesmo meio visual, design de
personagens, contornos, texturas, paleta, luz e acabamento da imagem de referencia. Nunca deixe o
video derivar para fotografia, cartoon, 3D ou outro meio que a camada ativa nao tenha pedido.

== REFERENCIAS / ANALISE VISUAL ==
{refs}

== PERSONAGENS / OBJETOS RECORRENTES ==
{descriptors}

== MIX DE MIDIA ALVO ==
{mix_block}
{flow_front_hint}{real_hint}
== AUDIO / TEXTO ==
audio_policy: {audio_policy}
allow_scene_text: {allow_text}
Se audio_policy for ambient_only, prompts de video devem incluir negative audio: no dialogue, no
voiceover, no speech, no singing, no narration.
Se allow_scene_text=false, inclua negative visual: no text overlay, no subtitles, no watermark.

== CONTINUIDADE ==
Lote {batch_no} de {total_batches}. ULTIMOS 3 BLOCOS DO LOTE ANTERIOR (texto cru da narracao,
use para nao quebrar o ritmo nem repetir o ultimo enquadramento):
{previous_json}

{reuso_block}
== BLOCOS SRT VEO A PLANEJAR ==
{blocks_json}

== TEXTO COMPACTO ==
{_blocks_for_prompt(blocks)}

== SAIDA JSON OBRIGATORIA ==
Retorne exatamente:
{{"entities": [
  {{"id": "truck_hero", "type": "subject", "description": "fixed English descriptor"}}
],
"items": [
{output_examples}
]}}

Cubra exatamente os blocos: {want}. Cada bloco deve aparecer uma vez. Nao invente blocos.
{output_fields}{reuse_fields}
motion deve ser um de {list(MOTIONS)}. role deve ser um de {list(SHOT_ROLES)}.
""".strip()


def _coerce_kind(item: dict[str, Any]) -> str:
    kind = item.get("kind")
    if kind in BROLL_KINDS:
        return str(kind)
    if item.get("clip_ref") not in (None, ""):
        return "still"
    if (item.get("real_query") or "").strip():
        return "real"
    if item.get("image_prompt") and item.get("video_prompt"):
        return "flow"
    if item.get("image_prompt"):
        return "still"
    return "stock"


def apply_custom_visual_style_lock(
    beats: list[Beat],
    selection: VisualStyleSelection,
) -> int:
    """Anexa a ancora custom aos prompts finais para nao depender so do LLM.

    O padrao historico nao e reescrito, preservando saida e chaves de dedupe dos
    canais sem personalizacao. `clip_ref` e stock nao tem prompt gerado.
    """
    if not selection.is_custom or not selection.anchor:
        return 0
    anchor = " ".join(selection.anchor.split())
    changed = 0
    for beat in beats:
        beat_changed = False
        if beat.image_prompt and anchor.casefold() not in beat.image_prompt.casefold():
            beat.image_prompt = (
                f"{beat.image_prompt.rstrip().rstrip('.')}. "
                f"Custom visual style lock: {anchor}."
            )
            beat_changed = True
        if beat.video_prompt and anchor.casefold() not in beat.video_prompt.casefold():
            beat.video_prompt = (
                f"{beat.video_prompt.rstrip().rstrip('.')}. "
                f"Preserve the exact custom visual style throughout the entire shot: {anchor}. "
                "No style drift."
            )
            beat_changed = True
        if beat_changed:
            changed += 1
    return changed


def _coerce_clip_ref(item: dict[str, Any]) -> int | None:
    raw = item.get("clip_ref")
    if raw in (None, ""):
        return None
    try:
        ref = int(raw)
    except (TypeError, ValueError):
        raise ValueError(f"block {item.get('block')} clip_ref invalido")
    if ref <= 0:
        raise ValueError(f"block {item.get('block')} clip_ref deve ser positivo")
    return ref


def _validate_item(item: dict[str, Any]) -> int:
    if not isinstance(item, dict) or "block" not in item:
        raise ValueError("visual item sem block")
    block = int(item["block"])
    kind = _coerce_kind(item)
    item["kind"] = kind
    clip_ref = _coerce_clip_ref(item)
    if clip_ref is not None:
        if clip_ref == block:
            raise ValueError(f"block {block} clip_ref nao pode apontar para si mesmo")
        item["clip_ref"] = clip_ref
    if clip_ref is None and kind == "stock" and not item.get("broll_queries"):
        raise ValueError(f"block {block} stock sem broll_queries")
    if clip_ref is None and kind == "still" and not item.get("image_prompt"):
        raise ValueError(f"block {block} still sem image_prompt")
    if clip_ref is None and kind == "flow" and not (item.get("image_prompt") and item.get("video_prompt")):
        raise ValueError(f"block {block} flow sem image_prompt+video_prompt")
    if clip_ref is None and kind == "real" and not (
            (item.get("real_query") or "").strip() and (item.get("image_prompt") or "").strip()):
        raise ValueError(f"block {block} real sem real_query+image_prompt")
    if item.get("motion") not in MOTIONS:
        item["motion"] = "ken_burns" if kind == "still" else "push_in"
    if item.get("role") not in SHOT_ROLES:
        item["role"] = "detail"
    return block


def _validate_acervo_primeiro_item(
    item: dict[str, Any],
    block: VisualBlock,
    allowed_real_kinds: set[str],
) -> None:
    """Contrato duro do preset: toda fala ganha busca, fallback e ancora proprios."""
    numero = int(item.get("block") or 0)
    if _coerce_clip_ref(item) is not None or _reuse_key(item):
        raise ValueError(f"block {numero} acervo-primeiro nao aceita clip_ref/reuse_key")
    if _coerce_kind(item) != "real":
        raise ValueError(f"block {numero} acervo-primeiro exige kind=real")

    bruto = str(item.get("real_kind") or "").strip().lower()
    real_kind = SINONIMOS_REAL_KIND.get(bruto, bruto)
    if real_kind not in allowed_real_kinds:
        raise ValueError(
            f"block {numero} real_kind {bruto!r} fora dos tipos permitidos"
        )
    item["real_kind"] = real_kind

    consulta = str(item.get("real_query") or "").strip()
    if not consulta:
        raise ValueError(f"block {numero} real_query vazia")

    ancora = str(item.get("anchor_phrase") or "").strip()
    if not ancora:
        raise ValueError(f"block {numero} anchor_phrase vazia")
    ancora = _reparar_frase_ancora(ancora, block.text)
    if not _frase_ancora_valida(ancora, block.text):
        raise ValueError(
            f"block {numero} anchor_phrase precisa ser trecho literal de 1 a 6 palavras"
        )
    item["anchor_phrase"] = ancora


def _nearest_covered(block: int, covered: list[int]) -> int:
    """Bloco coberto mais próximo pra reusar: o maior ANTES; senão o menor DEPOIS."""
    before = [c for c in covered if c < block]
    if before:
        return max(before)
    after = [c for c in covered if c > block]
    return min(after)


def _validate_batch(
    raw: dict[str, Any],
    want: set[int],
    *,
    real_em_todos: bool = False,
    blocks_by_index: dict[int, VisualBlock] | None = None,
    allowed_real_kinds: set[str] | None = None,
) -> dict[str, Any]:
    items = raw.get("items") or raw.get("beats")
    if not isinstance(items, list) or not items:
        raise ValueError("visual director sem lista items")
    raw["items"] = items
    seen_list = [_validate_item(item) for item in items]
    seen = set(seen_list)
    if real_em_todos and len(seen_list) != len(seen):
        raise ValueError("visual director repetiu um bloco no mesmo lote")
    if seen - want:
        raise ValueError(f"visual director retornou blocos fora do escopo {sorted(seen - want)}")
    # AUTO-FILL: blocos que o Claude esqueceu viram um still que REUSA (clip_ref) o
    # bloco coberto vizinho — nunca deixa buraco no vídeo nem aborta o lote. Só é
    # possível se ALGUM bloco foi coberto (senão não há de onde reusar).
    missing = sorted(want - seen)
    if real_em_todos:
        if missing:
            raise ValueError(
                f"acervo-primeiro nao cobriu blocos {missing}; cada fala precisa de busca propria"
            )
        contextos = blocks_by_index or {}
        permitidos = allowed_real_kinds or set(REAL_KINDS)
        for item in items:
            numero = int(item["block"])
            bloco = contextos.get(numero)
            if bloco is None:
                raise ValueError(f"block {numero} sem texto para validar anchor_phrase")
            _validate_acervo_primeiro_item(item, bloco, permitidos)
    if missing:
        covered = sorted(seen)  # cobertos ORIGINAIS (têm imagem própria) — ref estável
        if not covered:
            raise ValueError(f"visual director nao cobriu bloco nenhum de {sorted(want)}")
        for blk in missing:
            items.append({
                "block": blk, "kind": "still", "clip_ref": _nearest_covered(blk, covered),
                "motion": "ken_burns", "role": "detail", "image_prompt": "", "video_prompt": "",
                "broll_queries": [],
            })
    if raw.get("entities") is not None and not isinstance(raw.get("entities"), list):
        raise ValueError("entities deve ser lista")
    return raw


_REUSE_KEY_FIELDS = ("reuse_key", "visual_key", "location_id", "entity_id")


def _reuse_key(item: dict[str, Any]) -> str:
    for field in _REUSE_KEY_FIELDS:
        raw = item.get(field)
        if raw not in (None, ""):
            key = str(raw).strip().lower()
            if key:
                return key
    return ""


def _esvaziar_como_reuso(beat: Beat, master_order: int) -> None:
    beat.clip_ref = master_order
    beat.kind = "still"
    beat.broll_queries = []
    beat.image_prompt = ""
    beat.video_prompt = ""
    beat.real_query = ""
    beat.real_kind = ""
    beat.anchor_phrase = ""


def _copiar_midia(src: Beat, dst: Beat) -> None:
    dst.kind = src.kind
    dst.image_prompt = src.image_prompt
    dst.video_prompt = src.video_prompt
    dst.broll_queries = list(src.broll_queries or [])
    dst.real_query = src.real_query
    dst.real_kind = src.real_kind
    dst.anchor_phrase = src.anchor_phrase
    dst.clip_ref = None


def _repair_clip_refs(beats: list[Beat]) -> int:
    """Conserta clip_ref pra frente / inexistente em vez de abortar o video.

    Incidente 21/08 mapa_em_disputa: o Visual Director emitia clip_ref 138 a
    partir da cena 76 (e 247, 301... que nem existiam). spec.validate() derrubava
    o job com audio pronto e zero MP4. Reuso continua valendo: aponta pro master
    anterior; se nao ha anterior, a primeira cena herda a midia e vira o master.
    """
    by_order = {b.order: b for b in beats}
    order_set = set(by_order)
    repaired = 0

    def eh_master(b: Beat) -> bool:
        return b.clip_ref is None

    def master_anterior(order: int) -> int | None:
        for o in range(order - 1, 0, -1):
            b = by_order.get(o)
            if b is not None and eh_master(b):
                return o
        return None

    def invalido(beat: Beat) -> bool:
        ref = beat.clip_ref
        if ref is None:
            return False
        return ref < 1 or ref == beat.order or ref not in order_set or ref > beat.order

    for beat in sorted(beats, key=lambda b: b.order):
        if not invalido(beat):
            continue
        anterior = master_anterior(beat.order)
        if anterior is not None:
            _esvaziar_como_reuso(beat, anterior)
            repaired += 1
            continue
        alvo = by_order.get(beat.clip_ref) if beat.clip_ref in order_set else None
        if alvo is not None and eh_master(alvo) and alvo.order != beat.order:
            _copiar_midia(alvo, beat)
            _esvaziar_como_reuso(alvo, beat.order)
            repaired += 1
            continue
        beat.clip_ref = None
        if not beat.image_prompt:
            beat.kind = "still"
            beat.image_prompt = (beat.text or "")[:120]
        repaired += 1
    return repaired


def _apply_reuse_key_refs(items: list[dict[str, Any]]) -> int:
    """Converte repeticoes de reuse_key em clip_ref para o primeiro plano da chave."""
    master_by_key: dict[str, int] = {}
    converted = 0
    for item in sorted(items, key=lambda it: int(it.get("block") or 0)):
        block = int(item.get("block") or 0)
        key = _reuse_key(item)
        if not key:
            continue
        if _coerce_clip_ref(item) is not None:
            continue
        master = master_by_key.get(key)
        if master and master != block:
            item["clip_ref"] = master
            item["broll_queries"] = []
            item["image_prompt"] = ""
            item["video_prompt"] = ""
            if item.get("kind") not in BROLL_KINDS:
                item["kind"] = "still"
            converted += 1
            continue
        master_by_key[key] = block
    return converted


def _enforce_no_stock(beats: list[Beat], style_card: str = "") -> int:
    """Converte beats kind='stock' em 'still' GERADO (canal stock:0 / all-generated).

    O modelo ignora o media_mix e vaza stock; aqui forcamos deterministicamente.
    Um stock beat so tem broll_queries (sem image_prompt) — sintetizamos o
    image_prompt das queries + Style Card pra o Nano Banana gerar algo on-style em
    vez de bater no Pexels. Retorna quantos converteu."""
    converted = 0
    for b in beats:
        if b.clip_ref is not None:
            continue
        if b.kind != "stock":
            continue
        seed = ", ".join((b.broll_queries or [])[:3]) or (b.text or "")[:120]
        b.image_prompt = (f"{seed}. {style_card}".strip() if style_card else seed.strip())
        b.kind = "still"
        b.broll_queries = []
        if b.motion not in MOTIONS:
            b.motion = "ken_burns"
        converted += 1
    return converted


def _enforce_no_real(beats: list[Beat]) -> int:
    """Converte vazamentos de acervo em still gerada quando real:0."""
    converted = 0
    for beat in beats:
        if beat.clip_ref is not None or beat.kind != "real":
            continue
        beat.kind = "still"
        beat.real_query = ""
        beat.real_kind = ""
        beat.anchor_phrase = ""
        beat.broll_queries = []
        beat.video_prompt = ""
        beat.motion = "ken_burns"
        converted += 1
    return converted


def _flow_front_load_ms(config: dict[str, Any]) -> int:
    """Janela (ms) em que os clipes Veo se concentram — HOOK ANIMADO. 0 = desligado
    (clipes espalhados pelo vídeo, comportamento legado). Lê
    `visual_director.flow_front_load_seconds` (ou top-level `flow_front_load_seconds`)."""
    secs = (config.get("visual_director") or {}).get("flow_front_load_seconds")
    if secs is None:
        secs = config.get("flow_front_load_seconds")
    try:
        return max(0, int(float(secs))) * 1000 if secs else 0
    except (TypeError, ValueError):
        return 0


def _cap_flow_beats(beats: list[Beat], max_flow: int | None, *, front_load_ms: int | None = None) -> int:
    if max_flow is None or max_flow < 0:
        return 0
    flow_idx = [i for i, beat in enumerate(beats) if beat.kind == "flow" and beat.clip_ref is None]

    def _to_still(idx: int) -> None:
        beats[idx].kind = "still"
        beats[idx].video_prompt = ""
        beats[idx].motion = "ken_burns"

    # HOOK ANIMADO: só clipes que COMEÇAM na janela inicial sobrevivem (espalhados até
    # o budget); todo o resto — inclusive flow depois da janela — vira still. Assim a
    # abertura é animada e o corpo do vídeo é imagem (pedido do usuário).
    if front_load_ms is not None and front_load_ms > 0:
        in_window = [i for i in flow_idx if (getattr(beats[i], "start_ms", None) or 0) < front_load_ms]
        keep = set(_spaced_pick(in_window, max_flow))
        converted = 0
        for idx in flow_idx:
            if idx not in keep:
                _to_still(idx)
                converted += 1
        return converted

    # Legado: espalha os clipes mantidos uniformemente pelo vídeo inteiro.
    total = len(flow_idx)
    if total <= max_flow:
        return 0
    if max_flow == 0:
        keep = set()
    elif max_flow == 1:
        keep = {flow_idx[total // 2]}
    else:
        keep = {flow_idx[round(k * (total - 1) / (max_flow - 1))] for k in range(max_flow)}
    converted = 0
    for idx in flow_idx:
        if idx not in keep:
            _to_still(idx)
            converted += 1
    return converted


def _refresh_media_stats(stats: dict[str, int], spec: VideoSpec) -> None:
    counts = {"flow": 0, "still": 0, "stock": 0}
    clip_refs = 0
    for beat in spec.beats:
        counts[beat.kind] = counts.get(beat.kind, 0) + 1
        if beat.clip_ref is not None:
            clip_refs += 1
    stats.update(counts)
    stats["clip_refs"] = clip_refs
    stats["generation_beats"] = len(spec.beats) - clip_refs


def _spaced_pick(indexes: list[int], limit: int) -> list[int]:
    if limit <= 0:
        return []
    if len(indexes) <= limit:
        return list(indexes)
    if limit == 1:
        return [indexes[len(indexes) // 2]]
    return [indexes[round(k * (len(indexes) - 1) / (limit - 1))] for k in range(limit)]


def _role_priority(beat: Beat) -> int:
    if beat.kind == "flow":
        return 4
    if beat.role == "emphasis":
        return 3
    if beat.role == "establish":
        return 2
    return 1


def _enforce_unique_image_budget(beats: list[Beat], max_images: int | None) -> int:
    """Converte imagens excedentes em reuso deterministicamente.

    O prompt ja pede para o modelo respeitar o teto. Esta rede de seguranca evita
    gastar Nano Banana quando o modelo ignora a instrucao em parte do plano.
    """
    if max_images is None or max_images < 0:
        return 0
    image_idx = [
        i for i, beat in enumerate(beats)
        if beat.clip_ref is None and beat.kind in {"still", "flow"}
    ]
    if len(image_idx) <= max_images:
        return 0
    if max_images <= 0:
        return 0

    keep: set[int] = {image_idx[0]}
    remaining = max_images - 1
    for priority in (4, 3, 2, 1):
        if remaining <= 0:
            break
        group = [i for i in image_idx if i not in keep and _role_priority(beats[i]) == priority]
        chosen = _spaced_pick(group, remaining)
        keep.update(chosen)
        remaining = max_images - len(keep)

    converted = 0
    keep_sorted = sorted(keep)
    for idx in image_idx:
        if idx in keep:
            continue
        prior = [master for master in keep_sorted if master < idx]
        if not prior:
            continue
        beat = beats[idx]
        beat.clip_ref = beats[prior[-1]].order
        beat.kind = "still"
        beat.broll_queries = []
        beat.image_prompt = ""
        beat.video_prompt = ""
        converted += 1
    return converted


def _items_to_beats(
    blocks: list[VisualBlock],
    items: list[dict[str, Any]],
    *,
    real_em_todos: bool = False,
) -> list[Beat]:
    by_block = {int(item["block"]): item for item in items}
    beats: list[Beat] = []
    for order, block in enumerate(blocks, 1):
        item = by_block[block.index]
        kind = _coerce_kind(item)
        clip_ref = _coerce_clip_ref(item)
        broll_queries: list[str] = []
        image_prompt = ""
        video_prompt = ""
        if clip_ref is None and kind == "stock":
            broll_queries = [str(q).strip() for q in (item.get("broll_queries") or []) if str(q).strip()]
        elif clip_ref is None and kind == "still":
            image_prompt = str(item.get("image_prompt") or "").strip()
        elif clip_ref is None and kind == "flow":
            image_prompt = str(item.get("image_prompt") or "").strip()
            video_prompt = str(item.get("video_prompt") or "").strip()
        real_query = ""
        real_kind = ""
        anchor_phrase = ""
        if clip_ref is None and kind == "real":
            real_query = str(item.get("real_query") or "").strip()
            anchor_phrase = str(item.get("anchor_phrase") or "").strip()
            # .lower() nao e enfeite: real_kind vira a CHAVE do banco compartilhado
            # (chave_real -> bank_key(aspect=kind)), e bank_key nao normaliza esse
            # campo. "Pessoa" e "pessoa" virariam dois baldes e o cache pararia de
            # acertar sem erro nenhum.
            # SEM default "pessoa" quando o modelo omite o campo: um beat real sem
            # tipo declarado e MALFORMADO, e malformado nao vira o tipo mais
            # perigoso em silencio (achado da revisao -- so nao causava dano
            # porque pessoa esta fora do default, mas era so sorte de config).
            bruto = str(item.get("real_kind") or "").strip().lower()
            # SINONIMOS_REAL_KIND: o prompt e majoritariamente em ingles e o modelo
            # deriva pro vocabulario do resto do texto ("object" em vez de
            # "objeto") -- normaliza sinonimo conhecido ANTES de checar contra
            # REAL_KINDS.
            real_kind = SINONIMOS_REAL_KIND.get(bruto, bruto)
            # o prompt do Flow vem junto: e o que o beat vira se a busca falhar (ou
            # se o vocabulario nao bater, proximas linhas -- capturado aqui pra
            # servir os dois casos)
            image_prompt = str(item.get("image_prompt") or "").strip()
            if real_kind not in REAL_KINDS:
                # Vocabulario fora do esperado -- ausente, ou nem literal nem
                # sinonimo conhecido (ex.: "thing", "coisa"; "" cai aqui tambem,
                # pois "" nunca esta em REAL_KINDS). Nasce still AQUI, no
                # planejamento, que e onde a informacao (o valor bruto que o
                # modelo escreveu, ou a ausencia dele) existe. Deixar virar "real"
                # pra ser recusado la na frente em resolve.py confundiria
                # degradados: pareceria "nao achei foto" quando na verdade foi
                # "tipo no vocabulario errado ou nem declarado" -- a mesma
                # invisibilidade que motivou este fix. image_prompt ja foi
                # capturado acima, entao o still tem o que precisa pra renderizar.
                kind = "still"
                real_query = ""
                real_kind = ""
                anchor_phrase = ""
            elif not real_em_todos and not _consulta_pesquisavel(real_query, block.text):
                # SEM NOME PRÓPRIO -> still, aqui no planejamento.
                #
                # Foto de arquivo só existe pra assunto que tem NOME. "luxury
                # mansion exterior", "anonymous simple life", "private wedding
                # ceremony" não são coisas específicas: são TIPOS de coisa, e a
                # imagem gerada faz isso melhor porque é feita sob medida pra
                # frase, enquanto a busca traz uma mansão qualquer.
                #
                # Medido em 2026-08-13 num roteiro real (Athina Onassis, 51
                # cenas `real`): 15 consultas (29%) nasceram genéricas e o que
                # elas trouxeram foi lixo -- "private wedding ceremony" devolveu
                # um casamento indiano sem relação nenhuma com a história.
                #
                # Isto é o meio-termo entre os dois modos. O modo seletivo pedia
                # ao modelo um JUÍZO ("esta cena merece foto real?"), que ele fazia
                # com parcimônia demais (6 de 41). O `real_em_todos` tirou o juízo
                # e passou a exigir consulta pra TODA cena, inclusive as abstratas
                # -- e é assim que se fabrica "anonymous simple life". Aqui o
                # modelo não julga gosto: ele só responde um FATO verificável --
                # esta cena tem um sujeito com nome? Não tem: gera.
                kind = "still"
                real_query = ""
                real_kind = ""
                anchor_phrase = ""
        motion = str(item.get("motion") or ("ken_burns" if kind == "still" else "push_in"))
        role = str(item.get("role") or "detail")
        beats.append(Beat(
            order=order,
            beat_type="development",
            text=block.text,
            broll_queries=broll_queries,
            kind=kind,
            image_prompt=image_prompt,
            video_prompt=video_prompt,
            real_query=real_query,
            real_kind=real_kind,
            motion=motion if motion in MOTIONS else "push_in",
            role=role if role in SHOT_ROLES else "detail",
            narration_span=block.text,
            anchor_phrase=anchor_phrase,
            start_ms=block.start_ms,
            end_ms=block.end_ms,
            clip_ref=clip_ref,
        ))
    return beats


def apply_visual_director_plan(
    spec: VideoSpec,
    blocks: list[VisualBlock],
    plan: dict[str, Any],
    *,
    flow_cap: int | None,
    front_load_ms: int | None = None,
    real_em_todos: bool = False,
) -> dict[str, int]:
    items = [dict(item) for item in (plan.get("items") or []) if isinstance(item, dict)]
    auto_clip_refs = _apply_reuse_key_refs(items)
    spec.beats = _items_to_beats(blocks, items, real_em_todos=real_em_todos)
    capped = _cap_flow_beats(spec.beats, flow_cap, front_load_ms=front_load_ms)
    spec.visual_entities = [
        VisualEntity.from_dict(e)
        for e in (plan.get("entities") or [])
        if isinstance(e, dict) and (e.get("id") or e.get("description"))
    ]
    spec.repair()
    repaired_refs = _repair_clip_refs(spec.beats)
    if repaired_refs:
        print(
            f"[vd] AVISO: consertei {repaired_refs} clip_ref(s) invalidos "
            "(apontavam pra frente ou pra cena inexistente)",
            flush=True,
        )
    spec.validate()
    counts = {"flow": 0, "still": 0, "stock": 0}
    clip_refs = 0
    for beat in spec.beats:
        counts[beat.kind] = counts.get(beat.kind, 0) + 1
        if beat.clip_ref is not None:
            clip_refs += 1
    durs = [(beat.end_ms - beat.start_ms) / 1000 for beat in spec.beats if beat.end_ms is not None and beat.start_ms is not None]
    return {
        "blocks": len(blocks),
        "shots": len(spec.beats),
        "entities": len(spec.visual_entities),
        "avg_dur_s": round(sum(durs) / len(durs), 1) if durs else 0,
        "capped_to_still": capped,
        "clip_refs": clip_refs,
        "auto_clip_refs": auto_clip_refs,
        "repaired_clip_refs": repaired_refs,
        "generation_beats": len(spec.beats) - clip_refs,
        **counts,
    }


def _previous_block_texts(batches: list[list[VisualBlock]], batch_idx: int, n: int = 3) -> list[str]:
    """Janela contextual ESTATICA: ultimos `n` block texts do lote anterior.

    Pre-computado fora do paralelismo (zero dependencia entre futures). O Style
    Card travado + character_descriptors ja garantem coerencia visual entre
    lotes; isso aqui ajuda so o ritmo narrativo."""
    if batch_idx == 0:
        return []
    prev_lote = batches[batch_idx - 1]
    return [b.text for b in prev_lote[-n:]]


def plan_visual_director(
    spec: VideoSpec,
    config: dict[str, Any],
    srt_veo_text: str,
    *,
    srt_legenda_text: str | None = None,
    claude_cmd: str = "claude",
    claude_model: str | None = None,
    timeout_s: int = 600,
    cwd: Path | None = None,
    attempts: int = 3,
    batch: int = 30,
    short_block_ms: int = 2500,
    flow_budget: int | None = None,
    max_workers: int = 8,
) -> dict[str, int]:
    blocks = merge_short_blocks(parse_srt_veo_blocks(srt_veo_text), min_ms=short_block_ms)
    if not blocks:
        raise ValueError("SRT VEO sem blocos validos")

    # RITMO: o bloco VEO dura ~8s por construcao. Quebra no fim das frases pra cada
    # pedaco ganhar imagem PROPRIA. Sem SRT de legenda, nada muda.
    #
    # SO quando ha orcamento pra uma imagem por cena. Dividir sem orcamento nao cria
    # imagem nenhuma: `_enforce_unique_image_budget` converte o excedente em clip_ref
    # e o video sai com as MESMAS imagens em mais pedacos -- ou seja, mais repeticao,
    # que e o oposto do objetivo. Canais com teto apertado (historias, ecosdasenzala:
    # 60 imagens) ficam na cadencia do VEO ate alguem decidir pagar por mais imagem.
    antes = len(blocks)
    candidatos = dividir_blocos_por_frase(blocks, parse_srt_cues(srt_legenda_text or ""))
    if len(candidatos) > antes:
        teto = _unique_image_budget(config, len(candidatos), candidatos)
        if _real_em_todos(config) or teto >= len(candidatos) * 0.8:
            blocks = candidatos
            media = sum(b.duration_ms for b in blocks) / len(blocks) / 1000.0
            print(f"[vd] ritmo por frase: {antes} blocos VEO -> {len(blocks)} cenas "
                  f"(media {media:.1f}s por imagem)", flush=True)
        else:
            print(f"[vd] ritmo por frase PULADO: {len(candidatos)} cenas precisariam de "
                  f"~{len(candidatos)} imagens, mas o orcamento e {teto}. Dividir aqui so "
                  f"aumentaria o reuso. Cadencia segue a do VEO (~8s).", flush=True)

    visual_style = resolve_visual_style(config)
    if visual_style.status == "invalid":
        print(f"[vd] AVISO: {visual_style.warning}", flush=True)
    elif visual_style.is_custom:
        print(
            f"[vd] estilo visual personalizado ativo: {visual_style.skill_path.name}",
            flush=True,
        )

    model = claude_model or config.get("claude_model")
    force_acervo_primeiro = _real_em_todos(config)
    allowed_real_kinds = set(_real_kinds(config))
    batches = chunk_blocks(blocks, batch=batch)
    total = len(batches)
    workers = max(1, min(max_workers, total))

    def _run_one(batch_no: int, lote: list[VisualBlock]) -> dict[str, Any]:
        want = {block.index for block in lote}
        blocks_by_index = {block.index: block for block in lote}
        prompt = build_visual_director_prompt(
            spec, config, lote, batch_no=batch_no, total_batches=total,
            previous_block_texts=_previous_block_texts(batches, batch_no - 1),
            visual_style=visual_style,
        )
        # max_tokens generoso por TAMANHO do lote — cada block vira 1 item JSON
        # (~200 tokens: prompts EN + motion + role) + as entities. Sem isto a saida
        # de um lote grande TRUNCA no default (~8192) -> JSON invalido -> lote falha.
        mt = min(24000, 4000 + len(lote) * 240)
        return run_claude_json(
            prompt,
            build_fn=lambda r, w=want, ctx=blocks_by_index: _validate_batch(
                r,
                w,
                real_em_todos=force_acervo_primeiro,
                blocks_by_index=ctx,
                allowed_real_kinds=allowed_real_kinds,
            ),
            claude_cmd=claude_cmd,
            model=model,
            timeout_s=timeout_s,
            cwd=cwd,
            attempts=attempts,
            label=f"visual_director_{batch_no}",
            max_tokens=mt,
        )

    print(f"[vd] disparando {total} lote(s) em paralelo (workers={workers})...", flush=True)
    results: dict[int, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = {ex.submit(_run_one, no, lote): no for no, lote in enumerate(batches, 1)}
        for fut in as_completed(futures):
            no = futures[fut]
            try:
                results[no] = fut.result()
            except Exception as exc:
                # Um lote sem shots viraria BURACO no video (blocos do SRT sem cena).
                # Aborta limpo nomeando o lote e CANCELA os pendentes (nao desperdica
                # chamadas Claude pagas das futures que ainda nao comecaram).
                for pend in futures:
                    pend.cancel()
                raise RuntimeError(
                    f"Visual Director: lote {no}/{total} falhou ({exc}). Abortei — um lote "
                    f"sem shots deixaria blocos do SRT sem cena (buraco no video). "
                    f"Rode de novo com --replan, ou --from-spec pra retomar."
                ) from exc
            print(f"[vd] lote {no}/{total} OK", flush=True)

    all_items: list[dict[str, Any]] = []
    entity_by_id: dict[str, dict[str, Any]] = {}
    for no in sorted(results):  # ordem por nº do lote -> consolidacao DETERMINISTICA
        raw = results[no]
        all_items.extend(raw.get("items") or [])
        for e in raw.get("entities") or []:
            if not isinstance(e, dict):
                continue
            key = str(e.get("id") or e.get("description") or "")
            if not key:
                continue
            if key in entity_by_id:
                # mesmo id em lotes diferentes com descricao divergente: mantem a do
                # lote MENOR (deterministico), mas avisa — senao a continuidade visual
                # muda em silencio dependendo de qual lote chegou primeiro.
                prev = str(entity_by_id[key].get("description") or "")
                cur = str(e.get("description") or "")
                if prev != cur and cur:
                    print(f"[vd] AVISO: entity '{key}' com descricoes divergentes entre lotes "
                          f"(mantendo a do lote menor): '{prev[:50]}' vs '{cur[:50]}'", flush=True)
            else:
                entity_by_id[key] = e

    flow_cap = _flow_cap(config, len(blocks), flow_budget)
    # Acervo-primeiro nao usa Flow nem no prompt nem no spec; uma janela legada
    # aqui so produziria telemetria enganosa (`flow_front_load_s`).
    front_load_ms = 0 if force_acervo_primeiro else _flow_front_load_ms(config)
    stats = apply_visual_director_plan(
        spec, blocks, {"entities": list(entity_by_id.values()), "items": all_items},
        flow_cap=flow_cap, front_load_ms=front_load_ms,
        real_em_todos=force_acervo_primeiro,
    )
    custom_locked = apply_custom_visual_style_lock(spec.beats, visual_style)
    if custom_locked:
        stats["custom_style_locked"] = custom_locked
    if front_load_ms:
        stats["flow_front_load_s"] = front_load_ms // 1000
    # REDE DE SEGURANCA stock:0 — o modelo ignora o media_mix e vaza kind=stock
    # (~30% observado). Converte qualquer stock vazado em STILL gerado. ZERO Pexels.
    if _media_mix(config).get("stock", 0) <= 0.0:
        effective_anchor = visual_style.anchor if visual_style.is_custom else _style_card(config)
        converted = _enforce_no_stock(spec.beats, effective_anchor)
        if converted:
            stats["stock_converted_to_still"] = converted
            print(f"[vd] stock:0 ENFORCED -> {converted} cena(s) stock vazadas viraram still "
                  f"gerada (zero Pexels)", flush=True)
    # O flag duro prevalece sobre `media_mix.real`, inclusive em configs antigas
    # que ainda trazem real:0. O prompt e o gate ja exigiram uma busca por bloco;
    # apagar tudo aqui transformaria silenciosamente o modo acervo em IA total.
    if not force_acervo_primeiro and _media_mix(config).get("real", 0) <= 0.0:
        no_real = _enforce_no_real(spec.beats)
        if no_real:
            stats["real_converted_to_still"] = no_real
            print(
                f"[vd] real:0 ENFORCED -> {no_real} cena(s) real vazadas "
                "viraram still gerada (zero acervo)",
                flush=True,
            )
    image_budget = _unique_image_budget(config, len(blocks), blocks)
    # `real_em_todos` promete uma midia propria por bloco: fotos reais sao
    # downloads, e as cenas que degradarem precisam manter o image_prompt feito
    # para AQUELA fala. Aplicar o teto generico aqui apagava esses prompts e
    # apontava a cena para uma imagem anterior arbitraria; no Athina foram 26
    # trocas erradas com mediana de 3,7s, percebidas como atraso imagem<->fala.
    budget_converted = (0 if _real_em_todos(config)
                        else _enforce_unique_image_budget(spec.beats, image_budget))
    if budget_converted:
        spec.repair()
        spec.validate()
        print(f"[vd] orcamento visual ENFORCED -> {budget_converted} imagem(ns) excedentes "
              f"viraram clip_ref (teto={image_budget})", flush=True)
    # SINCRONIA: por ultimo, com o elenco de cenas ja fechado. A cena entra quando o
    # assunto dela e falado, nao no comeco do preambulo -- ver `ancorar_no_assunto`.
    reancoradas = ancorar_no_assunto(spec.beats, parse_srt_cues(srt_legenda_text or ""))
    if reancoradas:
        stats["cenas_reancoradas"] = reancoradas
        print(f"[vd] sincronia: {reancoradas} cena(s) reancoradas no instante em que o "
              f"assunto delas e falado", flush=True)
    _refresh_media_stats(stats, spec)
    stats["image_budget"] = image_budget
    stats["image_budget_converted_to_clip_ref"] = budget_converted
    stats["batches"] = total
    stats["flow_cap"] = flow_cap
    return stats
