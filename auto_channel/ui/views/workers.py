"""WorkersView — gerencia os 4 workers (w1-w4) do auto_channel.

Mostra status de cada worker (rodando / parado / pausado), o job atual (lido de
``job_queue.list_running()``), e permite start/stop/restart individual ou em
lote.

Cada worker e um subprocess ``python -m auto_channel.worker --id wN`` lancado
via ``subprocess.Popen`` com ``CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP``
(Windows) para que possamos enviar ``CTRL_BREAK_EVENT`` no stop gracioso.

A view tambem detecta workers iniciados **fora da UI** (ex.: pelo tray ou pelo
CLI): se ``list_running`` mostra um job com ``worker_id == "wN"`` e seu PID
ainda esta vivo, marcamos o worker como rodando mesmo sem termos um ``Popen``
nosso. Nesse caso o botao "Stop" usa o PID como fallback.

Pause queue: cria um lock-file ``jobs/.paused``. O worker.py ainda nao le esse
flag (TODO), mas a view ja escreve/remove para que o feature fique pronto pra
ativacao posterior.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import customtkinter as ctk

from .. import theme as T


# ---------------------------------------------------------------------------
# Constantes Windows (subprocess creation flags)
# ---------------------------------------------------------------------------
# CREATE_NO_WINDOW: nao abre janela de console para o worker (UI gerencia)
# CREATE_NEW_PROCESS_GROUP: necessario para mandar CTRL_BREAK_EVENT depois
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200

# SINGLE SOURCE OF TRUTH for worker fan-out (default 1 — the DP is the
# bottleneck; >1 worker floods it. Scale via env AUTO_CHANNEL_WORKERS only
# after adding Google accounts to the DP. See job_queue.safe_worker_count).
try:
    from auto_channel.job_queue import configured_worker_ids as _cfg_worker_ids

    WORKER_IDS: List[str] = _cfg_worker_ids()
except Exception:  # pragma: no cover - defensive fallback
    WORKER_IDS = ["w1"]
REFRESH_INTERVAL_MS = 3000
STOP_GRACEFUL_TIMEOUT_S = 60


# ---------------------------------------------------------------------------
# Helpers de processo (PID alive)
# ---------------------------------------------------------------------------

def _pid_alive(pid: Optional[int]) -> bool:
    """Reusa o probe do job_queue (psutil opcional + fallback win32/posix)."""
    if not pid:
        return False
    try:
        from auto_channel import job_queue as _jq
        return bool(_jq._pid_alive(int(pid)))  # type: ignore[attr-defined]
    except Exception:
        pass
    # Fallback minimo
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not h:
                return False
            try:
                code = wintypes.DWORD()
                ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
                return bool(ok) and code.value == 259
            finally:
                k32.CloseHandle(h)
        os.kill(int(pid), 0)
        return True
    except Exception:
        return False


def _jobs_dir() -> Path:
    """Raiz do file-based job queue."""
    return Path(__file__).resolve().parent.parent.parent / "jobs"


def _pause_flag_path() -> Path:
    return _jobs_dir() / ".paused"


# ---------------------------------------------------------------------------
# WorkerCard — 1 linha por worker
# ---------------------------------------------------------------------------

class _WorkerCard(ctk.CTkFrame):
    """Cartao horizontal de um worker individual (wN)."""

    def __init__(
        self,
        master,
        worker_id: str,
        on_start: Callable[[str], None],
        on_stop: Callable[[str], None],
        on_restart: Callable[[str], None],
        on_view_log: Callable[[str], None],
        **kwargs,
    ):
        super().__init__(
            master,
            fg_color=T.BG_SECONDARY,
            border_color=T.BORDER,
            border_width=1,
            corner_radius=T.RADIUS_MD,
            **kwargs,
        )
        self.worker_id = worker_id
        self._on_start = on_start
        self._on_stop = on_stop
        self._on_restart = on_restart
        self._on_view_log = on_view_log

        # Estado renderizado (para evitar reconfigurar quando nao mudou)
        self._rendered_state: Optional[str] = None
        self._rendered_meta: str = ""

        self.grid_columnconfigure(2, weight=1)

        # Coluna 0: indicador (bolinha)
        self._dot = ctk.CTkLabel(
            self,
            text="○",
            font=ctk.CTkFont(size=22, weight="bold"),
            text_color=T.TEXT_DIM,
            width=32,
        )
        self._dot.grid(row=0, column=0, rowspan=2, padx=(T.PAD_MD, T.PAD_SM),
                       pady=T.PAD_MD)

        # Coluna 1: nome (wN)
        self._name = ctk.CTkLabel(
            self,
            text=worker_id,
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color=T.TEXT_PRIMARY,
            width=44,
            anchor="w",
        )
        self._name.grid(row=0, column=1, rowspan=2, padx=(0, T.PAD_SM),
                        pady=T.PAD_MD, sticky="w")

        # Coluna 2: status text (linha 1) + meta (linha 2)
        self._status_lbl = ctk.CTkLabel(
            self,
            text="parado",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=T.TEXT_MUTED,
            anchor="w",
        )
        self._status_lbl.grid(row=0, column=2, sticky="ew",
                              padx=(0, T.PAD_SM), pady=(T.PAD_MD, 0))

        self._meta_lbl = ctk.CTkLabel(
            self,
            text=" ",
            font=ctk.CTkFont(size=11),
            text_color=T.TEXT_MUTED,
            anchor="w",
        )
        self._meta_lbl.grid(row=1, column=2, sticky="ew",
                            padx=(0, T.PAD_SM), pady=(0, T.PAD_MD))

        # Coluna 3: botoes
        self._btns_frame = ctk.CTkFrame(self, fg_color="transparent")
        self._btns_frame.grid(row=0, column=3, rowspan=2,
                              padx=(0, T.PAD_MD), pady=T.PAD_SM)

        self._btn_start = self._make_btn("▶ Start", T.ACCENT_GREEN,
                                         lambda: self._on_start(self.worker_id))
        self._btn_stop = self._make_btn("⏹ Stop", T.ACCENT_RED,
                                        lambda: self._on_stop(self.worker_id))
        self._btn_restart = self._make_btn("↻ Restart", T.ACCENT_AMBER,
                                           lambda: self._on_restart(self.worker_id))
        self._btn_log = self._make_btn("Ver log", T.BG_TERTIARY,
                                       lambda: self._on_view_log(self.worker_id))

        # Render inicial: parado
        self.set_state("stopped", meta="")

    def _make_btn(self, label: str, color: str, cmd: Callable[[], None]) -> ctk.CTkButton:
        b = ctk.CTkButton(
            self._btns_frame,
            text=label,
            width=96,
            height=30,
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color=color,
            hover_color=T.BG_TERTIARY,
            text_color=T.TEXT_PRIMARY,
            corner_radius=T.RADIUS_SM,
            command=cmd,
        )
        return b

    def set_state(self, state: str, meta: str = "", pid: Optional[int] = None,
                  external: bool = False) -> None:
        """Atualiza visual segundo o estado: running / stopped / paused / starting / stopping."""
        # Limpa botoes
        for w in self._btns_frame.winfo_children():
            try:
                w.pack_forget()
            except Exception:
                pass

        if state == "running":
            self._dot.configure(text="●", text_color=T.ACCENT_GREEN)
            label = "rodando"
            if external:
                label += " (externo)"
            self._status_lbl.configure(text=label, text_color=T.ACCENT_GREEN)
            self._btn_stop.pack(side="left", padx=3)
            self._btn_restart.pack(side="left", padx=3)
            self._btn_log.pack(side="left", padx=3)
        elif state == "paused":
            self._dot.configure(text="●", text_color=T.ACCENT_YELLOW)
            self._status_lbl.configure(text="pausado", text_color=T.ACCENT_YELLOW)
            self._btn_start.pack(side="left", padx=3)
            self._btn_stop.pack(side="left", padx=3)
            self._btn_log.pack(side="left", padx=3)
        elif state == "starting":
            self._dot.configure(text="◐", text_color=T.ACCENT_AMBER)
            self._status_lbl.configure(text="iniciando…", text_color=T.ACCENT_AMBER)
            self._btn_log.pack(side="left", padx=3)
        elif state == "stopping":
            self._dot.configure(text="◑", text_color=T.ACCENT_AMBER)
            self._status_lbl.configure(text="parando…", text_color=T.ACCENT_AMBER)
        else:  # stopped
            self._dot.configure(text="○", text_color=T.TEXT_DIM)
            self._status_lbl.configure(text="parado", text_color=T.TEXT_MUTED)
            self._btn_start.pack(side="left", padx=3)

        # Meta line (PID + job atual)
        bits: List[str] = []
        if pid:
            bits.append(f"PID {pid}")
        if meta:
            bits.append(meta)
        self._meta_lbl.configure(text=("  ·  ".join(bits) if bits else " "))

        self._rendered_state = state
        self._rendered_meta = meta


# ---------------------------------------------------------------------------
# WorkersView principal
# ---------------------------------------------------------------------------

class WorkersView(ctk.CTkFrame):
    """Tela de gerenciamento dos 4 workers."""

    def __init__(self, master, app: Optional[Any] = None, **kwargs):
        super().__init__(master, fg_color=T.BG_PRIMARY, corner_radius=0, **kwargs)
        self.app = app

        # Subprocess por worker_id. None = nao iniciado por nos
        # (pode estar rodando externamente — ver _refresh).
        self.worker_procs: Dict[str, Optional[subprocess.Popen]] = {
            wid: None for wid in WORKER_IDS
        }
        # Estado declarado pela UI (override do que list_running diz)
        self._declared_state: Dict[str, str] = {wid: "stopped" for wid in WORKER_IDS}

        self._refresh_after_id: Optional[str] = None
        self._destroyed = False

        self.grid_rowconfigure(2, weight=1)
        self.grid_columnconfigure(0, weight=1)

        self._build_header()
        self._build_batch_actions()
        self._build_cards()

        # Primeira renderizacao + auto-refresh
        self._refresh()

    # ------------------------------------------------------------------
    # Build UI
    # ------------------------------------------------------------------
    def _build_header(self) -> None:
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew",
                    padx=T.PAD_XL, pady=(T.PAD_XL, T.PAD_MD))
        header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header,
            text="Workers",
            font=T.FONT_TITLE,
            text_color=T.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        self._count_lbl = ctk.CTkLabel(
            header,
            text=f"0 / {len(WORKER_IDS)} ativos",
            font=T.FONT_BODY,
            text_color=T.TEXT_MUTED,
            anchor="e",
        )
        self._count_lbl.grid(row=0, column=1, sticky="e")

    def _build_batch_actions(self) -> None:
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.grid(row=1, column=0, sticky="ew",
                 padx=T.PAD_XL, pady=(0, T.PAD_LG))

        _start_label = "▶ Iniciar worker" if len(WORKER_IDS) == 1 else f"▶ Iniciar {len(WORKER_IDS)}"
        self._btn_start_all = ctk.CTkButton(
            row,
            text=_start_label,
            width=140,
            height=34,
            font=T.FONT_BODY_BOLD,
            fg_color=T.ACCENT_GREEN,
            hover_color=T.BG_TERTIARY,
            text_color=T.TEXT_PRIMARY,
            corner_radius=T.RADIUS_SM,
            command=self._start_all,
        )
        self._btn_start_all.pack(side="left", padx=(0, T.PAD_SM))

        self._btn_pause = ctk.CTkButton(
            row,
            text="⏸ Pause queue",
            width=140,
            height=34,
            font=T.FONT_BODY_BOLD,
            fg_color=T.ACCENT_YELLOW,
            hover_color=T.BG_TERTIARY,
            text_color=T.BG_PRIMARY,
            corner_radius=T.RADIUS_SM,
            command=self._toggle_pause,
        )
        self._btn_pause.pack(side="left", padx=T.PAD_SM)

        self._btn_stop_all = ctk.CTkButton(
            row,
            text="⏹ Stop all",
            width=140,
            height=34,
            font=T.FONT_BODY_BOLD,
            fg_color=T.ACCENT_RED,
            hover_color=T.BG_TERTIARY,
            text_color=T.TEXT_PRIMARY,
            corner_radius=T.RADIUS_SM,
            command=self._stop_all,
        )
        self._btn_stop_all.pack(side="left", padx=T.PAD_SM)

        # Indicador da fila (paused?)
        self._queue_state_lbl = ctk.CTkLabel(
            row,
            text="",
            font=T.FONT_SMALL,
            text_color=T.ACCENT_YELLOW,
            anchor="e",
        )
        self._queue_state_lbl.pack(side="right", padx=T.PAD_SM)

    def _build_cards(self) -> None:
        cards_wrap = ctk.CTkFrame(self, fg_color="transparent")
        cards_wrap.grid(row=2, column=0, sticky="nsew",
                        padx=T.PAD_XL, pady=(0, T.PAD_XL))
        cards_wrap.grid_columnconfigure(0, weight=1)

        self.cards: Dict[str, _WorkerCard] = {}
        for i, wid in enumerate(WORKER_IDS):
            card = _WorkerCard(
                cards_wrap,
                worker_id=wid,
                on_start=self._start_worker,
                on_stop=self._stop_worker,
                on_restart=self._restart_worker,
                on_view_log=self._view_log,
            )
            card.grid(row=i, column=0, sticky="ew", pady=(0, T.PAD_SM))
            self.cards[wid] = card

    # ------------------------------------------------------------------
    # Subprocess lifecycle
    # ------------------------------------------------------------------
    def _spawn_worker(self, worker_id: str) -> Optional[subprocess.Popen]:
        """Lanca worker como subprocess. Retorna Popen ou None se falhar."""
        creationflags = 0
        if os.name == "nt":
            creationflags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP

        cmd = [sys.executable, "-u", "-m", "auto_channel.worker", "--id", worker_id]
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(Path(__file__).resolve().parent.parent.parent.parent),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                creationflags=creationflags,
                close_fds=True,
            )
            return proc
        except FileNotFoundError as e:
            self._toast_error(worker_id, f"executavel nao encontrado: {e}")
            return None
        except PermissionError as e:
            self._toast_error(worker_id, f"permissao negada: {e}")
            return None
        except OSError as e:
            # WinError 32 (lock) ou similar
            self._toast_error(worker_id, f"falha ao iniciar: {e}")
            return None
        except Exception as e:
            self._toast_error(worker_id, f"erro inesperado: {e}")
            return None

    def _start_worker(self, worker_id: str) -> None:
        """Inicia 1 worker se ainda nao houver instancia ativa."""
        proc = self.worker_procs.get(worker_id)
        if proc is not None and proc.poll() is None:
            return  # ja temos um nosso rodando

        # Verifica se ha um externo (PID em list_running)
        externals = self._scan_external_workers()
        ext_pid = externals.get(worker_id)
        if ext_pid and _pid_alive(ext_pid):
            # Ja roda externo — nao spawna outra instancia
            self._declared_state[worker_id] = "running"
            self._refresh()
            return

        # Spawn
        self.cards[worker_id].set_state("starting")
        new_proc = self._spawn_worker(worker_id)
        if new_proc is None:
            self._declared_state[worker_id] = "stopped"
        else:
            self.worker_procs[worker_id] = new_proc
            self._declared_state[worker_id] = "running"
        self._refresh()

    def _stop_worker(self, worker_id: str) -> None:
        """Para 1 worker: CTRL_BREAK_EVENT (Win) ou SIGTERM, espera 60s, fallback kill."""
        proc = self.worker_procs.get(worker_id)
        self.cards[worker_id].set_state("stopping")

        pid_target: Optional[int] = None
        if proc is not None and proc.poll() is None:
            pid_target = proc.pid

        # Se nao temos Popen mas ha PID externo no list_running, usamos ele
        if pid_target is None:
            externals = self._scan_external_workers()
            pid_target = externals.get(worker_id)

        # Dispara o stop em thread (nao bloqueia UI durante o wait de 60s)
        t = threading.Thread(
            target=self._do_stop_blocking,
            args=(worker_id, proc, pid_target),
            daemon=True,
            name=f"stop-{worker_id}",
        )
        t.start()

    def _do_stop_blocking(
        self,
        worker_id: str,
        proc: Optional[subprocess.Popen],
        pid_target: Optional[int],
    ) -> None:
        """Roda em thread: signal -> wait -> kill se necessario."""
        try:
            if proc is not None and proc.poll() is None:
                # Caminho normal: subprocess nosso
                self._send_break(proc)
                try:
                    proc.wait(timeout=STOP_GRACEFUL_TIMEOUT_S)
                except subprocess.TimeoutExpired:
                    # Nao saiu gracioso -> mata a ARVORE (worker + run.py + ffmpeg),
                    # senao os netos viram orfaos comendo RAM (incidente).
                    self._kill_external_pid(proc.pid)
                    try:
                        proc.wait(timeout=5)
                    except Exception:
                        pass
            elif pid_target:
                # Worker externo: so temos o PID
                self._signal_external_pid(pid_target)
                # Espera ate 60s pelo PID sumir
                deadline = time.time() + STOP_GRACEFUL_TIMEOUT_S
                while time.time() < deadline:
                    if not _pid_alive(pid_target):
                        break
                    time.sleep(1.0)
                # Fallback: terminate via API do SO
                if _pid_alive(pid_target):
                    self._kill_external_pid(pid_target)
        finally:
            if self._destroyed:
                return
            # Limpa estado e re-renderiza na thread Tk
            self.worker_procs[worker_id] = None
            self._declared_state[worker_id] = "stopped"
            try:
                self.after(0, self._refresh)
            except Exception:
                pass

    def _send_break(self, proc: subprocess.Popen) -> None:
        """CTRL_BREAK_EVENT em Windows, SIGTERM no resto."""
        try:
            if os.name == "nt":
                # Requer CREATE_NEW_PROCESS_GROUP no spawn — caso contrario o
                # break vai para a UI tambem e mata a aplicacao.
                proc.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                proc.send_signal(signal.SIGTERM)
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass

    def _signal_external_pid(self, pid: int) -> None:
        """Envia signal a um PID que nao e nosso filho (best-effort)."""
        try:
            if os.name == "nt":
                # Sem grupo proprio nao podemos mandar CTRL_BREAK. Vamos de
                # TerminateProcess via ctypes (equivalente a SIGKILL).
                # Mas primeiro tentamos GenerateConsoleCtrlEvent caso ele
                # compartilhe um console attachavel (raro). Em ultimo caso,
                # _kill_external_pid faz o servico.
                import ctypes
                kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
                # 0 = CTRL_C_EVENT; pid 0 = todos do mesmo console. Nao funciona
                # pra processos sem console anexado, mas e barato tentar.
                try:
                    kernel32.GenerateConsoleCtrlEvent(1, int(pid))  # CTRL_BREAK_EVENT
                except Exception:
                    pass
            else:
                os.kill(int(pid), signal.SIGTERM)
        except Exception:
            pass

    def _kill_external_pid(self, pid: int) -> None:
        """Mata um PID E TODA a sua arvore de filhos (fallback duro).

        Usa job_queue.kill_proc_tree (taskkill /T no Windows) — matar so o PID do
        worker deixava o run.py + ffmpeg netos vivos e orfaos (incidente de RAM).
        Fallback pro TerminateProcess do PID unico se o tree-kill nao existir."""
        try:
            from auto_channel.job_queue import kill_proc_tree
            kill_proc_tree(int(pid))
            return
        except Exception:
            pass
        try:
            if os.name == "nt":
                import ctypes
                PROCESS_TERMINATE = 0x0001
                kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
                h = kernel32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
                if h:
                    try:
                        kernel32.TerminateProcess(h, 1)
                    finally:
                        kernel32.CloseHandle(h)
            else:
                os.kill(int(pid), signal.SIGKILL)
        except Exception:
            pass

    def _restart_worker(self, worker_id: str) -> None:
        """Stop -> wait -> start em thread (nao bloqueia UI)."""
        def _do():
            self._stop_worker(worker_id)
            # Pequeno espaco para o stop limpar
            time.sleep(2.0)
            if not self._destroyed:
                try:
                    self.after(0, lambda: self._start_worker(worker_id))
                except Exception:
                    pass
        threading.Thread(target=_do, daemon=True, name=f"restart-{worker_id}").start()

    # ------------------------------------------------------------------
    # Acoes em lote
    # ------------------------------------------------------------------
    def _start_all(self) -> None:
        for wid in WORKER_IDS:
            self._start_worker(wid)

    def _stop_all(self) -> None:
        for wid in WORKER_IDS:
            self._stop_worker(wid)

    def _toggle_pause(self) -> None:
        flag = _pause_flag_path()
        try:
            flag.parent.mkdir(parents=True, exist_ok=True)
            if flag.exists():
                try:
                    flag.unlink()
                except OSError:
                    pass
            else:
                flag.write_text("paused\n", encoding="utf-8")
        except Exception:
            pass
        self._refresh()

    # ------------------------------------------------------------------
    # Refresh / scan
    # ------------------------------------------------------------------
    def _scan_external_workers(self) -> Dict[str, int]:
        """Le list_running e devolve {worker_id: pid} para PIDs vivos.

        Inclui jobs cujo subprocess Popen nosso ja morreu (worker_id casa
        com wN mas pid e diferente do nosso) — sinal de worker rodando fora
        da UI (CLI, tray, restart manual).
        """
        out: Dict[str, int] = {}
        try:
            from auto_channel import job_queue
            running = job_queue.list_running() or []
        except Exception:
            running = []

        for job in running:
            wid = str(job.get("worker_id") or "").strip()
            if wid not in WORKER_IDS:
                continue
            pid = job.get("worker_pid")
            try:
                pid_int = int(pid) if pid else 0
            except (TypeError, ValueError):
                pid_int = 0
            if pid_int and _pid_alive(pid_int):
                out[wid] = pid_int
        return out

    def _current_running_jobs(self) -> Dict[str, Dict[str, Any]]:
        """{worker_id: job_dict} para os jobs em ``running/``."""
        out: Dict[str, Dict[str, Any]] = {}
        try:
            from auto_channel import job_queue
            for job in (job_queue.list_running() or []):
                wid = str(job.get("worker_id") or "").strip()
                if wid in WORKER_IDS:
                    out[wid] = job
        except Exception:
            pass
        return out

    def _refresh(self) -> None:
        if self._destroyed:
            return

        externals = self._scan_external_workers()
        running_jobs = self._current_running_jobs()
        paused = _pause_flag_path().exists()

        active = 0
        for wid in WORKER_IDS:
            proc = self.worker_procs.get(wid)
            our_alive = proc is not None and proc.poll() is None
            ext_pid = externals.get(wid)

            if our_alive:
                state = "running"
                pid = proc.pid  # type: ignore[union-attr]
                external = False
            elif ext_pid:
                # Detectou worker rodando fora da UI
                state = "running"
                pid = ext_pid
                external = True
                # Limpa nosso Popen morto se houver
                if proc is not None:
                    self.worker_procs[wid] = None
            else:
                # Nada rodando — respeita estado declarado (starting/stopping)
                declared = self._declared_state.get(wid, "stopped")
                if declared in ("starting", "stopping"):
                    state = declared
                else:
                    state = "stopped"
                pid = None
                external = False

            if state == "running" and paused:
                # Pausa e visual; o worker em si ainda esta processando o job
                # atual (so nao vai claim_next quando terminar — TODO no worker)
                visual_state = "paused"
            else:
                visual_state = state

            meta = ""
            if visual_state == "running":
                job = running_jobs.get(wid)
                if job:
                    channel = job.get("channel") or "?"
                    title = job.get("title") or job.get("job_id") or ""
                    if title:
                        meta = f"{channel} · {title}"
                    else:
                        meta = f"{channel}"
                else:
                    meta = "idle (sem job ativo)"
                active += 1

            self.cards[wid].set_state(visual_state, meta=meta, pid=pid,
                                      external=external)

        self._count_lbl.configure(text=f"{active} / {len(WORKER_IDS)} ativos")
        self._queue_state_lbl.configure(
            text=("fila pausada" if paused else "")
        )
        self._btn_pause.configure(
            text=("▶ Resume queue" if paused else "⏸ Pause queue")
        )

        # Reagenda
        try:
            self._refresh_after_id = self.after(REFRESH_INTERVAL_MS, self._refresh)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Ver log
    # ------------------------------------------------------------------
    def _view_log(self, worker_id: str) -> None:
        """Abre o log do job atual do worker (se houver) no editor padrao."""
        running_jobs = self._current_running_jobs()
        job = running_jobs.get(worker_id)
        log_file: Optional[str] = None
        if job:
            log_file = job.get("log_file")
            if not log_file:
                jid = job.get("job_id")
                if jid:
                    try:
                        from auto_channel import job_queue
                        log_file = str(job_queue.log_path(jid))
                    except Exception:
                        log_file = None
        if not log_file or not Path(log_file).exists():
            self._toast_error(worker_id, "log nao disponivel (worker idle?)")
            return
        try:
            if os.name == "nt":
                os.startfile(log_file)  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", log_file])
        except Exception as e:
            self._toast_error(worker_id, f"falha ao abrir log: {e}")

    # ------------------------------------------------------------------
    # Misc
    # ------------------------------------------------------------------
    def _toast_error(self, worker_id: str, message: str) -> None:
        """Mostra erro inline no card (truncado)."""
        msg = message[:80] + ("…" if len(message) > 80 else "")
        try:
            card = self.cards.get(worker_id)
            if card is not None:
                card._meta_lbl.configure(text=f"erro: {msg}",
                                         text_color=T.ACCENT_RED)
        except Exception:
            pass

    def destroy(self) -> None:  # type: ignore[override]
        self._destroyed = True
        if self._refresh_after_id is not None:
            try:
                self.after_cancel(self._refresh_after_id)
            except Exception:
                pass
        super().destroy()


__all__ = ["WorkersView"]
