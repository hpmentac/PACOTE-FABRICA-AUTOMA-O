from __future__ import annotations

import json
from pathlib import Path

from auto_channel import syntax_delivery
from auto_channel.worker import Worker


def test_deliver_output_copies_video_to_syntax_prontos(tmp_path):
    inbox = tmp_path / "runs" / "_syntax_inbox"
    inbox.mkdir(parents=True)
    script = inbox / "20260704_video.txt"
    script.write_text("roteiro", encoding="utf-8")
    canal = tmp_path / "Canal Syntax"
    meta = {
        "title": "A Costureira e o Corpete",
        "pipeline_item_id": "card-123",
        "canal_pasta": str(canal),
        "ciclo": "Ciclo 01",
        "numero_video": 7,
        "batch": "lote-a",
    }
    script.with_suffix(".syntax_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    video = tmp_path / "runs" / "run1" / "video.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"mp4")

    result = syntax_delivery.deliver_output(
        {"script_file": str(script), "job_id": "job-abc"},
        str(video),
    )

    expected = canal / "Ciclo 01" / "prontos" / "video 7 - A Costureira e o Corpete.mp4"
    assert result["delivered"] is True
    assert Path(result["delivered_video"]) == expected
    assert expected.read_bytes() == b"mp4"
    saved_meta = json.loads(script.with_suffix(".syntax_meta.json").read_text(encoding="utf-8"))
    assert saved_meta["delivered_video"] == str(expected)
    assert saved_meta["job_id"] == "job-abc"


def test_deliver_output_noops_without_syntax_meta(tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"mp4")

    result = syntax_delivery.deliver_output(
        {"script_file": str(tmp_path / "plain_script.txt")},
        str(video),
    )

    assert result["delivered"] is False
    assert result["reason"] == "syntax_meta_missing"


def test_patch_syntax_card_updates_pipeline_item(monkeypatch):
    calls = []

    def fake_http(method, url, *, headers=None, body=None):
        calls.append({"method": method, "url": url, "headers": headers or {}, "body": body})
        return 204, b""

    monkeypatch.setenv("SUPABASE_URL", "https://syntax.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon-key")

    result = syntax_delivery.patch_syntax_card({
        "pipeline_item_id": "card-123",
        "payload": {"user_access_token": "access-1"},
    }, http_request=fake_http)

    assert result["patched"] is True
    assert calls[0]["method"] == "PATCH"
    assert calls[0]["url"] == "https://syntax.supabase.co/rest/v1/pipeline_items?id=eq.card-123"
    assert calls[0]["headers"]["Authorization"] == "Bearer access-1"
    assert calls[0]["body"] == {"stage": "editing", "status": "on_track"}


def test_patch_syntax_card_refreshes_on_401(monkeypatch):
    calls = []

    def fake_http(method, url, *, headers=None, body=None):
        calls.append({"method": method, "url": url, "headers": headers or {}, "body": body})
        if len(calls) == 1:
            return 401, b"expired"
        if "/auth/v1/token" in url:
            return 200, b'{"access_token":"access-2"}'
        return 204, b""

    monkeypatch.setenv("SUPABASE_URL", "https://syntax.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon-key")

    result = syntax_delivery.patch_syntax_card({
        "pipeline_item_id": "card-123",
        "payload": {
            "user_access_token": "access-1",
            "user_refresh_token": "refresh-1",
        },
    }, http_request=fake_http)

    assert result["patched"] is True
    assert result["refreshed"] is True
    assert [call["method"] for call in calls] == ["PATCH", "POST", "PATCH"]
    assert calls[1]["body"] == {"refresh_token": "refresh-1"}
    assert calls[2]["headers"]["Authorization"] == "Bearer access-2"


def test_worker_delivers_syntax_output_before_complete(monkeypatch, tmp_path):
    calls = []

    def fake_deliver(job, video_path):
        calls.append((job["job_id"], video_path))
        return {"delivered": True, "delivered_video": str(tmp_path / "prontos" / "v.mp4")}

    monkeypatch.setattr("auto_channel.worker.deliver_output", fake_deliver)

    job = {"job_id": "job-1", "script_file": str(tmp_path / "r.txt")}
    worker = Worker("w1")
    result = worker._deliver_syntax_output(job, str(tmp_path / "video.mp4"))

    assert result["delivered"] is True
    assert calls == [("job-1", str(tmp_path / "video.mp4"))]
