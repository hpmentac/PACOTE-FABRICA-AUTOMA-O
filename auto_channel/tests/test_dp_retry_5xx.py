"""Retry de 5xx no DarkPlannerClient._request + poll robusto.

O BBB teve um incidente: um job COMPLETOU no servidor mas um poll devolveu 500
transitório e o job foi pra quarentena à toa. Aqui travamos que:
- 5xx é TRANSITÓRIO: backoff e retenta (só desiste na última tentativa);
- 4xx (≠429) é PERMANENTE: levanta na hora, sem retry;
- poll_job não morre num getStatus transitório: o job segue no servidor.
"""
from __future__ import annotations

import pytest

from auto_channel.darkplanner_client import DarkPlannerClient, DarkPlannerError


class _Resp:
    def __init__(self, status, json_data=None, *, bad_json=False):
        self.status_code = status
        self._json = json_data if json_data is not None else {}
        self._bad_json = bad_json
        self.headers = {"content-type": "application/json"}

    def json(self):
        if self._bad_json:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")  # JSONDecodeError ⊂ ValueError
        return self._json

    @property
    def text(self):
        return ""


class _Session:
    """Session fake: devolve os status da lista `plan`, um por chamada."""

    def __init__(self, plan):
        self.headers = {}
        self.plan = list(plan)
        self.calls = 0

    def request(self, method, url, **kwargs):
        self.calls += 1
        item = self.plan.pop(0)
        if isinstance(item, Exception):
            raise item
        if item == "BADJSON":  # 200 com corpo que não parseia (servidor sob carga)
            return _Resp(200, bad_json=True)
        status, body = item
        return _Resp(status, body)


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    # Zera os backoffs (5/10/20/40s) pra o teste rodar instantâneo.
    monkeypatch.setattr("auto_channel.darkplanner_client.time.sleep", lambda *_: None)


def _client(plan):
    return DarkPlannerClient("dpk_teste", session=_Session(plan))


def test_5xx_transitorio_retenta_e_sucede():
    # 2 quinhentos seguidos, depois 200 -> deve retornar o corpo do 200.
    c = _client([(500, {"error": "erro interno"}),
                 (503, {"error": "indisponível"}),
                 (200, {"ok": True})])
    assert c._request("GET", "/usage") == {"ok": True}
    assert c._session.calls == 3  # 2 falhas + 1 sucesso


def test_5xx_persistente_levanta_apos_5_tentativas():
    c = _client([(500, {}) for _ in range(5)])
    with pytest.raises(DarkPlannerError):
        c._request("GET", "/usage")
    assert c._session.calls == 5  # esgotou as tentativas


def test_4xx_nao_429_nao_retenta():
    # 401 (key inválida) é permanente: 1 chamada só, sem retry.
    c = _client([(401, {"error": "key inválida"}), (200, {"ok": True})])
    with pytest.raises(DarkPlannerError):
        c._request("GET", "/usage")
    assert c._session.calls == 1


def test_429_retenta():
    c = _client([(429, {}), (429, {}), (200, {"ok": True})])
    assert c._request("GET", "/usage") == {"ok": True}
    assert c._session.calls == 3


def test_json_malformado_em_200_e_transitorio():
    # 200 com corpo inválido (JSONDecodeError) é tratado como transitório: retenta
    # e sucede no 200 bom. _request NUNCA propaga exceção fora de DarkPlannerError.
    c = _client(["BADJSON", "BADJSON", (200, {"ok": True})])
    assert c._request("GET", "/status/x") == {"ok": True}
    assert c._session.calls == 3


def test_json_malformado_persistente_levanta_darkplanner_error():
    # Nunca escapa como JSONDecodeError cru (senão derrubaria o poll_job).
    c = _client(["BADJSON"] * 5)
    with pytest.raises(DarkPlannerError):
        c._request("GET", "/status/x")


def test_poll_sobrevive_a_json_malformado():
    # get_status #1: 200 malformado 5× (esgota o retry -> DarkPlannerError) -> poll
    # engole e tenta de novo; #2: completed. O poll NÃO morre com JSON quebrado.
    plan = ["BADJSON"] * 5 + [(200, {"status": "completed"})]
    c = _client(plan)
    c.poll_job("job_y", timeout_s=100, interval=0)
    assert c._session.calls == 6


def test_poll_sobrevive_a_getstatus_transitorio():
    # 1º status: 500 (transitório, mas persistente o bastante pra estourar o retry
    # do _request e levantar) -> o poll NÃO morre, tenta de novo -> completed.
    plan = [(500, {}) for _ in range(5)]  # get_status #1 estoura o retry interno
    plan += [(200, {"status": "completed"})]  # get_status #2: pronto
    c = _client(plan)
    c.poll_job("job_x", timeout_s=100, interval=0)  # não deve levantar
    assert c._session.calls == 6
