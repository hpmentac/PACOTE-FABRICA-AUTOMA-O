"""LabeledToggle - switch + label (+ optional description line).

A wrapper around CTkSwitch with consistent layout:
    [SWITCH]  Label
              optional description (muted, smaller)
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
        "border": "#3A3329",
        "text_primary": "#F5EFE6",
        "text_muted": "#9A8F80",
        "accent": "#E89B3C",
    }


class LabeledToggle(ctk.CTkFrame):
    """Switch + label + optional muted description (second line)."""

    def __init__(
        self,
        master,
        label: str,
        default: bool = False,
        description: Optional[str] = None,
        on_change: Optional[Callable[[bool], None]] = None,
        **kwargs,
    ):
        super().__init__(master, fg_color="transparent", **kwargs)
        self._on_change = on_change
        self._var = ctk.BooleanVar(value=bool(default))

        self.grid_columnconfigure(1, weight=1)

        self._switch = ctk.CTkSwitch(
            self,
            text="",
            variable=self._var,
            onvalue=True,
            offvalue=False,
            command=self._fire,
            progress_color=COLORS.get("accent", "#E89B3C"),
            button_color=COLORS.get("text_primary", "#F5EFE6"),
            button_hover_color=COLORS.get("text_primary", "#F5EFE6"),
            width=40,
        )
        self._switch.grid(row=0, column=0, rowspan=2, sticky="nw", padx=(0, 10), pady=(2, 2))

        self._label = ctk.CTkLabel(
            self,
            text=label,
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=COLORS.get("text_primary", "#F5EFE6"),
            anchor="w",
            justify="left",
        )
        self._label.grid(row=0, column=1, sticky="ew")

        self._desc = ctk.CTkLabel(
            self,
            text=description or "",
            font=ctk.CTkFont(size=11),
            text_color=COLORS.get("text_muted", "#9A8F80"),
            anchor="w",
            justify="left",
            wraplength=420,
        )
        self._desc.grid(row=1, column=1, sticky="ew", pady=(0, 2))
        if not description:
            self._desc.grid_remove()

    # -- internals --------------------------------------------------------

    def _fire(self):
        if self._on_change:
            try:
                self._on_change(bool(self._var.get()))
            except Exception:
                pass

    # -- public -----------------------------------------------------------

    def get(self) -> bool:
        return bool(self._var.get())

    def set(self, value: bool):
        self._var.set(bool(value))

    def set_description(self, text: Optional[str]):
        self._desc.configure(text=text or "")
        if text:
            self._desc.grid()
        else:
            self._desc.grid_remove()
