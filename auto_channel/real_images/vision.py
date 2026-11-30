"""Degrau 3: um modelo OLHA a imagem e responde se ela mostra o que foi pedido.

SO E CHAMADO quando os degraus baratos nao decidiram — legenda ausente (Yandex,
sempre) ou legenda que nao casou. Nunca roda em toda imagem.

TRES ESTADOS, e o terceiro e o importante:
  True  -> aceita
  False -> rejeita
  None  -> NAO SEI (provider fora do ar, resposta confusa, arquivo ilegivel)

E "nao sei" DESCARTA a candidata. O custo de descartar e uma imagem gerada pelo
Flow, que e o comportamento de hoje; o de aceitar errado e o rosto de outra
pessoa num documentario, publicado sozinho.

DESLIGADO POR PADRAO. Ligar com real_images.vision_enabled = true no canal.
"""
from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .vision_transport import VisionSession, criar_sessao_visao

MODELO_PADRAO = "gemini-3.5-flash-lite"

# A pergunta é METADE do resultado. Medido em 2026-08-13 nas fotos que enganaram
# a conferência por legenda: com "a imagem MOSTRA X?" mais a exclusão explícita
# do lugar-associado, a visão derrubou a casa de infância da Jacqueline Kennedy
# (o erro que nenhuma regra de texto pega). Com a pergunta ingênua "isto é Buenos
# Aires em 1988?", ela APROVOU uma mesa de congresso — e estava certa: a foto
# mostra Buenos Aires em 1988. Pergunta ruim, não modelo ruim.
#
# Por isso a pergunta muda com o TIPO do assunto: o que desqualifica uma foto de
# pessoa (mostrar a casa dela) não é sequer aplicável a uma de lugar.
PERGUNTAS = {
    "pessoa": (
        "Olhe a imagem. Ela MOSTRA a pessoa {consulta}?\n"
        "NAO conta como sim: foto da casa, do túmulo, do lugar onde ela viveu, "
        "de um documento, de um objeto dela, ou de um evento que apenas a menciona. "
        "Tem que aparecer a PESSOA.\n"
        "Responda APENAS uma palavra: SIM, NAO ou INCERTO. "
        "Na menor dúvida sobre a identidade, responda INCERTO."
    ),
    "lugar": (
        "Olhe a imagem. Ela MOSTRA o lugar {consulta}, de forma reconhecível?\n"
        "NAO conta como sim: mapa, ilustração, diagrama, ou uma foto tirada nesse "
        "lugar mas que mostra outra coisa (uma reunião, um retrato).\n"
        "Responda APENAS uma palavra: SIM, NAO ou INCERTO."
    ),
    "evento": (
        "Olhe a imagem. Ela MOSTRA o acontecimento {consulta}?\n"
        "NAO conta como sim: mapa, ilustração, gráfico, ou foto de outro momento "
        "que apenas tenha relação com o assunto.\n"
        "Responda APENAS uma palavra: SIM, NAO ou INCERTO."
    ),
    "objeto": (
        "Olhe a imagem. Ela MOSTRA {consulta}?\n"
        "NAO conta como sim: desenho, ilustração ou esquema — tem que ser fotografia.\n"
        "Responda APENAS uma palavra: SIM, NAO ou INCERTO."
    ),
}
PERGUNTA = PERGUNTAS["pessoa"]  # compat: o nome antigo continua existindo

# Trava editorial, colada em TODA pergunta. Não é sobre acerto -- é sobre o que
# não pode ir ao ar sozinho. Medido: "Christina Onassis Buenos Aires" trouxe a
# foto dela NO CAIXÃO ABERTO, e estava CERTA (ela morreu lá, em 1988). O sistema
# acertou e o acerto é que era o problema; nenhum filtro de busca pega isso,
# porque tecnicamente não há nada errado.
TRAVA_EDITORIAL = (
    "\nANTES DE RESPONDER: se a imagem mostrar corpo, caixão aberto, velório com "
    "o morto à vista, ferimento, sangue, ou criança em situação de sofrimento, "
    "responda NAO independentemente do resto."
)

PERGUNTA_MARCA_DAGUA = (
    "Olhe a imagem inteira, inclusive os cantos. Existe uma marca d'agua VISIVEL "
    "sobre a fotografia? Conte como marca: nome ou logotipo de agencia de fotos, "
    "credito de fotografo, aviso de copyright ou texto semitransparente sobreposto. "
    "NAO conte texto que pertence naturalmente a cena (placa, jornal, roupa, faixa "
    "ou letreiro fotografado). Responda APENAS uma palavra: SIM, NAO ou INCERTO. "
    "Na menor duvida, responda INCERTO."
)

PERGUNTA_MARCA_DAGUA_CONFIRMACAO = (
    "Confira novamente sem inferir pela aparencia, pela qualidade ou pela origem "
    "da foto. So confirme se existem caracteres de uma marca d'agua SOBREPOSTOS "
    "aos pixels e voce consegue le-los literalmente. Texto pertencente a cena nao "
    "vale. Se nao houver ou nao for possivel ler ao menos 3 caracteres, responda "
    "APENAS NAO ou INCERTO. Se houver, responda exatamente no formato: "
    "SIM | TEXTO: caracteres exatos que estao visiveis | LOCAL: posicao na imagem"
)

PERGUNTA_EDICAO_MARCA_DAGUA = (
    "Compare as duas imagens do painel: ESQUERDA = ORIGINAL; DIREITA = EDITADA. "
    "A editada deve mostrar claramente a MESMA fotografia: mesmos personagens, "
    "rostos, roupas, poses, objetos e momento, sem cortar a cena que existia na "
    "original. A unica mudanca permitida dentro da fotografia e remover a marca "
    "d'agua. Ignore somente faixas pretas uniformes que existiam fora da foto na "
    "original: essas faixas pretas podem ter sido preenchidas com uma extensao "
    "visual da propria foto. Responda APENAS uma palavra: SIM, NAO ou INCERTO. "
    "Na menor duvida sobre troca de pessoa, cena ou recorte, responda INCERTO."
)


MODELO_OPENAI_PADRAO = "gpt-5.6-luna"
_OPENAI_URL = "https://api.openai.com/v1/chat/completions"
# Transitorios da OpenAI. 429 e teto de taxa; 5xx e do lado deles. Os dois passam
# com espera -- e descartar foto boa por engasgo de rede e o defeito que o
# `motivos` de 14/08 expos (29 de 69 descartes do Vexira eram "visao_falhou", nao
# "visao_recusou": nao era a visao reprovando, era ela nao respondendo).
_ESPERAS_OPENAI = (2.0, 5.0, 12.0)


def _perguntar_openai(b64: str, pergunta: str, *, modelo: str) -> str:
    """Pergunta a OpenAI (visao). O transporte mais barato E mais rapido dos dois.

    O terceiro transporte ("provider"/Vexira) foi REMOVIDO em 2026-08-17:
    Vexira nunca analisa imagem, por decisao do usuario.

    Modelo padrao: `gpt-5.6-luna`. US$ 0,20 por milhao de tokens de entrada e
    US$ 1,20 de saida depois do corte de 80% de 30/07/2026 -- ~US$ 0,05 por video de
    250 chamadas. Nao depende de chave de plano gratuito (o que derrubou o pool do
    Gemini: 10 das 47 suspensas em 14/08) nem de sessao do Syntax.

    `gpt-5-mini` ficou de fora: exige organizacao VERIFICADA (HTTP 404).

    NAO trocar pela familia 4.1 sem medir: ela acerta muito menos NESTA pergunta
    (4/12 no mini, 2/12 no full, contra 8/12 do Luna) -- ver o benchmark completo em
    `montar_verificador`. Latencia de todos eles fica abaixo de 1,2s, contra 6,1s do
    Vexira e 18,8s do pool Gemini.

    Levanta em qualquer falha; quem chama transforma em None, que DESCARTA.
    """
    import json as _json
    import os
    import time
    import urllib.error
    import urllib.request

    chave = os.environ.get("OPENAI_API_KEY")
    if not chave:
        raise RuntimeError("OPENAI_API_KEY ausente")

    corpo = _json.dumps({
        "model": modelo,
        # Teto generoso: modelo com raciocinio gasta orcamento ANTES de escrever, e
        # com teto curto a resposta volta VAZIA -- que este modulo leria como "nao
        # sei" e descartaria foto boa, em silencio. Mesma armadilha ja anotada no
        # transporte do Gemini.
        "max_completion_tokens": 300,
        "messages": [{"role": "user", "content": [
            {"type": "image_url",
             "image_url": {"url": f"data:image/jpeg;base64,{b64}", "detail": "low"}},
            {"type": "text", "text": pergunta},
        ]}],
    }).encode()

    ultimo: Exception = RuntimeError("openai: sem tentativa")
    for tentativa in range(len(_ESPERAS_OPENAI) + 1):
        req = urllib.request.Request(
            _OPENAI_URL, data=corpo,
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {chave}"})
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                dados = _json.loads(r.read())
            return ((dados.get("choices") or [{}])[0]
                    .get("message", {}).get("content") or "")
        except urllib.error.HTTPError as exc:
            detalhe = exc.read()[:200].decode("utf-8", "replace")
            ultimo = RuntimeError(f"openai HTTP {exc.code}: {detalhe}")
            if exc.code not in (429, 500, 502, 503, 504):
                raise ultimo from exc
        except Exception as exc:  # noqa: BLE001 - rede
            ultimo = exc
        if tentativa < len(_ESPERAS_OPENAI):
            time.sleep(_ESPERAS_OPENAI[tentativa])
    raise ultimo


def _perguntar_gemini(b64: str, pergunta: str, *, sessao: dict, modelo: str) -> str:
    """Pergunta ao pool de Gemini do Syntax, pela edge function `gemini-proxy`.

    POR QUE O PROXY E NAO O GOOGLE DIRETO: as chaves ficam no Supabase e o proxy
    faz o rodizio (LRU), o controle de RPM/RPD e o cooldown. A fabrica nunca vê
    uma chave -- pede, e o proxy escolhe. Mesmo desenho que o Syntax usa.

    POR QUE NAO O VEXIRA, que era o transporte desta função: medido em
    2026-08-13, UMA leva do visual director levou de 15 a 30 minutos no Vexira,
    com retentativas. O degrau de visão faz centenas de chamadas por vídeo --
    nessa escala ele nunca terminaria. O Gemini Flash-Lite responde em segundos e
    o pool tem 47 chaves girando.

    Levanta em qualquer falha; quem chama transforma em None, que DESCARTA.
    """
    import json as _json
    import os
    import urllib.error
    import urllib.request

    base = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
    anon = os.environ.get("SUPABASE_ANON_KEY") or ""
    access = (sessao or {}).get("access_token") or ""
    if not (base and anon and access):
        raise RuntimeError("sessao do Syntax indisponivel para o gemini-proxy")

    corpo = {
        "action": "generate", "purpose": "generation",
        "model_override": modelo,
        "contents": [{"parts": [
            {"inline_data": {"mime_type": "image/jpeg", "data": b64}},
            {"text": pergunta},
        ]}],
        # Teto generoso de proposito: os modelos com "thinking" gastam orcamento
        # ANTES de escrever, e com teto curto a resposta volta VAZIA -- que este
        # modulo leria como "nao sei" e descartaria uma foto boa, em silencio.
        "generation_config": {"temperature": 0, "maxOutputTokens": 300},
    }

    def _post(jwt: str):
        req = urllib.request.Request(
            f"{base}/functions/v1/gemini-proxy", data=_json.dumps(corpo).encode(),
            headers={"Content-Type": "application/json", "apikey": anon,
                     "Authorization": f"Bearer {jwt}"})
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                return r.status, _json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                return e.code, _json.loads(e.read())
            except Exception:
                return e.code, {}

    status, resposta = _post(access)

    # 429 = ESTA chave esta no teto, nao "o pool acabou". O proxy aceita
    # `exclude_ids`, entao a saida certa e PULAR pra proxima chave, nao desistir
    # -- desistir aqui descarta uma foto boa por congestionamento de uma chave.
    #
    # Isto morde muito mais do que deveria porque a tabela MODEL_LIMITS do
    # gemini-proxy nao conhece o `gemini-3.5-flash-lite`: ele cai no default de
    # 2/min e 50/dia por chave. Medido em 2026-08-13: 4 chamadas seguidas
    # derrubaram 3. Acrescentar o modelo na tabela do proxy (do lado do Supabase)
    # resolve na fonte; isto aqui e a defesa do lado de ca, e vale de qualquer
    # forma porque chave em cooldown vai existir sempre.
    # CHAVE MORTA tambem, e essa era a que estava derrubando tudo: o Google
    # devolve 400 "API key not valid" pra chave revogada, e o gemini-proxy so
    # desativa em 401/403. Resultado: a chave morta ficava ativa E, como nunca
    # tinha sucesso, seu last_used_at nunca avancava -- o LRU a escolhia PRIMEIRO
    # sempre. Uma unica chave morta (a "API 31", morta desde marco) envenenava
    # 100% das chamadas, e foi o que me fez perseguir modelo, cota e latencia
    # antes de olhar QUAL chave respondia.
    def _chave_morta(st, resp):
        if st != 400:
            return False
        det = ((resp or {}).get("details") or {}).get("error") or {}
        return "api key not valid" in str(det.get("message", "")).lower()

    excluidas: list[str] = []
    while (status == 429 or _chave_morta(status, resposta)) and len(excluidas) < 6:
        kid = (resposta or {}).get("key_id")
        if not kid or kid in excluidas:
            break
        excluidas.append(kid)
        corpo["exclude_ids"] = excluidas
        status, resposta = _post(sessao.get("access_token") or access)

    if status != 200:
        raise RuntimeError(f"gemini-proxy HTTP {status}: {str(resposta)[:180]}")
    return resposta["candidates"][0]["content"]["parts"][0]["text"]


def _renovar(base: str, anon: str, refresh_token: str) -> str | None:
    import json as _json
    import urllib.error
    import urllib.request
    req = urllib.request.Request(
        f"{base}/auth/v1/token?grant_type=refresh_token",
        data=_json.dumps({"refresh_token": refresh_token}).encode(),
        headers={"Content-Type": "application/json", "apikey": anon})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return _json.loads(r.read()).get("access_token")
    except Exception:
        return None


LADO_MINIATURA = 512


def _miniatura(caminho: str) -> bytes:
    """JPEG pequeno da imagem, pra perguntar. Cai no arquivo cru se algo falhar.

    MEDIDO em 2026-08-13, e foi o que travou a primeira tentativa de rodar a
    cascata com visao: mandar o arquivo PRONTO (2560x1440, ja enquadrado e
    ampliado) da **1,1 MB em base64 por chamada**. Com 3 candidatas em 36 cenas
    isso e mais de 100 MB de upload num video de 7 minutos -- a chamada nao
    respondia em 90s e eu diagnostiquei "proxy lento" quando o lento era o que EU
    estava enviando.

    512px no lado maior responde a unica pergunta que interessa aqui ("e a pessoa
    ou e a casa dela?") e derruba o corpo da requisicao em ~30x. Pra reconhecer
    rosto conhecido e de sobra -- as previews do Getty, que a conferencia ja usa,
    tem 612px.
    """
    cru = Path(caminho).read_bytes()          # se ISTO falhar, o arquivo nao existe
    try:
        from io import BytesIO

        from PIL import Image
        with Image.open(caminho) as im:
            im = im.convert("RGB")
            im.thumbnail((LADO_MINIATURA, LADO_MINIATURA), Image.LANCZOS)
            buf = BytesIO()
            im.save(buf, format="JPEG", quality=82)
            return buf.getvalue()
    except Exception:
        # Encolher e OTIMIZACAO, nao requisito. PIL ausente, formato exotico ou
        # arquivo que so ele nao entende nao podem virar "nao sei" -- isso
        # descartaria uma foto BOA por um detalhe de transporte. Manda cru: mais
        # lento, e responde.
        return cru


@dataclass(frozen=True)
class SelecaoVisual:
    """Decisao conservadora sobre uma folha numerada de candidatas."""

    estado: Literal["escolhida", "nenhuma", "incerta"]
    indice: int | None = None


def _montagem_candidatas(caminhos: list[str]) -> bytes:
    """Monta um JPEG numerado, com celulas fixas, para uma unica chamada."""
    from io import BytesIO
    from math import ceil

    from PIL import Image, ImageDraw, ImageOps

    colunas = 3
    largura_celula = 256
    altura_celula = 210
    altura_rotulo = 30
    linhas = max(1, ceil(len(caminhos) / colunas))
    painel = Image.new(
        "RGB",
        (colunas * largura_celula, linhas * altura_celula),
        (16, 16, 18),
    )
    desenho = ImageDraw.Draw(painel)

    for indice, caminho in enumerate(caminhos):
        coluna = indice % colunas
        linha = indice // colunas
        x = coluna * largura_celula
        y = linha * altura_celula
        desenho.rectangle(
            (x, y, x + largura_celula - 1, y + altura_rotulo - 1),
            fill=(30, 30, 34),
        )
        desenho.text((x + 10, y + 8), f"#{indice + 1}", fill=(255, 225, 64))
        try:
            with Image.open(caminho) as aberta:
                imagem = aberta.convert("RGB")
            imagem = ImageOps.contain(
                imagem,
                (largura_celula - 8, altura_celula - altura_rotulo - 8),
                method=Image.LANCZOS,
            )
            px = x + (largura_celula - imagem.width) // 2
            py = y + altura_rotulo + (
                altura_celula - altura_rotulo - imagem.height
            ) // 2
            painel.paste(imagem, (px, py))
        except Exception:
            desenho.text(
                (x + 68, y + 105),
                "IMAGEM INVALIDA",
                fill=(220, 90, 90),
            )
        desenho.rectangle(
            (x, y, x + largura_celula - 1, y + altura_celula - 1),
            outline=(90, 90, 98),
            width=2,
        )

    buffer = BytesIO()
    painel.save(buffer, format="JPEG", quality=84, optimize=True)
    return buffer.getvalue()


def montar_seletor(
    config: dict,
    *,
    session: VisionSession | None = None,
    _perguntar=None,
):
    """Devolve uma decisao por painel, nunca uma aprovacao ambigua."""
    cfg = (config or {}).get("real_images") or {}
    if not isinstance(cfg, dict) or not cfg.get("vision_enabled", False):
        return None
    perguntar = _resolver_perguntar(
        config,
        etapa="identidade",
        _perguntar=_perguntar,
        session=session,
    )

    def selecionar(caminhos: list[str], consulta: str, tipo: str):
        from .resolve import MAX_VISAO_POR_BEAT

        limitados = list(caminhos or [])[:MAX_VISAO_POR_BEAT]
        if not limitados:
            return SelecaoVisual("incerta")
        modelo_pergunta = PERGUNTAS.get(
            (tipo or "").strip().lower(), PERGUNTAS["pessoa"]
        )
        criterio = modelo_pergunta.format(consulta=consulta)
        prompt = (
            f"Este e um painel com {len(limitados)} fotografias numeradas. "
            "Escolha no maximo UMA fotografia que realmente atenda ao criterio.\n\n"
            f"CRITERIO:\n{criterio}{TRAVA_EDITORIAL}\n\n"
            "Para o painel, ignore a instrucao de responder SIM/NAO acima. "
            "Responda com EXATAMENTE uma destas tres formas, sem pontuacao nem "
            "explicacao:\nESCOLHA: N\nNENHUMA\nINCERTO\n"
            "Use ESCOLHA: N somente quando tiver certeza e N estiver entre 1 e "
            f"{len(limitados)}."
        )
        try:
            painel = _montagem_candidatas(limitados)
            resposta = perguntar(base64.b64encode(painel).decode(), prompt)
        except Exception:
            return SelecaoVisual("incerta")
        if not isinstance(resposta, str):
            return SelecaoVisual("incerta")
        crua = resposta.strip()
        if re.fullmatch(r"NENHUMA", crua, flags=re.IGNORECASE):
            return SelecaoVisual("nenhuma")
        if re.fullmatch(r"INCERTO", crua, flags=re.IGNORECASE):
            return SelecaoVisual("incerta")
        match = re.fullmatch(
            r"ESCOLHA:\s*([1-9][0-9]*)", crua, flags=re.IGNORECASE
        )
        if not match:
            return SelecaoVisual("incerta")
        indice = int(match.group(1)) - 1
        if indice < 0 or indice >= len(limitados):
            return SelecaoVisual("incerta")
        return SelecaoVisual("escolhida", indice)

    return selecionar


def _resolver_perguntar(
    config: dict,
    *,
    etapa: str,
    _perguntar=None,
    session: VisionSession | None = None,
):
    """Resolve uma pergunta sem jamais trocar de transporte implicitamente."""
    if _perguntar is not None:
        return _perguntar
    sessao_visual = session or criar_sessao_visao(config)
    if sessao_visual is None:
        raise RuntimeError("sessao visual indisponivel")
    return lambda b64, pergunta: sessao_visual.ask(
        b64, pergunta, etapa=etapa
    )


def montar_verificador(
    config: dict,
    *,
    _perguntar=None,
    session: VisionSession | None = None,
):
    """Devolve `(caminho, consulta, tipo=...) -> bool|None`, ou None quando desligado.

    `tipo` é opcional para não quebrar quem já chamava com dois argumentos; sem
    ele a pergunta usada é a de `pessoa`, que é a mais exigente das quatro.
    """
    cfg = (config or {}).get("real_images") or {}
    if not cfg.get("vision_enabled", False):
        return None
    perguntar = _resolver_perguntar(
        config,
        etapa="identidade",
        _perguntar=_perguntar,
        session=session,
    )

    def verificar(caminho: str, consulta: str, tipo: str = "pessoa"):
        try:
            dados = _miniatura(caminho)
        except Exception:
            return None
        modelo_pergunta = PERGUNTAS.get((tipo or "").strip().lower(), PERGUNTAS["pessoa"])
        pergunta = modelo_pergunta.format(consulta=consulta) + TRAVA_EDITORIAL
        try:
            resposta = perguntar(base64.b64encode(dados).decode(), pergunta)
            # A interpretacao mora DENTRO do try: se `perguntar` (real ou
            # injetado) devolver algo que nao seja string, ".strip()" levantaria
            # FORA de qualquer guarda -- a mesma classe de defeito ja vista em
            # getty.py/wikimedia.py (guarda de entrada fora do try). "verificar
            # nunca levanta" vale pra resposta malformada tambem, nao so pro
            # provider fora do ar.
            r = (resposta or "").strip().upper()
        except Exception:
            return None
        # Comparacao EXATA, nao prefixo. Com startswith, a resposta
        #   "Sim, parece uma figura do inicio do seculo XX, mas nao tenho certeza
        #    absoluta de que seja Getulio Vargas"
        # vira True: ela e bem-formada, HTTP 200, nunca entra no except, e o
        # hedge depois da virgula nunca e lido. Publicaria o rosto errado.
        # Uma resposta que nao e exatamente a palavra pedida E uma duvida — e
        # duvida DESCARTA, que e a politica declarada deste modulo.
        r = r.rstrip(".!,;: ")
        if r in ("SIM", "YES"):
            return True
        if r in ("NAO", "NÃO", "NO"):
            return False
        # INCERTO e RESPOSTA, nao falha. A pergunta OFERECE essa terceira opcao de
        # proposito ("na menor duvida sobre a identidade, responda INCERTO"), entao
        # trata-la como "o provider caiu" mistura duas coisas que exigem conserto
        # OPOSTO: prompt/modelo de um lado, rede do outro.
        #
        # Foi o que me fez ler errado os tres transportes em 14/08: `visao_falhou`
        # de 71 (OpenAI), 29 (Vexira) e 5 (Gemini) parecia instabilidade de rede e
        # era, em boa parte, o modelo declinando de confirmar. O destino da
        # candidata nao muda -- descarta dos dois jeitos --, so o diagnostico.
        if r in ("INCERTO", "UNCERTAIN", "UNSURE"):
            return False
        return None  # hedge, vazio, ou qualquer coisa que nao seja resposta limpa

    return verificar


def montar_detector_marca(
    config: dict,
    *,
    _perguntar=None,
    session: VisionSession | None = None,
):
    """Devolve ``(caminho) -> bool|None`` para marca d'agua explicita.

    O detector e independente do verificador de identidade porque a semantica do
    terceiro estado difere: ``INCERTO`` nunca autoriza uma edicao. Apenas um SIM
    exato vira ``True``; NAO exato vira ``False``; qualquer hedge/erro vira None.
    """
    cfg = (config or {}).get("real_images") or {}
    cleanup = cfg.get("watermark_cleanup") or {}
    if not isinstance(cleanup, dict) or not cleanup.get("enabled", False):
        return None

    perguntar = _resolver_perguntar(
        config,
        etapa="marca",
        _perguntar=_perguntar,
        session=session,
    )

    def detectar(caminho: str):
        try:
            dados = _miniatura(caminho)
            b64 = base64.b64encode(dados).decode()
            resposta = perguntar(
                b64, PERGUNTA_MARCA_DAGUA
            )
            r = (resposta or "").strip().upper().rstrip(".!,;: ")
        except Exception:
            return None
        if r in ("NAO", "NÃO", "NO"):
            return False
        if r not in ("SIM", "YES"):
            return None

        # Um SIM nu teve 50% de falso positivo na primeira amostra real (3/6):
        # o modelo reconhecia o "jeito de foto de agencia" mesmo sem overlay.
        # Exigir uma SEGUNDA leitura com evidencia textual tira a inferencia da
        # decisao. Conflito entre as duas respostas e duvida, nunca autorizacao.
        try:
            confirmacao = perguntar(b64, PERGUNTA_MARCA_DAGUA_CONFIRMACAO)
            crua = (confirmacao or "").strip()
        except Exception:
            return None
        match = re.fullmatch(
            r"SIM\s*\|\s*TEXTO\s*:\s*(.+?)\s*\|\s*LOCAL\s*:\s*(.+)",
            crua,
            flags=re.IGNORECASE,
        )
        if not match:
            return None
        texto = match.group(1).strip(" []\t.,;:!?")
        local = match.group(2).strip(" []\t.,;:!?")
        letras = re.sub(r"[^0-9A-Za-zÀ-ÖØ-öø-ÿ]", "", texto)
        placeholders = {
            "texto", "caracteresexatosqueestaovisiveis", "exacttext",
            "marca", "watermark", "logo",
        }
        if len(letras) < 3 or letras.casefold() in placeholders or len(local) < 3:
            return None
        return True

    return detectar


def _montagem_edicao(original: str, editada: str) -> bytes:
    """Monta um unico JPEG lado a lado para o transporte visual existente."""
    from io import BytesIO
    from PIL import Image, ImageDraw

    altura = 640

    def preparar(caminho: str):
        with Image.open(caminho) as aberta:
            imagem = aberta.convert("RGB")
        largura = max(1, round(imagem.width * altura / max(1, imagem.height)))
        return imagem.resize((largura, altura), Image.LANCZOS)

    esquerda = preparar(original)
    direita = preparar(editada)
    rotulo_h = 34
    separador = 8
    painel = Image.new(
        "RGB",
        (esquerda.width + separador + direita.width, altura + rotulo_h),
        (20, 20, 20),
    )
    painel.paste(esquerda, (0, rotulo_h))
    painel.paste(direita, (esquerda.width + separador, rotulo_h))
    desenho = ImageDraw.Draw(painel)
    desenho.text((8, 9), "ORIGINAL (ESQUERDA)", fill=(255, 255, 255))
    desenho.text(
        (esquerda.width + separador + 8, 9),
        "EDITADA (DIREITA)",
        fill=(255, 255, 255),
    )
    buf = BytesIO()
    painel.save(buf, format="JPEG", quality=84, optimize=True)
    return buf.getvalue()


def montar_verificador_edicao(
    config: dict,
    *,
    _perguntar=None,
    session: VisionSession | None = None,
):
    """Devolve ``(original, editada) -> bool|None`` para o gate da limpeza.

    Diferente de :func:`montar_verificador`, este gate nao pergunta se a foto
    corresponde a uma query editorial vaga (por exemplo, "fortuna Onassis").
    Ele compara diretamente antes/depois, que e a pergunta certa para detectar
    troca de pessoa, de cena ou recorte durante uma edicao.
    """
    cfg = (config or {}).get("real_images") or {}
    if not cfg.get("vision_enabled", False):
        return None
    perguntar = _resolver_perguntar(
        config,
        etapa="edicao",
        _perguntar=_perguntar,
        session=session,
    )

    def verificar(original: str, editada: str):
        try:
            dados = _montagem_edicao(original, editada)
            resposta = perguntar(
                base64.b64encode(dados).decode(),
                PERGUNTA_EDICAO_MARCA_DAGUA,
            )
            r = (resposta or "").strip().upper().rstrip(".!,;: ")
        except Exception:
            return None
        if r in ("SIM", "YES"):
            return True
        if r in ("NAO", "NÃO", "NO"):
            return False
        return None

    return verificar
