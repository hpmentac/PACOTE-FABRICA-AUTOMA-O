"""Geração de cena via Google Flow (imagem Nano Banana -> vídeo Veo i2v) para os
beats kind=="flow" do auto_channel. Dirige a UI do Flow compondo as funções de baixo
nível da engine — sem os run_once/run_chain que dão sys.exit no erro. Resultado:
grava o caminho do .mp4 em beat.clip_file (absoluto, como o broll.py), que o editor
já consome.

A engine do Flow é uma CÓPIA NOSSA (vendada), em auto_channel/flow_engine/
(flow_auto.py + flow_parallel.py), para adaptarmos ao modelo longo/universal sem
depender da automação de vídeo curto. Login/contas também vivem lá
(profiles.json + storage.json/storage2.json).

Setup (uma vez), tudo dentro de flow_engine/:
  python auto_channel/flow_engine/verificar_setup.py   # checa login (não gera nada)
  python auto_channel/flow_engine/gerar_storage.py      # renova storage.json (cookies)
"""
from __future__ import annotations

import re
import shutil
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

from .schemas import VideoSpec, save_spec

# Engine do Flow VENDADA (cópia nossa, adaptável) em auto_channel/flow_engine/.
# Inserimos essa pasta no sys.path para que `import flow_auto` resolva a NOSSA cópia
# (não a da pasta-pai). flow_parallel também importa flow_auto por nome -> mesma cópia.
ENGINE_DIR = Path(__file__).resolve().parent / "flow_engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import flow_auto as F  # noqa: E402
from flow_auto import (  # noqa: E402
    WorkflowWatcher,
    build_context,
    download_by_media_id,
    fill_prompt,
    safe_click,
    select_aspect,
    select_model,
    select_quantity,
    submit,
    submit_video_and_capture_wid,
    _apply_zoom_crop_110,
    _wait_done,
)
from flow_parallel import ensure_mode, ChainTask, run_two_phase_in_project  # noqa: E402
from flow_lanes import LaneGovernor, build_asset_units, run_account_lanes  # noqa: E402

DEFAULT_PROJECT_URL = F.DEFAULT_PROJECT_URL
DEFAULT_STORAGE = ENGINE_DIR / "storage.json"
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".avif"}
VIDEO_EXTENSIONS = {".mp4", ".webm", ".mov"}


class ChannelFlowError(RuntimeError):
    """Falha que impede continuar a geração no Flow."""


@dataclass(frozen=True)
class FlowProject:
    url: str
    storage: Path
    account_name: str = "default"


@dataclass
class FlowOptions:
    image_model: str = "Nano Banana 2"
    video_model: str = "Veo 3.1 - Lite [Lower Priority]"  # fila GRÁTIS (low priority); "Veo 3.1 - Fast"/"Quality" gastam crédito
    quality: str = "720p"
    aspect: str = "16:9"
    stealth: bool = True
    jitter: bool = True
    delay_min: float = 5.0
    delay_max: float = 15.0
    zoom_crop_110: bool = True
    offscreen: bool = True
    no_auto_accept_warnings: bool = False
    profiles_file: Path | None = None
    persistent: bool = False  # default = storage.json (cookies); True usa perfis .auth do Chrome
    attempts: int = 3
    queue: bool = True   # modo FILA (2 fases, N videos em voo) quando >= 2 cenas flow
    inflight: int = 2    # videos em voo simultaneos por conta (render concorrente no servidor)
    image_timeout_s: int = 600
    video_timeout_s: int = 1200  # fila low-priority (grátis) é mais lenta; margem maior
    # F1 — LANES (multi-aba por conta). tabs_per_account=1 = caminhos antigos.
    tabs_per_account: int = 1
    account_min_gap_s: float = 4.0    # gap mínimo entre submissões DA CONTA
    account_max_per_min: int = 10     # teto de submissões/min DA CONTA


_log_lock = threading.Lock()


def log(message: str) -> None:
    with _log_lock:
        print(f"[{time.strftime('%H:%M:%S')}] flow: {message}", flush=True)


def configure_flow_globals(options: FlowOptions) -> None:
    """Empurra jitter/delay/auto-accept para os globais do módulo flow_auto (F)."""
    F.JITTER_ENABLED = bool(options.jitter)
    F.SUBMIT_DELAY_MIN = max(0.0, float(options.delay_min))
    F.SUBMIT_DELAY_MAX = max(F.SUBMIT_DELAY_MIN, float(options.delay_max))
    F.AUTO_ACCEPT_WARNINGS = not options.no_auto_accept_warnings


# --------------------------------------------------- upload de imagem-referência (i2v)
# Cópia local do override do fruit_novela: o helper de flow_auto faz o upload mas às
# vezes não conclui o "Incluir no comando" depois que o drawer do Flow mudou.

def _click_first_visible_button(page, pattern: re.Pattern[str]) -> bool:
    buttons = page.get_by_role("button", name=pattern)
    try:
        count = buttons.count()
    except Exception:
        return False
    for index in range(count):
        btn = buttons.nth(index)
        try:
            if btn.is_visible():
                btn.click(timeout=3000)
                return True
        except Exception:
            continue
    return False


def _accept_upload_dialogs(page) -> None:
    for pattern in (
        re.compile(r"Aceitar|Concordo|Concordar|Entendi|Continuar", re.I),
        re.compile(r"Accept|Agree|Got it|Continue", re.I),
    ):
        if _click_first_visible_button(page, pattern):
            page.wait_for_timeout(1000)


def upload_reference_image(page, image_path: Path) -> bool:
    log(f"upload imagem-referência: {image_path.name}")
    safe_click(page.get_by_role("button", name="add_2 Criar"))
    page.wait_for_timeout(1000)

    img_tab = page.get_by_role("tab", name=re.compile(r"image\s+Imagens", re.I))
    safe_click(img_tab.first, timeout=3000)
    page.wait_for_timeout(500)

    filename = image_path.name
    try:
        with page.expect_file_chooser(timeout=8000) as fc_info:
            page.get_by_role("button", name=re.compile(r"upload.*Enviar", re.I)).first.click()
        fc_info.value.set_files(str(image_path))
    except Exception as exc:
        log(f"  erro abrindo file chooser: {type(exc).__name__}: {exc}")
        return False

    _accept_upload_dialogs(page)
    options = page.get_by_role("option", name=re.compile(re.escape(filename), re.I))
    try:
        options.first.wait_for(state="visible", timeout=90_000)
    except PWTimeout:
        log(f"  option não apareceu para {filename}")
        return False

    include_patterns = (
        re.compile(r"Incluir no comando", re.I),
        re.compile(r"(Incluir|Adicionar|Inserir|Usar|Selecionar).*(comando|prompt)?", re.I),
    )
    name_parts = re.findall(r"\w{8,}", image_path.stem)

    def chip_attached() -> bool:
        for part in name_parts[:4]:
            try:
                loc = page.get_by_role("button", name=re.compile(rf"image.*{re.escape(part)}", re.I))
                if loc.count() > 0 and loc.first.is_visible():
                    return True
            except Exception:
                pass
        return False

    def include_if_visible() -> bool:
        for pattern in include_patterns:
            if _click_first_visible_button(page, pattern):
                page.wait_for_timeout(1500)
                return True
        return False

    count = options.count()
    for option_index in range(count - 1, -1, -1):
        opt = options.nth(option_index)
        try:
            opt.scroll_into_view_if_needed(timeout=3000)
        except Exception:
            pass
        clicked = False
        for attempt in (
            lambda: opt.get_by_role("img").first.click(timeout=3000),
            lambda: opt.click(timeout=3000),
            lambda: opt.click(force=True, timeout=3000),
        ):
            try:
                attempt()
                clicked = True
                break
            except Exception:
                continue
        if not clicked:
            continue
        page.wait_for_timeout(1200)
        for _ in range(18):
            _accept_upload_dialogs(page)
            if chip_attached() or include_if_visible():
                return True
            page.wait_for_timeout(500)
    log("  ERRO: upload falhou — option apareceu mas não anexou ao comando")
    return False


# --------------------------------------------------- contas / browser
def load_projects(profiles_file: Path | None = None) -> list[FlowProject]:
    path = profiles_file or (ENGINE_DIR / "profiles.json")
    if not path.exists():
        return [FlowProject(DEFAULT_PROJECT_URL, DEFAULT_STORAGE, "default")]
    data = __import__("json").loads(path.read_text(encoding="utf-8"))
    profiles = data.get("profiles") or []
    queues: list[tuple[str, Path, list[str]]] = []
    for profile in profiles:
        name = str(profile.get("name") or "profile")
        storage = ENGINE_DIR / str(profile.get("storage") or "storage.json")
        urls = [str(u) for u in profile.get("projects") or [] if str(u).strip()]
        queues.append((name, storage, urls))
    ordered: list[FlowProject] = []
    while any(urls for _, _, urls in queues):
        for name, storage, urls in queues:
            if urls:
                ordered.append(FlowProject(urls.pop(0), storage, name))
    return ordered or [FlowProject(DEFAULT_PROJECT_URL, DEFAULT_STORAGE, "default")]


def _unique_account_projects(projects: list[FlowProject]) -> list[FlowProject]:
    unique: list[FlowProject] = []
    seen: set[str] = set()
    for project in projects:
        if project.account_name in seen:
            continue
        seen.add(project.account_name)
        unique.append(project)
    return unique


def _browser_args(offscreen: bool) -> tuple[list[str], dict[str, int]]:
    if offscreen:
        return ["--window-position=-3000,-3000", "--window-size=1280,800"], {"width": 1280, "height": 800}
    return ["--start-maximized"], {"width": 1280, "height": 800}


def _open_project_page(p, project: FlowProject, options: FlowOptions, debug_file: Path):
    args, viewport = _browser_args(options.offscreen)
    if options.persistent:
        browser, ctx, page = build_context(
            p, persistent=True, channel="chrome",
            user_data_dir=F._profile_dir_for(project.account_name), storage_path=None,
            launch_args=args, headless=False, viewport=viewport,
            locale="pt-BR", timezone_id="America/Sao_Paulo", stealth=options.stealth,
        )
    else:
        browser, ctx, page = build_context(
            p, storage_path=project.storage, launch_args=args, headless=False,
            viewport=viewport, locale="pt-BR", stealth=options.stealth,
        )
    watcher = WorkflowWatcher(debug_file=debug_file)
    watcher.attach(page)
    log(f"abrindo projeto ...{project.url[-12:]} ({project.account_name})")
    page.goto(project.url, wait_until="domcontentloaded")
    page.wait_for_timeout(3500)
    return browser, ctx, page, watcher


def _safe_close(ctx, browser) -> None:
    if ctx:
        try:
            ctx.close()
        except Exception:
            pass
    if browser:
        try:
            browser.close()
        except Exception:
            pass


# --------------------------------------------------- geradores por beat
def _generate_image(p, *, beat, run_dir: Path, project: FlowProject, options: FlowOptions) -> Path:
    images_dir = run_dir / "flow_images"
    images_dir.mkdir(parents=True, exist_ok=True)
    debug_file = run_dir / "logs" / f"img_beat_{beat.order:03d}.log"
    browser = ctx = None
    try:
        browser, ctx, page, watcher = _open_project_page(p, project, options, debug_file)
        if not ensure_mode(page, "image", beat.order):
            raise ChannelFlowError(f"beat {beat.order}: não trocou p/ modo imagem")
        page.wait_for_timeout(500)
        select_model(page, options.image_model)
        page.wait_for_timeout(300)
        select_aspect(page, options.aspect)
        select_quantity(page, 1)
        page.wait_for_timeout(300)
        baseline = set(watcher.workflows.keys())
        fill_prompt(page, beat.image_prompt)
        submit(page, watcher)
        log(f"beat {beat.order:03d}: aguardando imagem")
        status, done = _wait_done(page, watcher, beat.image_prompt, baseline, timeout_total=options.image_timeout_s)
        if status != "ok":
            raise ChannelFlowError(f"beat {beat.order}: imagem status={status}")
        downloaded = download_by_media_id(page, done.get("primaryMediaId", ""), done.get("displayName", ""), images_dir)
        if downloaded.suffix.lower() not in IMAGE_EXTENSIONS:
            try:
                downloaded.unlink()
            except Exception:
                pass
            raise ChannelFlowError(f"beat {beat.order}: esperava imagem, veio {downloaded.suffix}")
        target = images_dir / f"beat_{beat.order:03d}{downloaded.suffix.lower()}"
        if target.exists():
            target.unlink()
        downloaded.replace(target)
        log(f"beat {beat.order:03d}: imagem OK -> {target.name}")
        return target
    finally:
        _safe_close(ctx, browser)


def _generate_video(*, beat, image_path: Path, run_dir: Path, project: FlowProject, options: FlowOptions) -> Path:
    clips_dir = run_dir / "flow_clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    debug_file = run_dir / "logs" / f"vid_beat_{beat.order:03d}.log"
    browser = ctx = None
    with sync_playwright() as p:
        try:
            browser, ctx, page, watcher = _open_project_page(p, project, options, debug_file)
            if not ensure_mode(page, "video", beat.order):
                raise ChannelFlowError(f"beat {beat.order}: não trocou p/ modo vídeo")
            page.wait_for_timeout(500)
            select_model(page, options.video_model)
            page.wait_for_timeout(300)
            select_aspect(page, options.aspect)
            select_quantity(page, 1)
            page.wait_for_timeout(300)
            if not upload_reference_image(page, image_path):
                raise ChannelFlowError(f"beat {beat.order}: upload da referência falhou")
            fill_prompt(page, beat.video_prompt)
            wid = submit_video_and_capture_wid(page, watcher)
            if watcher.dialog_blocked:
                raise ChannelFlowError(f"beat {beat.order}: diálogo bloqueante: {watcher.dialog_text}")
            log(f"beat {beat.order:03d}: vídeo submetido wid={str(wid)[:8]}")
            status, done = _wait_done(page, watcher, beat.video_prompt, set(), timeout_total=options.video_timeout_s, expected_wid=wid)
            if status != "ok":
                raise ChannelFlowError(f"beat {beat.order}: vídeo status={status}")
            downloaded = download_by_media_id(page, done.get("primaryMediaId", ""), done.get("displayName", ""), clips_dir)
            target = clips_dir / f"beat_{beat.order:03d}{downloaded.suffix.lower()}"
            if target.exists():
                target.unlink()
            downloaded.replace(target)
            if options.zoom_crop_110 and target.suffix.lower() in VIDEO_EXTENSIONS:
                try:
                    _apply_zoom_crop_110(target)
                except Exception as exc:
                    log(f"beat {beat.order:03d}: zoom_crop falhou (ignorado): {exc}")
            log(f"beat {beat.order:03d}: vídeo OK -> {target.name}")
            return target
        finally:
            _safe_close(ctx, browser)


def _pool(projects: list[FlowProject], options: FlowOptions) -> tuple[list[FlowProject], int]:
    pool = _unique_account_projects(projects) if options.persistent else projects
    return pool, max(1, min(int(options.attempts), len(pool)))


def _image_with_retries(beat, run_dir, projects, options) -> Path:
    pool, limit = _pool(projects, options)
    last: Exception | None = None
    with sync_playwright() as p:
        for attempt, project in enumerate(pool[:limit], 1):
            if attempt > 1:
                log(f"beat {beat.order:03d}: imagem tentativa {attempt}/{limit} ({project.account_name})")
            try:
                return _generate_image(p, beat=beat, run_dir=run_dir, project=project, options=options)
            except Exception as exc:
                last = exc
                log(f"beat {beat.order:03d}: imagem falhou em {project.account_name}: {exc}")
    raise ChannelFlowError(f"beat {beat.order}: imagem falhou após {limit} tentativas: {last}")


def _video_with_retries(beat, image_path, run_dir, projects, options) -> Path:
    pool, limit = _pool(projects, options)
    last: Exception | None = None
    for attempt, project in enumerate(pool[:limit], 1):
        if attempt > 1:
            log(f"beat {beat.order:03d}: vídeo tentativa {attempt}/{limit} ({project.account_name})")
        try:
            return _generate_video(beat=beat, image_path=image_path, run_dir=run_dir, project=project, options=options)
        except Exception as exc:
            last = exc
            log(f"beat {beat.order:03d}: vídeo falhou em {project.account_name}: {exc}")
    raise ChannelFlowError(f"beat {beat.order}: vídeo falhou após {limit} tentativas: {last}")


# --------------------------------------------------- API pública
def flow_beats(spec: VideoSpec) -> list[Any]:
    return [b for b in spec.beats if getattr(b, "kind", "stock") == "flow"]


def still_beats(spec: VideoSpec) -> list[Any]:
    return [b for b in spec.beats if getattr(b, "kind", "stock") == "still"]


def _options_from_config(config: dict[str, Any]) -> FlowOptions:
    fc = config.get("flow", {}) or {}
    return FlowOptions(
        image_model=fc.get("image_model", "Nano Banana 2"),
        video_model=fc.get("video_model", "Veo 3.1 - Lite [Lower Priority]"),
        quality=fc.get("quality", "720p"),
        aspect=config.get("format", "16:9"),
        stealth=bool(fc.get("stealth", True)),
        jitter=bool(fc.get("jitter", True)),
        delay_min=float(fc.get("delay_min", 5.0)),
        delay_max=float(fc.get("delay_max", 15.0)),
        zoom_crop_110=bool(fc.get("zoom_crop_110", True)),
        offscreen=bool(fc.get("offscreen", True)),
        no_auto_accept_warnings=bool(fc.get("no_auto_accept_warnings", False)),
        profiles_file=Path(fc["profiles_file"]) if fc.get("profiles_file") else None,
        persistent=bool(fc.get("persistent", False)),
        attempts=int(fc.get("attempts", 3)),
        queue=bool(fc.get("queue", True)),
        inflight=int(fc.get("inflight", 2)),
        tabs_per_account=int(fc.get("tabs_per_account", 1)),
        account_min_gap_s=float(fc.get("account_min_gap_s", 4.0)),
        account_max_per_min=int(fc.get("account_max_per_min", 10)),
    )


def _run_flow_queue(spec: VideoSpec, run_dir: Path, clips_dir: Path,
                    pending: list, project: FlowProject, options: FlowOptions) -> None:
    """Onda 2 — modo FILA: gera as cenas pendentes via run_two_phase_in_project.
    FASE A: todas as imagens (serial, 1 troca de modo). FASE B: todos os vídeos com
    até `inflight` em voo (render concorrente no servidor) + submit_delay 5-15s entre
    submits. on_done grava beat.clip_file conforme cada vídeo termina. 1 projeto/conta
    persistente (1 browser, concorrência no servidor — sem lock de perfil)."""
    wx, wy = (-3000, -3000) if options.offscreen else (40, 40)
    task = ChainTask(
        task_id=1, image_prompt="", video_prompt="",
        project_url=project.url, window_pos=(wx, wy), window_size=(1280, 800),
        image_model=options.image_model, image_aspect=options.aspect,
        video_model=options.video_model, video_aspect=options.aspect,
        video_quantity=1, quality=options.quality, zoom_crop_110=options.zoom_crop_110,
        stealth=options.stealth, persistent=options.persistent,
        account_name=project.account_name,
    )
    pairs = [(b.image_prompt, b.video_prompt) for b in pending]

    def _on_done(i: int, vp) -> None:
        if 0 <= i < len(pending):
            pending[i].clip_file = str(Path(vp).resolve())
            save_spec(spec, run_dir / "spec.json")
            log(f"FILA: beat {pending[i].order:03d} clip OK -> {Path(vp).name}")

    log(f"FILA (2 fases): {len(pairs)} cena(s), inflight={options.inflight}, conta={project.account_name}")
    run_two_phase_in_project(task, pairs, clips_dir, options.inflight, on_done=_on_done)


def _run_flow_lanes(spec: VideoSpec, run_dir: Path, fresh_flow: list, fresh_stills: list,
                    projects: list[FlowProject], options: FlowOptions, *,
                    images_only: bool = False) -> None:
    """F1 — LANES: N abas da MESMA conta geram imagens (e vídeos) em paralelo.

    FASE A paralela por aba (imagens de flow+still juntas); FASE B (Veo) com
    inflight TOTAL por conta dividido entre as abas. Callbacks copiam/movem
    cada asset pro nome canônico e salvam o spec SOB LOCK (threads). stats
    ficam por conta dos loops sequenciais existentes (paridade com o modo
    FILA atual, que também conta lá). images_only=True: todas as unidades
    viram só-imagem (gate preservado)."""
    account = projects[0].account_name
    account_projects = [p for p in projects if p.account_name == account]
    # Guard: URLs duplicadas no profiles.json fariam 2 abas dirigirem o MESMO
    # projeto Flow — o pareamento por baseline-diff podia reivindicar a imagem
    # da outra aba (imagem errada no beat, silenciosa). Dedupe preservando ordem.
    _seen_urls: set[str] = set()
    _unique: list[FlowProject] = []
    for p in account_projects:
        if p.url in _seen_urls:
            log(f"lanes: project URL duplicada no profiles.json ignorada (...{p.url[-12:]})")
            continue
        _seen_urls.add(p.url)
        _unique.append(p)
    account_projects = _unique
    tabs = max(1, int(options.tabs_per_account))
    if len(account_projects) < tabs:
        log(f"lanes: conta {account} tem só {len(account_projects)} projeto(s) no "
            f"profiles.json; usando {len(account_projects)} aba(s) (crie mais "
            f"projetos no Flow p/ subir o teto)")
    lane_projects = account_projects[:tabs]
    if options.persistent and len(lane_projects) > 1:
        log("lanes: modo persistente trava user_data_dir por processo -> "
            "forçando cookies (storage.json) nas abas")
    wx, wy = (-3000, -3000) if options.offscreen else (40, 40)
    tasks = []
    for i, project in enumerate(lane_projects):
        tasks.append(ChainTask(
            task_id=i + 1, image_prompt="", video_prompt="",
            project_url=project.url,
            window_pos=(wx, wy) if options.offscreen else (wx + i * 60, wy + i * 40),
            window_size=(1280, 800),
            image_model=options.image_model, image_aspect=options.aspect,
            video_model=options.video_model, video_aspect=options.aspect,
            video_quantity=1, quality=options.quality,
            zoom_crop_110=options.zoom_crop_110, stealth=options.stealth,
            storage_path=project.storage, persistent=False,
            account_name=project.account_name,
        ))
    units = build_asset_units(fresh_flow, fresh_stills)
    if images_only:
        units = [{**u, "vid": None} for u in units]
    images_dir = run_dir / "flow_images"
    images_dir.mkdir(parents=True, exist_ok=True)
    clips_dir = run_dir / "flow_clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    stage_dir = run_dir / "flow_stage"
    stage_dir.mkdir(parents=True, exist_ok=True)
    spec_lock = threading.Lock()

    def _on_image_done(unit: dict, img_path: Path):
        beat = unit["beat"]
        suffix = img_path.suffix.lower() or ".jpg"
        with spec_lock:
            first = None
            for b in [beat, *unit["followers"]]:
                target = images_dir / f"beat_{b.order:03d}{suffix}"
                if target.exists():
                    target.unlink()
                shutil.copy2(img_path, target)
                b.image_file = str(target.resolve())
                if getattr(b, "kind", "") == "still":
                    b.clip_file = str(target.resolve())  # still: imagem É o clip (Ken Burns)
                first = first or target
            save_spec(spec, run_dir / "spec.json")
        log(f"lanes: beat {beat.order:03d} imagem OK -> {first.name}"
            + (f" (+{len(unit['followers'])} follower(s))" if unit["followers"] else ""))
        return None  # âncora fica no stage p/ o upload da FASE B

    def _on_done(unit: dict, vid_path: Path) -> None:
        beat = unit["beat"]
        suffix = vid_path.suffix.lower() or ".mp4"
        with spec_lock:
            target = clips_dir / f"beat_{beat.order:03d}{suffix}"
            if target.exists():
                target.unlink()
            Path(vid_path).replace(target)
            beat.clip_file = str(target.resolve())
            save_spec(spec, run_dir / "spec.json")
        log(f"lanes: beat {beat.order:03d} clip OK -> {target.name}")

    governor = LaneGovernor(min_gap_s=options.account_min_gap_s,
                            max_per_min=options.account_max_per_min)
    log(f"LANES: conta={account}, {len(tasks)} aba(s), {len(units)} unidade(s), "
        f"inflight_total={options.inflight}, gap>={options.account_min_gap_s}s, "
        f"teto {options.account_max_per_min}/min"
        + (" [GATE imagens]" if images_only else ""))
    try:
        run_account_lanes(tasks, units, stage_dir, inflight_total=options.inflight,
                          governor=governor, on_image_done=_on_image_done,
                          on_done=_on_done, keep_images=True, log_fn=log)
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)


def resolve_flow(spec: VideoSpec, run_dir: Path, config: dict[str, Any], *,
                 options: FlowOptions | None = None, images_only: bool = False) -> dict[str, int]:
    """Para cada beat kind=='flow' sem clip: gera imagem -> Veo i2v -> grava beat.clip_file.
    Idempotente (pula beats que já têm imagem/clip). Salva spec.json a cada passo.
    >= 2 cenas: usa o modo FILA (N vídeos em voo + delays); 1 cena ou sobras: sequencial."""
    beats = flow_beats(spec)
    stills = still_beats(spec)
    stats = {"total": len(beats) + len(stills), "generated": 0, "skipped": 0, "failed": 0}
    if not beats and not stills:
        return stats
    options = options or _options_from_config(config)
    configure_flow_globals(options)
    projects = load_projects(options.profiles_file)
    if not projects:
        raise ChannelFlowError("nenhum projeto Flow em profiles.json")
    (run_dir / "logs").mkdir(parents=True, exist_ok=True)
    clips_dir = run_dir / "flow_clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    log(f"contas/projetos: {len(projects)} | flow: {len(beats)} | still: {len(stills)}")

    # Classifica flow: já-prontos (skip), sem-prompt (fail), pendentes.
    pending: list = []
    for beat in beats:
        if beat.clip_file and Path(beat.clip_file).exists():
            log(f"beat {beat.order:03d}: clip Flow já existe; pulando")
            stats["skipped"] += 1
            continue
        if not (getattr(beat, "image_prompt", "") and getattr(beat, "video_prompt", "")):
            log(f"beat {beat.order:03d}: sem image_prompt/video_prompt; pulando")
            stats["failed"] += 1
            continue
        pending.append(beat)

    launched_any = False

    # F1 — LANES (tabs_per_account > 1): N abas da MESMA conta em paralelo.
    # Aditivo: default tabs=1 mantém os caminhos antigos intocados. Beats com
    # imagem aprovada (resume pós-gate) NÃO entram (a FASE A regeraria a
    # imagem); eles seguem pros caminhos sequenciais abaixo, que só animam.
    if options.tabs_per_account > 1:
        lanes_flow = [b for b in pending
                      if not (b.image_file and Path(b.image_file).exists())]
        lanes_stills = [b for b in stills
                        if not (b.clip_file and Path(b.clip_file).exists())
                        and getattr(b, "image_prompt", "")]
        if lanes_flow or lanes_stills:
            try:
                _run_flow_lanes(spec, run_dir, lanes_flow, lanes_stills, projects,
                                options, images_only=images_only)
            except Exception as exc:
                log(f"LANES falhou ({exc}); caindo pros caminhos sequenciais")
            # Crédito de stats dos STILLS gerados pelas lanes NESTA chamada:
            # sem isto, _do_stills() os contaria como "skipped" e o gate
            # anti-vídeo-lixo do run.py (attempted = generated + failed)
            # abortaria falsamente runs bem-sucedidos. Flow beats já são
            # creditados no loop sequencial ("já feito pela fila").
            done_now = [b for b in lanes_stills
                        if b.clip_file and Path(b.clip_file).exists()]
            if done_now:
                stats["generated"] += len(done_now)
                _done_ids = {id(b) for b in done_now}
                stills[:] = [b for b in stills if id(b) not in _done_ids]

    def _do_stills() -> None:
        # TIER "still": só imagem (Nano Banana) -> clip_file = a imagem; o editor
        # anima com Ken Burns (zoom/pan). Mais barato que Veo (sem fase de vídeo).
        nonlocal launched_any
        for beat in stills:
            if beat.clip_file and Path(beat.clip_file).exists():
                log(f"beat {beat.order:03d}: still já existe; pulando")
                stats["skipped"] += 1
                continue
            if not getattr(beat, "image_prompt", ""):
                log(f"beat {beat.order:03d}: still sem image_prompt; pulando")
                stats["failed"] += 1
                continue
            try:
                if launched_any:
                    _d = F.submit_delay()
                    log(f"beat {beat.order:03d}: delay anti-burst {_d:.1f}s antes de disparar")
                img = _image_with_retries(beat, run_dir, projects, options)
                beat.image_file = str(img.resolve())
                beat.clip_file = str(img.resolve())  # imagem como clip -> Ken Burns no editor
                save_spec(spec, run_dir / "spec.json")
                launched_any = True
                stats["generated"] += 1
                log(f"beat {beat.order:03d}: still OK (Ken Burns) -> {img.name}")
            except Exception as exc:
                log(f"beat {beat.order:03d}: still FALHOU: {exc}")
                stats["failed"] += 1

    # GATE (item 3): images_only -> gera SÓ as imagens (flow -> image_file; still ->
    # clip_file) e PARA, sem animar os flow. Fluxo: gera barato -> você revisa -> resume.
    if images_only:
        for beat in pending:
            if beat.image_file and Path(beat.image_file).exists():
                stats["generated"] += 1
                continue
            try:
                if launched_any:
                    _d = F.submit_delay()
                    log(f"beat {beat.order:03d}: delay anti-burst {_d:.1f}s antes de disparar")
                img = _image_with_retries(beat, run_dir, projects, options)
                beat.image_file = str(img.resolve())
                save_spec(spec, run_dir / "spec.json")
                launched_any = True
                stats["generated"] += 1
                log(f"beat {beat.order:03d}: imagem flow OK (aguardando aprovação) -> {img.name}")
            except Exception as exc:
                log(f"beat {beat.order:03d}: imagem FALHOU: {exc}")
                stats["failed"] += 1
        _do_stills()
        log("GATE: imagens geradas em flow_images/ (flow) e flow_clips/ (still). Revise e "
            "rode 'run.py --channel <c> --from-spec <run_dir>/spec.json' p/ animar + montar.")
        return stats

    # MODO FILA (Onda 2): >= 2 cenas flow FRESCAS -> 2 fases (N vídeos em voo + delays).
    # Cenas que já têm imagem (resume após o gate) NÃO vão pra fila: a fila regera a
    # imagem na FASE A, o que descartaria a imagem aprovada. Essas vão pro sequencial,
    # que reusa a imagem aprovada (beat.image_file) e só anima.
    fresh = [b for b in pending if not (b.image_file and Path(b.image_file).exists())]
    if options.tabs_per_account <= 1 and options.queue and len(fresh) >= 2:
        try:
            _run_flow_queue(spec, run_dir, clips_dir, fresh, projects[0], options)
        except Exception as exc:
            log(f"FILA falhou ({exc}); usando sequencial nos pendentes")

    # SEQUENCIAL flow: 1 cena, resume de imagem aprovada, ou fallback da fila.
    for beat in pending:
        if beat.clip_file and Path(beat.clip_file).exists():
            stats["generated"] += 1  # já feito pela fila
            continue
        try:
            if launched_any:
                _d = F.submit_delay()  # 5-15s entre disparos (anti-ban / anti-burst)
                log(f"beat {beat.order:03d}: delay anti-burst {_d:.1f}s antes de disparar")
            if beat.image_file and Path(beat.image_file).exists():
                image_path = Path(beat.image_file)
            else:
                image_path = _image_with_retries(beat, run_dir, projects, options)
                beat.image_file = str(image_path.resolve())
                save_spec(spec, run_dir / "spec.json")
            video_path = _video_with_retries(beat, image_path, run_dir, projects, options)
            beat.clip_file = str(video_path.resolve())
            save_spec(spec, run_dir / "spec.json")
            launched_any = True
            stats["generated"] += 1
        except Exception as exc:
            log(f"beat {beat.order:03d}: FALHOU: {exc}")
            stats["failed"] += 1

    _do_stills()
    return stats


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Teste do Flow do auto_channel (gera 1 imagem p/ validar login).")
    ap.add_argument("--smoke", action="store_true", help="gera 1 imagem de teste e sai")
    ap.add_argument("--prompt", default="cinematic photorealistic close-up of a diesel truck engine, dramatic lighting")
    ap.add_argument("--storage", action="store_true", help="usa storage.json (cookies) em vez do perfil persistente do Chrome")
    ap.add_argument("--visivel", action="store_true", help="mostra a janela do Chrome (em vez de offscreen)")
    ap.add_argument("--video", action="store_true", help="anima a imagem (image->Veo i2v) em vez de só gerar imagem")
    ap.add_argument("--video-prompt", default="slow cinematic push-in on the diesel engine, internal parts subtly vibrating, warm light flickering, shallow depth of field")
    args = ap.parse_args()
    if args.smoke:
        opts = FlowOptions(persistent=not args.storage, offscreen=not args.visivel)
        configure_flow_globals(opts)
        log(f"modo de login: {'perfil persistente do Chrome' if opts.persistent else 'storage.json (cookies)'}"
            f" | janela: {'visível' if not opts.offscreen else 'offscreen'}")
        projs = load_projects()
        if not projs:
            raise SystemExit("sem projetos (profiles.json)")
        out = ENGINE_DIR.parent / "runs" / "_flow_smoke"
        out.mkdir(parents=True, exist_ok=True)
        (out / "logs").mkdir(exist_ok=True)
        if args.video:
            # Anima uma imagem existente (reusa beat_001.jpg se houver) -> Veo i2v.
            img = out / "flow_images" / "beat_001.jpg"
            if not img.exists():
                fake_i = SimpleNamespace(order=1, image_prompt=args.prompt)
                with sync_playwright() as pw:
                    img = _generate_image(pw, beat=fake_i, run_dir=out, project=projs[0], options=opts)
            log(f"animando imagem (i2v): {img.name}")
            fake_v = SimpleNamespace(order=1, video_prompt=args.video_prompt)
            vid = _generate_video(beat=fake_v, image_path=img, run_dir=out, project=projs[0], options=opts)
            print("SMOKE VIDEO OK ->", vid)
        else:
            fake = SimpleNamespace(order=1, image_prompt=args.prompt)
            with sync_playwright() as pw:
                img = _generate_image(pw, beat=fake, run_dir=out, project=projs[0], options=opts)
            print("SMOKE OK ->", img)
    else:
        ap.print_help()
