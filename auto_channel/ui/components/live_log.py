"""LiveLog - tail -f style live viewer for a log file.

Design notes (threading):
- A daemon Thread runs a polling loop (every ~1s):
    * on first iter, seeks to end-of-file (so the user starts from "now")
      OR loads everything if explicitly requested (load_file does both).
    * each iter, opens the file in "rb", seeks to last position, reads any
      new bytes, decodes utf-8 (errors="replace"), enqueues into a stdlib
      queue.Queue.
    * the Tk side polls the queue every 200ms via ``self.after(...)``
      (NEVER touches the widget from the worker thread — Tk is not thread-safe).
- The worker is stoppable via a threading.Event; load_file()/destroy()
  cleanly stop the previous worker before swapping.
- File rotation tolerated: if size shrinks below last_pos, reset to 0.
- Pause button = toggle "auto-scroll to end" + "drain queue into textbox".
  We still drain into a small buffer when paused, then flush on resume — so
  no lines are lost.
"""
from __future__ import annotations

import queue
import threading
import time
from pathlib import Path
from typing import Optional, Union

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


_POLL_TK_MS = 200            # how often the Tk loop drains the queue
_TAIL_INTERVAL_S = 1.0        # how often the worker thread checks the file
_MAX_LINES_BUFFER = 5000      # cap textbox lines to keep memory sane


class LiveLog(ctk.CTkFrame):
    """A scrollable text widget that tails a log file."""

    def __init__(
        self,
        master,
        log_path: Optional[Union[str, Path]] = None,
        follow: bool = True,
        from_start: bool = False,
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
        self._follow = bool(follow)
        self._from_start = bool(from_start)
        self._log_path: Optional[Path] = Path(log_path) if log_path else None
        self._stop_evt: Optional[threading.Event] = None
        self._worker: Optional[threading.Thread] = None
        self._queue: "queue.Queue[str]" = queue.Queue()
        self._last_pos = 0
        self._pending_lines = 0  # lines added since last cap-check

        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        # Header: file label + pause toggle
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=10, pady=(8, 4))
        header.grid_columnconfigure(0, weight=1)

        self._file_lbl = ctk.CTkLabel(
            header,
            text=self._format_path_label(),
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=COLORS.get("text_muted", "#9A8F80"),
            anchor="w",
        )
        self._file_lbl.grid(row=0, column=0, sticky="ew")

        self._pause_btn = ctk.CTkButton(
            header,
            text="Pausar" if self._follow else "Seguir",
            width=80,
            height=26,
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color=COLORS.get("bg_tertiary", "#2F2922"),
            hover_color=COLORS.get("border", "#3A3329"),
            text_color=COLORS.get("text_primary", "#F5EFE6"),
            command=self._toggle_follow,
        )
        self._pause_btn.grid(row=0, column=1, sticky="e", padx=(8, 0))

        # Textbox
        self._text = ctk.CTkTextbox(
            self,
            fg_color=COLORS.get("bg_primary", "#1A1612"),
            text_color=COLORS.get("text_primary", "#F5EFE6"),
            font=ctk.CTkFont(family="Consolas", size=11),
            wrap="none",
            border_width=0,
        )
        self._text.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        self._text.configure(state="disabled")

        # Start tk-side drain loop (always running)
        self.after(_POLL_TK_MS, self._drain_queue)

        if self._log_path is not None:
            self.load_file(self._log_path, from_start=self._from_start)

    # -- path formatting --------------------------------------------------

    def _format_path_label(self) -> str:
        if self._log_path is None:
            return "(nenhum log carregado)"
        p = self._log_path
        try:
            # shorten very long paths
            s = str(p)
            if len(s) > 80:
                s = "..." + s[-77:]
            return s
        except Exception:
            return str(p)

    # -- public API -------------------------------------------------------

    def load_file(self, path: Union[str, Path], from_start: bool = False):
        """Stop any current follower, then start tailing ``path``."""
        self.stop_follow()
        self._log_path = Path(path)
        self._from_start = bool(from_start)
        self._file_lbl.configure(text=self._format_path_label())

        # clear textbox
        self._text.configure(state="normal")
        self._text.delete("1.0", "end")
        self._text.configure(state="disabled")

        # seed last_pos: 0 if from_start else file size
        try:
            size = self._log_path.stat().st_size
        except OSError:
            size = 0
        self._last_pos = 0 if self._from_start else size

        if self._follow:
            self.start_follow()
        else:
            # one-shot read of existing content if from_start
            if self._from_start:
                self._read_chunk_into_queue()

    def start_follow(self):
        """Start the daemon worker thread that polls the file."""
        if self._worker and self._worker.is_alive():
            return
        if self._log_path is None:
            return
        self._stop_evt = threading.Event()
        self._worker = threading.Thread(
            target=self._tail_loop,
            args=(self._log_path, self._stop_evt),
            daemon=True,
            name=f"LiveLog-tail-{self._log_path.name}",
        )
        self._follow = True
        self._pause_btn.configure(text="Pausar")
        self._worker.start()

    def stop_follow(self):
        """Stop the tail worker (textbox keeps current contents)."""
        if self._stop_evt is not None:
            self._stop_evt.set()
        if self._worker is not None:
            # don't join long — daemon, will exit on its own
            self._worker = None
        self._stop_evt = None

    # -- internal: worker -------------------------------------------------

    def _tail_loop(self, path: Path, stop_evt: threading.Event):
        """Daemon loop: re-open file, seek to last_pos, push new bytes."""
        while not stop_evt.is_set():
            try:
                self._read_chunk_into_queue(path=path)
            except Exception:
                # never crash the worker on transient errors
                pass
            # wait, but stay responsive to stop
            for _ in range(int(_TAIL_INTERVAL_S * 10)):
                if stop_evt.is_set():
                    return
                time.sleep(0.1)

    def _read_chunk_into_queue(self, path: Optional[Path] = None):
        p = path or self._log_path
        if p is None:
            return
        try:
            size = p.stat().st_size
        except OSError:
            return
        # rotation: file shrank → start over
        if size < self._last_pos:
            self._last_pos = 0
        if size == self._last_pos:
            return
        try:
            with open(p, "rb") as f:
                f.seek(self._last_pos)
                data = f.read(size - self._last_pos)
                self._last_pos = f.tell()
        except OSError:
            return
        if not data:
            return
        try:
            text = data.decode("utf-8", errors="replace")
        except Exception:
            text = repr(data)
        # enqueue as one chunk; tk drainer handles newlines
        self._queue.put(text)

    # -- internal: tk-side drain -----------------------------------------

    def _drain_queue(self):
        try:
            chunks = []
            while True:
                try:
                    chunks.append(self._queue.get_nowait())
                except queue.Empty:
                    break
            if chunks:
                self._append_text("".join(chunks))
        finally:
            # always reschedule
            try:
                self.after(_POLL_TK_MS, self._drain_queue)
            except Exception:
                pass

    def _append_text(self, text: str):
        try:
            self._text.configure(state="normal")
            self._text.insert("end", text)
            # cap buffer to keep memory bounded
            self._pending_lines += text.count("\n")
            if self._pending_lines > 500:
                self._pending_lines = 0
                try:
                    line_count = int(self._text.index("end-1c").split(".")[0])
                except Exception:
                    line_count = 0
                if line_count > _MAX_LINES_BUFFER:
                    cut = line_count - _MAX_LINES_BUFFER
                    self._text.delete("1.0", f"{cut}.0")
            if self._follow:
                self._text.see("end")
            self._text.configure(state="disabled")
        except Exception:
            pass

    # -- internal: button -------------------------------------------------

    def _toggle_follow(self):
        if self._follow:
            self._follow = False
            self._pause_btn.configure(text="Seguir")
            # we keep the worker running so we don't miss lines — just don't auto-scroll
            # but if user really wants to stop reading the file, they can call stop_follow()
        else:
            self._follow = True
            self._pause_btn.configure(text="Pausar")
            # if worker died, restart it
            if self._log_path is not None and (
                self._worker is None or not self._worker.is_alive()
            ):
                self.start_follow()
            try:
                self._text.configure(state="normal")
                self._text.see("end")
                self._text.configure(state="disabled")
            except Exception:
                pass

    # -- lifecycle --------------------------------------------------------

    def destroy(self):
        try:
            self.stop_follow()
        except Exception:
            pass
        super().destroy()
