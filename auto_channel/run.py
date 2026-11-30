from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

# Windows redirected stdout can default to cp1252 and garble unicode.
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from auto_channel.env_loader import ensure_env_loaded
    ensure_env_loaded(verbose=True)
    from auto_channel.visual_director import plan_visual_director
    from auto_channel.plan_overlays import plan_overlays_auto
    from auto_channel.schemas import save_spec, slugify, load_spec
    from auto_channel.visual_audit import audit_spec, format_audit
    from auto_channel.authenticity_audit import audit_authenticity, format_authenticity_audit
    from auto_channel.voice import synthesize, build_spec_from_script
    from auto_channel.broll import resolve_broll
    from auto_channel.editor import assemble
    from auto_channel import script_writer
    from auto_channel.real_images.resolve import resolve_real
    from auto_channel.real_images.bank import abrir_banco_real
    from auto_channel.media_gate import cobrir_cenas_sem_midia, missing_media_beats
else:
    from .env_loader import ensure_env_loaded
    ensure_env_loaded(verbose=True)
    from .visual_director import plan_visual_director
    from .plan_overlays import plan_overlays_auto
    from .schemas import save_spec, slugify, load_spec
    from .visual_audit import audit_spec, format_audit
    from .authenticity_audit import audit_authenticity, format_authenticity_audit
    from .voice import synthesize, build_spec_from_script
    from .broll import resolve_broll
    from .editor import assemble
    from . import script_writer
    from .real_images.resolve import resolve_real
    from .real_images.bank import abrir_banco_real
    from .media_gate import cobrir_cenas_sem_midia, missing_media_beats

HERE = Path(__file__).resolve().parent


def _load_env_file() -> None:
    """Compat: delega pro env_loader (FONTE UNICA de precedencia de .env).

    Antes este era um 2o parser de .env com regras sutilmente diferentes do
    env_loader (este exigia val nao-vazio; o env_loader aceita vazio) — duas
    fontes de verdade que um dia divergiriam. Agora so chama o env_loader."""
    try:
        from auto_channel.env_loader import ensure_env_loaded
    except ImportError:
        from .env_loader import ensure_env_loaded
    ensure_env_loaded()


def load_channel_config(channel: str) -> dict:
    path = HERE / "channels" / f"{channel}.json"
    if not path.exists():
        raise SystemExit(f"ERRO: config nao encontrada: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


# Mapa do painel -> caminho real dentro do JSON do canal. O painel usa nomes
# planos; o JSON e aninhado. Manter os dois lados aqui evita espalhar o
# conhecimento do formato por todo o pipeline.
#
# "quality" e "cut_seconds" saíram daqui (e do render-manifest.json) na
# revisao final de 2026-08-04: zero consumidor real. "quality" so e lido por
# flow_runner.py (options.quality), alcancavel apenas com flow.provider=
# playwright_local -- todos os 9 canais reais usam dp_desktop (flow_runner_dp.py,
# que nunca menciona quality). "cut_seconds" nunca foi lido por editor.py, que
# so consome editor.motion e editor.keep_temp. Publicar um controle que
# sabidamente nao faz nada era o mesmo defeito que esta feature existe pra
# consertar. Voltam pro mapa (e pro manifesto) no dia em que ganharem
# consumidor de verdade.
#
# "real_upscale_abaixo_de" saiu na mudanca de contrato de 2026-08-13 (real_images
# passou a enquadrar por CABER, nunca recorta -- ver real_images/framing.py):
# o piso de pixels da FONTE virou redundante com a escala que o proprio
# preparar() calcula pra decidir o upscale, substituido por
# "real_upscale_acima_de" (teto de ESCALA, nao de pixel).
_RENDER_PATHS = {
    "subtitle_words_per_line": ("subtitle", "words_per_line"),
    "subtitle_burn_in": ("subtitle", "burn_in"),
    "flow_budget": ("flow_budget",),
    "vd_workers": ("visual_director", "max_workers"),
    "real_min_lado_maior": ("real_images", "min_lado_maior"),
    "real_upscale_acima_de": ("real_images", "upscale_acima_de"),
    "real_upscale_modelo": ("real_images", "upscale_modelo"),
    "real_realesrgan_dir": ("real_images", "realesrgan_dir"),
    # Chaves de PRIMEIRO NIVEL: nao sao knobs finais, sao a entrada do
    # aplicar_estilo_edicao logo abaixo, que as traduz nos knobs reais.
    "estilo_edicao": ("estilo_edicao",),
    "limpar_marca_dagua": ("limpar_marca_dagua",),
}


def merge_render_overrides(config: dict, overrides: dict | None) -> dict:
    """Aplica os ajustes do Syntax POR CIMA do channels/<slug>.json.

    Ordem: payload.render > channels/<slug>.json > default do codigo. O JSON
    segue valendo como camada de baixo, entao ligar isto nao muda canal nenhum
    ate alguem mexer no painel.

    Chave desconhecida e IGNORADA em silencio: o Syntax pode ser mais novo que
    esta automacao, e derrubar o job por causa de um knob a mais seria trocar um
    ajuste que nao pegou por um video que nao sai.
    """
    if not overrides:
        return config
    out = dict(config)
    for key, valor in overrides.items():
        caminho = _RENDER_PATHS.get(key)
        if not caminho:
            continue
        alvo = out
        for parte in caminho[:-1]:
            atual = alvo.get(parte)
            alvo[parte] = dict(atual) if isinstance(atual, dict) else {}
            alvo = alvo[parte]
        alvo[caminho[-1]] = valor
    return out


_ESTILOS_EDICAO = ("do_canal", "ia_total", "documentario")


def _dict_de(valor) -> dict:
    """Copia rasa de um bloco de config, tolerando ausente e lixo.

    Config vem de JSON escrito a mao e de payload de rede: `media_mix` pode
    chegar como lista, string ou None. `dict(lista)` levantaria e derrubaria o
    job por causa de um ajuste de painel -- o mesmo motivo pelo qual
    `merge_render_overrides` ignora chave desconhecida em silencio.
    """
    return dict(valor) if isinstance(valor, dict) else {}


def _num(valor) -> float:
    """Fatia do media_mix como numero, tolerando ausente e lixo.

    Mesma postura do `_media_mix` do visual_director, que tambem le cada fatia
    dentro de try/except: o mix vem de JSON escrito a mao, entao "0.7" (string)
    e None sao entradas plausiveis e nenhuma delas pode derrubar o job.
    """
    try:
        return float(valor)
    except (TypeError, ValueError):
        return 0.0


def aplicar_estilo_edicao(config: dict) -> dict:
    """Expande `estilo_edicao` do painel do Syntax nos knobs que o pipeline le.

    O painel NAO tem estado "ausente": `resolveRenderSettings` emite todo
    controle do manifesto, sempre, caindo no default. Por isso o default e
    `do_canal`, que NAO ESCREVE NADA -- sem ele, o primeiro disparo de um canal
    documentario (when_nations_end) apagaria o modo dele sem erro nem log.

    Valor desconhecido tambem cai em `do_canal`: um Syntax mais novo pode mandar
    um estilo que esta automacao ainda nao conhece, e nao escrever nada e sempre
    recuperavel.

    `estilo_edicao`/`limpar_marca_dagua` ficam no config depois de expandidos.
    Ninguem os le adiante; sao mantidos de proposito, pra aparecerem no dump de
    config quando alguem for entender por que um video saiu do jeito que saiu.
    """
    if not isinstance(config, dict):
        return config
    estilo = str(config.get("estilo_edicao") or "do_canal").strip().lower()
    if estilo not in _ESTILOS_EDICAO or estilo == "do_canal":
        return config

    out = dict(config)
    vd = _dict_de(out.get("visual_director"))
    mix = _dict_de(vd.get("media_mix"))
    real = _dict_de(out.get("real_images"))
    wc = _dict_de(real.get("watermark_cleanup"))

    if estilo == "documentario":
        out["flow_budget"] = 0
        vd["real_em_todos"] = True
        vd["real_kinds"] = ["pessoa", "evento", "lugar", "objeto"]
        mix = {"stock": 0, "real": 1, "still": 0, "flow": 0}
        real["vision_enabled"] = True
        real["source_order"] = ["getty", "wikimedia", "yandex"]
        wc["enabled"] = bool(out.get("limpar_marca_dagua", False))
    else:  # ia_total
        vd["real_em_todos"] = False
        mix["stock"] = 0
        mix["real"] = 0
        still = max(0.0, _num(mix.get("still")))
        flow = max(0.0, _num(mix.get("flow")))
        generated = still + flow
        # Um canal que veio do modo de acervo costuma ter still=0. Manter esse
        # zero o transformaria em 100% Veo e removeria a fonte de imagem parada.
        if still <= 0:
            still, flow, generated = 0.85, 0.15, 1.0
        mix["still"] = still / generated
        mix["flow"] = flow / generated
        wc["enabled"] = False

    real["watermark_cleanup"] = wc

    vd["media_mix"] = mix
    out["visual_director"] = vd
    out["real_images"] = real
    return out


def _preparar_sessao_visao(config: dict, script_file=None):
    """Valida e cria a unica sessao visual antes de qualquer gasto com TTS.

    Gemini continua disponivel para canais que o declaram explicitamente. Nesse
    caso, e somente nele, a sessao do Syntax e recuperada do sidecar do roteiro.
    """
    try:
        from auto_channel.real_images.vision_transport import (
            VisionConfigurationError,
            criar_sessao_visao,
            visao_necessaria,
        )
    except ImportError:
        from .real_images.vision_transport import (
            VisionConfigurationError,
            criar_sessao_visao,
            visao_necessaria,
        )

    if not visao_necessaria(config):
        return None

    real_bruto = config.get("real_images") if isinstance(config, dict) else None
    real = real_bruto if isinstance(real_bruto, dict) else {}
    transporte = str(real.get("vision_transporte") or "openai").strip().lower()
    if transporte == "gemini" and not isinstance(real.get("sessao"), dict):
        try:
            from auto_channel.supabase_settings import resolve_sessao_syntax
        except ImportError:
            from .supabase_settings import resolve_sessao_syntax
        try:
            sessao = resolve_sessao_syntax(str(script_file) if script_file else None)
        except Exception:  # noqa: BLE001 - a validacao abaixo produz erro seguro
            sessao = None
        if sessao:
            config.setdefault("real_images", {})["sessao"] = sessao

    try:
        return criar_sessao_visao(config)
    except VisionConfigurationError as exc:
        raise SystemExit(f"ERRO: {exc}") from exc


def _formatar_consumo_visao(snapshot: dict) -> str:
    """Formata somente contadores e categoria fixa; nunca serializa a sessao."""
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    chamadas = snapshot.get("chamadas")
    chamadas = chamadas if isinstance(chamadas, dict) else {}

    def inteiro(chave: str) -> int:
        valor = chamadas.get(chave, 0)
        return valor if isinstance(valor, int) and valor >= 0 else 0

    total = snapshot.get("total", 0)
    if not isinstance(total, int) or total < 0:
        total = sum(inteiro(chave) for chave in ("identidade", "marca", "edicao"))
    circuito = "aberto" if snapshot.get("circuito") == "aberto" else "fechado"
    linha = (
        "  Visao Luna: "
        f"{inteiro('identidade')} identidade; "
        f"{inteiro('marca')} marca; "
        f"{inteiro('edicao')} edicao; "
        f"total {total}; circuito {circuito}"
    )
    falhas = snapshot.get("falhas_locais")
    falhas = falhas if isinstance(falhas, dict) else {}
    permitidas = ("image_policy", "invalid_image")
    itens_falha = [
        f"{categoria}={falhas[categoria]}"
        for categoria in permitidas
        if isinstance(falhas.get(categoria), int) and falhas[categoria] > 0
    ]
    if itens_falha:
        linha += "; falhas locais " + ",".join(itens_falha)
    if circuito == "aberto":
        status = snapshot.get("status")
        status_seguro = str(status) if isinstance(status, int) else "rede"
        categoria = str(snapshot.get("categoria") or "transport_error")
        if not all(char.isalnum() or char == "_" for char in categoria):
            categoria = "transport_error"
        linha += f"; status={status_seguro} {categoria}"
    return linha + "."


def _run_dir(output_root: Path, title: str) -> Path:
    stamp = time.strftime("%Y%m%d_%H%M%S")
    return output_root / f"{stamp}_{slugify(title, 'video')[:40]}"


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="auto_channel - gera 1 video no estilo de um canal.")
    ap.add_argument("--channel", required=True, help="slug da config em channels/<slug>.json")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--script-file", type=Path, default=None,
                     help="arquivo .txt com a narracao pronta (PT-BR). Substitui o roteiro gerado.")
    src.add_argument("--title", default=None,
                     help="TITULO em PT-BR. Aciona o Roteirista IA (Claude API + skill do canal) "
                          "que gera o roteiro a partir do titulo. Mutuamente exclusivo com --script-file.")
    ap.add_argument("--from-spec", default=None,
                    help="reusa um spec.json ja gerado")
    ap.add_argument("--dry-run", action="store_true", help="so roteiro + spec + plano de B-roll")
    ap.add_argument("--output-root", type=Path, default=HERE / "runs")
    ap.add_argument("--claude-model", default=None, help="override do modelo")
    ap.add_argument("--claude-timeout", type=int, default=600)
    ap.add_argument("--no-broll", action="store_true", help="pula download de B-roll")
    ap.add_argument("--no-subtitles", action="store_true", help="nao queima legenda SRT no video")
    ap.add_argument("--no-flow", action="store_true", help="nao gera cenas no Google Flow")
    ap.add_argument("--no-overlays", action="store_true", help="nao renderiza overlays Remotion")
    ap.add_argument("--no-motion", action="store_true",
                    help="desliga motion (ken-burns / push-in / pan) nos shots still")
    ap.add_argument("--no-visual-plan", action="store_true", help="pula o planejador visual")
    ap.add_argument("--replan", action="store_true", help="forca refazer o plano visual")
    ap.add_argument("--gate-images", action="store_true",
                    help="gera so imagens e para para revisao antes do Veo")
    ap.add_argument("--gate-visual-plan", action="store_true",
                    help="para apos Visual Director + visual_audit.json, antes de B-roll/Flow")
    ap.add_argument("--allow-partial-flow", action="store_true",
                    help="monta o video mesmo se o Flow falhou em massa (desliga o gate "
                         "anti video-lixo). Use so se quiser um video parcial de proposito.")
    ap.add_argument("--keep-temp", action="store_true",
                    help="nao apaga _edit/ (shots full-res) apos montar — util pra debug.")
    ap.add_argument("--target-duration", type=int, default=None,
                    help="override de target_duration_seconds do canal (segundos).")
    ap.add_argument("--quality", default=None, choices=["720p", "1080p"],
                    help="override de flow.quality do canal.")
    ap.add_argument("--aspect", default=None, choices=["16:9", "9:16", "1:1"],
                    help="override de format (aspecto) do canal.")
    ap.add_argument("--flow-budget", type=int, default=None,
                    help="override de flow_budget do canal (teto de clipes Veo).")
    return ap


def _flow_budget_for(config: dict, *, lean: bool, dur: int) -> int | None:
    # Pedido do usuario (2026-09-25): NUNCA Veo — todo video sai so com imagens
    # (still + Ken Burns). Ignora flow_budget do canal e override do Syntax.
    return 0


def _visual_image_budget_from_config(config: dict) -> int | None:
    raw = (config.get("visual_director") or {}).get("unique_image_budget")
    if raw is None:
        raw = (config.get("visual_director") or {}).get("max_unique_images")
    if raw is None:
        return None
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return None


def _vd_max_workers_from_config(config: dict) -> int:
    """Le visual_director.max_workers do config (chave que merge_render_overrides escreve
    quando o painel manda vd_workers). plan_visual_director() NUNCA olha o config sozinha
    para este valor -- recebe por parametro nomeado com default 8 -- entao sem este helper
    no call site o slider "Lotes de imagem em paralelo" mexeria em nada, sem erro.

    Ausente ou invalido cai no MESMO default (8) que plan_visual_director ja usava antes
    do manifesto existir -- canal sem o bloco visual_director.max_workers se comporta
    identico a antes.
    """
    raw = (config.get("visual_director") or {}).get("max_workers")
    if raw is None:
        return 8
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return 8


def _real_bank_root(cfg_real: dict) -> Path:
    """Onde o banco de fotos reais compartilhado (`AssetBank`, ver
    real_images/bank.py) mora nesta máquina. `real_images.bank_dir` (config)
    sobrepõe o default -- mesma ideia do banco irmão de material GERADO
    (asset_bank "bank/"), que já é configurável por path; o daqui era
    hardcoded dentro do pacote (item 3 da revisão final: sqlite + WAL + JPEGs
    baixados dentro do working tree do git, sem entrada no .gitignore).
    Ausente/inválido cai no MESMO caminho de sempre -- nenhum canal muda de
    comportamento sem alguém configurar `bank_dir`."""
    default = Path(__file__).resolve().parent / "_real_bank"
    if not isinstance(cfg_real, dict):
        return default
    bank_dir = cfg_real.get("bank_dir")
    return Path(bank_dir) if bank_dir else default


def _write_visual_audit_for_config(spec, run_dir: Path, config: dict,
                                   real_stats: dict | None = None) -> dict:
    # Ate a Tarefa 7 (4 rodadas), este ponto tentava PRESERVAR o bloco real_*
    # entre escritas lendo o visual_audit.json anterior -- e cada regra nova
    # tapava um caso e abria outro (retomada, canal desligado, degradacao
    # total, --replan mantendo real). Raiz: a distribuicao de kind no spec
    # sozinha nao distingue "mesmo trabalho, mais adiante" de "beats
    # diferentes, mesmo kind", e nenhum booleano a mais resolve isso porque a
    # informacao nao estava la. Agora esta: cada beat carrega a propria
    # procedencia (real_fonte/real_url_origem/real_licenca/real_degradado,
    # gravados por resolve_real), entao audit_spec() e funcao pura do spec --
    # sem ler arquivo anterior, sem caso especial de retomada.
    audit = audit_spec(spec, image_budget=_visual_image_budget_from_config(config),
                       real_stats=real_stats)
    path = run_dir / "visual_audit.json"
    payload = json.dumps(audit, ensure_ascii=False, indent=2)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, path)
    print("[2bd] Auditoria visual salva em visual_audit.json")
    for line in format_audit(audit).splitlines()[2:]:
        print(f"  {line}")
    return audit


def _write_authenticity_audit_for_config(spec, run_dir: Path, config: dict, visual_audit: dict) -> dict:
    audit = audit_authenticity(spec, config, visual_audit)
    path = run_dir / "authenticity_audit.json"
    payload = json.dumps(audit, ensure_ascii=False, indent=2)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, path)
    print("[2be] Auditoria de autenticidade salva em authenticity_audit.json")
    for line in format_authenticity_audit(audit).splitlines()[2:]:
        print(f"  {line}")
    return audit


def _enforce_visual_budget_gate(audit: dict, config: dict) -> None:
    vdcfg = config.get("visual_director") or {}
    if not bool(vdcfg.get("enforce_image_budget", False)):
        return
    if audit.get("image_budget_status") != "over":
        return
    estimated = int(audit.get("estimated_nano_banana_images") or 0)
    budget = int(audit.get("image_budget") or 0)
    over_by = int(audit.get("image_budget_over_by") or 0)
    raise SystemExit(
        "[ERRO] Orcamento visual estourado: "
        f"{estimated}/{budget} imagens Nano Banana (+{over_by}). "
        "Abortei antes do Flow para nao gastar tempo/DP com um plano caro demais. "
        "Rode com --replan apos ajustar reuse_key/clip_ref ou desative "
        "visual_director.enforce_image_budget se quiser forcar."
    )


def _flow_pending_beats(spec) -> list:
    return [
        b for b in spec.beats
        if b.kind in ("flow", "still")
        and getattr(b, "clip_ref", None) is None
        and not (b.clip_file and Path(b.clip_file).exists())
    ]


def _run_visual_planning(args, spec, run_dir: Path, config: dict) -> None:
    already_planned = bool(spec.visual_entities) or any(
        b.kind in ("flow", "still") or b.image_prompt for b in spec.beats
    )
    if args.no_visual_plan:
        print("[2bc] Planejador visual pulado (--no-visual-plan); beats ficam stock generico.")
        return
    if already_planned and not args.replan:
        planejadas = sum(1 for b in spec.beats if b.kind in ("flow", "still") or b.image_prompt)
        print(f"[2bc] Plano visual ja existe ({len(spec.visual_entities)} entidades, "
              f"{planejadas} planos); pulando (use --replan p/ refazer).")
        audit = _write_visual_audit_for_config(spec, run_dir, config)
        _write_authenticity_audit_for_config(spec, run_dir, config, audit)
        _enforce_visual_budget_gate(audit, config)
        return

    dur = int(config.get("target_duration_seconds", 600))
    lean = config.get("lean_mode")
    if lean is None:
        lean = dur > 600
    flow_budget = _flow_budget_for(config, lean=bool(lean), dur=dur)

    srt_veo_path = run_dir / spec.srt_veo_file if spec.srt_veo_file else None
    if srt_veo_path is None or not srt_veo_path.exists():
        raise SystemExit(
            "ERRO: SRT VEO ausente. O Visual Director precisa de blocos timed do Dark Planner. "
            "Verifique se a sintese gerou narracao.veo.srt (single-chunk TTS)."
        )
    modo = f" (teto {flow_budget} Veo)" if flow_budget is not None else ""
    print(f"[2bc] Visual Director montando blocos por SRT VEO{modo}...", flush=True)
    # SRT de LEGENDA: e dele que sai o ritmo (fim de frase), nao do VEO (8s fixos).
    srt_legenda_path = run_dir / spec.srt_file if spec.srt_file else None
    srt_legenda_text = (
        srt_legenda_path.read_text(encoding="utf-8")
        if srt_legenda_path and srt_legenda_path.exists() else None
    )
    if srt_legenda_text is None:
        print("  [2bc] AVISO: SRT de legenda ausente -> cadencia fica a do VEO (~8s "
              "por imagem). O video funciona, mas sai monotono.", flush=True)
    stats = plan_visual_director(
        spec, config, srt_veo_path.read_text(encoding="utf-8"),
        srt_legenda_text=srt_legenda_text,
        claude_model=args.claude_model,
        timeout_s=args.claude_timeout,
        cwd=HERE.parent,
        flow_budget=flow_budget,
        max_workers=_vd_max_workers_from_config(config),
    )
    save_spec(spec, run_dir / "spec.json")
    msg = (f"  Visual Director: {stats['shots']} blocos em {stats['batches']} lote(s) "
           f"(media {stats['avg_dur_s']}s)  |  "
           f"{stats['flow']} flow + {stats['still']} still + {stats['stock']} stock  |  "
           f"{stats['entities']} entidades  |  teto Veo {stats['flow_cap']}")
    if stats.get("capped_to_still"):
        msg += f"  |  {stats['capped_to_still']} flow->still"
    print(msg)
    audit = _write_visual_audit_for_config(spec, run_dir, config)
    _write_authenticity_audit_for_config(spec, run_dir, config, audit)
    _enforce_visual_budget_gate(audit, config)


def _parse_top_level(argv: list[str] | None) -> tuple[str, list[str]]:
    """Subcomando 'setup' vs default 'run'. Preserva o CLI antigo
    (`python -m auto_channel.run --channel X --script-file Y.txt` continua valido).
    """
    raw = list(argv) if argv is not None else list(sys.argv[1:])
    if raw and raw[0] == "setup":
        return "setup", raw[1:]
    return "run", raw


def _render_do_meta(args) -> dict | None:
    """Le o bloco `render` do `.syntax_meta.json` irmao do --script-file.

    O sidecar e o mesmo que ja carrega pipeline_item_id e title. Aqui SO o
    `render` e lido: o `payload` aninhado tem JWT vivo e nao pode sair daqui.

    Ausencia e normal (job enfileirado fora do Syntax) -> None, sem log.
    """
    script = getattr(args, "script_file", None)
    if not script:
        return None
    meta_path = Path(str(script)).with_suffix("")
    meta_path = meta_path.with_name(meta_path.name + ".syntax_meta.json")
    try:
        with open(meta_path, "r", encoding="utf-8") as fh:
            bloco = json.load(fh).get("render")
    except (OSError, ValueError):
        return None
    return bloco if isinstance(bloco, dict) else None


def machine_render_overrides() -> dict:
    """Bloco `fabrica` de RENDER_MACHINE_JSON, injetado no ambiente pelo Syntax.

    Sao os ajustes que dependem do HARDWARE desta maquina — nao viajam no
    payload de proposito: a placa do socio nao e a mesma. A variavel carrega o
    mapa de TODAS as automacoes; cada robo pega so a sua chave.

    Ausente, quebrada ou sem a chave `fabrica` -> {} (segue com os defaults).
    """
    cru = os.environ.get("RENDER_MACHINE_JSON")
    if not cru:
        return {}
    try:
        mapa = json.loads(cru)
    except ValueError:
        return {}
    bloco = mapa.get("fabrica") if isinstance(mapa, dict) else None
    return bloco if isinstance(bloco, dict) else {}


def main(argv: list[str] | None = None) -> int:
    _load_env_file()
    cmd, rest = _parse_top_level(argv)
    if cmd == "setup":
        sp = argparse.ArgumentParser(prog="auto_channel setup",
                                     description="Intake interativo de canal (7 perguntas).")
        sp.add_argument("--channel", required=True, help="slug do canal (vira channels/<slug>.json)")
        sp_args = sp.parse_args(rest)
        try:
            from auto_channel.setup_wizard import run_setup
        except ImportError:
            from .setup_wizard import run_setup
        run_setup(sp_args.channel, HERE / "channels")
        return 0

    args = _build_parser().parse_args(rest)
    # Camadas, da mais fraca pra mais forte: default do codigo < channels/<slug>.json
    # < maquina (hardware local, RENDER_MACHINE_JSON) < payload (conteudo, escolha
    # do canal por video). O payload continua ganhando por ultimo.
    config = merge_render_overrides(load_channel_config(args.channel), machine_render_overrides())
    config = merge_render_overrides(config, _render_do_meta(args))
    # Depois dos DOIS merges: o estilo e a camada mais forte e precisa ver o
    # config ja com maquina e payload aplicados.
    config = aplicar_estilo_edicao(config)
    if args.no_subtitles:
        config.setdefault("subtitle", {})["burn_in"] = False
    # UI/CLI overrides — escrevem no config carregado em runtime (NAO persistem em disco).
    # Espelham o que a BatchNewView promete: aspect, quality, target_duration, flow_budget, motion.
    if args.target_duration is not None:
        if args.target_duration <= 0:
            raise SystemExit("ERRO: --target-duration deve ser > 0.")
        config["target_duration_seconds"] = int(args.target_duration)
    if args.quality is not None:
        config.setdefault("flow", {})["quality"] = args.quality
    if args.aspect is not None:
        config["format"] = args.aspect
    if args.flow_budget is not None:
        if args.flow_budget < 0:
            raise SystemExit("ERRO: --flow-budget nao pode ser negativo.")
        config["flow_budget"] = int(args.flow_budget)
    if args.no_motion:
        config.setdefault("editor", {})["motion"] = False
    if getattr(args, "keep_temp", False):
        config.setdefault("editor", {})["keep_temp"] = True

    if args.from_spec:
        from_spec = Path(args.from_spec)
        if not from_spec.exists():
            raise SystemExit(f"ERRO: --from-spec nao encontrado: {from_spec}")
        print(f"[1/5] Reusando spec existente: {from_spec}", flush=True)
        spec = load_spec(from_spec)
        run_dir = from_spec.parent
    elif args.title:
        # Roteirista IA: gera o roteiro a partir do titulo + skill do canal.
        title = str(args.title).strip()
        if not title:
            raise SystemExit("ERRO: --title nao pode ser vazio.")
        print(f"[1/5] Gerando roteiro via Claude (titulo='{title}', canal={args.channel})...",
              flush=True)
        script_text = script_writer.write_script(
            args.channel, title,
            claude_model=args.claude_model,
            timeout_s=args.claude_timeout,
        )
        spec = build_spec_from_script(script_text, config, title=title)
        run_dir = _run_dir(args.output_root, spec.title)
        run_dir.mkdir(parents=True, exist_ok=True)
        # Grava o roteiro gerado (sobrescreve qualquer roteiro.txt eventual)
        (run_dir / "roteiro.txt").write_text(spec.script_text, encoding="utf-8")
        save_spec(spec, run_dir / "spec.json")
    else:
        if not args.script_file:
            raise SystemExit(
                "ERRO: informe --script-file <path.txt> com a narracao pronta, "
                "OU --title \"...\" para gerar via Claude, "
                "OU --from-spec para reusar um spec.json."
            )
        script_path = Path(args.script_file)
        if not script_path.exists():
            raise SystemExit(f"ERRO: --script-file nao encontrado: {script_path}")
        print(f"[1/5] Carregando roteiro do usuario: {script_path}", flush=True)
        script_text = script_path.read_text(encoding="utf-8")
        # Overrides do Syntax (title/voz), lidos do .syntax_meta.json irmão gravado
        # pela bridge. title REAL do card (nao o derivado do nome do arquivo, que tem
        # timestamp); voice_id do payload sobrescreve a voz da config do canal (modelo
        # BBB — voz por canal no Syntax), com fallback pra config quando ausente.
        try:
            from auto_channel.syntax_delivery import syntax_overrides_for_script
        except ImportError:
            from .syntax_delivery import syntax_overrides_for_script
        _ov = syntax_overrides_for_script(str(script_path))
        derived_title = _ov.get("title") or (script_path.stem.replace("_", " ").strip().title() or None)
        if _ov.get("voice_id"):
            vcfg = config.get("voice")
            if not isinstance(vcfg, dict):  # config["voice"] pode vir None/ausente
                vcfg = {}
                config["voice"] = vcfg
            vcfg["voice_id"] = _ov["voice_id"]
            print(f"  Voz do Syntax (payload): {_ov['voice_id']}", flush=True)
        spec = build_spec_from_script(script_text, config, title=derived_title)
        run_dir = _run_dir(args.output_root, spec.title)
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "roteiro.txt").write_text(spec.script_text, encoding="utf-8")
        save_spec(spec, run_dir / "spec.json")

    print(f"  Titulo: {spec.title}")
    print(f"  Beats: {len(spec.beats)}  |  Palavras: {spec.word_count}  |  Alvo: {spec.target_duration_seconds}s")
    print(f"  Run dir: {run_dir}")

    if args.dry_run:
        print("[dry-run] Roteiro + spec gerados. Voz/plano/geracao/montagem nao rodaram.")
        return 0

    vision_session = _preparar_sessao_visao(config, args.script_file)
    if vision_session is not None:
        print(
            "  Visao de acervo: "
            f"{vision_session.transport} / {vision_session.model} (preflight ok).",
            flush=True,
        )

    # Recupera narracao de disco por CONVENCAO se o spec nao a registrou — cobre o
    # crash entre gerar narracao.mp3 e salvar o spec.json, que no --from-spec fazia
    # re-rodar o TTS (1 credito gasto a toa). O .mp3 ja esta la, so faltou o ponteiro.
    if not (spec.audio_file and (run_dir / spec.audio_file).exists()):
        _mp3 = run_dir / "narracao.mp3"
        if _mp3.exists() and _mp3.stat().st_size > 0:
            spec.audio_file = _mp3.name
            if (run_dir / "narracao.srt").exists():
                spec.srt_file = "narracao.srt"
            if (run_dir / "narracao.veo.srt").exists():
                spec.srt_veo_file = "narracao.veo.srt"
            save_spec(spec, run_dir / "spec.json")
            print("[2/5] Narracao recuperada de disco (narracao.mp3 ja existia); pulando TTS.", flush=True)

    if spec.audio_file and (run_dir / spec.audio_file).exists():
        print(f"[2/5] Narracao ja existe ({spec.audio_file}); pulando sintese.")
    else:
        # Chave DarkPlanner: prefere ler do Supabase com o JWT do payload do Syntax
        # (integração kanban — chave num lugar só, multi-máquina). Sem meta/JWT, dp_key
        # fica None e synthesize cai pro DARKPLANNER_API_KEY do env (modo standalone).
        dp_key = None
        try:
            from auto_channel.supabase_settings import resolve_darkplanner_key
            dp_key = resolve_darkplanner_key(str(args.script_file) if args.script_file else None)
            if dp_key:
                print("[2/5] Chave DarkPlanner lida do Supabase (JWT do payload).", flush=True)
        except Exception as _e:  # noqa: BLE001 — nunca bloqueia o TTS por causa disso
            print(f"[2/5] Aviso: leitura da chave do Supabase falhou ({_e}); usando env.")
        print("[2/5] Sintetizando narracao (Dark Planner) + SRT...", flush=True)
        spec = synthesize(spec, run_dir, config, api_key=dp_key)
        save_spec(spec, run_dir / "spec.json")
        print(f"  Audio: {spec.audio_file}  |  SRT: {spec.srt_file}")

    if args.no_overlays:
        print("[2.5] Overlay planner pulado (--no-overlays).")
    elif spec.overlays and not args.replan:
        print(f"[2.5] {len(spec.overlays)} overlays ja planejados; pulando (use --replan p/ refazer).")
    else:
        print("[2.5] Planejando overlays (Claude API)...", flush=True)
        spec.overlays = plan_overlays_auto(
            spec, run_dir, config,
            claude_model=args.claude_model,
            timeout_s=args.claude_timeout,
        )
        save_spec(spec, run_dir / "spec.json")

    _run_visual_planning(args, spec, run_dir, config)

    if args.gate_visual_plan:
        print(f"\n[gate] Plano visual auditado. Revise {run_dir}\\visual_audit.json antes de gerar midia.")
        print(f"[gate] Para continuar: python -m auto_channel.run --channel {args.channel} --from-spec \"{run_dir}\\spec.json\"")
        return 0

    if args.no_broll:
        print("[3/5] B-roll pulado (--no-broll): usando fallback de cor.")
    else:
        print("[3/5] Buscando B-roll (Pexels/Pixabay)...", flush=True)
        stats = resolve_broll(spec, config)
        save_spec(spec, run_dir / "spec.json")
        print(f"  Clipes: {stats['found']} encontrados, {stats['missing']} sem footage.")

    real_stats = None
    if any(b.kind == "real" for b in spec.beats):
        print("[3.5/5] Buscando fotos reais (Wikimedia/Getty)...", flush=True)
        # `real_images` malformado (mesma classe do item 2) nao pode
        # derrubar o job aqui em cima, antes de resolve_real sequer ser
        # chamada -- cfg_real so precisa dizer se o banco esta ligado e onde.
        cfg_real_bruto = config.get("real_images")
        cfg_real = cfg_real_bruto if isinstance(cfg_real_bruto, dict) else {}
        # A LEGENDA SOZINHA NAO DA CONTA -- avisa alto quando ela virou o unico juiz.
        #
        # Medido em 14/08 no Athina: com a visao desligada, 1093 de 1093 descartes
        # foram por legenda; zero por epoca, download ou visao. E estrutural, nao
        # azar: a legenda diz se a foto esta ASSOCIADA ao assunto, nao se ela MOSTRA
        # o assunto ("a casa de infancia de Jacqueline Kennedy" e uma legenda
        # verdadeira sobre um gramado). Com `real_em_todos`, TODA cena tenta foto
        # real, entao a degradacao vira o video inteiro: o narrador diz o nome e a
        # IA inventa um rosto. Estava calado -- `vision_enabled` simplesmente nao
        # existia no canal e nada apontava isso.
        if not cfg_real.get("vision_enabled", False):
            print("  [AVISO] visao DESLIGADA (real_images.vision_enabled). A legenda "
                  "vira o unico juiz e descarta quase tudo -- espere poucas fotos "
                  "reais e muita cena preenchida por IA.", flush=True)
        banco = None
        if cfg_real.get("bank_enabled", True):
            try:
                raiz = _real_bank_root(cfg_real)
                banco = abrir_banco_real(raiz / "bank.sqlite", raiz / "storage")
            except Exception as e:
                print(f"  [aviso] banco de imagens reais indisponivel ({e}); seguindo sem ele.")
        real_stats = resolve_real(
            spec,
            config,
            run_dir,
            banco=banco,
            vision_session=vision_session,
        )
        save_spec(spec, run_dir / "spec.json")
        print(
            f"  Fotos reais: {real_stats['resolvidos']}/{real_stats['tentados']} "
            f"({real_stats['do_banco']} do banco); {real_stats['degradados']} "
            f"degradaram pro Flow; {real_stats['descartados']} descartadas."
        )
        # POR QUE cada foto foi descartada. `resolve_real` sempre somou isto, e
        # ninguem imprimia -- entao "3600 descartadas" era um numero sem acao
        # possivel: nao da pra saber se o acervo e ruim, se um filtro esta apertado
        # demais ou se a visao esta caindo. Sem esta linha o proximo ajuste seria
        # chute. (Mesma familia do "valor calculado que ninguem le" que ja custou
        # caro neste repo.)
        _motivos = real_stats.get("motivos") or {}
        if any(_motivos.values()):
            _legenda = {
                "epoca": "epoca nao bate",
                "legenda": "legenda nao casa",
                "download": "download falhou",
                "visao_recusou": "visao disse NAO",
                "visao_falhou": "visao nao respondeu",
            }
            _linha = "  ".join(
                f"{_legenda.get(k, k)}: {v}"
                for k, v in sorted(_motivos.items(), key=lambda kv: -kv[1]) if v
            )
            print(f"  Por que descartou -> {_linha}")
        # Reescreve o visual_audit.json com o resultado real da busca: sem isto, o
        # arquivo persistido nunca sairia do 0 mesmo quando a resolucao funcionou
        # (degradar em silencio no ARQUIVO, so nao no console) -- o mesmo defeito
        # que os contadores real_* existem para evitar.
        _write_visual_audit_for_config(spec, run_dir, config, real_stats=real_stats)

    # Fotos reais podem vir prontas do banco/run anterior, entao esta etapa nao
    # pode ficar dentro do bloco de busca acima nem depender de haver beat Flow
    # pendente. Ela olha TODAS as fotos reais resolvidas e so envia ao DP as que
    # a visao marcou explicitamente como contendo marca d'agua.
    cfg_real_now = config.get("real_images") or {}
    cfg_cleanup = (
        cfg_real_now.get("watermark_cleanup")
        if isinstance(cfg_real_now, dict) else {}
    ) or {}
    if isinstance(cfg_cleanup, dict) and cfg_cleanup.get("enabled", False):
        if args.no_flow:
            print("[3.6/5] Limpeza de marca d'agua pulada (--no-flow).")
        else:
            print("[3.6/5] Conferindo marcas d'agua nas fotos reais...", flush=True)
            try:
                from auto_channel.watermark_cleanup import resolve_watermarks
            except ImportError:
                from .watermark_cleanup import resolve_watermarks
            watermark_stats = resolve_watermarks(
                spec,
                run_dir,
                config,
                vision_session=vision_session,
            )
            save_spec(spec, run_dir / "spec.json")
            print(
                "  Marcas: "
                f"{watermark_stats['detected']} confirmadas; "
                f"{watermark_stats['cleaned']} limpas; "
                f"{watermark_stats['uncertain']} incertas; "
                f"{watermark_stats['failed']} falharam."
            )

    if vision_session is not None:
        print(_formatar_consumo_visao(vision_session.snapshot()), flush=True)

    # Sem Veo (ver _flow_budget_for): spec antigo reusado via --from-spec ainda
    # pode ter beats kind=flow — vira still aqui, antes de chegar no Flow.
    for b in spec.beats:
        if b.kind == "flow":
            b.kind, b.video_prompt, b.motion = "still", "", "ken_burns"
    flow_pending = _flow_pending_beats(spec)
    if args.no_flow:
        print("[4/5] Flow pulado (--no-flow).")
    elif not flow_pending:
        print("[4/5] Nenhum beat kind=flow/still pendente; Flow nao necessario.")
    else:
        provider_name = (config.get("flow") or {}).get("provider", "playwright_local")
        print(f"[4/5] Gerando {len(flow_pending)} cena(s) no Google Flow (provider={provider_name})...", flush=True)
        try:
            from auto_channel.flow_provider import get_resolve_flow
        except ImportError:
            from .flow_provider import get_resolve_flow
        resolve_flow = get_resolve_flow(config)
        stats = resolve_flow(spec, run_dir, config, images_only=args.gate_images)
        save_spec(spec, run_dir / "spec.json")
        print(f"  Flow: {stats['generated']} geradas, {stats['skipped']} reaproveitadas, {stats['failed']} falharam.")

        # Cenas que o filtro do Google recusou (UNSAFE) ou que o DP nao gerou
        # reusam o vizinho. Sem isto, 2 falhas numa onda de 4 (com 349 prontas)
        # matavam o video inteiro — incidente 26/08 Battle of Moscow.
        cobertas = cobrir_cenas_sem_midia(spec)
        if cobertas:
            save_spec(spec, run_dir / "spec.json")
            print(
                f"  Flow: {cobertas} cena(s) sem midia passaram a reusar o vizinho "
                "(nao aborto o video por isso).",
                flush=True,
            )

        # ── GATE DE FALHA (anti video-lixo) ──────────────────────────────────
        # Sem isto, o pipeline montava o video MESMO com 100% das cenas falhadas
        # — o editor preenchia com stock aleatorio/tela de cor e o run reportava
        # SUCESSO (exit 0, job 'done'). Resultado: MP4 que parece pronto mas tem
        # cenas erradas, descoberto so assistindo (CLAUDE.md S10A). Agora aborta
        # quando o Flow falha em massa E nao sobrou vizinho com arquivo pra cobrir
        # (flood do DP, conta deslogada, token stale).
        attempted = int(stats.get("generated", 0)) + int(stats.get("failed", 0))
        failed = int(stats.get("failed", 0))
        ratio = float((config.get("flow") or {}).get("fail_abort_ratio", 0.5))
        buracos = missing_media_beats(spec)
        if attempted and failed and not getattr(args, "allow_partial_flow", False):
            frac = failed / attempted
            if frac >= ratio and buracos:
                pct = round(frac * 100)
                raise SystemExit(
                    f"[ERRO] Flow falhou em {failed}/{attempted} cenas ({pct}%) e "
                    f"{len(buracos)} ficaram sem midia. Provavel flood/queda do DP "
                    f"(fila afogada, conta deslogada ou token stale). "
                    f"Abortando ANTES de montar — nao vou gerar video-lixo com cenas erradas. "
                    f"Conserte o DP e retome com --from-spec (reusa o que ja foi gerado). "
                    f"Pra montar parcial mesmo assim, rode de novo com --allow-partial-flow."
                )

    if args.gate_images:
        print(f"\n[gate] Imagens geradas. Revise em {run_dir}\\flow_images e {run_dir}\\flow_clips.")
        print(f"[gate] Para animar + montar: python auto_channel\\run.py --channel {args.channel} --from-spec \"{run_dir}\\spec.json\"")
        return 0

    missing_media = missing_media_beats(spec)
    if missing_media:
        orders = ", ".join(str(order) for order in missing_media)
        raise SystemExit(
            f"[ERRO] Midia ausente nos beats: {orders}. Nao montei o MP4. "
            f"Retome com --from-spec \"{run_dir / 'spec.json'}\"; "
            "as midias prontas serao reaproveitadas."
        )

    if spec.overlays and args.no_overlays:
        print("[4b] Overlays pulados (--no-overlays).")
    elif spec.overlays:
        print(f"[4b] Sincronizando + renderizando {len(spec.overlays)} overlay(s)...", flush=True)
        try:
            from auto_channel.overlays import resolve_overlays
        except ImportError:
            from .overlays import resolve_overlays
        stats = resolve_overlays(spec, run_dir, config)
        save_spec(spec, run_dir / "spec.json")
        print(f"  Overlays: {stats['rendered']} renderizados, {stats['synced']} sincronizados, "
              f"{stats['missed']} sem ancora, {stats['failed']} falharam.")

    print("[5/5] Montando video (FFmpeg)...", flush=True)
    final = assemble(spec, run_dir, config)
    print(f"\nVideo final: {final}")
    # Marcador que o worker parseia (FINAL_VIDEO=<path>) pra ENTREGAR o MP4 na pasta
    # do canal do Syntax e PATCHar o kanban (audio_finalize -> editing) quando o vídeo
    # fica pronto. Sem esta linha o worker não achava o vídeo (procurava "FINAL_VIDEO="
    # mas o run.py só imprimia "Video final:"), deliver_output era pulado e o card
    # ficava preso em Áudio pra sempre.
    print(f"FINAL_VIDEO={final}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
