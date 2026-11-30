"""Roteirista IA: gera o roteiro PT-BR a partir de um TITULO usando uma skill por canal.

Substitui o gargalo de "precisar trazer roteiro pronto". Recebe `channel` + `title`,
carrega `channels/<channel>.json` para conhecer a duracao alvo, wpm, anchor phrases e
o `script_template`, e carrega a skill editorial do canal (`skill-roteiro-<channel>.md`)
com fallback automatico para `skill-roteiro-default.md` quando o canal nao definir uma.

Saida: STRING com o roteiro PT-BR pronto pra alimentar `voice.build_spec_from_script`.
Estilo: paragrafos separados por blank line, sem markdown, sem marcadores de cena, sem
titulo no corpo, sem instrucoes. Cap de 95k chars (margem sobre o limite de 100k do TTS
single-chunk que gera o SRT VEO).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


def _dedup_paragraphs(text: str) -> str:
    """Remove paragrafos quase-identicos (ex.: hook re-narrado num ato seguinte).

    Compara os primeiros ~80 chars normalizados (lower + colapsa espaco) — pega
    repeticoes verbatim/quase-verbatim. Preserva ordem. Com a revisao OFF (caso do
    ecosdasenzala) este e o UNICO defensor contra o merge cego dos atos duplicar."""
    seen: set[str] = set()
    out: list[str] = []
    dropped = 0
    for para in text.split("\n\n"):
        norm = re.sub(r"\s+", " ", para.strip().lower())[:80]
        if len(norm) >= 30 and norm in seen:
            dropped += 1
            continue
        if len(norm) >= 30:
            seen.add(norm)
        out.append(para)
    if dropped:
        print(f"[roteirista] dedup: removidos {dropped} paragrafo(s) quase-identicos "
              f"(repeticao entre atos)", flush=True)
    return "\n\n".join(out)

try:
    from .claude_api import run_claude_json
    from .skill_loader import load_skill, SkillNotFound
except ImportError:  # pragma: no cover
    from auto_channel.claude_api import run_claude_json
    from auto_channel.skill_loader import load_skill, SkillNotFound


HERE = Path(__file__).resolve().parent
CHANNELS_DIR = HERE / "channels"

# Cap de seguranca: TTS single-chunk do Dark Planner exige <=100k chars pra gerar
# SRT VEO. Trunca em 95k pra deixar margem (~1 paragrafo).
MAX_SCRIPT_CHARS = 95_000
TTS_HARD_CAP = 100_000


def _load_channel_config(channel: str) -> dict[str, Any]:
    path = CHANNELS_DIR / f"{channel}.json"
    if not path.exists():
        raise FileNotFoundError(f"config nao encontrada: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _load_skill_for_channel(channel: str, config: dict[str, Any] | None = None) -> tuple[str, str]:
    """Carrega a skill de roteiro do canal. Ordem de resolução:

    1. `config["script_skill"]` — override explícito (nome flat OU pasta estilo
       Anthropic com SKILL.md+references/). É como o canal usa uma skill que mora
       FORA de `skills/` (ex.: `roteiro-historia-viral/`) sem instalar cópia.
    2. Convenção `skill-roteiro-<channel>` (flat ou pasta).
    3. Fallback determinista `skill-roteiro-default`.

    Retorna (corpo, name_used). Levanta `SkillNotFound` só se NEM o default existir.
    """
    ref = None
    if config:
        ref = config.get("script_skill") or config.get("skill")
    if ref:
        try:
            return load_skill(str(ref)), str(ref)
        except SkillNotFound:
            print(f"[roteirista] AVISO: script_skill={ref!r} nao encontrada; caindo pra convencao",
                  flush=True)
    preferred = f"skill-roteiro-{channel}"
    try:
        return load_skill(preferred), preferred
    except SkillNotFound:
        pass
    # fallback determinista
    return load_skill("skill-roteiro-default"), "skill-roteiro-default"


def _expected_word_count(target_seconds: int, wpm: int) -> int:
    return max(80, int(round((target_seconds / 60.0) * max(60, wpm))))


def _expected_chars(word_count: int) -> int:
    # PT-BR media de ~5.5 chars/palavra incluindo espaco/pontuacao
    return int(word_count * 5.7)


def _format_anchor_phrases(template: dict[str, Any]) -> str:
    anchors = template.get("anchor_phrases") or {}
    if not isinstance(anchors, dict) or not anchors:
        return "(sem anchor phrases definidas para este canal)"
    lines = []
    for beat_name, phrases in anchors.items():
        if not isinstance(phrases, list):
            continue
        joined = " | ".join(str(p) for p in phrases if p)
        lines.append(f"- {beat_name}: {joined}")
    return "\n".join(lines) if lines else "(sem anchor phrases definidas para este canal)"


def _format_beats_outline(template: dict[str, Any]) -> str:
    beats = template.get("beats_outline") or []
    if not isinstance(beats, list) or not beats:
        return "(sem arco de beats definido — siga 3 atos classicos)"
    lines = []
    for b in beats:
        if not isinstance(b, dict):
            continue
        bt = b.get("beat_type") or "?"
        purpose = b.get("purpose") or ""
        lines.append(f"- {bt}: {purpose}")
    return "\n".join(lines) if lines else "(arco de beats vazio)"


def _format_titles_examples(config: dict[str, Any]) -> str:
    titles = config.get("titles") or {}
    if not isinstance(titles, dict):
        return ""
    rules = titles.get("rules") or ""
    examples = titles.get("examples") or []
    ex_str = ""
    if isinstance(examples, list) and examples:
        ex_str = "\n  Exemplos de titulos do canal:\n" + "\n".join(
            f"    * {ex}" for ex in examples if ex
        )
    return f"Regras de titulo (so contexto): {rules}{ex_str}" if rules or ex_str else ""


def build_prompt(channel: str, title: str, config: dict[str, Any],
                 skill_body: str) -> str:
    """Monta o prompt do roteirista. EXPORTADO p/ testes."""
    template = config.get("script_template") or {}
    target_seconds = int(config.get("target_duration_seconds") or 600)
    wpm = int(config.get("wpm_target") or 160)
    word_count = _target_words(config)  # honra target_word_count_max (mira o teto) se houver
    char_target = _expected_chars(word_count)
    framework = template.get("framework") or "3-act-structure"
    tone = template.get("tone") or []
    if isinstance(tone, list):
        tone_str = ", ".join(str(t) for t in tone) or "narrativo natural"
    else:
        tone_str = str(tone)
    language = config.get("language", "pt-BR")
    channel_name = config.get("channel") or channel

    titles_ctx = _format_titles_examples(config)
    titles_block = f"\n{titles_ctx}\n" if titles_ctx else ""

    return f"""
Voce e o roteirista-chefe do canal "{channel_name}". Escreva o ROTEIRO DA NARRACAO
em {language} para o video abaixo. Responda apenas JSON valido no formato exato pedido.

== MODO DE EXECUCAO (LER PRIMEIRO — TEM PRIORIDADE SOBRE A METODOLOGIA) ==
Voce roda num PIPELINE AUTOMATICO, sem humano pra responder. Portanto:
- NUNCA faca perguntas nem peca confirmacao. Se a metodologia mandar "pergunte ao
  usuario" diante de ambiguidade (idioma/regiao/cenario), IGNORE e assuma o default:
  idioma {language} e o cenario historico mais natural pra ele. Escreva o roteiro inteiro.
- A saida FINAL e SEMPRE o JSON do fim deste prompt. Mesmo que a metodologia diga
  "entregue somente o texto corrido, nada alem", isso se refere ao CONTEUDO do roteiro
  (sem cenas/rotulos) — o texto corrido vai DENTRO do campo "script" do JSON. Nao
  escreva texto fora do JSON.

== METODOLOGIA EDITORIAL DESTE CANAL ==
{skill_body}

== BRIEFING DO VIDEO ==
Titulo recebido: {title}
Nicho: {config.get('niche')} / {config.get('sub_niche')}
Framework: {framework}
Tom: {tone_str}
Idioma: {language}
Duracao alvo: {target_seconds}s
WPM alvo: {wpm}  (~{word_count} palavras totais, ~{char_target} caracteres)
{titles_block}
== ARCO DE BEATS DESTE CANAL ==
{_format_beats_outline(template)}

== ANCHOR PHRASES DESTE CANAL (use VERBATIM nos beats correspondentes) ==
{_format_anchor_phrases(template)}

== REGRAS DURAS ==
1. {language} natural, falada, fluida. Tom: {tone_str}.
2. NAO escreva o titulo no corpo do roteiro. NAO escreva "Titulo:" nem cabecalho.
3. NAO inclua marcadores de cena ([CENA], (close-up), VISUAL:, IMAGEM:, etc.).
   So texto falado, igual a narracao de documentario.
4. NAO use markdown (sem #, **, listas com - / *). Texto corrido.
5. NAO inclua instrucoes para o editor, para a IA, ou notas de producao.
6. Paragrafos separados por UMA linha em branco. Cada paragrafo = ~1 ideia coesa
   (vira 1 beat de TTS no chunkamento).
7. Use as anchor phrases ACIMA verbatim nos beats correspondentes (cold_open, hook,
   soft_cta, outro, etc.) - o pipeline posterior procura essas frases no SRT pra
   ancorar overlays e cortes.
8. EXTENSAO (CRITICO): este e um video LONGO de ~{target_seconds}s. Escreva o roteiro
   COMPLETO com no MINIMO {word_count} palavras (~{char_target} caracteres). NAO resuma,
   NAO condense, NAO pule cenas: DESENVOLVA cada ato em cenas completas, com descricao
   sensorial, dialogos nos picos e as quase-descobertas detalhadas. Um roteiro curto
   (< {word_count} palavras) e considerado FALHA — o video ficaria curto demais. Encha
   com CENA e TENSAO reais (nunca com repeticao vazia) ate atingir a extensao alvo.
9. Quando citar numeros/comparacoes/datas/nomes proprios, escreva a frase de forma
   que ela possa ser ancora (substring contigua de 3-7 palavras) — overlays serao
   sincronizados depois.

== SAIDA OBRIGATORIA (JSON) ==
Retorne EXATAMENTE este objeto, sem comentarios, sem markdown:
{{"script": "primeiro paragrafo do roteiro\\n\\nsegundo paragrafo\\n\\n..."}}

A string em "script" eh o roteiro PRONTO pra TTS: paragrafos PT-BR separados por
dois newlines ("\\n\\n"). Sem titulo, sem nota, sem cena.
""".strip()


def _validate_response(raw: dict[str, Any]) -> str:
    """build_fn para `run_claude_json`. Extrai e valida o roteiro."""
    if not isinstance(raw, dict):
        raise ValueError("resposta da API nao eh um objeto JSON")
    script = raw.get("script")
    # tolerancia: alguns providers reembrulham em "roteiro" ou "text"
    if script is None:
        for alt in ("roteiro", "text", "narration", "narracao"):
            if isinstance(raw.get(alt), str):
                script = raw[alt]
                break
    if not isinstance(script, str):
        raise ValueError("campo 'script' ausente ou nao-string na resposta")
    script = script.strip()
    if len(script) < 200:
        raise ValueError(f"roteiro muito curto ({len(script)} chars) — provavel falha de geracao")
    # normaliza CRLF -> LF e remove markdown header se vazou
    script = script.replace("\r\n", "\n")
    lines = script.split("\n")
    cleaned: list[str] = []
    for line in lines:
        stripped = line.lstrip("#").strip()
        # remove headers do tipo "# Titulo" / "## ..." mas mantem # interno
        if line.lstrip().startswith("#") and len(stripped) < 120:
            continue
        cleaned.append(line)
    script = "\n".join(cleaned).strip()
    if len(script) < 200:
        raise ValueError("roteiro ficou muito curto apos limpeza")
    return script


def _truncate_to_cap(script: str) -> str:
    """Corta o roteiro no cap de chars (single-chunk TTS) num ponto de quebra seguro."""
    if len(script) <= MAX_SCRIPT_CHARS:
        return script
    cut = script.rfind("\n\n", 0, MAX_SCRIPT_CHARS)
    if cut < int(MAX_SCRIPT_CHARS * 0.6):
        cut = script.rfind(".", 0, MAX_SCRIPT_CHARS)
    if cut < 0:
        cut = MAX_SCRIPT_CHARS
    truncated = len(script) - cut
    print(
        f"[roteirista] AVISO: roteiro com {len(script):,} chars > cap {MAX_SCRIPT_CHARS:,}; "
        f"truncando {truncated:,} chars (TTS single-chunk SRT VEO exige <{TTS_HARD_CAP:,}).",
        flush=True,
    )
    return script[:cut].rstrip() + "\n"


def _target_words(config: dict[str, Any]) -> int:
    """Alvo de palavras = duracao x wpm, CLAMPADO por target_word_count_min/max.

    `wpm_target` e a taxa EFETIVA (ja inclui o speed do TTS): empiricamente ~6810 palavras
    renderam 42:57min (~158 wpm efetivo), entao 1800s @ 155 = ~4650 palavras = ~30min final.
    NAO multiplicar por speed (era o erro do auditor — contava 1.15 duas vezes). Os campos
    target_word_count_min/max viram GUARDA-CORPO (piso/teto), nao o alvo — antes eram decorativos."""
    target_seconds = int(config.get("target_duration_seconds") or 600)
    wpm = int(config.get("wpm_target") or 160)
    raw = _expected_word_count(target_seconds, wpm)
    target = raw
    template = config.get("script_template") or {}
    wmin = template.get("target_word_count_min")
    wmax = template.get("target_word_count_max")
    if wmin:
        target = max(target, int(wmin))
    if wmax:
        target = min(target, int(wmax))
    target = max(80, target)
    # Aviso se o TETO (target_word_count_max) puxa o alvo bem abaixo da duracao
    # pedida — senao o video sai MUITO mais curto que o target_duration, em silencio.
    if raw and target < int(raw * 0.7):
        print(f"[roteirista] AVISO: alvo de palavras CLAMPADO p/ {target:,} (duracao "
              f"{target_seconds}s @ {wpm}wpm pediria ~{raw:,}). O video pode sair bem mais "
              f"curto que o pedido — suba target_word_count_max no canal se nao for intencional.",
              flush=True)
    return target


# ----------------------------------------------------------------- multi-pass (roteiro longo)

# CANON: fatos fixos da historia, definidos ANTES de escrever qualquer ato. Injetado
# verbatim em TODA passada -> mata as contradicoes de continuidade na emenda entre atos
# (identidade de personagem, vetor da arma, objeto-prova, quem sofre o desfecho).
_CANON_KEYS = ("cenario", "linha_do_tempo", "protagonista", "vilao", "vitima_do_desfecho",
               "arma", "prova", "autoridade", "aliados", "proverbio_ancora")


def build_canon_prompt(channel: str, title: str, config: dict[str, Any], skill_body: str) -> str:
    """Prompt da PASSADA 0: deriva os fatos fixos da historia a partir do titulo+metodologia."""
    language = config.get("language", "pt-BR")
    channel_name = config.get("channel") or channel
    return f"""
Voce e o roteirista-chefe do canal "{channel_name}". Antes de escrever o roteiro (que sera
feito em partes), DEFINA os fatos FIXOS da historia a partir do titulo e da metodologia.
Esses fatos serao a CANON: nao poderao mudar entre as partes. Responda apenas JSON valido.

== METODOLOGIA EDITORIAL (use pra derivar os elementos) ==
{skill_body}

== TITULO ==
{title}

== REGRAS DA CANON (estes fatos serao repetidos IDENTICOS em todos os atos) ==
- Idioma {language}. Pipeline automatico: NUNCA pergunte; assuma o cenario mais natural pro titulo.
- COERENCIA COM O TITULO/HOOK: "vitima_do_desfecho" e QUEM o titulo promete que vai cair/sofrer
  a punicao poetica. O desfecho DEVE recair sobre essa pessoa (nao troque a vitima no climax).
- "arma" e a metafora fisica do crime do vilao. "prova" e UM objeto fisico unico, em UM local fixo.
- UM DESTINO POR PARENTE: cada parente do protagonista tem UM destino unico — vendido OU morto,
  NUNCA os dois; com nome e ano. (Erro tipico a evitar: a mesma filha "vendida ha 30 anos" num ato
  e "enforcada na fazenda ha 20 anos" noutro.)
- UM PARENTESCO POR CRIANCA: a crianca-testemunha e filho(a) de UMA pessoa so — defina EXATO
  (sobrinho OU filho do protagonista — escolha um e crave). NUNCA oscile entre "tia" e "mae".
- "linha_do_tempo" amarra ano atual + ha quantos anos o crime original aconteceu + idades-chave,
  tudo coerente entre si (o relogio/prazo do enredo deve fechar com esses numeros).
- Nomes proprios autenticos da regiao/epoca; evite dois personagens com nomes quase iguais.

== SAIDA OBRIGATORIA (JSON) ==
Retorne EXATAMENTE este objeto (valores curtos, 1 linha cada):
{{"cenario": "ano + local + contexto",
 "linha_do_tempo": "ano atual; crime original ha X anos; idade do protagonista e das criancas — coerentes",
 "protagonista": "nome, oficio (acesso ao vilao), e a ferida com o DESTINO UNICO de cada parente (vendido OU morto, com nome+ano)",
 "vilao": "nome, crime oculto, vicio/ruina, hipocrisia publica",
 "vitima_do_desfecho": "quem sofre a punicao poetica no climax e COMO (alinhado ao titulo)",
 "arma": "elemento da natureza/cotidiano + como espelha o crime do vilao",
 "prova": "o objeto fisico unico que prova o crime + UM local fixo onde fica escondido",
 "autoridade": "nome + funcao (legitima a queda diante de todos)",
 "aliados": "crianca-espia: nome + parentesco EXATO E UNICO com o protagonista (sobrinho OU filho); mulher-aliada; antagonista secundario (feitor)",
 "proverbio_ancora": "o proverbio/moral que abre o hook e fecha o video"}}
""".strip()


def _validate_canon(raw: dict[str, Any]) -> dict[str, str]:
    """build_fn da passada 0. Garante um dict com as chaves da canon (tolerante)."""
    if not isinstance(raw, dict):
        raise ValueError("canon: resposta nao eh objeto JSON")
    canon = {k: str(raw.get(k, "")).strip() for k in _CANON_KEYS}
    filled = sum(1 for v in canon.values() if v)
    if filled < 5:
        raise ValueError(f"canon incompleta ({filled}/{len(_CANON_KEYS)} campos) — provavel falha")
    return canon


def _format_canon(canon: dict[str, str]) -> str:
    rotulos = {
        "cenario": "Cenario", "linha_do_tempo": "Linha do tempo (datas/idades FIXAS)",
        "protagonista": "Protagonista (destino UNICO de cada parente)", "vilao": "Vilao",
        "vitima_do_desfecho": "Vitima do desfecho (quem cai no climax)", "arma": "Arma",
        "prova": "Prova fisica (objeto unico, UM local)", "autoridade": "Autoridade",
        "aliados": "Aliados (parentesco EXATO da crianca)", "proverbio_ancora": "Proverbio-ancora",
    }
    linhas = [f"- {rotulos.get(k, k)}: {canon[k]}" for k in _CANON_KEYS if canon.get(k)]
    return "\n".join(linhas)


# Arco de 5 atos pra historia de vinganca/justica (espelha skill roteiro-historia-viral).
# (proporcao_do_total, rotulo, guia da parte). As proporcoes seguem o ritmo da metodologia.
_VINGANCA_PARTS: list[tuple[float, str, str]] = [
    (0.20, "Abertura + Ato 1 (Hook + Mundo + Injustica)",
     "Comece DENTRO da tensao com o HOOK COMPLETO (6 batidas: crueldade do vilao em acao; "
     "decisao de vinganca com o metodo NOMEADO mas sem revelar o COMO; o segredo que o vilao "
     "esconde; spoiler do desfecho; comando direto de atencao; provero-ancora pra repetir no fim). "
     "Depois aterrisse o mundo (clima, epoca, lugar nomeado), apresente o heroi (funcao + ferida "
     "pessoal) e o vilao (poder + hipocrisia + ruina secreta) e DETONE a injustica-gatilho com "
     "brutalidade sensorial. Feche com re-hook ('Mas o que [vilao] nao sabia era que...')."),
    (0.20, "Ato 2 (Prova + Plano + 1o CTA embutido)",
     "Continue exatamente de onde o texto parou. O heroi (ou a crianca-espia) descobre/obtem a "
     "PROVA fisica do crime. Identifica e prepara a ARMA numa cena sensorial detalhada (cheiro, "
     "textura, som). Estabelece o RELOGIO CORRENDO (autoridade chega em X dias + prazo). Inclua "
     "AQUI o 1o CTA embutido CURTO (inscricao + pergunta que reabre o loop) colado a um momento "
     "de tensao e volte pra cena. Re-hook no fim."),
    (0.25, "Ato 3 (Obstaculos + quase-descobertas em escada)",
     "Continue de onde parou. O feitor desconfia, revista, quase descobre; o heroi escapa por "
     "ESPERTEZA (suborno, supersticao, fundo falso). 2-3 quase-descobertas, cada uma elevando o "
     "risco de morte. A crianca traz informacao critica. Re-hook que introduz uma ameaca nova."),
    (0.22, "Ato 4 (Evento + Climax + 2o CTA embutido)",
     "Continue de onde parou. O EVENTO (banquete/jantar/festa) com a AUTORIDADE presente. A arma "
     "age, horror corporal CRESCENTE, a MASCARA CAI FISICAMENTE e de forma visivel, a prova e "
     "revelada diante de todos, o vilao reage e FALHA (confissao sob terror). TWIST obrigatorio: "
     "o 'segredo dentro do segredo'. Inclua o 2o CTA embutido (1 frase de inscricao + 1 pergunta) "
     "dentro da escalada. NAO conclua a historia ainda."),
    (0.13, "Ato 5 (Justica poetica + Blindagem historica + Moral + CTA final)",
     "Continue e FECHE o video. Punicao POETICA do vilao (proporcional ao crime, sofre pela "
     "propria arma), cumplices punidos, heroi liberto + recompensado + vira lenda, casa engolida "
     "pelo mato. Depois venha a BLINDAGEM EDUCATIVA (30-60s ancorando na realidade historica "
     "verificavel + UMA frase de que e dramatizacao inspirada em fatos). A MORAL retomando o "
     "provero do hook (moldura circular). E o CTA FINAL COMPLETO (condicional emocional; "
     "like+inscrever; reafirmacao da missao; compartilhar; pergunta de opiniao + pergunta de "
     "localizacao; despedida)."),
]


# Arco de 3 atos (DEFAULT recomendado): menos emendas que o de 5 -> menos contradicao + menos
# chamadas, sem perder beats/CTAs. Cada parte ~1.500-1.900 palavras (folgado pro modelo num call).
_VINGANCA_PARTS_3: list[tuple[float, str, str]] = [
    (0.34, "Ato 1 (Hook + Mundo + Injustica + inicio da Prova)",
     "Comece DENTRO da tensao com o HOOK COMPLETO (6 batidas: crueldade do vilao; decisao de "
     "vinganca com metodo NOMEADO sem revelar o COMO; o segredo do vilao; spoiler do desfecho; "
     "comando de atencao; provero-ancora). Aterrisse o mundo (epoca, lugar nomeado), apresente o "
     "heroi (funcao + ferida) e o vilao (poder + hipocrisia + ruina secreta), DETONE a injustica-"
     "gatilho. O heroi comeca a descobrir/obter a PROVA e a preparar a ARMA. Estabeleca o RELOGIO "
     "CORRENDO (autoridade chega em X dias). Termine com o 1o CTA embutido curto (inscricao + "
     "pergunta que reabre o loop) e re-hook. NAO conclua a historia."),
    (0.40, "Ato 2 (Obstaculos + Evento + Climax + 2o CTA embutido)",
     "Continue exatamente de onde parou. Escada de tensao: o feitor desconfia, quase descobre, o "
     "heroi escapa por esperteza (2-3 quase-descobertas elevando o risco de morte). Chega o EVENTO "
     "(banquete/festa) com a AUTORIDADE presente. A arma age, horror corporal CRESCENTE, a MASCARA "
     "CAI FISICAMENTE e visivel, a PROVA e revelada diante de todos, o vilao reage e FALHA. TWIST "
     "obrigatorio (segredo dentro do segredo). Inclua o 2o CTA embutido (1 frase + 1 pergunta) na "
     "escalada. NAO conclua ainda — pare no auge."),
    (0.26, "Ato 3 (Justica poetica + Blindagem historica + Moral + CTA final)",
     "Continue e FECHE. Punicao POETICA do vilao (proporcional ao crime, sofre pela propria arma), "
     "cumplices punidos, heroi liberto + lenda. Depois a BLINDAGEM EDUCATIVA (ancoragem historica "
     "real + UMA frase de dramatizacao inspirada em fatos). A MORAL retomando o provero do hook "
     "(moldura circular). E o CTA FINAL COMPLETO (condicional emocional; like+inscrever; missao; "
     "compartilhar; pergunta de opiniao + pergunta de localizacao; despedida)."),
]


def _build_parts(passes: int, word_count: int) -> list[tuple[str, str, int]]:
    """Retorna [(rotulo, guia, alvo_de_palavras)] pras N passadas.

    passes==3 (DEFAULT) e passes==5 usam arcos de vinganca tailored (proporcoes da
    metodologia). Outro N usa split proporcional generico."""
    if passes == 3:
        return [(label, guide, max(150, round(word_count * prop)))
                for prop, label, guide in _VINGANCA_PARTS_3]
    if passes == 5:
        return [(label, guide, max(150, round(word_count * prop)))
                for prop, label, guide in _VINGANCA_PARTS]
    # generico: divide igual, com guias de arco simples
    per = max(150, word_count // passes)
    out: list[tuple[str, str, int]] = []
    for i in range(passes):
        if i == 0:
            guide = ("Abra o roteiro com o gancho/hook e estabeleca o mundo, os personagens e o "
                     "conflito central. NAO conclua.")
        elif i == passes - 1:
            guide = ("Continue de onde parou e FECHE o video: climax, resolucao, moral e o CTA "
                     "final completo (inscricao + pergunta de engajamento).")
        else:
            guide = (f"Continue exatamente de onde o texto parou. Desenvolva a parte {i+1} do arco "
                     "(tensao crescente, complicacoes, quase-resolucoes). NAO repita o inicio nem conclua.")
        out.append((f"Parte {i+1} de {passes}", guide, per))
    return out


# Quanto do texto ja escrito (tail) vai pra proxima passada — so o fim importa pra emendar;
# os fatos globais ficam na CANON (que vai inteira em toda passada). Bound o input por pass.
_TAIL_CHARS = 2200


def build_segment_prompt(channel: str, title: str, config: dict[str, Any], skill_body: str,
                         *, part_index: int, n_parts: int, label: str, guide: str,
                         part_words: int, previous_text: str, canon_block: str = "",
                         is_first: bool, is_last: bool) -> str:
    """Prompt de UMA passada (segmento) do roteiro longo multi-pass.

    `canon_block` (fatos fixos) vai INTEIRO em toda passada — garante continuidade de
    identidade/arma/prova/vitima. `previous_text` deve ser so o TAIL do acumulado (o fim,
    pra emendar sem repetir) — o caller corta; os fatos globais vivem na canon, nao no tail."""
    template = config.get("script_template") or {}
    language = config.get("language", "pt-BR")
    channel_name = config.get("channel") or channel
    tone = template.get("tone") or []
    tone_str = ", ".join(str(t) for t in tone) if isinstance(tone, list) else str(tone)
    tone_str = tone_str or "narrativo natural"

    canon_section = (
        f"== CANON DA HISTORIA (FATOS FIXOS — NUNCA contradiga; valem em TODAS as partes) ==\n"
        f"{canon_block}\n\n" if canon_block else ""
    )

    if is_first:
        prev_block = "(Esta e a PRIMEIRA parte — comece o roteiro do zero, com o hook, usando a CANON.)"
    else:
        prev_block = (
            "FIM DO QUE JA FOI ESCRITO (continue EXATAMENTE do ultimo paragrafo abaixo; NAO repita "
            "nem reescreva o que ja passou; os fatos globais estao na CANON acima):\n\n"
            f"\"\"\"\n...{previous_text}\n\"\"\""
        )
    conclude_rule = (
        "Esta e a ULTIMA parte: conclua o video (climax/desfecho ja devem fechar + CTA final)."
        if is_last else
        "Esta NAO e a ultima parte: NAO conclua a historia nem escreva CTA final; "
        "termine deixando o gancho aberto pra proxima parte."
    )

    return f"""
Voce e o roteirista-chefe do canal "{channel_name}" e esta escrevendo um roteiro LONGO de
narracao em {language}, EM PARTES. Agora escreva SOMENTE a parte indicada. Responda apenas
JSON valido no formato pedido.

== MODO DE EXECUCAO (PRIORIDADE SOBRE A METODOLOGIA) ==
- Pipeline AUTOMATICO, sem humano: NUNCA faca perguntas; assuma idioma {language} e o cenario
  mais natural. Ignore qualquer instrucao da metodologia que peca pra "perguntar ao usuario".
- A saida vai no campo "segment" do JSON (texto corrido, sem cenas/rotulos/markdown).
- Escreva APENAS esta parte. {conclude_rule}

{canon_section}== METODOLOGIA EDITORIAL DESTE CANAL ==
{skill_body}

== BRIEFING DO VIDEO ==
Titulo recebido: {title}
Nicho: {config.get('niche')} / {config.get('sub_niche')}
Tom: {tone_str}
Idioma: {language}

== ANCHOR PHRASES DESTE CANAL (use VERBATIM quando o beat correspondente acontecer) ==
{_format_anchor_phrases(template)}

== PARTE ATUAL: {label} ({part_index + 1} de {n_parts}) ==
{guide}

EXTENSAO DESTA PARTE: escreva ~{part_words} palavras NESTA parte (desenvolva cenas completas,
sensorialidade e dialogos nos picos; nao resuma). Parte curta demais = FALHA.

{prev_block}

== REGRAS DURAS ==
1. {language} natural, falada, fluida. Tom: {tone_str}.
2. NAO escreva o titulo nem cabecalhos. NAO use marcadores de cena ([CENA], (close), VISUAL:).
3. NAO use markdown. Texto corrido, paragrafos separados por UMA linha em branco.
4. CONTINUIDADE: respeite a CANON e o que ja foi narrado. Comece exatamente onde parou.
   NUNCA reapresente um personagem ja apresentado nem re-narre uma cena ja contada.
5. FATOS DE BACKSTORY (parentesco, destino de parentes, datas/idades, local da prova): use SO o
   que esta na CANON. Se um detalhe NAO esta na CANON, mantenha-o vago ou NAO mencione — NUNCA
   invente um especifico que possa conflitar com outro ato. NUNCA de a um personagem dois destinos
   ou dois parentescos. Datas e prazos devem fechar com a "linha_do_tempo" da CANON.

== SAIDA OBRIGATORIA (JSON) ==
Retorne EXATAMENTE: {{"segment": "texto desta parte em paragrafos separados por \\n\\n"}}
""".strip()


def build_revision_prompt(channel: str, title: str, config: dict[str, Any],
                          canon_block: str, full_script: str) -> str:
    """Prompt da passada FINAL de revisao de continuidade (o 'editor').

    Le o roteiro inteiro + CANON e corrige SO continuidade/duplicacao/datas, preservando
    extensao, estilo e conteudo. Pega defeitos cross-ato que a geracao forward-only nao ve."""
    language = config.get("language", "pt-BR")
    channel_name = config.get("channel") or channel
    canon_section = (
        f"== CANON (fatos que DEVEM valer no roteiro inteiro) ==\n{canon_block}\n\n"
        if canon_block else ""
    )
    return f"""
Voce e o EDITOR DE CONTINUIDADE do canal "{channel_name}". Recebe um roteiro de narracao em
{language} (gerado em partes) e devolve a versao CORRIGIDA. Responda apenas JSON valido.

Titulo do video (a promessa do hook DEVE ser cumprida pela vitima certa): {title}

{canon_section}== O QUE CORRIGIR (so isto) ==
1. CONTRADICOES DE FATO (vs CANON e dentro do texto): parentesco/identidade de personagem,
   destino de parentes (um so: vendido OU morto), nomes. Cada personagem com UMA identidade.
2. IDADES AO LONGO DO TEMPO: se ha saltos de anos, as idades devem progredir (ninguem fica com
   a mesma idade por anos). Ajuste pra bater com a linha do tempo.
3. PROVA / OBJETOS (rastreie como MAQUINA DE ESTADO): percorra o roteiro anotando ONDE a prova
   esta e QUEM a possui em cada cena. Regra dura: se um personagem PEGA a prova (tira do esconderijo,
   guarda no corpete/bolso), ela NAO pode reaparecer no esconderijo nem ser "encontrada" por outro
   depois. Escolha UMA versao coerente e conserte as cenas que conflitam — ou (a) a prova fica no
   esconderijo ate o climax e NINGUEM a tira antes, ou (b) quem a pegou e quem a apresenta no climax.
   Nunca as duas. Idem pra qualquer objeto que muda de lugar/dono sem transito explicito.
4. DATAS/PRAZOS/COUNTDOWN (faca a aritmetica): liste mentalmente os prazos citados em ordem e
   garanta que DECRESCEM monotonicamente ate 0 no evento (ex.: 3 dias -> 2 -> 1 -> dia do banquete).
   PROIBIDO: reset (2 dias e depois "3 dias" de novo); salto (passar "48 horas" mas ainda faltar
   "1 dia"); o evento acontecer "muito mais cedo" sem o prazo ter decorrido. Se "faltam X dias",
   o evento ocorre exatamente quando os X dias se esgotam. Datas historicas reais (ex.: Abolicao = 1888).
5. DUPLICACAO: remova paragrafos/cenas repetidos quase-identicos (mantenha UMA ocorrencia, a melhor).
   Reduza frases-bordao repetidas em excesso (deixe variedade).
6. ERROS de digitacao/palavras erradas/idioma trocado.

== O QUE PRESERVAR (NAO MEXER) ==
- A EXTENSAO: o roteiro tem ~{len(full_script.split())} palavras; a versao corrigida deve ter
  extensao SEMELHANTE (NAO encurte — corrija no lugar, nao resuma). Cenas corretas ficam iguais.
- Estilo, tom, hook de abertura, os CTAs (inscricao/pergunta) e o fechamento. So conserte os
  defeitos acima; o resto fica como esta.
- Pipeline automatico: NUNCA faca perguntas. Sem markdown, sem rotulos de cena, texto corrido.

== ROTEIRO A CORRIGIR ==
\"\"\"
{full_script}
\"\"\"

== SAIDA OBRIGATORIA (JSON) ==
Retorne o roteiro CORRIGIDO INTEIRO: {{"script": "roteiro corrigido em paragrafos separados por \\n\\n"}}
""".strip()


def _validate_revision(raw: dict[str, Any]) -> str:
    """build_fn da passada de revisao. Extrai o roteiro corrigido (tolerante)."""
    if not isinstance(raw, dict):
        raise ValueError("revisao: resposta nao eh objeto JSON")
    script = raw.get("script")
    if script is None:
        for alt in ("roteiro", "revised", "corrected", "text", "narracao"):
            if isinstance(raw.get(alt), str):
                script = raw[alt]
                break
    if not isinstance(script, str):
        raise ValueError("revisao: campo 'script' ausente ou nao-string")
    script = script.replace("\r\n", "\n").strip()
    if len(script) < 200:
        raise ValueError(f"revisao muito curta ({len(script)} chars)")
    cleaned = [ln for ln in script.split("\n")
               if not (ln.lstrip().startswith("#") and len(ln.lstrip('#').strip()) < 120)]
    return "\n".join(cleaned).strip()


def _extract_segment_text(raw: dict[str, Any]) -> str:
    """Pega o texto do segmento do JSON e limpa headers markdown vazados."""
    if not isinstance(raw, dict):
        raise ValueError("resposta da API nao eh um objeto JSON")
    seg = raw.get("segment")
    if seg is None:
        for alt in ("script", "roteiro", "text", "narration", "narracao", "parte"):
            if isinstance(raw.get(alt), str):
                seg = raw[alt]
                break
    if not isinstance(seg, str):
        raise ValueError("campo 'segment' ausente ou nao-string na resposta")
    seg = seg.replace("\r\n", "\n").strip()
    if len(seg) < 120:
        raise ValueError(f"segmento muito curto ({len(seg)} chars) — provavel falha de geracao")
    # remove headers markdown que vazaram
    cleaned = [ln for ln in seg.split("\n")
               if not (ln.lstrip().startswith("#") and len(ln.lstrip('#').strip()) < 120)]
    return "\n".join(cleaned).strip()


def _validate_segment(raw: dict[str, Any]) -> str:
    """build_fn pra um segmento do multi-pass (piso minimo de 120 chars)."""
    return _extract_segment_text(raw)


def _make_segment_validator(part_words: int):
    """build_fn que ALEM do piso de 120 chars exige que o ato atinja uma fracao do
    alvo (~40%). Sem isto, um ato anemico ('Continuo de onde paramos...', 150 chars)
    PASSAVA, entrava no merge, e o video saia curto SEM ninguem reclamar. Rejeitar
    forca o run_claude_json a re-tentar."""
    floor_words = max(40, int(part_words * 0.4)) if part_words else 0

    def _validate(raw: dict[str, Any]) -> str:
        seg = _extract_segment_text(raw)
        if floor_words:
            n = len(seg.split())
            if n < floor_words:
                raise ValueError(
                    f"ato com {n} palavras < piso {floor_words} (~40% do alvo {part_words}) "
                    f"— geracao anemica, re-tentando"
                )
        return seg

    return _validate


def _write_script_multipass(channel: str, title: str, config: dict[str, Any], passes: int,
                            *, claude_model: str | None, timeout_s: int, attempts: int) -> str:
    """Gera o roteiro em N passadas sequenciais (ato-a-ato).

    Passada 0: deriva a CANON (fatos fixos) do titulo+metodologia. Passadas 1..N: cada ato
    recebe a CANON inteira (continuidade de identidade/arma/prova/vitima) + o TAIL do texto
    ja escrito (emenda sem repetir). Bate extensoes de ~30min que o single-shot comprime."""
    skill_body, skill_name = _load_skill_for_channel(channel, config)
    model = claude_model or config.get("claude_model")
    word_count = _target_words(config)
    parts = _build_parts(passes, word_count)

    print(f"[roteirista] MULTI-PASS canal={channel} skill={skill_name} modelo={model} "
          f"passes={len(parts)} alvo~{word_count} palavras", flush=True)

    # ── Passada 0: CANON (fatos fixos antes de escrever qualquer ato) ──
    canon_block = ""
    try:
        canon = run_claude_json(
            build_canon_prompt(channel, title, config, skill_body),
            build_fn=_validate_canon, model=model,
            timeout_s=timeout_s, attempts=attempts, label="script_writer[canon]",
        )
        canon_block = _format_canon(canon)
        print(f"[roteirista] CANON definida: {sum(1 for v in canon.values() if v)}/{len(_CANON_KEYS)} campos", flush=True)
    except Exception as exc:
        # Sem canon o multipass ainda roda (cai pro modo tail-only), MAS perde a
        # defesa central contra contradicao de identidade/destino/datas entre atos.
        print(f"[roteirista] ERRO: CANON falhou ({exc}). Seguindo SEM canon (so tail) — "
              f"risco de contradicao entre atos (filha vendida num ato, morta noutro). "
              f"Se o roteiro sair inconsistente, rode de novo.", flush=True)

    # tokens de saida por ato: ~1.9 tok/palavra PT-BR + folga; nunca abaixo do default.
    seg_max_tokens = max(8192, int(word_count / max(1, len(parts)) * 2.4))

    segments: list[str] = []
    accumulated = ""
    for i, (label, guide, part_words) in enumerate(parts):
        tail = accumulated[-_TAIL_CHARS:] if accumulated else ""
        prompt = build_segment_prompt(
            channel, title, config, skill_body,
            part_index=i, n_parts=len(parts), label=label, guide=guide,
            part_words=part_words, previous_text=tail, canon_block=canon_block,
            is_first=(i == 0), is_last=(i == len(parts) - 1),
        )
        seg = run_claude_json(
            prompt, build_fn=_make_segment_validator(part_words), model=model,
            timeout_s=timeout_s, attempts=attempts,
            label=f"script_writer[{i + 1}/{len(parts)}]", max_tokens=seg_max_tokens,
        )
        segments.append(seg.strip())
        accumulated = "\n\n".join(segments)
        print(f"[roteirista] parte {i + 1}/{len(parts)} ({label}) OK: "
              f"+{len(seg.split()):,} palavras (total {len(accumulated.split()):,})", flush=True)

    # Dedup de paragrafos repetidos entre atos (antes da revisao, p/ ambos os caminhos).
    full = _dedup_paragraphs(accumulated)

    # ── Passada FINAL: revisao de continuidade (editor) — pega defeitos cross-ato ──
    # (contradicoes/duplicacao/idades/datas) que a geracao forward-only nao ve.
    if config.get("script_revise", True) and len(parts) > 1:
        pre_words = len(full.split())
        # A revisao reenvia o roteiro INTEIRO e pede de volta inteiro -> precisa de
        # MUITO token de saida, senao corta no meio e o fallback <80% descarta tudo.
        rev_max_tokens = max(16000, int(pre_words * 2.2))
        try:
            revised = run_claude_json(
                build_revision_prompt(channel, title, config, canon_block, full),
                build_fn=_validate_revision, model=model,
                timeout_s=timeout_s, attempts=attempts, label="script_writer[revisao]",
                max_tokens=rev_max_tokens,
            )
            rev_words = len(revised.split())
            # Fallback de seguranca: se a revisao encurtou demais (<80%), mantem o pre-revisao.
            if rev_words >= int(pre_words * 0.80):
                print(f"[roteirista] revisao de continuidade OK: {pre_words:,}->{rev_words:,} palavras "
                      f"(contradicoes/duplicacao/datas corrigidas)", flush=True)
                full = _dedup_paragraphs(revised)
            else:
                print(f"[roteirista] AVISO: revisao encurtou demais ({pre_words:,}->{rev_words:,} palavras); "
                      f"mantendo versao pre-revisao", flush=True)
        except Exception as exc:
            print(f"[roteirista] AVISO: revisao de continuidade falhou ({exc}); mantendo pre-revisao", flush=True)

    full = _truncate_to_cap(full)
    final_words = len(full.split())
    # Piso final: o roteiro montado nao pode sair anemico (vídeo de 1/15 da duracao)
    # so porque um ato veio curto e passou despercebido.
    if word_count and final_words < int(word_count * 0.5):
        print(f"[roteirista] AVISO: roteiro final com {final_words:,} palavras < metade do alvo "
              f"({word_count:,}). O video vai sair bem mais curto que o pedido — verifique os "
              f"atos acima (algum veio anemico?).", flush=True)
    print(f"[roteirista] OK (multipass): {len(full):,} chars, {final_words:,} palavras, "
          f"{sum(1 for p in full.split(chr(10) + chr(10)) if p.strip()):,} paragrafos", flush=True)
    return full


def write_script(channel: str, title: str, *, claude_model: str | None = None,
                 timeout_s: int = 600, attempts: int = 3) -> str:
    """Gera o roteiro PT-BR de UM video usando a skill editorial do canal.

    Single-shot por default. Se `config["script_passes"]` for > 1, usa geracao
    MULTI-PASS (ato-a-ato) — necessario pra roteiros longos (~30min) que o single-shot
    do modelo comprime.

    Args:
        channel: slug do canal (ex.: "fatos_mecanicos"). Le `channels/<channel>.json`.
        title: titulo recebido (em PT-BR, formato do canal).
        claude_model: override do modelo Claude (senao usa `config.claude_model` / env).
        timeout_s: timeout HTTP do `run_claude_json`.
        attempts: tentativas com backoff (3 = default seguro).

    Returns:
        string contendo o roteiro pronto pra `voice.build_spec_from_script`.

    Raises:
        FileNotFoundError: config do canal nao existe.
        SkillNotFound: nem a skill do canal nem a default existem.
        ClaudeApiError: a API falhou apos `attempts` tentativas.
    """
    config = _load_channel_config(channel)

    # Multi-pass se o canal pedir (default = single-shot, comportamento atual)
    try:
        passes = int(config.get("script_passes") or 0)
    except (TypeError, ValueError):
        passes = 0
    if passes > 1:
        return _write_script_multipass(channel, title, config, passes,
                                       claude_model=claude_model,
                                       timeout_s=timeout_s, attempts=attempts)

    skill_body, skill_name = _load_skill_for_channel(channel, config)
    model = claude_model or config.get("claude_model")

    print(f"[roteirista] canal={channel} skill={skill_name} modelo={model}", flush=True)
    prompt = build_prompt(channel, title, config, skill_body)

    script = run_claude_json(
        prompt,
        build_fn=_validate_response,
        model=model,
        timeout_s=timeout_s,
        attempts=attempts,
        label="script_writer",
    )

    script = _truncate_to_cap(script)

    print(f"[roteirista] OK: {len(script):,} chars, "
          f"{len(script.split()):,} palavras, "
          f"{sum(1 for p in script.split(chr(10)+chr(10)) if p.strip()):,} paragrafos",
          flush=True)
    return script


if __name__ == "__main__":  # pragma: no cover
    import argparse
    ap = argparse.ArgumentParser(description="Gera roteiro PT-BR a partir de titulo.")
    ap.add_argument("--channel", required=True)
    ap.add_argument("--title", required=True)
    ap.add_argument("--out", type=Path, default=None,
                    help="se passado, grava o roteiro nesse path; senao imprime no stdout")
    ap.add_argument("--claude-model", default=None)
    ap.add_argument("--claude-timeout", type=int, default=600)
    args = ap.parse_args()
    text = write_script(args.channel, args.title,
                        claude_model=args.claude_model,
                        timeout_s=args.claude_timeout)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
        print(f"OK: {args.out}")
    else:
        print(text)
