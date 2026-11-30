"""Sidebar navigation for the auto_channel desktop UI.

Owns the brand logo, view-switch buttons and the live status footer
(workers + job counters). The host ``AutoChannelApp`` injects two callbacks:

* ``on_change(view_name: str)`` — fires when the user clicks a nav button.
* ``status_provider() -> dict`` — returns ``{"workers": int, "pending": int,
  "running": int, "done": int, "failed": int}``. Called every refresh tick.
"""

from __future__ import annotations

from typing import Callable, Dict, List, Optional, Tuple

try:
    import customtkinter as ctk
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "customtkinter is required for the auto_channel UI. "
        "Install with: pip install customtkinter"
    ) from exc

from . import theme as T


# (view_id, label_with_icon)
NAV_ITEMS: List[Tuple[str, str]] = [
    ("dashboard", "Dashboard"),
    ("nova", "Nova"),
    ("fila", "Fila"),
    ("workers", "Workers"),
    ("logs", "Logs"),
    ("canais", "Canais"),
    ("skills", "Skills"),
    ("config", "Config"),
]

NAV_ICONS: Dict[str, str] = {
    "dashboard": "\U0001F4CA",  # 📊
    "nova": "➕",           # ➕
    "fila": "\U0001F4CB",       # 📋
    "workers": "⚙",        # ⚙ (gear)
    "logs": "\U0001F4DD",       # 📝
    "canais": "\U0001F399",     # 🎙
    "skills": "\U0001F4DC",     # 📜
    "config": "\U0001F527",     # 🔧
}


class Sidebar(ctk.CTkFrame):
    """Left rail: logo + 7 nav buttons + live status footer."""

    def __init__(
        self,
        parent,
        on_change: Callable[[str], None],
        status_provider: Optional[Callable[[], Dict[str, int]]] = None,
        initial_view: str = "dashboard",
    ) -> None:
        super().__init__(
            parent,
            width=T.SIDEBAR_WIDTH,
            corner_radius=0,
            fg_color=T.BG_SECONDARY,
        )
        # Lock the width — without this CTkFrame ignores `width` once children
        # request more space.
        self.grid_propagate(False)
        self.pack_propagate(False)

        self._on_change = on_change
        self._status_provider = status_provider
        self._current_view = initial_view
        self._buttons: Dict[str, ctk.CTkButton] = {}

        self._build_logo()
        self._build_nav()
        self._build_footer()
        self._highlight(initial_view)

    # ------------------------------------------------------------------
    # Layout pieces
    # ------------------------------------------------------------------
    def _build_logo(self) -> None:
        wrap = ctk.CTkFrame(self, fg_color="transparent", height=64)
        wrap.pack(fill="x", padx=T.PAD_MD, pady=(T.PAD_LG, T.PAD_MD))
        ctk.CTkLabel(
            wrap,
            text="auto_channel",
            font=T.FONT_LOGO,
            text_color=T.ACCENT_AMBER,
            anchor="w",
        ).pack(fill="x")
        ctk.CTkLabel(
            wrap,
            text="faceless video pipeline",
            font=T.FONT_SMALL,
            text_color=T.TEXT_MUTED,
            anchor="w",
        ).pack(fill="x")

    def _build_nav(self) -> None:
        nav = ctk.CTkFrame(self, fg_color="transparent")
        nav.pack(fill="both", expand=True, padx=T.PAD_SM, pady=T.PAD_SM)
        for view_id, label in NAV_ITEMS:
            icon = NAV_ICONS.get(view_id, "")
            btn = ctk.CTkButton(
                nav,
                text=f"  {icon}   {label}",
                anchor="w",
                height=T.SIDEBAR_BTN_HEIGHT,
                corner_radius=T.RADIUS_MD,
                fg_color="transparent",
                hover_color=T.BG_TERTIARY,
                text_color=T.TEXT_PRIMARY,
                font=T.FONT_BODY,
                command=lambda v=view_id: self._handle_click(v),
            )
            btn.pack(fill="x", pady=2)
            self._buttons[view_id] = btn

    def _build_footer(self) -> None:
        sep = ctk.CTkFrame(self, height=1, fg_color=T.BORDER)
        sep.pack(fill="x", padx=T.PAD_SM)

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=T.PAD_MD, pady=T.PAD_MD)

        ctk.CTkLabel(
            footer, text="STATUS",
            font=T.FONT_SMALL_BOLD,
            text_color=T.TEXT_MUTED, anchor="w",
        ).pack(fill="x", pady=(0, T.PAD_XS))

        self._lbl_workers = ctk.CTkLabel(
            footer, text="workers: --",
            font=T.FONT_SMALL, text_color=T.TEXT_PRIMARY, anchor="w",
        )
        self._lbl_workers.pack(fill="x")

        # Compact P R D F line — fixed-width using mono font.
        self._lbl_jobs = ctk.CTkLabel(
            footer, text="P:-- R:-- D:-- F:--",
            font=T.FONT_MONO_SMALL, text_color=T.TEXT_MUTED, anchor="w",
        )
        self._lbl_jobs.pack(fill="x", pady=(T.PAD_XS, 0))

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def set_active(self, view_id: str) -> None:
        """Programmatically highlight a nav item (without firing on_change)."""
        if view_id not in self._buttons:
            return
        self._current_view = view_id
        self._highlight(view_id)

    def refresh_status(self) -> None:
        """Pull from ``status_provider`` and update footer labels.

        Safe to call from the Tk main thread only. The host app schedules
        this via ``after()`` from a worker thread.
        """
        if self._status_provider is None:
            return
        try:
            data = self._status_provider() or {}
        except Exception:
            data = {}
        workers = data.get("workers", 0)
        pend = data.get("pending", 0)
        run = data.get("running", 0)
        done = data.get("done", 0)
        fail = data.get("failed", 0)

        try:
            self._lbl_workers.configure(text=f"workers: {workers}")
            color = T.ACCENT_RED if fail else (T.ACCENT_GREEN if run else T.TEXT_MUTED)
            self._lbl_jobs.configure(
                text=f"P:{pend:>3} R:{run:>3} D:{done:>3} F:{fail:>3}",
                text_color=color,
            )
        except Exception:
            # Widget was destroyed mid-refresh — ignore.
            pass

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _handle_click(self, view_id: str) -> None:
        if view_id == self._current_view:
            return
        self._current_view = view_id
        self._highlight(view_id)
        try:
            self._on_change(view_id)
        except Exception as e:  # pragma: no cover
            print(f"[sidebar] on_change failed for {view_id}: {e}")

    def _highlight(self, view_id: str) -> None:
        for vid, btn in self._buttons.items():
            if vid == view_id:
                btn.configure(
                    fg_color=T.ACCENT_AMBER,
                    hover_color=T.ACCENT_AMBER_HOVER,
                    text_color="#1a1612",
                    font=T.FONT_BODY_BOLD,
                )
            else:
                btn.configure(
                    fg_color="transparent",
                    hover_color=T.BG_TERTIARY,
                    text_color=T.TEXT_PRIMARY,
                    font=T.FONT_BODY,
                )


__all__ = ["Sidebar", "NAV_ITEMS"]
