"""Testes da Frente 1 (confiabilidade): auto-resume de falhas de AMBIENTE
(logoff/sleep no meio do run), requeue de falha TRANSITORIA de DP e anti-sleep.

Todos usam tmp_path — nunca tocam DP, rede, ou a fila real.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from auto_channel import job_queue, worker


# ------------------------------------------------------------------ helpers
ENV_EXIT = 3221226091  # 0xC000026B — logoff no meio do run (caso real de 15/jun)


def _mk_failed_job(
    tmp_path: Path,
    *,
    exit_code: int | None = ENV_EXIT,
    attempts: int = 0,
    args: list[str] | None = None,
    script_file: str = "",
    with_run_dir: bool = True,
    with_spec: bool = True,
    old: bool = False,
) -> tuple[str, Path]:
    """Cria um job em failed/ com log apontando (ou nao) pra um run com spec."""
    root = tmp_path / "jobs"
    for sub in ("pending", "running", "done", "failed", "logs"):
        (root / sub).mkdir(parents=True, exist_ok=True)

    job_id = f"20260704-000000-x-{attempts}{exit_code or 0}"
    log_path = root / "logs" / f"{job_id}.log"

    run_dir = tmp_path / "runs" / "20260704_000000_video_teste"
    if with_run_dir:
        run_dir.mkdir(parents=True, exist_ok=True)
        if with_spec:
            (run_dir / "spec.json").write_text("{}", encoding="utf-8")
        log_path.write_text(
            f"[1/5] Gerando roteiro...\n  Titulo: X\n  Run dir: {run_dir}\n[2/5] TTS...\n",
            encoding="utf-8",
        )
    else:
        log_path.write_text("[1/5] comecou e morreu cedo\n", encoding="utf-8")

    data = {
        "job_id": job_id,
        "channel": "ecosdasenzala",
        "script_file": script_file,
        "args": list(args or ["--title", "A Escrava X"]),
        "priority": 0,
        "state": "failed",
        "attempts": attempts,
        "exit_code": exit_code,
        "error": f"run.py exit={exit_code}",
        "log_file": str(log_path.as_posix()),
    }
    fpath = root / "failed" / f"99-{job_id}.json"
    fpath.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    if old:
        stamp = time.time() - 10 * 86400  # 10 dias atras (> limite de 3 dias)
        os.utime(fpath, (stamp, stamp))
    return job_id, root


# ------------------------------------------------- sweep_environment_failures
def test_sweep_requeues_env_exit_as_from_spec(tmp_path, monkeypatch):
    monkeypatch.delenv("AUTO_CHANNEL_RETRY_ATTEMPTS", raising=False)
    job_id, root = _mk_failed_job(tmp_path)

    n = job_queue.sweep_environment_failures(jobs_dir=root)
    assert n == 1
    assert not list((root / "failed").glob("*.json"))
    pending = job_queue.list_pending(jobs_dir=root)
    assert len(pending) == 1
    job = pending[0]
    # Vira resume idempotente: --from-spec, sem --title, script_file limpo.
    assert "--from-spec" in job["args"]
    assert "--title" not in job["args"]
    assert job["script_file"] == ""
    assert job["attempts"] == 1
    assert job["state"] == "pending"
    spec_arg = job["args"][job["args"].index("--from-spec") + 1]
    assert spec_arg.endswith("spec.json")


def test_sweep_ignores_non_env_exit(tmp_path):
    _, root = _mk_failed_job(tmp_path, exit_code=1)
    assert job_queue.sweep_environment_failures(jobs_dir=root) == 0
    assert len(list((root / "failed").glob("*.json"))) == 1


def test_sweep_without_spec_requeues_raw_args(tmp_path):
    """Morreu antes de salvar spec.json -> requeue com os args originais."""
    _, root = _mk_failed_job(tmp_path, with_spec=False)
    assert job_queue.sweep_environment_failures(jobs_dir=root) == 1
    job = job_queue.list_pending(jobs_dir=root)[0]
    assert "--from-spec" not in job["args"]
    assert "--title" in job["args"]


def test_sweep_respects_attempts_cap(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTO_CHANNEL_RETRY_ATTEMPTS", "2")
    _, root = _mk_failed_job(tmp_path, attempts=2)
    assert job_queue.sweep_environment_failures(jobs_dir=root) == 0
    assert len(list((root / "failed").glob("*.json"))) == 1


def test_sweep_age_guard_skips_old_failures(tmp_path):
    _, root = _mk_failed_job(tmp_path, old=True)
    assert job_queue.sweep_environment_failures(jobs_dir=root) == 0
    # --sweep-all (max_age_s=None) pega mesmo as antigas.
    assert job_queue.sweep_environment_failures(jobs_dir=root, max_age_s=None) == 1


def test_retry_attempts_cap_env_and_clamp(monkeypatch):
    monkeypatch.delenv("AUTO_CHANNEL_RETRY_ATTEMPTS", raising=False)
    assert job_queue.retry_attempts_cap() == 2
    monkeypatch.setenv("AUTO_CHANNEL_RETRY_ATTEMPTS", "0")
    assert job_queue.retry_attempts_cap() == 0      # desliga
    monkeypatch.setenv("AUTO_CHANNEL_RETRY_ATTEMPTS", "99")
    assert job_queue.retry_attempts_cap() == 5      # teto
    monkeypatch.setenv("AUTO_CHANNEL_RETRY_ATTEMPTS", "lixo")
    assert job_queue.retry_attempts_cap() == 2      # fallback


# ------------------------------------------------------------ transient error
@pytest.mark.parametrize(
    "msg",
    [
        "DPError: StallGuard abortou a onda (DP afogado)",
        "TimeoutError: image poll timed out after 600s",
        "urllib.error.URLError: [WinError 10061] connection refused",
        "HTTP 503 overloaded",
    ],
)
def test_is_transient_error_positive(msg):
    assert job_queue.is_transient_error(msg) is True


@pytest.mark.parametrize(
    "msg",
    ["ValueError: roteiro passa de 100k chars", "KeyError: 'style_card'", "", None],
)
def test_is_transient_error_negative(msg):
    assert job_queue.is_transient_error(msg) is False


# ------------------------------------------------------------ requeue_running
def test_requeue_running_transient_converts_to_from_spec(tmp_path, monkeypatch):
    monkeypatch.delenv("AUTO_CHANNEL_RETRY_ATTEMPTS", raising=False)
    root = tmp_path / "jobs"
    script = tmp_path / "roteiro.txt"
    script.write_text("texto\n", encoding="utf-8")
    job_queue.enqueue(channel="x", script_file=str(script), jobs_dir=root)
    job = job_queue.claim_next("w1", jobs_dir=root)
    assert job is not None

    # Simula um run que ja salvou spec.json antes de falhar transitorio.
    run_dir = tmp_path / "runs" / "20260704_000001_x"
    run_dir.mkdir(parents=True)
    (run_dir / "spec.json").write_text("{}", encoding="utf-8")
    Path(job["log_file"]).parent.mkdir(parents=True, exist_ok=True)
    Path(job["log_file"]).write_text(f"  Run dir: {run_dir}\n", encoding="utf-8")

    ok = job_queue.requeue_running(job, reason="transient (teste)", jobs_dir=root)
    assert ok is True
    assert not list((root / "running").glob("*.json"))
    requeued = job_queue.list_pending(jobs_dir=root)[0]
    assert "--from-spec" in requeued["args"]
    assert requeued["script_file"] == ""
    assert requeued["attempts"] == 1
    assert requeued["last_error"].startswith("transient")


def test_requeue_running_respects_cap(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTO_CHANNEL_RETRY_ATTEMPTS", "1")
    root = tmp_path / "jobs"
    script = tmp_path / "roteiro.txt"
    script.write_text("texto\n", encoding="utf-8")
    job_queue.enqueue(channel="x", script_file=str(script), jobs_dir=root)
    job = job_queue.claim_next("w1", jobs_dir=root)
    job["attempts"] = 1  # ja re-tentou 1x
    assert job_queue.requeue_running(job, reason="transient", jobs_dir=root) is False


# --------------------------------------------------------- parse_run_dir_from_log
def test_parse_run_dir_takes_last_occurrence(tmp_path):
    log = tmp_path / "j.log"
    log.write_text(
        "  Run dir: D:\\antigo\\run1\nfalhou, retomando\n  Run dir: D:\\novo\\run2\n",
        encoding="utf-8",
    )
    assert job_queue.parse_run_dir_from_log(str(log)) == Path("D:\\novo\\run2")
    assert job_queue.parse_run_dir_from_log(None) is None
    assert job_queue.parse_run_dir_from_log(str(tmp_path / "nao_existe.log")) is None


# ------------------------------------------------------------------ anti-sleep
def test_set_keep_awake_is_safe_noop_off_windows():
    # Em POSIX e no-op; em Windows chama SetThreadExecutionState. Nunca levanta.
    assert worker._set_keep_awake(True) is None
    assert worker._set_keep_awake(False) is None


# ------------------------------------------------------------------ --sweep CLI
def test_worker_sweep_mode_one_shot(tmp_path, capsys):
    _, root = _mk_failed_job(tmp_path)
    rc = worker.main(["--id", "sweep", "--jobs-dir", str(root), "--sweep"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "re-enfileiradas=1" in out
    assert len(job_queue.list_pending(jobs_dir=root)) == 1
