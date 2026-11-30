from __future__ import annotations

import threading

import pytest

from auto_channel.flow_dp_backend import DPDesktopClient, DPError


def test_poll_job_cancels_remote_job_when_local_stall_guard_fires(monkeypatch):
    """Cancelar o poll local tambem precisa cancelar o job no DP; caso contrario ele
    continua pendente e pode consumir credito depois que o video ja falhou."""
    client = DPDesktopClient(api_key="test-key")
    cancelled: list[str] = []
    cancel_event = threading.Event()
    cancel_event.set()
    monkeypatch.setattr(client, "cancel_job", lambda job_id: cancelled.append(job_id))

    with pytest.raises(DPError, match="cancelado no Dark Planner"):
        client.poll_job("job-stalled", cancel_event=cancel_event, interval=0)

    assert cancelled == ["job-stalled"]
