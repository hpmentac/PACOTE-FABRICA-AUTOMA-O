"""Planejador de overlays: le roteiro+SRT word-level e emite Overlays sincronizados.

Substitui a antiga "passada 1" do Claude (que escrevia roteiro+overlays junto). Agora
o roteiro vem do usuario; este modulo gera SO os overlays via Claude API, com
`trigger_phrase` casado verbatim no SRT.

Saida: lista de Overlay (com trigger_phrase, composition, props, duration_s). O
downstream `overlays.sync_overlays` (overlays.py) sincroniza pelo SRT word-level
exatamente como hoje — zero mudanca downstream.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

try:
    from .claude_api import run_claude_json
    from .overlays import parse_srt, find_phrase_ms
    from .schemas import Overlay, VideoSpec, OVERLAY_COMPOSITIONS
    from .skill_loader import load_skill, SkillNotFound
except ImportError:  # pragma: no cover
    from auto_channel.claude_api import run_claude_json
    from auto_channel.overlays import parse_srt, find_phrase_ms
    from auto_channel.schemas import Overlay, VideoSpec, OVERLAY_COMPOSITIONS
    from auto_channel.skill_loader import load_skill, SkillNotFound


def _skill(name: str) -> str:
    try:
        return load_skill(name)
    except SkillNotFound:
        return ""


# ── Estilo de overlay POR CANAL ───────────────────────────────────────────────
# "explainer" = pack neon do Fatos Mecânicos (Stat/Compare/Process/Title/LowerThird).
# "period"    = pack de ÉPOCA (só PeriodCard: abertura + ato + moral) — drama histórico.
# "none"      = sem overlays (puro cinema).
OVERLAY_STYLE_DEFAULT = "explainer"
OVERLAY_STYLES = ("explainer", "period", "none")
PERIOD_COMPOSITION = "PeriodCard"
PERIOD_VARIANTS = ("open", "act", "moral")
PERIOD_MAX_DEFAULT = 6


def overlay_style(config: dict[str, Any]) -> str:
    """Lê `config.overlays.style` (default 'explainer'). Valor desconhecido cai no default."""
    raw = (config.get("overlays") or {}).get("style")
    s = str(raw or OVERLAY_STYLE_DEFAULT).strip().lower()
    return s if s in OVERLAY_STYLES else OVERLAY_STYLE_DEFAULT


def _suggested_count(duration_s: int) -> tuple[int, int]:
    """Densidade alvo: ~1 a cada 12-18s."""
    lo = max(4, int(duration_s / 18))
    hi = max(lo + 2, int(duration_s / 12))
    return lo, hi


def build_overlay_prompt(spec: VideoSpec, config: dict[str, Any], *,
                         srt_words_compact: str) -> str:
    dur = int(config.get("target_duration_seconds") or 600)
    lo, hi = _suggested_count(dur)
    comps = ", ".join(OVERLAY_COMPOSITIONS)
    return f"""
Voce e o motion-graphics director do canal "{config.get('channel')}". Decida QUAIS
frases do roteiro merecem um grafico animado sobre o footage. Responda apenas JSON.

{_skill('skill-overlay-planner')}

== VIDEO ==
Titulo: {spec.title}
Nicho: {config.get('niche')} / {config.get('sub_niche')}
Duracao alvo: {dur}s
Idioma: {config.get('language', 'pt-BR')}

== DENSIDADE ALVO ==
Entre {lo} e {hi} overlays no total, distribuidos ao longo do video inteiro
(inclusive primeira metade). 1 overlay a cada ~12-18s.

== COMPOSICOES PERMITIDAS ==
{comps}

== ROTEIRO COMPLETO ==
{spec.script_text}

== TRANSCRICAO WORD-LEVEL (apenas para confirmar que sua trigger_phrase aparece) ==
{srt_words_compact}

== SAIDA JSON OBRIGATORIA ==
Retorne exatamente:
{{"overlays": [
  {{"trigger_phrase": "trecho verbatim de 2-5 palavras do roteiro",
    "composition": "StatOverlay",
    "props": {{"value": 38, "unit": "toneladas", "label": "frase curta", "kicker": "Em numeros"}},
    "duration_s": 6}}
]}}

CRITICO: cada trigger_phrase TEM QUE estar literalmente no roteiro acima (substring
contigua, 2-5 palavras). Se voce nao consegue copiar verbatim, NAO emita esse overlay.
Nao invente numeros nem dados que nao apareceram no roteiro.
""".strip()


def _validate_overlays(raw: dict[str, Any]) -> list[dict[str, Any]]:
    items = raw.get("overlays") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        raise ValueError("resposta sem lista 'overlays'")
    out: list[dict[str, Any]] = []
    for ov in items:
        if not isinstance(ov, dict):
            continue
        trig = str(ov.get("trigger_phrase") or "").strip()
        comp = str(ov.get("composition") or "").strip()
        if not trig:
            continue
        if comp not in OVERLAY_COMPOSITIONS:
            continue
        out.append({
            "trigger_phrase": trig,
            "composition": comp,
            "props": ov.get("props") if isinstance(ov.get("props"), dict) else {},
            "duration_s": float(ov.get("duration_s") or 5.0),
        })
    if not out:
        raise ValueError("nenhum overlay valido na resposta")
    return out


def _compact_words(srt_path: Path, max_chars: int = 8000) -> str:
    """Texto cru do SRT em uma linha so (pra economizar tokens no prompt)."""
    entries = parse_srt(srt_path)
    flat = " ".join(text for _, _, text in entries).strip()
    if len(flat) <= max_chars:
        return flat
    head = flat[: max_chars // 2]
    tail = flat[-max_chars // 2 :]
    return f"{head} ... [{len(flat) - max_chars} chars cortados] ... {tail}"


def plan_overlays(
    spec: VideoSpec,
    run_dir: Path,
    config: dict[str, Any],
    *,
    claude_model: str | None = None,
    timeout_s: int = 600,
    attempts: int = 3,
) -> list[Overlay]:
    """Gera overlays via Claude API. Cada overlay e validado: descarta os sem
    ancora confiavel no SRT word-level (find_phrase_ms retorna None)."""
    if not spec.srt_file:
        print("[overlays] sem SRT word-level; pulando overlay planning.", flush=True)
        return []
    srt_path = run_dir / spec.srt_file
    if not srt_path.exists():
        print(f"[overlays] SRT nao encontrado em {srt_path}; pulando.", flush=True)
        return []

    srt_words_compact = _compact_words(srt_path)
    prompt = build_overlay_prompt(spec, config, srt_words_compact=srt_words_compact)
    model = claude_model or config.get("claude_model")

    raw_overlays = run_claude_json(
        prompt,
        build_fn=_validate_overlays,
        model=model,
        timeout_s=timeout_s,
        attempts=attempts,
        label="overlay_planner",
    )

    # Validacao final: cada trigger_phrase tem que casar no SRT (dry-run).
    entries = parse_srt(srt_path)
    confirmed: list[Overlay] = []
    dropped: list[str] = []
    for raw in raw_overlays:
        ms = find_phrase_ms(entries, raw["trigger_phrase"])
        if ms is None:
            dropped.append(raw["trigger_phrase"])
            continue
        confirmed.append(Overlay(
            trigger_phrase=raw["trigger_phrase"],
            composition=raw["composition"],
            props=raw.get("props") or {},
            duration_s=float(raw.get("duration_s") or 5.0),
        ))

    if dropped:
        print(f"[overlays] {len(dropped)} sem ancora confiavel; descartados: "
              f"{json.dumps(dropped[:5], ensure_ascii=False)}", flush=True)
    print(f"[overlays] {len(confirmed)} overlay(s) planejado(s) e validado(s) no SRT", flush=True)
    return confirmed


# ══════════════════════════════════════════════════════════════════════════════
# PACK DE ÉPOCA (drama histórico) — só PeriodCard: abertura + ato + moral.
# Rede de segurança: o validador SÓ deixa passar PeriodCard com variante válida,
# capado em N. Nenhum stat/processo/comparação sobrevive, por construção.
# ══════════════════════════════════════════════════════════════════════════════
def _validate_period_overlays(raw: dict[str, Any], *, max_count: int = PERIOD_MAX_DEFAULT) -> list[dict[str, Any]]:
    items = raw.get("overlays") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        raise ValueError("resposta sem lista 'overlays'")
    out: list[dict[str, Any]] = []
    for ov in items:
        if not isinstance(ov, dict):
            continue
        trig = str(ov.get("trigger_phrase") or "").strip()
        props = dict(ov.get("props") or {})
        variant = str(props.get("variant") or ov.get("variant") or "").strip().lower()
        if not trig:
            continue
        if variant not in PERIOD_VARIANTS:      # descarta stat/processo/qualquer não-época
            continue
        props["variant"] = variant
        out.append({
            "trigger_phrase": trig,
            "composition": PERIOD_COMPOSITION,  # FORÇA PeriodCard, ignora label errado do Claude
            "props": props,
            "duration_s": float(ov.get("duration_s") or 6.0),
        })
    if not out:
        raise ValueError("nenhum PeriodCard valido na resposta")
    # abertura primeiro, moral por último — sync reordena por tempo, mas ajuda o cap a
    # nunca cortar fora a cartela de abertura.
    order = {"open": 0, "act": 1, "moral": 2}
    out.sort(key=lambda o: order.get(o["props"]["variant"], 1))
    return out[:max_count]


def build_period_overlay_prompt(spec: VideoSpec, config: dict[str, Any], *,
                                srt_words_compact: str, max_count: int) -> str:
    dur = int(config.get("target_duration_seconds") or 1800)
    style_card = ((config.get("visual_director") or {}).get("style_card")
                  or "drama histórico cinematográfico à luz de vela")
    return f"""
Você é o diretor de CARTELAS de um drama histórico cinematográfico (estilo Storyland).
ISTO NÃO É UM VÍDEO DE EXPLICAÇÃO. É um filme sombrio e contemplativo. Responda apenas JSON.

REGRAS DE OURO (inquebráveis):
- Use SOMENTE a composição "PeriodCard". NADA de números, estatísticas, contagens,
  processos passo-a-passo, gráficos de barra ou comparações. Isso destruiria o tom.
- No MÁXIMO {max_count} cartelas no vídeo INTEIRO ({dur}s). Menos é mais.
- Cada cartela é sóbria, tipográfica, à luz de vela. Sem HUD, sem tecnologia, sem emoji.

ESTRUTURA (é isto e só isto):
- 1 cartela variant="open": ABERTURA. title = nome curto do episódio/história;
  subtitle = ano + local (ex: "Vale do Paraíba, 1888"); kicker = nome do canal.
- 1 a {max(1, max_count - 2)} cartela(s) variant="act": VIRADAS grandes da história
  (novo ato/capítulo). title = nome curto e evocativo do ato; subtitle opcional.
- 1 cartela variant="moral": FECHO. title = a frase-provérbio moral do desfecho
  (ex: "a terra devolve o que nela é enterrado"). Sem kicker.

== VÍDEO ==
Título: {spec.title}
Estilo visual: {style_card}
Idioma: {config.get('language', 'pt-BR')}

== ROTEIRO COMPLETO ==
{spec.script_text}

== TRANSCRIÇÃO WORD-LEVEL (só para confirmar que sua trigger_phrase existe) ==
{srt_words_compact}

== SAÍDA JSON OBRIGATÓRIA ==
{{"overlays": [
  {{"trigger_phrase": "trecho verbatim de 2-5 palavras do roteiro onde a cartela entra",
    "composition": "PeriodCard",
    "props": {{"variant": "open", "title": "A Ceia de Natal",
                "subtitle": "Vale do Paraíba, 1888", "kicker": "Ecos da Senzala"}},
    "duration_s": 6}}
]}}

CRÍTICO: cada trigger_phrase TEM QUE estar literalmente no roteiro (substring contígua,
2-5 palavras). Se não conseguir copiar verbatim, NÃO emita essa cartela.
""".strip()


def plan_period_overlays(
    spec: VideoSpec,
    run_dir: Path,
    config: dict[str, Any],
    *,
    claude_model: str | None = None,
    timeout_s: int = 600,
    attempts: int = 3,
) -> list[Overlay]:
    """Planner de ÉPOCA: emite só PeriodCard (abertura + ato + moral), capado em N."""
    if not spec.srt_file:
        print("[overlays] sem SRT word-level; pulando planner de época.", flush=True)
        return []
    srt_path = run_dir / spec.srt_file
    if not srt_path.exists():
        print(f"[overlays] SRT nao encontrado em {srt_path}; pulando.", flush=True)
        return []

    max_count = int((config.get("overlays") or {}).get("max_count") or PERIOD_MAX_DEFAULT)
    srt_words_compact = _compact_words(srt_path)
    prompt = build_period_overlay_prompt(
        spec, config, srt_words_compact=srt_words_compact, max_count=max_count)
    model = claude_model or config.get("claude_model")

    raw_overlays = run_claude_json(
        prompt,
        build_fn=lambda raw: _validate_period_overlays(raw, max_count=max_count),
        model=model,
        timeout_s=timeout_s,
        attempts=attempts,
        label="period_overlay_planner",
    )

    entries = parse_srt(srt_path)
    confirmed: list[Overlay] = []
    dropped: list[str] = []
    for raw in raw_overlays:
        ms = find_phrase_ms(entries, raw["trigger_phrase"])
        if ms is None:
            dropped.append(raw["trigger_phrase"])
            continue
        confirmed.append(Overlay(
            trigger_phrase=raw["trigger_phrase"],
            composition=raw["composition"],
            props=raw.get("props") or {},
            duration_s=float(raw.get("duration_s") or 6.0),
        ))
    if dropped:
        print(f"[overlays] {len(dropped)} cartela(s) sem ancora; descartadas: "
              f"{json.dumps(dropped[:5], ensure_ascii=False)}", flush=True)
    print(f"[overlays] {len(confirmed)} cartela(s) de epoca planejada(s) e validada(s)", flush=True)
    return confirmed


def plan_overlays_auto(
    spec: VideoSpec,
    run_dir: Path,
    config: dict[str, Any],
    *,
    claude_model: str | None = None,
    timeout_s: int = 600,
    attempts: int = 3,
) -> list[Overlay]:
    """Dispatcher POR CANAL: escolhe o pack de overlay conforme `config.overlays.style`."""
    style = overlay_style(config)
    if style == "none":
        print("[overlays] overlays.style='none' — pulando (puro cinema).", flush=True)
        return []
    planner = plan_period_overlays if style == "period" else plan_overlays
    print(f"[overlays] style='{style}'", flush=True)
    return planner(
        spec, run_dir, config,
        claude_model=claude_model, timeout_s=timeout_s, attempts=attempts,
    )
