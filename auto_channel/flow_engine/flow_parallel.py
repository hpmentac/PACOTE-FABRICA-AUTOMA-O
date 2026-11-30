"""flow_parallel.py - prova de conceito de paralelizacao do chain i2v.

Roda N (default 4) chains simultaneamente em N browsers Chromium, cada um
em um projeto Flow diferente, com janelas posicionadas numa grade 2x2 (sem
sobreposicao).

REAPROVEITA todas as funcoes helper de flow_auto.py SEM modifica-lo.

Uso:
    python flow_parallel.py            # roda 4 tasks com prompts default
    python flow_parallel.py --workers 2

Antes de rodar: storage.json valido na mesma pasta (mesmo do flow_auto.py).
"""
from __future__ import annotations

import re
import sys
import time
import threading
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

# Forca UTF-8 no stdout/stderr antes de qualquer print
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from playwright.sync_api import sync_playwright

# Importa helpers de flow_auto SEM modifica-lo
import flow_auto as F
from flow_auto import (
    build_context,
    open_settings_panel,
    select_mode,
    select_model,
    select_aspect,
    select_quantity,
    fill_prompt,
    submit,
    submit_video_and_capture_wid,
    upload_reference_image,
    download_by_media_id,
    WorkflowWatcher,
    diagnostic_dump,
    _wait_done,
    _apply_zoom_crop_110,
    STORAGE,
    BASE,
)

# Pasta separada pra logs/screenshots de debug (network watcher + diag_dump),
# evita spam de arquivos no root do projeto.
_DEBUG_DIR = BASE / "_debug"
_DEBUG_DIR.mkdir(exist_ok=True)


# --------------------------------------------------------------------------- #
# Logging thread-safe
# --------------------------------------------------------------------------- #
_log_lock = threading.Lock()


def plog(task_id: int, msg: str) -> None:
    with _log_lock:
        line = f"[{time.strftime('%H:%M:%S')}][T{task_id}] {msg}"
        try:
            print(line, flush=True)
        except UnicodeEncodeError:
            enc = (getattr(sys.stdout, "encoding", None) or "utf-8")
            print(line.encode(enc, errors="replace").decode(enc, errors="replace"),
                  flush=True)


# --------------------------------------------------------------------------- #
# Helpers de mode-switch robustos (paralelismo gera CPU contention que faz o
# select_mode silenciosamente nao mudar de aba; verificamos o estado real
# da UI procurando o dropdown especifico do modo desejado).
# --------------------------------------------------------------------------- #
_IMG_DROP_RE = re.compile(r"(Nano|🍌).*arrow_drop_down", re.I)
_VID_DROP_RE = re.compile(r"(Veo|Omni|Flash).*arrow_drop_down", re.I)


def _mode_dropdown_present(page, mode: str, timeout_ms: int = 2500) -> bool:
    """Confirma que a UI esta no modo desejado checando o dropdown especifico."""
    pat = _VID_DROP_RE if mode == "video" else _IMG_DROP_RE
    try:
        btn = page.get_by_role("button", name=pat).first
        btn.wait_for(state="visible", timeout=timeout_ms)
        return True
    except Exception:
        return False


def ensure_mode(page, mode: str, task_id: int, retries: int = 4) -> bool:
    """Garante que a pagina esta no modo (image|video) pedido.
    Faz select_mode + verifica que o dropdown correto aparece; retry com
    waits crescentes ate retries vezes. Retorna False se nao conseguiu."""
    for attempt in range(retries):
        try:
            open_settings_panel(page)
        except Exception:
            pass
        page.wait_for_timeout(400 + attempt * 400)
        try:
            select_mode(page, mode)
        except Exception:
            pass
        page.wait_for_timeout(700 + attempt * 500)
        if _mode_dropdown_present(page, mode, timeout_ms=2500 + attempt * 1000):
            if attempt > 0:
                plog(task_id, f"modo '{mode}' confirmado (tentativa {attempt+1})")
            return True
        plog(task_id, f"modo '{mode}' nao confirmado (tentativa {attempt+1}/{retries}), retry")
    return False


# --------------------------------------------------------------------------- #
# Task definition
# --------------------------------------------------------------------------- #
@dataclass
class ChainTask:
    task_id: int
    image_prompt: str
    video_prompt: str
    project_url: str
    window_pos: tuple[int, int]
    window_size: tuple[int, int] = (960, 540)
    image_model: str = "Nano Banana 2"
    image_aspect: str = "9:16"
    video_model: str = "Veo 3.1 - Fast"
    video_aspect: str = "9:16"
    video_quantity: int = 1
    quality: str = "720p"
    zoom_crop_110: bool = True
    stealth: bool = False
    storage_path: Path = field(default_factory=lambda: STORAGE)
    persistent: bool = False        # True -> perfil persistente do Chrome (auto_channel)
    account_name: str = "default"   # nome do perfil persistente (.auth/flow-profile-chrome-<nome>)


def _build_for_task(p, task: "ChainTask", launch_args: list, viewport: dict):
    """Abre o browser pro task: perfil PERSISTENTE (Chrome) se task.persistent,
    senao storage.json (cookies). Centraliza a escolha de auth pros runners."""
    if getattr(task, "persistent", False):
        return build_context(
            p, persistent=True, channel="chrome",
            user_data_dir=F._profile_dir_for(task.account_name), storage_path=None,
            launch_args=launch_args, headless=False, viewport=viewport,
            locale="pt-BR", timezone_id="America/Sao_Paulo", stealth=task.stealth,
        )
    return build_context(
        p, storage_path=task.storage_path, launch_args=launch_args,
        headless=False, viewport=viewport, locale="pt-BR", stealth=task.stealth,
    )


# --------------------------------------------------------------------------- #
# Hooks de log: redireciona o `log()` global do flow_auto p/ ter prefixo de task
# durante a execucao da thread. Como o log nao recebe task_id, usamos um
# wrapper monkey-patch APENAS dentro do escopo da thread, via contextvars.
# Solucao mais simples: nao patch, so logamos via plog() onde podemos e deixamos
# o log() default do flow_auto sair sem prefixo (vai aparecer misturado, mas
# Playwright actions sao geralmente rapidas). Aceitavel pra prova de conceito.
# --------------------------------------------------------------------------- #


def _do_phase_2_video(
    page, watcher, task: "ChainTask", img_path: Path, out_dir: Path, L,
) -> tuple[bool, Path | None]:
    """Executa a fase 2 (video) num browser ja aberto. Retorna (ok, vid_path).
    Stagger de 1s * task_id antes do upload pra espacar uploads concorrentes."""
    L("FASE 2 video")
    if not ensure_mode(page, "video", task.task_id):
        L("FALHA: nao consegui entrar em modo VIDEO")
        diagnostic_dump(page, f"par_t{task.task_id}_vid_mode_fail")
        return False, None
    select_model(page, task.video_model)
    page.wait_for_timeout(400)
    select_aspect(page, task.video_aspect)
    select_quantity(page, task.video_quantity)
    page.wait_for_timeout(400)

    # Stagger por-task antes do upload (apenas wave inicial, primeiros 8 tasks).
    # Tasks posteriores ja estao naturalmente espacadas pela duracao variavel
    # dos chains anteriores.
    if task.task_id <= 8:
        stagger = (task.task_id - 1) * 1.0
        if stagger > 0:
            L(f"stagger upload {stagger:.1f}s (wave inicial)")
            F.jitter_sleep(stagger)

    ok = upload_reference_image(page, img_path)
    if not ok:
        L("upload da imagem gerada falhou")
        diagnostic_dump(page, f"par_t{task.task_id}_upload_fail")
        return False, None

    baseline = set(watcher.workflows.keys())
    fill_prompt(page, task.video_prompt)
    submit(page)

    L("aguardando video...")
    vid_status, vid_done = _wait_done(
        page, watcher, task.video_prompt, baseline, timeout_total=900,
    )
    if vid_status == "quota":
        L("LIMITE/QUOTA atingido nesta conta - considere trocar de profile (--workers que use outra conta).")
    if vid_status != "ok":
        L(f"FALHA video: status={vid_status}")
        diagnostic_dump(page, f"par_t{task.task_id}_vid_{vid_status}")
        return False, None

    media_id = vid_done.get("primaryMediaId", "")
    display_name = vid_done.get("displayName", "")
    L(f"video DONE: {display_name!r}")
    try:
        vid_path = download_by_media_id(page, media_id, display_name, out_dir)
        return True, vid_path
    except Exception as e:
        L(f"erro download video: {e}")
        return False, None


def _retry_phase_2(
    task: "ChainTask", img_path: Path, out_dir: Path, p_args_helper: dict,
) -> tuple[bool, Path | None]:
    """Reabre um browser novo e tenta a fase 2 (video) reusando a imagem ja
    gerada. Usado quando a fase 2 falha no primeiro browser. 1 tentativa so."""
    L = lambda msg: plog(task.task_id, f"[RETRY] {msg}")
    wx, wy = p_args_helper["wx"], p_args_helper["wy"]
    ww, wh = p_args_helper["ww"], p_args_helper["wh"]
    with sync_playwright() as p:
        browser, ctx, page = build_context(
            p, storage_path=task.storage_path,
            launch_args=[f"--window-position={wx},{wy}", f"--window-size={ww},{wh}"],
            headless=False, viewport={"width": 1280, "height": 800}, locale="pt-BR",
            stealth=task.stealth,
        )
        try:
            watcher = WorkflowWatcher(
                debug_file=_DEBUG_DIR / f"network_debug_t{task.task_id}_retry.log"
            )
            watcher.attach(page)
            L(f"abrindo {task.project_url[-12:]}")
            page.goto(task.project_url, wait_until="domcontentloaded")
            page.wait_for_timeout(3500)
            return _do_phase_2_video(page, watcher, task, img_path, out_dir, L)
        finally:
            try:
                ctx.close()
            except Exception:
                pass
            try:
                browser.close()
            except Exception:
                pass


def run_one_chain(task: ChainTask, out_dir: Path) -> list[Path]:
    """Roda 1 chain i2v em browser proprio, na sua propria janela.
    Mirror funcional do run_chain_image_to_video MAS com:
      - posicao+tamanho de janela explicitos
      - watcher debug-file por-task (sem race condition)
      - retry de fase 2 em browser novo se a 1a tentativa falhar
    """
    L = lambda msg: plog(task.task_id, msg)
    downloaded: list[Path] = []
    img_path: Path | None = None
    video_ok = False

    with sync_playwright() as p:
        wx, wy = task.window_pos
        ww, wh = task.window_size
        # IMPORTANTE: viewport NAO matches window-size. Viewport (DOM render)
        # fica em 1280x800 padrao, senao a UI responsiva do Flow colapsa tabs
        # em viewports estreitos (960x540). A janela visivel continua 960x540
        # — Playwright usa selectors no DOM, nao na area visivel.
        # locale=pt-BR forca UI em portugues (selectors procuram "Criar",
        # "Imagem", "Vídeo" etc - sem isso URLs sem /pt-br/ servem UI em ingles
        # e botoes viram "Create"/"Image"/"Video" e os selectors falham).
        browser, ctx, page = build_context(
            p, storage_path=task.storage_path,
            launch_args=[f"--window-position={wx},{wy}", f"--window-size={ww},{wh}"],
            headless=False, viewport={"width": 1280, "height": 800}, locale="pt-BR",
            stealth=task.stealth,
        )

        try:
            watcher = WorkflowWatcher(
                debug_file=_DEBUG_DIR / f"network_debug_t{task.task_id}.log"
            )
            watcher.attach(page)

            L(f"abrindo {task.project_url[-12:]}")
            page.goto(task.project_url, wait_until="domcontentloaded")
            page.wait_for_timeout(3500)

            # ============ FASE 1: IMAGEM ============
            L("FASE 1 imagem")
            if not ensure_mode(page, "image", task.task_id):
                L("FALHA: nao consegui entrar em modo IMAGEM")
                diagnostic_dump(page, f"par_t{task.task_id}_img_mode_fail")
                return downloaded
            select_model(page, task.image_model)
            page.wait_for_timeout(400)
            select_aspect(page, task.image_aspect)
            select_quantity(page, 1)
            page.wait_for_timeout(400)

            baseline = set(watcher.workflows.keys())
            fill_prompt(page, task.image_prompt)
            submit(page)

            L("aguardando imagem...")
            img_status, img_done = _wait_done(
                page, watcher, task.image_prompt, baseline, timeout_total=600,
            )
            if img_status == "quota":
                L("LIMITE/QUOTA atingido nesta conta - considere trocar de profile.")
            if img_status != "ok":
                L(f"FALHA imagem: status={img_status}")
                diagnostic_dump(page, f"par_t{task.task_id}_img_{img_status}")
                return downloaded

            media_id = img_done.get("primaryMediaId", "")
            display_name = img_done.get("displayName", "")
            L(f"imagem DONE: {display_name!r}")
            try:
                img_path = download_by_media_id(page, media_id, display_name, out_dir)
            except Exception as e:
                L(f"erro download imagem: {e}")
                return downloaded
            downloaded.append(img_path)

            # ============ FASE 2: VIDEO ============
            video_ok, vid_path = _do_phase_2_video(
                page, watcher, task, img_path, out_dir, L,
            )
            if video_ok and vid_path:
                downloaded.append(vid_path)
        finally:
            try:
                ctx.close()
            except Exception:
                pass
            try:
                browser.close()
            except Exception:
                pass

    # RETRY fase 2 em browser NOVO se falhou (mantem img_path ja baixada)
    if not video_ok and img_path is not None:
        plog(task.task_id, "RETRY: abrindo browser novo p/ refazer fase 2")
        time.sleep(2.0)  # gap antes do retry
        video_ok, vid_path = _retry_phase_2(task, img_path, out_dir, p_args_helper={
            "wx": wx, "wy": wy, "ww": ww, "wh": wh,
        })
        if video_ok and vid_path:
            downloaded.append(vid_path)

    # Pos-proc: zoom 110% + delete imagem intermediaria
    if video_ok and task.zoom_crop_110:
        for f in downloaded:
            if f.suffix.lower() in (".mp4", ".webm", ".mov"):
                _apply_zoom_crop_110(f)
    if video_ok and img_path:
        try:
            img_path.unlink()
            L(f"imagem intermediaria removida: {img_path.name}")
            downloaded = [f for f in downloaded if f != img_path]
        except Exception as e:
            L(f"warn delete imagem: {e}")

    return downloaded


def run_parallel(tasks: list[ChainTask], out_dir: Path) -> dict[int, list[Path]]:
    """Roda N tasks em paralelo via ThreadPoolExecutor."""
    results: dict[int, list[Path]] = {}
    with ThreadPoolExecutor(max_workers=len(tasks)) as ex:
        futures = {ex.submit(run_one_chain, t, out_dir): t for t in tasks}
        for fut in as_completed(futures):
            t = futures[fut]
            try:
                results[t.task_id] = fut.result()
            except Exception as e:
                plog(t.task_id, f"EXCEPTION na thread: {type(e).__name__}: {e}")
                results[t.task_id] = []
    return results


# --------------------------------------------------------------------------- #
# Defaults
# --------------------------------------------------------------------------- #
DEFAULT_PROJECTS = [
    "https://labs.google/fx/pt-br/tools/flow/project/9881eac6-d89b-4ceb-9616-3e501c85fd80",
    "https://labs.google/fx/pt-br/tools/flow/project/5596b6ef-7345-4954-a778-e91124b876f2",
    "https://labs.google/fx/pt-br/tools/flow/project/4fe43a2e-83dd-4187-8afd-b7488c1c1b36",
    "https://labs.google/fx/pt-br/tools/flow/project/3d0fef70-d6cb-47f5-9f8d-f6b36e7f80ff",
]

DEFAULT_PAIRS = [
    ("retrato de viking guerreiro com barba ruiva e capacete chifrudo, fotografia hiperrealista cinematica",
     "o viking ergue o machado e da um grito de guerra"),
    ("fotografia hiperrealista de medusa com cobras douradas no cabelo em templo grego ao por do sol",
     "as cobras se movem suavemente enquanto medusa olha pra camera"),
    ("samurai ancestral em armadura preta numa floresta de bambu com luz dourada",
     "samurai saca a katana lentamente em uma corrente de vento"),
    ("rainha do gelo em vestido azul cristalino sentada em trono de neve",
     "a rainha estende a mao e flocos de neve dancam ao redor"),
]

# Default Grade 2x2 (1920x1080 dividido em 4 quadrantes) - usado se nao
# passar --monitor-* args. Substituido por _grid_for_monitor() em runtime.
GRID_2X2 = [(0, 0), (960, 0), (0, 540), (960, 540)]


# --------------------------------------------------------------------------- #
# Enumeracao de monitores (Windows / multi-monitor)
# --------------------------------------------------------------------------- #
def list_monitors() -> list[dict]:
    """Lista monitores via Windows API. Retorna [{x,y,w,h,primary}, ...].
    Coordenadas sao no virtual screen (monitor a esquerda do primario tem x<0).
    """
    import ctypes
    from ctypes import wintypes
    try:
        user32 = ctypes.windll.user32
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG),
            ]

        MONITORINFOF_PRIMARY = 0x00000001

        class MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", RECT),
                ("rcWork", RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        MonitorEnumProc = ctypes.WINFUNCTYPE(
            ctypes.c_int, wintypes.HMONITOR, wintypes.HDC,
            ctypes.POINTER(RECT), wintypes.LPARAM,
        )

        results: list[dict] = []

        def cb(hMon, hdc, lprcMon, dwData):
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if user32.GetMonitorInfoW(hMon, ctypes.byref(mi)):
                r = mi.rcMonitor
                results.append({
                    "x": int(r.left),
                    "y": int(r.top),
                    "w": int(r.right - r.left),
                    "h": int(r.bottom - r.top),
                    "primary": bool(mi.dwFlags & MONITORINFOF_PRIMARY),
                })
            return 1

        user32.EnumDisplayMonitors(0, 0, MonitorEnumProc(cb), 0)
        # Ordena com primary primeiro
        results.sort(key=lambda m: (not m["primary"], m["x"]))
        return results
    except Exception:
        # Fallback: 1 monitor 1920x1080
        return [{"x": 0, "y": 0, "w": 1920, "h": 1080, "primary": True}]


def grid_for_monitor(
    monitor: dict, workers: int = 4,
) -> tuple[list[tuple[int, int]], tuple[int, int]]:
    """Dado um monitor {x,y,w,h} e numero de workers, retorna (posicoes, tamanho).
    Layouts:
      1-2 workers   -> 2x1 grid (lado a lado)
      3-4 workers   -> 2x2 grid
      5-8 workers   -> 4x2 grid (4 colunas, 2 linhas)
    Janela visivel encolhe; viewport (DOM render) sempre 1280x800.
    """
    mx, my = monitor["x"], monitor["y"]
    mw, mh = monitor["w"], monitor["h"]
    if workers <= 2:
        ww, wh = mw // 2, mh
        grid = [(mx, my), (mx + ww, my)]
    elif workers <= 4:
        ww, wh = mw // 2, mh // 2
        grid = [
            (mx + 0,  my + 0),
            (mx + ww, my + 0),
            (mx + 0,  my + wh),
            (mx + ww, my + wh),
        ]
    else:
        # 4x2 grid (ate 8 workers).
        # IMPORTANTE: subtrair decoracoes do Chromium ANTES de dividir, senao
        # a borda direita da coluna 4 e a borda inferior da linha 2 vazam
        # pro proximo monitor / pra cima da taskbar.
        # Chrome window decoration: ~10px lateral, ~35px title bar.
        # Taskbar Windows: ~45px (bottom).
        deco_w_total = 30   # 4 colunas com pequena folga lateral
        deco_h_total = 80   # title bar x2 linhas + taskbar
        usable_w = max(mw - deco_w_total, 1200)
        usable_h = max(mh - deco_h_total, 700)
        ww, wh = usable_w // 4, usable_h // 2
        grid = []
        for row in range(2):
            for col in range(4):
                grid.append((mx + col * ww, my + row * wh))
    return grid[:max(workers, len(grid))], (ww, wh)


def load_profiles(profiles_file: Path | None = None) -> list[dict]:
    """Carrega profiles.json no formato:
       {"profiles": [{"name": ..., "storage": "storage.json", "projects": [...]}]}
    Retorna lista de dicts com 'storage' resolvido p/ Path absoluto."""
    import json
    if profiles_file is None:
        profiles_file = BASE / "profiles.json"
    if not profiles_file.exists():
        return []
    try:
        data = json.loads(profiles_file.read_text(encoding="utf-8"))
        profs = data.get("profiles", [])
        for p in profs:
            # Resolve storage path relativo a profiles.json
            p["storage"] = (profiles_file.parent / p["storage"]).resolve()
        return profs
    except Exception as e:
        print(f"AVISO: erro lendo profiles.json: {e}")
        return []


def interleave_projects(profiles: list[dict]) -> list[tuple[str, Path]]:
    """Intercala os projetos das contas em round-robin, para que abas
    consecutivas usem contas DIFERENTES (espalha a carga/quota):
      aba1=contaA proj1, aba2=contaB proj1, aba3=contaA proj2, aba4=contaB proj2...
    Assim, 2 abas = 1 conta cada; 3 abas = 2 de uma + 1 de outra; e assim por
    diante. Com 1 unico profile, vira a ordem normal daquele profile.
    Contas com menos projetos simplesmente saem do rodizio quando esgotam."""
    queues = [(prof["storage"], list(prof.get("projects", []))) for prof in profiles]
    out: list[tuple[str, Path]] = []
    while any(q for _, q in queues):
        for storage, q in queues:
            if q:
                out.append((q.pop(0), storage))
    return out


# --------------------------------------------------------------------------- #
# Fila batch com pool de project URLs (workers reciclam URLs ao terminar)
# --------------------------------------------------------------------------- #
def run_batch_parallel(
    pairs: list[tuple[str, str]],
    projects: list[tuple[str, Path]],
    workers: int,
    out_dir: Path,
    image_model: str = "Nano Banana 2",
    image_aspect: str = "9:16",
    video_model: str = "Veo 3.1 - Fast",
    video_aspect: str = "9:16",
    video_quantity: int = 1,
    quality: str = "720p",
    zoom_crop_110: bool = True,
    monitor: dict | None = None,
    offscreen: bool = False,
    window_size_override: tuple[int, int] | None = None,
    stealth: bool = False,
) -> dict[int, list[Path]]:
    """Processa N pares de prompts em paralelo usando pool de (url, storage).

    - workers: numero de threads concorrentes (1-8)
    - projects: lista de tuplas (project_url, storage_path) - cada URL tem
      seu storage_state associado (cookies do profile dono daquele projeto)
    - cada thread pega 1 (url, storage) livre do pool, roda 1 chain, devolve
    - duas threads NUNCA usam a mesma URL/storage ao mesmo tempo
    - monitor={x,y,w,h}: onde dispor a grade (None = primario)
    - offscreen=True: janelas em -3000,-3000 (escondidas)
    """
    import queue as _q
    workers = max(1, min(workers, len(projects), 8))

    # Calcula grade e tamanho da janela conforme workers + monitor
    if offscreen:
        grid = [(-3000, -3000)] * workers
        window_size = (1280, 800)
    else:
        if not monitor:
            monitor = {"x": 0, "y": 0, "w": 1920, "h": 1080, "primary": True}
        grid, window_size = grid_for_monitor(monitor, workers)
    # Override se passado explicitamente
    if window_size_override is not None:
        window_size = window_size_override

    # Pool de (url, storage_path, window_pos) — workers pegam e devolvem
    url_pool: "_q.Queue[tuple[str, Path, tuple[int,int]]]" = _q.Queue()
    for i in range(workers):
        url, storage = projects[i]
        url_pool.put((url, storage, grid[i]))

    results: dict[int, list[Path]] = {}

    # Stagger inicial pra reduzir spike de CPU/render quando 4 chromium iniciam
    # simultaneamente (cada worker espera task_id*1.5s antes de comecar).
    start_counter = {"n": 0}
    start_lock = threading.Lock()

    def runner(pair_idx: int, img_prompt: str, vid_prompt: str) -> tuple[int, list[Path]]:
        # Stagger apenas pras N primeiras tasks (os retoques posteriores
        # ja estao naturalmente espacados conforme tarefas anteriores terminam)
        with start_lock:
            start_counter["n"] += 1
            stagger = start_counter["n"] <= workers
        if stagger:
            F.jitter_sleep((pair_idx % workers) * 1.5)
        url, storage, pos = url_pool.get()
        try:
            task = ChainTask(
                task_id=pair_idx,
                image_prompt=img_prompt,
                video_prompt=vid_prompt,
                project_url=url,
                window_pos=pos,
                window_size=window_size,
                image_model=image_model,
                image_aspect=image_aspect,
                video_model=video_model,
                video_aspect=video_aspect,
                video_quantity=video_quantity,
                quality=quality,
                zoom_crop_110=zoom_crop_110,
                stealth=stealth,
                storage_path=storage,
            )
            plog(pair_idx, f"START url=...{url[-12:]} storage={storage.name} pos={pos}")
            files = run_one_chain(task, out_dir)
            plog(pair_idx, f"FIM {len(files)} arquivo(s)")
            return pair_idx, files
        finally:
            url_pool.put((url, storage, pos))

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = {
            ex.submit(runner, i + 1, img, vid): i + 1
            for i, (img, vid) in enumerate(pairs)
        }
        for fut in as_completed(futures):
            pid = futures[fut]
            try:
                pid_done, files = fut.result()
                results[pid_done] = files
            except Exception as e:
                plog(pid, f"EXCEPTION: {type(e).__name__}: {e}")
                results[pid] = []
    return results


# --------------------------------------------------------------------------- #
# Fase 5: concurrent in-flight com maquina de 2 estagios (imagem -> video)
# dentro de UM projeto. O ato de configurar a UI + submeter eh serial (UI e
# compartilhada); a ESPERA/render dos videos (gargalo Veo ~100-240s) roda
# concorrente no servidor — ate `in_flight` videos em voo por projeto.
# --------------------------------------------------------------------------- #
def _prepare_unit_video(page, watcher, task: "ChainTask", u: dict, out_dir: Path, L) -> bool:
    """Estagio 1 (imagem, bloqueante e rapido) + submete o video (NAO espera).
    Sucesso -> seta u['wid_vid']/u['t_submit'], stage=VID_SUBMITTED, retorna True.
    Falha   -> stage=FAIL, retorna False."""
    i = u["i"]
    # --- Estagio imagem ---
    if not ensure_mode(page, "image", task.task_id):
        L(f"unit {i+1}: nao entrou em modo IMAGEM"); u["stage"] = "FAIL"; return False
    select_model(page, task.image_model)
    page.wait_for_timeout(300)
    select_aspect(page, task.image_aspect)
    select_quantity(page, 1)
    page.wait_for_timeout(300)
    # baseline ANTES de submeter a imagem -> a imagem sera o unico workflow novo
    base_img = set(watcher.workflows.keys())
    fill_prompt(page, u["img"])
    submit(page)
    L(f"unit {i+1}: imagem submetida, aguardando...")
    status, done = _wait_done(page, watcher, u["img"], base_img, timeout_total=600)
    if status != "ok":
        L(f"unit {i+1}: imagem falhou (status={status})"); u["stage"] = "FAIL"; return False
    media_id = done.get("primaryMediaId", "")
    dn = done.get("displayName", "")
    try:
        u["img_path"] = download_by_media_id(page, media_id, dn, out_dir)
    except Exception as e:
        L(f"unit {i+1}: erro download imagem: {e}"); u["stage"] = "FAIL"; return False
    # --- Estagio video (submete, NAO espera) ---
    if not ensure_mode(page, "video", task.task_id):
        L(f"unit {i+1}: nao entrou em modo VIDEO"); u["stage"] = "FAIL"; return False
    select_model(page, task.video_model)
    page.wait_for_timeout(300)
    select_aspect(page, task.video_aspect)
    select_quantity(page, task.video_quantity)
    page.wait_for_timeout(300)
    if not upload_reference_image(page, u["img_path"]):
        L(f"unit {i+1}: upload da referencia falhou"); u["stage"] = "FAIL"; return False
    # baseline ANTES de submeter o video: inclui o workflow da IMAGEM desta unit
    # (e tudo anterior) -> o workflow do VIDEO sera o unico "novo" a casar.
    u["baseline"] = set(watcher.workflows.keys())
    fill_prompt(page, u["vid"])
    submit(page)
    u["t_submit"] = time.time()
    u["stage"] = "VID_SUBMITTED"
    L(f"unit {i+1}: VIDEO submetido - em voo")
    return True


def run_concurrent_in_project(task: "ChainTask", pairs: list, out_dir: Path, in_flight: int) -> list[Path]:
    """Roda N pares (img_prompt, vid_prompt) num UNICO projeto com ate in_flight
    VIDEOS em voo. Retorna a lista de paths de video baixados."""
    L = lambda msg: plog(task.task_id, msg)
    in_flight = max(1, int(in_flight))
    downloaded: list[Path] = []
    units = [
        {"i": i, "img": ip, "vid": vp, "stage": "PENDING",
         "img_path": None, "baseline": set(), "t_submit": None}
        for i, (ip, vp) in enumerate(pairs)
    ]
    pending = list(units)
    inflight: list[dict] = []
    claimed: set[str] = set()   # workflowIds de videos ja baixados (dedup)
    VID_STALL_S = 600

    with sync_playwright() as p:
        wx, wy = task.window_pos
        ww, wh = task.window_size
        browser, ctx, page = build_context(
            p, storage_path=task.storage_path,
            launch_args=[f"--window-position={wx},{wy}", f"--window-size={ww},{wh}"],
            headless=False, viewport={"width": 1280, "height": 800},
            locale="pt-BR", stealth=task.stealth,
        )
        watcher = WorkflowWatcher(
            debug_file=_DEBUG_DIR / f"network_concurrent_t{task.task_id}.log"
        )
        watcher.attach(page)
        try:
            L(f"[INFLIGHT={in_flight}] abrindo {task.project_url[-12:]} ({len(pairs)} pares)")
            page.goto(task.project_url, wait_until="domcontentloaded")
            page.wait_for_timeout(3500)

            last_dlg = 0.0
            while pending or inflight:
                if watcher.quota_exceeded:
                    L(f"QUOTA/LIMITE ({watcher.quota_reason}) - abortando projeto")
                    break
                # Aviso/dialogo na tela (confirmar/rejeitar) travou a geracao?
                if watcher.dialog_blocked:
                    L("AVISO NA TELA bloqueou a geracao - abortando projeto "
                      "(print+texto em _debug/aviso_*.png/.txt)")
                    break
                _now = time.time()
                if _now - last_dlg >= 6:
                    last_dlg = _now
                    if F.capture_warning_dialog(page, tag=f"concurrent_t{task.task_id}"):
                        watcher.dialog_blocked = True
                        L("AVISO NA TELA bloqueou a geracao - abortando projeto "
                          "(print+texto em _debug/aviso_*.png/.txt)")
                        break

                # 1) Drena videos prontos (libera slot). baseline da unit exclui
                # a imagem dela; claimed exclui videos de outras units ja baixados.
                for u in inflight[:]:
                    done = watcher.find_done_for_prompt(u["vid"], u["baseline"] | claimed)
                    if done:
                        claimed.add(done.get("workflowId", ""))
                        media_id = done.get("primaryMediaId", "")
                        dn = done.get("displayName", "")
                        try:
                            vp = download_by_media_id(page, media_id, dn, out_dir)
                            if task.zoom_crop_110 and vp.suffix.lower() in (".mp4", ".webm", ".mov"):
                                _apply_zoom_crop_110(vp)
                            downloaded.append(vp)
                            L(f"unit {u['i']+1}: video OK -> {vp.name}")
                        except Exception as e:
                            L(f"unit {u['i']+1}: erro download video: {e}")
                        if u["img_path"]:
                            try:
                                u["img_path"].unlink()
                            except Exception:
                                pass
                        inflight.remove(u)
                        u["stage"] = "DONE"
                        continue
                    # deteccao por estado: video reportou falha -> libera slot CEDO
                    failed = watcher.find_failed_for_prompt(u["vid"], u["baseline"] | claimed)
                    if failed:
                        claimed.add(failed.get("workflowId", ""))
                        L(f"unit {u['i']+1}: video FALHOU (status={failed.get('mediaStatus')})")
                        inflight.remove(u)
                        u["stage"] = "FAIL"
                        continue
                    if u["t_submit"] and (time.time() - u["t_submit"] > VID_STALL_S):
                        L(f"unit {u['i']+1}: video STALL (>{VID_STALL_S}s) - desistindo")
                        inflight.remove(u)
                        u["stage"] = "FAIL"

                # 2) Preenche slot livre com a proxima unit (serial ate submeter o video)
                if len(inflight) < in_flight and pending:
                    u = pending.pop(0)
                    if _prepare_unit_video(page, watcher, task, u, out_dir, L):
                        inflight.append(u)
                        # delay anti-ban entre submissoes consecutivas (5-15s default)
                        _d = F.submit_delay()
                        if _d:
                            L(f"delay anti-ban {_d:.1f}s antes do proximo submit")
                elif inflight:
                    # slot cheio ou sem pending: espera e drena de novo
                    F.jitter_wait(page, 4000)
                else:
                    break
        finally:
            try:
                ctx.close()
            except Exception:
                pass
            try:
                browser.close()
            except Exception:
                pass

    n_ok = sum(1 for u in units if u["stage"] == "DONE")
    L(f"[INFLIGHT FIM] {n_ok}/{len(units)} videos OK")
    return downloaded


def run_two_phase_in_project(task: "ChainTask", pairs: list, out_dir: Path, in_flight: int, on_done=None,
                             *, on_image_done=None, keep_images: bool = False, governor=None) -> list[Path]:
    """Modo 2 FASES num UNICO projeto:
      FASE A — gera TODAS as imagens (serial, modo image trocado 1x SO).
               Pareamento garantido: processa 1 por vez e salva img_path no
               proprio objeto da unidade (sem ambiguidade).
      FASE B — troca p/ video 1x e gera TODOS os videos (concurrent in-flight).
               Cada unidade anexa a SUA imagem + seu vid_prompt (mesmo indice);
               o workflowId do video e capturado no submit -> download certo
               mesmo com prompts identicos.
    Reduz a troca de modo de 2N para 2 (mais robusto em lote grande).

    Params F1 (todos opcionais; defaults = comportamento antigo):
      pairs          aceita (img_prompt, vid_prompt|None|"") — unidade SEM vid é
                     "só-imagem": termina na FASE A (still/gate), não entra na FASE B.
      on_image_done  callback (i, img_path) após CADA imagem baixada na FASE A;
                     se retornar um Path, ele substitui o img_path da unidade
                     (permite copiar/renomear antes do i2v).
      keep_images    True = NÃO deleta a imagem-âncora após baixar o vídeo.
      governor       objeto com .acquire() chamado antes de CADA submissão
                     (imagem e vídeo) — anti-burst POR CONTA com N abas
                     (ver flow_lanes.LaneGovernor).
    """
    L = lambda msg: plog(task.task_id, msg)
    in_flight = max(1, int(in_flight))
    downloaded: list[Path] = []
    units = [
        {"i": i, "img": ip, "vid": vp, "stage": "PENDING",
         "img_path": None, "wid_vid": None, "t_submit": None}
        for i, (ip, vp) in enumerate(pairs)
    ]
    claimed: set[str] = set()
    VID_STALL_S = 600

    with sync_playwright() as p:
        wx, wy = task.window_pos
        ww, wh = task.window_size
        browser, ctx, page = _build_for_task(
            p, task,
            [f"--window-position={wx},{wy}", f"--window-size={ww},{wh}"],
            {"width": 1280, "height": 800},
        )
        watcher = WorkflowWatcher(
            debug_file=_DEBUG_DIR / f"network_2phase_t{task.task_id}.log"
        )
        watcher.attach(page)
        try:
            L(f"[2FASES] abrindo {task.project_url[-12:]} ({len(pairs)} pares)")
            page.goto(task.project_url, wait_until="domcontentloaded")
            page.wait_for_timeout(3500)

            # ===================== FASE A: TODAS AS IMAGENS =====================
            L(f"[2FASES] FASE A: gerando {len(units)} imagens (modo image)")
            if not ensure_mode(page, "image", task.task_id):
                L("FALHA: nao entrou em modo IMAGEM"); return downloaded
            select_model(page, task.image_model)
            page.wait_for_timeout(300)
            select_aspect(page, task.image_aspect)
            select_quantity(page, 1)
            page.wait_for_timeout(300)
            for u in units:
                if watcher.quota_exceeded:
                    L(f"QUOTA/LIMITE ({watcher.quota_reason}) - abortando")
                    break
                if watcher.dialog_blocked:
                    L("AVISO NA TELA bloqueou a geracao - abortando "
                      "(print+texto em _debug/aviso_*.png/.txt)")
                    break
                if governor:
                    governor.acquire()
                base = set(watcher.workflows.keys())
                fill_prompt(page, u["img"])
                submit(page, watcher)
                status, done = _wait_done(page, watcher, u["img"], base, timeout_total=600)
                if status == "dialog":
                    L("AVISO NA TELA bloqueou a geracao - abortando FASE A "
                      "(print+texto em _debug/aviso_*.png/.txt)")
                    u["stage"] = "FAIL"
                    break
                if status != "ok":
                    L(f"imagem {u['i']+1}/{len(units)} falhou (status={status})")
                    u["stage"] = "FAIL"
                    continue
                try:
                    u["img_path"] = download_by_media_id(
                        page, done.get("primaryMediaId", ""), done.get("displayName", ""), out_dir)
                    L(f"imagem {u['i']+1}/{len(units)} OK")
                except Exception as e:
                    L(f"erro download imagem {u['i']+1}: {e}")
                    u["stage"] = "FAIL"
                if u["img_path"] and on_image_done:
                    try:
                        _new = on_image_done(u["i"], u["img_path"])
                        if _new:
                            u["img_path"] = Path(_new)
                    except Exception as e:
                        L(f"on_image_done erro (ignorado): {e}")
                if u["img_path"] and not u["vid"]:
                    u["stage"] = "DONE"  # unidade só-imagem: termina na FASE A

            # ===================== FASE B: TODOS OS VIDEOS =====================
            ready = [u for u in units if u["img_path"] and u["vid"]]
            L(f"[2FASES] FASE B: gerando {len(ready)} videos (modo video, inflight={in_flight})")
            if not ready:
                return downloaded
            if not ensure_mode(page, "video", task.task_id):
                L("FALHA: nao entrou em modo VIDEO"); return downloaded
            select_model(page, task.video_model)
            page.wait_for_timeout(300)
            select_aspect(page, task.video_aspect)
            select_quantity(page, task.video_quantity)
            page.wait_for_timeout(300)

            pending_v = list(ready)
            inflight_v: list[dict] = []
            last_dlg_b = 0.0
            while pending_v or inflight_v:
                if watcher.quota_exceeded:
                    L(f"QUOTA/LIMITE ({watcher.quota_reason}) - abortando")
                    break
                if watcher.dialog_blocked:
                    L("AVISO NA TELA bloqueou a geracao - abortando "
                      "(print+texto em _debug/aviso_*.png/.txt)")
                    break
                _now = time.time()
                if _now - last_dlg_b >= 6:
                    last_dlg_b = _now
                    if F.capture_warning_dialog(page, tag=f"2phase_t{task.task_id}"):
                        watcher.dialog_blocked = True
                        L("AVISO NA TELA bloqueou a geracao - abortando "
                          "(print+texto em _debug/aviso_*.png/.txt)")
                        break
                # drena videos prontos / falhados (casa por workflowId capturado)
                for u in inflight_v[:]:
                    done = watcher.find_done_for_prompt(u["vid"], set(), expected_wid=u["wid_vid"])
                    if done:
                        claimed.add(u["wid_vid"] or "")
                        try:
                            vp = download_by_media_id(
                                page, done.get("primaryMediaId", ""), done.get("displayName", ""), out_dir)
                            if task.zoom_crop_110 and vp.suffix.lower() in (".mp4", ".webm", ".mov"):
                                _apply_zoom_crop_110(vp)
                            downloaded.append(vp)
                            L(f"video {u['i']+1} OK -> {vp.name}")
                            if on_done:
                                try:
                                    on_done(u["i"], vp)
                                except Exception as e:
                                    L(f"on_done erro (ignorado): {e}")
                        except Exception as e:
                            L(f"video {u['i']+1}: erro download: {e}")
                        if u["img_path"] and not keep_images:
                            try:
                                u["img_path"].unlink()
                            except Exception:
                                pass
                        inflight_v.remove(u)
                        u["stage"] = "DONE"
                        continue
                    failed = watcher.find_failed_for_prompt(u["vid"], set(), expected_wid=u["wid_vid"])
                    if failed:
                        L(f"video {u['i']+1} FALHOU (status={failed.get('mediaStatus')})")
                        inflight_v.remove(u)
                        u["stage"] = "FAIL"
                        continue
                    if u["t_submit"] and (time.time() - u["t_submit"] > VID_STALL_S):
                        # Onda 3: auto-resubmit em stall (reusa a imagem ja gerada),
                        # ate 2x, antes de desistir. Stall transitorio nao perde a cena.
                        u["resub"] = u.get("resub", 0) + 1
                        inflight_v.remove(u)
                        if u["resub"] <= 2 and u.get("img_path"):
                            L(f"video {u['i']+1} STALL (>{VID_STALL_S}s) - re-enfileirando (resubmit {u['resub']}/2)")
                            u["wid_vid"] = None
                            u["t_submit"] = None
                            u["stage"] = "PENDING"
                            pending_v.append(u)
                        else:
                            L(f"video {u['i']+1} STALL (>{VID_STALL_S}s) - desistindo (resubmits esgotados)")
                            u["stage"] = "FAIL"
                # submete proximo video se houver slot
                if len(inflight_v) < in_flight and pending_v:
                    u = pending_v.pop(0)
                    if not upload_reference_image(page, u["img_path"]):
                        L(f"video {u['i']+1}: upload da referencia falhou")
                        u["stage"] = "FAIL"
                        continue
                    if governor:
                        governor.acquire()
                    fill_prompt(page, u["vid"])
                    # captura o workflowId do video JA no submit (pareamento certo)
                    u["wid_vid"] = submit_video_and_capture_wid(page, watcher)
                    if watcher.dialog_blocked:
                        L("AVISO NA TELA bloqueou a geracao - abortando "
                          "(print+texto em _debug/aviso_*.png/.txt)")
                        u["stage"] = "FAIL"
                        break
                    # Onda 3: FILA CHEIA (limite de geracoes simultaneas da conta) ->
                    # backoff 1.5^n (cap 60s) e re-submit NA MESMA conta (a referencia
                    # continua anexada, sem re-upload), ate 8x. Persistindo -> FAIL e o
                    # fallback sequencial retenta noutra conta.
                    _qf = 0
                    while F.has_queue_full_toast(page) and _qf < 8:
                        _qf += 1
                        _bo = min(60.0, 2.0 * (1.5 ** (_qf - 1)))
                        L(f"video {u['i']+1}: FILA CHEIA - backoff {_bo:.0f}s e re-submit ({_qf}/8)")
                        F.jitter_sleep(_bo)
                        u["wid_vid"] = submit_video_and_capture_wid(page, watcher)
                    if F.has_queue_full_toast(page):
                        L(f"video {u['i']+1}: fila cheia persistente apos {_qf} backoffs - FAIL")
                        u["stage"] = "FAIL"
                        continue
                    u["t_submit"] = time.time()
                    u["stage"] = "VID_SUBMITTED"
                    inflight_v.append(u)
                    L(f"video {u['i']+1} submetido (wid={str(u['wid_vid'])[:8]}) - em voo")
                    _d = F.submit_delay()
                    if _d:
                        L(f"delay anti-ban {_d:.1f}s antes do proximo submit")
                elif inflight_v:
                    F.jitter_wait(page, 4000)
                else:
                    break
        finally:
            try:
                ctx.close()
            except Exception:
                pass
            try:
                browser.close()
            except Exception:
                pass

    n_ok = sum(1 for u in units if u["stage"] == "DONE")
    L(f"[2FASES FIM] {n_ok}/{len(units)} unidades OK")
    return downloaded


def run_batch_parallel_inflight(
    pairs: list[tuple[str, str]],
    projects: list[tuple[str, Path]],
    workers: int,
    out_dir: Path,
    in_flight: int,
    image_model: str = "Nano Banana 2",
    image_aspect: str = "9:16",
    video_model: str = "Veo 3.1 - Fast",
    video_aspect: str = "9:16",
    video_quantity: int = 1,
    quality: str = "720p",
    zoom_crop_110: bool = True,
    monitor: dict | None = None,
    offscreen: bool = False,
    stealth: bool = False,
    two_phase: bool = False,
) -> dict[int, list[Path]]:
    """Distribui os pares entre `workers` projetos (round-robin); cada projeto
    roda concurrent in-flight. two_phase=True usa run_two_phase_in_project
    (gera todas as imagens primeiro, depois todos os videos)."""
    workers = max(1, min(workers, len(projects)))
    if offscreen:
        grid = [(-3000, -3000)] * workers
        window_size = (1280, 800)
    else:
        if not monitor:
            monitor = {"x": 0, "y": 0, "w": 1920, "h": 1080, "primary": True}
        grid, window_size = grid_for_monitor(monitor, workers)

    slices: list[list] = [[] for _ in range(workers)]
    for idx, pair in enumerate(pairs):
        slices[idx % workers].append(pair)

    results: dict[int, list[Path]] = {}

    def runner(wi: int) -> tuple[int, list[Path]]:
        url, storage = projects[wi]
        task = ChainTask(
            task_id=wi + 1, image_prompt="", video_prompt="", project_url=url,
            window_pos=grid[wi], window_size=window_size,
            image_model=image_model, image_aspect=image_aspect,
            video_model=video_model, video_aspect=video_aspect,
            video_quantity=video_quantity, quality=quality,
            zoom_crop_110=zoom_crop_110, stealth=stealth, storage_path=storage,
        )
        modo = "2fases" if two_phase else "inflight"
        plog(wi + 1, f"START {modo} url=...{url[-12:]} storage={storage.name} pares={len(slices[wi])}")
        if two_phase:
            files = run_two_phase_in_project(task, slices[wi], out_dir, in_flight)
        else:
            files = run_concurrent_in_project(task, slices[wi], out_dir, in_flight)
        return wi + 1, files

    active = [wi for wi in range(workers) if slices[wi]]
    with ThreadPoolExecutor(max_workers=max(1, len(active))) as ex:
        futs = {ex.submit(runner, wi): wi for wi in active}
        for fut in as_completed(futs):
            wi = futs[fut]
            try:
                pid, files = fut.result()
                results[pid] = files
            except Exception as e:
                plog(wi + 1, f"EXCEPTION inflight: {type(e).__name__}: {e}")
                results[wi + 1] = []
    return results


def _read_lines(path: Path) -> list[str]:
    """Le arquivo, retorna linhas nao-vazias (strip)."""
    return [
        l.strip()
        for l in path.read_text(encoding="utf-8").splitlines()
        if l.strip()
    ]


def main() -> None:
    ap = argparse.ArgumentParser(description="Flow paralelo: chains i2v em 4 abas")
    ap.add_argument("--workers", type=int, default=4,
                    help="Numero de abas em paralelo (1-8). As abas sao "
                         "intercaladas entre as contas do profiles.json "
                         "(2 abas=1 conta cada; 3 abas=2+1; ...).")
    ap.add_argument("--out-dir", type=Path, default=BASE / "downloads")
    ap.add_argument("--prompts-file", type=Path, default=None,
                    help="Arquivo com prompts de imagem (1 por linha)")
    ap.add_argument("--video-prompts-file", type=Path, default=None,
                    help="Arquivo com prompts de video (1 por linha, mesma "
                         "qtd que --prompts-file)")
    ap.add_argument("--projects-file", type=Path, default=None,
                    help="Arquivo com project URLs (legacy, 1 storage so). "
                         "Default: usa profiles.json se existir.")
    ap.add_argument("--profiles-file", type=Path, default=None,
                    help="Arquivo profiles.json com (storage + projects) por "
                         "profile. Default: ./profiles.json")
    ap.add_argument("--image-model", default="Nano Banana 2")
    ap.add_argument("--image-aspect", default="9:16")
    ap.add_argument("--video-model", default="Veo 3.1 - Fast")
    ap.add_argument("--video-aspect", default="9:16")
    ap.add_argument("--video-quantity", type=int, default=1, choices=[1, 2, 4])
    ap.add_argument("--quality", default="720p", choices=["720p", "1080p"])
    ap.add_argument("--no-zoom-crop", action="store_true",
                    help="NAO aplica zoom 110%% no video final")
    # Monitor selection
    ap.add_argument("--list-monitors", action="store_true",
                    help="Lista monitores detectados e sai")
    ap.add_argument("--monitor", type=int, default=0,
                    help="Indice do monitor (0=primario). Use --list-monitors p/ ver.")
    ap.add_argument("--offscreen", action="store_true",
                    help="Posiciona janelas fora da tela (-3000,-3000)")
    ap.add_argument("--window-w", type=int, default=None,
                    help="Override largura da janela (default: calculado pelo grid)")
    ap.add_argument("--window-h", type=int, default=None,
                    help="Override altura da janela (default: calculado pelo grid)")
    ap.add_argument("--stealth", action="store_true",
                    help="Aplica anti-deteccao (navigator.webdriver, flags, init script)")
    ap.add_argument("--jitter", action="store_true",
                    help="Varia tempos de espera/polling/stagger aleatoriamente (anti-bot)")
    ap.add_argument("--jitter-spread", type=float, default=F.JITTER_SPREAD,
                    help="Amplitude do jitter como fracao (default 0.35)")
    ap.add_argument("--no-auto-accept-warnings", action="store_true",
                    help="Nao clica automaticamente em avisos 'Concordo'/'I agree'.")
    ap.add_argument("--delay-min", type=float, default=F.SUBMIT_DELAY_MIN,
                    help="Delay MINIMO (s) entre submissoes consecutivas (default 5)")
    ap.add_argument("--delay-max", type=float, default=F.SUBMIT_DELAY_MAX,
                    help="Delay MAXIMO (s) entre submissoes consecutivas (default 15). "
                         "Use --delay-min 0 --delay-max 0 para desligar.")
    ap.add_argument("--inflight", type=int, default=1,
                    help="Videos em voo por projeto (1=serial atual; >1=concurrent "
                         "in-flight, maquina de 2 estagios). Mais throughput, mais "
                         "risco de rate-limit (mitigado pela deteccao de quota).")
    ap.add_argument("--two-phase", action="store_true",
                    help="Gera TODAS as imagens primeiro, depois TODOS os videos "
                         "(troca de modo 2x no total, nao 2N). Mais robusto em lote grande.")
    args = ap.parse_args()

    # Propaga jitter para o modulo flow_auto (onde jitter_wait/jitter_sleep leem)
    F.JITTER_ENABLED = args.jitter
    F.JITTER_SPREAD = args.jitter_spread
    F.AUTO_ACCEPT_WARNINGS = not args.no_auto_accept_warnings
    # Propaga o delay entre submissoes (5-15s default) p/ F.submit_delay()
    F.SUBMIT_DELAY_MIN = max(0.0, args.delay_min)
    F.SUBMIT_DELAY_MAX = max(F.SUBMIT_DELAY_MIN, args.delay_max)
    if F.SUBMIT_DELAY_MAX > 0:
        print(f"[delay] {F.SUBMIT_DELAY_MIN:.0f}-{F.SUBMIT_DELAY_MAX:.0f}s aleatorio entre submissoes")
    else:
        print("[delay] desligado (sem espacamento entre submissoes)")

    # --list-monitors: imprime e sai
    if args.list_monitors:
        mons = list_monitors()
        print(f"{len(mons)} monitor(es) detectado(s):")
        for i, m in enumerate(mons):
            tag = " [PRIMARIO]" if m.get("primary") else ""
            print(f"  [{i}] x={m['x']:+5d} y={m['y']:+5d} {m['w']}x{m['h']}{tag}")
        return

    # Resolve monitor escolhido
    mons = list_monitors()
    monitor = mons[args.monitor] if 0 <= args.monitor < len(mons) else mons[0]

    # Projects: prioridade 1) profiles.json (multi-profile), 2) projects-file
    # legacy (assume storage.json), 3) DEFAULT_PROJECTS (assume storage.json).
    # Resultado eh sempre uma lista de tuplas (url, storage_path).
    projects: list[tuple[str, Path]] = []
    profiles = load_profiles(args.profiles_file)
    if profiles:
        # Round-robin entre TODAS as contas: abas consecutivas alternam de conta
        # (2 abas = 1 de cada; 3 abas = 2+1; ...). Espalha a carga/quota.
        projects = interleave_projects(profiles)
        n_contas = min(len(profiles), max(1, args.workers))
        print(f"[profiles] {len(profiles)} conta(s) configurada(s); "
              f"{len(projects)} projetos disponiveis (intercalados por conta). "
              f"Com {args.workers} aba(s), ~{n_contas} conta(s) em uso simultaneo")
    elif args.projects_file and args.projects_file.exists():
        urls = _read_lines(args.projects_file)
        if not urls:
            sys.exit("ERRO: --projects-file vazio")
        projects = [(u, BASE / "storage.json") for u in urls]
    else:
        projects = [(u, BASE / "storage.json") for u in DEFAULT_PROJECTS]
    # Limita ao numero de workers escolhidos
    if len(projects) > args.workers:
        projects = projects[:args.workers]
    if len(projects) < args.workers:
        plog(0, f"AVISO: {args.workers} workers pedidos mas so {len(projects)} "
                f"projetos disponiveis - reduzindo workers")
        args.workers = len(projects)

    # Pairs
    if args.prompts_file and args.video_prompts_file:
        imgs = _read_lines(args.prompts_file)
        vids = _read_lines(args.video_prompts_file)
        if len(imgs) != len(vids):
            sys.exit(
                f"ERRO: prompts de imagem ({len(imgs)}) != prompts de video ({len(vids)})"
            )
        if not imgs:
            sys.exit("ERRO: listas vazias")
        pairs = list(zip(imgs, vids))
    else:
        pairs = list(DEFAULT_PAIRS)[:args.workers]

    args.out_dir.mkdir(parents=True, exist_ok=True)
    if args.offscreen:
        loc = "FORA DA TELA"
    else:
        loc = (f"monitor [{args.monitor}] @ x={monitor['x']:+d} y={monitor['y']:+d} "
               f"{monitor['w']}x{monitor['h']}")
    print(f"[{time.strftime('%H:%M:%S')}] Iniciando {len(pairs)} chains "
          f"em paralelo (workers={args.workers}, projetos={len(projects)}, {loc})")

    t_start = time.time()
    if args.two_phase or args.inflight > 1:
        if args.two_phase:
            print(f"[2fases] gera todas as imagens, depois os videos "
                  f"(ate {max(1, args.inflight)} videos em voo por projeto)")
        else:
            print(f"[inflight] modo concurrent: ate {args.inflight} videos em voo por projeto")
        results = run_batch_parallel_inflight(
            pairs=pairs,
            projects=projects,
            workers=args.workers,
            out_dir=args.out_dir,
            in_flight=args.inflight,
            image_model=args.image_model,
            image_aspect=args.image_aspect,
            video_model=args.video_model,
            video_aspect=args.video_aspect,
            video_quantity=args.video_quantity,
            quality=args.quality,
            zoom_crop_110=not args.no_zoom_crop,
            monitor=monitor,
            offscreen=args.offscreen,
            stealth=args.stealth,
            two_phase=args.two_phase,
        )
    else:
        # Override de window size se passado via CLI (so no modo serial atual)
        window_size_override = None
        if args.window_w and args.window_h:
            window_size_override = (args.window_w, args.window_h)
            print(f"[window-override] usando {args.window_w}x{args.window_h}")
        results = run_batch_parallel(
            pairs=pairs,
            projects=projects,
            workers=args.workers,
            out_dir=args.out_dir,
            image_model=args.image_model,
            image_aspect=args.image_aspect,
            video_model=args.video_model,
            video_aspect=args.video_aspect,
            video_quantity=args.video_quantity,
            quality=args.quality,
            zoom_crop_110=not args.no_zoom_crop,
            monitor=monitor,
            offscreen=args.offscreen,
            window_size_override=window_size_override,
            stealth=args.stealth,
        )
    elapsed = time.time() - t_start

    print("\n" + "=" * 60)
    print(f"DONE em {elapsed:.1f}s")

    def _is_video(f):
        return f.suffix.lower() in (".mp4", ".webm", ".mov")

    # Conta VIDEOS reais baixados (no modo --inflight, 1 worker tem N videos).
    total_videos = sum(1 for files in results.values() for f in files if _is_video(f))
    print(f"RESUMO: {total_videos} videos OK de {len(pairs)} pares")
    fail_ids = [pid for pid, files in sorted(results.items())
                if not any(_is_video(f) for f in files)]
    if fail_ids:
        with_img = [pid for pid in fail_ids if results.get(pid)]
        print(f"Workers/projetos sem nenhum video: {fail_ids}")
        if with_img:
            print(f"  destes, {len(with_img)} geraram imagem mas falharam no video: {with_img}")
    for pid in sorted(results.keys()):
        files = results[pid]
        if files:
            for f in files:
                print(f"  T{pid}: {f}")


if __name__ == "__main__":
    main()
