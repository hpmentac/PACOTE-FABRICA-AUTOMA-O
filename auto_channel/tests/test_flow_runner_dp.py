"""Testes das otimizacoes do estagio Flow (flow_runner_dp).

Cobrem o comportamento que toca geracao (queima credito), entao travamos:
  1. _poll_workers — quantas threads de poll usar (auto vs override, pisos/tetos).
  2. dedup de imagens — beats com image_prompt IDENTICO geram 1 imagem so.
  3. persistencia de image_job_id — resume/gate reusa o job_id em vez de re-submeter (~80s/beat).

Usa um DPDesktopClient FAKE (conta chamadas, escreve arquivos de saida de mentira)
injetado via monkeypatch de flow_runner_dp._make_client.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from auto_channel import flow_runner_dp as F
from auto_channel.flow_runner_dp import DPFlowConfig, _poll_workers
from auto_channel.schemas import Beat, VideoSpec


# ---------------------------------------------------------------- _poll_workers
def test_poll_workers_caps_at_real_slots():
    # 1 conta (8 slots) -> no MAXIMO 8 threads de poll. O piso-16 antigo era um BUG
    # (16 threads pollando contra 8 slots so competem com o dispatcher e pioram o
    # flood). Com backpressure por ondas, n_jobs/onda ja vem <= slots.
    assert _poll_workers(50, 8, DPFlowConfig()) == 8


def test_poll_workers_auto_saturates_slots():
    # 4 contas (32 slots) -> usa 32
    assert _poll_workers(50, 32, DPFlowConfig()) == 32


def test_poll_workers_auto_cap_32():
    # muitos slots -> teto 32 (threads de poll I/O-bound)
    assert _poll_workers(100, 64, DPFlowConfig()) == 32


def test_poll_workers_never_exceeds_jobs():
    assert _poll_workers(5, 32, DPFlowConfig()) == 5
    assert _poll_workers(0, 32, DPFlowConfig()) == 1


def test_poll_workers_explicit_override():
    assert _poll_workers(50, 32, DPFlowConfig(max_poll_workers=10)) == 10


def test_clip_ref_beats_do_not_enter_flow_generation_lists():
    original = Beat(
        order=1, beat_type="development", text="original",
        broll_queries=[], kind="still", image_prompt="master image",
    )
    reused = Beat(
        order=2, beat_type="development", text="reuse",
        broll_queries=[], kind="still", clip_ref=1,
    )
    flow_reuse = Beat(
        order=3, beat_type="development", text="reuse flow",
        broll_queries=[], kind="flow", video_prompt="", clip_ref=1,
    )
    spec = _spec([original, reused, flow_reuse])

    assert F.still_beats(spec) == [original]
    assert F.flow_beats(spec) == []


# ---------------------------------------------------------------- fake DP client
class FakeDP:
    """DPDesktopClient de mentira: conta submits e escreve arquivos de saida."""

    def __init__(self):
        self.image_submits: list[str] = []   # prompts submetidos
        self.video_submits: list[dict] = []   # {prompt, ref}
        self.cancelled_jobs: list[str] = []
        self._n = 0

    # bootstrap / config
    def health(self):
        return {"ok": True}

    def get_dp_config(self):
        return {
            "job_poll_interval": 5,
            "video_monitor_interval": "10-20",
            "max_concurrent_per_account": 8,
            "gemini_api_key": "",
            "job_dispatch_delay": "15-30",
        }

    def list_accounts(self):
        return [{"account_id": "acc1", "status": "active"}]

    def list_projects(self):
        return []

    def choose_account(self, *, allowed_type="video"):
        return "acc1"

    def create_project(self, name, account_id, *, custom_path=None):
        return {"project_id": 1, "id": 1}

    def set_rewrite_enabled(self, project_id, enabled):
        return {}

    def cancel_job(self, job_id):
        self.cancelled_jobs.append(job_id)
        return {"ok": True}

    # geracao
    def submit_image_job(self, project_id, *, prompt, model="nano_banana_2",
                         aspect="16:9", account_id=None, **kw):
        self.image_submits.append(prompt)
        self._n += 1
        return f"img_{self._n}"

    def submit_video_job(self, project_id, *, prompt, model="veo_3_1_lite_relaxed",
                         aspect="16:9", duration=8, ref_image_job_id=None,
                         account_id=None, **kw):
        self.video_submits.append({"prompt": prompt, "ref": ref_image_job_id})
        self._n += 1
        return f"vid_{self._n}"

    def poll_and_download(self, job_id, out_path, *, timeout_s=1800.0,
                          interval=5.0, on_progress=None, cancel_event=None):
        # exercita o on_progress (StallGuard envolve esse cb) com um status de
        # progresso, pra o guard nunca disparar falso-positivo nos testes.
        if on_progress is not None:
            try:
                on_progress("processing", 0.1)
            except Exception:
                pass
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"\x00")  # arquivo de mentira so pra .exists()
        return job_id, p


def _flow_beat(order: int, image_prompt: str, video_prompt: str = "motion") -> Beat:
    return Beat(
        order=order, beat_type="development", text=f"texto {order}",
        broll_queries=[], kind="flow",
        image_prompt=image_prompt, video_prompt=video_prompt,
    )


def _spec(beats: list[Beat]) -> VideoSpec:
    return VideoSpec(
        title="Teste Flow", format="16:9", niche="x", sub_niche="y",
        target_duration_seconds=60, beats=beats,
    )


@pytest.fixture()
def fake_dp(monkeypatch):
    dp = FakeDP()
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    return dp


# ---------------------------------------------------------------- dedup
def test_dedupe_identical_image_prompts(fake_dp, tmp_path):
    """3 beats flow, 2 com image_prompt IDENTICO -> apenas 2 imagens geradas."""
    beats = [
        _flow_beat(1, "truck engine closeup", "slow push"),
        _flow_beat(2, "truck engine closeup", "pan left"),   # mesmo prompt do beat 1
        _flow_beat(3, "highway at dusk", "aerial"),
    ]
    spec = _spec(beats)
    stats = F.resolve_flow(spec, tmp_path, {"flow": {}})

    # so 2 prompts unicos foram submetidos (dedup pegou o beat 2)
    assert sorted(set(fake_dp.image_submits)) == ["highway at dusk", "truck engine closeup"]
    assert len(fake_dp.image_submits) == 2, fake_dp.image_submits

    # os 3 beats receberam image_file + image_job_id (beat 2 compartilha o do beat 1)
    for b in spec.beats:
        assert b.image_file and Path(b.image_file).exists()
        assert b.image_job_id
    assert spec.beats[0].image_job_id == spec.beats[1].image_job_id  # dedup -> mesmo job

    # videos: cada beat flow gera o seu (prompts de video sao distintos)
    assert len(fake_dp.video_submits) == 3
    assert stats["failed"] == 0


def test_dedupe_off_generates_each(fake_dp, tmp_path):
    """Com dedupe_images=False, cada beat gera sua imagem (comportamento antigo)."""
    beats = [
        _flow_beat(1, "same prompt", "a"),
        _flow_beat(2, "same prompt", "b"),
    ]
    spec = _spec(beats)
    F.resolve_flow(spec, tmp_path, {"flow": {"dedupe_images": False}})
    assert len(fake_dp.image_submits) == 2  # sem dedup -> 2 submits do mesmo prompt


# ---------------------------------------------------------------- persist job_id
def test_persisted_job_id_skips_resubmit(fake_dp, tmp_path):
    """Resume/gate: beat com image_file no disco + image_job_id NAO re-submete imagem."""
    img = tmp_path / "flow_images" / "beat_001.jpg"
    img.parent.mkdir(parents=True, exist_ok=True)
    img.write_bytes(b"\x00")

    beat = _flow_beat(1, "truck engine closeup", "slow push")
    beat.image_file = str(img)            # imagem ja existe (gate aprovou)
    beat.image_job_id = "img_persisted"   # job_id persistido no spec.json
    spec = _spec([beat])

    stats = F.resolve_flow(spec, tmp_path, {"flow": {}})

    # FASE 1 pula (image_file existe) e FASE 2 usa o job_id persistido -> 0 imagens submetidas
    assert fake_dp.image_submits == [], fake_dp.image_submits
    # video submetido usando o ref persistido
    assert len(fake_dp.video_submits) == 1
    assert fake_dp.video_submits[0]["ref"] == "img_persisted"
    assert stats["failed"] == 0


# ---------------------------------------------------------------- backpressure (ondas)
def test_backpressure_waves_generate_all_beats(fake_dp, tmp_path):
    """Com max_in_flight pequeno, TODOS os beats sao gerados (ondas nao perdem nenhum)."""
    beats = [_flow_beat(i, f"prompt unico {i}", f"motion {i}") for i in range(1, 21)]  # 20 unicos
    spec = _spec(beats)
    stats = F.resolve_flow(spec, tmp_path, {"flow": {"max_in_flight": 4}}, images_only=True)
    assert len(fake_dp.image_submits) == 20          # 20 imagens unicas submetidas em ondas de 4
    for b in spec.beats:
        assert b.image_file and Path(b.image_file).exists()
    assert stats["failed"] == 0


class FakeDP2(FakeDP):
    """DP de mentira com 2 contas + tracking de project_id por job (testa lanes)."""

    def __init__(self):
        super().__init__()
        self._proj_counter = 0
        self.projects: dict = {}          # project_id -> account_id
        self.image_by_project: list = []  # (project_id, prompt)
        self.video_by_project: list = []  # (project_id, ref)

    def list_accounts(self):
        return [
            {"account_id": "acc1@x.com", "status": "active", "is_default": True},
            {"account_id": "acc2@x.com", "status": "active", "is_default": False},
        ]

    def create_project(self, name, account_id, *, custom_path=None):
        self._proj_counter += 1
        pid = self._proj_counter
        self.projects[pid] = account_id
        return {"project_id": pid, "id": pid}

    def submit_image_job(self, project_id, *, prompt, model="nano_banana_2",
                         aspect="16:9", account_id=None, **kw):
        self.image_submits.append(prompt)
        self.image_by_project.append((project_id, prompt))
        self._n += 1
        return f"img_{self._n}"

    def submit_video_job(self, project_id, *, prompt, model="veo_3_1_lite_relaxed",
                         aspect="16:9", duration=8, ref_image_job_id=None,
                         account_id=None, **kw):
        self.video_submits.append({"prompt": prompt, "ref": ref_image_job_id})
        self.video_by_project.append((project_id, ref_image_job_id))
        self._n += 1
        return f"vid_{self._n}"


def test_two_accounts_distribute_across_lanes(monkeypatch, tmp_path):
    """2 contas ativas -> 2 projetos (lanes); imagens E videos usam as DUAS contas."""
    dp = FakeDP2()
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    beats = [_flow_beat(i, f"prompt {i}", f"motion {i}") for i in range(1, 9)]  # 8 unicos
    spec = _spec(beats)
    stats = F.resolve_flow(spec, tmp_path, {"flow": {}})  # account_id NAO pinado

    assert len(dp.projects) == 2                          # 1 projeto por conta
    assert set(dp.projects.values()) == {"acc1@x.com", "acc2@x.com"}
    img_pids = {pid for pid, _ in dp.image_by_project}
    assert img_pids == set(dp.projects), f"imagens nao usaram as 2 lanes: {dp.image_by_project}"
    vid_pids = {pid for pid, _ in dp.video_by_project}
    assert vid_pids == set(dp.projects), "videos nao usaram as 2 lanes"
    # balanceado (~4/4) e cada beat: video na MESMA lane da imagem (mesmo project_id)
    from collections import Counter
    c = Counter(pid for pid, _ in dp.image_by_project)
    assert all(v == 4 for v in c.values()), f"desbalanceado: {c}"
    assert stats["failed"] == 0


def test_pinned_account_single_lane(monkeypatch, tmp_path):
    """account_id pinado no canal -> 1 lane so (nao espalha)."""
    dp = FakeDP2()
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    beats = [_flow_beat(i, f"p {i}") for i in range(1, 5)]
    spec = _spec(beats)
    F.resolve_flow(spec, tmp_path, {"flow": {"account_id": "acc1@x.com"}}, images_only=True)
    assert len(dp.projects) == 1 and dp.projects[1] == "acc1@x.com"
    assert {pid for pid, _ in dp.image_by_project} == {1}  # tudo numa lane


def test_balance_uses_position_not_global_order(monkeypatch, tmp_path):
    """Stock beats nao vao pro DP -> usar order%n desbalancearia; a POSICAO entre os
    beats DP-bound mantem ~metade por conta (bug ALTO da revisao adversarial)."""
    dp = FakeDP2()
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    # stock nos orders PARES (excluidos do DP), still nos IMPARES (1,3,5,7,9,11).
    # Com order%2, todos os still (impares) cairiam na MESMA conta. Com posicao, alterna.
    beats = []
    for i in range(1, 13):
        if i % 2 == 0:
            beats.append(Beat(order=i, beat_type="development", text=f"s{i}",
                              broll_queries=["q"], kind="stock"))
        else:
            beats.append(Beat(order=i, beat_type="development", text=f"t{i}",
                              broll_queries=[], kind="still", image_prompt=f"img {i}"))
    spec = _spec(beats)
    F.resolve_flow(spec, tmp_path, {"flow": {}}, images_only=True)
    from collections import Counter
    c = Counter(pid for pid, _ in dp.image_by_project)  # 6 still -> 3 por conta
    assert len(c) == 2 and all(v == 3 for v in c.values()), f"desbalanceado por stock: {c}"


def test_resume_routes_video_by_persisted_account(monkeypatch, tmp_path):
    """Resume: o video vai pra conta PERSISTIDA (flow_account_id) da imagem, e reusa o
    ref sem re-gerar — mesmo que a ordem das contas mude (bug CRITICO da revisao)."""
    dp = FakeDP2()
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    img = tmp_path / "flow_images" / "beat_001.jpg"
    img.parent.mkdir(parents=True, exist_ok=True)
    img.write_bytes(b"\x00")
    beat = _flow_beat(1, "p1", "v1")
    beat.image_file = str(img)
    beat.image_job_id = "imgX"
    beat.flow_account_id = "acc2@x.com"   # imagem foi gerada na acc2
    spec = _spec([beat])
    F.resolve_flow(spec, tmp_path, {"flow": {}})  # so FASE 2 (imagem ja existe)
    assert len(dp.video_by_project) == 1
    vid_pid, ref = dp.video_by_project[0]
    assert dp.projects[vid_pid] == "acc2@x.com", "video nao foi pra conta persistida da imagem"
    assert ref == "imgX"                 # reusou o ref persistido
    assert dp.image_by_project == []     # NAO re-gerou imagem (ref valido na conta certa)


def test_resume_regenerates_when_persisted_account_gone(monkeypatch, tmp_path):
    """Resume com a conta da imagem DESLOGADA: re-gera na lane viva — NAO usa o ref
    stale (que geraria clipe errado/preto cross-account). Fecha o finding ALTO #5."""
    dp = FakeDP2()  # contas ativas: acc1, acc2
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    img = tmp_path / "flow_images" / "beat_001.jpg"
    img.parent.mkdir(parents=True, exist_ok=True)
    img.write_bytes(b"\x00")
    beat = _flow_beat(1, "p1", "v1")
    beat.image_file = str(img)
    beat.image_job_id = "imgGHOST"
    beat.flow_account_id = "ghost@x.com"   # conta que NAO esta mais ativa
    spec = _spec([beat])
    F.resolve_flow(spec, tmp_path, {"flow": {}})
    assert len(dp.image_by_project) == 1, "deveria RE-GERAR a imagem na lane viva"
    vid_pid, ref = dp.video_by_project[0]
    assert ref != "imgGHOST", "usou ref stale cross-account (clipe errado!)"
    assert dp.projects[vid_pid] in ("acc1@x.com", "acc2@x.com")   # lane viva
    assert beat.flow_account_id in ("acc1@x.com", "acc2@x.com")   # backfilled


def test_ensure_project_rejects_account_mismatch(monkeypatch, tmp_path):
    """Reuso de projeto por nome VALIDA a conta — nao devolve um projeto de outra conta."""
    class DPmismatch(FakeDP2):
        def list_projects(self):
            return [{"id": 99, "project_id": 99, "name": "ac_x_marinapimenta76",
                     "account_id": "acc1@x.com", "status": "active"}]  # conta ERRADA
    dp = DPmismatch()
    opts = F._resolve_config({"flow": {}})
    proj = F._ensure_project(dp, tmp_path, opts,
                             account_id="acc2@x.com", project_name="ac_x_marinapimenta76")
    assert proj.get("id") != 99, "reusou projeto de conta errada"
    assert dp.projects.get(proj.get("id")) == "acc2@x.com"  # criou um novo na conta certa


def test_stall_guard_aborts_when_queue_frozen(tmp_path, monkeypatch):
    """Se NENHUM job sai de 'pending' em stall_abort_s, aborta cedo (DPError)."""
    import time as _t
    from auto_channel.flow_dp_backend import DPError

    class StallDP(FakeDP):
        def poll_and_download(self, job_id, out_path, *, timeout_s=1800.0,
                              interval=5.0, on_progress=None, cancel_event=None):
            elapsed = 0.0
            while elapsed < timeout_s:
                if cancel_event is not None and cancel_event.is_set():
                    raise DPError(f"Job {job_id} abortado (fila afogada)")
                if on_progress:
                    on_progress("pending", elapsed)   # NUNCA progride
                _t.sleep(0.02)
                elapsed += 0.02
            raise DPError("timeout")

    dp = StallDP()
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    spec = _spec([_flow_beat(1, "p1"), _flow_beat(2, "p2")])
    with pytest.raises(DPError):
        F.resolve_flow(spec, tmp_path, {"flow": {"stall_abort_s": 0.2}}, images_only=True)


def test_image_stall_never_submits_waiting_jobs_after_abort(tmp_path, monkeypatch, capsys):
    """Regressao real: 59 tarefas aguardavam; depois do stall todas submetiam um job
    novo e abortavam so o poll, afogando ainda mais a fila do DP."""
    import time as _t
    from auto_channel.flow_dp_backend import DPError

    class StallDP(FakeDP):
        def poll_and_download(self, job_id, out_path, *, timeout_s=1800.0,
                              interval=5.0, on_progress=None, cancel_event=None):
            while cancel_event is None or not cancel_event.is_set():
                if on_progress:
                    on_progress("pending", 0.0)
                _t.sleep(0.005)
            raise DPError(f"Job {job_id} abortado (fila afogada)")

    dp = StallDP()
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    spec = _spec([_flow_beat(i, f"prompt {i}") for i in range(1, 21)])

    with pytest.raises(DPError, match="fila do DP afogada/parada"):
        F.resolve_flow(
            spec, tmp_path,
            {"flow": {"stall_abort_s": 0.05, "max_in_flight": 4}},
            images_only=True,
        )

    assert len(dp.image_submits) == 1, dp.image_submits
    assert capsys.readouterr().out.count("image POLL FALHOU") <= 1


def test_video_stall_never_submits_waiting_jobs_after_abort(tmp_path, monkeypatch, capsys):
    """A mesma blindagem vale para a fila de videos: so os slots ja em voo podem ter
    sido submetidos quando o guard dispara; o restante nunca chega ao servidor."""
    import time as _t
    from auto_channel.flow_dp_backend import DPError

    class StallVideoDP(FakeDP):
        def poll_and_download(self, job_id, out_path, *, timeout_s=1800.0,
                              interval=5.0, on_progress=None, cancel_event=None):
            while cancel_event is None or not cancel_event.is_set():
                if on_progress:
                    on_progress("pending", 0.0)
                _t.sleep(0.005)
            raise DPError(f"Job {job_id} abortado (fila afogada)")

    dp = StallVideoDP()
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    beats = [_flow_beat(i, f"prompt {i}", f"motion {i}") for i in range(1, 13)]
    for beat in beats:
        image_path = tmp_path / "flow_images" / f"beat_{beat.order:03d}.jpg"
        image_path.parent.mkdir(parents=True, exist_ok=True)
        image_path.write_bytes(b"\x00")
        beat.image_file = str(image_path)
        beat.image_job_id = f"img_{beat.order}"
    spec = _spec(beats)

    with pytest.raises(DPError, match="fila do DP afogada/parada na fase de video"):
        F.resolve_flow(
            spec, tmp_path,
            {"flow": {"stall_abort_s": 0.05, "max_in_flight": 4}},
        )

    assert len(dp.video_submits) <= 4, dp.video_submits
    assert capsys.readouterr().out.count("video FALHOU") <= 1


def test_missing_job_id_falls_back_to_resubmit(fake_dp, tmp_path):
    """Gate antigo (sem image_job_id no spec): re-submete imagem pra obter o ref."""
    img = tmp_path / "flow_images" / "beat_001.jpg"
    img.parent.mkdir(parents=True, exist_ok=True)
    img.write_bytes(b"\x00")

    beat = _flow_beat(1, "truck engine closeup", "slow push")
    beat.image_file = str(img)
    beat.image_job_id = None  # sem job_id persistido -> precisa re-submeter
    spec = _spec([beat])

    F.resolve_flow(spec, tmp_path, {"flow": {}})
    # re-submeteu a imagem (1x) pra obter ref_image_job_id
    assert len(fake_dp.image_submits) == 1
    assert len(fake_dp.video_submits) == 1
