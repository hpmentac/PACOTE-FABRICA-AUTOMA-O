"""Adapter Flow via Dark Planner Desktop (HTTP) — substitui flow_runner.py
quando channel.flow.provider == "dp_desktop".

Mesma assinatura pública de flow_runner.resolve_flow(spec, run_dir, config, *,
images_only=False) -> dict[str, int]. Drop-in via flow_provider.get_resolve_flow.

Pipeline por beat:
  kind="flow"  → submit_image_job → download → submit_video_job (ref=image) → download
  kind="still" → submit_image_job → download → clip_file = image (Ken Burns no editor)

DP-core cuida automaticamente de:
  - Rotação de contas (cooldown, ua_strike, success_streak)
  - Retry de erros retryable (AUDIO_FILTERED, TIMEOUT, MODEL_OVERLOADED, ...)
  - Gemini rewriter pra PUBLIC_ERROR_UNSAFE_GENERATION / DANGER_FILTER / SEXUAL (quando
    rewrite_enabled=true E gemini_api_key configurada em /api/config)
  - Anti-burst job_dispatch_delay (15-30s, override pelo backend)
  - Tier ladder VPN + bridge XOR com extensão Chrome (quando configurado)

Idempotência: salva spec.json a cada passo, pula beats com clip_file/image_file
existente. Suporta `images_only=True` (gate de revisão humana).
"""
from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .flow_dp_backend import (
    DPDesktopClient,
    DPError,
    descobrir_base_url,
    is_pending_stall_error,
    is_quota_error,
    load_token_dump,
)
from .schemas import VideoSpec, save_spec
from .progress_writer import write_progress


def _report_progress(spec: VideoSpec, stage: str) -> None:
    """Reporta beats prontos pro Syntax desenhar a barra no card.

    Le o id do card do ENV (`SYNTAX_PIPELINE_ITEM_ID`, injetado pelo worker) em
    vez de receber por parametro: assim nenhuma assinatura da cadeia
    run.py -> resolve_flow precisa mudar. Sem a env (job standalone), o
    `write_progress` e no-op.

    Conta so os beats que sao UNIDADE DE TRABALHO (`clip_ref is None`) — mesma
    regra do `flow_beats`/`still_beats` que definem o que este runner gera. Beat
    com `clip_ref` reusa o clipe de outro (o `spec.validate` inclusive pula as
    checagens por kind nesses), entao entrar no denominador so diluia a barra:
    um video 100% renderizado marcava 32/309 (~10%) porque 276 dos 309 beats
    eram reuso.

    Best-effort: um erro aqui jamais pode derrubar um render em andamento.
    """
    try:
        beats = [
            b for b in (spec.beats or []) if getattr(b, "clip_ref", None) is None
        ]
        done = sum(1 for b in beats if getattr(b, "clip_file", None))
        write_progress(
            Path(__file__).resolve().parent,
            os.environ.get("SYNTAX_PIPELINE_ITEM_ID", ""),
            job_id=os.environ.get("AUTO_CHANNEL_JOB_ID"),
            stage=stage,
            beats_done=done,
            beats_total=len(beats),
        )
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------- config
@dataclass
class DPFlowConfig:
    """Resolve config de channels/<slug>.json:flow → params de chamada DP."""
    image_model: str = "nano_banana_2"
    # Cadeia de fallback de modelo de imagem: começa no 1º (mais barato/rápido) e,
    # SÓ quando ele bate o limite (cota/crédito), cai pro próximo — sem travar o
    # vídeo. Vazio/None = sem fallback (usa só image_model, comportamento antigo).
    image_model_chain: list[str] | None = None
    video_model: str = "veo_3_1_lite_relaxed"   # ★ fila grátis (Lower Priority)
    aspect: str = "16:9"
    duration: int = 8
    project_name: str | None = None              # default = nome do run_dir
    custom_path: str | None = None               # onde DP salva downloads
    account_id: str | None = None                # None = DP escolhe (choose_account)
    # Conta que recebe os beats de VIDEO. None = qualquer uma (rodizio normal).
    #
    # Existe porque os planos NAO sao equivalentes pra video: so a ULTRA gera sem
    # limite; as PRO tem cota. E a API do DP nao expoe o plano (o
    # /api/accounts/summary devolve so account_id/status/can_generate/cooldown),
    # entao a fabrica NAO tem como adivinhar — tem que ser dito.
    #
    # Vale pra IMAGEM do beat de video tambem, e nao por escolha: o video i2v usa
    # `reference_image_ids`, que so aceita media_id da MESMA conta. Mandar a imagem
    # pra uma conta e o video pra outra da 404.
    video_account_id: str | None = None
    rewrite_enabled: bool = True                 # liga Gemini rewriter
    image_timeout_s: float = 600.0
    video_timeout_s: float = 1800.0
    # Teto pra ESPERA NA FILA do DP (0/None = sem teto). Separado dos de cima, que
    # agora medem so o tempo TRABALHANDO — e o que permite enfileirar mais do que
    # o DP processa de uma vez sem matar quem esta no fim da fila.
    fila_timeout_s: float | None = None
    poll_interval: float = 5.0
    dp_base_url: str = "http://127.0.0.1:7812"
    dp_api_key_env: str = "DARKPLANNER_DESKTOP_API_KEY"
    dp_token_file: str | None = None             # path pro dp_token.txt (opcional)
    # ── Otimizações (default = ON; mesmas saídas, só mais rápido/menos geração) ──
    dedupe_images: bool = True                   # beats com image_prompt idêntico geram 1 imagem só
    max_poll_workers: int | None = None          # None = auto (saturar slots do DP, teto 32)
    # ── Backpressure (anti-flood): nunca manter mais que N jobs em voo no DP ──
    # None = auto (= total_slots do DP). Submete em ONDAS desse tamanho: submete,
    # baixa, repete. Impede o flood que afoga a fila do DP (CLAUDE.md S10A).
    max_in_flight: int | None = None
    # Detecção de fila afogada: se NENHUM job da onda sai de 'pending' nesse tempo,
    # aborta a onda cedo em vez de esperar image_timeout_s (600s) por beat.
    #
    # NÃO baixe de 600. A janela precisa ser MAIOR que a fila NORMAL do DP grátis,
    # que despacha em série: job saudável mede 200-310s em 'pending' (log 2026-08-05)
    # e vídeo Veo espera mais que imagem. Com 120 o guard matava run são — três vezes
    # em produção (05/08, 06/08 e 23/09, esta última na FASE 2 com UM único vídeo,
    # onde não existe outro job pra renovar a prova de vida do _LaneHealth e a janela
    # vira o único limite que importa). Travado em tests/test_stall_abort_default.py.
    stall_abort_s: float = 600.0
    # Total máximo de submits reais de imagem por beat, somando toda a cadeia.
    attempts: int = 3


def _resolve_config(channel_config: dict[str, Any]) -> DPFlowConfig:
    fc = channel_config.get("flow") or {}
    # Prefere os slugs API (image_model_dp/video_model_dp). Se não tiver, usa
    # image_model/video_model assumindo já é slug. Display names do Playwright
    # ("Nano Banana 2", "Veo 3.1 - Lite [Lower Priority]") NÃO funcionam aqui.
    image_model = fc.get("image_model_dp") or fc.get("image_model", "nano_banana_2")
    video_model = fc.get("video_model_dp") or fc.get("video_model", "veo_3_1_lite_relaxed")
    # Cadeia de fallback: aceita "image_model_chain" (lista de slugs). O 1º da lista
    # vira o image_model "principal".
    raw_chain = fc.get("image_model_chain")
    chain: list[str] | None = None
    if isinstance(raw_chain, (list, tuple)) and raw_chain:
        seen: set[str] = set()
        chain = []
        for m in raw_chain:
            s = str(m).strip()
            if s and s not in seen:
                seen.add(s)
                chain.append(s)
        if chain:
            image_model = chain[0]  # o topo da cadeia é o modelo preferido
        else:
            chain = None
    else:
        # TODO canal tem cadeia, nao so quem ja estava no Lite.
        #
        # Antes, a cadeia segura so era concedida quando o canal ja estava
        # configurado em `nano_banana_2_lite`. Qualquer outro modelo — inclusive
        # o DEFAULT `nano_banana_2` — ficava com `chain = None`: um modelo e
        # nenhuma alternativa. Incidente 06/08 na maquina do socio: canal em
        # `nano_banana_pro`, o DP parou de processar, e o log terminou em "sem
        # mais modelos". O video falhou 3x sem nunca tentar outro modelo — a
        # escalada existia por acidente de configuracao, nao por desenho.
        #
        # A ordem base e de custo crescente (Lite -> 2 -> Pro): comeca barato e
        # sobe conforme a cota esgota. O modelo escolhido no canal continua
        # sendo o PRIMEIRO (quem pediu Pro comeca no Pro); os demais entram
        # depois como rede. Consequencia deliberada: canal pinado no topo passa
        # a cair para modelos mais baratos em vez de falhar — imagem de
        # qualidade menor entrega o video, nenhuma imagem nao entrega nada.
        ESCALADA = ("nano_banana_2_lite", "nano_banana_2", "nano_banana_pro")
        preferido = str(image_model).strip()
        if preferido in ESCALADA:
            i = ESCALADA.index(preferido)
            # Primeiro os mais fortes, na ordem (escalar quando a cota acaba);
            # depois os mais fracos, do mais proximo para o mais distante
            # (degradar o minimo possivel quando ja se esta no topo).
            chain = [preferido, *ESCALADA[i + 1 :], *reversed(ESCALADA[:i])]
        # Slug desconhecido fica sozinho de proposito: inventar alternativa para
        # um modelo que nao reconhecemos seria chute.
    return DPFlowConfig(
        image_model=str(image_model),
        image_model_chain=chain,
        video_model=str(video_model),
        aspect=str(channel_config.get("format", "16:9")),
        duration=int(fc.get("duration", 8)),
        project_name=fc.get("project_name"),
        custom_path=fc.get("custom_path"),
        account_id=fc.get("account_id"),
        video_account_id=(os.environ.get("DARKPLANNER_VIDEO_ACCOUNT_ID")
                          or fc.get("video_account_id")),
        rewrite_enabled=bool(fc.get("rewrite_enabled", True)),
        image_timeout_s=float(fc.get("image_timeout_s", 600.0)),
        video_timeout_s=float(fc.get("video_timeout_s", 1800.0)),
        fila_timeout_s=(float(fc["fila_timeout_s"]) if fc.get("fila_timeout_s") else None),
        poll_interval=float(fc.get("poll_interval", 5.0)),
        dp_base_url=str(
            os.environ.get("DARKPLANNER_DESKTOP_URL")
            or fc.get("dp_base_url", "http://127.0.0.1:7812")
        ),
        dp_api_key_env=str(fc.get("dp_api_key_env", "DARKPLANNER_DESKTOP_API_KEY")),
        dp_token_file=fc.get("dp_token_file"),
        dedupe_images=bool(fc.get("dedupe_images", True)),
        max_poll_workers=(int(fc["max_poll_workers"]) if fc.get("max_poll_workers") else None),
        max_in_flight=(int(fc["max_in_flight"]) if fc.get("max_in_flight") else None),
        stall_abort_s=float(fc.get("stall_abort_s", 600.0)),
        attempts=max(1, int(fc.get("attempts", 3))),
    )


def _make_client(opts: DPFlowConfig) -> DPDesktopClient:
    """Cria DPDesktopClient com api_key (env) + opcionalmente session_token (do
    dp_token.txt) pra reads internos como /api/accounts.
    """
    api_key = os.environ.get(opts.dp_api_key_env, "")
    session_token: str | None = None
    if opts.dp_token_file:
        try:
            dump = load_token_dump(opts.dp_token_file)
            session_token = dump.get("SESSION_TOKEN") or None
        except Exception:
            pass
    if not session_token:
        session_token = os.environ.get("DARKPLANNER_DESKTOP_TOKEN")
    return DPDesktopClient(
        api_key=api_key, session_token=session_token, base_url=opts.dp_base_url,
        token_file=opts.dp_token_file,  # permite refresh do token stale (401) em runtime
        fila_timeout_s=opts.fila_timeout_s,
    )


def _log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] flow-dp: {message}", flush=True)


_RECOVERABLE_IMAGE_MARKERS = (
    "public_error_unsafe_generation",
    "unsafe generation",
    "invalid_argument",
)


def _is_recoverable_image_error(exc: Exception) -> bool:
    message = str(exc).strip().lower()
    return any(marker in message for marker in _RECOVERABLE_IMAGE_MARKERS)


class _ImageFallbackCoordinator:
    """Seleciona o modelo de imagem por conta com fallback e primeira sondagem unica.

    Enquanto um modelo ainda nao provou que funciona nesta conta/run, so um worker
    o testa; os demais aguardam. Depois do primeiro sucesso, o paralelismo volta ao
    normal. Um erro de quota torna o modelo sticky-exhausted para novos jobs.
    """

    def __init__(self, models, accounts, on_fallback=None):
        self.models = tuple(models)
        self._states = {
            acc: {"exhausted": set(), "proven": set(), "probing": set()}
            for acc in accounts
        }
        self._condition = threading.Condition()
        self._on_fallback = on_fallback

    @staticmethod
    def _new_state() -> dict[str, set[str]]:
        return {"exhausted": set(), "proven": set(), "probing": set()}

    def generate(self, account_id: str, attempt, *, attempts: int = 3,
                 on_failure=None):
        """Executa no máximo `attempts` submits reais e devolve job, path e modelo."""
        limit = max(1, int(attempts))
        used = 0
        next_index = 0
        last_exc: Exception | None = None

        while used < limit:
            selected = None
            selected_index = -1
            state = None
            with self._condition:
                while selected is None:
                    state = self._states.setdefault(account_id, self._new_state())
                    waiting = False
                    for offset in range(len(self.models)):
                        index = (next_index + offset) % len(self.models)
                        model = self.models[index]
                        if model in state["exhausted"]:
                            continue
                        if model in state["probing"] and model not in state["proven"]:
                            waiting = True
                            # A primeira sondagem da cadeia e single-flight: os
                            # outros beats esperam seu resultado em vez de sondar
                            # modelos posteriores ao mesmo tempo.
                            break
                        selected = model
                        selected_index = index
                        if model not in state["proven"]:
                            state["probing"].add(model)
                        break
                    if selected is not None:
                        break
                    if waiting:
                        self._condition.wait()
                        continue
                    break

            if selected is None or state is None:
                break

            used += 1
            next_index = (selected_index + 1) % len(self.models)
            try:
                job_id, path = attempt(selected)
            except Exception as exc:
                last_exc = exc
                quota = isinstance(exc, DPError) and is_quota_error(exc)
                stalled = isinstance(exc, DPError) and is_pending_stall_error(exc)
                retryable = quota or stalled or _is_recoverable_image_error(exc)
                newly_exhausted = False
                next_model = None
                with self._condition:
                    state["probing"].discard(selected)
                    if (quota or stalled) and selected not in state["exhausted"]:
                        state["exhausted"].add(selected)
                        state["proven"].discard(selected)
                        newly_exhausted = True
                    if quota or stalled:
                        next_model = next(
                            (m for m in self.models if m not in state["exhausted"]),
                            None,
                        )
                    self._condition.notify_all()
                if newly_exhausted and self._on_fallback:
                    self._on_fallback(account_id, selected, next_model, exc)
                if on_failure is not None:
                    on_failure(selected, exc, used, limit)
                if not retryable:
                    raise
                continue

            with self._condition:
                state["probing"].discard(selected)
                state["proven"].add(selected)
                self._condition.notify_all()
            return job_id, path, selected

        raise DPError(
            f"imagem falhou apos {used}/{limit} tentativas na conta {account_id}. "
            f"Ultimo erro: {last_exc}"
        )


# ---------------------------------------------------------------- project bootstrap
def _safe_dp_config(dp) -> dict:
    """GET /api/config é rota INTERNA (exige token de sessão). Em modo KEY-ONLY
    (só X-API-Key) ela dá 401 — caímos em {} e os defaults (.get) assumem. São só
    parâmetros de tuning (poll interval, slots), nada que impeça a geração."""
    try:
        return dp.get_dp_config() or {}
    except DPError as e:
        _log(f"DP /api/config indisponível ({e}); usando defaults (modo key-only)")
        return {}


def dp_data_dir() -> Path:
    """Pasta de dados do DP Desktop nesta máquina. `DARKPLANNER_DATA_DIR` sobrepõe."""
    env = os.environ.get("DARKPLANNER_DATA_DIR")
    if env:
        return Path(env)
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local) / "DarkPlanner" / "data"


def detect_local_accounts(data_dir: Path | None = None) -> list[str]:
    """Contas logadas NESTA máquina, lidas do disco.

    O DP Desktop guarda uma pasta por conta (`.../DarkPlanner/data/<email>`), então
    dá pra descobrir a conta sem a rota interna /api/accounts (que exige token de
    sessão que o modo KEY-ONLY não tem). É o que torna a automação portátil: cada
    máquina usa a SUA conta, sem ninguém editar JSON.
    """
    root = data_dir or dp_data_dir()
    try:
        nomes = [p.name for p in root.iterdir() if p.is_dir()]
    except OSError:
        return []
    return sorted(n for n in nomes if "@" in n and "." in n.split("@")[-1])


def _resolve_accounts(dp, opts) -> list[dict]:
    """Resolve a conta do DP, nesta ordem:

    1. `DARKPLANNER_ACCOUNT_ID` no ambiente (escape hatch por máquina);
    2. pin do canal (`flow.account_id`) — mas SÓ se a conta existir nesta máquina;
    3. rota interna /api/accounts (autoritativa: é ela que alimenta multi-conta);
    4. auto-detecção no disco, quando a rota interna não responde (KEY-ONLY).

    O passo 2 valida de propósito, e o 4 existe por portabilidade. Um pin apontando
    pra conta removida do DP fazia o pedido ser aceito e cada beat falhar com "todos
    os modelos indisponíveis" — 38 falhas por vídeo, nenhuma pista da causa. E o pin
    viaja no instalador: sem o passo 4, a máquina do sócio herdava o e-mail de outra
    pessoa e não tinha como funcionar.
    """
    env_pin = (os.environ.get("DARKPLANNER_ACCOUNT_ID") or "").strip()
    if env_pin:
        return [{"account_id": env_pin, "status": "active"}]

    locais = detect_local_accounts()

    if opts.account_id:
        if not locais or opts.account_id in locais:
            return [{"account_id": opts.account_id, "status": "active"}]
        _log(
            f"conta pinada '{opts.account_id}' nao existe neste DP "
            f"(disponivel: {', '.join(locais)}); ignorando o pin"
        )

    # `/api/accounts/summary` PRIMEIRO: e publica (so X-API-Key) e devolve TODAS as
    # contas. A `/api/accounts`, que vinha antes, e interna e exige token de sessao
    # que morre a cada boot do DP — na pratica ela SEMPRE dava 401, o codigo caia no
    # disco, e o disco so devolvia a PRIMEIRA conta. Resultado medido: 3 contas
    # logadas, modo "Paralelo" ligado no DP, e a fabrica rodando em uma lane so
    # durante a fase que come 39% do tempo do video.
    try:
        resumo = dp.list_accounts_summary()
        if resumo:
            contas = [
                {"account_id": r.get("account_id"), "status": r.get("status", "active")}
                for r in resumo
                if isinstance(r, dict) and r.get("account_id")
            ]
            if contas:
                if len(contas) > 1:
                    _log(f"{len(contas)} contas do DP em rodizio: {', '.join(c['account_id'] for c in contas)}")
                return contas
    except Exception as e:
        _log(f"/api/accounts/summary indisponivel ({e}); tentando a rota interna")

    try:
        contas = dp.list_accounts()
        if contas:
            return contas
    except DPError as e:
        if not locais:
            raise DPError(
                "Não achei conta do DP: nem `DARKPLANNER_ACCOUNT_ID` no ambiente, nem "
                f"pasta de conta em {dp_data_dir()}, nem as rotas /api/accounts*. "
                f"Abra o DP Desktop e logue numa conta. ({e})"
            )
        _log(f"/api/accounts indisponivel ({e}); usando as contas detectadas no disco")

    # TODAS as do disco, nao so a primeira. Quem estiver sem cota cai fora no
    # `_so_as_que_geram`; pegar so `locais[0]` desperdicava as outras em silencio.
    if len(locais) > 1:
        _log(f"{len(locais)} contas no disco, todas em rodizio: {', '.join(locais)}")
    return [{"account_id": a, "status": "active"} for a in locais]


def _so_as_que_geram(dp, contas: list[dict]) -> list[dict]:
    """Tira da lista as contas que o DP diz que NAO conseguem gerar agora.

    Existe por causa do pior modo de falha deste pipeline: conta sem cota (ou em
    cooldown) aceita o projeto com 201 e deixa os jobs `pending` PRA SEMPRE, sem
    erro nenhum. Ninguem descobre olhando log — descobre horas depois, olhando a
    pasta vazia. E a mesma familia do incidente da 0.31.1.

    `/api/accounts/summary` e a unica rota que responde isso, e responde so com a
    X-API-Key (a `/api/accounts` pede token de sessao e cai em 401 no key-only).

    Tolerante de proposito nos dois sentidos:
      - rota ausente/erro (DP antigo) -> devolve tudo e segue, so registra;
      - conta que nao aparece no resumo -> mantem. Quem valida existencia e o
        `detect_local_accounts` la em cima; ser mais rigoroso aqui derrubaria o
        escape hatch da env numa maquina que o resumo nao conhece.

    Zero conta apta e ERRO ALTO, nunca silencio: e exatamente o caso em que
    seguir adiante produz um run inteiro travado sem explicacao.
    """
    try:
        resumo = dp.list_accounts_summary()
    except Exception as e:  # DPError, rota inexistente, rede...
        _log(f"/api/accounts/summary indisponivel ({e}); seguindo sem conferir cota")
        return contas
    if not resumo:
        return contas

    por_id = {r.get("account_id"): r for r in resumo if isinstance(r, dict)}
    aptas: list[dict] = []
    bloqueadas: list[str] = []
    for c in contas:
        acc = c.get("account_id")
        info = por_id.get(acc)
        if info is None:
            _log(f"conta '{acc}' nao aparece em /api/accounts/summary; seguindo assim mesmo")
            aptas.append(c)
            continue
        if info.get("can_generate") is False:
            cd = info.get("cooldown_minutes")
            bloqueadas.append(f"{acc} (status={info.get('status')}, cooldown={cd}min)")
            continue
        aptas.append(c)

    if bloqueadas:
        _log("contas SEM cota agora, fora do rodizio: " + "; ".join(bloqueadas))
    if not aptas:
        raise DPError(
            "Nenhuma conta do DP consegue gerar agora: " + "; ".join(bloqueadas) + ". "
            "Abortei ANTES de enfileirar — o DP aceitaria os jobs e eles ficariam "
            "'pending' pra sempre, sem erro, e o video nunca sairia. Espere o "
            "cooldown, reative a conta no DP Desktop, ou aponte outra em "
            "DARKPLANNER_ACCOUNT_ID."
        )
    return aptas


def _active_accounts(dp, opts) -> list[dict]:
    """Conta(s) que a fase de geracao vai usar: resolvidas E aptas a gerar.

    Separado em duas etapas de proposito. Resolver ("qual conta e a nossa") e
    conferir cota ("ela consegue gerar agora") sao perguntas diferentes, e a
    segunda precisa valer pros QUATRO caminhos de resolucao — env, pin do canal,
    rota interna e deteccao no disco. Filtrar dentro de cada `return` deixaria um
    deles de fora na primeira vez que alguem mexesse aqui.
    """
    return _so_as_que_geram(dp, _resolve_accounts(dp, opts))


def _open_bank(config: dict):
    """Abre o banco de assets cross-vídeo (F3) se `bank.enabled`. None = desligado
    (default) -> zero mudança de comportamento."""
    bc = config.get("bank") or {}
    if not bc.get("enabled"):
        return None
    try:
        from auto_channel.asset_bank import AssetBank, BankPolicy
    except ImportError:
        from .asset_bank import AssetBank, BankPolicy
    root = Path(bc.get("dir") or (Path(__file__).resolve().parent / "bank"))
    policy = BankPolicy(
        max_uses=int(bc.get("max_uses", 4)),
        max_fraction=float(bc.get("max_fraction", 0.4)),
    )
    return AssetBank(root / "bank.sqlite3", root / "store", enabled=True, policy=policy)


def _bank_channel(config: dict) -> str:
    return str(config.get("slug") or config.get("channel") or "default")


def _acc_slug(account_id: str) -> str:
    """Slug ESTAVEL + UNICO de um account_id p/ nome de projeto idempotente.

    Inclui um hash curto do account_id INTEIRO -> duas contas que colidem nos
    primeiros chars do email NAO geram o mesmo nome de projeto (evita reuso
    cross-account quando o DP nao devolve account_id em list_projects)."""
    base = (account_id or "acc").split("@")[0].lower()
    s = re.sub(r"[^a-z0-9]+", "", base)[:16] or "acc"
    h = hashlib.sha1((account_id or "").encode("utf-8")).hexdigest()[:6]
    return f"{s}{h}"


def _ensure_project(dp: DPDesktopClient, run_dir: Path, opts: DPFlowConfig,
                    *, account_id: str, project_name: str) -> dict:
    """Cria/reusa UM projeto vinculado a `account_id`. Idempotente por nome.

    ⚠️ No DP, um projeto pertence a UMA conta e TODOS os jobs dele rodam NESSA conta
    (o `account_id` por-job e IGNORADO — testado ao vivo). Por isso, pra usar N
    contas em paralelo, precisamos de N projetos (ver `_ensure_projects`).
    Ao reusar por nome, VALIDA que a conta do projeto bate — senao um reuso por
    nome poderia devolver um projeto de OUTRA conta (roteamento trocado silencioso)."""
    for p in dp.list_projects():
        if p.get("name") != project_name:
            continue
        if p.get("status") in ("deleted", "deleting", "orphan"):
            continue
        pacc = p.get("account_id")
        if pacc and account_id and pacc != account_id:
            _log(f"projeto {project_name!r} existe mas na conta {pacc} != {account_id}; nao reuso")
            continue
        _log(f"reusando projeto id={p.get('id') or p.get('project_id')} name={project_name!r} account={account_id}")
        p.setdefault("id", p.get("project_id"))
        return p
    proj = dp.create_project(project_name, account_id, custom_path=opts.custom_path)
    project_id = proj.get("project_id") or proj.get("id")
    _log(f"projeto criado id={project_id} name={project_name!r} account={account_id}")
    if opts.rewrite_enabled:
        try:
            dp.set_rewrite_enabled(project_id, True)
            _log("rewriter Gemini ativo (se gemini_api_key estiver configurada em /api/config)")
        except DPError as e:
            _log(f"warn: não consegui ligar rewriter ({e}); seguindo sem ele")
    proj.setdefault("id", project_id)
    return proj


def _ensure_projects(dp: DPDesktopClient, run_dir: Path, opts: DPFlowConfig,
                     active_accounts: list[dict]) -> list[tuple[int, str]]:
    """Retorna as LANES: lista de (project_id, account_id), UMA por conta ativa,
    ORDENADA deterministicamente por account_id (estavel entre runs).

    É a chave pra USAR TODAS as contas em paralelo: como os jobs de um projeto rodam
    todos na conta DELE, criamos 1 projeto por conta. O projeto e nomeado pela CONTA
    (slug), nao por indice posicional -> reuso idempotente independe da ordem de
    list_accounts(). Com `flow.account_id` pinado ou 1 conta, vira 1 lane."""
    base = (opts.project_name or f"ac_{run_dir.name}")

    # Conta pinada no canal -> 1 lane so nela (nome = base, compat com runs antigos).
    if opts.account_id:
        proj = _ensure_project(dp, run_dir, opts, account_id=opts.account_id, project_name=base[:60])
        return [(proj.get("id") or proj.get("project_id"), opts.account_id)]

    acc_ids = sorted({a["account_id"] for a in active_accounts if a.get("account_id")})
    if not acc_ids:
        try:
            acc_ids = [dp.choose_account(allowed_type="video")]
        except DPError:
            raise DPError("Nenhuma conta ativa no DP. Loga 1 conta Google em "
                          "Dark Planner Desktop UI → Contas.")

    multi = len(acc_ids) > 1
    lanes: list[tuple[int, str]] = []
    for acc_id in acc_ids:
        # nome ESTAVEL por conta -> mesma lane do mesmo beat no resume, qualquer ordem.
        # CUIDADO: o slug (parte que distingue a conta) tem que SOBREVIVER ao corte de
        # 60 chars — truncar `base_slug` no fim apagaria o slug e as contas colidiriam.
        if multi:
            suffix = f"_{_acc_slug(acc_id)}"
            name = base[: max(1, 60 - len(suffix))] + suffix
        else:
            name = base[:60]
        proj = _ensure_project(dp, run_dir, opts, account_id=acc_id, project_name=name)
        lanes.append((proj.get("id") or proj.get("project_id"), acc_id))
    return lanes


# ---------------------------------------------------------------- helpers
def _resolve_image_extension(content_type: str | None, default: str = ".jpg") -> str:
    if not content_type:
        return default
    ct = content_type.lower()
    if "png" in ct:
        return ".png"
    if "webp" in ct:
        return ".webp"
    if "jpeg" in ct or "jpg" in ct:
        return ".jpg"
    return default


def flow_beats(spec: VideoSpec) -> list:
    return [
        b for b in spec.beats
        if getattr(b, "kind", "stock") == "flow" and getattr(b, "clip_ref", None) is None
    ]


def still_beats(spec: VideoSpec) -> list:
    return [
        b for b in spec.beats
        if getattr(b, "kind", "stock") == "still" and getattr(b, "clip_ref", None) is None
    ]


# Quantos jobs manter em voo por conta quando o DP nao deixa ler o numero dele
# (o normal: /api/config e interna e o token morre a cada boot do app).
#
# Era 8, virou 30 em 11/08 a pedido do usuario. So virou seguro depois que o
# prazo passou a contar tempo TRABALHANDO (ver poll_job): com o relogio antigo,
# subir isso jogava os excedentes pra fila do DP pra morrerem de espera. Agora o
# excedente so aguarda a vez — que e o comportamento desejado, porque quem sabe
# quantas vagas existem e o DP, nao nos.
#
# Nao e vazao garantida: se o DP so processa 3, os outros 27 ficam na fila dele.
# O numero e um TETO do que a gente segura em voo, nao uma promessa de paralelismo.
SLOTS_POR_CONTA_CHUTE = 30


def _poll_workers(n_jobs: int, total_slots: int, opts: DPFlowConfig) -> int:
    """Quantas threads de poll+download usar.

    Override explicito via flow.max_poll_workers. Senao, auto: 1 thread por slot
    REAL do DP — nunca acima de total_slots (poll concorrente alem dos slots so
    compete com o dispatcher do DP e PIORA o flood; o piso antigo de 16 contra um
    DP de 16 slots ja era o teto). Com backpressure por ondas, n_jobs por onda ja
    vem <= total_slots, entao isto so blinda o caso sem ondas."""
    if n_jobs <= 0:
        return 1
    if opts.max_poll_workers:
        cap = opts.max_poll_workers
    else:
        cap = max(1, min(32, total_slots or 16))
    return max(1, min(n_jobs, cap))


def _in_flight_window(total_slots: int, opts: DPFlowConfig) -> int:
    """Tamanho da onda: nunca manter mais que N jobs em voo no DP (anti-flood).

    Default = total_slots reais do DP (satura sem afogar). Override via
    flow.max_in_flight. Clamp >= 1."""
    if opts.max_in_flight:
        return max(1, int(opts.max_in_flight))
    return max(1, total_slots or 16)


class _LaneHealth:
    """Prova de vida COMPARTILHADA da lane (conta) entre TODOS os guards da onda.

    Incidente real (PC do sócio, 2026-07-23): com a cadeia de modelos, cada
    imagem ganhava um _StallGuard PRIVADO que só enxergava o PRÓPRIO job. Numa
    fila lenta-mas-VIVA (1 conta, 8 em voo, despacho serial do DP), os últimos
    jobs da onda sempre passavam da janela em 'pending' → o guard abortava job
    são, cancelava no DP (perdendo a posição de fila), logava "conta morta" com
    a lane produzindo imagem, e o fallback aposentava lite → 2 → pro por engano
    (queimando crédito). Aqui o progresso é da LANE: qualquer job que sai de
    'pending' (ou está processando AGORA) segura os guards de todos."""

    def __init__(self):
        self._lock = threading.Lock()
        self._last_progress: dict = {}   # lane -> monotonic do último progresso
        self._active: dict = {}          # lane -> set(job_keys em processamento)
        self._alerted: set = set()       # lanes já alertadas neste episódio

    def job_active(self, lane, job_key) -> None:
        """Job saiu de 'pending' e está processando: progresso + marca ativo."""
        with self._lock:
            self._active.setdefault(lane, set()).add(job_key)
            self._last_progress[lane] = time.monotonic()
            self._alerted.discard(lane)

    def job_done(self, lane, job_key) -> None:
        """Job terminou (done/failed/...): progresso + deixa de contar como ativo."""
        with self._lock:
            self._active.get(lane, set()).discard(job_key)
            self._last_progress[lane] = time.monotonic()
            self._alerted.discard(lane)

    def job_gone(self, lane, job_key) -> None:
        """Limpeza silenciosa (guard saiu de cena): remove do ativo SEM contar
        como progresso — senão o próprio abort renovaria a janela da lane."""
        with self._lock:
            self._active.get(lane, set()).discard(job_key)

    def snapshot(self, lane) -> tuple[float | None, int]:
        with self._lock:
            return self._last_progress.get(lane), len(self._active.get(lane) or ())

    def claim_alert(self, lane) -> bool:
        """True só pro PRIMEIRO guard do episódio — mata o alerta 5x no log."""
        with self._lock:
            if lane in self._alerted:
                return False
            self._alerted.add(lane)
            return True


class _StallGuard:
    """Detecta FILA DO DP AFOGADA/PARADA e aborta a onda cedo — CIENTE DE LANE.

    A lane só é declarada morta quando, na janela `stall_abort_s`: (a) NENHUM job
    dela saiu de 'pending' (via `health` compartilhado — progresso de QUALQUER job
    da conta conta) E (b) NENHUM job dela está processando agora. Janela ROLANTE:
    cada progresso renova; e cada guard tem o próprio início (uma tentativa nova
    pós-stall ganha janela cheia, sem herdar o relógio estourado da anterior).
    `cancel_event` é POR GUARD (fadb580): abortar uma tentativa não contamina a
    seguinte. Uso: `guard.wrap(cb, lane_key=pid)` no on_progress + o
    `guard.cancel_event` no poll_and_download."""

    _PENDING = {"", "pending", "queued", "submitted", "waiting", "created"}
    _TERMINAL = {"done", "failed", "deleted", "cancelled", "canceled", "error"}

    def __init__(self, stall_abort_s: float, lane_keys=None, health: _LaneHealth | None = None):
        self.cancel_event = threading.Event()
        self._lanes: set = set(lane_keys) if lane_keys else {None}
        self._health = health if health is not None else _LaneHealth()
        self._own_jobs: set = set()   # (lane, job_key) registrados por ESTE guard
        self._finished = False
        self._stall_s = max(1.0, float(stall_abort_s)) if stall_abort_s else 0.0
        self._start = time.monotonic()
        self._thread: threading.Thread | None = None

    def wrap(self, orig_cb, lane_key=None):
        job_key = object()  # identidade única deste job dentro da lane
        def cb(status, elapsed):
            s = str(status or "").lower()
            if s and s not in self._PENDING:
                if s in self._TERMINAL:
                    self._health.job_done(lane_key, job_key)
                    self._own_jobs.discard((lane_key, job_key))
                else:
                    self._health.job_active(lane_key, job_key)
                    self._own_jobs.add((lane_key, job_key))
            if orig_cb:
                orig_cb(status, elapsed)
        return cb

    def _lane_stalled(self, lane, now: float) -> bool:
        last, n_active = self._health.snapshot(lane)
        if n_active > 0:
            return False  # tem job processando AGORA: a conta não está morta
        ref = self._start if last is None else max(last, self._start)
        return (now - ref) >= self._stall_s

    def _watch(self) -> None:
        tick = min(2.0, max(0.05, self._stall_s / 4))
        while not self._finished and not self.cancel_event.is_set():
            now = time.monotonic()
            dead = [lane for lane in self._lanes if self._lane_stalled(lane, now)]
            if dead:
                claimed = [lane for lane in dead if self._health.claim_alert(lane)]
                if claimed:
                    _log(f"ALERTA: lane(s)/conta(s) {set(claimed)} sem nenhum job saindo de "
                         f"'pending' em {self._stall_s:.0f}s (conta morta/fila travada). "
                         f"Abortando a onda.")
                self.cancel_event.set()
                return
            time.sleep(tick)

    def __enter__(self) -> "_StallGuard":
        self._start = time.monotonic()
        if self._stall_s:
            self._thread = threading.Thread(target=self._watch, daemon=True, name="dp-stall-guard")
            self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._finished = True
        for lane, key in list(self._own_jobs):
            self._health.job_gone(lane, key)
        self._own_jobs.clear()


# ---------------------------------------------------------------- public API
def resolve_flow(
    spec: VideoSpec,
    run_dir: Path,
    config: dict[str, Any],
    *,
    images_only: bool = False,
) -> dict[str, int]:
    """Drop-in compatível com flow_runner.resolve_flow.

    Pra cada beat kind=='flow' sem clip_file:
      1) gera imagem (Nano Banana) → salva em flow_images/beat_NNN.jpg → beat.image_file
      2) se images_only=False: anima (Veo i2v) → salva em flow_clips/beat_NNN.mp4 → beat.clip_file

    Pra cada beat kind=='still' sem clip_file:
      1) gera imagem → beat.image_file
      2) beat.clip_file = beat.image_file (editor faz Ken Burns)

    Idempotente: pula beats já prontos. Salva spec.json a cada passo.
    """
    opts = _resolve_config(config)
    beats_flow = flow_beats(spec)
    beats_still = still_beats(spec)
    stats = {
        "total": len(beats_flow) + len(beats_still),
        "generated": 0,
        "skipped": 0,
        "failed": 0,
    }
    if not beats_flow and not beats_still:
        return stats

    # Cliente DP
    dp = _make_client(opts)
    try:
        h = dp.health()
        if not h.get("ok"):
            raise DPError(f"/health não OK: {h!r}")
    except Exception as e:
        # A porta do DP nao e fixa (doc oficial: "padrao 7812; sobe em outra se
        # ocupada"). Antes de acusar o app de fechado — o que manda o operador
        # reiniciar algo que esta aberto e funcionando —, procura nas vizinhas.
        achada = descobrir_base_url(opts.dp_base_url)
        if not achada:
            raise DPError(
                f"Dark Planner Desktop não está respondendo em {opts.dp_base_url} "
                f"nem nas portas vizinhas. Abra o app antes de rodar este pipeline. "
                f"(Se ele subiu numa porta fora do intervalo, aponte em "
                f"DARKPLANNER_DESKTOP_URL.) ({e})"
            )
        _log(f"DP nao estava em {opts.dp_base_url}; achei em {achada}")
        opts.dp_base_url = achada
        dp = _make_client(opts)

    _log(f"DP {opts.dp_base_url} OK | image_model={opts.image_model} video_model={opts.video_model}")

    # ─── Le config runtime do DP (single source of truth) ─────────────────────
    dp_cfg = _safe_dp_config(dp)   # tolera 401 (rota interna) -> defaults, modo key-only
    poll_int = int(dp_cfg.get("job_poll_interval", 5))
    # Parse "10-20" pra range
    vmi = dp_cfg.get("video_monitor_interval", "10-20")
    if isinstance(vmi, str) and "-" in vmi:
        lo_, hi = vmi.split("-")
        video_poll_int = (int(lo_) + int(hi)) // 2  # usa medio
    else:
        video_poll_int = int(vmi) if vmi else 15
    gemini_ready = bool(dp_cfg.get("gemini_api_key"))

    accounts = _active_accounts(dp, opts)   # conta pinada -> sem rota interna (key-only)
    active = [a for a in accounts if a.get("status") == "active"]
    por_conta_lido = dp_cfg.get("max_concurrent_per_account")
    por_conta = int(por_conta_lido if por_conta_lido is not None else SLOTS_POR_CONTA_CHUTE)
    total_slots = len(active) * por_conta

    # `max_concurrent_per_account` mora em /api/config, que e rota INTERNA e exige
    # um token de sessao que morre a cada boot do DP. Na pratica ela quase sempre
    # da 401 e este numero e um CHUTE de 8 — nao o que o usuario configurou no DP.
    # Dizer "None" no log escondia isso; agora fica na cara, com o que fazer.
    #
    # Desde que o prazo passou a contar so o tempo TRABALHANDO (ver poll_job), o
    # chute deixou de ser perigoso: mandar mais que as vagas so faz o excedente
    # esperar na fila do DP, que e exatamente o comportamento desejado. O numero
    # agora e afinacao de vazao, nao mais causa de falha.
    if por_conta_lido is None:
        _log(
            f"DP config: max_concurrent_per_account NAO LIDO (rota interna sem token) "
            f"— usando chute de {por_conta}/conta × {len(active)} conta(s) = {total_slots} "
            f"slots por onda. Pra alinhar com o DP, ponha `flow.max_in_flight` no "
            f"channels/<canal>.json."
        )
    else:
        _log(f"DP config: max_concurrent_per_account={por_conta} × active_accounts={len(active)} = {total_slots} slots em voo possiveis")
    _log(f"DP config: gemini_rewriter={'ATIVO' if gemini_ready else 'INATIVO (sem gemini_api_key em /api/config)'}")
    _log(f"DP config: job_poll_interval={poll_int}s, video_poll_interval~{video_poll_int}s, job_dispatch_delay={dp_cfg.get('job_dispatch_delay')}")

    # Bootstrap das LANES: 1 projeto por conta ativa (ordenadas por account_id).
    # A identidade da lane e PERSISTIDA no beat (flow_account_id) -> o video i2v
    # sempre roda na conta que gerou a imagem, mesmo no resume (--from-spec) e mesmo
    # se o conjunto de contas ativas mudar entre runs.
    lanes = _ensure_projects(dp, run_dir, opts, active)
    acc_ids = [acc for _, acc in lanes]                  # ordem deterministica (sorted)
    account_to_pid = {acc: pid for pid, acc in lanes}
    n_lanes = max(1, len(acc_ids))
    per_lane_slots = max(1, _in_flight_window(total_slots, opts) // n_lanes)

    # Posicao ESTAVEL entre os beats que vao pro DP (still+flow) — NAO o order global:
    # stock beats nao chegam ao DP, entao `order % n` desbalancearia (ate 100% numa
    # conta). Posicao entre os DP-bound distribui ~metade por conta.
    dp_bound_sorted = sorted((beats_flow + beats_still), key=lambda b: b.order)
    dp_pos = {b.order: i for i, b in enumerate(dp_bound_sorted)}

    # Beats que viram VIDEO. Se `video_account_id` estiver configurado, TODOS eles
    # (imagem inclusive) vao pra essa conta — ver a docstring do knob.
    orders_de_video = {b.order for b in beats_flow}
    conta_de_video = opts.video_account_id if opts.video_account_id in account_to_pid else None
    if opts.video_account_id and conta_de_video is None:
        _log(
            f"video_account_id='{opts.video_account_id}' nao esta entre as contas ativas "
            f"({', '.join(acc_ids)}); ignorando e distribuindo video no rodizio normal"
        )
    elif conta_de_video:
        _log(
            f"VIDEO so na conta {conta_de_video} ({len(orders_de_video)} beats, imagem junto — "
            f"ref i2v e presa a conta). Os {len(beats_still)} beats de imagem parada seguem "
            f"em rodizio pelas {n_lanes} contas."
        )

    def _acc_for(beat) -> str:
        """Conta (lane) do beat: a PERSISTIDA (onde a imagem foi gerada) se ainda
        ativa; senao a conta de video (se o beat vira video e ela foi configurada);
        senao distribui por POSICAO entre os beats DP-bound."""
        acc = getattr(beat, "flow_account_id", None)
        if acc and acc in account_to_pid:
            return acc
        # A conta de video vem ANTES do rodizio, mas DEPOIS da persistida: um beat
        # que ja tem imagem gerada noutra conta continua la, senao o resume
        # (--from-spec) pediria video com uma ref que a conta nova nao enxerga.
        if conta_de_video and beat.order in orders_de_video:
            return conta_de_video
        return acc_ids[dp_pos.get(beat.order, beat.order) % n_lanes]

    if n_lanes > 1:
        _log(f"LANES: {n_lanes} contas em paralelo -> {n_lanes} projetos ({', '.join(acc_ids)}). "
             f"Ate {per_lane_slots} jobs/conta por onda; lane persistida por beat.")
    else:
        _log(f"LANE unica (1 conta / account_id pinado): projeto {account_to_pid[acc_ids[0]]}")

    # Um coordenador por run atende TANTO a geracao inicial quanto regeneracoes de
    # referencia do Veo. Assim, quota descoberta em qualquer fase fica sticky na
    # conta e nenhum call site volta silenciosamente ao Lite.
    stats_lock = threading.Lock()
    image_chain = opts.image_model_chain or [opts.image_model]

    def _on_model_fallback(acc: str, model: str, next_model: str | None,
                           exc: Exception) -> None:
        with stats_lock:
            stats["model_fallbacks"] = stats.get("model_fallbacks", 0) + 1
        target = f"tentando '{next_model}'" if next_model else "sem mais modelos"
        reason = "ficou preso em pending" if is_pending_stall_error(exc) else "bateu o limite"
        _log(f"[fallback] modelo '{model}' {reason} na conta {acc} "
             f"({exc}) -> {target}")

    image_fallback = _ImageFallbackCoordinator(
        image_chain, acc_ids, on_fallback=_on_model_fallback,
    )
    img_dir = run_dir / "flow_images"

    # ─── Still com imagem no disco mas SEM clip_file: a imagem E o clip ─────
    # Sem isto o beat cai num vao. O filtro de `pending_image_beats` (logo
    # abaixo) descarta quem ja tem `image_file`, e SO quem passa por la recebe
    # `clip_file = <imagem>`. O still ficava com `clip_file` vazio, o
    # `missing_media_beats` o dava como sem midia e o `cobrir_cenas_sem_midia`
    # o trocava pela cena do VIZINHO — calado, com exit 0. Incidente 2026-09-23
    # (abandono_it beat 005): a imagem certa estava no disco o tempo todo.
    # Vale pra todo resume de `--gate-images`. A FASE 2 ja tinha o equivalente
    # pra kind='flow' (`pending_video_beats`); pra 'still' nao existia nenhum.
    for beat in beats_still:
        if beat.clip_file:
            continue
        img = getattr(beat, "image_file", None)
        if img and Path(img).exists():
            beat.clip_file = str(Path(img).resolve())

    # ─── Conta skipped (beats que ja tem clip_file/image_file pronto) ───────
    for beat in beats_flow:
        if beat.clip_file and Path(beat.clip_file).exists():
            _log(f"beat {beat.order:03d} (flow): clip já existe, pulando")
            stats["skipped"] += 1
    for beat in beats_still:
        if beat.clip_file and Path(beat.clip_file).exists():
            _log(f"beat {beat.order:03d} (still): já existe, pulando")
            stats["skipped"] += 1

    # ====== BANCO CROSS-VÍDEO (F3): reusa atmosfera já gerada antes de gerar ======
    bank = _open_bank(config)
    bank_hit_orders: set = set()
    if bank is not None:
        try:
            from auto_channel.asset_bank import apply_bank_reuse
        except ImportError:
            from .asset_bank import apply_bank_reuse
        chan = _bank_channel(config)
        n_reuse, bank_hit_orders = apply_bank_reuse(
            bank, beats_flow + beats_still, channel=chan,
            model=opts.image_model, aspect=opts.aspect,
            video_id=run_dir.name, target_dir=run_dir / "flow_images")
        if n_reuse:
            total_gen = len(beats_flow) + len(beats_still)
            _log(f"banco: {n_reuse}/{total_gen} cena(s) REUSADA(S) do banco cross-video "
                 f"(sem gastar geração); {total_gen - n_reuse} seguem frescas")
            stats["reused_from_bank"] = n_reuse
            save_spec(spec, run_dir / "spec.json")

    # ====== FASE 1+1.5: IMAGENS EM ONDAS POR LANE (submete -> baixa -> proxima) ======
    pending_image_beats = [b for b in (beats_flow + beats_still)
                           if not (b.clip_file and Path(b.clip_file).exists())]
    pending_image_beats = [b for b in pending_image_beats
                           if not (b.image_file and Path(b.image_file).exists())]
    # (pula beats que ja tem imagem aprovada do --gate-images)

    image_jobs: dict[int, str] = {}   # beat.order -> image job_id (ref do video na FASE 2)

    if pending_image_beats:
        img_dir.mkdir(parents=True, exist_ok=True)
        order_to_beat = {b.order: b for b in pending_image_beats}

        # Agrupa por LANE (conta resolvida) + DEDUP DENTRO da lane (cross-lane nao
        # serve de ref). Cada lane vira uma fila de grupos (1 imagem por grupo).
        groups_by_acc: dict[str, list[tuple[str, list[int]]]] = {acc: [] for acc in acc_ids}
        gmap_by_acc: dict[str, dict[str, list[int]]] = {acc: {} for acc in acc_ids}
        for beat in pending_image_beats:
            acc = _acc_for(beat)
            key = (beat.image_prompt or "").strip()
            if opts.dedupe_images and key:
                gmap_by_acc[acc].setdefault(key, []).append(beat.order)
            else:
                groups_by_acc[acc].append((beat.image_prompt or "", [beat.order]))
        for acc in acc_ids:
            for key, orders in gmap_by_acc[acc].items():
                rep = order_to_beat[min(orders)]
                groups_by_acc[acc].append((rep.image_prompt or "", sorted(orders)))
            groups_by_acc[acc].sort(key=lambda g: min(g[1]))

        n_unique = sum(len(groups_by_acc[acc]) for acc in acc_ids)
        n_beats_total = sum(len(o) for acc in acc_ids for _, o in groups_by_acc[acc])
        if opts.dedupe_images and n_unique < n_beats_total:
            _log(f"dedup imagens: {n_beats_total} beats -> {n_unique} imagens unicas "
                 f"(economia de {n_beats_total - n_unique} geracoes Nano Banana)")
        _log(f"FASE 1: {n_unique} imagens unicas, ate {per_lane_slots}/conta por onda "
             f"({n_lanes} conta(s))")

        # LANES INDEPENDENTES + JANELA DESLIZANTE: cada conta roda seu proprio pool de
        # `per_lane_slots` workers EM PARALELO. O pool mantem per_lane_slots imagens em
        # voo NA CONTA e enche a proxima ASSIM QUE uma termina -> a conta fica SEMPRE
        # com 8 rodando (antes era submete-8 / espera-as-8 / submete-8, deixando a conta
        # esvaziar pra 0 entre ondas = ~metade da velocidade). stats/save por lock.
        save_lock = threading.Lock()
        abort = threading.Event()

        def _run_image_lane(acc: str) -> None:
            pid = account_to_pid[acc]
            groups = groups_by_acc[acc]
            if not groups:
                return
            # Com cadeia de modelos, cada tentativa recebe seu proprio guard (o
            # cancel_event de uma tentativa nao contamina a seguinte) — mas TODOS
            # compartilham a MESMA prova de vida da lane (_LaneHealth): progresso
            # de qualquer job da conta segura os guards de todos. Sem isso, numa
            # fila lenta-mas-viva o ultimo da onda estourava a janela em pending
            # e era abortado com a lane saudavel (incidente do PC do socio).
            has_model_fallback = len(image_chain) > 1
            lane_health = _LaneHealth()
            guard = _StallGuard(
                0 if has_model_fallback else opts.stall_abort_s,
                lane_keys={pid},
                health=lane_health,
            )

            def _do_image(prompt: str, orders: list[int]):
                if abort.is_set():
                    raise DPError("abortado (outra conta travou)")
                first = min(orders)

                def _submit_and_poll(model: str, active_guard: _StallGuard):
                    if abort.is_set() or active_guard.cancel_event.is_set():
                        raise DPError("abortado antes de submeter (fila do DP parada)")
                    jid = dp.submit_image_job(
                        pid, prompt=prompt, model=model, aspect=opts.aspect,
                    )
                    return dp.poll_and_download(
                        jid, img_dir / f"beat_{first:03d}.jpg",
                        timeout_s=opts.image_timeout_s, interval=poll_int,
                        on_progress=active_guard.wrap(
                            lambda s, e, o=first: _log(
                                f"beat {o:03d} [image] status={s} ({e:.0f}s)"
                            ),
                            lane_key=pid,
                        ),
                        cancel_event=active_guard.cancel_event,
                        )

                def _attempt(model: str):
                    if has_model_fallback:
                        # guard por-tentativa (cancel_event isolado), MAS na mesma
                        # prova de vida da lane: um job lento de outro worker segura
                        # este, e este não pode declarar a conta morta sozinho.
                        with _StallGuard(
                            opts.stall_abort_s, lane_keys={pid}, health=lane_health,
                        ) as model_guard:
                            return _submit_and_poll(model, model_guard)
                    return _submit_and_poll(model, guard)

                def _record_attempt_failure(model, exc, used, limit):
                    _log(
                        f"beat {first:03d}: imagem tentativa {used}/{limit} "
                        f"com {model} falhou — {exc}"
                    )
                    with save_lock:
                        save_spec(spec, run_dir / "spec.json")

                jid, path, model = image_fallback.generate(
                    acc,
                    _attempt,
                    attempts=opts.attempts,
                    on_failure=_record_attempt_failure,
                )
                for order in orders:
                    beat = order_to_beat[order]
                    image_jobs[order] = jid
                    beat.flow_account_id = acc
                    beat.image_model = model
                return jid, path, model

            done = 0
            with guard, ThreadPoolExecutor(max_workers=per_lane_slots) as ex:
                futs = {ex.submit(_do_image, prompt, orders): orders for prompt, orders in groups}
                for fut in as_completed(futs):
                    orders = futs[fut]
                    try:
                        got_jid, path, model = fut.result()
                        p = str(path.resolve())
                        for order in orders:
                            beat = order_to_beat[order]
                            beat.image_file = p
                            beat.image_job_id = got_jid  # persiste p/ resume/gate sem re-submit
                            beat.image_model = model
                            if beat.kind == "still":
                                beat.clip_file = p   # still: clip = imagem (Ken Burns no editor)
                                with stats_lock:
                                    stats["generated"] += 1
                        tag = f" (compartilhada por {len(orders)} beats)" if len(orders) > 1 else ""
                        _log(f"beat {min(orders):03d}: image OK -> {path.name}{tag} (conta {acc})")
                    except DPError as e:
                        for order in orders:
                            if not guard.cancel_event.is_set():
                                _log(f"beat {order:03d}: image POLL FALHOU — {e}")
                            with stats_lock:
                                stats["failed"] += 1
                    done += 1
                    if done % per_lane_slots == 0:   # checkpoint periodico
                        with save_lock:
                            save_spec(spec, run_dir / "spec.json")
                            _report_progress(spec, "images")
            with save_lock:
                save_spec(spec, run_dir / "spec.json")
                _report_progress(spec, "images")
            if guard.cancel_event.is_set():
                abort.set()
                raise DPError(
                    f"Conta {acc}: fila do DP afogada/parada (sem progresso em "
                    f"{opts.stall_abort_s:.0f}s). Abortei. Verifique o Dark Planner e "
                    f"retome com --from-spec (reusa as imagens ja geradas).")

        with ThreadPoolExecutor(max_workers=n_lanes) as lane_ex:
            for lf in [lane_ex.submit(_run_image_lane, acc) for acc in acc_ids]:
                lf.result()  # propaga DPError (stall) de qualquer lane

    # ====== BANCO: indexa as imagens geradas neste run p/ reuso futuro ======
    if bank is not None:
        try:
            from auto_channel.asset_bank import register_generated
        except ImportError:
            from .asset_bank import register_generated
        n_reg = register_generated(bank, beats_flow + beats_still, bank_hit_orders,
                                   channel=_bank_channel(config),
                                   model=opts.image_model, aspect=opts.aspect)
        if n_reg:
            _log(f"banco: +{n_reg} imagem(ns) nova(s) indexada(s) p/ reuso futuro")
        bank.close()
        bank = None

    if images_only:
        _log("GATE: imagens prontas. Revise e rode com --from-spec pra animar + montar.")
        return stats

    # ====== FASE 2: VIDEOS i2v EM ONDAS POR LANE (so flow) ======
    pending_video_beats = [b for b in beats_flow
                           if (b.image_file and Path(b.image_file).exists())
                           and not (b.clip_file and Path(b.clip_file).exists())]

    if pending_video_beats:
        clips_dir = run_dir / "flow_clips"
        clips_dir.mkdir(parents=True, exist_ok=True)
        order_to_vbeat = {b.order: b for b in pending_video_beats}
        v_save_lock = threading.Lock()
        v_abort = threading.Event()

        def _bump(key: str, n: int = 1) -> None:
            with stats_lock:
                stats[key] = stats.get(key, 0) + n

        def _resubmit_ref(beat, pid: int, acc: str, *, on_progress=None,
                          cancel_event=None) -> str:
            """Re-gera e conclui a imagem na lane usando a mesma cadeia da FASE 1."""
            img_dir.mkdir(parents=True, exist_ok=True)

            def _attempt(model: str):
                jid = dp.submit_image_job(
                    pid, prompt=beat.image_prompt,
                    model=model, aspect=opts.aspect,
                )
                return dp.poll_and_download(
                    jid, img_dir / f"beat_{beat.order:03d}.jpg",
                    timeout_s=opts.image_timeout_s, interval=poll_int,
                    on_progress=on_progress, cancel_event=cancel_event,
                )

            def _record_attempt_failure(model, exc, used, limit):
                _log(
                    f"beat {beat.order:03d}: imagem tentativa {used}/{limit} "
                    f"com {model} falhou — {exc}"
                )
                with v_save_lock:
                    save_spec(spec, run_dir / "spec.json")

            jid, path, model = image_fallback.generate(
                acc,
                _attempt,
                attempts=opts.attempts,
                on_failure=_record_attempt_failure,
            )
            beat.image_job_id = jid
            beat.image_file = str(path.resolve())
            beat.image_model = model
            beat.flow_account_id = acc
            image_jobs[beat.order] = jid
            return jid

        def _submit_one_video(beat, *, ref_on_progress=None,
                              cancel_event=None) -> str:
            """Submete o video NA LANE DO BEAT (a conta que gerou a imagem dele, via
            flow_account_id persistido) — senao o ref seria de outra conta = invalido.
            Se o ref faltar/stale/cross-account, re-gera a imagem nessa lane 1x
            (re-gasto de credito CONSCIENTE, logado em stats['regen_refs'])."""
            acc = _acc_for(beat)
            pid = account_to_pid[acc]
            persisted = getattr(beat, "flow_account_id", None)
            ref_jid = image_jobs.get(beat.order) or beat.image_job_id
            # O ref (job de imagem) so e CONFIAVEL na lane `acc` se: (a) a imagem foi
            # gerada NESTA run (image_jobs), ou (b) veio do spec com a conta persistida
            # == lane resolvida (conta ainda ativa). Senao — conta da imagem deslogada,
            # ou spec ANTIGO sem flow_account_id — o ref e de OUTRA conta/projeto
            # (cross-account) e o DP pode aceitar gerando um clipe ERRADO/PRETO sem
            # erro. Entao re-gera proativamente na lane resolvida em vez de arriscar.
            # Com 1 lane (1 conta / pinada) NAO ha cross-account possivel -> o ref
            # persistido so pode estar nessa conta = confiavel (preserva o resume sem
            # re-gerar do mundo single-account).
            from_this_run = beat.order in image_jobs
            trustworthy = (from_this_run or n_lanes == 1
                           or bool(persisted and persisted == acc))
            if not ref_jid or not trustworthy:
                if ref_jid and not trustworthy:
                    _log(f"beat {beat.order:03d}: ref da conta {persisted or '?'} NAO confiavel na "
                         f"lane {acc} (conta mudou / spec antigo); re-gerando imagem (+1 Nano Banana)")
                else:
                    _log(f"beat {beat.order:03d}: sem job_id; re-gerando imagem na conta {acc}")
                ref_jid = _resubmit_ref(
                    beat, pid, acc, on_progress=ref_on_progress,
                    cancel_event=cancel_event,
                )
                _bump("regen_refs")
            beat.flow_account_id = acc  # backfill: spec passa a registrar a lane (resume estavel)
            try:
                return dp.submit_video_job(pid, prompt=beat.video_prompt,
                                           model=opts.video_model, aspect=opts.aspect,
                                           duration=opts.duration, ref_image_job_id=ref_jid)
            except DPError as e:
                _log(f"beat {beat.order:03d}: ref ainda invalido/stale ({e}); re-gerando imagem na "
                     f"conta {acc} (+1 Nano Banana) e tentando de novo")
                ref_jid = _resubmit_ref(
                    beat, pid, acc, on_progress=ref_on_progress,
                    cancel_event=cancel_event,
                )
                _bump("regen_refs")
                return dp.submit_video_job(pid, prompt=beat.video_prompt,
                                           model=opts.video_model, aspect=opts.aspect,
                                           duration=opts.duration, ref_image_job_id=ref_jid)

        # agrupa videos por LANE (conta da imagem) -> ondas <= per_lane_slots/conta
        vbeats_by_acc: dict[str, list] = {acc: [] for acc in acc_ids}
        for beat in pending_video_beats:
            vbeats_by_acc.setdefault(_acc_for(beat), []).append(beat)
        for acc in vbeats_by_acc:
            vbeats_by_acc[acc].sort(key=lambda b: b.order)

        _log(f"FASE 2: {len(pending_video_beats)} videos, ate {per_lane_slots}/conta por onda "
             f"({n_lanes} conta(s), lanes independentes)")
        failed_poll_recover: list = []  # poll falho mas image no disco -> retry pass final
        # job_id do video por beat: e o que permite repetir O MESMO job no pass
        # de recuperacao em vez de refazer ref + submit (ver o pass la embaixo).
        video_jid_por_order: dict[int, str] = {}

        def _run_video_lane(acc: str) -> None:
            pid = account_to_pid.get(acc) or account_to_pid[acc_ids[0]]
            vbeats = vbeats_by_acc[acc]
            if not vbeats:
                return
            guard = _StallGuard(opts.stall_abort_s, lane_keys={pid})

            def _do_video(beat):
                if v_abort.is_set() or guard.cancel_event.is_set():
                    raise DPError("abortado (outra conta travou)")
                ref_progress = guard.wrap(
                    lambda s, e, o=beat.order: _log(
                        f"beat {o:03d} [image-ref] status={s} ({e:.0f}s)"
                    ),
                    lane_key=pid,
                )
                vjid = _submit_one_video(
                    beat, ref_on_progress=ref_progress,
                    cancel_event=guard.cancel_event,
                )  # ja roteia/re-gera ref na lane do beat
                video_jid_por_order[beat.order] = vjid
                _log(f"beat {beat.order:03d}: video submit job_id={vjid[:8]}... (conta {acc})")
                return beat.order, dp.poll_and_download(
                    vjid, clips_dir / f"beat_{beat.order:03d}.mp4",
                    timeout_s=opts.video_timeout_s, interval=video_poll_int,
                    on_progress=guard.wrap(
                        lambda s, e, o=beat.order: _log(f"beat {o:03d} [video] status={s} ({e:.0f}s)"),
                        lane_key=pid),
                    cancel_event=guard.cancel_event)

            done = 0
            with guard, ThreadPoolExecutor(max_workers=per_lane_slots) as ex:
                futs = {ex.submit(_do_video, beat): beat.order for beat in vbeats}
                for fut in as_completed(futs):
                    order = futs[fut]
                    beat = order_to_vbeat[order]
                    try:
                        _order, (_jid, path) = fut.result()
                        beat.clip_file = str(path.resolve())
                        _bump("generated")
                        _log(f"beat {order:03d}: video OK -> {path.name} (conta {acc})")
                    except DPError as e:
                        if guard.cancel_event.is_set():
                            _bump("failed")
                            done += 1
                            continue
                        # ref aceito no submit mas falho no POLL (ou submit falhou): se ha
                        # imagem no disco, recupera 1x num pass final.
                        if beat.image_file and Path(beat.image_file).exists():
                            _log(f"beat {order:03d}: video FALHOU — {e}; agendando retry")
                            failed_poll_recover.append(beat)
                        else:
                            _log(f"beat {order:03d}: video FALHOU — {e}")
                            _bump("failed")
                    done += 1
                    if done % per_lane_slots == 0:
                        with v_save_lock:
                            save_spec(spec, run_dir / "spec.json")
                            _report_progress(spec, "video")
            with v_save_lock:
                save_spec(spec, run_dir / "spec.json")
                _report_progress(spec, "video")
            if guard.cancel_event.is_set():
                v_abort.set()
                raise DPError(
                    f"Conta {acc}: fila do DP afogada/parada na fase de video (sem "
                    f"progresso em {opts.stall_abort_s:.0f}s). Abortei. Retome com --from-spec.")

        with ThreadPoolExecutor(max_workers=n_lanes) as lane_ex:
            for lf in [lane_ex.submit(_run_video_lane, acc) for acc in vbeats_by_acc]:
                lf.result()  # propaga DPError (stall) de qualquer lane

        # PASS de recuperacao (serial, fora das ondas): video falhou no POLL mas tem
        # imagem no disco -> re-gera a imagem na lane + re-submete o video 1x.
        for beat in failed_poll_recover:
            order = beat.order
            # Repetir o MESMO job (`POST /api/jobs/{id}/retry`) antes de refazer do
            # zero. Medido no DP real, num job `failed` de verdade: a resposta volta
            # {"status":"pending","job_id":"<o mesmo id>"} e o job sai de `failed`
            # pra `processing` — mesmo id, mesmo prompt, sem gerar imagem de
            # referencia nova. O caminho de baixo gasta DOIS jobs (ref + video) pra
            # obter o mesmo resultado; num video de ~500 beats com alguns falhando
            # sempre, isso e credito escorrendo todo dia.
            jid_antigo = video_jid_por_order.get(order)
            if jid_antigo:
                try:
                    dp.retry_job(jid_antigo)
                    _, path = dp.poll_and_download(
                        jid_antigo, clips_dir / f"beat_{order:03d}.mp4",
                        timeout_s=opts.video_timeout_s, interval=video_poll_int)
                    beat.clip_file = str(path.resolve())
                    stats["generated"] += 1
                    stats["retry_nativo"] = stats.get("retry_nativo", 0) + 1
                    _log(f"beat {order:03d}: video OK (retry nativo) -> {path.name}")
                    continue
                except DPError as e:
                    # Job em estado nao-retryable, ou falhou de novo. Cai no caminho
                    # completo, que refaz a referencia — as vezes e a ref que estava
                    # ruim, e ai refazer e justamente o que resolve.
                    _log(f"beat {order:03d}: retry nativo nao resolveu ({e}); refazendo do zero")
            try:
                acc = _acc_for(beat)
                pid = account_to_pid[acc]
                ref_jid = _resubmit_ref(beat, pid, acc)
                stats["regen_refs"] = stats.get("regen_refs", 0) + 1
                vjid = dp.submit_video_job(pid, prompt=beat.video_prompt,
                                           model=opts.video_model, aspect=opts.aspect,
                                           duration=opts.duration, ref_image_job_id=ref_jid)
                _, path = dp.poll_and_download(vjid, clips_dir / f"beat_{order:03d}.mp4",
                                               timeout_s=opts.video_timeout_s, interval=video_poll_int)
                beat.clip_file = str(path.resolve())
                stats["generated"] += 1
                _log(f"beat {order:03d}: video OK (retry) -> {path.name}")
            except DPError as e:
                if beat.image_file and Path(beat.image_file).exists():
                    beat.clip_file = str(Path(beat.image_file).resolve())
                    stats["generated"] += 1
                    stats["video_fallback_to_image"] = (
                        stats.get("video_fallback_to_image", 0) + 1
                    )
                    _log(
                        f"beat {order:03d}: Veo falhou apos retries ({e}); "
                        "usando a imagem inicial com Ken Burns"
                    )
                else:
                    _log(f"beat {order:03d}: video retry FALHOU — {e}")
                    stats["failed"] += 1
        if failed_poll_recover:
            save_spec(spec, run_dir / "spec.json")

    return stats


# ---------------------------------------------------------------- smoke test CLI
if __name__ == "__main__":
    import argparse
    import json as _json

    ap = argparse.ArgumentParser(
        description="Smoke test do adapter DP backend (gera 1 imagem de validação)."
    )
    ap.add_argument("--prompt",
                    default="cinematic photorealistic diesel truck engine, dramatic light")
    ap.add_argument("--model", default="nano_banana_2")
    ap.add_argument("--aspect", default="16:9")
    ap.add_argument("--api-key", default=os.environ.get("DARKPLANNER_DESKTOP_API_KEY", ""))
    ap.add_argument("--token-file", default=None,
                    help="path opcional pro dp_token.txt do patch do Electron")
    ap.add_argument("--out", default="./_dp_smoke.jpg")
    args = ap.parse_args()

    if not args.api_key:
        print("ERRO: passe --api-key ou defina DARKPLANNER_DESKTOP_API_KEY")
        raise SystemExit(2)

    sess_token = None
    if args.token_file:
        sess_token = load_token_dump(args.token_file).get("SESSION_TOKEN")

    dp = DPDesktopClient(api_key=args.api_key, session_token=sess_token)
    print("health:", _json.dumps(dp.health()))
    accounts = dp.list_accounts() if sess_token else []
    if accounts:
        print(f"contas ativas: {[a['account_id'] for a in accounts if a.get('status') == 'active']}")
        account_id = next((a["account_id"] for a in accounts if a.get("status") == "active"), None)
    else:
        account_id = None

    if not account_id:
        print("ERRO: passe --token-file (com dp_token.txt) ou loga 1 conta no DP")
        raise SystemExit(2)

    proj = dp.create_project(f"smoke_{int(time.time())}", account_id)
    pid = proj.get("project_id") or proj.get("id")
    print(f"projeto criado id={pid}")
    try:
        job_id, path = dp.generate_image_to_disk(
            pid, prompt=args.prompt, out_path=Path(args.out),
            model=args.model, aspect=args.aspect,
            on_progress=lambda s, e: print(f"  status={s} elapsed={e:.0f}s"),
        )
        print(f"OK — job={job_id} salvo em {path}")
    finally:
        try:
            dp.delete_project(pid, delete_files=False, delete_google=True)
            print("cleanup: projeto deletado")
        except Exception as e:
            print(f"cleanup falhou: {e}")
