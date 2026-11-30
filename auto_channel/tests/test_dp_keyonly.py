"""DP Desktop em modo KEY-ONLY (só X-API-Key, sem token de sessão do patch).

O DarkPlanner ganhou uma API oficial com chave fixa (X-API-Key) que NÃO expira —
fim do dp_patch + dos 401 recorrentes do auto-update. As rotas de geração
(projects/jobs/media/upload) são públicas; só as internas (config/accounts)
pedem token. Estes testes travam a tolerância dessas duas chamadas internas de
startup: `get_dp_config` cai em defaults, e a resolução de conta usa o
`flow.account_id` pinado SEM tocar a rota interna /api/accounts.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from auto_channel.flow_runner_dp import _safe_dp_config, _active_accounts
from auto_channel.flow_dp_backend import DPError


class _FakeDP:
    def __init__(self, cfg=None, accounts=None, raise_cfg=False, raise_acc=False):
        self._cfg = cfg or {}
        self._accounts = accounts or []
        self._raise_cfg = raise_cfg
        self._raise_acc = raise_acc
        self.list_accounts_calls = 0

    def get_dp_config(self):
        if self._raise_cfg:
            raise DPError("401 Token de sessão inválido")
        return self._cfg

    def list_accounts(self):
        self.list_accounts_calls += 1
        if self._raise_acc:
            raise DPError("401 Token de sessão inválido")
        return self._accounts


def test_safe_config_ok():
    dp = _FakeDP(cfg={"job_poll_interval": 7})
    assert _safe_dp_config(dp) == {"job_poll_interval": 7}


def test_safe_config_401_vira_vazio():
    # rota interna sem token -> defaults (não derruba o run)
    dp = _FakeDP(raise_cfg=True)
    assert _safe_dp_config(dp) == {}


def test_active_accounts_pinado_nao_toca_rota_interna():
    dp = _FakeDP(raise_acc=True)  # se chamasse list_accounts, explodiria
    opts = SimpleNamespace(account_id="creditoia20@gmail.com")
    out = _active_accounts(dp, opts)
    assert out == [{"account_id": "creditoia20@gmail.com", "status": "active"}]
    assert dp.list_accounts_calls == 0  # KEY-ONLY: não chamou /api/accounts


def test_active_accounts_sem_pin_usa_list():
    dp = _FakeDP(accounts=[{"account_id": "a@b.com", "status": "active"}])
    opts = SimpleNamespace(account_id=None)
    assert _active_accounts(dp, opts) == [{"account_id": "a@b.com", "status": "active"}]
    assert dp.list_accounts_calls == 1


def test_active_accounts_sem_pin_sem_token_erro_amigavel():
    dp = _FakeDP(raise_acc=True)
    opts = SimpleNamespace(account_id=None)
    with pytest.raises(DPError, match="account_id"):
        _active_accounts(dp, opts)
