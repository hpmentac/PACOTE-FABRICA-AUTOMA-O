"""Stall guard com prova de vida COMPARTILHADA da lane (_LaneHealth).

Incidente real (PC do socio, 2026-07-23): com a cadeia de modelos ativa, cada
imagem ganhava um _StallGuard PRIVADO que so enxergava o proprio job. Numa fila
lenta-mas-VIVA (1 conta, 8 em voo, despacho serial do DP), os ultimos jobs da
onda sempre passavam de 120s em 'pending' -> guard abortava job sao, cancelava
no DP (perdendo posicao de fila), logava "conta morta" com a lane produzindo
imagem, e o fallback aposentava lite -> 2 -> pro por engano (queimando credito).

Semantica correta: a lane so esta MORTA quando (a) nada saiu de 'pending' na
janela E (b) nenhum job esta processando agora. Progresso de QUALQUER job da
conta segura os guards de todos.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

import auto_channel.flow_runner_dp as F
from auto_channel.flow_dp_backend import DPError

from auto_channel.tests.test_flow_runner_dp import FakeDP, _flow_beat, _spec


# ------------------------------------------------------------------ E2E: o bug
class FakeSerialQueueDP(FakeDP):
    """Fila SERIAL e lenta mas VIVA: 1 job processa por vez (~0.12s cada).
    Os demais esperam em 'pending' — igual o DP real com despacho anti-burst."""

    def __init__(self):
        super().__init__()
        self._gate = threading.Semaphore(1)
        self.models_used: list[str] = []

    def submit_image_job(self, project_id, *, prompt, model="nano_banana_2",
                         aspect="16:9", account_id=None, **kw):
        self.models_used.append(model)
        return super().submit_image_job(project_id, prompt=prompt, model=model,
                                        aspect=aspect, account_id=account_id, **kw)

    def poll_and_download(self, job_id, out_path, *, timeout_s=1800.0,
                          interval=5.0, on_progress=None, cancel_event=None):
        # espera a vez (pending), honrando o cancel_event como o cliente real
        while not self._gate.acquire(timeout=0.02):
            if cancel_event is not None and cancel_event.is_set():
                raise DPError(
                    f"Job {job_id} abortado (fila do DP afogada/parada; "
                    f"cancelado no Dark Planner)")
            if on_progress:
                on_progress("pending", 0.0)
        try:
            if cancel_event is not None and cancel_event.is_set():
                raise DPError(
                    f"Job {job_id} abortado (fila do DP afogada/parada; "
                    f"cancelado no Dark Planner)")
            if on_progress:
                on_progress("processing", 0.0)
            time.sleep(0.20)
            if on_progress:
                on_progress("done", 0.20)
            p = Path(out_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"\x00")
            return job_id, p
        finally:
            self._gate.release()


def test_fila_lenta_mas_viva_nao_dispara_stall_nem_fallback(tmp_path, monkeypatch):
    """Reproducao do incidente: 10 imagens seriais (~2s total) com janela de
    1.0s (piso do guard). A lane progride o tempo TODO -> nenhum guard pode abortar e o modelo
    preferido NUNCA pode ser aposentado."""
    dp = FakeSerialQueueDP()
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    beats = [_flow_beat(i, f"cena {i}", f"motion {i}") for i in range(1, 11)]
    spec = _spec(beats)

    stats = F.resolve_flow(spec, tmp_path, {"flow": {
        "image_model_chain": ["nano_banana_2_lite", "nano_banana_2"],
        "stall_abort_s": 1.0,
    }}, images_only=True)

    assert stats["failed"] == 0
    for b in spec.beats:
        assert b.image_file and Path(b.image_file).exists()
    # o modelo preferido atendeu TUDO — sem fallback espurio, sem re-submits
    assert set(dp.models_used) == {"nano_banana_2_lite"}, dp.models_used
    assert stats.get("model_fallbacks", 0) == 0


def test_fila_congelada_com_cadeia_ainda_aborta(tmp_path, monkeypatch):
    """Conta MORTA de verdade (nada sai de pending nunca): mesmo com a cadeia,
    os guards disparam e o run nao fica pendurado ate o timeout de 600s/beat."""
    class FrozenDP(FakeDP):
        def __init__(self):
            super().__init__()
            self.models_used: list[str] = []

        def submit_image_job(self, project_id, *, prompt, model="nano_banana_2",
                             aspect="16:9", account_id=None, **kw):
            self.models_used.append(model)
            return super().submit_image_job(project_id, prompt=prompt, model=model,
                                            aspect=aspect, account_id=account_id, **kw)

        def poll_and_download(self, job_id, out_path, *, timeout_s=1800.0,
                              interval=5.0, on_progress=None, cancel_event=None):
            elapsed = 0.0
            while elapsed < 5.0:
                if cancel_event is not None and cancel_event.is_set():
                    raise DPError(
                        f"Job {job_id} abortado (fila do DP afogada/parada; "
                        f"cancelado no Dark Planner)")
                if on_progress:
                    on_progress("pending", elapsed)
                time.sleep(0.02)
                elapsed += 0.02
            raise DPError("timeout")

    dp = FrozenDP()
    monkeypatch.setattr(F, "_make_client", lambda opts: dp)
    spec = _spec([_flow_beat(1, "p1"), _flow_beat(2, "p2")])
    stats = F.resolve_flow(spec, tmp_path, {"flow": {
        "image_model_chain": ["nano_banana_2_lite", "nano_banana_2"],
        "stall_abort_s": 1.0,
    }}, images_only=True)
    # congelou de verdade: os 2 beats falham (depois de tentar a cadeia), rapido
    assert stats["failed"] == 2
    # e a cadeia foi de fato percorrida (lite E 2 tentados)
    assert "nano_banana_2" in dp.models_used


# ------------------------------------------------------- unidade: _LaneHealth
def test_progresso_de_outro_job_segura_guard_privado():
    """O coracao do fix: job B esta pending ha mais que a janela, mas o job A
    (mesma lane) progrediu ha pouco -> o guard de B NAO dispara."""
    health = F._LaneHealth()
    with F._StallGuard(1.0, lane_keys={"L"}, health=health) as guard_a, \
         F._StallGuard(1.0, lane_keys={"L"}, health=health) as guard_b:
        cb_a = guard_a.wrap(None, lane_key="L")
        _cb_b = guard_b.wrap(None, lane_key="L")  # B nunca recebe status
        fim = time.monotonic() + 1.6
        while time.monotonic() < fim:
            cb_a("processing", 0.0)   # A progredindo continuamente
            time.sleep(0.05)
        assert not guard_b.cancel_event.is_set()
        assert not guard_a.cancel_event.is_set()


def test_job_processando_AGORA_segura_a_lane_sem_novas_transicoes():
    """A viu 'processing' UMA vez e ficou la (imagem lenta): sem novos callbacks,
    a lane tem 1 job ativo -> guard de B nao dispara enquanto A processa."""
    health = F._LaneHealth()
    with F._StallGuard(1.0, lane_keys={"L"}, health=health) as guard_a, \
         F._StallGuard(1.0, lane_keys={"L"}, health=health) as guard_b:
        cb_a = guard_a.wrap(None, lane_key="L")
        cb_a("processing", 0.0)   # unica transicao; A segue ocupado
        time.sleep(1.5)
        assert not guard_b.cancel_event.is_set()
    # A terminou (guard saiu de cena): job ativo some com o guard
    lp, ativos = health.snapshot("L")
    assert ativos == 0


def test_lane_morta_dispara_e_alerta_uma_vez_so(monkeypatch):
    """Nada progride: guards disparam, mas o ALERTA e logado 1x por episodio
    (no incidente real a mesma linha apareceu 5x no mesmo segundo)."""
    logs: list[str] = []
    monkeypatch.setattr(F, "_log", lambda m: logs.append(m))
    health = F._LaneHealth()
    guards = [F._StallGuard(1.0, lane_keys={"L"}, health=health) for _ in range(3)]
    for g in guards:
        g.__enter__()
    try:
        time.sleep(1.5)
        assert all(g.cancel_event.is_set() for g in guards)
        alertas = [m for m in logs if "ALERTA" in m]
        assert len(alertas) == 1, alertas
    finally:
        for g in guards:
            g.__exit__(None, None, None)


def test_tentativa_nova_ganha_janela_cheia():
    """Depois de um stall real, a tentativa do PROXIMO modelo nao pode nascer
    'ja estourada' por causa do relogio antigo da lane."""
    health = F._LaneHealth()
    # lane ficou muda no passado (nenhum touch) — guard novo comeca AGORA
    with F._StallGuard(1.0, lane_keys={"L"}, health=health) as g:
        time.sleep(0.5)
        assert not g.cancel_event.is_set()   # metade da janela: ainda nao
        time.sleep(0.9)
        assert g.cancel_event.is_set()       # janela propria vencida: dispara
