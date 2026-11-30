"""Testes de supabase_settings.get_darkplanner_key — lê a chave DarkPlanner do
Supabase (system_settings.darkplanner_api_key) usando o user_access_token (JWT)
do payload do webhook, com refresh do token em 401. Fallback silencioso (None)
quando não dá pra ler — o pipeline cai pro DARKPLANNER_API_KEY do env.

Sessão HTTP FAKE injetada (mesmo padrão do darkplanner_client): zero rede real.
"""
from __future__ import annotations

from auto_channel.supabase_settings import get_darkplanner_key


class FakeResp:
    def __init__(self, status_code: int, payload):
        self.status_code = status_code
        self._payload = payload
        self.text = str(payload)

    def json(self):
        return self._payload


class FakeSession:
    """Registra chamadas e devolve respostas roteadas por URL/handler."""

    def __init__(self, get_handler=None, post_handler=None):
        self.get_calls: list[dict] = []
        self.post_calls: list[dict] = []
        self._get = get_handler
        self._post = post_handler

    def get(self, url, headers=None, timeout=None):
        self.get_calls.append({"url": url, "headers": headers or {}})
        return self._get(url, headers or {}, len(self.get_calls))

    def post(self, url, headers=None, json=None, timeout=None):
        self.post_calls.append({"url": url, "headers": headers or {}, "json": json})
        return self._post(url, headers or {}, json, len(self.post_calls))


URL = "https://proj.supabase.co"
ANON = "anon-key-xyz"


def test_le_chave_com_value_objeto():
    def on_get(url, headers, n):
        assert "system_settings" in url and "darkplanner_api_key" in url
        assert headers.get("Authorization") == "Bearer good-jwt"
        assert headers.get("apikey") == ANON
        return FakeResp(200, [{"value": {"apiKey": "dpk_do_supabase", "baseUrl": "https://app.darkplanner.com.br"}}])

    sess = FakeSession(get_handler=on_get)
    key = get_darkplanner_key("good-jwt", supabase_url=URL, anon_key=ANON, session=sess)
    assert key == "dpk_do_supabase"
    assert len(sess.get_calls) == 1


def test_le_chave_com_value_string_json():
    # A coluna value pode vir como string JSON em vez de objeto.
    def on_get(url, headers, n):
        return FakeResp(200, [{"value": '{"apiKey": "dpk_string", "baseUrl": "x"}'}])

    sess = FakeSession(get_handler=on_get)
    key = get_darkplanner_key("jwt", supabase_url=URL, anon_key=ANON, session=sess)
    assert key == "dpk_string"


def test_401_dispara_refresh_e_retenta():
    def on_get(url, headers, n):
        if headers.get("Authorization") == "Bearer stale-jwt":
            return FakeResp(401, {"message": "JWT expired"})
        assert headers.get("Authorization") == "Bearer fresh-jwt"
        return FakeResp(200, [{"value": {"apiKey": "dpk_apos_refresh"}}])

    def on_post(url, headers, body, n):
        assert "auth/v1/token" in url and "grant_type=refresh_token" in url
        assert body == {"refresh_token": "my-refresh"}
        assert headers.get("apikey") == ANON
        return FakeResp(200, {"access_token": "fresh-jwt", "refresh_token": "rotated"})

    sess = FakeSession(get_handler=on_get, post_handler=on_post)
    key = get_darkplanner_key("stale-jwt", refresh_token="my-refresh",
                              supabase_url=URL, anon_key=ANON, session=sess)
    assert key == "dpk_apos_refresh"
    assert len(sess.post_calls) == 1   # refrescou 1x
    assert len(sess.get_calls) == 2    # tentou, 401, retentou


def test_401_sem_refresh_token_retorna_none():
    def on_get(url, headers, n):
        return FakeResp(401, {"message": "JWT expired"})

    sess = FakeSession(get_handler=on_get)
    key = get_darkplanner_key("stale-jwt", supabase_url=URL, anon_key=ANON, session=sess)
    assert key is None
    assert len(sess.get_calls) == 1


def test_sem_access_token_retorna_none_sem_chamar_rede():
    sess = FakeSession(get_handler=lambda *a: FakeResp(200, []))
    key = get_darkplanner_key("", supabase_url=URL, anon_key=ANON, session=sess)
    assert key is None
    assert len(sess.get_calls) == 0   # nem tentou


def test_erro_de_rede_vira_none_nao_levanta():
    def on_get(url, headers, n):
        raise ConnectionError("boom")

    sess = FakeSession(get_handler=on_get)
    key = get_darkplanner_key("jwt", supabase_url=URL, anon_key=ANON, session=sess)
    assert key is None


def test_linha_vazia_ou_value_sem_apikey_retorna_none():
    sess = FakeSession(get_handler=lambda *a: FakeResp(200, []))
    assert get_darkplanner_key("jwt", supabase_url=URL, anon_key=ANON, session=sess) is None

    sess2 = FakeSession(get_handler=lambda *a: FakeResp(200, [{"value": {"baseUrl": "x"}}]))
    assert get_darkplanner_key("jwt", supabase_url=URL, anon_key=ANON, session=sess2) is None


# ---- resolve_darkplanner_key: liga o .syntax_meta.json (JWT do payload) à leitura
import json as _json
from pathlib import Path
from auto_channel.supabase_settings import resolve_darkplanner_key


def _write_meta(tmp_path, stem, payload):
    script = tmp_path / f"{stem}.txt"
    script.write_text("roteiro", encoding="utf-8")
    meta = tmp_path / f"{stem}.syntax_meta.json"
    meta.write_text(_json.dumps({"payload": payload}), encoding="utf-8")
    return script


def test_resolve_le_jwt_do_meta_e_retorna_chave(tmp_path):
    script = _write_meta(tmp_path, "20260707_ecos", {
        "user_access_token": "jwt-do-payload", "user_refresh_token": "ref"})
    sess = FakeSession(get_handler=lambda u, h, n: FakeResp(
        200, [{"value": {"apiKey": "dpk_via_meta"}}]) if h.get("Authorization") == "Bearer jwt-do-payload"
        else FakeResp(401, {}))
    key = resolve_darkplanner_key(str(script), supabase_url=URL, anon_key=ANON, session=sess)
    assert key == "dpk_via_meta"


def test_resolve_sem_meta_retorna_none(tmp_path):
    script = tmp_path / "sem_meta.txt"
    script.write_text("roteiro", encoding="utf-8")
    assert resolve_darkplanner_key(str(script), supabase_url=URL, anon_key=ANON) is None


def test_resolve_meta_sem_token_retorna_none_sem_rede(tmp_path):
    script = _write_meta(tmp_path, "sem_token", {"canal": "x"})
    sess = FakeSession(get_handler=lambda *a: FakeResp(200, []))
    assert resolve_darkplanner_key(str(script), supabase_url=URL, anon_key=ANON, session=sess) is None
    assert len(sess.get_calls) == 0


def test_resolve_script_none_retorna_none():
    assert resolve_darkplanner_key(None, supabase_url=URL, anon_key=ANON) is None
