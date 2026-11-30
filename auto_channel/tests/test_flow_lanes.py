"""Testes da F1 (lanes multi-aba): LaneGovernor, unidades, fatiamento,
run_two_phase_in_project (params novos) e integração no flow_runner.

flow_lanes.py vive em auto_channel/flow_engine/ (fora do pacote) e tem import
LEVE (não puxa playwright) — importamos via sys.path, igual o flow_runner faz.
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

ENGINE_DIR = Path(__file__).resolve().parents[1] / "flow_engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import flow_lanes  # noqa: E402
from flow_lanes import LaneGovernor  # noqa: E402


# ---------------------------------------------------------------- LaneGovernor
class FakeClock:
    """Relógio determinístico: sleep() avança o tempo."""

    def __init__(self) -> None:
        self.t = 0.0
        self._lock = threading.Lock()

    def time(self) -> float:
        with self._lock:
            return self.t

    def sleep(self, s: float) -> None:
        with self._lock:
            self.t += s


def _gov(min_gap=4.0, max_per_min=10):
    clock = FakeClock()
    gov = LaneGovernor(min_gap_s=min_gap, max_per_min=max_per_min,
                       time_fn=clock.time, sleep_fn=clock.sleep)
    return gov, clock


def test_governor_enforces_min_gap():
    gov, clock = _gov(min_gap=4.0, max_per_min=100)
    waits = [gov.acquire() for _ in range(3)]
    assert waits[0] == 0.0
    assert waits[1] == pytest.approx(4.0)
    assert waits[2] == pytest.approx(4.0)
    assert clock.t == pytest.approx(8.0)


def test_governor_enforces_per_minute_cap():
    gov, clock = _gov(min_gap=0.0, max_per_min=3)
    for _ in range(3):
        assert gov.acquire() == 0.0
    # a 4a submissão só quando a 1a sair da janela de 60s
    assert gov.acquire() == pytest.approx(60.0)
    assert clock.t == pytest.approx(60.0)


def test_governor_zero_gap_is_noop():
    gov, clock = _gov(min_gap=0.0, max_per_min=1000)
    assert [gov.acquire() for _ in range(5)] == [0.0] * 5
    assert clock.t == 0.0


def test_governor_serializes_threads_with_real_clock():
    gov = LaneGovernor(min_gap_s=0.05, max_per_min=1000)
    stamps: list[float] = []
    lock = threading.Lock()

    def worker():
        gov.acquire()
        with lock:
            stamps.append(time.monotonic())

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    stamps.sort()
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    assert all(g >= 0.03 for g in gaps), f"gaps: {gaps}"


# ---------------------------------------------------------------- helpers puros
from auto_channel.schemas import Beat  # noqa: E402


def _beat(order, kind, img="", vid=""):
    return Beat(order=order, beat_type="development", text=f"b{order}",
                broll_queries=[], kind=kind, image_prompt=img, video_prompt=vid)


def test_build_asset_units_flow_nao_deduplica_e_still_deduplica():
    f1 = _beat(1, "flow", img="castle at dawn", vid="slow push-in")
    f2 = _beat(2, "flow", img="castle at dawn", vid="pan left")  # mesmo img, vids diferentes
    s3 = _beat(3, "still", img="old  map")
    s4 = _beat(4, "still", img="old map")  # whitespace difere -> MESMA key -> follower
    s5 = _beat(5, "still", img="royal seal")
    units = flow_lanes.build_asset_units([f1, f2], [s3, s4, s5])
    flow_units = [u for u in units if u["beat"].kind == "flow"]
    assert [u["beat"].order for u in flow_units] == [1, 2]
    assert all(u["vid"] for u in flow_units)
    still_units = [u for u in units if u["beat"].kind == "still"]
    assert [u["beat"].order for u in still_units] == [3, 5]
    assert [b.order for b in still_units[0]["followers"]] == [4]
    assert still_units[0]["vid"] is None and still_units[1]["vid"] is None


def test_slice_round_robin_distribui_e_preserva_ordem_relativa():
    units = list(range(7))
    assert flow_lanes.slice_round_robin(units, 3) == [[0, 3, 6], [1, 4], [2, 5]]
    assert flow_lanes.slice_round_robin(units, 1) == [units]
    assert flow_lanes.slice_round_robin([], 3) == [[], [], []]


# ------------------------------------------- run_two_phase_in_project (params novos)
# Engine 100% fake: monkeypatch de todos os pontos que tocam browser/rede.
import flow_parallel  # noqa: E402  (ENGINE_DIR já no sys.path)
import flow_auto  # noqa: E402


class _FakeWatcher:
    def __init__(self, *a, **k):
        self.workflows = {}
        self.quota_exceeded = False
        self.quota_reason = ""
        self.dialog_blocked = False
        self.dialog_text = ""

    def attach(self, page):
        pass

    def find_done_for_prompt(self, prompt, base, expected_wid=None):
        return {"primaryMediaId": "m1", "displayName": f"done::{prompt[:20]}"}

    def find_failed_for_prompt(self, prompt, base, expected_wid=None):
        return None


class _FakePage:
    def wait_for_timeout(self, ms):
        pass

    def goto(self, url, wait_until=None):
        pass


class _FakePW:
    def __enter__(self):
        return object()

    def __exit__(self, *exc):
        return False


@pytest.fixture()
def fake_engine(monkeypatch, tmp_path):
    """Neutraliza todo acesso a browser dentro de run_two_phase_in_project."""
    downloads = {"n": 0}

    def fake_download(page, media_id, display_name, out_dir):
        downloads["n"] += 1
        p = Path(out_dir) / f"dl_{downloads['n']:03d}.bin"
        p.write_bytes(b"fake")
        return p

    monkeypatch.setattr(flow_parallel, "sync_playwright", lambda: _FakePW())
    monkeypatch.setattr(flow_parallel, "_build_for_task",
                        lambda p, task, args, vp: (None, None, _FakePage()))
    monkeypatch.setattr(flow_parallel, "WorkflowWatcher", _FakeWatcher)
    monkeypatch.setattr(flow_parallel, "ensure_mode",
                        lambda page, mode, tid, retries=4: True)
    for name in ("select_model", "select_aspect", "select_quantity", "fill_prompt"):
        monkeypatch.setattr(flow_parallel, name, lambda *a, **k: None)
    monkeypatch.setattr(flow_parallel, "submit", lambda *a, **k: None)
    monkeypatch.setattr(flow_parallel, "submit_video_and_capture_wid",
                        lambda page, watcher: "wid_fake")
    monkeypatch.setattr(flow_parallel, "upload_reference_image",
                        lambda page, img: True)
    monkeypatch.setattr(flow_parallel, "download_by_media_id", fake_download)
    monkeypatch.setattr(
        flow_parallel, "_wait_done",
        lambda page, watcher, prompt, base, timeout_total=600, expected_wid=None:
        ("ok", {"primaryMediaId": "m1", "displayName": f"done::{prompt[:20]}"}))
    monkeypatch.setattr(flow_parallel, "_apply_zoom_crop_110", lambda p: p)
    monkeypatch.setattr(flow_auto, "capture_warning_dialog",
                        lambda page, tag=None: False)
    monkeypatch.setattr(flow_auto, "has_queue_full_toast", lambda page: False)
    monkeypatch.setattr(flow_auto, "submit_delay", lambda: 0.0)
    monkeypatch.setattr(flow_auto, "jitter_wait", lambda page, ms, spread=None: None)
    return tmp_path


def _task():
    return flow_parallel.ChainTask(
        task_id=1, image_prompt="", video_prompt="",
        project_url="https://labs.google/fx/project/xyz", window_pos=(0, 0),
        zoom_crop_110=False,
    )


def test_two_phase_unidade_so_imagem_pula_fase_b_e_chama_callback(fake_engine):
    seen: list[tuple[int, Path]] = []
    out = fake_engine / "out"
    out.mkdir()
    pairs = [("img A", None), ("img B", "vid B")]
    videos = flow_parallel.run_two_phase_in_project(
        _task(), pairs, out, 1,
        on_image_done=lambda i, p: seen.append((i, p)) or None,
        keep_images=True,
    )
    assert [i for i, _ in seen] == [0, 1]      # callback pra CADA imagem da FASE A
    assert len(videos) == 1                    # só o par com vid gerou vídeo
    assert all(p.exists() for _, p in seen)    # keep_images: âncoras preservadas


def test_two_phase_keep_images_false_apaga_ancora_apos_video(fake_engine):
    out = fake_engine / "out2"
    out.mkdir()
    anchors: list[Path] = []
    flow_parallel.run_two_phase_in_project(
        _task(), [("img C", "vid C")], out, 1,
        on_image_done=lambda i, p: anchors.append(p) or None,
    )
    assert len(anchors) == 1 and not anchors[0].exists()  # default antigo: unlink


def test_two_phase_on_image_done_pode_realocar_a_ancora(fake_engine, monkeypatch):
    out = fake_engine / "out3"
    out.mkdir()
    moved = out / "canonico.bin"

    def relocate(i, p):
        Path(p).replace(moved)
        return moved

    uploads: list[Path] = []
    monkeypatch.setattr(flow_parallel, "upload_reference_image",
                        lambda page, img: uploads.append(Path(img)) or True)
    flow_parallel.run_two_phase_in_project(
        _task(), [("img D", "vid D")], out, 1,
        on_image_done=relocate, keep_images=True)
    assert uploads == [moved]                  # FASE B usa o path REALOCADO


def test_two_phase_governor_e_consultado_por_submissao(fake_engine):
    class CountingGov:
        def __init__(self):
            self.n = 0

        def acquire(self):
            self.n += 1
            return 0.0

    gov = CountingGov()
    out = fake_engine / "out4"
    out.mkdir()
    flow_parallel.run_two_phase_in_project(
        _task(), [("img E", "vid E"), ("img F", None)], out, 1,
        governor=gov, keep_images=True,
    )
    assert gov.n == 3   # 2 submissões de imagem + 1 de vídeo


# ---------------------------------------------------------------- run_account_lanes
class _FakeTask:
    def __init__(self, task_id):
        self.task_id = task_id


def test_run_account_lanes_fatia_mapeia_callbacks_e_encaminha_kwargs(monkeypatch, tmp_path):
    calls: list[dict] = []

    def fake_two_phase(task, pairs, out_dir, in_flight, on_done=None, *,
                       on_image_done=None, keep_images=False, governor=None):
        calls.append({"task": task.task_id, "pairs": list(pairs),
                      "inflight": in_flight, "keep": keep_images, "gov": governor})
        vids = []
        for i, (img, vid) in enumerate(pairs):
            p = tmp_path / f"img_t{task.task_id}_{i}.bin"
            p.write_bytes(b"i")
            on_image_done(i, p)
            if vid:
                v = tmp_path / f"vid_t{task.task_id}_{i}.bin"
                v.write_bytes(b"v")
                on_done(i, v)
                vids.append(v)
        return vids

    monkeypatch.setattr(flow_lanes, "_run_two_phase", fake_two_phase)
    beats = [_beat(i, "flow", img=f"img{i}", vid=f"vid{i}") for i in range(1, 6)]
    still = _beat(6, "still", img="mapa")
    units = flow_lanes.build_asset_units(beats, [still])  # 6 unidades
    gov = object()
    img_seen: list[int] = []
    vid_seen: list[int] = []
    res = flow_lanes.run_account_lanes(
        [_FakeTask(1), _FakeTask(2), _FakeTask(3)], units, tmp_path,
        inflight_total=3, governor=gov,
        on_image_done=lambda u, p: img_seen.append(u["beat"].order) or None,
        on_done=lambda u, p: vid_seen.append(u["beat"].order),
        keep_images=True, log_fn=lambda m: None,
    )
    assert res["tabs"] == 3
    assert sorted(img_seen) == [1, 2, 3, 4, 5, 6]   # toda unidade gerou imagem
    assert sorted(vid_seen) == [1, 2, 3, 4, 5]      # still (6) não vira vídeo
    assert len(res["videos"]) == 5
    assert all(c["keep"] is True and c["gov"] is gov for c in calls)
    assert all(c["inflight"] == 1 for c in calls)   # 3 // 3 abas = 1 por aba
    by_task = {c["task"]: [img for img, _ in c["pairs"]] for c in calls}
    assert by_task == {1: ["img1", "img4"], 2: ["img2", "img5"], 3: ["img3", "mapa"]}


def test_run_account_lanes_excecao_numa_aba_nao_derruba_as_outras(monkeypatch, tmp_path):
    def fake_two_phase(task, pairs, out_dir, in_flight, on_done=None, **kw):
        if task.task_id == 1:
            raise RuntimeError("aba 1 morreu")
        return []

    monkeypatch.setattr(flow_lanes, "_run_two_phase", fake_two_phase)
    units = flow_lanes.build_asset_units(
        [_beat(1, "flow", img="a", vid="v"), _beat(2, "flow", img="b", vid="w")], [])
    logs: list[str] = []
    res = flow_lanes.run_account_lanes([_FakeTask(1), _FakeTask(2)], units, tmp_path,
                                       log_fn=logs.append)
    assert res["tabs"] == 2
    assert any("EXCEPTION" in m for m in logs)


# ------------------------------------------- flow_runner: branch lanes (integração)
from auto_channel import flow_runner  # noqa: E402
from auto_channel.schemas import VideoSpec, load_spec  # noqa: E402


def _spec(beats):
    return VideoSpec(title="Lanes", format="16:9", niche="x", sub_niche="y",
                     target_duration_seconds=60, beats=beats)


def _channel_config(tabs=2, persistent=False):
    return {"format": "16:9",
            "flow": {"tabs_per_account": tabs, "attempts": 1, "persistent": persistent,
                     "delay_min": 0, "delay_max": 0}}


@pytest.fixture()
def fake_lane_engine(monkeypatch):
    """Troca run_account_lanes por um fake que 'gera' arquivos e aciona os callbacks."""
    captured: dict = {}

    def fake_lanes(tasks, units, out_dir, *, inflight_total, governor,
                   on_image_done, on_done, keep_images, log_fn):
        captured.update(tasks=tasks, units=units, inflight_total=inflight_total,
                        keep_images=keep_images)
        for n, u in enumerate(units):
            img = Path(out_dir) / f"raw_{n}.png"
            img.write_bytes(b"png")
            assert on_image_done(u, img) is None   # âncora fica no stage
            if u["vid"]:
                vid = Path(out_dir) / f"raw_{n}.mp4"
                vid.write_bytes(b"mp4")
                on_done(u, vid)
        return {"videos": [], "tabs": len(tasks)}

    monkeypatch.setattr(flow_runner, "run_account_lanes", fake_lanes)
    monkeypatch.setattr(flow_runner, "load_projects", lambda pf=None: [
        flow_runner.FlowProject("https://flow/p1", Path("storage.json"), "ultra"),
        flow_runner.FlowProject("https://flow/p2", Path("storage.json"), "ultra"),
        flow_runner.FlowProject("https://flow/p3", Path("storage2.json"), "outra"),
    ])
    return captured


def test_resolve_flow_lanes_gera_nomes_canonicos_e_salva_spec(fake_lane_engine, tmp_path):
    f1 = _beat(1, "flow", img="cena castelo", vid="push in")
    s2 = _beat(2, "still", img="mapa antigo")
    s3 = _beat(3, "still", img="mapa antigo")   # follower do 2
    spec = _spec([f1, s2, s3])
    stats = flow_runner.resolve_flow(spec, tmp_path, _channel_config(tabs=2, persistent=True))
    assert f1.image_file and f1.image_file.endswith("beat_001.png")
    assert f1.clip_file and f1.clip_file.endswith("beat_001.mp4")
    assert s2.clip_file and s2.clip_file.endswith("beat_002.png")
    assert s3.clip_file and s3.clip_file.endswith("beat_003.png")   # follower copiado
    reloaded = load_spec(tmp_path / "spec.json")
    assert reloaded.beats[0].clip_file == f1.clip_file              # spec persistido
    assert stats == {"total": 3, "generated": 3, "skipped": 0, "failed": 0}
    tasks = fake_lane_engine["tasks"]
    assert len(tasks) == 2 and all(t.account_name == "ultra" for t in tasks)
    assert all(t.persistent is False for t in tasks)   # guard: N abas nunca persistente
    assert not (tmp_path / "flow_stage").exists()      # stage temporário limpo


def test_resolve_flow_lanes_gate_images_only_nao_anima(fake_lane_engine, tmp_path):
    f1 = _beat(1, "flow", img="cena rua", vid="pan")
    spec = _spec([f1])
    stats = flow_runner.resolve_flow(spec, tmp_path, _channel_config(tabs=2),
                                     images_only=True)
    assert f1.image_file and f1.image_file.endswith("beat_001.png")
    assert f1.clip_file is None                        # GATE: não animou
    assert all(u["vid"] is None for u in fake_lane_engine["units"])
    assert stats["generated"] == 1


def test_resolve_flow_tabs_1_usa_caminhos_antigos(monkeypatch, tmp_path):
    called = {"lanes": 0}
    monkeypatch.setattr(flow_runner, "run_account_lanes",
                        lambda *a, **k: called.__setitem__("lanes", called["lanes"] + 1))
    monkeypatch.setattr(flow_runner, "load_projects", lambda pf=None: [
        flow_runner.FlowProject("https://flow/p1", Path("storage.json"), "ultra")])
    done = tmp_path / "pronto.png"
    done.write_bytes(b"x")
    s1 = _beat(1, "still", img="mapa")
    s1.clip_file = str(done)
    stats = flow_runner.resolve_flow(_spec([s1]), tmp_path, _channel_config(tabs=1))
    assert called["lanes"] == 0                        # default: lanes nem é chamado
    assert stats["skipped"] == 1 and stats["failed"] == 0


def test_resolve_flow_lanes_nao_regenera_imagem_aprovada(fake_lane_engine, monkeypatch, tmp_path):
    """Resume pós-gate: beat flow com image_file APROVADO não entra nas lanes
    (a FASE A regeraria e SOBRESCREVERIA a imagem aprovada); ele segue pro
    caminho sequencial, que reusa a imagem e só anima."""
    approved = tmp_path / "flow_images" / "beat_001.png"
    approved.parent.mkdir(parents=True, exist_ok=True)
    approved.write_bytes(b"aprovada")
    f1 = _beat(1, "flow", img="cena castelo", vid="push in")
    f1.image_file = str(approved)
    f2 = _beat(2, "flow", img="cena rua", vid="pan")
    spec = _spec([f1, f2])

    def fake_video(beat, image_path, run_dir, projects, options):
        assert Path(image_path) == approved          # sequencial REUSA a aprovada
        v = tmp_path / "flow_clips" / f"beat_{beat.order:03d}.mp4"
        v.parent.mkdir(parents=True, exist_ok=True)
        v.write_bytes(b"v")
        return v

    monkeypatch.setattr(flow_runner, "_video_with_retries", fake_video)
    stats = flow_runner.resolve_flow(spec, tmp_path, _channel_config(tabs=2))
    units = fake_lane_engine["units"]
    assert [u["beat"].order for u in units] == [2]   # só o beat FRESCO entrou nas lanes
    assert approved.read_bytes() == b"aprovada"      # imagem aprovada intocada
    assert f1.clip_file and f1.clip_file.endswith("beat_001.mp4")
    assert stats == {"total": 2, "generated": 2, "skipped": 0, "failed": 0}
