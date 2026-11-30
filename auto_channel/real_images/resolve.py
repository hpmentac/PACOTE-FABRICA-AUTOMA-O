"""A cascata: para cada beat kind='real', achar uma foto de verdade — ou degradar.

REGRA QUE MANDA EM TUDO: nada aqui pode abortar o vídeo. Fonte fora do ar,
legenda que não casa, download quebrado, banco corrompido — todos terminam no
mesmo lugar: beat.kind = 'still', que é o caminho que já existia. O que NÃO pode
é degradar em silêncio, então cada saída incrementa um contador que sobe para o
visual_audit.json.
"""
from __future__ import annotations

import re
import shutil
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import verify
from .bank import chave_real, procedencia, registrar_real
from .framing import IA_MODELO as UPSCALE_MODELO_PADRAO
from .types import ImageHit
# Le a MESMA lista que o visual director oferece ao modelo -- nao inventa um
# segundo default aqui. Dois defaults que divergem e exatamente como o
# _media_mix ja falhou uma vez neste plano (valor publicado, nunca lido pelo
# consumidor, nada avisava).
from ..visual_director import _real_kinds as _real_kinds_permitidos

# A ordem muda com o tipo de assunto. Lugar/objeto não entra aqui: o `stock`
# (Pexels) já cobre bem e é vídeo de verdade, não foto parada.
CASCATA_POR_TIPO: dict[str, list[str]] = {
    "pessoa": ["wikimedia", "getty", "yandex"],
    "evento": ["wikimedia", "getty", "yandex"],
    "lugar": ["wikimedia", "getty"],
    "objeto": ["wikimedia", "getty"],
}
CASCATA_PADRAO = ["wikimedia", "getty", "yandex"]
FONTES_CONHECIDAS = ("wikimedia", "getty", "yandex")


def _ordem_fontes(cfg: dict, tipo: str) -> list[str]:
    """Aplica a ordem explícita do canal sem mudar a cascata dos legados."""
    historica = list(CASCATA_POR_TIPO.get(tipo, CASCATA_PADRAO))
    raw = cfg.get("source_order") if isinstance(cfg, dict) else None
    if not isinstance(raw, list):
        return historica
    ordem: list[str] = []
    for value in raw:
        name = str(value).strip().lower()
        if name in FONTES_CONHECIDAS and name not in ordem:
            ordem.append(name)
    return ordem or historica

MIN_LADO_MAIOR_PADRAO = 500
# 2026-08-13: upscale_abaixo_de (piso de pixels da FONTE) saiu. Sem recorte
# (ver framing.py), a escala que decide o upscale caiu muito -- o mesmo
# retrato que precisava de 6.37x pra cobrir precisa de so 2.35x pra caber --
# e o piso de pixels virou redundante com o teto de ESCALA que o proprio
# preparar() ja calcula (upscale_acima_de). Dois knobs decidindo a mesma
# coisa e a familia de defeito que este projeto ja bateu (publish_times vs
# daily_frequency discordando) -- por isso SAIU, nao ficou como um segundo
# controle.
UPSCALE_ACIMA_DE_PADRAO = 2.0
# Quantas candidatas pedir a cada fonte.
#
# ERA 8, e esse era o defeito mais caro da feature -- o usuario abriu o Getty na
# mao, viu varias fotos boas e perguntou por que nao pegamos. Medido em
# 2026-08-13: a pagina de busca do Getty devolve 60 fotos, TODAS no mesmo HTML
# que ja baixamos. Pedir 8 era jogar 52 fora DEPOIS de ja te-las em maos, e as
# boas que ele viu estavam na 12a, na 30a, na 50a.
#
# Subir isto nao custa requisicao nenhuma: e o mesmo download, so parseado
# inteiro. O unico custo real e a conferencia, e quem limita isso e o orcamento
# de visao por beat (MAX_VISAO_POR_BEAT), nao este numero.
CANDIDATAS_POR_FONTE = 60
# Orcamento de VISAO por beat -- POR BEAT, nao por fonte.
#
# Antes eram 3 POR FONTE, o que somado ao teto de 8 candidatas fazia a visao
# olhar 3 de 60 fotos disponiveis (5%). E as 3 eram escolhidas pela legenda, que
# e justamente o criterio que erra: ela prefere quem tem as palavras certas, nao
# quem MOSTRA a pessoa.
#
# 12 por beat, parando na primeira aprovada. Na pratica custa muito menos que
# isso: quando a foto certa esta entre as primeiras (o caso comum), gasta 1 ou 2.
# O pior caso -- beat sem nenhuma foto boa -- gasta 12 e degrada, que e o preco
# de ter procurado de verdade.
MAX_VISAO_POR_BEAT = 12
MAX_CANDIDATAS_VISAO = MAX_VISAO_POR_BEAT  # compat com quem importava o nome antigo

# Orcamento TOTAL de candidatas por beat com FALLBACK (pessoa/lugar/evento),
# somando o painel da consulta especifica e o da generica. Cada PAINEL continua
# com no maximo 12 -- a geometria de montagem em que a precisao do Luna foi
# MEDIDA (8/12); o que sobe e quantas candidatas o beat pode julgar antes de
# degradar. Decisao do usuario em 2026-08-17, depois do run 67zp0y (19 de 29
# cenas de pessoa em IA com foto real existindo); estendido a lugar/evento
# nomeados no mesmo dia -- OBJETO fica de fora de proposito: cena de objeto
# generico sai MELHOR gerada (pode ser exatamente o que a narracao descreve).
MAX_VISAO_COM_FALLBACK = 20
MAX_VISAO_POR_BEAT_PESSOA = MAX_VISAO_COM_FALLBACK  # compat com o nome anterior
_TIPOS_COM_FALLBACK = ("pessoa", "lugar", "evento")

# Reuso espacado (ultima cartada antes da IA): foto ja aprovada NESTE video pode
# cobrir outra cena da MESMA entidade, desde que longe o bastante pra nao
# parecer repeticao (o Ken Burns por cena disfarca o resto) e com teto de reusos
# por foto. O never_same_video do BANCO nao muda -- isto e orquestrado aqui no
# resolve, sem tocar no asset_bank compartilhado. Afrouxado de 18/1 pra 12/2 em
# 2026-08-17 a pedido do usuario, depois de assistir o resultado.
REUSO_DISTANCIA_MIN = 12   # beats (~48s no ritmo de ~4s por cena)
REUSO_MAX_POR_FOTO = 2
_TIPOS_COM_REUSO = ("pessoa", "lugar", "evento")

# Ano solto na consulta: "1991", "1980s", "2001". O `s` opcional cobre a decada,
# que o visual director escreve com frequencia ("Yugoslav People's Army 1980s").
_ANO_NA_CONSULTA = re.compile(r"\s*\b(?:1[0-9]{3}|20[0-9]{2})s?\b\s*")

# Idade/epoca na consulta ("child", "young", "present day", "35 years old"...):
# reusar uma foto ATRAVESSANDO um marcador destes poe a pessoa com a idade
# errada na tela -- exatamente o erro que a visao existe pra impedir. Lista
# curta e conservadora, em ingles (o visual director escreve em ingles), com os
# equivalentes pt que ja apareceram em consulta real.
_MARCADOR_DE_EPOCA = re.compile(
    r"\b(child(ren)?|kid|baby|infant|teen(ager)?|young|elderly|old(er)?|"
    r"years?\s+old|present\s+day|crianca|jovem|bebe|idos[oa]|atual)\b",
    re.IGNORECASE,
)


def tem_marcador_de_epoca(consulta: str) -> bool:
    consulta = consulta or ""
    return bool(_MARCADOR_DE_EPOCA.search(consulta)) or bool(
        _ANO_NA_CONSULTA.search(consulta)
    )


def consulta_generica(consulta: str) -> str:
    """Prefixo de nome proprio da consulta ("Athina Onassis child 1988" ->
    "Athina Onassis"), para o SEGUNDO painel de um beat de pessoa.

    Mesma regra de variantes_de_busca: muda o que a busca DEVOLVE, nunca o que
    a visao ACEITA -- o julgamento do painel generico usa a consulta ORIGINAL,
    idade/epoca inclusas. Menos de 2 palavras proprias e amplo demais
    ("Onassis" sozinho) e nao gera variante; consulta que ja e so o nome idem.
    """
    palavras = (consulta or "").split()
    prefixo: list[str] = []
    for palavra in palavras:
        if palavra[:1].isupper():
            prefixo.append(palavra)
        else:
            break
    if len(prefixo) < 2:
        return ""
    generica = " ".join(prefixo)
    return "" if generica == consulta else generica


def consulta_generica_nomeada(consulta: str) -> str:
    """Nomes proprios em QUALQUER posicao ("Skorpios island Greece" ->
    "Skorpios Greece"), para o painel generico de LUGAR/EVENTO.

    O prefixo de pessoa nao serve aqui: lugar e evento carregam descritores
    minusculos no meio da consulta e o prefixo pararia na primeira palavra.
    Ano nao e nome proprio (comeca com digito). Mesma regra dos outros
    fallbacks: muda o que a busca DEVOLVE, nunca o que a visao ACEITA."""
    nomeados = [p for p in (consulta or "").split() if p[:1].isupper()]
    if not nomeados:
        return ""
    generica = " ".join(nomeados)
    return "" if generica == (consulta or "").strip() else generica


def _fallback_de_busca(consulta: str, tipo: str) -> str:
    """Consulta do SEGUNDO painel por tipo; "" = tipo sem fallback (objeto)."""
    if tipo == "pessoa":
        return consulta_generica(consulta)
    if tipo in ("lugar", "evento"):
        return consulta_generica_nomeada(consulta)
    return ""


def _entidade_da_consulta(consulta: str, tipo: str = "pessoa") -> str:
    """Chave de ENTIDADE para o reuso espacado, com regra POR TIPO.

    pessoa: prefixo do nome ("Athina Onassis portrait" == "... equestrian").
    lugar: conjunto de nomes proprios, insensivel a ordem/descritor.
    evento: a consulta INTEIRA sem ano -- "Onassis funeral" e "Onassis
    wedding" dividem os nomes proprios e NAO sao o mesmo momento; reusar
    cruzado poria o funeral na cena do casamento."""
    consulta = (consulta or "").strip()
    if tipo == "evento":
        base = _ANO_NA_CONSULTA.sub(" ", consulta)
        return re.sub(r"\s{2,}", " ", base).strip().lower()
    if tipo == "lugar":
        nomeados = sorted(p.lower() for p in consulta.split() if p[:1].isupper())
        if nomeados:
            return " ".join(nomeados)
        base = _ANO_NA_CONSULTA.sub(" ", consulta)
        return re.sub(r"\s{2,}", " ", base).strip().lower()
    generica = consulta_generica(consulta)
    base = generica or _ANO_NA_CONSULTA.sub(" ", consulta)
    return re.sub(r"\s{2,}", " ", base).strip().lower()


def variantes_de_busca(consulta: str) -> list[str]:
    """A consulta como o visual director escreveu, e depois SEM o ano.

    MEDIDO em 2026-08-13, nas 6 consultas que o visual director escreveu para um
    roteiro de producao do When Nations End (Iugoslavia):

        Wikimedia   com ano | sem ano        Getty      com ano | sem ano
        "Josip Broz Tito 1980"    0 |  8     idem            8 |  8
        "Slobodan Milosevic 1987" 0 |  8     idem            1 |  8
        "University of Pristina Kosovo 1981" 0 | 8           0 |  8
        "Yugoslav People's Army 1980s"       0 | 8           0 |  8

    A busca do Wikimedia e LITERAL: o ano na consulta zera o resultado em 4 de 5
    casos. E o ano esta la por instrucao do proprio plano ("nome proprio + ano"),
    entao a orientacao que existe pra melhorar a consulta estava, sozinha,
    apagando a MELHOR fonte -- a que entrega o original em ate 8196px, sem
    upscale, e em dominio publico. O Getty tolera na maioria, mas tambem perde.

    Por que isto NAO afrouxa a conferencia: a conferencia por legenda ja ignora
    ano de proposito (`token_que_distingue` pula ano, porque a legenda da foto
    quase nunca repete o ano). O ano so servia pra busca. Toda candidata que
    entrar por aqui passa exatamente pela mesma `casa_legenda` de antes, com a
    consulta ORIGINAL -- o que muda e quais candidatas chegam a ser conferidas,
    nunca quais sao aceitas.
    """
    consulta = (consulta or "").strip()
    if not consulta:
        return []
    sem_ano = _ANO_NA_CONSULTA.sub(" ", consulta).strip()
    sem_ano = re.sub(r"\s{2,}", " ", sem_ano)
    if not sem_ano or sem_ano == consulta:
        return [consulta]
    return [consulta, sem_ano]


def _config_sanitizado(config: dict) -> dict:
    """Cópia rasa do config com os blocos que este módulo lê protegidos contra
    tipo errado -- mesmo padrão do `_vd_max_workers_from_config` em run.py
    (a mesma leva do manifesto): um knob malformado vindo do render profile do
    Supabase (content-scoped, ex. `real_min_lado_maior`) ou de
    `RENDER_MACHINE_JSON` (machine-scoped, ex. `real_upscale_acima_de`) tem
    que cair no default, nunca abortar o vídeo -- é a UMA promessa deste
    módulo. `merge_render_overrides` escreve o que chegar sem validar, então
    `real_images`/`visual_director` podem chegar aqui como `None`, `""`,
    `True` ou qualquer outra coisa que não seja dict."""
    out = dict(config) if isinstance(config, dict) else {}
    for chave in ("real_images", "visual_director"):
        if not isinstance(out.get(chave), dict):
            out[chave] = {}
    return out


def _int_cfg(cfg: dict, chave: str, default: int) -> int:
    raw = cfg.get(chave)
    if raw is None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _float_cfg(cfg: dict, chave: str, default: float) -> float:
    raw = cfg.get(chave)
    if raw is None:
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def _str_cfg(cfg: dict, chave: str, default: str) -> str:
    raw = cfg.get(chave)
    if not isinstance(raw, str) or not raw.strip():
        return default
    return raw


def _fontes_padrao() -> dict:
    from .sources import getty, wikimedia, yandex
    return {"wikimedia": wikimedia.search, "getty": getty.search,
            "yandex": yandex.search}


# Espera entre tentativas de download. Curta de proposito: isto roda DENTRO da
# resolucao de um beat, com outros beats esperando no pool -- nao e lugar de
# backoff de minutos.
#
# ERA (1, 3) e nao bastava: sondagem de 2026-08-17 ("Athina Onassis", 8
# candidatas por fonte) deu Getty 8/8, Yandex 8/8 e Wikimedia 5/8 -- as 3
# falhas eram 429 que SOBREVIVERAM as duas retentativas, porque o run baixa
# candidatas em 8 threads e 1s/3s nao dao tempo do rate-limit do
# upload.wikimedia.org abrir. Dos 58 "download falhou" do run 67zp0y, esse e o
# mecanismo. Escada maior + Retry-After honrado (teto abaixo) seguram a foto
# boa sem travar o pool por minutos.
_ESPERAS_DOWNLOAD = (2.0, 5.0, 10.0)
_RETRY_AFTER_TETO_S = 15.0

# Disjuntor de FONTE, por execucao (incidente 21/08).
#
# MEDIDO ao vivo: o upload.wikimedia.org passou a devolver 429 pra este IP em
# 5 de 6 candidatas, e cada uma custa ~45s (escada 2/5/10 + Retry-After) antes
# de desistir. Com o Wikimedia PRIMEIRO na cascata de lugar/evento, o run
# gastou 3h pra resolver 7 fotos -- o video nao falha, mas nao anda.
#
# O retry por download continua (429 esparso e transitorio e a foto boa
# sobrevive); o que o disjuntor mata e a fonte que esta recusando TUDO agora.
# Escopo de UMA execucao de proposito: o rate-limit abre sozinho, e o proximo
# video volta a consultar a fonte normalmente.
DISJUNTOR_LIMITE_PADRAO = 3


class DisjuntorDeFonte:
    """Conta falhas CONSECUTIVAS de download por fonte; abre no limite.

    Um unico sucesso zera a contagem: fonte saudavel com um 429 esparso nunca
    e desligada. `aberto()` e consultado antes de gastar a proxima candidata.
    """

    def __init__(self, limite: int = DISJUNTOR_LIMITE_PADRAO):
        self._limite = max(1, int(limite))
        self._seguidas: dict[str, int] = {}

    def falhou(self, fonte: str) -> None:
        self._seguidas[fonte] = self._seguidas.get(fonte, 0) + 1

    def ok(self, fonte: str) -> None:
        self._seguidas[fonte] = 0

    def aberto(self, fonte: str) -> bool:
        return self._seguidas.get(fonte, 0) >= self._limite


def _retry_after_s(headers) -> float:
    """Segundos do header Retry-After (so a forma numerica), com teto.

    O Wikimedia manda o header no 429; ignora-lo e dormir a escada fixa erra
    pros dois lados (curto = 429 de novo; longo = pool parado a toa)."""
    try:
        bruto = (headers or {}).get("Retry-After")
    except AttributeError:
        return 0.0
    try:
        segundos = float(str(bruto).strip())
    except (TypeError, ValueError):
        return 0.0
    if segundos <= 0:
        return 0.0
    return min(segundos, _RETRY_AFTER_TETO_S)


def _baixar_rede(url: str, destino: str) -> str:
    """Baixa a imagem, retentando o que e passageiro.

    Sem isto, um 429 do Wikimedia descarta uma foto BOA e o beat cai pro Getty
    (licenciado, 612px) ou degrada pro Flow -- o congestionamento de um segundo
    virava decisao permanente, e enviesada contra justamente a fonte gratuita e
    de alta resolucao.

    Nao e teorico: em 2026-08-13, medindo a oferta de arquivo pra um documentario
    sobre os Onassis, o unico download que falhou nas 7 fotos foi exatamente um
        429 Too many requests
    do upload.wikimedia.org, numa foto que passou por toda a conferencia.

    Retenta 429 e 5xx (o servidor diz "agora nao") e erro de rede, dormindo o
    Retry-After quando o servidor o manda (numerico, com teto). 4xx que nao
    seja 429 e permanente -- URL errada nao melhora com espera.
    """
    import requests
    ultimo = None
    for tentativa in range(len(_ESPERAS_DOWNLOAD) + 1):
        espera_do_servidor = 0.0
        try:
            r = requests.get(url, timeout=60, headers={"User-Agent": "SyntaxDocBot/0.1"})
            if r.status_code == 429 or r.status_code >= 500:
                r.raise_for_status()
            r.raise_for_status()
            Path(destino).write_bytes(r.content)
            return destino
        except requests.HTTPError as e:
            code = getattr(e.response, "status_code", None)
            if code is not None and code != 429 and code < 500:
                raise                      # permanente: nao adianta insistir
            ultimo = e
            espera_do_servidor = _retry_after_s(
                getattr(e.response, "headers", None)
            )
        except requests.RequestException as e:
            ultimo = e                     # timeout / conexao caida
        if tentativa < len(_ESPERAS_DOWNLOAD):
            time.sleep(espera_do_servidor or _ESPERAS_DOWNLOAD[tentativa])
    raise ultimo


def _beats_reais(spec) -> list:
    return [
        b for b in spec.beats
        if b.kind == "real"
        and getattr(b, "clip_ref", None) is None
        and not (b.image_file and Path(b.image_file).exists())
    ]


_VER_IMAGEM_NAO_INJETADO = object()


def resolve_real(spec, config: dict, run_dir, *, fontes=None, banco=None,
                 baixar=None, preparar=None,
                 ver_imagem=_VER_IMAGEM_NAO_INJETADO,
                 selecionar_imagem=None, vision_session=None) -> dict:
    """Resolve os beats kind='real'. Devolve estatísticas; nunca levanta.

    Em producao, a visao recebe um painel de ate 12 candidatas em uma chamada.
    `ver_imagem` preserva o adaptador sequencial para testes e canais legados;
    passar inclusive `None` explicitamente mantem esse caminho antigo.
    """
    # Sanitiza ANTES de ler qualquer knob -- ver _config_sanitizado. Sem isto,
    # `montar_verificador(config)` (vision.py, chamado logo abaixo) e depois
    # config.get(...)/int(...)/_real_kinds_permitidos(config) levantam em 4
    # formas diferentes (achado da revisao final: TypeError, ValueError,
    # AttributeError, TypeError) e o video aborta no proprio bloco que existe
    # pra garantir que nada aborta o video.
    config = _config_sanitizado(config)
    fontes = _fontes_padrao() if fontes is None else fontes
    baixar = baixar or _baixar_rede
    if preparar is None:
        from .framing import preparar as preparar
    cfg = config["real_images"]
    ver_imagem_injetado = ver_imagem is not _VER_IMAGEM_NAO_INJETADO
    if not ver_imagem_injetado:
        ver_imagem = None
    if (
        selecionar_imagem is None
        and not ver_imagem_injetado
        and cfg.get("vision_enabled", False)
    ):
        from .vision import montar_seletor

        selecionar_imagem = montar_seletor(
            config, session=vision_session
        )
    min_lado_maior = _int_cfg(cfg, "min_lado_maior", MIN_LADO_MAIOR_PADRAO)
    # upscale_acima_de/upscale_modelo/realesrgan_dir: sem repassar isto pro
    # preparar(), os parametros existem na assinatura mas nunca chegam com
    # valor nenhum -- e a ampliacao por IA vira no-op permanente, mesmo com o
    # executavel instalado e o painel "ligado". Achado na revisao da Tarefa 6,
    # corrigido aqui; upscale_acima_de/upscale_modelo entraram na mudanca de
    # contrato de 2026-08-13 (sem recorte, sem modelo travado).
    upscale_acima_de = _float_cfg(cfg, "upscale_acima_de", UPSCALE_ACIMA_DE_PADRAO)
    upscale_modelo = _str_cfg(cfg, "upscale_modelo", UPSCALE_MODELO_PADRAO)
    realesrgan_dir = cfg.get("realesrgan_dir") or None
    # Le do MESMO lugar que o visual director ofereceu ao modelo. Calculado uma
    # vez so; recusa cedo tanto no pre-passo do banco quanto no _tentar, mais
    # abaixo -- as duas portas por onde um beat poderia chegar numa fonte.
    permitidos = set(_real_kinds_permitidos(config))

    alvo = Path(run_dir) / "real_images"
    alvo.mkdir(parents=True, exist_ok=True)

    beats = _beats_reais(spec)
    stats = {"tentados": len(beats), "resolvidos": 0, "do_banco": 0,
             "descartados": 0, "degradados": 0, "por_fonte": {},
             "requisicoes_identidade": 0, "candidatas_analisadas": 0,
             # POR QUE cada candidata caiu. Sem esta quebra, "descartado" mistura
             # "o acervo nao tem" com "a nossa chamada falhou" -- e os dois pedem
             # acoes opostas. Ver o comentario no incremento de visao_falhou.
             "motivos": {"epoca": 0, "legenda": 0, "download": 0,
                         "visao_recusou": 0, "visao_falhou": 0}}
    if not beats:
        return stats

    video_id = str(getattr(spec, "title", "") or "video")
    urls_vistas: set[str] = set()
    disjuntor = DisjuntorDeFonte()
    chaves_vistas: set[str] = set()
    # Paginas de origem ja usadas POR CHAVE: mesma consulta pode render fotos
    # DIFERENTES para beats diferentes (2026-08-17), mas a mesma pagina de
    # origem e o mesmo asset -- inclusive quando o primeiro veio do BANCO e a
    # busca reencontraria o original online.
    paginas_por_chave: dict[str, set] = {}

    def _tentar(beat) -> dict:
        """Roda numa thread. NÃO toca em `stats` — devolve o que aconteceu e a
        thread principal agrega (mesmo padrão do resolve_broll)."""
        consulta = (getattr(beat, "real_query", "") or "").strip()
        # SEM fallback "pessoa": um real_kind vazio (nao deveria acontecer --
        # _items_to_beats e Beat.from_dict ja rebaixam beat sem tipo pra still
        # antes de chegar aqui) tem que ser recusado pelo portao igual
        # qualquer tipo desconhecido. "" nunca esta em `permitidos`, entao a
        # checagem abaixo ja cobre isso sem precisar adivinhar um tipo -- cair
        # pra "pessoa" transformaria silenciosamente "sem tipo" no tipo mais
        # perigoso (achado da revisao).
        # .lower() igual ao pre-passo do banco, algumas linhas abaixo -- sem
        # isto os dois lados computam chave/gate DIFERENTES pro MESMO beat se
        # ele chegar com real_kind em caixa mista (achado da revisao final;
        # Beat.from_dict ja normaliza na porta de entrada, o que torna isto
        # inalcancavel hoje -- mas e a direcao de envenenamento de cache, e
        # bastava uma palavra pra fechar a simetria).
        tipo = (getattr(beat, "real_kind", "") or "").strip().lower()
        if not consulta:
            return {"beat": beat, "ok": False, "descartes": 0}
        if tipo not in permitidos:
            # Canal nao autorizou este tipo: nem tenta a cascata externa. Um
            # documentario com personagem inventado ("Regina Ferraz") nao pode
            # publicar o rosto de uma pessoa real e privada so porque o nome bateu
            # -- a conferencia de legenda nao protege aqui, ela confirmaria a foto
            # errada.
            return {"beat": beat, "ok": False, "descartes": 0}

        destino = alvo / f"beat_{beat.order:03d}.jpg"
        chave = chave_real(consulta, tipo)

        descartes = 0
        motivos = {"epoca": 0, "legenda": 0, "download": 0,
                   "visao_recusou": 0, "visao_falhou": 0}

        if selecionar_imagem is not None:
            # PESSOA/LUGAR/EVENTO nomeados ganham um segundo painel, buscado
            # pela consulta GENERICA (_fallback_de_busca): a busca especifica
            # demais ("Athina Onassis child 1988", "Skorpios island aerial
            # 1970s") era a causa nº 1 das cenas caindo pra IA no run 67zp0y.
            # O julgamento de TODO painel usa a consulta ORIGINAL -- muda o
            # que chega, nunca o que e aceito. Cada painel respeita a
            # geometria medida (<= 12); o orcamento TOTAL do beat com
            # fallback e MAX_VISAO_COM_FALLBACK. Objeto fica fora: cena de
            # objeto generico sai melhor gerada, por design.
            orcamento_total = (
                MAX_VISAO_COM_FALLBACK if tipo in _TIPOS_COM_FALLBACK
                else MAX_VISAO_POR_BEAT
            )
            consultas_de_busca = [consulta]
            generica = _fallback_de_busca(consulta, tipo)
            if generica:
                consultas_de_busca.append(generica)

            urls_no_painel: set[str] = set()
            julgadas = 0
            requisicoes_identidade = 0

            for consulta_busca in consultas_de_busca:
                teto_painel = min(MAX_VISAO_POR_BEAT, orcamento_total - julgadas)
                if teto_painel <= 0:
                    break
                painel_hits: list[ImageHit] = []
                painel_paths: list[str] = []
                with tempfile.TemporaryDirectory(
                    prefix=f"painel_{beat.order:03d}_", dir=alvo
                ) as pasta_temporaria:
                    for nome in _ordem_fontes(cfg, tipo):
                        if len(painel_paths) >= teto_painel:
                            break
                        search = fontes.get(nome)
                        if search is None:
                            continue
                        # Fonte recusando TUDO nesta execucao (ver
                        # DisjuntorDeFonte): pula em vez de pagar ~45s por
                        # candidata na escada de retry.
                        if disjuntor.aberto(nome):
                            continue
                        hits: list = []
                        for variante in variantes_de_busca(consulta_busca):
                            try:
                                achadas = search(
                                    variante,
                                    n=CANDIDATAS_POR_FONTE,
                                    kind=tipo,
                                    timeout_s=20.0,
                                )
                            except Exception:
                                continue
                            if not isinstance(achadas, list):
                                continue
                            hits = achadas
                            if hits:
                                break
                        hits = [h for h in hits if isinstance(h, ImageHit)]
                        candidatas = verify.filtra_baratas(
                            hits,
                            min_lado_maior=min_lado_maior,
                            urls_vistas=urls_vistas,
                        )
                        candidatas = sorted(
                            candidatas,
                            key=lambda h: (
                                not verify.casa_legenda(consulta, h.caption),
                                verify.epoca_bate(consulta, h.caption) is False,
                            ),
                        )
                        for hit in candidatas:
                            if len(painel_paths) >= teto_painel:
                                break
                            if hit.url in urls_no_painel:
                                continue
                            urls_no_painel.add(hit.url)
                            if verify.epoca_bate(consulta, hit.caption) is False:
                                descartes += 1
                                motivos["epoca"] += 1
                                continue
                            temporario = (
                                Path(pasta_temporaria)
                                / f"candidata_{len(painel_paths) + 1:02d}.jpg"
                            )
                            try:
                                baixado = baixar(hit.url, str(temporario))
                                arquivo_baixado = Path(baixado or temporario)
                                if not arquivo_baixado.exists():
                                    raise OSError("download nao materializou arquivo")
                                disjuntor.ok(nome)
                            except Exception:
                                disjuntor.falhou(nome)
                                descartes += 1
                                motivos["download"] += 1
                                if disjuntor.aberto(nome):
                                    break
                                continue
                            painel_hits.append(hit)
                            painel_paths.append(str(arquivo_baixado))

                    if not painel_paths:
                        continue  # proximo painel (generica), se houver

                    requisicoes_identidade += 1
                    julgadas += len(painel_paths)
                    try:
                        decisao = selecionar_imagem(
                            painel_paths, consulta, tipo
                        )
                        estado = getattr(decisao, "estado", "incerta")
                        indice = getattr(decisao, "indice", None)
                    except Exception:
                        estado, indice = "incerta", None

                    escolha_valida = (
                        estado == "escolhida"
                        and isinstance(indice, int)
                        and not isinstance(indice, bool)
                        and 0 <= indice < len(painel_paths)
                    )
                    if escolha_valida:
                        hit = painel_hits[indice]
                        try:
                            shutil.copy2(painel_paths[indice], destino)
                        except Exception:
                            descartes += 1
                            motivos["download"] += 1
                            return {
                                "beat": beat,
                                "ok": False,
                                "descartes": descartes,
                                "motivos": motivos,
                                "requisicoes_identidade": requisicoes_identidade,
                                "candidatas_analisadas": julgadas,
                            }
                        nao_escolhidas = len(painel_paths) - 1
                        descartes += nao_escolhidas
                        motivos["visao_recusou"] += nao_escolhidas
                        try:
                            final = preparar(
                                str(destino),
                                aspecto=spec.format,
                                upscale_acima_de=upscale_acima_de,
                                upscale_modelo=upscale_modelo,
                                realesrgan_dir=realesrgan_dir,
                            )
                        except Exception:
                            final = str(destino)
                        return {
                            "beat": beat,
                            "ok": True,
                            "banco": False,
                            "chave": chave,
                            "arquivo": final,
                            "fonte": hit.source,
                            "url": hit.url,
                            "url_origem": hit.page_url,
                            "licenca": hit.license,
                            "descartes": descartes,
                            "motivos": motivos,
                            "requisicoes_identidade": requisicoes_identidade,
                            "candidatas_analisadas": julgadas,
                        }

                    descartes += len(painel_paths)
                    if estado == "nenhuma":
                        motivos["visao_recusou"] += len(painel_paths)
                    else:
                        motivos["visao_falhou"] += 1
                    # sem escolha neste painel: tenta o proximo (generica)

            return {
                "beat": beat,
                "ok": False,
                "descartes": descartes,
                "motivos": motivos,
                "requisicoes_identidade": requisicoes_identidade,
                "candidatas_analisadas": julgadas,
            }

        # Orcamento de visao do BEAT, gasto ao longo de TODAS as fontes. Antes o
        # teto era por fonte, entao um beat podia gastar 3x o pretendido -- e,
        # pior, olhava so o topo de cada fonte em vez de ir fundo na melhor.
        restam_visao = [MAX_VISAO_POR_BEAT]
        for nome in _ordem_fontes(cfg, tipo):
            search = fontes.get(nome)
            if search is None:
                continue
            # A consulta como escrita, e depois sem o ano -- ver
            # `variantes_de_busca`: o ano zera o Wikimedia (medido). A 2a
            # variante so e cobrada quando a 1a nao rendeu nada, entao a fonte
            # que ja acha continua custando UMA requisicao.
            hits: list = []
            for variante in variantes_de_busca(consulta):
                try:
                    achadas = search(variante, n=CANDIDATAS_POR_FONTE, kind=tipo, timeout_s=20.0)
                except Exception:
                    continue  # fonte fora do ar nesta variante: tenta a próxima
                if not isinstance(achadas, list):
                    continue  # fonte devolveu lixo em vez de levantar: mesma saída
                hits = achadas
                if hits:
                    break
            if not hits:
                continue  # nenhuma variante rendeu: próxima fonte da cascata
            # Recipiente certo com elementos errados e a MESMA familia de falha, um
            # nivel abaixo: uma lista de dicts (ou de objetos parecidos, tipo um
            # SimpleNamespace so com url+caption) explodiria dentro do filtra_baratas
            # ou no "fonte": hit.source do retorno. isinstance contra o contrato
            # declarado do modulo (ImageHit) em vez de hasattr campo a campo: nao
            # precisa de manutencao toda vez que mais um atributo passa a ser lido.
            hits = [h for h in hits if isinstance(h, ImageHit)]
            candidatas = verify.filtra_baratas(hits, min_lado_maior=min_lado_maior,
                                               urls_vistas=urls_vistas)
            # A LEGENDA VIRA ORDEM, NÃO VETO -- quando há visão pra decidir.
            #
            # Medido em 2026-08-13 num roteiro real: das 540 candidatas que as
            # fontes entregaram, a conferência por legenda descartou 483 (89%) e
            # ainda assim aprovou a casa de uma pessoa como se fosse a pessoa. Um
            # filtro que joga fora 89% E erra o que aprova não pode ser o juiz.
            # O motivo é estrutural: a legenda diz se a foto está ASSOCIADA ao
            # assunto, não se ela MOSTRA o assunto -- e "a casa de infância de
            # Jacqueline Kennedy" é uma legenda verdadeira sobre um gramado.
            #
            # Com visão ligada, quem decide é quem OLHA; a legenda só põe as mais
            # prováveis na frente, pra visão gastar as primeiras chamadas nas
            # melhores. Sem visão, ela continua sendo veto (nada mais existe).
            if ver_imagem is not None:
                if restam_visao[0] <= 0:
                    break        # orcamento do beat acabou; degrada
                candidatas = sorted(
                    candidatas,
                    key=lambda h: (not verify.casa_legenda(consulta, h.caption),
                                   verify.epoca_bate(consulta, h.caption) is False))
                candidatas = candidatas[:restam_visao[0]]
            for hit in candidatas:
                # ÉPOCA: só reprova quando a legenda DECLARA um ano e ele briga
                # com o da consulta. `None` (a legenda não data a foto) segue o
                # fluxo normal -- ver epoca_bate. Roda antes da conferência de
                # texto porque é mais barato e porque uma foto da era errada não
                # é salva por casar as palavras: era exatamente assim que
                # "Ljubljana airport 1991" trazia o aeroporto de hoje.
                if verify.epoca_bate(consulta, hit.caption) is False:
                    descartes += 1
                    motivos["epoca"] += 1
                    continue
                # Com visão, a legenda não aprova nada sozinha: TODA candidata é
                # olhada, inclusive a que casou o texto. Era justamente entre as
                # que casavam que estavam a casa da Jackie e o caixão.
                aceita = (verify.casa_legenda(consulta, hit.caption)
                          if ver_imagem is None else False)
                if not aceita:
                    if ver_imagem is None:
                        descartes += 1
                        motivos["legenda"] += 1
                        continue
                    try:
                        baixado = baixar(hit.url, str(destino))
                    except Exception:
                        descartes += 1
                        motivos["download"] += 1
                        continue
                    restam_visao[0] -= 1
                    try:
                        aprovou = ver_imagem(baixado, consulta, tipo)
                    except Exception:
                        # O degrau 3 fora do ar é "não sei", e não sei DESCARTA.
                        # Deixar a exceção subir aqui abortaria o vídeo — exatamente
                        # o que este módulo inteiro existe para não fazer.
                        aprovou = None
                    if aprovou is not True:
                        descartes += 1
                        # A DISTINCAO QUE FALTAVA. `False` = a visao OLHOU e disse
                        # que nao e o assunto -- informacao sobre o ACERVO.
                        # `None` = ela nao conseguiu responder (sessao vencida,
                        # rede, cota) -- informacao sobre NOS. Os dois viravam
                        # "descartado" e ficavam indistinguiveis; foi assim que eu
                        # li um "0 de 36" como "o acervo nao presta" duas vezes,
                        # quando era a minha sessao morrendo.
                        motivos["visao_recusou" if aprovou is False else "visao_falhou"] += 1
                        continue
                else:
                    try:
                        baixar(hit.url, str(destino))
                    except Exception:
                        descartes += 1
                        motivos["download"] += 1
                        continue
                try:
                    final = preparar(str(destino), aspecto=spec.format,
                                     upscale_acima_de=upscale_acima_de,
                                     upscale_modelo=upscale_modelo,
                                     realesrgan_dir=realesrgan_dir)
                except Exception:
                    final = str(destino)  # sem upscale é pior, mas não é motivo pra perder a foto
                return {"beat": beat, "ok": True, "banco": False, "chave": chave,
                        "arquivo": final, "fonte": hit.source, "url": hit.url,
                        "url_origem": hit.page_url, "licenca": hit.license,
                        "descartes": descartes, "motivos": motivos}
        return {"beat": beat, "ok": False, "descartes": descartes, "motivos": motivos}

    # ── PRÉ-PASSO DO BANCO, na thread principal e de propósito ────────────────
    # A conexão sqlite do AssetBank nasce com check_same_thread=True (default da
    # lib), então lookup() chamado de dentro do pool levanta ProgrammingError
    # SEMPRE — e o except que protege o banco engoliria isso em silêncio, deixando
    # o banco inerte para sempre e do_banco travado em 0. É também o formato que o
    # asset_bank.apply_bank_reuse já usa neste repositório.
    pendentes: list = []
    for beat in beats:
        consulta = (getattr(beat, "real_query", "") or "").strip()
        # SEM fallback "pessoa" aqui tambem -- mesmo motivo do _tentar, abaixo.
        tipo = (getattr(beat, "real_kind", "") or "").strip().lower()
        if tipo not in permitidos:
            # Nem CONSULTA o banco. Ele e compartilhado entre canais (chave sem
            # canal, de proposito -- ver bank.py) -- um "pessoa" que outro canal
            # ja resolveu e guardou estaria disponivel aqui mesmo com este canal
            # proibindo o tipo. Cai em pendentes e o _tentar (mesmo gate, abaixo)
            # degrada sem tocar em fonte nenhuma.
            pendentes.append(beat)
            continue
        if not consulta or banco is None:
            pendentes.append(beat)
            continue
        chave = chave_real(consulta, tipo)
        if chave in chaves_vistas:
            pendentes.append(beat)
            continue
        try:
            achado = banco.lookup(chave, video_id=video_id,
                                  used_this_video=chaves_vistas,
                                  bank_used=stats["do_banco"], total_planned=len(beats))
        except Exception:
            achado = None  # banco quebrado nunca impede a busca
        if not achado:
            pendentes.append(beat)
            continue
        destino = alvo / f"beat_{beat.order:03d}{Path(achado).suffix or '.jpg'}"
        try:
            shutil.copy2(achado, destino)
        except Exception:
            pendentes.append(beat)
            continue
        beat.image_file = str(destino)
        beat.clip_file = str(destino)
        beat.real_fonte = "banco"
        # procedencia: le o sidecar gravado por registrar_real() (bank.py) ao
        # lado do arquivo ARMAZENADO (achado, nao destino -- destino e a copia
        # local desta execucao). Sidecar ausente/ilegivel (asset registrado
        # antes desta correcao, ou corrompido) degrada para campos vazios sem
        # levantar -- e o mesmo comportamento de hoje, so que agora e a
        # EXCECAO, nao a regra.
        try:
            beat.real_url_origem, beat.real_licenca = procedencia(achado)
        except Exception:
            beat.real_url_origem, beat.real_licenca = "", ""
        if beat.real_url_origem:
            paginas_por_chave.setdefault(chave, set()).add(beat.real_url_origem)
        chaves_vistas.add(chave)
        stats["resolvidos"] += 1
        stats["do_banco"] += 1
        stats["por_fonte"]["banco"] = stats["por_fonte"].get("banco", 0) + 1
        try:
            banco.record_use(chave, video_id)
        except Exception:
            pass

    if not pendentes:
        return stats

    with ThreadPoolExecutor(max_workers=min(8, len(pendentes))) as pool:
        resultados = list(pool.map(_tentar, pendentes))

    falhas: list[dict] = []
    for r in resultados:
        beat = r["beat"]
        stats["descartados"] += r.get("descartes", 0)
        stats["requisicoes_identidade"] += r.get(
            "requisicoes_identidade", 0
        )
        stats["candidatas_analisadas"] += r.get(
            "candidatas_analisadas", 0
        )
        for _m, _n in (r.get("motivos") or {}).items():
            if _m in stats["motivos"]:
                stats["motivos"][_m] += _n
        # never_same_video e sobre MATERIAL, nao sobre consulta (2026-08-17):
        # dois beats com a MESMA query podem sair reais com fotos DIFERENTES.
        # O que continua proibido e o mesmo arquivo (url) ou o mesmo asset de
        # origem (pagina ja usada por esta chave -- cobre o caso banco+busca
        # reencontrando o original online). Antes a chave repetida degradava
        # o beat mesmo com a visao tendo aprovado uma foto NOVA -- era o caso
        # "Athina Onassis portrait" do run 67zp0y, um real e um IA.
        repetiu_material = r["ok"] and (
            r.get("url") in urls_vistas
            or (
                bool(r.get("url_origem"))
                and r["url_origem"] in paginas_por_chave.get(r["chave"], set())
            )
        )
        if not r["ok"] or repetiu_material:
            falhas.append(r)
            continue
        chave_ja_usada = r["chave"] in chaves_vistas
        beat.image_file = r["arquivo"]
        beat.clip_file = r["arquivo"]   # still: o editor aplica Ken Burns
        beat.real_fonte = r["fonte"]
        beat.real_url_origem = r["url_origem"]
        beat.real_licenca = r["licenca"]
        chaves_vistas.add(r["chave"])
        if r.get("url"):
            urls_vistas.add(r["url"])
        if r.get("url_origem"):
            paginas_por_chave.setdefault(r["chave"], set()).add(r["url_origem"])
        stats["resolvidos"] += 1
        stats["por_fonte"][r["fonte"]] = stats["por_fonte"].get(r["fonte"], 0) + 1
        if r.get("banco"):
            stats["do_banco"] += 1
        elif banco is not None and not chave_ja_usada:
            # 1 chave = 1 asset no banco: a SEGUNDA foto da mesma consulta vale
            # pro video, mas nao re-registra (o lookup devolve um asset por
            # chave; sobrescrever trocaria a procedencia do que ja esta la).
            try:
                # registrar_real (bank.py) grava o sidecar de procedencia ao
                # lado do arquivo armazenado -- sem isto, o PROXIMO video que
                # acertar este mesmo asset no banco teria url_origem/licenca
                # vazias mesmo tendo vindo de uma fonte com procedencia
                # conhecida (achado da revisao final, item 1).
                registrar_real(banco, key=r["chave"], src_path=r["arquivo"],
                               prompt=beat.real_query, url_origem=r["url_origem"],
                               licenca=r["licenca"])
                banco.record_use(r["chave"], video_id)
            except Exception:
                pass

    # ── REUSO ESPACADO: ultima cartada antes da IA (2026-08-17) ─────────────
    # Foto ja aprovada NESTE video cobre outra cena da MESMA entidade quando a
    # busca+visao nao acharam candidata propria -- desde que longe o bastante
    # (REUSO_DISTANCIA_MIN beats) pra nao ler como repeticao, com no maximo
    # REUSO_MAX_POR_FOTO reusos por foto, e NUNCA atravessando marcador de
    # epoca/idade: a visao nao julga o reuso, entao o texto e a unica guarda
    # contra "crianca na cena adulta". Vale pra pessoa/lugar/evento (entidade
    # com regra POR TIPO -- ver _entidade_da_consulta; evento so reusa a MESMA
    # consulta). O never_same_video do BANCO nao muda.
    fotos_reusaveis: list[dict] = []
    if falhas:
        for b in beats:
            tipo_b = (getattr(b, "real_kind", "") or "").strip().lower()
            if tipo_b not in _TIPOS_COM_REUSO:
                continue
            if not getattr(b, "image_file", None) or getattr(b, "real_degradado", False):
                continue
            if not Path(b.image_file).exists():
                continue
            consulta_b = (getattr(b, "real_query", "") or "").strip()
            if not consulta_b:
                continue
            fotos_reusaveis.append({
                "arquivo": b.image_file,
                "consulta": consulta_b,
                "tipo": tipo_b,
                "entidade": _entidade_da_consulta(consulta_b, tipo_b),
                "usos": [b.order],
                "reusos": 0,
                "url_origem": getattr(b, "real_url_origem", "") or "",
                "licenca": getattr(b, "real_licenca", "") or "",
            })
    for r in falhas:
        beat = r["beat"]
        consulta_beat = (getattr(beat, "real_query", "") or "").strip()
        tipo_beat = (getattr(beat, "real_kind", "") or "").strip().lower()
        reusada = None
        destino_reuso = None
        if (tipo_beat in _TIPOS_COM_REUSO and tipo_beat in permitidos
                and consulta_beat and not tem_marcador_de_epoca(consulta_beat)):
            entidade = _entidade_da_consulta(consulta_beat, tipo_beat)
            for foto in fotos_reusaveis:
                if foto["tipo"] != tipo_beat or foto["entidade"] != entidade:
                    continue
                if tem_marcador_de_epoca(foto["consulta"]):
                    continue
                if foto["reusos"] >= REUSO_MAX_POR_FOTO:
                    continue
                if any(abs(beat.order - uso) < REUSO_DISTANCIA_MIN
                       for uso in foto["usos"]):
                    continue
                reusada = foto
                break
        if reusada is not None:
            sufixo = Path(reusada["arquivo"]).suffix or ".jpg"
            destino_reuso = alvo / f"beat_{beat.order:03d}{sufixo}"
            try:
                shutil.copy2(reusada["arquivo"], destino_reuso)
            except Exception:
                reusada = None
        if reusada is None:
            beat.kind = "still"
            # real_degradado sobrevive a esta mutacao: sem ele, este beat fica
            # indistinguivel de um "still" nativo, e o audit nao teria como
            # contar "tentei e falhei" sem ler estado de fora do spec.
            beat.real_degradado = True
            stats["degradados"] += 1
            continue
        beat.image_file = str(destino_reuso)
        beat.clip_file = str(destino_reuso)
        beat.real_fonte = "reuso"
        beat.real_url_origem = reusada["url_origem"]
        beat.real_licenca = reusada["licenca"]
        reusada["usos"].append(beat.order)
        reusada["reusos"] += 1
        stats["resolvidos"] += 1
        stats["por_fonte"]["reuso"] = stats["por_fonte"].get("reuso", 0) + 1
    return stats
