"""BatchNewView - bulk job enqueue screen.

Vertically scrollable form covering:

1. Channel selection (loads ``channels/*.json``).
2. Script source mode: existing ``.txt`` file or list of titles (AI script writer).
3. Editorial overrides (quality, aspect, target duration, motion, overlays,
   karaoke captions, b-roll, Veo budget, priority).
4. Live counter of detected titles + cost / time estimate.
5. Enqueue button that writes one pending job per non-empty title to
   ``job_queue.enqueue``.

This view is a *form*: it never blocks the Tk loop with long work — the only
filesystem call on click is ``job_queue.enqueue`` which is fast (atomic JSON
write per job).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Any, Dict, List, Optional, Tuple

import customtkinter as ctk

from .. import theme as T
from ..components.toggle import LabeledToggle


# ---------------------------------------------------------------------------
# Defaults / constants
# ---------------------------------------------------------------------------
QUALITY_OPTIONS = ["720p", "1080p"]
ASPECT_OPTIONS = ["16:9", "9:16", "1:1"]
PRIORITY_OPTIONS = ["Baixa", "Normal", "Alta"]
# job_queue._priority_prefix clampa negativos -> 0 (assert: max(0, min(99, p))).
# Baixa=-10/Normal=0 viravam identicas. Mantemos os 3 niveis distintos dentro de [0,99]:
# Baixa=0 (sufixo 99-, sorta por ultimo), Normal=5, Alta=10 (sorta primeiro).
PRIORITY_MAP = {"Baixa": 0, "Normal": 5, "Alta": 10}
MODE_FILE = "Roteiro pronto (.txt)"
MODE_TITLES = "Gerar roteiro via IA"

# Cost heuristics (per-video). These are display-only ballparks — pulled from
# CLAUDE.md notes (~188 imgs/vídeo, ~$0.30 Vexira por roteiro+plano, ~51min).
EST_IMGS_PER_VIDEO = 188
EST_VEXIRA_USD_PER_VIDEO = 0.30
EST_MINUTES_PER_VIDEO = 51


def _project_root() -> Path:
    """Return ``auto_channel/`` root regardless of cwd."""
    # ui/views/batch_new.py -> ui/views -> ui -> auto_channel
    return Path(__file__).resolve().parent.parent.parent


def _channels_dir() -> Path:
    return _project_root() / "channels"


# ---------------------------------------------------------------------------
# View
# ---------------------------------------------------------------------------
class BatchNewView(ctk.CTkFrame):
    """Bulk job enqueue form.

    The ``app`` kwarg is the host ``AutoChannelApp``; unused today but kept
    consistent with the other views so the loader can pass it.
    """

    def __init__(self, master, app: Optional[Any] = None, **kwargs):
        super().__init__(master, fg_color=T.BG_PRIMARY, corner_radius=0, **kwargs)
        self.app = app

        # State
        self._channel_files: Dict[str, Path] = {}      # display name -> path
        self._channel_configs: Dict[str, Dict[str, Any]] = {}
        self._current_channel: Optional[str] = None
        self._mode: str = MODE_FILE

        # Layout: single scrollable column.
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)

        self._scroll = ctk.CTkScrollableFrame(
            self,
            fg_color=T.BG_PRIMARY,
            corner_radius=0,
        )
        self._scroll.grid(row=0, column=0, sticky="nsew")
        self._scroll.grid_columnconfigure(0, weight=1)

        # Build sections in order. Each one writes into self._scroll.
        self._build_header()
        self._build_channel_section()
        self._build_mode_section()
        self._build_editorial_section()
        self._build_estimate_section()
        self._build_buttons_section()

        # Boot: load channel list, pick default.
        self._reload_channels()

    # ------------------------------------------------------------------
    # SECTIONS
    # ------------------------------------------------------------------
    def _section(self, title: str) -> ctk.CTkFrame:
        """Return a styled card frame appended to the scrollable column."""
        wrap = ctk.CTkFrame(self._scroll, fg_color=T.BG_SECONDARY,
                            corner_radius=T.RADIUS_LG)
        wrap.grid(sticky="ew", padx=T.PAD_XL, pady=T.PAD_MD)
        wrap.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            wrap, text=title,
            font=T.FONT_SUBTITLE, text_color=T.ACCENT_AMBER,
            anchor="w",
        ).grid(row=0, column=0, sticky="ew",
               padx=T.PAD_LG, pady=(T.PAD_LG, T.PAD_SM))

        body = ctk.CTkFrame(wrap, fg_color="transparent")
        body.grid(row=1, column=0, sticky="ew",
                  padx=T.PAD_LG, pady=(0, T.PAD_LG))
        body.grid_columnconfigure(0, weight=1)
        return body

    # ----- Header --------------------------------------------------------
    def _build_header(self) -> None:
        head = ctk.CTkFrame(self._scroll, fg_color="transparent")
        head.grid(sticky="ew", padx=T.PAD_XL, pady=(T.PAD_XL, T.PAD_MD))
        head.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            head, text="Nova Geração em Lote",
            font=T.FONT_TITLE, text_color=T.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="ew")

        ctk.CTkLabel(
            head,
            text="Enfileire vários vídeos de uma vez. Cada título vira um job pending.",
            font=T.FONT_BODY, text_color=T.TEXT_MUTED,
            anchor="w",
        ).grid(row=1, column=0, sticky="ew", pady=(T.PAD_XS, 0))

    # ----- Channel -------------------------------------------------------
    def _build_channel_section(self) -> None:
        body = self._section("Canal")

        row = ctk.CTkFrame(body, fg_color="transparent")
        row.grid(row=0, column=0, sticky="ew")
        row.grid_columnconfigure(0, weight=1)

        self._cmb_channel = ctk.CTkComboBox(
            row, values=["(carregando...)"],
            state="readonly",
            command=self._on_channel_change,
            font=T.FONT_BODY,
            dropdown_font=T.FONT_BODY,
            fg_color=T.BG_INPUT,
            border_color=T.BORDER,
            button_color=T.ACCENT_AMBER,
            button_hover_color=T.ACCENT_AMBER_HOVER,
            height=36,
        )
        self._cmb_channel.grid(row=0, column=0, sticky="ew")

        btn_reload = ctk.CTkButton(
            row, text="Recarregar",
            command=self._reload_channels,
            width=110, height=36,
            fg_color=T.BG_TERTIARY,
            hover_color=T.BORDER,
            text_color=T.TEXT_PRIMARY,
            font=T.FONT_BODY,
            corner_radius=T.RADIUS_MD,
        )
        btn_reload.grid(row=0, column=1, padx=(T.PAD_SM, 0))

        self._lbl_channel_preview = ctk.CTkLabel(
            body, text="",
            font=T.FONT_SMALL, text_color=T.TEXT_MUTED,
            anchor="w", justify="left",
            wraplength=900,
        )
        self._lbl_channel_preview.grid(row=1, column=0, sticky="ew",
                                       pady=(T.PAD_SM, 0))

    # ----- Mode + sources -----------------------------------------------
    def _build_mode_section(self) -> None:
        body = self._section("Fonte do roteiro")

        self._seg_mode = ctk.CTkSegmentedButton(
            body,
            values=[MODE_FILE, MODE_TITLES],
            command=self._on_mode_change,
            font=T.FONT_BODY,
            selected_color=T.ACCENT_AMBER,
            selected_hover_color=T.ACCENT_AMBER_HOVER,
            unselected_color=T.BG_TERTIARY,
            unselected_hover_color=T.BORDER,
            text_color=T.TEXT_PRIMARY,
            height=36,
        )
        self._seg_mode.set(MODE_FILE)
        self._seg_mode.grid(row=0, column=0, sticky="w", pady=(0, T.PAD_MD))

        # --- mode: file picker ---
        self._frame_file = ctk.CTkFrame(body, fg_color="transparent")
        self._frame_file.grid(row=1, column=0, sticky="ew")
        self._frame_file.grid_columnconfigure(0, weight=1)

        self._ent_script = ctk.CTkEntry(
            self._frame_file,
            placeholder_text="caminho do .txt com o roteiro PT-BR",
            font=T.FONT_BODY,
            fg_color=T.BG_INPUT,
            border_color=T.BORDER,
            text_color=T.TEXT_PRIMARY,
            height=36,
        )
        self._ent_script.grid(row=0, column=0, sticky="ew")

        ctk.CTkButton(
            self._frame_file, text="Procurar arquivo",
            command=self._pick_script_file,
            width=160, height=36,
            fg_color=T.ACCENT_AMBER,
            hover_color=T.ACCENT_AMBER_HOVER,
            text_color="#1a1612",
            font=T.FONT_BODY_BOLD,
            corner_radius=T.RADIUS_MD,
        ).grid(row=0, column=1, padx=(T.PAD_SM, 0))

        ctk.CTkLabel(
            self._frame_file,
            text="Cada job aponta para ESSE arquivo. Para vários vídeos, "
                 "use o modo 'Gerar via IA'.",
            font=T.FONT_SMALL, text_color=T.TEXT_DIM, anchor="w",
        ).grid(row=1, column=0, columnspan=2, sticky="ew",
               pady=(T.PAD_XS, 0))

        # --- mode: titles textbox ---
        self._frame_titles = ctk.CTkFrame(body, fg_color="transparent")
        self._frame_titles.grid(row=2, column=0, sticky="ew", pady=(T.PAD_MD, 0))
        self._frame_titles.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            self._frame_titles,
            text="Cole 1 título por linha. Cada linha vira um job (--title).",
            font=T.FONT_SMALL, text_color=T.TEXT_MUTED, anchor="w",
        ).grid(row=0, column=0, sticky="ew", pady=(0, T.PAD_XS))

        self._txt_titles = ctk.CTkTextbox(
            self._frame_titles,
            height=180,
            font=T.FONT_BODY,
            fg_color=T.BG_INPUT,
            border_color=T.BORDER,
            border_width=1,
            text_color=T.TEXT_PRIMARY,
            wrap="word",
        )
        self._txt_titles.grid(row=1, column=0, sticky="ew")
        self._txt_titles.bind("<KeyRelease>", lambda _e: self._on_titles_changed())

        self._lbl_titles_count = ctk.CTkLabel(
            self._frame_titles, text="0 títulos detectados",
            font=T.FONT_SMALL_BOLD, text_color=T.ACCENT_AMBER, anchor="w",
        )
        self._lbl_titles_count.grid(row=2, column=0, sticky="ew",
                                    pady=(T.PAD_XS, 0))

        # Initially hide titles frame (file mode is default).
        self._frame_titles.grid_remove()

    # ----- Editorial options --------------------------------------------
    def _build_editorial_section(self) -> None:
        body = self._section("Opções editoriais")
        # 2-column grid.
        body.grid_columnconfigure(0, weight=1, uniform="ed")
        body.grid_columnconfigure(1, weight=1, uniform="ed")

        # Quality (left col, row 0)
        col_l = ctk.CTkFrame(body, fg_color="transparent")
        col_l.grid(row=0, column=0, sticky="ew", padx=(0, T.PAD_MD))
        col_l.grid_columnconfigure(0, weight=1)

        col_r = ctk.CTkFrame(body, fg_color="transparent")
        col_r.grid(row=0, column=1, sticky="ew", padx=(T.PAD_MD, 0))
        col_r.grid_columnconfigure(0, weight=1)

        # ---- Quality (left, row 0) ----
        self._mklabel(col_l, "Qualidade de render").grid(row=0, column=0, sticky="ew")
        self._seg_quality = self._mk_segmented(col_l, QUALITY_OPTIONS, "720p",
                                               self._on_editorial_changed)
        self._seg_quality.grid(row=1, column=0, sticky="w", pady=(T.PAD_XS, T.PAD_MD))

        # ---- Aspect (right, row 0) ----
        self._mklabel(col_r, "Aspecto").grid(row=0, column=0, sticky="ew")
        self._seg_aspect = self._mk_segmented(col_r, ASPECT_OPTIONS, "16:9",
                                              self._on_editorial_changed)
        self._seg_aspect.grid(row=1, column=0, sticky="w", pady=(T.PAD_XS, T.PAD_MD))

        # ---- Duration (full row 1, left col) ----
        dur_frame = ctk.CTkFrame(col_l, fg_color="transparent")
        dur_frame.grid(row=2, column=0, sticky="ew", pady=(0, T.PAD_MD))
        dur_frame.grid_columnconfigure(0, weight=1)

        self._lbl_duration = ctk.CTkLabel(
            dur_frame, text="Duração alvo: 600s (10min)",
            font=T.FONT_BODY_BOLD, text_color=T.TEXT_PRIMARY, anchor="w",
        )
        self._lbl_duration.grid(row=0, column=0, sticky="ew")

        self._sld_duration = ctk.CTkSlider(
            dur_frame, from_=300, to=3600, number_of_steps=66,
            command=self._on_duration_changed,
            progress_color=T.ACCENT_AMBER,
            button_color=T.ACCENT_AMBER,
            button_hover_color=T.ACCENT_AMBER_HOVER,
            fg_color=T.BG_TERTIARY,
        )
        self._sld_duration.set(600)
        self._sld_duration.grid(row=1, column=0, sticky="ew", pady=(T.PAD_XS, 0))

        # ---- Priority (right col, row 1) ----
        self._mklabel(col_r, "Prioridade da fila").grid(row=2, column=0, sticky="ew")
        self._seg_priority = self._mk_segmented(col_r, PRIORITY_OPTIONS, "Normal",
                                                self._on_editorial_changed)
        self._seg_priority.grid(row=3, column=0, sticky="w", pady=(T.PAD_XS, T.PAD_MD))

        # ---- Toggles (row 2, spanning both columns) ----
        toggles = ctk.CTkFrame(body, fg_color="transparent")
        toggles.grid(row=2, column=0, columnspan=2, sticky="ew",
                     pady=(T.PAD_SM, 0))
        toggles.grid_columnconfigure(0, weight=1, uniform="tg")
        toggles.grid_columnconfigure(1, weight=1, uniform="tg")

        self._tog_motion = LabeledToggle(
            toggles, "Motion (ken-burns, push-in, pan)",
            default=True,
            description="Aplica respiro a cada shot. Custo zero — só FFmpeg.",
        )
        self._tog_motion.grid(row=0, column=0, sticky="ew",
                              padx=(0, T.PAD_LG), pady=T.PAD_XS)

        self._tog_overlays = LabeledToggle(
            toggles, "Overlays animados",
            default=True,
            description="Stats / lower-thirds via Remotion (.mov alpha).",
            on_change=lambda _v: self._update_estimate(),
        )
        self._tog_overlays.grid(row=0, column=1, sticky="ew",
                                padx=(T.PAD_LG, 0), pady=T.PAD_XS)

        self._tog_captions = LabeledToggle(
            toggles, "Legendas karaokê",
            default=True,
            description="Burn-in SRT word-level (palavra ativa destacada).",
            on_change=lambda _v: self._update_estimate(),
        )
        self._tog_captions.grid(row=1, column=0, sticky="ew",
                                padx=(0, T.PAD_LG), pady=T.PAD_XS)

        self._tog_broll = LabeledToggle(
            toggles, "B-roll Pexels",
            default=True,
            description="Baixa clipes stock para cenas reais (estrada, pátio…).",
            on_change=lambda _v: self._update_estimate(),
        )
        self._tog_broll.grid(row=1, column=1, sticky="ew",
                             padx=(T.PAD_LG, 0), pady=T.PAD_XS)

        self._tog_visual_gate = LabeledToggle(
            toggles, "Parar após auditoria visual",
            default=False,
            description="Gera o plano + visual_audit.json e para antes de B-roll, Nano Banana e Veo.",
            on_change=lambda _v: self._update_estimate(),
        )
        self._tog_visual_gate.grid(row=2, column=0, columnspan=2, sticky="ew",
                                   pady=T.PAD_XS)

        # ---- Veo + budget (row 3, both columns) ----
        veo_box = ctk.CTkFrame(body, fg_color="transparent")
        veo_box.grid(row=3, column=0, columnspan=2, sticky="ew",
                     pady=(T.PAD_SM, 0))
        veo_box.grid_columnconfigure(1, weight=1)

        self._tog_flow = LabeledToggle(
            veo_box, "Veo i2v (flow)",
            default=True,
            description="Cenas-herói no Dark Planner Desktop. Desliga = só stock/still.",
            on_change=self._on_flow_toggled,
        )
        self._tog_flow.grid(row=0, column=0, sticky="nw", padx=(0, T.PAD_LG))

        budget_frame = ctk.CTkFrame(veo_box, fg_color="transparent")
        budget_frame.grid(row=0, column=1, sticky="ew")
        budget_frame.grid_columnconfigure(0, weight=1)

        self._lbl_flow_budget = ctk.CTkLabel(
            budget_frame, text="Budget máx Veo: 22 clipes",
            font=T.FONT_BODY_BOLD, text_color=T.TEXT_PRIMARY, anchor="w",
        )
        self._lbl_flow_budget.grid(row=0, column=0, sticky="ew")

        self._sld_flow_budget = ctk.CTkSlider(
            budget_frame, from_=0, to=50, number_of_steps=50,
            command=self._on_flow_budget_changed,
            progress_color=T.ACCENT_AMBER,
            button_color=T.ACCENT_AMBER,
            button_hover_color=T.ACCENT_AMBER_HOVER,
            fg_color=T.BG_TERTIARY,
        )
        self._sld_flow_budget.set(22)
        self._sld_flow_budget.grid(row=1, column=0, sticky="ew",
                                   pady=(T.PAD_XS, 0))

    def _mklabel(self, parent, text: str) -> ctk.CTkLabel:
        return ctk.CTkLabel(
            parent, text=text,
            font=T.FONT_BODY_BOLD, text_color=T.TEXT_PRIMARY,
            anchor="w",
        )

    def _mk_segmented(self, parent, values, default, on_change) -> ctk.CTkSegmentedButton:
        seg = ctk.CTkSegmentedButton(
            parent, values=values,
            command=lambda _v: on_change(),
            font=T.FONT_BODY,
            selected_color=T.ACCENT_AMBER,
            selected_hover_color=T.ACCENT_AMBER_HOVER,
            unselected_color=T.BG_TERTIARY,
            unselected_hover_color=T.BORDER,
            text_color=T.TEXT_PRIMARY,
            height=32,
        )
        seg.set(default)
        return seg

    # ----- Estimate ------------------------------------------------------
    def _build_estimate_section(self) -> None:
        body = self._section("Estimativa")

        self._lbl_estimate = ctk.CTkLabel(
            body,
            text="0 jobs · 0 créditos DP · ~$0.00 Vexira · ~0min total",
            font=T.FONT_BODY_BOLD, text_color=T.TEXT_PRIMARY,
            anchor="w", justify="left", wraplength=900,
        )
        self._lbl_estimate.grid(row=0, column=0, sticky="ew")

        self._lbl_estimate_detail = ctk.CTkLabel(
            body,
            text="Cada vídeo gera ~188 imgs (Nano Banana) e roteiro+plano via Claude. "
                 "Tempo é ballpark; depende da fila Veo.",
            font=T.FONT_SMALL, text_color=T.TEXT_MUTED,
            anchor="w", justify="left", wraplength=900,
        )
        self._lbl_estimate_detail.grid(row=1, column=0, sticky="ew",
                                       pady=(T.PAD_XS, 0))

    # ----- Buttons -------------------------------------------------------
    def _build_buttons_section(self) -> None:
        wrap = ctk.CTkFrame(self._scroll, fg_color="transparent")
        wrap.grid(sticky="ew", padx=T.PAD_XL, pady=(T.PAD_MD, T.PAD_XL))
        wrap.grid_columnconfigure(0, weight=1)

        row = ctk.CTkFrame(wrap, fg_color="transparent")
        row.grid(row=0, column=0, sticky="e")

        self._btn_cancel = ctk.CTkButton(
            row, text="Cancelar",
            command=self._on_cancel,
            width=120, height=44,
            fg_color=T.BG_TERTIARY,
            hover_color=T.BORDER,
            text_color=T.TEXT_PRIMARY,
            font=T.FONT_BODY,
            corner_radius=T.RADIUS_MD,
        )
        self._btn_cancel.grid(row=0, column=0, padx=(0, T.PAD_SM))

        self._btn_enqueue = ctk.CTkButton(
            row, text="Enfileirar 0 jobs",
            command=self._on_enqueue,
            width=240, height=44,
            fg_color=T.ACCENT_AMBER,
            hover_color=T.ACCENT_AMBER_HOVER,
            text_color="#1a1612",
            font=T.FONT_SUBTITLE,
            corner_radius=T.RADIUS_MD,
        )
        self._btn_enqueue.grid(row=0, column=1)

    # ------------------------------------------------------------------
    # CHANNEL LOADING
    # ------------------------------------------------------------------
    def _reload_channels(self) -> None:
        self._channel_files.clear()
        self._channel_configs.clear()

        chdir = _channels_dir()
        display_names: List[str] = []

        if chdir.exists():
            for p in sorted(chdir.glob("*.json")):
                name = p.name
                # Skip wizard staging files.
                if "_setup_" in name:
                    continue
                if name.endswith(".bak"):
                    continue
                try:
                    cfg = json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    continue
                display = cfg.get("channel") or p.stem
                # Disambiguate if 2 configs share a display name.
                if display in self._channel_files:
                    display = f"{display}  ({p.stem})"
                self._channel_files[display] = p
                self._channel_configs[display] = cfg
                display_names.append(display)

        if not display_names:
            display_names = ["(sem canais em channels/)"]
            self._cmb_channel.configure(values=display_names, state="disabled")
            self._cmb_channel.set(display_names[0])
            self._current_channel = None
            self._lbl_channel_preview.configure(
                text="Nenhum channels/<slug>.json encontrado.",
                text_color=T.ACCENT_RED,
            )
            return

        self._cmb_channel.configure(values=display_names, state="readonly")
        # Keep current selection if still valid; else pick first.
        pick = self._current_channel if self._current_channel in self._channel_files else display_names[0]
        self._cmb_channel.set(pick)
        self._on_channel_change(pick)

    def _on_channel_change(self, display: str) -> None:
        cfg = self._channel_configs.get(display)
        if cfg is None:
            self._current_channel = None
            self._lbl_channel_preview.configure(
                text="canal invalido",
                text_color=T.ACCENT_RED,
            )
            return
        self._current_channel = display

        framework = (cfg.get("script_template") or {}).get("framework") or "—"
        voice_name = (cfg.get("voice") or {}).get("voice_name") or "—"
        # Compact the voice descriptor (it's often very long).
        voice_short = voice_name.split("(")[0].strip() or voice_name
        dur = int(cfg.get("target_duration_seconds") or 0)
        fmt = cfg.get("format") or "—"
        model = cfg.get("claude_model") or "—"
        slug = self._channel_files[display].stem

        preview = (
            f"slug: {slug}   ·   framework: {framework}   ·   voz: {voice_short}   ·   "
            f"duração alvo: {dur}s ({dur//60}min{dur % 60:02d}s)   ·   "
            f"formato: {fmt}   ·   modelo: {model}"
        )
        self._lbl_channel_preview.configure(text=preview, text_color=T.TEXT_MUTED)

        # Push channel defaults into the editorial controls (without forcing
        # — the user may have already tweaked them).
        self._apply_channel_defaults(cfg)
        self._update_estimate()

    def _apply_channel_defaults(self, cfg: Dict[str, Any]) -> None:
        fmt = cfg.get("format")
        if fmt in ASPECT_OPTIONS:
            self._seg_aspect.set(fmt)
        q = ((cfg.get("flow") or {}).get("quality")) or "720p"
        if q in QUALITY_OPTIONS:
            self._seg_quality.set(q)
        dur = cfg.get("target_duration_seconds")
        if isinstance(dur, (int, float)):
            d = max(300, min(3600, int(dur)))
            self._sld_duration.set(d)
            self._update_duration_label(d)
        budget = cfg.get("flow_budget")
        if isinstance(budget, (int, float)):
            b = max(0, min(50, int(budget)))
            self._sld_flow_budget.set(b)
            self._update_flow_budget_label(b)

    # ------------------------------------------------------------------
    # MODE / TITLES
    # ------------------------------------------------------------------
    def _on_mode_change(self, value: str) -> None:
        self._mode = value
        if value == MODE_FILE:
            self._frame_file.grid()
            self._frame_titles.grid_remove()
        else:
            self._frame_file.grid_remove()
            self._frame_titles.grid()
        self._update_estimate()

    def _pick_script_file(self) -> None:
        path = filedialog.askopenfilename(
            title="Selecione o roteiro .txt",
            filetypes=[("Texto", "*.txt"), ("Todos", "*.*")],
        )
        if path:
            self._ent_script.delete(0, "end")
            self._ent_script.insert(0, path)
            self._update_estimate()

    def _on_titles_changed(self) -> None:
        n = len(self._collect_titles())
        self._lbl_titles_count.configure(
            text=f"{n} título{'' if n == 1 else 's'} detectado{'' if n == 1 else 's'}",
        )
        self._update_estimate()

    def _collect_titles(self) -> List[str]:
        raw = self._txt_titles.get("1.0", "end")
        out: List[str] = []
        for line in raw.splitlines():
            t = line.strip()
            if t:
                out.append(t)
        return out

    # ------------------------------------------------------------------
    # EDITORIAL HOOKS
    # ------------------------------------------------------------------
    def _update_duration_label(self, value: int) -> None:
        mins = value // 60
        secs = value % 60
        self._lbl_duration.configure(
            text=f"Duração alvo: {value}s ({mins}min{secs:02d}s)",
        )

    def _on_duration_changed(self, value: float) -> None:
        v = int(round(value))
        self._update_duration_label(v)
        self._update_estimate()

    def _update_flow_budget_label(self, value: int) -> None:
        self._lbl_flow_budget.configure(text=f"Budget máx Veo: {value} clipes")

    def _on_flow_budget_changed(self, value: float) -> None:
        v = int(round(value))
        self._update_flow_budget_label(v)
        self._update_estimate()

    def _on_flow_toggled(self, value: bool) -> None:
        # Disable the budget slider when flow is off (visual cue).
        try:
            self._sld_flow_budget.configure(state="normal" if value else "disabled")
        except Exception:
            pass
        self._update_estimate()

    def _on_editorial_changed(self) -> None:
        self._update_estimate()

    # ------------------------------------------------------------------
    # ESTIMATE
    # ------------------------------------------------------------------
    def _count_jobs(self) -> int:
        if self._mode == MODE_TITLES:
            return len(self._collect_titles())
        # File mode: 1 job per non-empty path. The file is shared but each
        # title repeat would just re-run — so we treat file mode as 1 job.
        path = self._ent_script.get().strip()
        return 1 if path else 0

    def _update_estimate(self) -> None:
        n = self._count_jobs()
        imgs = n * EST_IMGS_PER_VIDEO
        usd = n * EST_VEXIRA_USD_PER_VIDEO
        minutes = n * EST_MINUTES_PER_VIDEO

        # Bias the time estimate by toggled-off stages (rough heuristic).
        if not self._tog_overlays.get():
            minutes = int(minutes * 0.85)
        if not self._tog_broll.get():
            minutes = int(minutes * 0.95)
        if not self._tog_flow.get():
            minutes = int(minutes * 0.55)
            imgs = int(imgs * 0.3)
            usd = usd * 0.7
        if self._tog_visual_gate.get():
            minutes = int(minutes * 0.35)
            imgs = 0

        hours = minutes // 60
        rem = minutes % 60
        time_str = f"{hours}h{rem:02d}min" if hours else f"~{rem}min"

        self._lbl_estimate.configure(
            text=(
                f"{n} job{'' if n == 1 else 's'}   ·   "
                f"{imgs} imgs (~{n} créditos DP)   ·   "
                f"~${usd:.2f} Vexira   ·   "
                f"~{EST_MINUTES_PER_VIDEO}min/vídeo  →  total {time_str}"
            )
        )
        # Update the enqueue button label.
        self._btn_enqueue.configure(
            text=f"Enfileirar {n} job{'' if n == 1 else 's'}",
        )

    # ------------------------------------------------------------------
    # ENQUEUE
    # ------------------------------------------------------------------
    def _toggles_to_args(self) -> List[str]:
        """Map UI controls (toggles + sliders + segmented) -> run.py CLI flags.

        Every widget here MUST have a corresponding flag in run.py:_build_parser()
        — otherwise the UI is a lie. See run.py for the runtime overrides.
        """
        args: List[str] = []
        # Negative flags (run.py default = enabled).
        if not self._tog_overlays.get():
            args.append("--no-overlays")
        if not self._tog_broll.get():
            args.append("--no-broll")
        if not self._tog_flow.get():
            args.append("--no-flow")
        if not self._tog_captions.get():
            args.append("--no-subtitles")
        if not self._tog_motion.get():
            args.append("--no-motion")
        if self._tog_visual_gate.get():
            args.append("--gate-visual-plan")

        # Segmented + slider overrides (config-level, run.py escreve em runtime).
        quality = (self._seg_quality.get() or "").strip()
        if quality in QUALITY_OPTIONS:
            args += ["--quality", quality]
        aspect = (self._seg_aspect.get() or "").strip()
        if aspect in ASPECT_OPTIONS:
            args += ["--aspect", aspect]
        try:
            dur = int(round(self._sld_duration.get()))
            if dur > 0:
                args += ["--target-duration", str(dur)]
        except Exception:
            pass
        try:
            budget = int(round(self._sld_flow_budget.get()))
            if budget >= 0:
                args += ["--flow-budget", str(budget)]
        except Exception:
            pass
        return args

    def _on_enqueue(self) -> None:
        if not self._current_channel:
            messagebox.showerror("Canal", "Selecione um canal primeiro.")
            return
        slug = self._channel_files[self._current_channel].stem

        prio_lbl = self._seg_priority.get() or "Normal"
        priority = PRIORITY_MAP.get(prio_lbl, 5)
        extra_args = self._toggles_to_args()
        # extra_args inclui aspect/quality/target-duration/flow-budget/motion: todas
        # as flags acima sao validas em run.py:_build_parser (escrevem em config em runtime).

        enqueued = 0
        skipped = 0
        first_error: Optional[str] = None

        try:
            # Local import — keeps the view importable without the worker stack
            # being installed.
            from auto_channel import job_queue
        except Exception as e:
            messagebox.showerror(
                "Erro",
                f"Nao consegui importar auto_channel.job_queue:\n{e}",
            )
            return

        if self._mode == MODE_FILE:
            script_path = self._ent_script.get().strip()
            if not script_path:
                messagebox.showerror(
                    "Roteiro",
                    "Informe o caminho do .txt ou troque para 'Gerar via IA'.",
                )
                return
            if not os.path.isfile(script_path):
                messagebox.showerror(
                    "Roteiro",
                    f"Arquivo nao encontrado:\n{script_path}",
                )
                return
            try:
                job_queue.enqueue(
                    channel=slug,
                    script_file=script_path,
                    priority=priority,
                    args=list(extra_args),
                )
                enqueued += 1
            except Exception as e:  # pragma: no cover
                first_error = str(e)
                skipped += 1

        else:  # MODE_TITLES
            titles = self._collect_titles()
            if not titles:
                messagebox.showerror(
                    "Títulos",
                    "Cole pelo menos 1 título na lista.",
                )
                return
            for title in titles:
                # Title mode: job_queue.enqueue agora aceita script_file vazio
                # quando args contem --title. O worker.py detecta has_title em args
                # e NAO adiciona --script-file no cmd do run.py (eles sao mutex no argparse).
                args = ["--title", title, *extra_args]
                try:
                    job_queue.enqueue(
                        channel=slug,
                        script_file="",
                        priority=priority,
                        args=args,
                    )
                    enqueued += 1
                except Exception as e:
                    skipped += 1
                    if first_error is None:
                        first_error = str(e)

        # Feedback.
        if enqueued == 0:
            messagebox.showerror(
                "Nada enfileirado",
                first_error or "Nenhum job foi enfileirado.",
            )
            return

        msg = f"{enqueued} job{'' if enqueued == 1 else 's'} enfileirado{'' if enqueued == 1 else 's'} para '{slug}'."
        if skipped:
            msg += f"\n{skipped} pulado(s)."
        if first_error:
            msg += f"\nPrimeiro erro: {first_error}"
        messagebox.showinfo("Sucesso", msg)
        self._reset_form()

    # ------------------------------------------------------------------
    # CANCEL / RESET
    # ------------------------------------------------------------------
    def _on_cancel(self) -> None:
        if messagebox.askyesno("Cancelar", "Limpar o formulario?"):
            self._reset_form()

    def _reset_form(self) -> None:
        self._ent_script.delete(0, "end")
        try:
            self._txt_titles.delete("1.0", "end")
        except Exception:
            pass
        self._on_titles_changed()
        self._update_estimate()


__all__ = ["BatchNewView"]
