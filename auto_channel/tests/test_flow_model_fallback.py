"""Fallback de modelo de imagem (lite -> 2 -> pro).

Incidente real (relato do usuario): num video em outra maquina, o modelo de
imagem bateu o LIMITE e a automacao simplesmente PAROU — porque o codigo fixava
UM modelo e abortava no erro. O mesmo acontecia quando o Lite aceitava o job mas
ficava preso em pending. Agora cota OU stall cancelam a tentativa atual e fazem o
pipeline cair pro proximo modelo sem travar o video.
"""
from __future__ import annotations

from pathlib import Path
import time

import pytest

import auto_channel.flow_runner_dp as F
from auto_channel.flow_dp_backend import DPError, is_quota_error

from auto_channel.tests.test_flow_runner_dp import FakeDP, _flow_beat, _spec  # reusa infra


CHAIN = ["nano_banana_2_lite", "nano_banana_2", "nano_banana_pro"]


# ------------------------------------------------------- classificador (puro)
@pytest.mark.parametrize("msg", [
    "Job img_3 terminou em 'failed': quota exceeded for this model",
    "HTTP 429 em POST /api/projects/1/jobs (image): rate limit",
    "limite diario atingido",
    "insufficient credits",
    "RESOURCE_EXHAUSTED: too many requests",
    "sem creditos disponiveis",
    "limite excedido para este modelo",
])
def test_is_quota_error_detecta_limite(msg):
    assert is_quota_error(msg) is True
    assert is_quota_error(DPError(msg)) is True


@pytest.mark.parametrize("msg", [
    "Job img_3 terminou em 'failed': safety filter blocked the prompt",
    "download_job_file(img_3) HTTP 404: arquivo nao disponivel",
    "Job abortado (fila do DP afogada/parada)",
    "connection refused",
    "",
])
def test_is_quota_error_ignora_nao_limite(msg):
    assert is_quota_error(msg) is False


@pytest.mark.parametrize("msg", [
    "Conta creditoia20@gmail.com desconectada",
    "Account creditoia20@gmail.com not logged in",
    "safety limit blocked prompt",
    "invalid model; valid models are nano_banana_2",
])
def test_is_quota_error_nao_confunde_contexto_com_limite(msg):
    assert is_quota_error(msg) is False


# ------------------------------------------------------- config da cadeia
def test_chain_config_deduplica_e_define_preferido():
    cfg = F._resolve_config({"flow": {
        "image_model_chain": ["nano_banana_2_lite", "nano_banana_2", "nano_banana_2_lite", "nano_banana_pro"]
    }})
    assert cfg.image_model_chain == ["nano_banana_2_lite", "nano_banana_2", "nano_banana_pro"]
    assert cfg.image_model == "nano_banana_2_lite"  # topo da cadeia = preferido


def test_sem_chain_mantem_modelo_unico():
    cfg = F._resolve_config({"flow": {"image_model_dp": "nano_banana_2"}})
    assert cfg.image_model_chain is None
    assert cfg.image_model == "nano_banana_2"


def test_lite_sem_chain_recebe_fallback_padrao():
    cfg = F._resolve_config({"flow": {"image_model_dp": "nano_banana_2_lite"}})
    assert cfg.image_model_chain == CHAIN
    assert cfg.image_model == "nano_banana_2_lite"


def test_chain_so_com_vazios_mantem_modelo_unico():
    cfg = F._resolve_config({"flow": {
        "image_model_dp": "nano_banana_2",
        "image_model_chain": ["", "   "],
    }})
    assert cfg.image_model_chain is None
    assert cfg.image_model == "nano_banana_2"


# ------------------------------------------------------- fallback E2E
class FakeDPQuota(FakeDP):
    """Bate o limite nos modelos de `esgotados` (nesses, submit_image_job levanta
    erro de cota). Registra o modelo usado em cada submit."""

    def __init__(self, esgotados: set[str]):
        super().__init__()
        self.esgotados = set(esgotados)
        self.models_used: list[str] = []

    def submit_image_job(self, project_id, *, prompt, model="nano_banana_2",
                         aspect="16:9", account_id=None, **kw):
        self.models_used.append(model)
        if model in self.esgotados:
            raise DPError(f"Job terminou em 'failed': quota exceeded ({model})")
        return super().submit_image_job(project_id, prompt=prompt, model=model,
                                        aspect=aspect, account_id=account_id, **kw)


class FakeDPSlowQuota(FakeDPQuota):
    """Mantem varios workers dentro do submit falho para reproduzir a corrida."""

    def __init__(self, esgotados: set[str], quota_delay: float = 0.05):
        super().__init__(esgotados)
        self.quota_delay = quota_delay

    def submit_image_job(self, project_id, *, prompt, model="nano_banana_2",
                         aspect="16:9", account_id=None, **kw):
        self.models_used.append(model)
        if model in self.esgotados:
            time.sleep(self.quota_delay)
            raise DPError(f"Job terminou em 'failed': quota exceeded ({model})")
        return FakeDP.submit_image_job(
            self, project_id, prompt=prompt, model=model, aspect=aspect,
            account_id=account_id, **kw,
        )


class FakeDPPollQuota(FakeDP):
    """O DP aceita o submit, mas so revela a quota no status terminal do job."""

    def __init__(self, esgotados: set[str]):
        super().__init__()
        self.esgotados = set(esgotados)
        self.models_used: list[str] = []
        self.job_models: dict[str, str] = {}

    def submit_image_job(self, project_id, *, prompt, model="nano_banana_2",
                         aspect="16:9", account_id=None, **kw):
        self.models_used.append(model)
        jid = super().submit_image_job(
            project_id, prompt=prompt, model=model, aspect=aspect,
            account_id=account_id, **kw,
        )
        self.job_models[jid] = model
        return jid

    def poll_and_download(self, job_id, out_path, *, timeout_s=1800.0,
                          interval=5.0, on_progress=None, cancel_event=None):
        if self.job_models.get(job_id) in self.esgotados:
            raise DPError(
                f"Job {job_id} terminou em 'failed': quota exceeded "
                f"({self.job_models[job_id]})"
            )
        return super().poll_and_download(
            job_id, out_path, timeout_s=timeout_s, interval=interval,
            on_progress=on_progress, cancel_event=cancel_event,
        )


class FakeDPPendingStall(FakeDP):
    """O Lite aceita o submit, mas nunca sai de pending; o modelo seguinte funciona."""

    def __init__(self):
        super().__init__()
        self.models_used: list[str] = []
        self.job_models: dict[str, str] = {}

    def submit_image_job(self, project_id, *, prompt, model="nano_banana_2",
                         aspect="16:9", account_id=None, **kw):
        self.models_used.append(model)
        jid = super().submit_image_job(
            project_id, prompt=prompt, model=model, aspect=aspect,
            account_id=account_id, **kw,
        )
        self.job_models[jid] = model
        return jid

    def poll_and_download(self, job_id, out_path, *, timeout_s=1800.0,
                          interval=5.0, on_progress=None, cancel_event=None):
        if self.job_models.get(job_id) == "nano_banana_2_lite":
            while cancel_event is None or not cancel_event.is_set():
                if on_progress:
                    on_progress("pending", 0.0)
                time.sleep(0.01)
            self.cancel_job(job_id)
            raise DPError(
                f"Job {job_id} abortado (fila do DP afogada/parada; "
                "cancelado no Dark Planner)"
            )
        return super().poll_and_download(
            job_id, out_path, timeout_s=timeout_s, interval=interval,
            on_progress=on_progress, cancel_event=cancel_event,
        )


def test_fallback_cai_pro_proximo_quando_lite_esgota(monkeypatch, tmp_path):
    dp = FakeDPQuota(esgotados={"nano_banana_2_lite"})
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    chain = ["nano_banana_2_lite", "nano_banana_2", "nano_banana_pro"]
    beats = [_flow_beat(1, "cena A", "motion a"), _flow_beat(2, "cena B", "motion b")]
    spec = _spec(beats)

    stats = F.resolve_flow(spec, tmp_path, {"flow": {"image_model_chain": chain}}, images_only=True)

    # ambas as imagens sairam (nao travou)
    for b in spec.beats:
        assert b.image_file and Path(b.image_file).exists()
    assert stats["failed"] == 0
    # STICKY: o lite so foi tentado UMA vez (na 1a imagem); a 2a ja pulou pro 2
    assert dp.models_used.count("nano_banana_2_lite") == 1
    # nano_banana_2 gerou as duas (2 sucessos)
    assert dp.models_used.count("nano_banana_2") == 2
    assert stats.get("model_fallbacks", 0) == 1  # 1 evento de esgotamento
    assert all(b.image_model == "nano_banana_2" for b in spec.beats)


def test_fallback_ate_o_pro_quando_lite_e_2_esgotam(monkeypatch, tmp_path):
    dp = FakeDPQuota(esgotados={"nano_banana_2_lite", "nano_banana_2"})
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    chain = ["nano_banana_2_lite", "nano_banana_2", "nano_banana_pro"]
    spec = _spec([_flow_beat(1, "cena unica", "motion")])

    stats = F.resolve_flow(spec, tmp_path, {"flow": {"image_model_chain": chain}}, images_only=True)

    assert spec.beats[0].image_file and Path(spec.beats[0].image_file).exists()
    assert stats["failed"] == 0
    assert dp.models_used == ["nano_banana_2_lite", "nano_banana_2", "nano_banana_pro"]
    assert spec.beats[0].image_model == "nano_banana_pro"


def test_fallback_single_flight_sonda_lite_uma_vez(monkeypatch, tmp_path):
    dp = FakeDPSlowQuota(esgotados={"nano_banana_2_lite"}, quota_delay=0.05)
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    beats = [_flow_beat(i, f"cena {i}", f"motion {i}") for i in range(1, 9)]

    stats = F.resolve_flow(
        _spec(beats), tmp_path,
        {"flow": {"image_model_chain": CHAIN}}, images_only=True,
    )

    assert dp.models_used.count("nano_banana_2_lite") == 1
    assert dp.models_used.count("nano_banana_2") == 8
    assert stats["failed"] == 0


def test_fallback_funciona_quando_quota_aparece_no_poll(monkeypatch, tmp_path):
    dp = FakeDPPollQuota(esgotados={"nano_banana_2_lite"})
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    spec = _spec([_flow_beat(1, "cena", "motion")])

    stats = F.resolve_flow(
        spec, tmp_path,
        {"flow": {"image_model_chain": CHAIN}}, images_only=True,
    )

    assert stats["failed"] == 0
    assert dp.models_used == ["nano_banana_2_lite", "nano_banana_2"]
    assert spec.beats[0].image_model == "nano_banana_2"


def test_fallback_cancela_lite_preso_em_pending_e_tenta_modelo_seguinte(
        monkeypatch, tmp_path):
    """Lite preso em pending SEMPRE: insiste no Lite 1x, so entao cai pro proximo."""
    dp = FakeDPPendingStall()
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    spec = _spec([_flow_beat(1, "cena", "motion")])

    stats = F.resolve_flow(
        spec, tmp_path,
        {"flow": {
            "image_model_chain": CHAIN,
            "stall_abort_s": 1,
            "max_in_flight": 4,
        }},
        images_only=True,
    )

    assert stats["failed"] == 0
    # re-tenta o MESMO modelo antes de queimar a cadeia (stall_retries=1)
    assert dp.models_used == [
        "nano_banana_2_lite", "nano_banana_2_lite", "nano_banana_2",
    ]
    assert dp.cancelled_jobs == ["img_1", "img_2"]
    assert spec.beats[0].image_file and Path(spec.beats[0].image_file).exists()
    assert spec.beats[0].image_model == "nano_banana_2"


def test_stall_isolado_nao_queima_a_cadeia_de_modelos(monkeypatch, tmp_path):
    """Regressao do incidente 2026-08-05.

    A fila do DP grátis despacha em SERIE e parqueia job saudavel em 'pending'
    por 200-310s. Um unico stall desses aposentava o modelo -> lite/2/pro caiam
    em 3 janelas seguidas e as 33 cenas morriam com "Ultimo erro: None" (nenhum
    modelo tinha errado de verdade). Agora o stall re-tenta o MESMO modelo: se a
    fila destrava, o topo da cadeia entrega e nada e queimado.
    """
    class FakeDPStallUmaVez(FakeDPPendingStall):
        """Primeiro job trava em pending; do segundo em diante a fila anda."""

        def __init__(self):
            super().__init__()
            self.stalls = 0

        def poll_and_download(self, job_id, out_path, **kw):
            if (self.job_models.get(job_id) == "nano_banana_2_lite"
                    and self.stalls == 0):
                self.stalls += 1
                self.job_models[job_id] = "_stalled"   # tira do caminho do super
                cancel_event = kw.get("cancel_event")
                on_progress = kw.get("on_progress")
                while cancel_event is None or not cancel_event.is_set():
                    if on_progress:
                        on_progress("pending", 0.0)
                    time.sleep(0.01)
                self.cancel_job(job_id)
                raise DPError(
                    f"Job {job_id} abortado (fila do DP afogada/parada; "
                    "cancelado no Dark Planner)"
                )
            return FakeDP.poll_and_download(self, job_id, out_path, **kw)

    dp = FakeDPStallUmaVez()
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    spec = _spec([_flow_beat(1, "cena", "motion")])

    stats = F.resolve_flow(
        spec, tmp_path,
        {"flow": {
            "image_model_chain": CHAIN,
            "stall_abort_s": 1,
            "max_in_flight": 4,
        }},
        images_only=True,
    )

    assert stats["failed"] == 0
    assert dp.models_used == ["nano_banana_2_lite", "nano_banana_2_lite"]
    assert spec.beats[0].image_model == "nano_banana_2_lite"  # cadeia intacta
    assert spec.beats[0].image_file and Path(spec.beats[0].image_file).exists()


def test_regeneracao_de_ref_tambem_faz_fallback(monkeypatch, tmp_path):
    dp = FakeDPQuota(esgotados={"nano_banana_2_lite"})
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    beat = _flow_beat(1, "cena", "movimento")
    image = tmp_path / "flow_images" / "beat_001.jpg"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"antiga")
    beat.image_file = str(image)
    beat.image_job_id = None

    stats = F.resolve_flow(
        _spec([beat]), tmp_path,
        {"flow": {"image_model_chain": CHAIN}},
    )

    assert stats["failed"] == 0
    assert beat.image_model == "nano_banana_2"
    assert beat.image_job_id
    assert dp.video_submits


def test_regeneracao_de_ref_nao_faz_fallback_em_safety(monkeypatch, tmp_path):
    class FakeDPSafetyRef(FakeDP):
        def __init__(self):
            super().__init__()
            self.models_used: list[str] = []

        def submit_image_job(self, project_id, *, prompt, model="nano_banana_2", **kw):
            self.models_used.append(model)
            raise DPError("Job terminou em 'failed': safety filter blocked")

    dp = FakeDPSafetyRef()
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    beat = _flow_beat(1, "cena", "movimento")
    image = tmp_path / "flow_images" / "beat_001.jpg"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"antiga")
    beat.image_file = str(image)

    stats = F.resolve_flow(
        _spec([beat]), tmp_path,
        {"flow": {"image_model_chain": CHAIN}},
    )

    assert stats["failed"] == 1
    assert set(dp.models_used) == {"nano_banana_2_lite"}


def test_beat_persiste_modelo_vencedor():
    beat = _flow_beat(1, "cena")
    beat.image_model = "nano_banana_pro"

    restored = type(beat).from_dict(beat.to_dict())

    assert getattr(restored, "image_model", None) == "nano_banana_pro"


def test_erro_que_nao_e_limite_nao_faz_fallback(monkeypatch, tmp_path):
    """Erro que NAO e de cota (ex.: safety filter) NAO deve cair de modelo —
    propaga como falha real, igual antes."""
    class FakeDPSafety(FakeDP):
        def submit_image_job(self, project_id, *, prompt, model="nano_banana_2", **kw):
            raise DPError("Job terminou em 'failed': safety filter blocked")
    dp = FakeDPSafety()
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    chain = ["nano_banana_2_lite", "nano_banana_2", "nano_banana_pro"]
    spec = _spec([_flow_beat(1, "cena", "motion")])

    stats = F.resolve_flow(spec, tmp_path, {"flow": {"image_model_chain": chain}}, images_only=True)
    # nao caiu de modelo (nao e limite) -> a imagem falhou de verdade
    assert stats["failed"] == 1
