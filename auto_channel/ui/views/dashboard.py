"""Dashboard view for the auto_channel desktop UI.

Top-level summary of *today*: cards (done/running/pending/failed), daily-goal
progress bar, worker status dots, throughput (videos/h and avg min/video) and
quick-action buttons (new batch, start workers, open videos folder).

Auto-refresh is driven by ``after()`` ticks on the Tk main thread — no extra
worker thread — so widget mutations stay safe. Counts are pulled from
``auto_channel.job_queue`` on every tick; widgets are mutated in place via
``StatCard.update`` / ``CTkProgressBar.set`` / direct ``configure`` calls so
that scroll position and focus are preserved.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import customtkinter as ctk
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "customtkinter is required for the auto_channel UI. "
        "Install with: pip install customtkinter"
    ) from exc

# Theme — graceful fallback if anything is missing.
try:
    from .. import theme as T  # type: ignore
    BG_PRIMARY = T.BG_PRIMARY
    BG_SECONDARY = T.BG_SECONDARY
    BG_TERTIARY = T.BG_TERTIARY
    BORDER = T.BORDER
    TEXT_PRIMARY = T.TEXT_PRIMARY
    TEXT_MUTED = T.TEXT_MUTED
    TEXT_DIM = T.TEXT_DIM
    ACCENT_AMBER = T.ACCENT_AMBER
    ACCENT_AMBER_HOVER = T.ACCENT_AMBER_HOVER
    ACCENT_GREEN = T.ACCENT_GREEN
    ACCENT_RED = T.ACCENT_RED
    ACCENT_YELLOW = T.ACCENT_YELLOW
    FONT_TITLE = T.FONT_TITLE
    FONT_SUBTITLE = T.FONT_SUBTITLE
    FONT_BODY = T.FONT_BODY
    FONT_BODY_BOLD = T.FONT_BODY_BOLD
    FONT_SMALL = T.FONT_SMALL
    FONT_SMALL_BOLD = T.FONT_SMALL_BOLD
    PAD_SM = T.PAD_SM
    PAD_MD = T.PAD_MD
    PAD_LG = T.PAD_LG
    PAD_XL = T.PAD_XL
    RADIUS_LG = T.RADIUS_LG
    RADIUS_MD = T.RADIUS_MD
except Exception:  # pragma: no cover - defensive fallback
    BG_PRIMARY = "#1a1612"
    BG_SECONDARY = "#252019"
    BG_TERTIARY = "#2f2820"
    BORDER = "#3A3128"
    TEXT_PRIMARY = "#F5E6D3"
    TEXT_MUTED = "#8B7E6E"
    TEXT_DIM = "#5C5247"
    ACCENT_AMBER = "#C8814A"
    ACCENT_AMBER_HOVER = "#D9925B"
    ACCENT_GREEN = "#5FB39A"
    ACCENT_RED = "#D87B5F"
    ACCENT_YELLOW = "#E0B255"
    FONT_TITLE = ("Segoe UI", 22, "bold")
    FONT_SUBTITLE = ("Segoe UI", 16, "bold")
    FONT_BODY = ("Segoe UI", 13)
    FONT_BODY_BOLD = ("Segoe UI", 13, "bold")
    FONT_SMALL = ("Segoe UI", 11)
    FONT_SMALL_BOLD = ("Segoe UI", 11, "bold")
    PAD_SM = 8
    PAD_MD = 12
    PAD_LG = 16
    PAD_XL = 24
    RADIUS_LG = 10
    RADIUS_MD = 6

# StatCard — let the component fail loudly because the dashboard literally
# can't render without it.
from ..components.stat_card import StatCard


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DAILY_GOAL = 10
REFRESH_MS = 5_000           # auto-refresh interval
# Worker slot dots — mirror the SAFE worker count (default 1; the DP is the
# bottleneck, >1 floods it). Scale via env AUTO_CHANNEL_WORKERS. See CLAUDE.md S10A.
try:
    from auto_channel.job_queue import safe_worker_count as _safe_worker_count

    WORKER_DOTS = _safe_worker_count()
except Exception:  # pragma: no cover - defensive fallback
    WORKER_DOTS = 1
THROUGHPUT_WINDOW_MIN = 60   # "last hour" rolling window
TYPICAL_RUNTIME_MIN = 12.0   # fallback when no jobs finished yet


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _today_utc_midnight() -> datetime:
    now = datetime.now(timezone.utc)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def _parse_iso(ts: Any) -> Optional[datetime]:
    """Robust ISO-8601 parser tolerant of the trailing 'Z' job_queue stamps."""
    if not isinstance(ts, str) or not ts:
        return None
    txt = ts.strip()
    if txt.endswith("Z"):
        txt = txt[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(txt)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _runs_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "runs"


def _open_folder(path: Path) -> None:
    """Open a folder in the OS file manager (best-effort, no-op on failure)."""
    try:
        path.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception:
        pass


# ---------------------------------------------------------------------------
# DashboardView
# ---------------------------------------------------------------------------


class DashboardView(ctk.CTkFrame):
    """Daily-overview dashboard.

    Constructor signature matches every other view in the app:
    ``DashboardView(parent, app=...)``. ``app`` is the host
    :class:`AutoChannelApp` instance used to navigate to other views (e.g.
    ``app.switch_view("nova")``).
    """

    def __init__(self, parent, app=None, **kwargs):
        super().__init__(parent, fg_color=BG_PRIMARY, corner_radius=0, **kwargs)
        self.app = app
        self._refresh_after_id: Optional[str] = None
        self._destroyed = False
        self._worker_dots: List[ctk.CTkLabel] = []
        self._cards: Dict[str, StatCard] = {}

        # ------------------------------------------------------------------
        # Scrollable canvas so the whole dashboard fits on small screens.
        # ------------------------------------------------------------------
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)

        self._scroll = ctk.CTkScrollableFrame(
            self,
            fg_color=BG_PRIMARY,
            corner_radius=0,
            scrollbar_button_color=BG_TERTIARY,
            scrollbar_button_hover_color=BORDER,
        )
        self._scroll.grid(row=0, column=0, sticky="nsew")
        self._scroll.grid_columnconfigure(0, weight=1)

        # Build the content top-to-bottom inside the scroll area.
        self._build_header(self._scroll)
        self._build_cards_row(self._scroll)
        self._build_goal_progress(self._scroll)
        self._build_workers_section(self._scroll)
        self._build_throughput_section(self._scroll)
        self._build_quick_actions(self._scroll)

        # Lifecycle.
        self.bind("<Destroy>", self._on_destroy)

        # First populate + start the polling cycle.
        self.refresh()
        self._schedule_refresh()

    # ------------------------------------------------------------------
    # Layout builders
    # ------------------------------------------------------------------

    def _build_header(self, parent) -> None:
        header = ctk.CTkFrame(parent, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=PAD_XL, pady=(PAD_XL, PAD_LG))
        header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header,
            text="Dashboard",
            font=FONT_TITLE,
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            header,
            text="visao geral da producao de hoje",
            font=FONT_BODY,
            text_color=TEXT_MUTED,
            anchor="w",
        ).grid(row=1, column=0, sticky="w", pady=(2, 0))

    # ------------------------------------------------------------------

    def _build_cards_row(self, parent) -> None:
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.grid(row=1, column=0, sticky="ew", padx=PAD_XL, pady=(0, PAD_LG))
        for i in range(4):
            row.grid_columnconfigure(i, weight=1, uniform="cards")

        specs = [
            ("done",    "Prontos hoje", ACCENT_GREEN, "+0 desde 12h"),
            ("running", "Em producao",  ACCENT_AMBER, "0 ativos"),
            ("pending", "Pendentes",    TEXT_PRIMARY, "0 na fila"),
            ("failed",  "Falhados",     ACCENT_RED,   "0 hoje"),
        ]
        for col, (key, label, color, sub) in enumerate(specs):
            card = StatCard(
                row,
                label=label,
                value="0",
                sublabel=sub,
                accent_color=color,
            )
            card.grid(row=0, column=col, sticky="nsew",
                      padx=(0 if col == 0 else PAD_MD, 0))
            self._cards[key] = card

    # ------------------------------------------------------------------

    def _build_goal_progress(self, parent) -> None:
        wrap = ctk.CTkFrame(
            parent,
            fg_color=BG_SECONDARY,
            border_color=BORDER,
            border_width=1,
            corner_radius=RADIUS_LG,
        )
        wrap.grid(row=2, column=0, sticky="ew", padx=PAD_XL, pady=(0, PAD_LG))
        wrap.grid_columnconfigure(0, weight=1)

        head = ctk.CTkFrame(wrap, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=PAD_LG, pady=(PAD_LG, PAD_SM))
        head.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            head, text="Meta diaria",
            font=FONT_SUBTITLE, text_color=TEXT_PRIMARY, anchor="w",
        ).grid(row=0, column=0, sticky="w")

        self._goal_label = ctk.CTkLabel(
            head,
            text=f"0 de {DAILY_GOAL} videos hoje (0%)",
            font=FONT_BODY_BOLD, text_color=ACCENT_AMBER, anchor="e",
        )
        self._goal_label.grid(row=0, column=1, sticky="e")

        self._goal_bar = ctk.CTkProgressBar(
            wrap,
            height=14,
            corner_radius=RADIUS_MD,
            progress_color=ACCENT_AMBER,
            fg_color=BG_TERTIARY,
        )
        self._goal_bar.grid(row=1, column=0, sticky="ew",
                            padx=PAD_LG, pady=(0, PAD_LG))
        self._goal_bar.set(0.0)

    # ------------------------------------------------------------------

    def _build_workers_section(self, parent) -> None:
        wrap = ctk.CTkFrame(
            parent,
            fg_color=BG_SECONDARY,
            border_color=BORDER,
            border_width=1,
            corner_radius=RADIUS_LG,
        )
        wrap.grid(row=3, column=0, sticky="ew", padx=PAD_XL, pady=(0, PAD_LG))
        wrap.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            wrap, text="Workers",
            font=FONT_SUBTITLE, text_color=TEXT_PRIMARY, anchor="w",
        ).grid(row=0, column=0, columnspan=2, sticky="w",
               padx=PAD_LG, pady=(PAD_LG, PAD_SM))

        # Dots row.
        dots_row = ctk.CTkFrame(wrap, fg_color="transparent")
        dots_row.grid(row=1, column=0, sticky="w", padx=PAD_LG, pady=(0, PAD_LG))

        for i in range(WORKER_DOTS):
            col = ctk.CTkFrame(dots_row, fg_color="transparent")
            col.grid(row=0, column=i, padx=(0 if i == 0 else PAD_LG, 0))
            dot = ctk.CTkLabel(
                col, text="⬤",                  # ⬤
                font=("Segoe UI", 18),
                text_color=TEXT_DIM,
            )
            dot.grid(row=0, column=0)
            ctk.CTkLabel(
                col, text=f"w{i + 1}",
                font=FONT_SMALL, text_color=TEXT_MUTED,
            ).grid(row=1, column=0, pady=(2, 0))
            self._worker_dots.append(dot)

        self._workers_summary = ctk.CTkLabel(
            wrap, text="0/4 ativos",
            font=FONT_SMALL, text_color=TEXT_MUTED, anchor="e",
        )
        self._workers_summary.grid(row=1, column=1, sticky="e",
                                   padx=PAD_LG, pady=(0, PAD_LG))

        self._btn_start_workers = ctk.CTkButton(
            wrap,
            text=("Iniciar worker" if WORKER_DOTS == 1 else f"Iniciar {WORKER_DOTS} workers"),
            command=self._on_start_workers,
            fg_color=ACCENT_AMBER,
            hover_color=ACCENT_AMBER_HOVER,
            text_color=BG_PRIMARY,
            font=FONT_BODY_BOLD,
            corner_radius=RADIUS_MD,
            height=36,
        )
        self._btn_start_workers.grid(row=2, column=0, columnspan=2, sticky="w",
                                     padx=PAD_LG, pady=(0, PAD_LG))

    # ------------------------------------------------------------------

    def _build_throughput_section(self, parent) -> None:
        wrap = ctk.CTkFrame(
            parent,
            fg_color=BG_SECONDARY,
            border_color=BORDER,
            border_width=1,
            corner_radius=RADIUS_LG,
        )
        wrap.grid(row=4, column=0, sticky="ew", padx=PAD_XL, pady=(0, PAD_LG))
        wrap.grid_columnconfigure(0, weight=1)
        wrap.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            wrap, text="Throughput",
            font=FONT_SUBTITLE, text_color=TEXT_PRIMARY, anchor="w",
        ).grid(row=0, column=0, columnspan=2, sticky="w",
               padx=PAD_LG, pady=(PAD_LG, PAD_SM))

        # Left metric: rate.
        left = ctk.CTkFrame(wrap, fg_color="transparent")
        left.grid(row=1, column=0, sticky="w", padx=PAD_LG, pady=(0, PAD_LG))
        ctk.CTkLabel(
            left, text="Ultima hora",
            font=FONT_SMALL_BOLD, text_color=TEXT_MUTED, anchor="w",
        ).grid(row=0, column=0, sticky="w")
        self._lbl_rate = ctk.CTkLabel(
            left, text="0 videos/h",
            font=("Segoe UI", 20, "bold"),
            text_color=TEXT_PRIMARY, anchor="w",
        )
        self._lbl_rate.grid(row=1, column=0, sticky="w", pady=(2, 0))

        # Right metric: avg duration.
        right = ctk.CTkFrame(wrap, fg_color="transparent")
        right.grid(row=1, column=1, sticky="w", padx=PAD_LG, pady=(0, PAD_LG))
        ctk.CTkLabel(
            right, text="Tempo medio",
            font=FONT_SMALL_BOLD, text_color=TEXT_MUTED, anchor="w",
        ).grid(row=0, column=0, sticky="w")
        self._lbl_avg = ctk.CTkLabel(
            right, text="— min/video",
            font=("Segoe UI", 20, "bold"),
            text_color=TEXT_PRIMARY, anchor="w",
        )
        self._lbl_avg.grid(row=1, column=0, sticky="w", pady=(2, 0))

    # ------------------------------------------------------------------

    def _build_quick_actions(self, parent) -> None:
        wrap = ctk.CTkFrame(parent, fg_color="transparent")
        wrap.grid(row=5, column=0, sticky="ew", padx=PAD_XL, pady=(0, PAD_XL))
        for i in range(3):
            wrap.grid_columnconfigure(i, weight=1, uniform="actions")

        btn_new = ctk.CTkButton(
            wrap,
            text="+  Novo lote",
            command=self._on_new_batch,
            fg_color=ACCENT_AMBER,
            hover_color=ACCENT_AMBER_HOVER,
            text_color=BG_PRIMARY,
            font=FONT_BODY_BOLD,
            corner_radius=RADIUS_MD,
            height=56,
        )
        btn_new.grid(row=0, column=0, sticky="ew",
                     padx=(0, PAD_MD))

        btn_workers = ctk.CTkButton(
            wrap,
            text=("▶  Iniciar worker" if WORKER_DOTS == 1 else f"▶  Iniciar {WORKER_DOTS} workers"),
            command=self._on_start_workers,
            fg_color=BG_SECONDARY,
            hover_color=BG_TERTIARY,
            text_color=TEXT_PRIMARY,
            border_color=BORDER,
            border_width=1,
            font=FONT_BODY_BOLD,
            corner_radius=RADIUS_MD,
            height=56,
        )
        btn_workers.grid(row=0, column=1, sticky="ew",
                         padx=(0, PAD_MD))

        btn_open = ctk.CTkButton(
            wrap,
            text="\U0001F4C1  Abrir pasta de videos",
            command=self._on_open_videos_folder,
            fg_color=BG_SECONDARY,
            hover_color=BG_TERTIARY,
            text_color=TEXT_PRIMARY,
            border_color=BORDER,
            border_width=1,
            font=FONT_BODY_BOLD,
            corner_radius=RADIUS_MD,
            height=56,
        )
        btn_open.grid(row=0, column=2, sticky="ew")

    # ------------------------------------------------------------------
    # Data
    # ------------------------------------------------------------------

    def _collect_stats(self) -> Dict[str, Any]:
        """Pull every metric we need in one shot from ``job_queue``.

        Returns a dict with derived counters; never raises (best-effort).
        """
        stats: Dict[str, Any] = {
            "done_today": 0,
            "running": 0,
            "pending": 0,
            "failed_today": 0,
            "done_since_noon": 0,
            "videos_last_hour": 0,
            "avg_minutes": None,
            "running_jobs": [],
        }
        try:
            from auto_channel import job_queue  # type: ignore
        except Exception:
            return stats

        today0 = _today_utc_midnight()
        noon = today0 + timedelta(hours=12)
        hour_ago = datetime.now(timezone.utc) - timedelta(minutes=THROUGHPUT_WINDOW_MIN)

        try:
            pending = job_queue.list_pending() or []
            stats["pending"] = len(pending)
        except Exception:
            pass

        try:
            running = job_queue.list_running() or []
            stats["running"] = len(running)
            stats["running_jobs"] = running
        except Exception:
            pass

        # Done — pull a generous slice so "today" filtering is meaningful even
        # after a busy week. We only need timestamps, this is cheap.
        try:
            done = job_queue.list_done(limit=200) or []
        except Exception:
            done = []

        durations_min: List[float] = []
        for j in done:
            finished = _parse_iso(j.get("finished_at") or j.get("ended_at"))
            if finished is None:
                continue
            if finished >= today0:
                stats["done_today"] += 1
            if finished >= noon:
                stats["done_since_noon"] += 1
            if finished >= hour_ago:
                stats["videos_last_hour"] += 1
            dur = j.get("duration_s")
            try:
                if dur is not None and float(dur) > 0:
                    durations_min.append(float(dur) / 60.0)
            except (TypeError, ValueError):
                continue

        if durations_min:
            stats["avg_minutes"] = sum(durations_min) / len(durations_min)

        try:
            failed = job_queue.list_failed(limit=200) or []
        except Exception:
            failed = []
        for j in failed:
            finished = _parse_iso(j.get("finished_at") or j.get("ended_at"))
            if finished is not None and finished >= today0:
                stats["failed_today"] += 1

        return stats

    # ------------------------------------------------------------------
    # Refresh
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """Re-query ``job_queue`` and update widgets in place.

        Safe to call at any time from the Tk main thread. No widgets are
        recreated — we only mutate text/values so scroll/focus survive.
        """
        if self._destroyed:
            return
        try:
            stats = self._collect_stats()
        except Exception:
            stats = {}

        done_today = int(stats.get("done_today", 0))
        running = int(stats.get("running", 0))
        pending = int(stats.get("pending", 0))
        failed_today = int(stats.get("failed_today", 0))
        done_since_noon = int(stats.get("done_since_noon", 0))

        # Cards.
        if "done" in self._cards:
            self._cards["done"].update(done_today, f"+{done_since_noon} desde 12h")
        if "running" in self._cards:
            self._cards["running"].update(
                running, f"{running} ativo{'s' if running != 1 else ''}"
            )
        if "pending" in self._cards:
            self._cards["pending"].update(
                pending, f"{pending} na fila"
            )
        if "failed" in self._cards:
            self._cards["failed"].update(
                failed_today, f"{failed_today} hoje"
            )

        # Daily goal.
        pct = min(1.0, done_today / float(DAILY_GOAL)) if DAILY_GOAL > 0 else 0.0
        pct_int = int(round(pct * 100))
        try:
            self._goal_bar.set(pct)
        except Exception:
            pass
        try:
            self._goal_label.configure(
                text=f"{done_today} de {DAILY_GOAL} videos hoje ({pct_int}%)"
            )
        except Exception:
            pass

        # Workers — light up one dot per running job, up to WORKER_DOTS.
        active = min(WORKER_DOTS, running)
        for i, dot in enumerate(self._worker_dots):
            try:
                dot.configure(
                    text_color=ACCENT_GREEN if i < active else TEXT_DIM
                )
            except Exception:
                pass
        try:
            self._workers_summary.configure(
                text=f"{active}/{WORKER_DOTS} ativos"
            )
        except Exception:
            pass

        # Throughput.
        videos_h = int(stats.get("videos_last_hour", 0))
        try:
            self._lbl_rate.configure(text=f"{videos_h} videos/h")
        except Exception:
            pass

        avg = stats.get("avg_minutes")
        if avg is None and TYPICAL_RUNTIME_MIN:
            try:
                self._lbl_avg.configure(text="— min/video")
            except Exception:
                pass
        else:
            try:
                self._lbl_avg.configure(text=f"{avg:.1f} min/video")
            except Exception:
                pass

    def _schedule_refresh(self) -> None:
        if self._destroyed:
            return
        try:
            self._refresh_after_id = self.after(REFRESH_MS, self._tick)
        except Exception:
            self._refresh_after_id = None

    def _tick(self) -> None:
        if self._destroyed:
            return
        try:
            self.refresh()
        finally:
            self._schedule_refresh()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def _on_destroy(self, event=None) -> None:
        # Only react to *our* destroy, not children bubbling up.
        if event is not None and getattr(event, "widget", None) is not self:
            return
        self._destroyed = True
        if self._refresh_after_id is not None:
            try:
                self.after_cancel(self._refresh_after_id)
            except Exception:
                pass
            self._refresh_after_id = None

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def _on_new_batch(self) -> None:
        """Navigate to the 'new batch' / 'nova' view."""
        if self.app is None or not hasattr(self.app, "switch_view"):
            return
        # Prefer an explicit 'batch_new' route if the app has one; otherwise
        # fall back to 'nova' (the current new-job view in NAV_ITEMS).
        for target in ("batch_new", "nova"):
            try:
                self.app.switch_view(target)
                return
            except Exception:
                continue

    def _on_start_workers(self) -> None:
        """Best-effort: start the SAFE number of worker subprocesses (default 1).

        The DP backend is the bottleneck; >1 worker floods it (see
        job_queue.safe_worker_count / CLAUDE.md S10A). We try, in order:
        (a) a tray_app helper, (b) a job_queue helper, then (c) spawn
        ``python -m auto_channel.worker --id wN`` directly. All swallow errors —
        the UI must not crash if the backend isn't wired yet.
        """
        try:
            from auto_channel.job_queue import (
                configured_worker_ids,
                safe_worker_count,
            )
            worker_ids = configured_worker_ids()
            n = safe_worker_count()
        except Exception:
            worker_ids = ["w1"]
            n = 1

        # (a) tray_app integration if the app exposes one.
        tray = getattr(self.app, "tray_app", None) if self.app is not None else None
        if tray is not None:
            for attr in ("start_workers", "start_all", "ensure_workers"):
                fn = getattr(tray, attr, None)
                if callable(fn):
                    try:
                        fn(n)
                    except TypeError:
                        try:
                            fn()
                        except Exception:
                            pass
                    except Exception:
                        pass
                    self.refresh()
                    return

        # (b) job_queue helper, if it gains one later.
        try:
            from auto_channel import job_queue  # type: ignore
            fn = getattr(job_queue, "start_workers", None)
            if callable(fn):
                fn(n)
                self.refresh()
                return
        except Exception:
            pass

        # (c) Fallback: spawn detached worker subprocesses. Done on a
        # background thread so a slow spawn never freezes the Tk loop.
        def _spawn() -> None:
            for wid in worker_ids:
                try:
                    creationflags = 0
                    if sys.platform.startswith("win"):
                        # CREATE_NO_WINDOW so daemons don't pop consoles.
                        creationflags = 0x08000000
                    subprocess.Popen(
                        [sys.executable, "-m", "auto_channel.worker",
                         "--id", wid],  # NOTE: worker argparse accepts --id, not --worker-id
                        cwd=str(Path(__file__).resolve().parents[3]),
                        creationflags=creationflags,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        close_fds=True,
                    )
                except Exception:
                    continue

        threading.Thread(target=_spawn, name="dash-start-workers",
                         daemon=True).start()

    def _on_open_videos_folder(self) -> None:
        _open_folder(_runs_dir())


__all__ = ["DashboardView"]
