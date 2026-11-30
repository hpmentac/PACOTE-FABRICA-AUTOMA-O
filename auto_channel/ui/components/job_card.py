"""JobCard - compact row representing a single job in the queue.

Job dict shape (lenient — falls back gracefully if keys missing):
    {
        "id": str,
        "status": "pending"|"running"|"done"|"failed"|"cancelled",
        "channel": str,
        "title": str,
        "worker": str | None,
        "duration_s": float | None,
        "started_at": float | None,
        "log_path": str | None,
        "output_path": str | None,
        "error": str | None,
    }

The `on_action` callback receives (action_name, job_dict):
    action_name in {"view_log", "cancel", "promote", "open_video", "retry"}.
"""
from __future__ import annotations

from typing import Callable, Optional

import customtkinter as ctk

try:
    from ..theme import COLORS  # type: ignore
except Exception:
    COLORS = {
        "bg_primary": "#1A1612",
        "bg_secondary": "#252019",
        "bg_tertiary": "#2F2922",
        "bg_hover": "#332C22",
        "border": "#3A3329",
        "text_primary": "#F5EFE6",
        "text_muted": "#9A8F80",
        "accent": "#E89B3C",
        "ok": "#4ADE80",
        "warn": "#F59E0B",
        "err": "#EF4444",
        "info": "#60A5FA",
    }


# (icon, color_key) per status
_STATUS_STYLE = {
    "pending":   ("○", "text_muted"),  # ○
    "queued":    ("○", "text_muted"),
    "running":   ("●", "info"),        # ●
    "done":      ("✓", "ok"),          # ✓
    "success":   ("✓", "ok"),
    "failed":    ("✗", "err"),         # ✗
    "error":     ("✗", "err"),
    "cancelled": ("—", "text_muted"),  # —
}

# Buttons per state: list of (label, action_key)
_STATE_BUTTONS = {
    "pending":   [("↑ Promover", "promote"), ("✕ Cancelar", "cancel")],
    "queued":    [("↑ Promover", "promote"), ("✕ Cancelar", "cancel")],
    "running":   [("Ver log", "view_log"), ("Cancelar", "cancel")],
    "done":      [("▶ Abrir vídeo", "open_video")],
    "success":   [("▶ Abrir vídeo", "open_video")],
    "failed":    [("↻ Retry", "retry"), ("Ver log", "view_log")],
    "error":     [("↻ Retry", "retry"), ("Ver log", "view_log")],
    "cancelled": [("↻ Retry", "retry")],
}


def _fmt_duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return "--"
    try:
        s = int(seconds)
    except (TypeError, ValueError):
        return "--"
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m{s % 60:02d}s"
    return f"{s // 3600}h{(s % 3600) // 60:02d}m"


class JobCard(ctk.CTkFrame):
    """A single horizontal row representing one job."""

    def __init__(
        self,
        master,
        job: dict,
        on_action: Optional[Callable[[str, dict], None]] = None,
        **kwargs,
    ):
        super().__init__(
            master,
            fg_color=COLORS.get("bg_secondary", "#252019"),
            border_color=COLORS.get("border", "#3A3329"),
            border_width=1,
            corner_radius=8,
            **kwargs,
        )
        self._job = dict(job)
        self._on_action = on_action
        self._default_bg = COLORS.get("bg_secondary", "#252019")
        self._hover_bg = COLORS.get("bg_hover", "#332C22")

        self.grid_columnconfigure(1, weight=1)

        # Status icon
        status = (self._job.get("status") or "pending").lower()
        icon, color_key = _STATUS_STYLE.get(status, ("○", "text_muted"))
        self._icon_lbl = ctk.CTkLabel(
            self,
            text=icon,
            font=ctk.CTkFont(size=18, weight="bold"),
            text_color=COLORS.get(color_key, COLORS.get("text_muted")),
            width=28,
        )
        self._icon_lbl.grid(row=0, column=0, rowspan=2, padx=(12, 6), pady=10)

        # Title (channel · title)
        channel = self._job.get("channel") or "?"
        title = self._job.get("title") or self._job.get("id") or "(sem título)"
        title_text = f"{channel} · {title}"
        self._title_lbl = ctk.CTkLabel(
            self,
            text=title_text,
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=COLORS.get("text_primary", "#F5EFE6"),
            anchor="w",
        )
        self._title_lbl.grid(row=0, column=1, sticky="ew", padx=(2, 10), pady=(10, 0))

        # Meta line (worker · duration · extra)
        meta_text = self._build_meta_text()
        self._meta_lbl = ctk.CTkLabel(
            self,
            text=meta_text,
            font=ctk.CTkFont(size=11),
            text_color=COLORS.get("text_muted", "#9A8F80"),
            anchor="w",
        )
        self._meta_lbl.grid(row=1, column=1, sticky="ew", padx=(2, 10), pady=(0, 10))

        # Action buttons (right side)
        self._actions_frame = ctk.CTkFrame(self, fg_color="transparent")
        self._actions_frame.grid(row=0, column=2, rowspan=2, padx=(0, 10), pady=8)
        self._render_buttons(status)

        # Hover effect
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        for child in (self._icon_lbl, self._title_lbl, self._meta_lbl):
            child.bind("<Enter>", self._on_enter)
            child.bind("<Leave>", self._on_leave)

    # -- internals --------------------------------------------------------

    def _build_meta_text(self) -> str:
        bits = []
        worker = self._job.get("worker")
        if worker:
            bits.append(f"worker {worker}")
        dur = self._job.get("duration_s")
        if dur is not None:
            bits.append(_fmt_duration(dur))
        err = self._job.get("error")
        if err:
            err_short = str(err)
            if len(err_short) > 60:
                err_short = err_short[:57] + "..."
            bits.append(err_short)
        return "  ·  ".join(bits) if bits else " "

    def _render_buttons(self, status: str):
        # clear
        for w in self._actions_frame.winfo_children():
            w.destroy()
        btns = _STATE_BUTTONS.get(status, [])
        for label, action in btns:
            color = COLORS.get("accent", "#E89B3C")
            if action in ("cancel",):
                color = COLORS.get("err", "#EF4444")
            elif action in ("view_log", "promote"):
                color = COLORS.get("bg_tertiary", "#2F2922")
            b = ctk.CTkButton(
                self._actions_frame,
                text=label,
                width=110,
                height=28,
                font=ctk.CTkFont(size=11, weight="bold"),
                fg_color=color,
                hover_color=COLORS.get("bg_hover", "#332C22"),
                text_color=COLORS.get("text_primary", "#F5EFE6"),
                command=lambda a=action: self._fire(a),
            )
            b.pack(side="left", padx=3)

    def _fire(self, action: str):
        if self._on_action:
            try:
                self._on_action(action, dict(self._job))
            except Exception:
                # never crash the UI loop on callback errors
                pass

    def _on_enter(self, _e=None):
        try:
            self.configure(fg_color=self._hover_bg)
        except Exception:
            pass

    def _on_leave(self, _e=None):
        try:
            self.configure(fg_color=self._default_bg)
        except Exception:
            pass

    # -- public -----------------------------------------------------------

    def update_job(self, job: dict):
        """Refresh the card with a new job dict (same id, new state)."""
        self._job = dict(job)
        status = (self._job.get("status") or "pending").lower()
        icon, color_key = _STATUS_STYLE.get(status, ("○", "text_muted"))
        self._icon_lbl.configure(
            text=icon, text_color=COLORS.get(color_key, COLORS.get("text_muted"))
        )
        channel = self._job.get("channel") or "?"
        title = self._job.get("title") or self._job.get("id") or "(sem título)"
        self._title_lbl.configure(text=f"{channel} · {title}")
        self._meta_lbl.configure(text=self._build_meta_text())
        self._render_buttons(status)
