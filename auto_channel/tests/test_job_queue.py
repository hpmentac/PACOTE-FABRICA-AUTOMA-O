"""Tests for auto_channel.job_queue — file-based job queue primitives.

Cover enqueue / atomic claim / complete / fail / list ordering / cleanup.
All tests use tmp_path as jobs_dir; never touch the real auto_channel/jobs/.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from auto_channel import job_queue
from auto_channel.worker import Worker


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _write_script(tmp_path: Path, name: str = "roteiro.txt") -> str:
    """enqueue may validate script_file existence — write a real file."""
    p = tmp_path / name
    p.write_text("texto qualquer\n", encoding="utf-8")
    return str(p)


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _find_one(folder: Path) -> Path:
    files = [p for p in folder.iterdir() if p.suffix == ".json"]
    assert len(files) == 1, f"expected exactly 1 json in {folder}, got {files}"
    return files[0]


# ---------------------------------------------------------------------------
# 1. enqueue
# ---------------------------------------------------------------------------

def test_enqueue_creates_pending_json(tmp_path):
    script = _write_script(tmp_path)
    job_id = job_queue.enqueue(
        channel="fatos_mecanicos",
        script_file=script,
        priority=0,
        jobs_dir=tmp_path / "jobs",
    )

    assert isinstance(job_id, str) and job_id
    pending_dir = tmp_path / "jobs" / "pending"
    assert pending_dir.exists()

    f = _find_one(pending_dir)
    # job_id deve estar contido no nome (pode ter prefixo de priority)
    assert job_id in f.name

    data = _load_json(f)
    for key in ("job_id", "channel", "script_file", "priority", "enqueued_at", "state"):
        assert key in data, f"missing field {key} in pending json"
    assert data["job_id"] == job_id
    assert data["channel"] == "fatos_mecanicos"
    assert data["script_file"] == script
    assert data["priority"] == 0
    assert data["state"] == "pending"
    # enqueued_at deve terminar com Z (UTC ISO)
    assert data["enqueued_at"].endswith("Z")


# ---------------------------------------------------------------------------
# 2. claim_next moves pending → running
# ---------------------------------------------------------------------------

def test_claim_next_moves_to_running(tmp_path):
    script = _write_script(tmp_path)
    jobs_dir = tmp_path / "jobs"
    job_id = job_queue.enqueue(
        channel="fatos_mecanicos",
        script_file=script,
        jobs_dir=jobs_dir,
    )

    job = job_queue.claim_next(worker_id="w1", jobs_dir=jobs_dir)
    assert job is not None
    assert job["job_id"] == job_id
    assert job["state"] == "running"
    assert job["worker_id"] == "w1"
    assert "worker_pid" in job and isinstance(job["worker_pid"], int)
    assert "started_at" in job and job["started_at"].endswith("Z")

    pending_dir = jobs_dir / "pending"
    running_dir = jobs_dir / "running"
    # pending vazio (de jsons)
    assert [p for p in pending_dir.iterdir() if p.suffix == ".json"] == []
    # running tem 1
    assert len([p for p in running_dir.iterdir() if p.suffix == ".json"]) == 1

    # arquivo em running deve ter o estado atualizado também
    running_file = _find_one(running_dir)
    on_disk = _load_json(running_file)
    assert on_disk["state"] == "running"
    assert on_disk["worker_id"] == "w1"


# ---------------------------------------------------------------------------
# 3. atomic claim — 2 threads, never the same job twice
# ---------------------------------------------------------------------------

def test_claim_next_atomic_no_double_claim(tmp_path):
    """Dois claims concorrentes sobre 1 job pendente: nunca dão o MESMO job_id.
    Idealmente um vence e o outro retorna None — mas o invariante real é
    nao-duplicacao. Simulamos concorrência com barreira de threads.
    """
    script = _write_script(tmp_path)
    jobs_dir = tmp_path / "jobs"
    job_id = job_queue.enqueue(
        channel="fatos_mecanicos",
        script_file=script,
        jobs_dir=jobs_dir,
    )

    results: list = []
    results_lock = threading.Lock()
    barrier = threading.Barrier(2)

    def claimer(worker_id: str):
        # sincroniza os dois threads no mesmo instante
        barrier.wait()
        # roda várias tentativas curtas pra maximizar a corrida
        got = job_queue.claim_next(worker_id=worker_id, jobs_dir=jobs_dir)
        with results_lock:
            results.append((worker_id, got))

    t1 = threading.Thread(target=claimer, args=("wA",))
    t2 = threading.Thread(target=claimer, args=("wB",))
    t1.start(); t2.start()
    t1.join(); t2.join()

    assert len(results) == 2
    claimed_ids = [r[1]["job_id"] for r in results if r[1] is not None]
    # exatamente 1 worker pode ter ganho o único job
    assert len(claimed_ids) == 1, f"expected exactly one winner, got {claimed_ids}"
    assert claimed_ids[0] == job_id

    # E o JSON no disco confere com o vencedor
    running_dir = jobs_dir / "running"
    files = [p for p in running_dir.iterdir() if p.suffix == ".json"]
    assert len(files) == 1
    winner = next(r for r in results if r[1] is not None)
    assert _load_json(files[0])["worker_id"] == winner[0]


# ---------------------------------------------------------------------------
# 4. complete moves to done
# ---------------------------------------------------------------------------

def test_complete_moves_to_done(tmp_path):
    script = _write_script(tmp_path)
    jobs_dir = tmp_path / "jobs"
    job_queue.enqueue(channel="fatos_mecanicos", script_file=script, jobs_dir=jobs_dir)
    job = job_queue.claim_next(worker_id="w1", jobs_dir=jobs_dir)
    assert job is not None

    video_path = str(tmp_path / "runs" / "x" / "video.mp4")
    job_queue.complete(
        job,
        video_path=video_path,
        duration_s=4860.0,
        jobs_dir=jobs_dir,
    )

    running_dir = jobs_dir / "running"
    done_dir = jobs_dir / "done"
    assert [p for p in running_dir.iterdir() if p.suffix == ".json"] == []
    files = [p for p in done_dir.iterdir() if p.suffix == ".json"]
    assert len(files) == 1
    data = _load_json(files[0])
    assert data["state"] == "done"
    assert data["video_path"] == video_path
    assert data["duration_s"] == 4860.0
    assert "finished_at" in data and data["finished_at"].endswith("Z")


# ---------------------------------------------------------------------------
# 5. fail moves to failed
# ---------------------------------------------------------------------------

def test_fail_moves_to_failed(tmp_path):
    script = _write_script(tmp_path)
    jobs_dir = tmp_path / "jobs"
    job_queue.enqueue(channel="fatos_mecanicos", script_file=script, jobs_dir=jobs_dir)
    job = job_queue.claim_next(worker_id="w1", jobs_dir=jobs_dir)
    assert job is not None

    job_queue.fail(
        job,
        error="DPError: timeout 1800s on Veo job xyz",
        exit_code=7,
        duration_s=312.0,
        jobs_dir=jobs_dir,
    )

    running_dir = jobs_dir / "running"
    failed_dir = jobs_dir / "failed"
    assert [p for p in running_dir.iterdir() if p.suffix == ".json"] == []
    files = [p for p in failed_dir.iterdir() if p.suffix == ".json"]
    assert len(files) == 1
    data = _load_json(files[0])
    assert data["state"] == "failed"
    assert "DPError" in data["error"]
    assert data["exit_code"] == 7
    assert data["duration_s"] == 312.0
    assert "finished_at" in data and data["finished_at"].endswith("Z")


# ---------------------------------------------------------------------------
# 6. list_pending: priority ordering (high priority first)
# ---------------------------------------------------------------------------

def test_list_pending_order(tmp_path):
    script = _write_script(tmp_path)
    jobs_dir = tmp_path / "jobs"

    # enqueue em ordem aleatória de prioridade
    id_low = job_queue.enqueue(
        channel="ch", script_file=script, priority=0, jobs_dir=jobs_dir
    )
    # pequena pausa pra timestamps de enqueued_at não colidirem no nome
    time.sleep(0.01)
    id_high = job_queue.enqueue(
        channel="ch", script_file=script, priority=10, jobs_dir=jobs_dir
    )
    time.sleep(0.01)
    id_mid = job_queue.enqueue(
        channel="ch", script_file=script, priority=5, jobs_dir=jobs_dir
    )

    pending = job_queue.list_pending(jobs_dir=jobs_dir)
    assert len(pending) == 3
    order = [p["job_id"] for p in pending]
    # priority alta vem antes
    assert order[0] == id_high, f"high priority must come first, got {order}"
    assert order[1] == id_mid
    assert order[2] == id_low

    # claim_next também deve respeitar a prioridade
    claimed = job_queue.claim_next(worker_id="w1", jobs_dir=jobs_dir)
    assert claimed is not None
    assert claimed["job_id"] == id_high


# ---------------------------------------------------------------------------
# 7. claim_next em fila vazia
# ---------------------------------------------------------------------------

def test_claim_next_empty_returns_none(tmp_path):
    jobs_dir = tmp_path / "jobs"
    # nem precisa enqueue, queue vazia
    got = job_queue.claim_next(worker_id="w1", jobs_dir=jobs_dir)
    assert got is None


# ---------------------------------------------------------------------------
# 8. cleanup_stale — PID morto em running/ vira failed (ou pending)
# ---------------------------------------------------------------------------

def test_cleanup_stale_marks_dead_pid(tmp_path):
    """Escreve manualmente um running/<id>.json com PID inexistente (99999)
    e velho o suficiente; cleanup_stale deve recuperar.

    A spec descreve dois comportamentos possíveis para PID morto: volta pra
    pending/, ou vai pra failed/ com motivo. Aceitamos qualquer um — o
    invariante é: NÃO fica preso em running/ e o caller recebe count >= 1.
    """
    jobs_dir = tmp_path / "jobs"
    running_dir = jobs_dir / "running"
    running_dir.mkdir(parents=True)
    # garante que pending/done/failed existem pra simplificar o code path
    (jobs_dir / "pending").mkdir(exist_ok=True)
    (jobs_dir / "done").mkdir(exist_ok=True)
    (jobs_dir / "failed").mkdir(exist_ok=True)
    (jobs_dir / "logs").mkdir(exist_ok=True)

    job_id = "20200101-000000-stale-deadx1"
    stale = {
        "job_id": job_id,
        "channel": "ch",
        "script_file": str(tmp_path / "roteiro.txt"),
        "args": [],
        "priority": 0,
        "enqueued_at": "2020-01-01T00:00:00Z",
        "state": "running",
        "worker_id": "wDEAD",
        "worker_pid": 99999,  # PID que não existe
        "started_at": "2020-01-01T00:00:00Z",
        "log_file": f"jobs/logs/{job_id}.log",
    }
    fname = f"00-{job_id}.json"
    (running_dir / fname).write_text(json.dumps(stale), encoding="utf-8")

    # max_age_s baixo pra garantir que o timestamp de 2020 seja considerado velho
    recovered = job_queue.cleanup_stale(jobs_dir=jobs_dir, max_age_s=60)
    assert recovered >= 1, "cleanup_stale should recover at least 1 dead job"

    # nada sobrou em running
    leftovers = [p for p in running_dir.iterdir() if p.suffix == ".json"]
    assert leftovers == [], f"running/ should be empty after cleanup, got {leftovers}"

    # foi pra failed/ ou pra pending/ — qualquer um é aceitável
    failed_files = list((jobs_dir / "failed").glob("*.json"))
    pending_files = list((jobs_dir / "pending").glob("*.json"))
    total = len(failed_files) + len(pending_files)
    assert total >= 1, "recovered job must land in failed/ or pending/"

    # se foi pra failed/, deve ter campo error mencionando worker morto
    if failed_files:
        data = _load_json(failed_files[0])
        assert data["job_id"] == job_id
        err = (data.get("error") or "").lower()
        # tolerante: aceita várias formulações
        assert any(k in err for k in ("dead", "stale", "worker", "pid", "interrupt")), (
            f"failed.error should mention worker death, got: {data.get('error')!r}"
        )
    elif pending_files:
        data = _load_json(pending_files[0])
        assert data["job_id"] == job_id
        # se voltou pra pending, campos de runtime devem ter sido limpos
        assert data["state"] == "pending"
        assert "worker_pid" not in data or data.get("worker_pid") is None


# ===========================================================================
# Title-mode tests (pós-fix)
#
# Cobrem o novo contrato:
#   - enqueue aceita script_file vazio SE args tem --title (gerar via IA)
#   - enqueue rejeita script_file vazio SEM --title (fallback antigo)
#   - worker._run_job NÃO injeta --script-file quando args tem --title
#   - worker._run_job ignora script_file = "<title:...>" (placeholder)
#   - worker._run_job injeta --script-file normalmente quando real e sem --title
# ===========================================================================


def _make_running_job(
    *,
    channel: str = "fatos_mecanicos",
    script_file: str = "",
    args: list | None = None,
    log_file: str | None = None,
) -> dict:
    """Monta um job no estado pós-claim (worker._run_job recebe um dict assim)."""
    return {
        "job_id": "20260609-120000-fm-abc123",
        "channel": channel,
        "script_file": script_file,
        "args": list(args or []),
        "priority": 0,
        "enqueued_at": "2026-06-09T12:00:00Z",
        "state": "running",
        "worker_id": "wT",
        "worker_pid": 12345,
        "started_at": "2026-06-09T12:00:01Z",
        "log_file": log_file or "ignored.log",
    }


class _FakePopen:
    """Stand-in para subprocess.Popen que satisfaz o contrato usado em _run_job:
    - wait(timeout=...) retorna 0 (succeso); nunca dispara TimeoutExpired
    - poll() retorna 0
    - send_signal/terminate/kill são no-op
    """

    def __init__(self, cmd, *args, **kwargs):  # noqa: D401, ANN001
        self.cmd = cmd
        self.args_seen = args
        self.kwargs_seen = kwargs
        self.returncode = 0

    def wait(self, timeout=None):  # noqa: ARG002
        return 0

    def poll(self):
        return 0

    def send_signal(self, sig):  # noqa: ARG002
        return None

    def terminate(self):
        return None

    def kill(self):
        return None


# ---------------------------------------------------------------------------
# 9. enqueue: aceita script_file vazio quando args tem --title
# ---------------------------------------------------------------------------


def test_enqueue_accepts_empty_script_file_when_args_has_title(tmp_path):
    """No modo 'gerar via IA', script_file pode vir vazio se args contém --title."""
    jobs_dir = tmp_path / "jobs"
    job_id = job_queue.enqueue(
        channel="fatos_mecanicos",
        script_file="",
        args=["--title", "Por que caminhões usam diesel"],
        jobs_dir=jobs_dir,
    )
    assert isinstance(job_id, str) and job_id

    pending_dir = jobs_dir / "pending"
    f = _find_one(pending_dir)
    data = _load_json(f)
    assert data["state"] == "pending"
    assert data["script_file"] == ""
    assert "--title" in data["args"]
    assert "Por que caminhões usam diesel" in data["args"]


# ---------------------------------------------------------------------------
# 10. enqueue: rejeita script_file vazio sem --title em args
# ---------------------------------------------------------------------------


def test_enqueue_rejects_empty_script_file_without_title_in_args(tmp_path):
    """Sem roteiro e sem --title: o job não tem como rodar, deve dar ValueError."""
    jobs_dir = tmp_path / "jobs"
    with pytest.raises(ValueError) as excinfo:
        job_queue.enqueue(
            channel="fatos_mecanicos",
            script_file="",
            args=["--no-flow"],  # args quaisquer, mas SEM --title
            jobs_dir=jobs_dir,
        )
    # mensagem deve apontar pra script_file ou --title
    msg = str(excinfo.value).lower()
    assert "script_file" in msg or "--title" in msg or "title" in msg

    # nenhum arquivo foi escrito em pending/
    pending_dir = jobs_dir / "pending"
    if pending_dir.exists():
        leftovers = [p for p in pending_dir.iterdir() if p.suffix == ".json"]
        assert leftovers == [], f"nada deveria ter sido escrito em pending/, got {leftovers}"


# ---------------------------------------------------------------------------
# 11. worker._run_job: NÃO injeta --script-file quando args tem --title
# ---------------------------------------------------------------------------


def test_worker_cmd_skips_script_file_when_args_has_title(tmp_path, monkeypatch):
    """Quando args contém --title, o comando montado NÃO deve incluir --script-file
    (mesmo que o campo script_file esteja preenchido com algo)."""
    log_path = tmp_path / "job.log"
    job = _make_running_job(
        channel="fatos_mecanicos",
        script_file="roteiro_qualquer.txt",  # presente, mas deve ser ignorado
        args=["--title", "O que é um turbo compound", "--no-flow"],
        log_file=str(log_path),
    )

    captured = {}

    def fake_popen(cmd, *args, **kwargs):
        captured["cmd"] = list(cmd)
        captured["kwargs"] = kwargs
        return _FakePopen(cmd, *args, **kwargs)

    worker = Worker(worker_id="wT", jobs_dir=tmp_path / "jobs", poll_interval=0.01)

    # Não queremos que complete() escreva em disco / mexa em jobs_dir aqui.
    monkeypatch.setattr(job_queue, "complete", lambda *a, **kw: None)

    with patch("auto_channel.worker.subprocess.Popen", side_effect=fake_popen):
        worker._run_job(job)

    cmd = captured["cmd"]
    # estrutura básica
    assert cmd[0:5] == [
        __import__("sys").executable,
        "-u",
        "-m",
        "auto_channel.run",
        "--channel",
    ]
    assert "--channel" in cmd
    # invariante chave: --script-file NÃO deve estar no argv
    assert "--script-file" not in cmd, f"argv não deveria ter --script-file, got {cmd}"
    # --title deve estar (passado via extra_args)
    assert "--title" in cmd
    # canal correto
    idx = cmd.index("--channel")
    assert cmd[idx + 1] == "fatos_mecanicos"


# ---------------------------------------------------------------------------
# 12. worker._run_job: ignora script_file = "<title:foo>" (placeholder)
# ---------------------------------------------------------------------------


def test_worker_cmd_skips_script_file_when_placeholder(tmp_path, monkeypatch):
    """Quando script_file é um placeholder ('<title:...>'), NÃO deve virar argv.
    O placeholder é gerado por UIs antigas que enfiam o título no campo
    script_file por compatibilidade; o worker precisa filtrar."""
    log_path = tmp_path / "job.log"
    job = _make_running_job(
        channel="fatos_mecanicos",
        script_file="<title:Por que caminhões usam diesel>",
        args=["--title", "Por que caminhões usam diesel"],
        log_file=str(log_path),
    )

    captured = {}

    def fake_popen(cmd, *args, **kwargs):
        captured["cmd"] = list(cmd)
        return _FakePopen(cmd, *args, **kwargs)

    worker = Worker(worker_id="wT", jobs_dir=tmp_path / "jobs", poll_interval=0.01)
    monkeypatch.setattr(job_queue, "complete", lambda *a, **kw: None)

    with patch("auto_channel.worker.subprocess.Popen", side_effect=fake_popen):
        worker._run_job(job)

    cmd = captured["cmd"]
    assert "--script-file" not in cmd, f"placeholder '<title:...>' não deveria virar --script-file, got {cmd}"
    # E o placeholder propriamente dito NUNCA pode estar no argv
    assert not any(str(arg).startswith("<title:") for arg in cmd), (
        f"placeholder vazou pro argv: {cmd}"
    )
    # --title (real) precisa estar
    assert "--title" in cmd


# ---------------------------------------------------------------------------
# 13. worker._run_job: usa --script-file quando script_file é real e args sem --title
# ---------------------------------------------------------------------------


def test_worker_cmd_uses_script_file_when_real(tmp_path, monkeypatch):
    """Caminho clássico: script_file aponta pra .txt real e args NÃO tem --title.
    O argv DEVE conter --script-file <path>."""
    script_path = str(tmp_path / "roteiro.txt")
    log_path = tmp_path / "job.log"
    job = _make_running_job(
        channel="fatos_mecanicos",
        script_file=script_path,
        args=["--no-flow"],  # extras quaisquer, sem --title
        log_file=str(log_path),
    )

    captured = {}

    def fake_popen(cmd, *args, **kwargs):
        captured["cmd"] = list(cmd)
        return _FakePopen(cmd, *args, **kwargs)

    worker = Worker(worker_id="wT", jobs_dir=tmp_path / "jobs", poll_interval=0.01)
    monkeypatch.setattr(job_queue, "complete", lambda *a, **kw: None)

    with patch("auto_channel.worker.subprocess.Popen", side_effect=fake_popen):
        worker._run_job(job)

    cmd = captured["cmd"]
    # --script-file deve estar presente e apontar pro path
    assert "--script-file" in cmd, f"argv deveria ter --script-file, got {cmd}"
    idx = cmd.index("--script-file")
    assert cmd[idx + 1] == script_path
    # extras preservados
    assert "--no-flow" in cmd
    # --title NÃO deve estar
    assert "--title" not in cmd


def test_cleanup_stale_uses_tmp_pid_when_json_lacks_it(tmp_path):
    """Windows: replace do claim falhou, .json ficou sem worker_pid mas o .tmp
    tem o PID vivo. cleanup_stale NAO pode requeuear (duplicava o job)."""
    jobs_dir = tmp_path / "jobs"
    for d in ("running", "pending", "done", "failed", "logs"):
        (jobs_dir / d).mkdir(parents=True)
    fname = "99-20200101-000000-ch-alive1.json"
    base = {"job_id": "20200101-000000-ch-alive1", "channel": "ch",
            "script_file": "x.txt", "args": [], "state": "pending"}
    (jobs_dir / "running" / fname).write_text(json.dumps(base), encoding="utf-8")
    live = dict(base, state="running", worker_pid=os.getpid(),
                started_at=job_queue._now_iso())
    (jobs_dir / "running" / (fname + ".tmp")).write_text(json.dumps(live), encoding="utf-8")

    assert job_queue.cleanup_stale(jobs_dir=jobs_dir) == 0
    assert (jobs_dir / "running" / fname).exists()
