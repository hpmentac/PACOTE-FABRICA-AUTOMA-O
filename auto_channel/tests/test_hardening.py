"""Testes dos fixes de robustez pos-incidente (workers/flood, pausa, requeue,
kill-tree, claude retry permanente, dedup/validacao de roteiro, broll, save_spec).

Todos usam tmp_path/mocks — nunca tocam DP, rede, ou a fila real.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from auto_channel import broll, claude_api, job_queue, script_writer
from auto_channel.claude_api import ClaudeApiPermanentError, run_claude_json
from auto_channel.schemas import VideoSpec, save_spec


# --------------------------------------------------------------- worker fan-out
def test_safe_worker_count_default_one(monkeypatch):
    monkeypatch.delenv("AUTO_CHANNEL_WORKERS", raising=False)
    assert job_queue.safe_worker_count() == 1
    assert job_queue.configured_worker_ids() == ["w1"]


def test_safe_worker_count_env_and_clamp(monkeypatch):
    monkeypatch.setenv("AUTO_CHANNEL_WORKERS", "3")
    assert job_queue.safe_worker_count() == 3
    assert job_queue.configured_worker_ids() == ["w1", "w2", "w3"]
    monkeypatch.setenv("AUTO_CHANNEL_WORKERS", "99")
    assert job_queue.safe_worker_count() == 8       # teto 8
    monkeypatch.setenv("AUTO_CHANNEL_WORKERS", "lixo")
    assert job_queue.safe_worker_count() == 1       # fallback


def test_kill_proc_tree_none_is_noop():
    assert job_queue.kill_proc_tree(None) is None
    assert job_queue.kill_proc_tree(0) is None


# --------------------------------------------------------------- pause flag
def test_is_paused_reflects_flag(tmp_path):
    assert job_queue.is_paused(jobs_dir=tmp_path) is False
    job_queue.pause_flag_path(jobs_dir=tmp_path).write_text("paused\n", encoding="utf-8")
    assert job_queue.is_paused(jobs_dir=tmp_path) is True


# --------------------------------------------------------------- requeue de orfaos
def _enqueue_and_claim(tmp_path: Path):
    script = tmp_path / "roteiro.txt"
    script.write_text("texto\n", encoding="utf-8")
    job_queue.enqueue(channel="x", script_file=str(script), jobs_dir=tmp_path)
    job = job_queue.claim_next("w1", jobs_dir=tmp_path)
    assert job is not None
    return job


def _kill_running_pid(tmp_path: Path):
    """Marca o job em running/ com um PID morto (started_at fica recente do claim)."""
    running = list((tmp_path / "running").glob("*.json"))[0]
    data = json.loads(running.read_text(encoding="utf-8"))
    data["worker_pid"] = 999999999  # PID inexistente
    running.write_text(json.dumps(data), encoding="utf-8")


def test_cleanup_stale_requeues_dead_orphan_then_fails_at_cap(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTO_CHANNEL_MAX_ATTEMPTS", "1")
    _enqueue_and_claim(tmp_path)
    _kill_running_pid(tmp_path)

    # 1a recuperacao: worker morto + recente -> REQUEUE pra pending com attempts=1
    assert job_queue.cleanup_stale(jobs_dir=tmp_path) == 1
    pend = list((tmp_path / "pending").glob("*.json"))
    assert len(pend) == 1
    assert json.loads(pend[0].read_text(encoding="utf-8"))["attempts"] == 1
    assert list((tmp_path / "running").glob("*.json")) == []

    # re-claim, mata de novo: agora esgota o cap (1) -> vai pra failed/
    job_queue.claim_next("w1", jobs_dir=tmp_path)
    _kill_running_pid(tmp_path)
    job_queue.cleanup_stale(jobs_dir=tmp_path)
    failed = list((tmp_path / "failed").glob("*.json"))
    assert len(failed) == 1
    assert "worker_dead" in (json.loads(failed[0].read_text(encoding="utf-8")).get("error") or "")


def test_cleanup_stale_no_requeue_when_attempts_zero(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTO_CHANNEL_MAX_ATTEMPTS", "0")
    _enqueue_and_claim(tmp_path)
    _kill_running_pid(tmp_path)
    job_queue.cleanup_stale(jobs_dir=tmp_path)
    # max_attempts=0 -> comportamento antigo: dead orphan vai direto pra failed/
    assert len(list((tmp_path / "failed").glob("*.json"))) == 1
    assert list((tmp_path / "pending").glob("*.json")) == []


# --------------------------------------------------------------- annotate_running
def test_annotate_running_writes_run_pid(tmp_path):
    job = _enqueue_and_claim(tmp_path)
    job_queue.annotate_running(job, jobs_dir=tmp_path, run_pid=4242)
    running = list((tmp_path / "running").glob("*.json"))[0]
    assert json.loads(running.read_text(encoding="utf-8"))["run_pid"] == 4242
    assert job["run_pid"] == 4242


# --------------------------------------------------------------- claude retry permanente
def test_permanent_error_not_retried(monkeypatch):
    calls = {"n": 0}

    def boom(prompt, *, model, timeout_s, max_tokens=None):
        calls["n"] += 1
        raise ClaudeApiPermanentError("HTTP 403 (permanente)")

    monkeypatch.setattr(claude_api, "_call_once", boom)
    with pytest.raises(ClaudeApiPermanentError):
        run_claude_json("p", build_fn=lambda r: r, model="m", attempts=3)
    assert calls["n"] == 1  # NAO re-tentou erro permanente


def test_transient_error_is_retried(monkeypatch):
    calls = {"n": 0}

    def flaky(prompt, *, model, timeout_s, max_tokens=None):
        calls["n"] += 1
        raise claude_api.ClaudeApiError("HTTP 503 transitorio")

    monkeypatch.setattr(claude_api, "_call_once", flaky)
    monkeypatch.setattr(claude_api.time, "sleep", lambda *_a, **_k: None)  # sem backoff real
    with pytest.raises(claude_api.ClaudeApiError):
        run_claude_json("p", build_fn=lambda r: r, model="m", attempts=3)
    assert calls["n"] == 3  # transitorio re-tenta ate o cap


# --------------------------------------------------------------- roteiro: dedup + piso
def test_dedup_paragraphs_removes_near_identical():
    a = "Era uma vez um caminhao na estrada empoeirada do sertao sob o sol forte do meio-dia."
    b = "Um paragrafo totalmente diferente com palavras novas distintas e sem nenhuma relacao."
    out = script_writer._dedup_paragraphs(f"{a}\n\n{b}\n\n{a}")
    assert out.count(a) == 1
    assert b in out


def test_segment_validator_floor_rejects_anemic():
    v = script_writer._make_segment_validator(1000)  # piso = 400 palavras
    anemic = {"segment": "palavra " * 60}            # 60 palavras (passa 120 chars, falha piso)
    with pytest.raises(ValueError):
        v(anemic)
    ok = {"segment": "palavra " * 500}               # 500 palavras
    assert isinstance(v(ok), str)


# --------------------------------------------------------------- stock:0 hard enforce
def test_enforce_no_stock_converts_to_still():
    from auto_channel import visual_director
    from auto_channel.schemas import Beat
    beats = [
        Beat(order=1, beat_type="development", text="cena externa", broll_queries=["colonial yard", "dirt road"], kind="stock"),
        Beat(order=2, beat_type="development", text="closeup", broll_queries=[], kind="still", image_prompt="rosto na penumbra"),
        Beat(order=3, beat_type="development", text="acao", broll_queries=["crowd panic"], kind="flow", image_prompt="x", video_prompt="y"),
    ]
    n = visual_director._enforce_no_stock(beats, style_card="cinematic 35mm candlelight")
    assert n == 1                                  # so o stock foi convertido
    assert beats[0].kind == "still"
    assert "colonial yard" in beats[0].image_prompt and "candlelight" in beats[0].image_prompt
    assert beats[0].broll_queries == []            # sem mais query de Pexels
    assert beats[1].kind == "still" and beats[2].kind == "flow"  # outros intactos


# --------------------------------------------------------------- broll: query vazia
def test_fetch_clips_skips_empty_queries(monkeypatch, tmp_path):
    monkeypatch.setattr(broll, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setenv("PEXELS_API_KEY", "fake")
    searched: list[str] = []
    monkeypatch.setattr(broll, "_search_pexels",
                        lambda q, k, o, **kw: (searched.append(q), None)[1])
    broll.fetch_clips(["", "   ", "truck highway"], {"broll": {}}, 3)
    assert searched == ["truck highway"]  # vazias puladas, nao viram busca arbitraria


def test_broll_skips_clip_ref_beats(monkeypatch, tmp_path):
    first_clip = tmp_path / "clip.mp4"
    first_clip.write_bytes(b"\x00")
    calls: list[list[str]] = []

    def fake_fetch(queries, config, n_wanted, *, pexels_key=None, pixabay_key=None):
        calls.append(list(queries))
        return [first_clip]

    monkeypatch.setattr(broll, "fetch_clips", fake_fetch)
    spec = VideoSpec.from_dict({
        "title": "Teste Broll",
        "format": "16:9",
        "niche": "n",
        "sub_niche": "s",
        "target_duration_seconds": 60,
        "beats": [
            {"order": 1, "beat_type": "development", "text": "master", "kind": "stock", "broll_queries": ["colonial hallway"]},
            {"order": 2, "beat_type": "development", "text": "reuse", "kind": "stock", "clip_ref": 1},
        ],
    })

    stats = broll.resolve_broll(spec, {"broll": {"base_queries": ["fallback"]}})

    assert stats == {"found": 1, "missing": 0}
    assert calls == [["colonial hallway", "fallback"]]
    assert spec.beats[0].clip_file
    assert spec.beats[1].clip_file is None


# --------------------------------------------------------------- save_spec atomico
def test_save_spec_atomic_no_tmp_leftover(tmp_path):
    spec = VideoSpec(title="Teste", format="16:9", niche="n", sub_niche="s",
                     target_duration_seconds=60, beats=[])
    p = tmp_path / "spec.json"
    save_spec(spec, p)
    assert p.exists()
    assert json.loads(p.read_text(encoding="utf-8"))["title"] == "Teste"
    assert not (tmp_path / "spec.json.tmp").exists()  # tmp foi renomeado, nao deixou lixo


# ---------------------------------------------------------------- log unicode
def _worker_stub():
    from auto_channel.worker import Worker
    w = Worker.__new__(Worker)
    w.worker_id = "w1"
    return w


@pytest.mark.parametrize("titulo", [
    "Bir araştırmacı dağda kayboldu",       # turco: 'ş' nao existe em cp1252
    "Porzucona przez ojca, znalazł ją",     # polones: 'ł' nao existe em cp1252
])
def test_log_do_worker_nao_estoura_em_stdout_cp1252(monkeypatch, capsys, titulo):
    """Regressão 2026-08-06: `print()` de título turco num stdout cp1252 levantava
    UnicodeEncodeError DENTRO do try da entrega — o MP4 já estava copiado na pasta
    do canal e mesmo assim o job era reportado como `delivered: False`."""
    import io
    import sys

    from auto_channel import worker as W

    buf = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", buf)
    _worker_stub()._log(f"[w1] syntax entregue: {titulo}")   # nao pode levantar
    buf.flush()
    assert b"syntax entregue" in buf.buffer.getvalue()

    W._force_utf8_stdio()          # e o stdout do worker nasce em utf-8
    assert sys.stdout.encoding.lower().replace("-", "") == "utf8"


def test_entrega_com_titulo_turco_em_stdout_cp1252_continua_delivered(monkeypatch):
    """O incidente inteiro: entrega OK + stdout cp1252 + título turco.

    Antes, o `print()` do log de sucesso estourava dentro do try e o worker
    devolvia `delivered: False` pra um MP4 que JÁ estava na pasta do canal
    (`D:\\Canais\\DESAPARECIMENTO - TR\\prontos\\...`)."""
    import io
    import sys

    from auto_channel import worker as W

    entregue = {
        "delivered": True,
        "delivered_video": "D:/Canais/DESAPARECIMENTO - TR/prontos/Bir araştırmacı.mp4",
    }
    monkeypatch.setattr(W, "deliver_output", lambda job, path: entregue)
    monkeypatch.setattr(
        sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict")
    )

    assert _worker_stub()._deliver_syntax_output({}, "v.mp4") == entregue
