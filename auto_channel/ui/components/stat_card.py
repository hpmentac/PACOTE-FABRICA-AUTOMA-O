"""StatCard - compact metric/number display.

Single big number + small muted label + optional sublabel. Used in dashboards
and status panels. Stateless visual: update() refreshes value/sublabel.
"""
from __future__ import annotations

from typing import Optional

import customtkinter as ctk

try:
    from ..theme import COLORS  # type: ignore
except Exception:
    COLORS = {
        "bg_primary": "#1A1612",
        "bg_secondary": "#252019",
        "bg_tertiary": "#2F2922",
        "border": "#3A3329",
        "text_primary": "#F5EFE6",
        "text_muted": "#9A8F80",
        "accent": "#E89B3C",
    }


class StatCard(ctk.CTkFrame):
    """A compact card displaying one metric.

    Layout (vertical):
        label    (small, muted)
        VALUE    (big, accent color)
        sublabel (small, muted) -- optional
    """

    def __init__(
        self,
        master,
        label: str,
        value: str,
        sublabel: Optional[str] = None,
        accent_color: Optional[str] = None,
        **kwargs,
    ):
        super().__init__(
            master,
            fg_color=COLORS.get("bg_secondary", "#252019"),
            border_color=COLORS.get("border", "#3A3329"),
            border_width=1,
            corner_radius=10,
            **kwargs,
        )
        self._accent = accent_color or COLORS.get("accent", "#E89B3C")
        self._label_text = label
        self._value_text = str(value)
        self._sublabel_text = sublabel

        # padding container
        self.grid_columnconfigure(0, weight=1)

        self._lbl = ctk.CTkLabel(
            self,
            text=label.upper(),
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=COLORS.get("text_muted", "#9A8F80"),
            anchor="w",
        )
        self._lbl.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 2))

        self._val = ctk.CTkLabel(
            self,
            text=str(value),
            font=ctk.CTkFont(size=34, weight="bold"),
            text_color=self._accent,
            anchor="w",
        )
        self._val.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 2))

        self._sub = ctk.CTkLabel(
            self,
            text=sublabel or "",
            font=ctk.CTkFont(size=11),
            text_color=COLORS.get("text_muted", "#9A8F80"),
            anchor="w",
        )
        self._sub.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 12))
        if not sublabel:
            self._sub.grid_remove()

    def update(self, value, sublabel: Optional[str] = None):  # type: ignore[override]
        """Refresh the displayed value (and optionally the sublabel)."""
        self._value_text = str(value)
        self._val.configure(text=str(value))
        if sublabel is not None:
            self._sublabel_text = sublabel
            self._sub.configure(text=sublabel)
            if sublabel:
                self._sub.grid()
            else:
                self._sub.grid_remove()

    def set_accent(self, color: str):
        self._accent = color
        self._val.configure(text_color=color)
