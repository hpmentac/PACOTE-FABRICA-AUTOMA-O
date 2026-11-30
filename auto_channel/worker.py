"""Daemon worker para a file-based job queue do auto_channel.

Usage:
    python -m auto_channel.worker --id w1 [--jobs-dir <path>] [--poll-interval 10]

Loop:
    while True:
        cleanup_stale() a cada N iteracoes
        job = job_queue.claim_next(worker_id)
        if not job: sleep(poll); continue
        run_job(job) -> subprocess `python -u -m auto_channel.run ...`
        complete() ou fail() conforme exit code

SIGINT/SIGTERM: termina o filho gracioso, marca fail("interrupted"), sai 0.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from . import job_queue
from .env_loader import ensure_env_loaded
from .progress_writer import clear_progress, sweep_orphan_progress, write_progress
from .syntax_delivery import deliver_output, syntax_meta_path_for_script


def _tee_pump(pipe, log_fh) -> None:
    """Lê o stdout do run.py e escreve em DOIS lugares: o arquivo de log (pro
    diagnóstico de erro / 'ultimas 50 linhas') e o stdout do worker — que a bridge
    herda, então o progresso aparece AO VIVO no log da tela Automação do Syntax."""
    try:
        for line in iter(pipe.readline, b""):
            try:
                log_fh.write(line)
                log_fh.flush()
            except Exception:
                pass
            try:
                sys.stdout.buffer.write(line)
                sys.stdout.flush()
            except Exception:
                pass
    except Exception:
        pass
    finally:
        try:
            pipe.close()
        except Exception:
            pass

ensure_env_loaded(verbose=True)


# Quantos loops idle antes de chamar cleanup_stale() de novo.
_CLEANUP_EVERY_N_ITERATIONS = 10

# Janela de log lida pra extrair erro num fail.
_ERROR_TAIL_LINES = 50

# Token de handshake worker<->run.py (run.py imprime na ultima linha em sucesso).
_FINAL_VIDEO_PREFIX = "FINAL_VIDEO="

# De quantos em quantos polls ociosos repetir o log de "idle" (heartbeat).
# Antes o worker logava "[w1] idle (0 pending)" a CADA poll (10s), inundando a
# tela Automação do Syntax com dezenas de linhas inúteis por minuto. Agora loga
# só na TRANSIÇÃO pra ocioso + um heartbeat esparso (30 polls x 10s = ~5 min),
# que é o bastante pra saber que o worker está vivo.
_IDLE_LOG_EVERY = 30


def _set_keep_awake(active: bool) -> None:
    """Windows: impede a maquina de DORMIR enquanto ha job rodando.

    SetThreadExecutionState(ES_CONTINUOUS|ES_SYSTEM_REQUIRED) e por-THREAD —
    o worker roda o job na main thread, entao ligar/desligar aqui cobre o job
    inteiro. Foi a causa raiz dos 7 failed de 15/jun (madrugada: Windows
    dormiu/deslogou no meio do run — exit 0xC000026B / 0x40010004). O display
    PODE apagar (nao pedimos ES_DISPLAY_REQUIRED). No-op fora do Windows.
    Nao cobre LOGOFF manual — isso e o sweep_environment_failures."""
    if os.name != "nt":
        return
    try:
        import ctypes

        ES_CONTINUOUS = 0x80000000
        ES_SYSTEM_REQUIRED = 0x00000001
        flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if active else 0)
        ctypes.windll.kernel32.SetThreadExecutionState(flags)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - best-effort, nunca derruba o worker
        pass


def _repo_root() -> Path:
    # auto_channel/<this>.py  -->  pai de auto_channel/
    return Path(__file__).resolve().parent.parent


def _progress_root() -> Path:
    """Base do contrato `runs/_progress/` que o Syntax le.

    DELIBERADAMENTE diferente de `_repo_root()`: o Syntax varre
    `<entry.folder>/runs/_progress`, e a entry cadastrada aponta pra
    `auto_channel/` (mesma base do `--output-root` do run.py e do
    `_report_progress` do flow_runner). Escrever a partir do pai criava DOIS
    arquivos pro mesmo card: o do worker num lugar que a UI nao le, e o do
    flow_runner no lugar certo — logo o `clear_progress` do `finally` apagava o
    arquivo errado e a barra ficava travada na tela ate o filtro de 6h.
    """
    return Path(__file__).resolve().parent


def _utc_now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _tail_lines(log_path: Path, n: int = _ERROR_TAIL_LINES) -> str:
    """Le ate `n` ultimas linhas do log (best-effort, sem explodir em arquivo grande)."""
    if not log_path.is_file():
        return ""
    try:
        with log_path.open("rb") as fh:
            # Estrategia simples: deque das linhas. Logs de run tem ~MBs no maximo.
            tail: deque[bytes] = deque(maxlen=n)
            for line in fh:
                tail.append(line)
        return b"".join(tail).decode("utf-8", errors="replace").rstrip()
    except Exception as exc:  # noqa: BLE001 - best-effort
        return f"<falha lendo log {log_path}: {exc}>"


def _extract_final_video(log_path: Path) -> Optional[str]:
    """Le o log de tras pra frente procurando `FINAL_VIDEO=<path>`."""
    if not log_path.is_file():
        return None
    try:
        with log_path.open("rb") as fh:
            tail: deque[bytes] = deque(maxlen=200)
            for line in fh:
                tail.append(line)
        for raw in reversed(tail):
            line = raw.decode("utf-8", errors="replace").strip()
            if line.startswith(_FINAL_VIDEO_PREFIX):
                return line[len(_FINAL_VIDEO_PREFIX):].strip()
    except Exception:  # noqa: BLE001
        return None
    return None


def _deve_injetar_script_file(script_file: str, extra_args: list) -> bool:
    """--script-file so entra quando ha script REAL e o run nao e comandado
    por --title nem por --from-spec (mutuamente exclusivos no run.py).

    No resume, ``script_file`` fica no job de proposito -- e o METADADO por
    onde a entrega acha o .syntax_meta.json e o card do Syntax. A guarda de
    nao reinjetar o argumento mora AQUI, nao no apagamento do campo (que foi
    o que fez o job oeuxwp de 2026-08-17 terminar o MP4 sem entregar)."""
    if not script_file or script_file.startswith("<"):
        return False
    return "--title" not in extra_args and "--from-spec" not in extra_args


class Worker:
    def __init__(
        self,
        worker_id: str,
        *,
        jobs_dir: Optional[Path] = None,
        poll_interval: float = 10.0,
    ) -> None:
        self.worker_id = worker_id
        self.jobs_dir = jobs_dir
        self.poll_interval = float(poll_interval)
        self._stopping: bool = False
        self._current_proc: Optional[subprocess.Popen] = None
        self._current_job: Optional[dict] = None
        self._current_started_monotonic: Optional[float] = None
        self._idle_iterations: int = 0

    # ---------- signals ----------

    def _install_signal_handlers(self) -> None:
        signal.signal(signal.SIGINT, self._handle_stop_signal)
        # SIGTERM nem sempre existe no Windows do mesmo jeito, mas o set funciona.
        try:
            signal.signal(signal.SIGTERM, self._handle_stop_signal)
        except (AttributeError, ValueError):
            pass
        # SIGBREAK no Windows (CTRL_BREAK_EVENT).
        if hasattr(signal, "SIGBREAK"):
            try:
                signal.signal(signal.SIGBREAK, self._handle_stop_signal)
            except (AttributeError, ValueError):
                pass

    def _handle_stop_signal(self, signum, frame) -> None:  # noqa: ARG002
        if self._stopping:
            # Segundo Ctrl-C: deixa o default agir (mata de vez).
            return
        self._stopping = True
        self._log(f"[{self.worker_id}] sinal {signum} recebido, parando gracioso...")
        proc = self._current_proc
        if proc is not None and proc.poll() is None:
            self._terminate_child(proc)

    def _terminate_child(self, proc: subprocess.Popen) -> None:
        """Termina o subprocess gracioso. Windows: CTRL_BREAK_EVENT. Fallback: terminate()."""
        try:
            if os.name == "nt" and hasattr(signal, "CTRL_BREAK_EVENT"):
                # Funciona pq spawnamos com CREATE_NEW_PROCESS_GROUP.
                proc.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                proc.terminate()
        except Exception as exc:  # noqa: BLE001
            self._log(f"[{self.worker_id}] erro terminate child: {exc}")
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass

    # ---------- log helper ----------

    def _log(self, msg: str) -> None:
        # stdout-flush direto (worker tem que dar feedback imediato).
        # A bridge pode sobreviver ao terminal que a iniciou. Nesse caso o stdout
        # herdado fica fechado/invalido; telemetria best-effort nunca pode matar o
        # worker entre a entrega do MP4 e a transicao running -> done.
        try:
            print(msg, flush=True)
        except (OSError, ValueError):
            pass

    # ---------- main loop ----------

    def run(self) -> int:
        self._install_signal_handlers()
        self._log(
            f"[{self.worker_id}] worker iniciado | poll={self.poll_interval}s "
            f"| jobs_dir={self.jobs_dir or '<default>'}"
        )

        # Recupera orfaos de crash anterior 1x antes do loop.
        try:
            recovered = job_queue.cleanup_stale(jobs_dir=self.jobs_dir)
            if recovered:
                self._log(f"[{self.worker_id}] cleanup_stale inicial: {recovered} jobs recuperados")
        except Exception as exc:  # noqa: BLE001
            self._log(f"[{self.worker_id}] cleanup_stale falhou: {exc}")

        # Auto-resume no boot: jobs mortos por AMBIENTE (logoff/sleep/shutdown)
        # voltam pra fila como --from-spec (idempotente, sem re-gastar TTS).
        try:
            resumed = job_queue.sweep_environment_failures(jobs_dir=self.jobs_dir)
            if resumed:
                self._log(
                    f"[{self.worker_id}] auto-resume inicial: {resumed} job(s) de falha "
                    f"de ambiente re-enfileirado(s)"
                )
        except Exception as exc:  # noqa: BLE001
            self._log(f"[{self.worker_id}] sweep_environment_failures falhou: {exc}")

        try:
            resumed_t = job_queue.sweep_transient_failures(jobs_dir=self.jobs_dir)
            if resumed_t:
                self._log(
                    f"[{self.worker_id}] auto-resume inicial: {resumed_t} job(s) de falha "
                    f"transitoria (DP/midia) re-enfileirado(s)"
                )
        except Exception as exc:  # noqa: BLE001
            self._log(f"[{self.worker_id}] sweep_transient_failures falhou: {exc}")

        self._sweep_progress()

        _was_paused = False
        while not self._stopping:
            # PAUSA: se a fila esta pausada (flag jobs/.paused criado pela UI), NAO
            # da claim de novos jobs — so dorme. Antes a UI escrevia o flag mas o
            # worker nunca o lia, entao 'Pause queue' nao pausava nada (falsa
            # sensacao de controle no exato botao que devia conter um flood).
            if job_queue.is_paused(self.jobs_dir):
                if not _was_paused:
                    self._log(f"[{self.worker_id}] fila PAUSADA (jobs/.paused) — aguardando despausar")
                    _was_paused = True
                self._cooperative_sleep(self.poll_interval)
                continue
            if _was_paused:
                self._log(f"[{self.worker_id}] fila despausada — retomando")
                _was_paused = False

            # Periodico: a cada N iteracoes idle, varre orfaos + falhas de ambiente.
            if self._idle_iterations and self._idle_iterations % _CLEANUP_EVERY_N_ITERATIONS == 0:
                try:
                    recovered = job_queue.cleanup_stale(jobs_dir=self.jobs_dir)
                    if recovered:
                        self._log(
                            f"[{self.worker_id}] cleanup_stale periodico: "
                            f"{recovered} jobs recuperados"
                        )
                except Exception as exc:  # noqa: BLE001
                    self._log(f"[{self.worker_id}] cleanup_stale falhou: {exc}")
                try:
                    resumed = job_queue.sweep_environment_failures(jobs_dir=self.jobs_dir)
                    if resumed:
                        self._log(
                            f"[{self.worker_id}] auto-resume periodico: {resumed} job(s) "
                            f"re-enfileirado(s)"
                        )
                except Exception as exc:  # noqa: BLE001
                    self._log(f"[{self.worker_id}] sweep periodico falhou: {exc}")
                self._sweep_progress()

            try:
                job = job_queue.claim_next(self.worker_id, jobs_dir=self.jobs_dir)
            except Exception as exc:  # noqa: BLE001
                self._log(f"[{self.worker_id}] claim_next falhou: {exc}")
                job = None

            if job is None:
                if self._stopping:
                    break
                # Log ESPARSO: só na transição pra ocioso (1ª iteração) e depois a
                # cada _IDLE_LOG_EVERY polls. Ler o pending do disco também só aí —
                # antes fazia I/O a cada 10s só pra imprimir "idle (0 pending)".
                if self._idle_iterations % _IDLE_LOG_EVERY == 0:
                    try:
                        pending = len(job_queue.list_pending(jobs_dir=self.jobs_dir))
                    except Exception:  # noqa: BLE001
                        pending = 0
                    self._log(f"[{self.worker_id}] idle ({pending} pending)")
                self._idle_iterations += 1
                # Sleep cooperativo: dorme em pedacos pra responder ao stopping.
                self._cooperative_sleep(self.poll_interval)
                continue

            # Pegou job. Zera o contador de idle.
            self._idle_iterations = 0
            self._run_job(job)

        self._log(f"[{self.worker_id}] worker parou (exit 0)")
        return 0

    def _cooperative_sleep(self, total: float) -> None:
        end = time.monotonic() + total
        while not self._stopping:
            remaining = end - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.5, remaining))

    def _deliver_syntax_output(self, job: dict, video_path: str) -> dict:
        try:
            result = deliver_output(job, video_path)
            if result.get("delivered"):
                self._log(f"[{self.worker_id}] syntax entregue: {result.get('delivered_video')}")
            return result
        except Exception as exc:  # noqa: BLE001 - entrega Syntax nao deve invalidar MP4 pronto
            self._log(f"[{self.worker_id}] syntax entrega falhou: {exc}")
            return {"delivered": False, "reason": "delivery_error", "error": str(exc)}

    def _pipeline_item_id(self, job: dict) -> str:
        """Id do card do Syntax, ou "" pra job standalone (--title), que nao reporta."""
        meta_path = syntax_meta_path_for_script(str(job.get("script_file") or ""))
        if meta_path is None or not meta_path.exists():
            return ""
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ""
        return str(meta.get("pipeline_item_id") or "")

    def _sweep_progress(self) -> None:
        """Varre progresso orfao: arquivo de job que nao esta mais em `running/`.

        O `finally` do `_run_job` cobre saida normal, falha e Ctrl+C, mas nao cobre
        morte do processo (crash, logoff, queda de energia). Sem esta varredura o
        arquivo fica desenhando barra num card que nao esta sendo produzido — e o
        Syntax so ignora o arquivo depois de 6h, ou seja, a tela mente por 6h.

        Roda junto do `cleanup_stale`, que e exatamente quando os orfaos aparecem.
        """
        try:
            live = [
                str(j.get("job_id") or "")
                for j in job_queue.list_running(jobs_dir=self.jobs_dir)
            ]
            removed = sweep_orphan_progress(_progress_root(), live)
            if removed:
                self._log(
                    f"[{self.worker_id}] progresso orfao limpo: {removed} arquivo(s)"
                )
        except Exception as exc:  # noqa: BLE001 - limpeza de UI nunca derruba o worker
            self._log(f"[{self.worker_id}] sweep_orphan_progress falhou: {exc}")

    # ---------- run a job ----------

    def _run_job(self, job: dict) -> None:
        """Envolve o job com o reporte de progresso que o Syntax le.

        Wrapper fino de proposito: o corpo real tem varios pontos de saida
        (interrompido, sucesso, falha, requeue) e envolver tudo num try/finally
        exigiria reindentar ~200 linhas. Aqui o `finally` cobre todos eles de
        graca — e ele importa: progresso orfao vira barra travada na tela do
        Syntax, que so ignora o arquivo depois de 6h.
        """
        item_id = self._pipeline_item_id(job)
        write_progress(
            _progress_root(),
            item_id,
            job_id=job.get("job_id"),
            stage="script",
            beats_done=0,
            beats_total=0,
        )
        try:
            self._run_job_inner(job)
        finally:
            clear_progress(_progress_root(), item_id)

    def _run_job_inner(self, job: dict) -> None:
        job_id = job.get("job_id", "<unknown>")
        channel = job.get("channel", "")
        script_file = job.get("script_file", "")
        extra_args = list(job.get("args") or [])

        log_path_str = job.get("log_file")
        if log_path_str:
            log_path = Path(log_path_str)
            if not log_path.is_absolute():
                # Resolve relativo ao repo root (job_queue grava relativo).
                log_path = (_repo_root() / log_path).resolve()
        else:
            log_path = job_queue.log_path(job_id, jobs_dir=self.jobs_dir)

        log_path.parent.mkdir(parents=True, exist_ok=True)

        cmd = [
            sys.executable,
            "-u",
            "-m",
            "auto_channel.run",
            "--channel",
            channel,
        ]
        if _deve_injetar_script_file(script_file, extra_args):
            cmd.extend(["--script-file", script_file])
        cmd.extend(extra_args)

        self._log(f"[{self.worker_id}] claimed {job_id} | running...")

        env = {
            **os.environ,
            "AUTO_CHANNEL_WORKER": "1",
            "AUTO_CHANNEL_JOB_ID": job_id,
            # Id do card do Syntax, pro pipeline reportar progresso por beat sem
            # precisar receber o meta na assinatura de cada etapa. Vazio = job
            # standalone (--title), que nao reporta nada.
            "SYNTAX_PIPELINE_ITEM_ID": self._pipeline_item_id(job),
            "PYTHONIOENCODING": "utf-8",
        }

        # Windows: CREATE_NEW_PROCESS_GROUP pra poder mandar CTRL_BREAK_EVENT.
        popen_kwargs: dict = {
            "cwd": str(_repo_root()),
            "env": env,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

        t0 = time.monotonic()
        self._current_started_monotonic = t0
        self._current_job = job

        # Anti-sleep: a maquina NAO dorme enquanto este job roda (Windows).
        _set_keep_awake(True)

        exit_code: Optional[int] = None
        try:
            with log_path.open("wb") as log_fh:
                # stdout=PIPE + tee: a saída do run.py vai pro arquivo de log E pro
                # stdout do worker (que a bridge herda -> Syntax mostra ao vivo).
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    **popen_kwargs,
                )
                self._current_proc = proc
                tee = threading.Thread(target=_tee_pump, args=(proc.stdout, log_fh), daemon=True)
                tee.start()
                # Grava o PID do run.py no job pra UI cancelar SO o job (matar o run.py)
                # sem derrubar o worker inteiro.
                try:
                    job_queue.annotate_running(job, jobs_dir=self.jobs_dir, run_pid=proc.pid)
                except Exception:
                    pass

                # Aguarda. Loop pra detectar self._stopping mid-flight.
                while True:
                    try:
                        exit_code = proc.wait(timeout=1.0)
                        break
                    except subprocess.TimeoutExpired:
                        if self._stopping and proc.poll() is None:
                            self._terminate_child(proc)
                            # Da ate 60s pro filho sair limpo.
                            try:
                                exit_code = proc.wait(timeout=60)
                            except subprocess.TimeoutExpired:
                                # Nao saiu gracioso -> mata a ARVORE (run.py + ffmpeg
                                # netos), nao so o run.py, senao os ffmpeg viram orfaos.
                                job_queue.kill_proc_tree(proc.pid)
                                try:
                                    exit_code = proc.wait(timeout=10)
                                except subprocess.TimeoutExpired:
                                    proc.kill()
                                    exit_code = proc.wait()
                            break
                # Garante que o tee escoou tudo pro log antes de fechar o arquivo
                # (o diagnóstico de erro lê as últimas linhas daqui).
                tee.join(timeout=5)
        except Exception as exc:  # noqa: BLE001
            self._log(f"[{self.worker_id}] erro spawning subprocess: {exc}")
            duration = time.monotonic() - t0
            try:
                job_queue.fail(
                    job,
                    error=f"worker spawn error: {exc}",
                    exit_code=None,
                    duration_s=duration,
                    jobs_dir=self.jobs_dir,
                )
            except Exception as exc2:  # noqa: BLE001
                self._log(f"[{self.worker_id}] fail() tambem falhou: {exc2}")
            self._current_proc = None
            self._current_job = None
            _set_keep_awake(False)
            return

        duration = time.monotonic() - t0
        self._current_proc = None
        _set_keep_awake(False)

        # Interrompido por sinal -> marca fail "interrupted".
        if self._stopping:
            try:
                job_queue.fail(
                    job,
                    error="interrupted by signal (worker shutting down)",
                    exit_code=exit_code,
                    duration_s=duration,
                    jobs_dir=self.jobs_dir,
                )
                self._log(
                    f"[{self.worker_id}] interrompido {job_id} (exit={exit_code}) "
                    f"apos {duration:.0f}s"
                )
            except Exception as exc:  # noqa: BLE001
                self._log(f"[{self.worker_id}] fail(interrupted) falhou: {exc}")
            self._current_job = None
            return

        # Sucesso.
        if exit_code == 0:
            video_path = _extract_final_video(log_path) or ""
            delivery = self._deliver_syntax_output(job, video_path) if video_path else None
            if delivery and delivery.get("delivered_video"):
                job["syntax_delivered_video"] = delivery.get("delivered_video")
            try:
                job_queue.complete(
                    job,
                    video_path=video_path,
                    duration_s=duration,
                    jobs_dir=self.jobs_dir,
                )
                self._log(
                    f"[{self.worker_id}] done {job_id} in {duration:.0f}s "
                    f"| video={video_path or '<sem FINAL_VIDEO no log>'}"
                )
            except Exception as exc:  # noqa: BLE001
                self._log(f"[{self.worker_id}] complete() falhou: {exc}")
        else:
            tail = _tail_lines(log_path, n=_ERROR_TAIL_LINES)
            err_msg = (
                f"run.py exit={exit_code}\n--- ultimas {_ERROR_TAIL_LINES} linhas ---\n"
                f"{tail}"
            )
            # Falha TRANSITORIA de DP/rede (StallGuard, timeout, DP fora do ar):
            # requeue direto de running/ -> pending/ com attempts+1, convertendo
            # pra --from-spec quando o run ja tem spec.json (nao re-gasta TTS).
            # Cap: retry_attempts_cap() (env AUTO_CHANNEL_RETRY_ATTEMPTS, def. 2).
            requeued = False
            if job_queue.is_transient_error(tail):
                try:
                    requeued = job_queue.requeue_running(
                        job,
                        reason=f"transient (exit={exit_code}; requeued)",
                        jobs_dir=self.jobs_dir,
                    )
                except Exception as exc:  # noqa: BLE001
                    self._log(f"[{self.worker_id}] requeue_running falhou: {exc}")
            if requeued:
                self._log(
                    f"[{self.worker_id}] RETRY {job_id} exit={exit_code} apos "
                    f"{duration:.0f}s (falha transitoria; tentativa "
                    f"{int(job.get('attempts', 0) or 0)}/{job_queue.retry_attempts_cap()}) "
                    f"| log={log_path}"
                )
            else:
                try:
                    job_queue.fail(
                        job,
                        error=err_msg,
                        exit_code=exit_code,
                        duration_s=duration,
                        jobs_dir=self.jobs_dir,
                    )
                    self._log(
                        f"[{self.worker_id}] FAIL {job_id} exit={exit_code} "
                        f"apos {duration:.0f}s | log={log_path}"
                    )
                except Exception as exc:  # noqa: BLE001
                    self._log(f"[{self.worker_id}] fail() falhou: {exc}")

        self._current_job = None


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m auto_channel.worker",
        description=(
            "Daemon worker da file-based job queue do auto_channel. "
            "Roda um loop infinito processando jobs de jobs/pending/."
        ),
    )
    p.add_argument(
        "--id",
        required=True,
        help="ID do worker (ex.: w1, w2). Usado no campo worker_id do job.",
    )
    p.add_argument(
        "--jobs-dir",
        type=Path,
        default=None,
        help="Override do diretorio de jobs (default: auto_channel/jobs/).",
    )
    p.add_argument(
        "--poll-interval",
        type=float,
        default=10.0,
        help="Segundos entre polls quando a fila esta vazia. Default: 10.",
    )
    p.add_argument(
        "--sweep",
        action="store_true",
        help="One-shot: recupera orfaos (cleanup_stale) + re-enfileira falhas de "
             "ambiente e TRANSITORIAS de DP (sweep_environment_failures + "
             "sweep_transient_failures) e sai. Nao processa jobs. "
             "Util como watchdog agendado (Task Scheduler) ou pos-boot manual.",
    )
    p.add_argument(
        "--sweep-all",
        action="store_true",
        help="Com --sweep: ignora o limite de idade (3 dias) e varre TODAS as "
             "falhas de ambiente em failed/, mesmo antigas.",
    )
    return p


def _run_sweep(jobs_dir: Optional[Path], sweep_all: bool) -> int:
    """Modo watchdog one-shot: varre orfaos + falhas de ambiente/DP e imprime counts."""
    recovered = 0
    resumed = 0
    resumed_t = 0
    age = None if sweep_all else 3 * 86400
    try:
        recovered = job_queue.cleanup_stale(jobs_dir=jobs_dir)
    except Exception as exc:  # noqa: BLE001
        print(f"[sweep] cleanup_stale falhou: {exc}", flush=True)
    try:
        resumed = job_queue.sweep_environment_failures(
            jobs_dir=jobs_dir,
            max_age_s=age,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[sweep] sweep_environment_failures falhou: {exc}", flush=True)
    try:
        resumed_t = job_queue.sweep_transient_failures(
            jobs_dir=jobs_dir,
            max_age_s=age,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[sweep] sweep_transient_failures falhou: {exc}", flush=True)
    try:
        c = job_queue.counts(jobs_dir=jobs_dir)
    except Exception:  # noqa: BLE001
        c = {}
    print(
        f"[sweep] orfaos recuperados={recovered} | falhas de ambiente re-enfileiradas="
        f"{resumed} | falhas transitorias re-enfileiradas={resumed_t} | fila={c}",
        flush=True,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.sweep or args.sweep_all:
        return _run_sweep(args.jobs_dir, sweep_all=args.sweep_all)

    worker = Worker(
        worker_id=args.id,
        jobs_dir=args.jobs_dir,
        poll_interval=args.poll_interval,
    )
    try:
        return worker.run()
    except KeyboardInterrupt:
        # Cobertura extra caso o handler nao tenha pegado a tempo.
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
