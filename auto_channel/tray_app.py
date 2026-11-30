"""auto_channel system tray app.

Tier 2 of the horizontal-scale architecture: spawns/stops N worker daemons that
consume the file-based job queue, and exposes a small tray menu (start/stop/open
folders/quit) plus a live badge counter pulled every ~5s from `job_queue.counts`.

Spawn with::

    pythonw -m auto_channel.tray_app

`pythonw.exe` avoids a console window. Workers themselves are spawned with
`CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP` so we can later send them a clean
CTRL_BREAK_EVENT on Stop/Quit.

Dependencies (install if missing)::

    pip install pystray pillow
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

# ---- Optional GUI deps (lazy + friendly error) --------------------------------

_MISSING_DEPS_MSG = (
    "auto_channel.tray_app needs pystray + Pillow.\n"
    "Install with:\n\n    pip install pystray pillow\n"
)

try:
    from PIL import Image, ImageDraw, ImageFont  # type: ignore
    import pystray  # type: ignore
    from pystray import MenuItem as _MenuItem  # type: ignore
    from pystray import Menu as _Menu  # type: ignore
except ImportError:  # pragma: no cover - import-time guard
    sys.stderr.write(_MISSING_DEPS_MSG)
    # If launched headless via pythonw, also try a messagebox so the user sees it.
    try:
        import ctypes  # type: ignore

        ctypes.windll.user32.MessageBoxW(0, _MISSING_DEPS_MSG, "auto_channel tray", 0x10)
    except Exception:
        pass
    sys.exit(1)

# ---- Project import (job_queue) ----------------------------------------------

# tray_app.py lives in <repo>/auto_channel/tray_app.py
_THIS_DIR = Path(__file__).resolve().parent           # .../auto_channel
_REPO_ROOT = _THIS_DIR.parent                          # .../<repo root>
_JOBS_DIR = _THIS_DIR / "jobs"
_LOGS_DIR = _JOBS_DIR / "logs"
_UI_LOCK = _JOBS_DIR / ".ui.lock"

# Make sure the package import works when launched as `pythonw -m auto_channel.tray_app`
# (it already does) AND when double-clicked as a script.
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

try:
    from auto_channel import job_queue  # type: ignore
except Exception:  # pragma: no cover - job_queue may not exist yet on first boot
    job_queue = None  # type: ignore


# ---- Windows-specific subprocess flags ---------------------------------------

_IS_WIN = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000 if _IS_WIN else 0
CREATE_NEW_PROCESS_GROUP = 0x00000200 if _IS_WIN else 0
_CTRL_BREAK = getattr(signal, "CTRL_BREAK_EVENT", None)


# ---- Icon rendering -----------------------------------------------------------

_ICON_SIZE = 64
_COLOR_IDLE = (96, 96, 100, 255)       # neutral gray
_COLOR_RUN = (40, 170, 90, 255)        # green when a worker is running a job
_COLOR_FAIL = (200, 60, 60, 255)       # red when at least one failed job exists
_COLOR_PENDING = (60, 130, 220, 255)   # blue when pending > 0 but nothing running
_COLOR_TEXT = (245, 245, 245, 255)


def _try_load_font(size: int) -> "ImageFont.ImageFont":
    """Best-effort bold font; falls back to PIL default."""
    candidates = [
        "segoeuib.ttf",  # Segoe UI Bold (Windows default UI font)
        "arialbd.ttf",
        "DejaVuSans-Bold.ttf",
    ]
    for name in candidates:
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _make_icon(color: tuple, badge: str | None = None) -> "Image.Image":
    """Render a 64x64 round icon with 'AC' text and an optional small badge.

    `color` is the disc fill (RGBA). `badge` is a short string drawn in the
    upper-right corner (e.g. failure count).
    """
    img = Image.new("RGBA", (_ICON_SIZE, _ICON_SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Disc
    draw.ellipse((2, 2, _ICON_SIZE - 2, _ICON_SIZE - 2), fill=color)
    # 'AC' centered
    font = _try_load_font(28)
    text = "AC"
    try:
        # Pillow >= 10
        l, t, r, b = draw.textbbox((0, 0), text, font=font)
        tw, th = r - l, b - t
        ox, oy = -l, -t
    except Exception:
        tw, th = draw.textsize(text, font=font)  # type: ignore[attr-defined]
        ox, oy = 0, 0
    tx = (_ICON_SIZE - tw) // 2 + ox
    ty = (_ICON_SIZE - th) // 2 + oy - 1
    draw.text((tx, ty), text, fill=_COLOR_TEXT, font=font)
    # Badge (small red circle with count) in upper-right when requested
    if badge:
        bsize = 26
        bx = _ICON_SIZE - bsize - 1
        by = 1
        draw.ellipse((bx, by, bx + bsize, by + bsize), fill=_COLOR_FAIL)
        bfont = _try_load_font(16)
        try:
            l, t, r, b = draw.textbbox((0, 0), badge, font=bfont)
            bw, bh = r - l, b - t
            bofx, bofy = -l, -t
        except Exception:
            bw, bh = draw.textsize(badge, font=bfont)  # type: ignore[attr-defined]
            bofx, bofy = 0, 0
        draw.text(
            (bx + (bsize - bw) // 2 + bofx, by + (bsize - bh) // 2 + bofy - 1),
            badge,
            fill=(255, 255, 255, 255),
            font=bfont,
        )
    return img


# ---- Worker subprocess management --------------------------------------------

class _WorkerSet:
    """Owns the worker subprocesses keyed by id (w1..wN).

    Default N=1 — the DP backend is the bottleneck and >1 worker floods it
    (see job_queue.safe_worker_count / CLAUDE.md S10A). Scale via env
    AUTO_CHANNEL_WORKERS only after adding Google accounts to the DP.
    """

    @property
    def WORKER_IDS(self) -> tuple[str, ...]:
        try:
            from auto_channel.job_queue import configured_worker_ids
            return tuple(configured_worker_ids())
        except Exception:  # pragma: no cover - defensive fallback
            return ("w1",)

    def __init__(self) -> None:
        self._procs: dict[str, subprocess.Popen] = {}
        self._lock = threading.Lock()

    # ---- queries

    def alive_ids(self) -> list[str]:
        with self._lock:
            alive = []
            for wid, p in list(self._procs.items()):
                if p.poll() is None:
                    alive.append(wid)
                else:
                    # reap dead
                    self._procs.pop(wid, None)
            return alive

    def any_alive(self) -> bool:
        return bool(self.alive_ids())

    # ---- start

    def start_all(self) -> tuple[int, list[str]]:
        """Spawn workers for any id not currently alive. Returns (started, errors)."""
        started = 0
        errors: list[str] = []
        alive = set(self.alive_ids())
        # Prefer pythonw to avoid console flashes; fall back to current interpreter.
        pyw = self._pythonw_path()
        cmd_base = [pyw] if pyw else [sys.executable]
        creationflags = 0
        if _IS_WIN:
            creationflags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        env = os.environ.copy()
        env["AUTO_CHANNEL_WORKER"] = "1"
        for wid in self.WORKER_IDS:
            if wid in alive:
                continue
            cmd = cmd_base + ["-m", "auto_channel.worker", "--id", wid]
            try:
                p = subprocess.Popen(
                    cmd,
                    cwd=str(_REPO_ROOT),
                    env=env,
                    creationflags=creationflags,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                )
                with self._lock:
                    self._procs[wid] = p
                started += 1
            except Exception as e:
                errors.append(f"{wid}: {e!r}")
        return started, errors

    # ---- stop

    def stop_all(self, timeout: float = 120.0) -> int:
        """Politely ask all workers to stop, then escalate. Returns # killed."""
        with self._lock:
            procs = list(self._procs.items())
        if not procs:
            return 0

        # 1. Send Ctrl-Break on Windows (workers caught this as SIGINT-equivalent
        #    by virtue of the new process group). On POSIX, SIGTERM.
        for wid, p in procs:
            if p.poll() is not None:
                continue
            try:
                if _IS_WIN and _CTRL_BREAK is not None:
                    p.send_signal(_CTRL_BREAK)
                else:
                    p.terminate()
            except Exception:
                # Best effort; we'll escalate below.
                pass

        # 2. Wait up to `timeout` for graceful exit.
        deadline = time.monotonic() + timeout
        for wid, p in procs:
            remaining = max(0.1, deadline - time.monotonic())
            try:
                p.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                pass
            except Exception:
                pass

        # 3. Force-kill anything still alive — kill the WHOLE TREE (worker + run.py
        #    + ffmpeg netos). Matar so o worker deixava run.py/ffmpeg orfaos (RAM).
        try:
            from auto_channel.job_queue import kill_proc_tree
        except Exception:
            kill_proc_tree = None  # type: ignore[assignment]
        killed = 0
        with self._lock:
            for wid, p in list(self._procs.items()):
                if p.poll() is None:
                    try:
                        if kill_proc_tree is not None:
                            kill_proc_tree(p.pid)
                        else:
                            p.kill()
                    except Exception:
                        pass
                    try:
                        p.wait(timeout=5)
                    except Exception:
                        pass
                killed += 1
                self._procs.pop(wid, None)
        return killed

    # ---- helpers

    @staticmethod
    def _pythonw_path() -> str | None:
        if not _IS_WIN:
            return None
        # sys.executable is typically python.exe under a console launch; swap suffix.
        exe = Path(sys.executable)
        pyw = exe.with_name("pythonw.exe")
        if pyw.exists():
            return str(pyw)
        return None


# ---- Counts thread ------------------------------------------------------------

class _CountsState:
    def __init__(self) -> None:
        self.pending = 0
        self.running = 0
        self.done = 0
        self.failed = 0
        self.last_error: str | None = None

    def title(self, workers_alive: int) -> str:
        base = (
            f"auto_channel | P{self.pending} R{self.running} "
            f"D{self.done} F{self.failed}"
        )
        return f"{base} | workers:{workers_alive}"

    def icon_color(self, workers_alive: int) -> tuple:
        if self.failed > 0 and self.running == 0:
            # show red only when idle-with-failures, so green still wins during work
            return _COLOR_FAIL
        if self.running > 0:
            return _COLOR_RUN
        if self.pending > 0 and workers_alive > 0:
            return _COLOR_PENDING
        return _COLOR_IDLE

    def badge(self) -> str | None:
        if self.failed > 0:
            return str(self.failed) if self.failed < 100 else "99+"
        return None


def _safe_counts() -> tuple[int, int, int, int, str | None]:
    """Pull counts from job_queue if available; never raise."""
    if job_queue is None:
        return 0, 0, 0, 0, "job_queue module not importable"
    try:
        pending = len(job_queue.list_pending())
        running = len(job_queue.list_running())
        # `list_done(limit=999999)` is the spec contract for a big number.
        done = len(job_queue.list_done(limit=999_999))
        failed = len(job_queue.list_failed(limit=999_999))
        return pending, running, done, failed, None
    except Exception as e:
        return 0, 0, 0, 0, f"{type(e).__name__}: {e}"


# ---- UI launcher (single-instance via jobs/.ui.lock) -------------------------

def _read_ui_lock_pid() -> int | None:
    """Return the PID written in jobs/.ui.lock, or None if missing/invalid/dead."""
    try:
        raw = _UI_LOCK.read_text(encoding="utf-8").strip()
        pid = int(raw.split()[0])
    except Exception:
        return None
    if pid <= 0:
        return None
    if not _IS_WIN:
        # Best-effort POSIX liveness check.
        try:
            os.kill(pid, 0)
            return pid
        except Exception:
            return None
    # Windows: use OpenProcess + GetExitCodeProcess to confirm the PID is alive.
    try:
        import ctypes  # type: ignore
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        h = ctypes.windll.kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, pid
        )
        if not h:
            return None
        try:
            code = ctypes.c_ulong(0)
            ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            if ok and code.value == STILL_ACTIVE:
                return pid
            return None
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    except Exception:
        return None


def _focus_window_for_pid(pid: int) -> bool:
    """Bring the top-level window owned by `pid` to the foreground (Windows only)."""
    if not _IS_WIN:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32

        EnumWindows = user32.EnumWindows
        GetWindowThreadProcessId = user32.GetWindowThreadProcessId
        IsWindowVisible = user32.IsWindowVisible
        ShowWindow = user32.ShowWindow
        SetForegroundWindow = user32.SetForegroundWindow
        SW_RESTORE = 9

        WNDENUMPROC = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HWND, wintypes.LPARAM
        )

        target_hwnd: list[int] = []

        def _cb(hwnd: int, _lparam: int) -> bool:
            if not IsWindowVisible(hwnd):
                return True
            pid_out = wintypes.DWORD(0)
            GetWindowThreadProcessId(hwnd, ctypes.byref(pid_out))
            if pid_out.value == pid:
                target_hwnd.append(hwnd)
                return False  # stop enumeration
            return True

        EnumWindows(WNDENUMPROC(_cb), 0)
        if not target_hwnd:
            return False
        hwnd = target_hwnd[0]
        ShowWindow(hwnd, SW_RESTORE)
        SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def _launch_ui() -> tuple[bool, str]:
    """Open the main auto_channel UI window.

    If a previous UI process is still alive (PID recorded in `jobs/.ui.lock`),
    focus its window instead of spawning a new one. Returns ``(spawned, msg)``.
    """
    _JOBS_DIR.mkdir(parents=True, exist_ok=True)
    existing_pid = _read_ui_lock_pid()
    if existing_pid is not None:
        focused = _focus_window_for_pid(existing_pid)
        return False, (
            f"UI ja esta rodando (pid {existing_pid}); foco enviado."
            if focused
            else f"UI ja esta rodando (pid {existing_pid})."
        )

    # No live UI — stale lock (if any) will be replaced by the new app on boot.
    pyw = _WorkerSet._pythonw_path()
    exe = pyw if pyw else sys.executable
    cmd = [exe, "-m", "auto_channel.ui"]
    creationflags = (CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP) if _IS_WIN else 0
    try:
        subprocess.Popen(
            cmd,
            cwd=str(_REPO_ROOT),
            creationflags=creationflags,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        return True, "UI completa aberta."
    except Exception as e:
        return False, f"Falha ao abrir UI: {e!r}"


# ---- Tray app -----------------------------------------------------------------

class TrayApp:
    def __init__(self) -> None:
        self.workers = _WorkerSet()
        self.state = _CountsState()
        self._stop_event = threading.Event()
        self._icon: pystray.Icon | None = None
        self._refresh_thread: threading.Thread | None = None
        _JOBS_DIR.mkdir(parents=True, exist_ok=True)
        _LOGS_DIR.mkdir(parents=True, exist_ok=True)

    # ---- menu callbacks

    def on_open_ui(self, icon, item) -> None:  # noqa: ARG002
        spawned, msg = _launch_ui()
        # Quick informational tooltip; harmless if notifications are off.
        self._notify("auto_channel", msg if spawned else msg)

    def on_start_workers(self, icon, item) -> None:  # noqa: ARG002
        started, errors = self.workers.start_all()
        if errors:
            self._notify(
                "auto_channel",
                f"Started {started} worker(s). Errors: {'; '.join(errors)}",
            )
        else:
            self._notify("auto_channel", f"Started {started} worker(s).")
        self._refresh_now()

    def on_stop_workers(self, icon, item) -> None:  # noqa: ARG002
        killed = self.workers.stop_all()
        self._notify("auto_channel", f"Stopped {killed} worker(s).")
        self._refresh_now()

    def on_open_jobs_folder(self, icon, item) -> None:  # noqa: ARG002
        self._open_path(_JOBS_DIR)

    def on_open_log_folder(self, icon, item) -> None:  # noqa: ARG002
        self._open_path(_LOGS_DIR)

    def on_quit(self, icon, item) -> None:  # noqa: ARG002
        self._stop_event.set()
        try:
            self.workers.stop_all(timeout=120.0)
        finally:
            if self._icon is not None:
                self._icon.stop()

    # ---- helpers

    def _notify(self, title: str, message: str) -> None:
        if self._icon is None:
            return
        try:
            self._icon.notify(message, title=title)
        except Exception:
            # Tooltip fallback if notifications aren't supported on this Windows config.
            try:
                self._icon.title = f"{title}: {message}"[:127]
            except Exception:
                pass

    def _open_path(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        try:
            if _IS_WIN:
                os.startfile(str(path))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception as e:
            self._notify("auto_channel", f"Could not open {path}: {e}")

    def _refresh_now(self) -> None:
        if self._icon is None:
            return
        pending, running, done, failed, err = _safe_counts()
        self.state.pending = pending
        self.state.running = running
        self.state.done = done
        self.state.failed = failed
        self.state.last_error = err
        workers_alive = len(self.workers.alive_ids())
        try:
            self._icon.title = self.state.title(workers_alive)
            self._icon.icon = _make_icon(
                self.state.icon_color(workers_alive),
                self.state.badge(),
            )
        except Exception:
            pass

    def _refresh_loop(self) -> None:
        while not self._stop_event.is_set():
            self._refresh_now()
            self._stop_event.wait(5.0)

    # ---- run

    def run(self) -> None:
        menu = _Menu(
            _MenuItem(
                "Abrir UI completa",
                self.on_open_ui,
                default=True,
            ),
            _Menu.SEPARATOR,
            _MenuItem(
                "Iniciar worker(s)",
                self.on_start_workers,
                enabled=lambda item: not self.workers.any_alive(),  # noqa: ARG005
            ),
            _MenuItem(
                "Stop workers",
                self.on_stop_workers,
                enabled=lambda item: self.workers.any_alive(),  # noqa: ARG005
            ),
            _Menu.SEPARATOR,
            _MenuItem("Open jobs folder", self.on_open_jobs_folder),
            _MenuItem("Open log folder", self.on_open_log_folder),
            _Menu.SEPARATOR,
            _MenuItem("Quit", self.on_quit),
        )
        initial_icon = _make_icon(_COLOR_IDLE)
        self._icon = pystray.Icon(
            "auto_channel",
            icon=initial_icon,
            title="auto_channel | P0 R0 D0 F0 | workers:0",
            menu=menu,
        )
        self._refresh_thread = threading.Thread(
            target=self._refresh_loop,
            name="auto_channel-tray-refresh",
            daemon=True,
        )
        self._refresh_thread.start()
        # Run blocks until icon.stop() is called from on_quit.
        self._icon.run()


def main() -> None:
    app = TrayApp()
    app.run()


if __name__ == "__main__":
    main()
