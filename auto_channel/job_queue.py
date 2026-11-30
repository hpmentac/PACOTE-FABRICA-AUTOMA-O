"""File-based job queue primitives for auto_channel Tier 2 horizontal scale.

Thread/process-safe via atomic ``os.rename`` on NTFS/POSIX. No in-memory state.
Layout under ``jobs_dir`` (default ``auto_channel/jobs/``):

    pending/<priority:02d>-<job_id>.json
    running/<priority:02d>-<job_id>.json
    done/<priority:02d>-<job_id>.json
    failed/<priority:02d>-<job_id>.json
    logs/<job_id>.log

``job_id`` format: ``YYYYMMDD-HHMMSS-<slug>-<rand6>``.

Priority is stored both in the JSON and as a numeric prefix in the filename so
that ``sorted(os.listdir(pending/))`` yields jobs in priority order (lower
prefix == higher urgency). Internally priorities are inverted on disk
(``99 - priority``) so that callers can use "higher number = more urgent" as
the spec demands while filesystem lex order still does the right thing.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import string
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------------------
# psutil is optional. Fall back to ``os.kill(pid, 0)`` on POSIX and a
# ctypes/OpenProcess probe on Windows when missing.
# ---------------------------------------------------------------------------
try:  # pragma: no cover - import side-effect tested indirectly
    import psutil  # type: ignore

    _HAS_PSUTIL = True
except ImportError:  # pragma: no cover
    psutil = None  # type: ignore
    _HAS_PSUTIL = False


__all__ = [
    "enqueue",
    "claim_next",
    "complete",
    "fail",
    "list_pending",
    "list_running",
    "list_done",
    "list_failed",
    "cleanup_stale",
    "counts",
    "log_path",
    "configured_worker_ids",
    "safe_worker_count",
    "kill_proc_tree",
    "pause_flag_path",
    "is_paused",
    "annotate_running",
    "is_transient_error",
    "retry_attempts_cap",
    "parse_run_dir_from_log",
    "requeue_running",
    "sweep_environment_failures",
    "sweep_transient_failures",
]


def kill_proc_tree(pid: Optional[int]) -> None:
    """Mata o processo `pid` E TODA a sua arvore de filhos.

    Sem isto, parar um worker matava so o processo worker e deixava o `run.py`
    neto (e os ffmpeg bisnetos) vivos e ORFAOS comendo RAM — foi o incidente que
    obrigou a usar o parar_tudo.bat na unha. Windows: taskkill /T (arvore por PID).
    POSIX: SIGKILL no grupo do processo. Best-effort, nunca levanta."""
    if not pid:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(int(pid))],
                capture_output=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            import signal as _signal
            try:
                os.killpg(os.getpgid(int(pid)), _signal.SIGKILL)
            except Exception:
                os.kill(int(pid), _signal.SIGKILL)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Worker fan-out: SINGLE SOURCE OF TRUTH for "how many workers are safe".
# ---------------------------------------------------------------------------
def safe_worker_count() -> int:
    """How many workers are safe to run concurrently. Default 1.

    The DP Desktop backend is the hard bottleneck (16 slots = 8/account x 2
    accounts); a SINGLE video already saturates it, and N parallel workers do
    NOT speed anything up — they FLOOD the DP queue (each video submits ~160
    images; N videos x 160 blow past the per-job timeout and FAIL EN MASSE).
    See CLAUDE.md S10A — this footgun already burned us once.

    So the default is ONE. Scale ONLY by adding more Google accounts to the DP
    (more real slots), then set env ``AUTO_CHANNEL_WORKERS`` to roughly
    1 worker per 2 accounts. Clamped to [1, 8].
    """
    raw = (os.environ.get("AUTO_CHANNEL_WORKERS") or "1").strip()
    try:
        n = int(raw)
    except (TypeError, ValueError):
        n = 1
    return max(1, min(n, 8))


def configured_worker_ids() -> List[str]:
    """Worker ids (``w1``..``wN``) considered safe to run. See ``safe_worker_count``."""
    return [f"w{i}" for i in range(1, safe_worker_count() + 1)]


# ---------------------------------------------------------------------------
# Path helpers
# ---------------------------------------------------------------------------

_DEFAULT_JOBS_DIR = Path(__file__).resolve().parent / "jobs"
_SUBDIRS = ("pending", "running", "done", "failed", "logs")
_PRIORITY_MAX = 99  # Inverted on disk so higher caller priority -> lower prefix.


def _jobs_dir(jobs_dir: Optional[Path] = None) -> Path:
    """Resolve the jobs root, ensuring every subdir exists."""

    root = Path(jobs_dir) if jobs_dir is not None else _DEFAULT_JOBS_DIR
    root.mkdir(parents=True, exist_ok=True)
    for sub in _SUBDIRS:
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


def pause_flag_path(jobs_dir: Optional[Path] = None) -> Path:
    """Caminho do flag de pausa da fila. A UI cria/remove; o worker o LE.

    Fonte unica pra UI e worker concordarem (antes a UI escrevia mas o worker
    NUNCA lia — 'Pause queue' nao pausava nada)."""
    root = Path(jobs_dir) if jobs_dir is not None else _DEFAULT_JOBS_DIR
    return root / ".paused"


def is_paused(jobs_dir: Optional[Path] = None) -> bool:
    """True se a fila esta pausada (worker nao deve dar claim de novos jobs)."""
    try:
        return pause_flag_path(jobs_dir).exists()
    except Exception:
        return False


def _now_iso() -> str:
    """ISO 8601 UTC timestamp with explicit ``Z`` suffix."""

    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds") + "Z"


def _now_compact() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def _slug(text: str) -> str:
    cleaned = _SLUG_RE.sub("-", text or "").strip("-").lower()
    return cleaned or "job"


def _rand6() -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(6))


def _new_job_id(channel: str) -> str:
    return f"{_now_compact()}-{_slug(channel)}-{_rand6()}"


def _priority_prefix(priority: int) -> str:
    p = max(0, min(_PRIORITY_MAX, int(priority)))
    # Higher caller priority -> lower numeric prefix -> sorts first.
    return f"{_PRIORITY_MAX - p:02d}"


def _job_filename(job_id: str, priority: int) -> str:
    return f"{_priority_prefix(priority)}-{job_id}.json"


def _strip_prefix(fname: str) -> str:
    """``05-20260609-...-abcdef.json`` -> ``20260609-...-abcdef.json``."""

    m = re.match(r"^\d{2}-(.+\.json)$", fname)
    return m.group(1) if m else fname


def _atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    payload = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(payload)
        fh.flush()
        try:
            os.fsync(fh.fileno())
        except OSError:
            pass
    # Windows: os.replace da PermissionError se outro processo (UI/Syntax/
    # antivirus) esta com o destino aberto pra leitura. Lock e transitorio —
    # sem retry o job ficava sem worker_pid e o cleanup_stale o via "morto".
    for i in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i == 19:
                raise
            time.sleep(0.1 * (i + 1))


def _read_json(path: Path) -> Optional[Dict[str, Any]]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError):
        return None


# ---------------------------------------------------------------------------
# PID liveness probe
# ---------------------------------------------------------------------------


def _pid_alive(pid: Optional[int]) -> bool:
    if not pid or pid <= 0:
        return False
    if _HAS_PSUTIL:
        try:
            return bool(psutil.pid_exists(int(pid)))  # type: ignore[union-attr]
        except Exception:
            return False
    if os.name == "nt":  # pragma: no cover - exercised on Windows only
        try:
            import ctypes
            from ctypes import wintypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            handle = kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid)
            )
            if not handle:
                return False
            try:
                exit_code = wintypes.DWORD()
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
                if not ok:
                    return False
                STILL_ACTIVE = 259
                return exit_code.value == STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    # POSIX fallback.
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # PID exists but belongs to another user.
        return True
    except OSError:
        return False
    return True


# ---------------------------------------------------------------------------
# Filename discovery
# ---------------------------------------------------------------------------


def _find_in(state_dir: Path, job_id: str) -> Optional[Path]:
    if not state_dir.exists():
        return None
    needle = f"-{job_id}.json"
    for entry in os.listdir(state_dir):
        if entry.endswith(needle) or entry == f"{job_id}.json":
            return state_dir / entry
    return None


def _sorted_pending_entries(pending_dir: Path) -> List[str]:
    """List pending files ordered by (priority DESC, mtime ASC).

    Lex order on the ``<inverted_priority>-<timestamp>-...`` filename already
    gives priority DESC + enqueue-time ASC because both the prefix and the
    embedded ``YYYYMMDD-HHMMSS`` are zero-padded. We tie-break with mtime to
    be defensive against clock skew or manual edits.
    """

    try:
        entries = os.listdir(pending_dir)
    except FileNotFoundError:
        return []

    def sort_key(name: str):
        try:
            mtime = (pending_dir / name).stat().st_mtime
        except OSError:
            mtime = float("inf")
        return (name, mtime)

    return sorted([e for e in entries if e.endswith(".json")], key=sort_key)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def enqueue(
    channel: str,
    script_file: str = "",
    *,
    priority: int = 0,
    args: Optional[List[str]] = None,
    jobs_dir: Optional[Path] = None,
) -> str:
    """Write a pending job. Returns the generated ``job_id``.

    Either ``script_file`` (roteiro pronto) or ``args`` containing ``--title``
    (gerar via IA) must be provided. Empty ``script_file`` is valid when using
    title mode — worker.py inspects the args and chooses --script-file vs --title."""

    if not channel:
        raise ValueError("channel is required")
    args_list = list(args or [])
    has_title = "--title" in args_list
    if not script_file and not has_title:
        raise ValueError(
            "either script_file (roteiro pronto) or args containing '--title' (gerar via IA) is required"
        )

    root = _jobs_dir(jobs_dir)
    item_id = _pipeline_item_id_from_script(script_file) if script_file else None
    if item_id:
        live_id = _live_job_id(item_id, root)
        if live_id:
            return live_id
    # Reenvio do kanban (mesmo pipeline_item_id) depois de Midia ausente / DP
    # afogado: retoma o spec.json que JA tem as imagens. Sem isto o Syntax
    # criava um job novo (0 reaproveitadas) e gastava 20 min pra falhar igual.
    if script_file and "--from-spec" not in args_list:
        resume_spec = find_resumable_spec_for_script(script_file, jobs_dir=root)
        if resume_spec is not None:
            args_list = ["--from-spec", str(resume_spec), *args_list]
    job_id = _new_job_id(channel)
    payload: Dict[str, Any] = {
        "job_id": job_id,
        "channel": channel,
        "script_file": str(script_file),
        "args": args_list,
        "priority": int(priority),
        "enqueued_at": _now_iso(),
        "state": "pending",
    }
    target = root / "pending" / _job_filename(job_id, priority)
    _atomic_write_json(target, payload)
    return job_id


def _try_exclusive_claim(claim_path: Path, worker_id: str) -> bool:
    """Create ``claim_path`` exclusively. ``True`` if we own it.

    ``O_CREAT | O_EXCL`` is the only operation guaranteed atomic against
    concurrent processes on both NTFS and POSIX — ``os.rename`` alone is
    racy on Windows under heavy contention (multiple threads can succeed
    against the same source). The exclusive create is our true mutex.
    """

    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        fd = os.open(str(claim_path), flags, 0o644)
    except FileExistsError:
        return False
    except OSError:
        return False
    try:
        os.write(fd, worker_id.encode("utf-8", errors="replace"))
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    return True


def claim_next(
    worker_id: str,
    *,
    jobs_dir: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Atomically move the highest-priority pending job to ``running/``.

    Strategy:
        1. List ``pending/``.
        2. For each candidate, try to ``O_EXCL``-create a sibling
           ``<file>.claim`` lock. Only one worker wins.
        3. Winner then moves ``pending/<file>`` -> ``running/<file>``,
           cleans up the lock, and stamps worker metadata.

    Returns the job dict (with ``worker_id``/``worker_pid``/``started_at`` /
    ``log_file`` injected) or ``None`` if the queue is empty / all candidates
    got stolen.
    """

    if not worker_id:
        raise ValueError("worker_id is required")

    root = _jobs_dir(jobs_dir)
    pending_dir = root / "pending"
    running_dir = root / "running"

    for fname in _sorted_pending_entries(pending_dir):
        src = pending_dir / fname
        dst = running_dir / fname
        claim = pending_dir / (fname + ".claim")

        # 1) Atomic mutex: only the worker that creates the .claim wins.
        if not _try_exclusive_claim(claim, worker_id):
            continue

        # 2) Move the JSON to running/. Use os.replace as a defensive guard
        #    against a stale dst (shouldn't exist; the .claim is the mutex).
        try:
            if not src.exists():
                # The source was already drained (e.g. cleanup_stale shuffled
                # something). Drop the orphan claim and move on.
                try:
                    os.remove(claim)
                except OSError:
                    pass
                continue
            os.replace(src, dst)
        except FileNotFoundError:
            try:
                os.remove(claim)
            except OSError:
                pass
            continue
        except OSError:
            try:
                os.remove(claim)
            except OSError:
                pass
            continue

        # 3) Release the mutex now that the file lives in running/.
        try:
            os.remove(claim)
        except OSError:
            pass

        job = _read_json(dst)
        if job is None:
            try:
                os.replace(dst, root / "failed" / fname)
            except OSError:
                pass
            continue

        job_id = job.get("job_id") or _strip_prefix(fname).removesuffix(".json")
        job["job_id"] = job_id
        job["state"] = "running"
        job["worker_id"] = worker_id
        job["worker_pid"] = os.getpid()
        job["started_at"] = _now_iso()
        job["log_file"] = str((root / "logs" / f"{job_id}.log").as_posix())
        # Internal helper for callers wanting to find the file later.
        job["_filename"] = fname

        try:
            _atomic_write_json(dst, {k: v for k, v in job.items() if not k.startswith("_")})
        except OSError:
            # If we can't write the running metadata, the job is still ours
            # (we own ``dst``). Return what we have; the worker can decide.
            pass
        return job

    return None


def _move_terminal(
    job: Dict[str, Any],
    target_subdir: str,
    extra: Dict[str, Any],
    *,
    jobs_dir: Optional[Path] = None,
) -> None:
    root = _jobs_dir(jobs_dir)
    job_id = job.get("job_id")
    if not job_id:
        raise ValueError("job dict is missing 'job_id'")
    priority = int(job.get("priority", 0))
    fname = job.get("_filename") or _job_filename(job_id, priority)

    src = root / "running" / fname
    if not src.exists():
        # Try to locate the file regardless of priority prefix.
        located = _find_in(root / "running", job_id)
        if located is not None:
            src = located
            fname = src.name
    dst = root / target_subdir / fname

    merged: Dict[str, Any] = {}
    on_disk = _read_json(src) if src.exists() else None
    if on_disk:
        merged.update(on_disk)
    merged.update({k: v for k, v in job.items() if not k.startswith("_")})
    merged.update(extra)

    # Write final payload to the destination first, then drop the running copy.
    _atomic_write_json(dst, merged)
    try:
        if src.exists() and src != dst:
            os.remove(src)
    except OSError:
        pass


def complete(
    job: Dict[str, Any],
    *,
    video_path: str,
    duration_s: float,
    jobs_dir: Optional[Path] = None,
) -> None:
    """Mark a running job as done."""

    extra = {
        "state": "done",
        "finished_at": _now_iso(),
        "duration_s": float(duration_s),
        "video_path": str(video_path) if video_path is not None else None,
        # Backwards-compat alias requested in the spec.
        "output_video": str(video_path) if video_path is not None else None,
        "ended_at": _now_iso(),
    }
    _move_terminal(job, "done", extra, jobs_dir=jobs_dir)


def fail(
    job: Dict[str, Any],
    *,
    error: str,
    exit_code: Optional[int] = None,
    duration_s: Optional[float] = None,
    jobs_dir: Optional[Path] = None,
) -> None:
    """Mark a running job as failed."""

    extra: Dict[str, Any] = {
        "state": "failed",
        "finished_at": _now_iso(),
        "ended_at": _now_iso(),
        "error": str(error)[:8000],
    }
    if duration_s is not None:
        extra["duration_s"] = float(duration_s)
    if exit_code is not None:
        extra["exit_code"] = int(exit_code)
    _move_terminal(job, "failed", extra, jobs_dir=jobs_dir)


# ---------------------------------------------------------------------------
# Listings
# ---------------------------------------------------------------------------


def _list_state(state_subdir: str, jobs_dir: Optional[Path], limit: Optional[int] = None) -> List[Dict[str, Any]]:
    root = _jobs_dir(jobs_dir)
    state_dir = root / state_subdir
    try:
        names = os.listdir(state_dir)
    except FileNotFoundError:
        return []

    paths = [state_dir / n for n in names if n.endswith(".json")]
    if state_subdir in ("done", "failed"):
        # Most-recent first by mtime.
        paths.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    else:
        paths.sort(key=lambda p: p.name)

    if limit is not None:
        paths = paths[:limit]

    out: List[Dict[str, Any]] = []
    for p in paths:
        data = _read_json(p)
        if data is not None:
            out.append(data)
    return out


def list_pending(*, jobs_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    return _list_state("pending", jobs_dir)


def list_running(*, jobs_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    return _list_state("running", jobs_dir)


def list_done(limit: int = 10, *, jobs_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    return _list_state("done", jobs_dir, limit=limit)


def list_failed(limit: int = 10, *, jobs_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    return _list_state("failed", jobs_dir, limit=limit)


def counts(*, jobs_dir: Optional[Path] = None) -> Dict[str, int]:
    root = _jobs_dir(jobs_dir)
    out: Dict[str, int] = {}
    for state in ("pending", "running", "done", "failed"):
        state_dir = root / state
        try:
            out[state] = sum(1 for n in os.listdir(state_dir) if n.endswith(".json"))
        except FileNotFoundError:
            out[state] = 0
    return out


def log_path(job_id: str, *, jobs_dir: Optional[Path] = None) -> Path:
    root = _jobs_dir(jobs_dir)
    return root / "logs" / f"{job_id}.log"


def annotate_running(job: Dict[str, Any], *, jobs_dir: Optional[Path] = None,
                     **fields: Any) -> None:
    """Atualiza in-place o JSON de um job em ``running/`` com campos extras.

    Usado pelo worker pra gravar ``run_pid`` (o PID do subprocess run.py) — assim a
    UI pode cancelar SO o job (matar o run.py) sem derrubar o worker inteiro.
    Best-effort, atomico, nunca levanta."""
    try:
        root = _jobs_dir(jobs_dir)
        running_dir = root / "running"
        fname = job.get("_filename")
        if not fname:
            jid = job.get("job_id") or ""
            if jid:
                for n in os.listdir(running_dir):
                    if n.endswith(".json") and jid in n:
                        fname = n
                        break
        if not fname:
            return
        path = running_dir / fname
        data = _read_json(path)
        if data is None:
            return
        data.update(fields)
        job.update(fields)
        _atomic_write_json(path, {k: v for k, v in data.items() if not k.startswith("_")})
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Stale recovery
# ---------------------------------------------------------------------------


def cleanup_stale(
    *,
    jobs_dir: Optional[Path] = None,
    max_age_s: int = 86400,
    max_attempts: Optional[int] = None,
) -> int:
    """Recover orphan ``running/`` jobs whose owning PID is dead.

    Dead-worker orphans (crash / Stop) are REQUEUED back to ``pending/`` with an
    incremented ``attempts`` counter, up to ``max_attempts`` (default 1, override
    via env ``AUTO_CHANNEL_MAX_ATTEMPTS``) — so a worker that dies mid-video does
    NOT leave the job stuck forever (the user wants it to "never stop"). Once the
    attempts cap is hit they go to ``failed/`` (``error="worker_dead ..."``).
    Jobs whose PID is alive but ``started_at`` older than ``max_age_s`` are failed
    with ``error="stale_timeout"`` (genuinely stuck — requeue would not help).
    Garbage JSON goes straight to ``failed/``. Returns # jobs recovered.

    ``max_attempts=0`` disables retries (old behavior: dead orphan -> failed).
    """

    if max_attempts is None:
        try:
            max_attempts = int(os.environ.get("AUTO_CHANNEL_MAX_ATTEMPTS", "1"))
        except (TypeError, ValueError):
            max_attempts = 1

    root = _jobs_dir(jobs_dir)
    running_dir = root / "running"
    failed_dir = root / "failed"
    pending_dir = root / "pending"

    try:
        entries = os.listdir(running_dir)
    except FileNotFoundError:
        return 0

    recovered = 0
    now_ts = time.time()

    for fname in entries:
        if not fname.endswith(".json"):
            continue
        src = running_dir / fname
        data = _read_json(src)
        if data is None:
            # Garbage file — punt to failed/ so we don't loop forever.
            try:
                os.rename(src, failed_dir / fname)
                recovered += 1
            except OSError:
                pass
            continue

        pid = data.get("worker_pid")
        started_at = data.get("started_at")
        if not pid:
            # Escrita do claim nao chegou ao .json (replace falhou) mas o .tmp
            # tem o PID real — sem isso um job VIVO era requeued e duplicado.
            tmp_data = _read_json(src.with_suffix(src.suffix + ".tmp")) or {}
            pid = tmp_data.get("worker_pid")
            started_at = started_at or tmp_data.get("started_at")
        dead = not _pid_alive(pid) if pid else True

        too_old = False
        if started_at and not dead:
            try:
                ts = datetime.fromisoformat(started_at.rstrip("Z"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                age = now_ts - ts.timestamp()
                too_old = age > max_age_s
            except (ValueError, AttributeError):
                too_old = False

        if not (dead or too_old):
            continue

        attempts = int(data.get("attempts", 0) or 0)

        # Orfao por WORKER MORTO (crash/Stop): REQUEUE pra pending/ ate o cap, em
        # vez de morrer pra sempre em failed/ (job preso = trabalho/credito perdido
        # em silencio). too_old (PID vivo, preso) NAO e requeued — fail direto.
        if dead and not too_old and attempts < max_attempts:
            attempts += 1
            data.update(
                {
                    "state": "pending",
                    "attempts": attempts,
                    "worker_id": None,
                    "worker_pid": None,
                    "started_at": None,
                    "requeued_at": _now_iso(),
                    "recovered_from": "running",
                    "last_error": "worker_dead (requeued)",
                }
            )
            dst = pending_dir / fname
            try:
                _atomic_write_json(dst, data)
                try:
                    os.remove(src)
                except OSError:
                    pass
                recovered += 1
            except OSError:
                pass
            continue

        if dead:
            err = f"worker_dead (esgotou {attempts} tentativa(s))" if attempts else "worker_dead"
        else:
            err = "stale_timeout"
        data.update(
            {
                "state": "failed",
                "finished_at": _now_iso(),
                "ended_at": _now_iso(),
                "error": err,
                "recovered_from": "running",
                "attempts": attempts,
            }
        )
        dst = failed_dir / fname
        try:
            _atomic_write_json(dst, data)
            try:
                os.remove(src)
            except OSError:
                pass
            recovered += 1
        except OSError:
            continue

    return recovered


# ---------------------------------------------------------------------------
# Frente 1 (confiabilidade): auto-resume de falhas de AMBIENTE + requeue de
# falha TRANSITORIA de DP. Tudo aditivo, seguindo o padrao do hardening v10.
# ---------------------------------------------------------------------------

# Exit codes de AMBIENTE (a maquina, nao o pipeline): logoff/shutdown/console
# fechado no meio do run. Sao os codigos observados nos 7 failed reais de
# 15/jun (madrugada: Windows dormiu/deslogou). Requeue e SEGURO porque o
# resume via --from-spec e idempotente (reusa roteiro/TTS/plan; so re-gera
# beats sem image_file/clip_file).
_ENV_EXIT_CODES = {
    3221226091,  # 0xC000026B STATUS_DLL_INIT_FAILED_LOGOFF — logoff durante o run
    1073807364,  # 0x40010004 DBG_TERMINATE_PROCESS — processo terminado (shutdown)
    3221225794,  # 0xC0000142 DLL_INIT_FAILED — variante de logoff/encerramento de sessao
    3221225786,  # 0xC000013A STATUS_CONTROL_C_EXIT — console/sessao fechada
}

# Padroes (lowercase) de erro TRANSITORIO de DP/rede: vale a pena re-tentar 1x
# automaticamente em vez de morrer em failed/. Mantidos deliberadamente
# especificos — 'error' generico NAO casa (senao bug real re-tentaria pra
# sempre ate o cap).
_TRANSIENT_ERROR_PATTERNS = (
    "stallguard",
    "stall_abort",
    # "dp afogado" NAO casa "fila do DP afogada" (genero). O StallGuard loga
    # no feminino; a cauda que o worker le no 2026-08-24 era essa.
    "dp afogado",
    "dp afogada",
    "fila do dp afogad",
    "midia ausente",        # gate do run.py: Flow gerou parcialmente, mux recusou
    "dperror",
    "timed out",
    "timeout",
    "connection refused",
    "winerror 10061",       # conexao recusada (DP Desktop fora do ar)
    "connectionreseterror",
    "connection aborted",
    "http 429",
    "http 500",
    "http 502",
    "http 503",
    "overloaded",
)

_RUN_DIR_LOG_RE = re.compile(r"Run dir:\s*(.+?)\s*$", re.MULTILINE)


def retry_attempts_cap() -> int:
    """Cap de re-tentativas AUTOMATICAS (ambiente + transitorio). Default 2.

    Env ``AUTO_CHANNEL_RETRY_ATTEMPTS`` clampa [0, 5]; 0 desliga o retry
    automatico (comportamento antigo: falhou -> failed/). Separado do
    ``AUTO_CHANNEL_MAX_ATTEMPTS`` do cleanup_stale (worker morto) de proposito
    — semanticas diferentes, caps independentes."""
    raw = (os.environ.get("AUTO_CHANNEL_RETRY_ATTEMPTS") or "2").strip()
    try:
        n = int(raw)
    except (TypeError, ValueError):
        n = 2
    return max(0, min(n, 5))


def is_transient_error(error: Optional[str]) -> bool:
    """True se a mensagem de erro casa com um padrao transitorio de DP/rede."""
    if not error:
        return False
    low = str(error).lower()
    return any(p in low for p in _TRANSIENT_ERROR_PATTERNS)


def parse_run_dir_from_log(log_file: Optional[str]) -> Optional[Path]:
    """Extrai o run dir do log do job (run.py imprime '  Run dir: <path>').

    Retorna o Path da ULTIMA ocorrencia (runs re-tentados no mesmo log) ou
    None. Best-effort: log ausente/ilegivel -> None."""
    if not log_file:
        return None
    path = Path(log_file)
    if not path.is_absolute():
        path = (Path(__file__).resolve().parent.parent / path).resolve()
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    matches = _RUN_DIR_LOG_RE.findall(text)
    if not matches:
        return None
    return Path(matches[-1].strip())


def _resume_spec_for(job: Dict[str, Any]) -> Optional[Path]:
    """spec.json do run correspondente ao job, se existir (resume idempotente)."""
    run_dir = parse_run_dir_from_log(job.get("log_file"))
    if run_dir is None:
        return None
    spec = run_dir / "spec.json"
    return spec if spec.is_file() else None


def _pipeline_item_id_from_script(script_file: Optional[str]) -> Optional[str]:
    """pipeline_item_id do .syntax_meta.json irmao. None se job fora do Syntax."""
    if not script_file:
        return None
    meta_path = Path(script_file).with_suffix(".syntax_meta.json")
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    item = data.get("pipeline_item_id")
    if isinstance(item, str) and item.strip():
        return item.strip()
    return None


def _live_job_id(item_id: str, root: Path) -> Optional[str]:
    """job_id em pending/ ou running/ do mesmo card, se houver."""
    for state in ("pending", "running"):
        folder = root / state
        try:
            names = os.listdir(folder)
        except FileNotFoundError:
            continue
        for fname in names:
            if not fname.endswith(".json"):
                continue
            data = _read_json(folder / fname)
            if data is None:
                continue
            if _pipeline_item_id_from_script(data.get("script_file")) == item_id:
                job_id = data.get("job_id")
                return str(job_id) if job_id else None
    return None


def _item_is_live(item_id: str, root: Path) -> bool:
    """True se o card ja tem job em pending/ ou running/ (nao duplicar resume)."""
    return _live_job_id(item_id, root) is not None


def find_resumable_spec_for_script(
    script_file: str,
    *,
    jobs_dir: Optional[Path] = None,
) -> Optional[Path]:
    """spec.json do failed mais novo do mesmo card, se a falha for transitória.

    Usado no enqueue do webhook: 'Enviar ao editor' de novo retoma as imagens
    em vez de gastar TTS+Flow do zero. Sem pipeline_item_id (standalone) = None."""
    item_id = _pipeline_item_id_from_script(script_file)
    if not item_id:
        return None
    root = _jobs_dir(jobs_dir)
    if _item_is_live(item_id, root):
        return None
    failed_dir = root / "failed"
    try:
        entries = os.listdir(failed_dir)
    except FileNotFoundError:
        return None
    candidates: List[tuple[str, Path]] = []
    for fname in entries:
        if not fname.endswith(".json"):
            continue
        data = _read_json(failed_dir / fname)
        if data is None:
            continue
        if _pipeline_item_id_from_script(data.get("script_file")) != item_id:
            continue
        if not is_transient_error(data.get("error")):
            continue
        spec = _resume_spec_for(data)
        if spec is None:
            continue
        candidates.append((fname, spec))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _rewrite_args_for_resume(job: Dict[str, Any], resume_spec: Path) -> None:
    """Muta o job in-place pra retomar via --from-spec (sem re-gastar TTS).

    Remove --title/--script-file dos args (run.py prioriza --from-spec, mas o
    cmd fica limpo e sem risco de mutex). ``script_file`` fica INTACTO: e por
    ele que a entrega acha o .syntax_meta.json (deliver_output) e o card do
    Syntax (_pipeline_item_id). Zera-lo aqui fez o job oeuxwp de 2026-08-17
    terminar o MP4 e nunca entregar -- quem evita a reinjecao de --script-file
    no resume e o worker (_deve_injetar_script_file), nao este campo."""
    args = list(job.get("args") or [])
    cleaned: List[str] = []
    skip_next = False
    for a in args:
        if skip_next:
            skip_next = False
            continue
        if a in ("--title", "--script-file", "--from-spec"):
            skip_next = True
            continue
        cleaned.append(a)
    cleaned.extend(["--from-spec", str(resume_spec)])
    job["args"] = cleaned


def _requeue_to_pending(
    job: Dict[str, Any],
    src: Path,
    pending_dir: Path,
    *,
    reason: str,
) -> bool:
    """Move um job (failed/ ou running/) de volta pra pending/ com attempts+1."""
    attempts = int(job.get("attempts", 0) or 0) + 1
    job.update(
        {
            "state": "pending",
            "attempts": attempts,
            "worker_id": None,
            "worker_pid": None,
            "run_pid": None,
            "started_at": None,
            "requeued_at": _now_iso(),
            "last_error": str(reason)[:2000],
        }
    )
    # Limpa campos terminais de uma falha anterior.
    for k in ("finished_at", "ended_at", "error", "exit_code"):
        job.pop(k, None)
    dst = pending_dir / src.name
    try:
        _atomic_write_json(dst, {k: v for k, v in job.items() if not k.startswith("_")})
        try:
            os.remove(src)
        except OSError:
            pass
        return True
    except OSError:
        return False


def requeue_running(
    job: Dict[str, Any],
    *,
    reason: str,
    jobs_dir: Optional[Path] = None,
) -> bool:
    """Requeue de um job em ``running/`` (falha TRANSITORIA detectada pelo worker).

    Se o run correspondente ja tem spec.json, converte o job pra resume via
    --from-spec (idempotente, nao re-gasta TTS/roteiro). Respeita
    ``retry_attempts_cap()``. Retorna True se re-enfileirou."""
    root = _jobs_dir(jobs_dir)
    job_id = job.get("job_id")
    if not job_id:
        return False
    attempts = int(job.get("attempts", 0) or 0)
    if attempts >= retry_attempts_cap():
        return False
    fname = job.get("_filename") or _job_filename(job_id, int(job.get("priority", 0)))
    src = root / "running" / fname
    if not src.exists():
        located = _find_in(root / "running", job_id)
        if located is None:
            return False
        src = located
    resume_spec = _resume_spec_for(job)
    if resume_spec is not None:
        _rewrite_args_for_resume(job, resume_spec)
    return _requeue_to_pending(job, src, root / "pending", reason=reason)


def sweep_environment_failures(
    *,
    jobs_dir: Optional[Path] = None,
    max_age_s: Optional[int] = 3 * 86400,
) -> int:
    """Varre ``failed/`` e re-enfileira jobs mortos por AMBIENTE (logoff/sleep).

    Criterio: ``exit_code`` na allowlist ``_ENV_EXIT_CODES``. Se o run tem
    spec.json parcial, requeue vira resume ``--from-spec`` (so re-gera beats
    faltantes). Sem spec (morreu antes de salvar) -> requeue com os args
    originais (nada a reusar). Respeita ``retry_attempts_cap()``.

    ``max_age_s`` (default 3 dias) ignora falhas antigas — evita que um boot
    ressuscite em massa jobs de semanas atras. ``None`` = sem limite (usado
    pelo ``--sweep-all`` manual). Retorna quantos re-enfileirou."""
    root = _jobs_dir(jobs_dir)
    failed_dir = root / "failed"
    pending_dir = root / "pending"

    try:
        entries = os.listdir(failed_dir)
    except FileNotFoundError:
        return 0

    requeued = 0
    now_ts = time.time()
    cap = retry_attempts_cap()

    for fname in entries:
        if not fname.endswith(".json"):
            continue
        src = failed_dir / fname
        data = _read_json(src)
        if data is None:
            continue

        exit_code = data.get("exit_code")
        try:
            exit_code = int(exit_code) if exit_code is not None else None
        except (TypeError, ValueError):
            exit_code = None
        if exit_code not in _ENV_EXIT_CODES:
            continue

        if max_age_s is not None:
            try:
                age = now_ts - src.stat().st_mtime
            except OSError:
                age = 0.0
            if age > max_age_s:
                continue

        attempts = int(data.get("attempts", 0) or 0)
        if attempts >= cap:
            continue

        resume_spec = _resume_spec_for(data)
        if resume_spec is not None:
            _rewrite_args_for_resume(data, resume_spec)
        reason = f"env_exit (exit={exit_code}; requeued)"
        if _requeue_to_pending(data, src, pending_dir, reason=reason):
            requeued += 1

    return requeued


def sweep_transient_failures(
    *,
    jobs_dir: Optional[Path] = None,
    max_age_s: Optional[int] = 3 * 86400,
) -> int:
    """Varre ``failed/`` e re-enfileira falhas TRANSITORIAS de DP (Midia ausente,
    fila afogada, timeout, connection refused).

    O worker so requeue de ``running/`` no instante da falha. Se o classificador
    nao casou (ex.: "dp afogada" vs "dp afogado"), o job fica em failed/ pra
    sempre — foi o que aconteceu com When Nations End em 2026-08-24. Este sweep
    e a rede: boot do worker + ``--sweep``. Resume via ``--from-spec`` quando
    o run ja tem spec.json. Respeita ``retry_attempts_cap()`` e ``max_age_s``."""
    root = _jobs_dir(jobs_dir)
    failed_dir = root / "failed"
    pending_dir = root / "pending"

    try:
        entries = os.listdir(failed_dir)
    except FileNotFoundError:
        return 0

    requeued = 0
    now_ts = time.time()
    cap = retry_attempts_cap()

    for fname in entries:
        if not fname.endswith(".json"):
            continue
        src = failed_dir / fname
        data = _read_json(src)
        if data is None:
            continue
        if not is_transient_error(data.get("error")):
            continue

        if max_age_s is not None:
            try:
                age = now_ts - src.stat().st_mtime
            except OSError:
                age = 0.0
            if age > max_age_s:
                continue

        attempts = int(data.get("attempts", 0) or 0)
        if attempts >= cap:
            continue

        resume_spec = _resume_spec_for(data)
        if resume_spec is not None:
            _rewrite_args_for_resume(data, resume_spec)
        reason = "transient (requeued from failed/)"
        if _requeue_to_pending(data, src, pending_dir, reason=reason):
            requeued += 1

    return requeued


# ---------------------------------------------------------------------------
# Tiny CLI for manual smoke testing.
# ---------------------------------------------------------------------------


def _main(argv: Optional[List[str]] = None) -> int:  # pragma: no cover - manual tool
    import argparse

    parser = argparse.ArgumentParser(prog="auto_channel.job_queue")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_counts = sub.add_parser("counts", help="print counts per state")
    p_counts.add_argument("--jobs-dir", default=None)

    p_list = sub.add_parser("list", help="list jobs in a state")
    p_list.add_argument("state", choices=["pending", "running", "done", "failed"])
    p_list.add_argument("--jobs-dir", default=None)
    p_list.add_argument("--limit", type=int, default=20)

    p_clean = sub.add_parser("cleanup", help="recover stale running jobs")
    p_clean.add_argument("--jobs-dir", default=None)
    p_clean.add_argument("--max-age-s", type=int, default=86400)

    args = parser.parse_args(argv)
    jdir = Path(args.jobs_dir) if getattr(args, "jobs_dir", None) else None

    if args.cmd == "counts":
        print(json.dumps(counts(jobs_dir=jdir), indent=2))
        return 0
    if args.cmd == "list":
        if args.state == "pending":
            data = list_pending(jobs_dir=jdir)
        elif args.state == "running":
            data = list_running(jobs_dir=jdir)
        elif args.state == "done":
            data = list_done(limit=args.limit, jobs_dir=jdir)
        else:
            data = list_failed(limit=args.limit, jobs_dir=jdir)
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "cleanup":
        n = cleanup_stale(jobs_dir=jdir, max_age_s=args.max_age_s)
        print(f"recovered={n}")
        return 0
    return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main(sys.argv[1:]))
