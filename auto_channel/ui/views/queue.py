"""QueueView - the "Fila de Jobs" screen.

Layout (top to bottom):

    +-----------------------------------------------------------------+
    | Fila              P: 4   R: 1   D: 12   F: 2                     |  header
    +-----------------------------------------------------------------+
    | Canal v  Status v  Periodo v  [busca...]   [Limpar filtros]     |  filter bar
    +-----------------------------------------------------------------+
    | +---------------- JobCard ------------------+                   |
    | +---------------- JobCard ------------------+                   |  scrollable list
    | ...                                                              |
    |                       [ Carregar mais ]                          |
    +-----------------------------------------------------------------+

Auto-refresh: a background loop calls ``self.after(5000, self._refresh)`` on
the Tk main thread. The refresh diffs against the cached snapshot
(``self._cards: dict[job_id, JobCard]``) so cards whose state hasn't changed
are NOT recreated — only ``JobCard.update_job`` is called in-place. That
eliminates the flicker / scroll-jump you'd get from a wholesale rebuild.

Action dispatch (``_on_job_action``):
    view_log   -> open a CTkToplevel containing a LiveLog tailing the job log.
    cancel     -> pending: move json to failed/ with error="cancelled by user".
                  running: SIGTERM the worker_pid (best-effort, cross-platform).
    retry      -> read the failed json, ``job_queue.enqueue`` a fresh pending
                  job using the same channel/script_file/args + priority +10.
    promote    -> rewrite the pending json with priority + 10 (under a new
                  filename so the priority prefix sorts correctly).
    open_video -> os.startfile / xdg-open the ``video_path``.

The view is intentionally tolerant: if ``auto_channel.job_queue`` ever fails
to import or returns nothing, the screen renders an empty state instead of
crashing the whole app.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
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
from ..components.job_card import JobCard
from ..components.live_log import LiveLog


# ---------------------------------------------------------------------------
# Tunables
# ---------------------------------------------------------------------------

REFRESH_MS = 5000           # auto-refresh interval
DEFAULT_PAGE_SIZE = 50      # how many cards we keep visible by default
PAGE_STEP = 50              # how many more cards "Carregar mais" reveals

STATUS_OPTIONS = ["Todos", "Pending", "Running", "Done", "Failed"]
PERIOD_OPTIONS = ["Hoje", "Últimas 24h", "Última semana", "Todos"]
CHANNEL_ALL = "Todos"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_iso(ts: Optional[str]) -> Optional[float]:
    """Best-effort ISO-8601 parser. Returns POSIX timestamp or ``None``."""
    if not ts:
        return None
    try:
        s = str(ts).strip()
        if s.endswith("Z"):
            s = s[:-1]
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (ValueError, AttributeError):
        return None


def _job_key_time(job: Dict[str, Any]) -> float:
    """Most representative timestamp for sort/period filtering."""
    for field in ("finished_at", "ended_at", "started_at", "enqueued_at"):
        ts = _parse_iso(job.get(field))
        if ts is not None:
            return ts
    return 0.0


def _job_status(job: Dict[str, Any]) -> str:
    """Normalize whatever state field the job dict carries."""
    return str(job.get("state") or job.get("status") or "pending").lower()


def _job_title(job: Dict[str, Any]) -> str:
    """Display title (falls back to job_id)."""
    return str(
        job.get("title")
        or job.get("script_file")
        or job.get("job_id")
        or job.get("id")
        or ""
    )


def _job_id(job: Dict[str, Any]) -> str:
    return str(job.get("job_id") or job.get("id") or "")


# Status -> sort tier (lower comes first).
_STATUS_ORDER = {
    "running": 0,
    "pending": 1,
    "queued": 1,
    "failed": 2,
    "error": 2,
    "cancelled": 3,
    "done": 4,
    "success": 4,
}


def _sort_key(job: Dict[str, Any]) -> Tuple[int, float, float]:
    """Order: running > pending(priority desc) > failed > done(finished_at desc).

    Returns a tuple usable by ``sorted(... key=...)``. The Python sort is
    ascending, so we negate things we want descending (priority, time).
    """
    status = _job_status(job)
    tier = _STATUS_ORDER.get(status, 5)
    if status in ("pending", "queued"):
        # Higher priority first.
        prio = -float(job.get("priority", 0) or 0)
        # Tie-break: older enqueue first (FIFO inside same priority).
        t = _parse_iso(job.get("enqueued_at")) or 0.0
        return (tier, prio, t)
    if status in ("done", "success", "failed", "error", "cancelled"):
        # Most recent first -> negate timestamp.
        t = -(_parse_iso(job.get("finished_at") or job.get("ended_at")) or 0.0)
        return (tier, t, 0.0)
    # running and anything else
    t = -(_parse_iso(job.get("started_at")) or 0.0)
    return (tier, t, 0.0)


def _open_path_native(path: str) -> None:
    """Open a file with the OS default handler. Best-effort, never raises."""
    if not path:
        return
    try:
        if sys.platform.startswith("win"):
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception:
        pass


def _kill_pid(pid: int) -> bool:
    """Cross-platform SIGTERM. Returns True if the OS accepted the signal."""
    if not pid or pid <= 0:
        return False
    try:
        if sys.platform.startswith("win"):
            # Windows has no SIGTERM; CTRL_BREAK_EVENT needs a console group,
            # so fall back to taskkill which sends WM_CLOSE then terminates.
            res = subprocess.run(
                ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                capture_output=True, timeout=5,
            )
            return res.returncode == 0
        else:
            os.kill(int(pid), signal.SIGTERM)
            return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# QueueView
# ---------------------------------------------------------------------------


class QueueView(ctk.CTkFrame):
    """Jobs queue screen. Read-only-ish: lists, filters, dispatches actions."""

    def __init__(self, master, app: Optional[Any] = None, **kwargs):
        super().__init__(master, fg_color=T.BG_PRIMARY, corner_radius=0, **kwargs)
        self._app = app

        # State -------------------------------------------------------------
        self._cards: Dict[str, JobCard] = {}     # job_id -> JobCard
        self._card_order: List[str] = []         # current rendered order
        self._all_jobs: List[Dict[str, Any]] = []
        self._known_channels: List[str] = []
        self._visible_limit: int = DEFAULT_PAGE_SIZE
        self._log_windows: Dict[str, ctk.CTkToplevel] = {}
        self._refresh_after_id: Optional[str] = None
        self._destroyed: bool = False

        # Layout: header / filter bar / scrollable list ---------------------
        self.grid_rowconfigure(2, weight=1)
        self.grid_columnconfigure(0, weight=1)

        self._build_header()
        self._build_filter_bar()
        self._build_list()
        self._build_load_more()

        # Kick off the loop on the Tk main thread.
        self._refresh()
        self._schedule_next_refresh()

        self.bind("<Destroy>", self._on_destroy)

    # ------------------------------------------------------------------
    # Header
    # ------------------------------------------------------------------
    def _build_header(self) -> None:
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=T.PAD_XL, pady=(T.PAD_LG, T.PAD_SM))
        header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header,
            text="Fila",
            font=T.FONT_TITLE,
            text_color=T.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        self._counters_frame = ctk.CTkFrame(header, fg_color="transparent")
        self._counters_frame.grid(row=0, column=1, sticky="e")

        self._counter_lbls: Dict[str, ctk.CTkLabel] = {}
        for key, label, color in (
            ("pending", "P", T.ACCENT_YELLOW),
            ("running", "R", T.ACCENT_AMBER),
            ("done", "D", T.ACCENT_GREEN),
            ("failed", "F", T.ACCENT_RED),
        ):
            cell = ctk.CTkFrame(self._counters_frame, fg_color="transparent")
            cell.pack(side="left", padx=(T.PAD_MD, 0))
            ctk.CTkLabel(
                cell, text=label, font=T.FONT_SMALL_BOLD,
                text_color=color,
            ).pack(side="left")
            num = ctk.CTkLabel(
                cell, text="0", font=T.FONT_BODY_BOLD,
                text_color=T.TEXT_PRIMARY,
            )
            num.pack(side="left", padx=(T.PAD_XS, 0))
            self._counter_lbls[key] = num

    # ------------------------------------------------------------------
    # Filter bar
    # ------------------------------------------------------------------
    def _build_filter_bar(self) -> None:
        bar = ctk.CTkFrame(
            self,
            fg_color=T.BG_SECONDARY,
            corner_radius=T.RADIUS_MD,
            border_width=1,
            border_color=T.BORDER,
        )
        bar.grid(row=1, column=0, sticky="ew", padx=T.PAD_XL, pady=(0, T.PAD_SM))
        for i in range(6):
            bar.grid_columnconfigure(i, weight=0)
        bar.grid_columnconfigure(3, weight=1)  # search entry takes leftover space

        self._channel_var = ctk.StringVar(value=CHANNEL_ALL)
        self._channel_menu = ctk.CTkOptionMenu(
            bar,
            variable=self._channel_var,
            values=[CHANNEL_ALL],
            command=lambda _v: self._on_filter_changed(),
            font=T.FONT_BODY,
            fg_color=T.BG_INPUT,
            button_color=T.ACCENT_AMBER,
            button_hover_color=T.ACCENT_AMBER_HOVER,
            text_color=T.TEXT_PRIMARY,
            width=160,
        )
        self._channel_menu.grid(row=0, column=0, padx=(T.PAD_MD, T.PAD_SM), pady=T.PAD_MD)

        self._status_var = ctk.StringVar(value="Todos")
        self._status_menu = ctk.CTkOptionMenu(
            bar,
            variable=self._status_var,
            values=STATUS_OPTIONS,
            command=lambda _v: self._on_filter_changed(),
            font=T.FONT_BODY,
            fg_color=T.BG_INPUT,
            button_color=T.ACCENT_AMBER,
            button_hover_color=T.ACCENT_AMBER_HOVER,
            text_color=T.TEXT_PRIMARY,
            width=140,
        )
        self._status_menu.grid(row=0, column=1, padx=T.PAD_SM, pady=T.PAD_MD)

        self._period_var = ctk.StringVar(value="Todos")
        self._period_menu = ctk.CTkOptionMenu(
            bar,
            variable=self._period_var,
            values=PERIOD_OPTIONS,
            command=lambda _v: self._on_filter_changed(),
            font=T.FONT_BODY,
            fg_color=T.BG_INPUT,
            button_color=T.ACCENT_AMBER,
            button_hover_color=T.ACCENT_AMBER_HOVER,
            text_color=T.TEXT_PRIMARY,
            width=160,
        )
        self._period_menu.grid(row=0, column=2, padx=T.PAD_SM, pady=T.PAD_MD)

        self._search_var = ctk.StringVar(value="")
        self._search_entry = ctk.CTkEntry(
            bar,
            textvariable=self._search_var,
            placeholder_text="Buscar por título ou job_id...",
            font=T.FONT_BODY,
            fg_color=T.BG_INPUT,
            text_color=T.TEXT_PRIMARY,
            placeholder_text_color=T.TEXT_DIM,
            border_color=T.BORDER,
        )
        self._search_entry.grid(row=0, column=3, sticky="ew", padx=T.PAD_SM, pady=T.PAD_MD)
        # debounce search via key release -> refilter
        self._search_var.trace_add("write", lambda *_a: self._on_filter_changed())

        self._clear_btn = ctk.CTkButton(
            bar,
            text="Limpar filtros",
            command=self._clear_filters,
            font=T.FONT_SMALL_BOLD,
            fg_color=T.BG_TERTIARY,
            hover_color=T.BORDER,
            text_color=T.TEXT_PRIMARY,
            width=130,
        )
        self._clear_btn.grid(row=0, column=4, padx=(T.PAD_SM, T.PAD_MD), pady=T.PAD_MD)

    # ------------------------------------------------------------------
    # List
    # ------------------------------------------------------------------
    def _build_list(self) -> None:
        self._list = ctk.CTkScrollableFrame(
            self,
            fg_color=T.BG_PRIMARY,
            corner_radius=0,
        )
        self._list.grid(row=2, column=0, sticky="nsew", padx=T.PAD_XL, pady=(0, T.PAD_SM))
        self._list.grid_columnconfigure(0, weight=1)

        # Empty-state label is created lazily inside _render_list.
        self._empty_lbl: Optional[ctk.CTkLabel] = None

    def _build_load_more(self) -> None:
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=3, column=0, sticky="ew", padx=T.PAD_XL, pady=(0, T.PAD_LG))
        footer.grid_columnconfigure(0, weight=1)

        self._load_more_btn = ctk.CTkButton(
            footer,
            text="Carregar mais",
            command=self._load_more,
            font=T.FONT_SMALL_BOLD,
            fg_color=T.BG_TERTIARY,
            hover_color=T.BORDER,
            text_color=T.TEXT_PRIMARY,
            width=160,
        )
        # Show/hide based on whether there are extra results.
        self._load_more_btn.grid(row=0, column=0)
        self._load_more_btn.grid_remove()

    # ------------------------------------------------------------------
    # Filter handlers
    # ------------------------------------------------------------------
    def _on_filter_changed(self) -> None:
        # Reset paging when filters change so the user always sees the top.
        self._visible_limit = DEFAULT_PAGE_SIZE
        self._render_list()

    def _clear_filters(self) -> None:
        self._channel_var.set(CHANNEL_ALL)
        self._status_var.set("Todos")
        self._period_var.set("Todos")
        self._search_var.set("")
        # Re-filtra EXPLICITAMENTE: StringVar.set() com o MESMO valor (filtros ja no
        # default + busca ja vazia) NAO dispara o trace -> o botao "Limpar" as vezes
        # nao fazia nada. Chamar direto garante o re-render sempre.
        try:
            self._on_filter_changed()
        except Exception:
            pass

    def _load_more(self) -> None:
        self._visible_limit += PAGE_STEP
        self._render_list()

    # ------------------------------------------------------------------
    # Data pull
    # ------------------------------------------------------------------
    def _pull_jobs(self) -> List[Dict[str, Any]]:
        """Return every job we know about. Tolerant to missing module/dirs."""
        try:
            from auto_channel import job_queue
        except Exception:
            return []
        try:
            pending = job_queue.list_pending() or []
        except Exception:
            pending = []
        try:
            running = job_queue.list_running() or []
        except Exception:
            running = []
        try:
            # Pull a generous window so old filters still find stuff.
            done = job_queue.list_done(limit=500) or []
        except Exception:
            done = []
        try:
            failed = job_queue.list_failed(limit=500) or []
        except Exception:
            failed = []
        return list(pending) + list(running) + list(done) + list(failed)

    def _pull_counters(self) -> Dict[str, int]:
        try:
            from auto_channel import job_queue
            c = job_queue.counts() or {}
            return {k: int(c.get(k, 0)) for k in ("pending", "running", "done", "failed")}
        except Exception:
            return {"pending": 0, "running": 0, "done": 0, "failed": 0}

    # ------------------------------------------------------------------
    # Filtering / rendering
    # ------------------------------------------------------------------
    def _passes_filters(self, job: Dict[str, Any]) -> bool:
        """All filters combine with AND."""
        # Channel
        sel_channel = self._channel_var.get()
        if sel_channel and sel_channel != CHANNEL_ALL:
            if str(job.get("channel") or "") != sel_channel:
                return False

        # Status
        sel_status = (self._status_var.get() or "Todos").lower()
        if sel_status != "todos":
            status = _job_status(job)
            target = sel_status
            if target == "pending" and status not in ("pending", "queued"):
                return False
            if target == "running" and status != "running":
                return False
            if target == "done" and status not in ("done", "success"):
                return False
            if target == "failed" and status not in ("failed", "error", "cancelled"):
                return False

        # Period
        sel_period = self._period_var.get() or "Todos"
        if sel_period != "Todos":
            now = time.time()
            jt = _job_key_time(job)
            if jt <= 0:
                # No timestamp at all — only show under "Todos".
                return False
            if sel_period == "Hoje":
                today = datetime.now(timezone.utc).astimezone()
                midnight = today.replace(hour=0, minute=0, second=0, microsecond=0)
                if jt < midnight.timestamp():
                    return False
            elif sel_period == "Últimas 24h":
                if jt < now - 24 * 3600:
                    return False
            elif sel_period == "Última semana":
                if jt < now - 7 * 24 * 3600:
                    return False

        # Search (case-insensitive substring over title OR job_id)
        q = (self._search_var.get() or "").strip().lower()
        if q:
            hay = (_job_title(job) + " " + _job_id(job)).lower()
            if q not in hay:
                return False

        return True

    def _render_list(self) -> None:
        """Diff-render the visible JobCards from ``self._all_jobs``."""

        # 1) filter + sort
        filtered = [j for j in self._all_jobs if self._passes_filters(j)]
        filtered.sort(key=_sort_key)

        # 2) cap to current page size
        total = len(filtered)
        visible = filtered[: self._visible_limit]
        visible_ids = [_job_id(j) for j in visible]
        visible_set = set(visible_ids)

        # 3) destroy cards that no longer appear
        for jid in list(self._cards.keys()):
            if jid not in visible_set:
                try:
                    self._cards[jid].destroy()
                except Exception:
                    pass
                del self._cards[jid]

        # 4) clear empty-state label if it's there
        if self._empty_lbl is not None:
            try:
                self._empty_lbl.destroy()
            except Exception:
                pass
            self._empty_lbl = None

        # 5) create-or-update cards, then re-grid in order
        for idx, job in enumerate(visible):
            jid = _job_id(job)
            if not jid:
                # Skip cards we can't track between refreshes.
                continue
            card = self._cards.get(jid)
            if card is None:
                card = JobCard(self._list, job, on_action=self._on_job_action)
                self._cards[jid] = card
            else:
                try:
                    card.update_job(job)
                except Exception:
                    # Recreate on update error so we don't get stuck.
                    try:
                        card.destroy()
                    except Exception:
                        pass
                    card = JobCard(self._list, job, on_action=self._on_job_action)
                    self._cards[jid] = card
            card.grid(row=idx, column=0, sticky="ew", padx=0, pady=(0, T.PAD_SM))

        self._card_order = visible_ids

        # 6) empty state
        if not visible_ids:
            self._empty_lbl = ctk.CTkLabel(
                self._list,
                text="Nenhum job para os filtros atuais.",
                font=T.FONT_BODY,
                text_color=T.TEXT_DIM,
            )
            self._empty_lbl.grid(row=0, column=0, sticky="ew", pady=T.PAD_XL * 2)

        # 7) Load-more visibility
        if total > self._visible_limit:
            self._load_more_btn.configure(
                text=f"Carregar mais  ({self._visible_limit}/{total})"
            )
            self._load_more_btn.grid()
        else:
            self._load_more_btn.grid_remove()

    def _refresh_counters(self, counts: Dict[str, int]) -> None:
        for k, lbl in self._counter_lbls.items():
            try:
                lbl.configure(text=str(int(counts.get(k, 0))))
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Channels filter list
    # ------------------------------------------------------------------
    def _refresh_channels_menu(self) -> None:
        """Rebuild the channels OptionMenu from disk + currently-known jobs."""
        seen: List[str] = []

        # 1) channels/*.json
        try:
            channels_dir = Path(__file__).resolve().parents[2] / "channels"
            if channels_dir.exists():
                for p in sorted(channels_dir.glob("*.json")):
                    name = p.stem
                    if name and name not in seen:
                        seen.append(name)
        except Exception:
            pass

        # 2) channels from jobs themselves (covers ad-hoc names)
        for job in self._all_jobs:
            ch = str(job.get("channel") or "").strip()
            if ch and ch not in seen:
                seen.append(ch)

        seen = sorted(seen)
        if seen == self._known_channels:
            return  # nothing to do

        self._known_channels = seen
        values = [CHANNEL_ALL] + seen
        current = self._channel_var.get()
        try:
            self._channel_menu.configure(values=values)
        except Exception:
            pass
        # Preserve the user's selection if still valid.
        if current not in values:
            self._channel_var.set(CHANNEL_ALL)

    # ------------------------------------------------------------------
    # Action dispatch
    # ------------------------------------------------------------------
    def _on_job_action(self, action: str, job: Dict[str, Any]) -> None:
        try:
            if action == "view_log":
                self._action_view_log(job)
            elif action == "cancel":
                self._action_cancel(job)
            elif action == "retry":
                self._action_retry(job)
            elif action == "promote":
                self._action_promote(job)
            elif action == "open_video":
                self._action_open_video(job)
        except Exception:
            # Never let an action crash the UI thread.
            pass

        # After any action, refresh so the user sees the new state right away.
        self.after(150, self._refresh)

    def _action_view_log(self, job: Dict[str, Any]) -> None:
        jid = _job_id(job)
        # Reuse an existing log window for the same job.
        win = self._log_windows.get(jid)
        if win is not None and bool(win.winfo_exists()):
            try:
                win.lift()
                win.focus_force()
                return
            except Exception:
                pass

        # Resolve the log path.
        log_path = job.get("log_file") or job.get("log_path")
        if not log_path:
            try:
                from auto_channel import job_queue
                if jid:
                    log_path = str(job_queue.log_path(jid))
            except Exception:
                log_path = None
        if not log_path:
            return

        win = ctk.CTkToplevel(self)
        win.title(f"Log · {jid or 'job'}")
        win.geometry("900x600")
        try:
            win.configure(fg_color=T.BG_PRIMARY)
        except Exception:
            pass

        live = LiveLog(win, log_path=str(log_path), follow=True, from_start=True)
        live.pack(fill="both", expand=True, padx=T.PAD_MD, pady=T.PAD_MD)

        def _close():
            try:
                live.destroy()
            except Exception:
                pass
            try:
                win.destroy()
            except Exception:
                pass
            self._log_windows.pop(jid, None)

        win.protocol("WM_DELETE_WINDOW", _close)
        self._log_windows[jid] = win

    def _action_cancel(self, job: Dict[str, Any]) -> None:
        status = _job_status(job)
        if status in ("pending", "queued"):
            self._cancel_pending(job)
        elif status == "running":
            self._cancel_running(job)
        # No-op for terminal states.

    def _cancel_pending(self, job: Dict[str, Any]) -> None:
        jid = _job_id(job)
        if not jid:
            return
        try:
            from auto_channel import job_queue
            root = job_queue._jobs_dir()  # internal helper, fine for UI
        except Exception:
            return

        pending_dir = root / "pending"
        failed_dir = root / "failed"
        # Find the file regardless of priority prefix.
        try:
            src = job_queue._find_in(pending_dir, jid)  # type: ignore[attr-defined]
        except Exception:
            src = None
        if not src or not src.exists():
            return

        try:
            data = json.loads(src.read_text(encoding="utf-8"))
        except Exception:
            data = dict(job)

        data.update({
            "state": "failed",
            "error": "cancelled by user",
            "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds") + "Z",
            "ended_at": datetime.now(timezone.utc).isoformat(timespec="seconds") + "Z",
        })

        dst = failed_dir / src.name
        try:
            dst.write_text(
                json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True),
                encoding="utf-8",
            )
            try:
                os.remove(src)
            except OSError:
                pass
        except Exception:
            pass

    def _cancel_running(self, job: Dict[str, Any]) -> None:
        # Prefere run_pid (o run.py do job) -> mata SO o job (arvore run.py+ffmpeg via
        # /T), o worker continua vivo pro proximo job. Sem run_pid (job antigo), cai
        # no worker_pid (mata o worker inteiro) e aí movemos o job na hora.
        run_pid = job.get("run_pid")
        pid = run_pid or job.get("worker_pid")
        try:
            pid_int = int(pid)
        except (TypeError, ValueError):
            return
        _kill_pid(pid_int)  # taskkill /T -> mata a arvore inteira (sem orfaos)
        if run_pid:
            # Matamos so o run.py; o worker (vivo) detecta exit!=0 e marca fail sozinho.
            return
        # Matamos o worker inteiro (sem run_pid): ele nao vai reconciliar -> move o
        # job pra failed/ AGORA (senao fica preso em running/ ate um worker reiniciar).
        try:
            from auto_channel import job_queue
            job_queue.fail(job, error="cancelado pelo usuario (UI)",
                           exit_code=None, duration_s=0.0)
        except Exception:
            pass

    def _action_retry(self, job: Dict[str, Any]) -> None:
        channel = str(job.get("channel") or "")
        script_file = str(job.get("script_file") or "")
        args = list(job.get("args") or [])
        # Aceita modo titulo (script_file vazio + --title em args) — mesma logica
        # do job_queue.enqueue, evita no-op silencioso em retry de jobs title-mode.
        has_title = "--title" in args
        if not channel:
            return
        if not script_file and not has_title:
            return
        try:
            from auto_channel import job_queue
            new_priority = int(job.get("priority", 0) or 0) + 10
            job_queue.enqueue(
                channel=channel,
                script_file=script_file,
                priority=new_priority,
                args=args,
            )
        except Exception:
            pass

    def _action_promote(self, job: Dict[str, Any]) -> None:
        jid = _job_id(job)
        if not jid:
            return
        try:
            from auto_channel import job_queue
            root = job_queue._jobs_dir()
            pending_dir = root / "pending"
            src = job_queue._find_in(pending_dir, jid)  # type: ignore[attr-defined]
            if not src or not src.exists():
                return
            data = json.loads(src.read_text(encoding="utf-8"))
            old_prio = int(data.get("priority", 0) or 0)
            new_prio = old_prio + 10
            data["priority"] = new_prio
            new_name = job_queue._job_filename(data.get("job_id") or jid, new_prio)  # type: ignore[attr-defined]
            dst = pending_dir / new_name
            dst.write_text(
                json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True),
                encoding="utf-8",
            )
            if dst != src:
                try:
                    os.remove(src)
                except OSError:
                    pass
        except Exception:
            pass

    def _action_open_video(self, job: Dict[str, Any]) -> None:
        path = (
            job.get("video_path")
            or job.get("output_video")
            or job.get("output_path")
        )
        if path:
            _open_path_native(str(path))

    # ------------------------------------------------------------------
    # Refresh loop
    # ------------------------------------------------------------------
    def _refresh(self) -> None:
        if self._destroyed:
            return
        try:
            self._all_jobs = self._pull_jobs()
            self._refresh_channels_menu()
            self._refresh_counters(self._pull_counters())
            self._render_list()
        except Exception:
            # Swallow — UI must never die on a refresh tick.
            pass

    def _schedule_next_refresh(self) -> None:
        if self._destroyed:
            return
        try:
            self._refresh_after_id = self.after(REFRESH_MS, self._tick)
        except Exception:
            self._refresh_after_id = None

    def _tick(self) -> None:
        self._refresh()
        self._schedule_next_refresh()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def _on_destroy(self, _event=None) -> None:
        if self._destroyed:
            return
        self._destroyed = True
        if self._refresh_after_id is not None:
            try:
                self.after_cancel(self._refresh_after_id)
            except Exception:
                pass
            self._refresh_after_id = None
        # Close any orphan log windows.
        for win in list(self._log_windows.values()):
            try:
                if win.winfo_exists():
                    win.destroy()
            except Exception:
                pass
        self._log_windows.clear()


# Alias so the app router (which expects ``FilaView``) finds this class too.
FilaView = QueueView


__all__ = ["QueueView", "FilaView"]
