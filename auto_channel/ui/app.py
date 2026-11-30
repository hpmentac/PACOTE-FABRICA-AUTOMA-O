"""Main window for the auto_channel desktop UI.

Owns:
* the top-level ``CTk`` window
* the persistent left :class:`Sidebar`
* the swappable content frame on the right
* a background poller that refreshes the sidebar status every 5s from
  ``job_queue.counts()``

Views are imported lazily so a missing/incomplete view never blocks the
whole app from booting.
"""

from __future__ import annotations

import atexit
import importlib
import os
import sys
import threading
from pathlib import Path
from typing import Dict, Optional

from auto_channel.env_loader import ensure_env_loaded

ensure_env_loaded(verbose=True)


# ---------------------------------------------------------------------------
# Single-instance lock file (jobs/.ui.lock). The tray app reads this to decide
# whether to focus an existing window or spawn a new UI process.
# ---------------------------------------------------------------------------
_THIS_DIR = Path(__file__).resolve().parent          # .../auto_channel/ui
_PKG_DIR = _THIS_DIR.parent                           # .../auto_channel
_JOBS_DIR = _PKG_DIR / "jobs"
_UI_LOCK = _JOBS_DIR / ".ui.lock"


def _write_ui_lock() -> None:
    try:
        _JOBS_DIR.mkdir(parents=True, exist_ok=True)
        _UI_LOCK.write_text(str(os.getpid()), encoding="utf-8")
    except Exception:
        pass


def _clear_ui_lock() -> None:
    try:
        if _UI_LOCK.exists():
            # Only remove if it points at our own PID — avoids deleting a lock
            # written by a sibling UI process that may have raced us.
            try:
                raw = _UI_LOCK.read_text(encoding="utf-8").strip()
                if raw and int(raw.split()[0]) != os.getpid():
                    return
            except Exception:
                pass
            _UI_LOCK.unlink()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Hard dependency: customtkinter. Give a single friendly error if missing.
# ---------------------------------------------------------------------------
try:
    import customtkinter as ctk
except ImportError:  # pragma: no cover
    sys.stderr.write(
        "\n[auto_channel.ui] customtkinter nao esta instalado.\n"
        "    Instale com:  pip install customtkinter\n\n"
    )
    raise


from . import theme as T
from .sidebar import Sidebar


# Map view_id (PT-BR no sidebar) -> (module em ingles, classe). A pasta views/
# foi feita em ingles (batch_new.py, queue.py, channels.py, settings.py) pra
# combinar com o resto do projeto, mas o sidebar do user e em PT-BR.
VIEW_MODULES: Dict[str, str] = {
    "dashboard": "auto_channel.ui.views.dashboard",
    "nova":      "auto_channel.ui.views.batch_new",
    "fila":      "auto_channel.ui.views.queue",
    "workers":   "auto_channel.ui.views.workers",
    "logs":      "auto_channel.ui.views.logs",
    "canais":    "auto_channel.ui.views.channels",
    "skills":    "auto_channel.ui.views.skills",
    "config":    "auto_channel.ui.views.settings",
}
VIEW_CLASSES: Dict[str, str] = {
    "dashboard": "DashboardView",
    "nova":      "BatchNewView",
    "fila":      "QueueView",
    "workers":   "WorkersView",
    "logs":      "LogsView",
    "canais":    "ChannelsView",
    "skills":    "SkillsView",
    "config":    "SettingsView",
}

REFRESH_INTERVAL_S = 5.0


class AutoChannelApp(ctk.CTk):
    """Top-level window: sidebar + content."""

    def __init__(self) -> None:
        T.apply_theme()
        super().__init__()
        self.title("auto_channel")
        # 1a passada: dimensoes pedidas (Tk pode crescer alem disso se algum widget
        # interno exigir mais espaco — o mainloop reposiciona depois).
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        ww = min(T.WINDOW_MIN_W, int(sw * 0.95))
        wh = min(T.WINDOW_MIN_H, int(sh * 0.92))
        self.geometry(f"{ww}x{wh}+{(sw-ww)//2}+{(sh-wh)//2}")
        # minsize NUNCA pode ser maior que a tela — senao o user nao redimensiona pra menor.
        self.minsize(min(900, sw - 60), min(600, sh - 80))
        self.configure(fg_color=T.BG_PRIMARY)

        # --- MONTAGEM DA UI (no __init__, NAO num callback diferido) ---
        # Antes este bloco inteiro vivia dentro de _recenter_after_render (after(50)):
        # por 50ms+ a janela existia SEM self.sidebar/self.content/protocol — frágil
        # e claramente nao-intencional. Agora monta sincrono no __init__.
        self.current_view: str = "dashboard"
        self._content_widget: Optional[ctk.CTkBaseClass] = None
        self._stop_refresh = threading.Event()
        self._refresh_thread: Optional[threading.Thread] = None

        # Layout: sidebar (fixed) | content (expand)
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=0, minsize=T.SIDEBAR_WIDTH)
        self.grid_columnconfigure(1, weight=1)

        self.sidebar = Sidebar(
            self,
            on_change=self.switch_view,
            status_provider=self._collect_status,
            initial_view=self.current_view,
        )
        self.sidebar.grid(row=0, column=0, sticky="nsw")

        self.content = ctk.CTkFrame(self, corner_radius=0, fg_color=T.BG_PRIMARY)
        self.content.grid(row=0, column=1, sticky="nsew")
        self.content.grid_rowconfigure(0, weight=1)
        self.content.grid_columnconfigure(0, weight=1)

        self._show_view(self.current_view)
        self._start_status_poller()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # Re-centralizar APOS Tk renderizar com o tamanho REAL (widgets internos podem ter
        # esticado a janela). Esse `after(50)` espera 1 frame e reposiciona pelo tamanho real.
        self.after(50, self._recenter_after_render)
        # Forca janela pra frente (Windows as vezes esconde atras de outras).
        self.lift()
        self.attributes("-topmost", True)
        self.after(300, lambda: self.attributes("-topmost", False))
        self.focus_force()

    def _recenter_after_render(self) -> None:
        """Apos o 1o frame, FORCA geometria que cabe na tela (mesmo se algum widget interno
        tiver esticado a janela alem do pedido — Tk respeita wm_geometry final).
        Sem isso, o user vê janela cortada do lado direito/inferior. SO reposiciona."""
        self.update_idletasks()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        # forca tamanho EXATO que cabe (deixa 20px de margem cada lado, 60px embaixo p/ taskbar).
        new_w = min(T.WINDOW_MIN_W, sw - 40)
        new_h = min(T.WINDOW_MIN_H, sh - 80)
        cx = max(0, (sw - new_w) // 2)
        cy = max(0, (sh - new_h) // 2)
        self.wm_geometry(f"{new_w}x{new_h}+{cx}+{cy}")
        # Garante que o user pode encolher AINDA mais se quiser.
        self.minsize(min(800, sw - 60), min(560, sh - 100))

    # ------------------------------------------------------------------
    # View switching
    # ------------------------------------------------------------------
    def switch_view(self, view_name: str) -> None:
        if view_name == self.current_view and self._content_widget is not None:
            return
        self.current_view = view_name
        self.sidebar.set_active(view_name)
        self._show_view(view_name)

    def _show_view(self, view_name: str) -> None:
        # Tear down previous view
        if self._content_widget is not None:
            try:
                self._content_widget.destroy()
            except Exception:
                pass
            self._content_widget = None

        widget = self._build_view(view_name)
        widget.grid(row=0, column=0, sticky="nsew")
        self._content_widget = widget

    def _build_view(self, view_name: str) -> ctk.CTkBaseClass:
        module_path = VIEW_MODULES.get(view_name)
        class_name = VIEW_CLASSES.get(view_name)
        if module_path and class_name:
            try:
                mod = importlib.import_module(module_path)
                cls = getattr(mod, class_name)
                return cls(self.content, app=self)
            except (ImportError, AttributeError) as e:
                return self._placeholder(view_name, reason=str(e))
            except Exception as e:  # pragma: no cover
                return self._placeholder(view_name, reason=f"erro: {e}")
        return self._placeholder(view_name, reason="rota nao mapeada")

    def _placeholder(self, view_name: str, reason: str = "") -> ctk.CTkFrame:
        frame = ctk.CTkFrame(self.content, fg_color=T.BG_PRIMARY, corner_radius=0)
        inner = ctk.CTkFrame(frame, fg_color=T.BG_SECONDARY, corner_radius=T.RADIUS_LG)
        inner.place(relx=0.5, rely=0.5, anchor="center")

        ctk.CTkLabel(
            inner, text=view_name.upper(),
            font=T.FONT_TITLE, text_color=T.ACCENT_AMBER,
        ).pack(padx=T.PAD_XL * 2, pady=(T.PAD_XL, T.PAD_SM))
        ctk.CTkLabel(
            inner, text="view ainda nao implementada",
            font=T.FONT_BODY, text_color=T.TEXT_PRIMARY,
        ).pack(padx=T.PAD_XL * 2)
        if reason:
            ctk.CTkLabel(
                inner, text=reason,
                font=T.FONT_MONO_SMALL, text_color=T.TEXT_DIM,
                wraplength=520, justify="center",
            ).pack(padx=T.PAD_XL * 2, pady=(T.PAD_SM, T.PAD_XL))
        else:
            ctk.CTkLabel(inner, text="").pack(pady=T.PAD_XL)
        return frame

    # ------------------------------------------------------------------
    # Status poller (sidebar footer)
    # ------------------------------------------------------------------
    def _collect_status(self) -> Dict[str, int]:
        """Aggregate worker + job counts for the sidebar footer.

        Runs on the Tk main thread (called from ``Sidebar.refresh_status``),
        which is invoked from a background poller via ``self.after``.
        """
        out: Dict[str, int] = {"workers": 0, "pending": 0, "running": 0, "done": 0, "failed": 0}
        try:
            from auto_channel import job_queue  # local import — heavy module
            counts = job_queue.counts() or {}
            out["pending"] = int(counts.get("pending", 0))
            out["running"] = int(counts.get("running", 0))
            out["done"] = int(counts.get("done", 0))
            out["failed"] = int(counts.get("failed", 0))
        except Exception:
            pass
        # Worker count is best-effort: try a couple of optional helpers.
        try:
            from auto_channel import job_queue
            workers_fn = getattr(job_queue, "list_workers", None) or getattr(job_queue, "active_workers", None)
            if callable(workers_fn):
                w = workers_fn()
                out["workers"] = len(w) if hasattr(w, "__len__") else int(w or 0)
        except Exception:
            pass
        return out

    def _start_status_poller(self) -> None:
        def loop() -> None:
            while not self._stop_refresh.is_set():
                # Schedule the actual refresh on the Tk thread.
                try:
                    self.after(0, self.sidebar.refresh_status)
                except Exception:
                    return
                # Wait with early-exit on close.
                self._stop_refresh.wait(REFRESH_INTERVAL_S)

        # Kick a first refresh right away (non-blocking).
        self.after(100, self.sidebar.refresh_status)
        self._refresh_thread = threading.Thread(
            target=loop, name="ui-status-poller", daemon=True
        )
        self._refresh_thread.start()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def _on_close(self) -> None:
        self._stop_refresh.set()
        try:
            self.destroy()
        except Exception:
            pass

    def run(self) -> None:
        self.mainloop()


def main() -> None:
    """Entry point for ``python -m auto_channel.ui``."""
    _write_ui_lock()
    atexit.register(_clear_ui_lock)
    try:
        app = AutoChannelApp()
        app.run()
    finally:
        _clear_ui_lock()


__all__ = ["AutoChannelApp", "main"]
