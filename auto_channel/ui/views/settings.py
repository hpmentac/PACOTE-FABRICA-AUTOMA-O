"""SettingsView — environment & paths inspector.

Three sections:
    * API Keys — PRESENCE only (CLAUDE.md §11: secret values must NEVER be
      written/displayed anywhere). For each tracked env var: green check if
      ``len(os.environ.get(var, "")) > 0`` else red cross. Non-secret config
      knobs (CLAUDE_PROVIDER, CLAUDE_MODEL) ARE shown as plain text — they
      are not credentials.
    * Paths — runs/, jobs/, channels/. Each row has a small "Abrir pasta" button.
    * Sobre — version + doc/provider links.

The view does NOT load secrets from the .env file; it reads only from the
current process environment (the same env the workers see).
"""

from __future__ import annotations

import os
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Any, List, Optional, Tuple

try:
    import customtkinter as ctk
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "customtkinter is required for the auto_channel UI. "
        "Install with: pip install customtkinter"
    ) from exc

from .. import theme as T


# ---------------------------------------------------------------------------
# Paths (resolved at import time — these don't change at runtime)
# ---------------------------------------------------------------------------
# auto_channel/ui/views/settings.py -> auto_channel/
_PKG_ROOT = Path(__file__).resolve().parents[2]
_REPO_ROOT = _PKG_ROOT.parent

_PATH_RUNS = _PKG_ROOT / "runs"
_PATH_JOBS = _PKG_ROOT / "jobs"
_PATH_CHANNELS = _PKG_ROOT / "channels"
# O .env REAL/canonico fica em auto_channel/.env (= _PKG_ROOT), que e o 1o que o
# env_loader procura. Antes isto apontava pro pai (_REPO_ROOT) -> o card pintava
# "nao existe" e "Abrir .env" abria/criava o arquivo ERRADO ("minhas chaves nao pegam").
_PATH_DOTENV = (_PKG_ROOT / ".env") if (_PKG_ROOT / ".env").exists() else (_REPO_ROOT / ".env")
_PATH_CLAUDE_MD = _PKG_ROOT / "CLAUDE.md"

# Secret env vars: only their PRESENCE is shown, NEVER the value (CLAUDE.md §11).
_SECRET_VARS: Tuple[str, ...] = (
    "CLAUDE_API_KEY",
    "DARKPLANNER_API_KEY",
    "PEXELS_API_KEY",
)
# Non-secret config vars: value is shown verbatim. These are NOT credentials,
# just routing/model hints.
_VISIBLE_VARS: Tuple[str, ...] = (
    "CLAUDE_PROVIDER",
    "CLAUDE_MODEL",
    "CLAUDE_BASE_URL",
)

_VEXIRA_URL = "https://api.vexira.org/anthropic/v1/messages"


def _read_version() -> str:
    """Best-effort version read from ``auto_channel/__init__.py``.

    Falls back to a hardcoded label if no ``__version__`` is exported.
    """
    try:
        import auto_channel  # type: ignore
        v = getattr(auto_channel, "__version__", None)
        if v:
            return str(v)
    except Exception:
        pass
    return "v8 (script-driven)"


class SettingsView(ctk.CTkFrame):
    """Read-only environment inspector + folder shortcuts."""

    def __init__(self, master, app: Optional[Any] = None, **kwargs) -> None:
        super().__init__(
            master,
            fg_color=T.BG_PRIMARY,
            corner_radius=0,
            **kwargs,
        )
        self.app = app

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        self._build_header()
        self._build_scroll()
        self._build_sections()

    # ------------------------------------------------------------------
    # Layout scaffolding
    # ------------------------------------------------------------------
    def _build_header(self) -> None:
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew",
                    padx=T.PAD_XL, pady=(T.PAD_XL, T.PAD_SM))
        header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            header, text="Config",
            font=T.FONT_TITLE, text_color=T.TEXT_PRIMARY, anchor="w",
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkButton(
            header, text="Recarregar",
            command=self._reload,
            width=120, height=32,
            corner_radius=T.RADIUS_MD,
            fg_color=T.BG_TERTIARY,
            hover_color=T.BORDER,
            text_color=T.TEXT_PRIMARY,
            font=T.FONT_SMALL_BOLD,
        ).grid(row=0, column=1, sticky="e")

    def _build_scroll(self) -> None:
        self._scroll = ctk.CTkScrollableFrame(
            self,
            fg_color=T.BG_PRIMARY,
            corner_radius=0,
            scrollbar_button_color=T.BG_TERTIARY,
            scrollbar_button_hover_color=T.BORDER,
        )
        self._scroll.grid(row=1, column=0, sticky="nsew",
                          padx=T.PAD_XL, pady=(0, T.PAD_XL))
        self._scroll.grid_columnconfigure(0, weight=1)

    def _build_sections(self) -> None:
        self._section_widgets: List[ctk.CTkBaseClass] = []
        self._build_api_section(row=0)
        self._build_paths_section(row=1)
        self._build_about_section(row=2)

    def _reload(self) -> None:
        for w in self._section_widgets:
            try:
                w.destroy()
            except Exception:
                pass
        self._section_widgets = []
        self._build_sections()

    # ==================================================================
    # SECTION: API Keys  (presence-only — NEVER show secret values)
    # ==================================================================
    def _build_api_section(self, row: int) -> None:
        card = self._section_card(self._scroll, "API Keys", row=row)
        body = ctk.CTkFrame(card, fg_color="transparent")
        body.pack(fill="x", padx=T.PAD_LG, pady=(0, T.PAD_LG))

        # Hint: spell out the security policy right in the UI so anyone
        # opening this view knows we never show values.
        ctk.CTkLabel(
            body,
            text=("Indicador de presenca apenas — nunca exibimos o valor (CLAUDE.md §11). "
                  "Para alterar uma chave, edite o .env ou exporte no terminal antes de subir a UI."),
            font=T.FONT_SMALL, text_color=T.TEXT_MUTED,
            anchor="w", justify="left", wraplength=860,
        ).pack(fill="x", pady=(0, T.PAD_SM))

        # Presence rows — secret vars
        for var in _SECRET_VARS:
            present = self._is_set(var)
            self._make_presence_row(body, var, present)

        # Separator
        sep = ctk.CTkFrame(body, height=1, fg_color=T.BORDER)
        sep.pack(fill="x", pady=T.PAD_SM)

        # Visible-value rows — non-secret config knobs
        for var in _VISIBLE_VARS:
            self._make_value_row(body, var, os.environ.get(var, ""))

        # Action: open .env
        actions = ctk.CTkFrame(body, fg_color="transparent")
        actions.pack(fill="x", pady=(T.PAD_SM, 0))

        env_label = f".env: {_PATH_DOTENV}"
        ctk.CTkLabel(
            actions, text=env_label,
            font=T.FONT_MONO_SMALL,
            text_color=T.TEXT_DIM if _PATH_DOTENV.exists() else T.ACCENT_YELLOW,
            anchor="w",
        ).pack(side="left", fill="x", expand=True)

        ctk.CTkButton(
            actions, text="Abrir .env",
            command=lambda: self._open_path(_PATH_DOTENV),
            width=120, height=30,
            corner_radius=T.RADIUS_MD,
            fg_color=T.ACCENT_AMBER,
            hover_color=T.ACCENT_AMBER_HOVER,
            text_color="#1a1612",
            font=T.FONT_SMALL_BOLD,
        ).pack(side="right")

        self._section_widgets.append(card)

    @staticmethod
    def _is_set(var: str) -> bool:
        """Truthy iff the env var is exported AND non-empty (len > 0)."""
        v = os.environ.get(var, "")
        # Per spec: "len > 0". We never inspect the value itself.
        return len(v) > 0

    def _make_presence_row(self, parent, name: str, present: bool) -> None:
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=2)
        row.grid_columnconfigure(1, weight=1)

        # Status badge: check or cross. We use unicode glyphs (themed by color).
        icon = "✓" if present else "✗"
        color = T.ACCENT_GREEN if present else T.ACCENT_RED
        ctk.CTkLabel(
            row, text=icon,
            font=T.FONT_BODY_BOLD, text_color=color, width=20,
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            row, text=name,
            font=T.FONT_MONO, text_color=T.TEXT_PRIMARY, anchor="w",
        ).grid(row=0, column=1, sticky="w", padx=(T.PAD_SM, 0))

        status_text = "definida" if present else "nao definida"
        ctk.CTkLabel(
            row, text=status_text,
            font=T.FONT_SMALL, text_color=color, anchor="e",
        ).grid(row=0, column=2, sticky="e", padx=(T.PAD_SM, 0))

    def _make_value_row(self, parent, name: str, value: str) -> None:
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=2)
        row.grid_columnconfigure(1, weight=1)

        present = len(value) > 0
        icon = "•" if present else "○"
        color = T.TEXT_PRIMARY if present else T.TEXT_DIM
        ctk.CTkLabel(
            row, text=icon,
            font=T.FONT_BODY_BOLD, text_color=color, width=20,
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            row, text=name,
            font=T.FONT_MONO, text_color=T.TEXT_PRIMARY, anchor="w",
        ).grid(row=0, column=1, sticky="w", padx=(T.PAD_SM, 0))

        shown = value if present else "(nao definido)"
        ctk.CTkLabel(
            row, text=shown,
            font=T.FONT_MONO_SMALL,
            text_color=T.TEXT_MUTED if present else T.TEXT_DIM,
            anchor="e",
        ).grid(row=0, column=2, sticky="e", padx=(T.PAD_SM, 0))

    # ==================================================================
    # SECTION: Paths
    # ==================================================================
    def _build_paths_section(self, row: int) -> None:
        card = self._section_card(self._scroll, "Paths", row=row)
        body = ctk.CTkFrame(card, fg_color="transparent")
        body.pack(fill="x", padx=T.PAD_LG, pady=(0, T.PAD_LG))

        items: List[Tuple[str, Path]] = [
            ("runs/", _PATH_RUNS),
            ("jobs/", _PATH_JOBS),
            ("channels/", _PATH_CHANNELS),
        ]
        for label, p in items:
            self._make_path_row(body, label, p)

        self._section_widgets.append(card)

    def _make_path_row(self, parent, label: str, path: Path) -> None:
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=2)
        row.grid_columnconfigure(1, weight=1)

        exists = path.exists()
        dot = "●" if exists else "○"
        dot_color = T.ACCENT_GREEN if exists else T.TEXT_DIM
        ctk.CTkLabel(
            row, text=dot,
            font=T.FONT_BODY_BOLD, text_color=dot_color, width=20,
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            row, text=label,
            font=T.FONT_BODY_BOLD, text_color=T.TEXT_PRIMARY, anchor="w",
        ).grid(row=0, column=1, sticky="w", padx=(T.PAD_SM, T.PAD_SM))

        ctk.CTkLabel(
            row, text=str(path),
            font=T.FONT_MONO_SMALL, text_color=T.TEXT_MUTED, anchor="w",
        ).grid(row=0, column=2, sticky="w", padx=(0, T.PAD_SM))

        ctk.CTkButton(
            row, text="Abrir pasta",
            command=lambda p=path: self._open_path(p, create=True),
            width=110, height=28,
            corner_radius=T.RADIUS_MD,
            fg_color=T.BG_TERTIARY,
            hover_color=T.BORDER,
            text_color=T.TEXT_PRIMARY,
            font=T.FONT_SMALL_BOLD,
        ).grid(row=0, column=3, sticky="e")

    # ==================================================================
    # SECTION: Sobre
    # ==================================================================
    def _build_about_section(self, row: int) -> None:
        card = self._section_card(self._scroll, "Sobre", row=row)
        body = ctk.CTkFrame(card, fg_color="transparent")
        body.pack(fill="x", padx=T.PAD_LG, pady=(0, T.PAD_LG))

        version = _read_version()
        ctk.CTkLabel(
            body, text=f"auto_channel  ·  {version}",
            font=T.FONT_BODY_BOLD, text_color=T.ACCENT_AMBER, anchor="w",
        ).pack(fill="x", pady=(0, T.PAD_XS))
        ctk.CTkLabel(
            body, text="faceless video pipeline — universal (DNA por canal)",
            font=T.FONT_SMALL, text_color=T.TEXT_MUTED, anchor="w",
        ).pack(fill="x", pady=(0, T.PAD_SM))

        # Links / shortcuts
        links = ctk.CTkFrame(body, fg_color="transparent")
        links.pack(fill="x")

        ctk.CTkButton(
            links, text="Docs (CLAUDE.md)",
            command=lambda: self._open_path(_PATH_CLAUDE_MD),
            width=160, height=30,
            corner_radius=T.RADIUS_MD,
            fg_color=T.BG_TERTIARY,
            hover_color=T.BORDER,
            text_color=T.TEXT_PRIMARY,
            font=T.FONT_SMALL_BOLD,
        ).pack(side="left", padx=(0, T.PAD_SM))

        ctk.CTkButton(
            links, text="Vexira",
            command=lambda: self._open_url(_VEXIRA_URL),
            width=110, height=30,
            corner_radius=T.RADIUS_MD,
            fg_color=T.BG_TERTIARY,
            hover_color=T.BORDER,
            text_color=T.TEXT_PRIMARY,
            font=T.FONT_SMALL_BOLD,
        ).pack(side="left")

        ctk.CTkLabel(
            body, text=_VEXIRA_URL,
            font=T.FONT_MONO_SMALL, text_color=T.TEXT_DIM, anchor="w",
        ).pack(fill="x", pady=(T.PAD_SM, 0))

        self._section_widgets.append(card)

    # ==================================================================
    # Generic helpers
    # ==================================================================
    @staticmethod
    def _section_card(parent, title: str, row: int) -> ctk.CTkFrame:
        card = ctk.CTkFrame(
            parent,
            fg_color=T.BG_SECONDARY,
            corner_radius=T.RADIUS_LG,
            border_color=T.BORDER, border_width=1,
        )
        card.grid(row=row, column=0, sticky="ew", pady=(0, T.PAD_MD))
        ctk.CTkLabel(
            card, text=title,
            font=T.FONT_SUBTITLE, text_color=T.TEXT_PRIMARY, anchor="w",
        ).pack(fill="x", padx=T.PAD_LG, pady=(T.PAD_LG, T.PAD_SM))
        return card

    @staticmethod
    def _open_path(path: Path, create: bool = False) -> None:
        try:
            if create and not path.exists():
                # Only create directories; do not create empty .env / .md files.
                if path.suffix == "" or path.name.endswith("/"):
                    path.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                print(f"[config] caminho nao existe: {path}")
                return
            if sys.platform.startswith("win"):
                os.startfile(str(path))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception as e:  # pragma: no cover
            print(f"[config] open failed: {e}")

    @staticmethod
    def _open_url(url: str) -> None:
        try:
            webbrowser.open(url, new=2)
        except Exception as e:  # pragma: no cover
            print(f"[config] open url failed: {e}")


__all__ = ["SettingsView"]
