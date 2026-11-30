"""LogsView — live log viewer attached to a selectable job.

Lets the user pick a job (running first, then the last 20 done/failed) from
an option menu and streams its log file via the :class:`LiveLog` component
that already lives under ``ui.components``.

The view is import-safe even if ``customtkinter`` is missing — it raises a
clear ImportError only at instantiation time, matching the rest of the UI
modules.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import customtkinter as ctk
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "customtkinter is required for the auto_channel UI. "
        "Install with: pip install customtkinter"
    ) from exc

from .. import theme as T
from ..components.live_log import LiveLog


# Sentinel used in the option menu when no jobs are available.
_NO_JOBS_LABEL = "(nenhum job disponivel)"
_DONE_LIMIT = 20


class LogsView(ctk.CTkFrame):
    """Job picker + live log tail.

    Layout:
        [ Header: title + reload + open folder ]
        [ Job picker (CTkOptionMenu)          ]
        [ Job meta line: "Job: <id> — ch / title" ]
        [ LiveLog (fills the rest)            ]
    """

    def __init__(self, master, app: Optional[Any] = None, **kwargs) -> None:
        super().__init__(
            master,
            fg_color=T.BG_PRIMARY,
            corner_radius=0,
            **kwargs,
        )
        self.app = app

        # job_id -> dict (so we don't lose data when the user picks a label)
        self._jobs: Dict[str, Dict[str, Any]] = {}
        # ordered list of (label_shown_in_menu, job_id)
        self._labels: List[Tuple[str, str]] = []
        self._current_job_id: Optional[str] = None

        self.grid_rowconfigure(3, weight=1)
        self.grid_columnconfigure(0, weight=1)

        self._build_header()
        self._build_picker()
        self._build_meta()
        self._build_log()

        # First fetch
        self.reload_jobs()

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------
    def _build_header(self) -> None:
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew",
                    padx=T.PAD_XL, pady=(T.PAD_XL, T.PAD_SM))
        header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header, text="Logs",
            font=T.FONT_TITLE, text_color=T.TEXT_PRIMARY, anchor="w",
        ).grid(row=0, column=0, sticky="w")

        btns = ctk.CTkFrame(header, fg_color="transparent")
        btns.grid(row=0, column=1, sticky="e")

        ctk.CTkButton(
            btns, text="Recarregar lista",
            command=self.reload_jobs,
            width=140, height=32,
            corner_radius=T.RADIUS_MD,
            fg_color=T.BG_TERTIARY,
            hover_color=T.BORDER,
            text_color=T.TEXT_PRIMARY,
            font=T.FONT_SMALL_BOLD,
        ).pack(side="left", padx=(0, T.PAD_SM))

        ctk.CTkButton(
            btns, text="Abrir pasta jobs/logs",
            command=self._open_logs_folder,
            width=180, height=32,
            corner_radius=T.RADIUS_MD,
            fg_color=T.ACCENT_AMBER,
            hover_color=T.ACCENT_AMBER_HOVER,
            text_color="#1a1612",
            font=T.FONT_SMALL_BOLD,
        ).pack(side="left")

    def _build_picker(self) -> None:
        wrap = ctk.CTkFrame(self, fg_color="transparent")
        wrap.grid(row=1, column=0, sticky="ew",
                  padx=T.PAD_XL, pady=(0, T.PAD_SM))
        wrap.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            wrap, text="Job:",
            font=T.FONT_BODY_BOLD, text_color=T.TEXT_MUTED,
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=(0, T.PAD_SM))

        self._picker_var = ctk.StringVar(value=_NO_JOBS_LABEL)
        self._picker = ctk.CTkOptionMenu(
            wrap,
            values=[_NO_JOBS_LABEL],
            variable=self._picker_var,
            command=self._on_pick,
            width=620,
            height=34,
            corner_radius=T.RADIUS_MD,
            fg_color=T.BG_SECONDARY,
            button_color=T.ACCENT_AMBER,
            button_hover_color=T.ACCENT_AMBER_HOVER,
            text_color=T.TEXT_PRIMARY,
            dropdown_fg_color=T.BG_SECONDARY,
            dropdown_hover_color=T.BG_TERTIARY,
            dropdown_text_color=T.TEXT_PRIMARY,
            font=T.FONT_BODY,
            dropdown_font=T.FONT_BODY,
        )
        self._picker.grid(row=0, column=1, sticky="ew")

    def _build_meta(self) -> None:
        self._meta_lbl = ctk.CTkLabel(
            self, text="Job: — / —",
            font=T.FONT_MONO, text_color=T.TEXT_MUTED, anchor="w",
        )
        self._meta_lbl.grid(row=2, column=0, sticky="ew",
                            padx=T.PAD_XL, pady=(0, T.PAD_SM))

    def _build_log(self) -> None:
        self._live = LiveLog(self, log_path=None, follow=True, from_start=True)
        self._live.grid(row=3, column=0, sticky="nsew",
                        padx=T.PAD_XL, pady=(0, T.PAD_XL))

    # ------------------------------------------------------------------
    # Job sourcing
    # ------------------------------------------------------------------
    def _collect_jobs(self) -> List[Dict[str, Any]]:
        """Pull running + last N done/failed from ``job_queue``.

        Resilient to missing helpers — returns ``[]`` if the queue module
        can't be imported (e.g. fresh checkout, missing deps).
        """
        out: List[Dict[str, Any]] = []
        seen: set = set()
        try:
            from auto_channel import job_queue
        except Exception:
            return out

        def _append_many(items: List[Dict[str, Any]]) -> None:
            for it in items or []:
                jid = str(it.get("id") or it.get("job_id") or "").strip()
                if not jid or jid in seen:
                    continue
                seen.add(jid)
                out.append(it)

        try:
            _append_many(job_queue.list_running())
        except Exception:
            pass
        try:
            _append_many(job_queue.list_done(limit=_DONE_LIMIT))
        except Exception:
            pass
        # Also include failed (helpful for debugging) — capped same as done.
        try:
            list_failed = getattr(job_queue, "list_failed", None)
            if callable(list_failed):
                _append_many(list_failed(limit=_DONE_LIMIT))
        except Exception:
            pass
        return out

    def reload_jobs(self) -> None:
        """Refresh option menu & remember which job was previously selected."""
        jobs = self._collect_jobs()
        self._jobs = {}
        self._labels = []
        for j in jobs:
            jid = str(j.get("id") or j.get("job_id") or "").strip()
            if not jid:
                continue
            self._jobs[jid] = j
            label = self._format_label(j)
            self._labels.append((label, jid))

        if not self._labels:
            self._picker.configure(values=[_NO_JOBS_LABEL])
            self._picker_var.set(_NO_JOBS_LABEL)
            self._meta_lbl.configure(text="Job: — / —")
            return

        labels = [lbl for lbl, _ in self._labels]
        self._picker.configure(values=labels)

        # Keep current selection if still present, else pick the first one.
        preferred_jid: Optional[str] = self._current_job_id
        if preferred_jid not in self._jobs:
            preferred_jid = self._labels[0][1]
        # Find the label for that job_id
        pick_label = labels[0]
        for lbl, jid in self._labels:
            if jid == preferred_jid:
                pick_label = lbl
                break
        self._picker_var.set(pick_label)
        self._on_pick(pick_label)

    # ------------------------------------------------------------------
    # Selection & log binding
    # ------------------------------------------------------------------
    def _on_pick(self, label: str) -> None:
        if label == _NO_JOBS_LABEL:
            self._current_job_id = None
            self._meta_lbl.configure(text="Job: — / —")
            return
        # Resolve label -> job_id
        jid: Optional[str] = None
        for lbl, candidate in self._labels:
            if lbl == label:
                jid = candidate
                break
        if jid is None:
            return
        job = self._jobs.get(jid) or {}
        self._current_job_id = jid

        channel = str(job.get("channel") or "—")
        title = str(job.get("title") or job.get("script") or "—")
        # a fila grava o campo como `state` (nao `status`) — antes mostrava sempre "—".
        status = str(job.get("state") or job.get("status") or "—")
        self._meta_lbl.configure(
            text=f"Job: {jid} — {channel} / {title}   [{status}]",
        )

        log_p = self._resolve_log_path(jid, job)
        if log_p is not None:
            try:
                self._live.load_file(log_p, from_start=True)
            except Exception:
                pass

    def _resolve_log_path(self, job_id: str, job: Dict[str, Any]) -> Optional[Path]:
        # 1) explicit path in the job dict (a fila grava `log_file`)
        raw = job.get("log_file") or job.get("log_path") or job.get("log")
        if raw:
            p = Path(str(raw))
            if p.exists():
                return p
        # 2) ask the queue
        try:
            from auto_channel import job_queue
            return job_queue.log_path(job_id)
        except Exception:
            return None

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _format_label(job: Dict[str, Any]) -> str:
        jid = str(job.get("job_id") or job.get("id") or "?")
        status = str(job.get("state") or job.get("status") or "?")
        channel = str(job.get("channel") or "—")
        title = str(job.get("title") or job.get("script") or "—")
        # keep the dropdown narrow-ish
        if len(title) > 40:
            title = title[:37] + "..."
        return f"[{status}] {jid}  ·  {channel}  ·  {title}"

    def _open_logs_folder(self) -> None:
        try:
            from auto_channel import job_queue
            # log_path returns logs/<id>.log — its parent is the logs dir.
            sample = job_queue.log_path("anything")
            folder = sample.parent
        except Exception:
            folder = Path(__file__).resolve().parents[3] / "auto_channel" / "jobs" / "logs"
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        _open_folder(folder)

    def destroy(self) -> None:
        try:
            self._live.destroy()
        except Exception:
            pass
        super().destroy()


# ---------------------------------------------------------------------------
# OS-level helpers
# ---------------------------------------------------------------------------
def _open_folder(path: Path) -> None:
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception as e:  # pragma: no cover
        print(f"[logs] open folder failed: {e}")


__all__ = ["LogsView"]
