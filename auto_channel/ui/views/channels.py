"""ChannelsView — manage channel DNA configs (``channels/<slug>.json``).

For each channel found under ``auto_channel/channels/*.json`` this view shows:
    * channel name + niche
    * 3 small status indicators:
        - skill-roteiro file present? (``skills/skill-roteiro-<slug>.md``)
        - voice configured? (``voice.voice_id`` non-empty)
        - visual_director enabled? (``visual_director.enabled == True``)
    * two per-row actions: open the JSON in a system editor, run the setup wizard.

There is also a ``+ Novo canal`` button that prompts for a slug and launches
``python -m auto_channel.run setup --channel <slug>`` in a fresh console.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

try:
    import customtkinter as ctk
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "customtkinter is required for the auto_channel UI. "
        "Install with: pip install customtkinter"
    ) from exc

from .. import theme as T


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
# auto_channel/ui/views/channels.py -> auto_channel/
_PKG_ROOT = Path(__file__).resolve().parents[2]
_CHANNELS_DIR = _PKG_ROOT / "channels"
_SKILLS_DIR = _PKG_ROOT / "skills"

_SLUG_RE = re.compile(r"^[a-z0-9_]+$")


class ChannelsView(ctk.CTkFrame):
    """Channel browser + per-channel actions."""

    def __init__(self, master, app: Optional[Any] = None, **kwargs) -> None:
        super().__init__(
            master,
            fg_color=T.BG_PRIMARY,
            corner_radius=0,
            **kwargs,
        )
        self.app = app
        self._rows: List[ctk.CTkFrame] = []

        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        self._build_header()
        self._build_list()
        self.refresh()

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------
    def _build_header(self) -> None:
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew",
                    padx=T.PAD_XL, pady=(T.PAD_XL, T.PAD_SM))
        header.grid_columnconfigure(0, weight=1)

        title_wrap = ctk.CTkFrame(header, fg_color="transparent")
        title_wrap.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            title_wrap, text="Canais",
            font=T.FONT_TITLE, text_color=T.TEXT_PRIMARY, anchor="w",
        ).pack(side="left")
        ctk.CTkLabel(
            title_wrap, text=f"  ·  {_CHANNELS_DIR}",
            font=T.FONT_MONO_SMALL, text_color=T.TEXT_DIM, anchor="w",
        ).pack(side="left", padx=(T.PAD_SM, 0))

        btns = ctk.CTkFrame(header, fg_color="transparent")
        btns.grid(row=0, column=1, sticky="e")

        ctk.CTkButton(
            btns, text="Recarregar",
            command=self.refresh,
            width=110, height=32,
            corner_radius=T.RADIUS_MD,
            fg_color=T.BG_TERTIARY,
            hover_color=T.BORDER,
            text_color=T.TEXT_PRIMARY,
            font=T.FONT_SMALL_BOLD,
        ).pack(side="left", padx=(0, T.PAD_SM))

        ctk.CTkButton(
            btns, text="+ Novo canal",
            command=self._on_new_channel,
            width=140, height=32,
            corner_radius=T.RADIUS_MD,
            fg_color=T.ACCENT_AMBER,
            hover_color=T.ACCENT_AMBER_HOVER,
            text_color="#1a1612",
            font=T.FONT_SMALL_BOLD,
        ).pack(side="left")

    def _build_list(self) -> None:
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

    # ------------------------------------------------------------------
    # Refresh / row build
    # ------------------------------------------------------------------
    def refresh(self) -> None:
        # tear down previous rows
        for row in self._rows:
            try:
                row.destroy()
            except Exception:
                pass
        self._rows = []

        channels = self._discover_channels()
        if not channels:
            self._render_empty()
            return

        for idx, info in enumerate(channels):
            row = self._build_row(info, idx)
            self._rows.append(row)

    def _render_empty(self) -> None:
        empty = ctk.CTkFrame(
            self._scroll,
            fg_color=T.BG_SECONDARY,
            corner_radius=T.RADIUS_LG,
            border_color=T.BORDER, border_width=1,
        )
        empty.grid(row=0, column=0, sticky="ew", pady=T.PAD_MD)
        ctk.CTkLabel(
            empty, text="Nenhum canal configurado.",
            font=T.FONT_BODY_BOLD, text_color=T.TEXT_PRIMARY,
        ).pack(padx=T.PAD_XL, pady=(T.PAD_LG, T.PAD_XS))
        ctk.CTkLabel(
            empty,
            text='Clique em "+ Novo canal" para criar o primeiro DNA.',
            font=T.FONT_SMALL, text_color=T.TEXT_MUTED,
        ).pack(padx=T.PAD_XL, pady=(0, T.PAD_LG))
        self._rows.append(empty)

    def _build_row(self, info: Dict[str, Any], idx: int) -> ctk.CTkFrame:
        path: Path = info["path"]
        slug: str = info["slug"]
        name: str = info.get("channel") or slug
        niche: str = info.get("niche") or "—"
        sub_niche: str = info.get("sub_niche") or ""
        has_skill: bool = info["has_skill"]
        has_voice: bool = info["has_voice"]
        vd_enabled: bool = info["vd_enabled"]

        row = ctk.CTkFrame(
            self._scroll,
            fg_color=T.BG_SECONDARY,
            corner_radius=T.RADIUS_LG,
            border_color=T.BORDER, border_width=1,
        )
        row.grid(row=idx, column=0, sticky="ew", pady=(0, T.PAD_SM))
        row.grid_columnconfigure(0, weight=1)

        # --- LEFT: name + meta + status pills -----------------------------
        left = ctk.CTkFrame(row, fg_color="transparent")
        left.grid(row=0, column=0, sticky="ew",
                  padx=T.PAD_LG, pady=T.PAD_MD)
        left.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            left, text=name,
            font=T.FONT_SUBTITLE, text_color=T.TEXT_PRIMARY, anchor="w",
        ).grid(row=0, column=0, sticky="w")

        sub = niche if not sub_niche else f"{niche} · {sub_niche}"
        ctk.CTkLabel(
            left, text=f"{slug}   ·   {sub}",
            font=T.FONT_SMALL, text_color=T.TEXT_MUTED, anchor="w",
        ).grid(row=1, column=0, sticky="w", pady=(2, T.PAD_SM))

        pills = ctk.CTkFrame(left, fg_color="transparent")
        pills.grid(row=2, column=0, sticky="w")
        self._make_pill(pills, "skill-roteiro", has_skill).pack(
            side="left", padx=(0, T.PAD_XS))
        self._make_pill(pills, "voz", has_voice).pack(
            side="left", padx=(0, T.PAD_XS))
        self._make_pill(pills, "visual_director", vd_enabled).pack(
            side="left")

        # --- RIGHT: action buttons ----------------------------------------
        right = ctk.CTkFrame(row, fg_color="transparent")
        right.grid(row=0, column=1, sticky="e",
                   padx=T.PAD_LG, pady=T.PAD_MD)

        ctk.CTkButton(
            right, text="Editar JSON",
            command=lambda p=path: self._open_in_editor(p),
            width=130, height=32,
            corner_radius=T.RADIUS_MD,
            fg_color=T.BG_TERTIARY,
            hover_color=T.BORDER,
            text_color=T.TEXT_PRIMARY,
            font=T.FONT_SMALL_BOLD,
        ).pack(side="left", padx=(0, T.PAD_SM))

        ctk.CTkButton(
            right, text="Setup wizard",
            command=lambda s=slug: self._run_setup(s),
            width=130, height=32,
            corner_radius=T.RADIUS_MD,
            fg_color=T.ACCENT_AMBER,
            hover_color=T.ACCENT_AMBER_HOVER,
            text_color="#1a1612",
            font=T.FONT_SMALL_BOLD,
        ).pack(side="left")

        return row

    @staticmethod
    def _make_pill(parent, label: str, ok: bool) -> ctk.CTkFrame:
        """Tiny status pill: green dot + label if ok, red dot + label if not."""
        wrap = ctk.CTkFrame(
            parent,
            fg_color=T.BG_TERTIARY,
            corner_radius=12,
            border_color=T.BORDER, border_width=1,
        )
        dot_color = T.ACCENT_GREEN if ok else T.ACCENT_RED
        text_color = T.TEXT_PRIMARY if ok else T.TEXT_MUTED
        icon = "●"
        ctk.CTkLabel(
            wrap, text=icon,
            font=T.FONT_SMALL_BOLD, text_color=dot_color,
        ).pack(side="left", padx=(T.PAD_SM, T.PAD_XS), pady=2)
        ctk.CTkLabel(
            wrap, text=label,
            font=T.FONT_SMALL, text_color=text_color,
        ).pack(side="left", padx=(0, T.PAD_SM), pady=2)
        return wrap

    # ------------------------------------------------------------------
    # Channel discovery
    # ------------------------------------------------------------------
    def _discover_channels(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        if not _CHANNELS_DIR.exists():
            return out
        for p in sorted(_CHANNELS_DIR.glob("*.json")):
            # Skip backup files like fatos_mecanicos.json.original.bak
            if p.name.endswith(".bak") or ".bak." in p.name:
                continue
            try:
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                # Corrupt / not really a channel — still surface the file but
                # with empty fields so the user can fix it.
                data = {}
            slug = str(data.get("slug") or p.stem)
            info: Dict[str, Any] = {
                "path": p,
                "slug": slug,
                "channel": data.get("channel"),
                "niche": data.get("niche"),
                "sub_niche": data.get("sub_niche"),
                "has_skill": self._skill_exists(slug),
                "has_voice": self._voice_ok(data),
                "vd_enabled": self._vd_enabled(data),
            }
            out.append(info)
        return out

    @staticmethod
    def _skill_exists(slug: str) -> bool:
        return (_SKILLS_DIR / f"skill-roteiro-{slug}.md").exists()

    @staticmethod
    def _voice_ok(data: Dict[str, Any]) -> bool:
        voice = data.get("voice") or {}
        return bool(str(voice.get("voice_id") or "").strip())

    @staticmethod
    def _vd_enabled(data: Dict[str, Any]) -> bool:
        vd = data.get("visual_director") or {}
        return bool(vd.get("enabled"))

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _open_in_editor(self, path: Path) -> None:
        try:
            if sys.platform.startswith("win"):
                # os.startfile picks the registered handler for .json — usually
                # VSCode/Notepad++ if installed, falls back to Notepad.
                os.startfile(str(path))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception as e:  # pragma: no cover
            print(f"[channels] open editor failed: {e}")

    def _run_setup(self, slug: str) -> None:
        """Spawn the interactive setup wizard in a NEW console window.

        Uses ``python -m auto_channel.run setup --channel <slug>``. The CWD is
        set to the parent of the package so imports resolve identically to a
        normal terminal session (per project CLAUDE.md §12).
        """
        try:
            cwd = _PKG_ROOT.parent
            args = [sys.executable or "python", "-m", "auto_channel.run",
                    "setup", "--channel", slug]
            if sys.platform.startswith("win"):
                # CREATE_NEW_CONSOLE = 0x00000010
                CREATE_NEW_CONSOLE = 0x00000010
                subprocess.Popen(
                    args,
                    cwd=str(cwd),
                    creationflags=CREATE_NEW_CONSOLE,
                )
            else:
                # Best-effort: open a terminal emulator. Fall back to plain spawn.
                term = os.environ.get("TERMINAL") or "x-terminal-emulator"
                try:
                    subprocess.Popen([term, "-e", *args], cwd=str(cwd))
                except Exception:
                    subprocess.Popen(args, cwd=str(cwd))
        except Exception as e:  # pragma: no cover
            print(f"[channels] setup wizard failed: {e}")

    def _on_new_channel(self) -> None:
        dlg = ctk.CTkInputDialog(
            text="Slug do canal (ex: meu_canal — minusculas, sem espacos):",
            title="Novo canal",
        )
        raw = dlg.get_input()
        if raw is None:
            return
        slug = raw.strip().lower().replace(" ", "_")
        slug = re.sub(r"[^a-z0-9_]+", "", slug)
        if not slug or not _SLUG_RE.match(slug):
            print(f"[channels] slug invalido: {raw!r}")
            return
        self._run_setup(slug)


__all__ = ["ChannelsView"]
