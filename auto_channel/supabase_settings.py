"""Lê configurações do Supabase (system_settings) usando o user_access_token
(JWT) que vem no payload do webhook do Syntax — sem depender de chave em .env.

Hoje expõe `get_darkplanner_key`: busca a `darkplanner_api_key` (formato canônico
`{apiKey, baseUrl}`) autenticado como o usuário. 401 NÃO renova o refresh
(isso derruba o login do Syntax). Falha SILENCIOSA (retorna None) — o
chamador cai pro DARKPLANNER_API_KEY do ambiente.
"""
from __future__ import annotations

import json
import os
from typing import Any

import requests

_TIMEOUT = 15


def _env(name: str, override: str | None) -> str:
    return override if override is not None else (os.environ.get(name) or "")


def _extract_api_key(rows: Any) -> str | None:
    """rows = resposta do REST (lista de {value}); value = {apiKey,baseUrl} ou
    string JSON com o mesmo formato. Retorna apiKey ou None."""
    if not isinstance(rows, list) or not rows:
        return None
    value = rows[0].get("value") if isinstance(rows[0], dict) else None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return value or None
    if isinstance(value, dict):
        key = value.get("apiKey")
        return str(key) if key else None
    return str(value) if value else None


def _refresh_access_token(session, base: str, anon: str, refresh_token: str) -> str | None:
    url = f"{base}/auth/v1/token?grant_type=refresh_token"
    resp = session.post(url, headers={"apikey": anon, "Content-Type": "application/json"},
                        json={"refresh_token": refresh_token}, timeout=_TIMEOUT)
    if resp.status_code != 200:
        return None
    tok = resp.json().get("access_token")
    return str(tok) if tok else None


def get_darkplanner_key(access_token: str, refresh_token: str | None = None, *,
                        supabase_url: str | None = None, anon_key: str | None = None,
                        session=None) -> str | None:
    """Lê system_settings.darkplanner_api_key autenticado como o usuário do JWT.
    401 devolve None (fallback DARKPLANNER_API_KEY). ``refresh_token`` e
    ignorado de proposito: gasta-lo no GoTrue derruba o login do Syntax.
    Nunca levanta."""
    _ = refresh_token
    if not access_token:
        return None
    base = _env("SUPABASE_URL", supabase_url).rstrip("/")
    anon = _env("SUPABASE_ANON_KEY", anon_key)
    if not base or not anon:
        return None
    sess = session or requests.Session()
    url = (f"{base}/rest/v1/system_settings"
           "?key=eq.darkplanner_api_key&select=value")

    def _fetch(jwt: str):
        return sess.get(url, headers={"apikey": anon, "Authorization": f"Bearer {jwt}"},
                        timeout=_TIMEOUT)

    try:
        # Sem refresh: gastar o token da sessao do Syntax derruba o login.
        # 401 -> None -> DARKPLANNER_API_KEY do env.
        resp = _fetch(access_token)
        if resp.status_code != 200:
            return None
        return _extract_api_key(resp.json())
    except Exception:  # noqa: BLE001 — fallback silencioso pro env; nunca derruba o pipeline
        return None


def resolve_darkplanner_key(script_file: str | None, *, supabase_url: str | None = None,
                            anon_key: str | None = None, session=None) -> str | None:
    """Ponte run.py → Supabase: acha o `.syntax_meta.json` irmão do roteiro
    (gravado pelo bridge com o payload inteiro do Syntax), extrai o JWT do
    usuário e lê a chave DarkPlanner. None se não houver meta/JWT (o pipeline
    cai pro DARKPLANNER_API_KEY do env). Nunca levanta."""
    if not script_file:
        return None
    try:
        from .syntax_delivery import syntax_meta_path_for_script
    except ImportError:
        from auto_channel.syntax_delivery import syntax_meta_path_for_script
    try:
        meta_path = syntax_meta_path_for_script(script_file)
        if meta_path is None or not meta_path.exists():
            return None
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        payload = meta.get("payload") if isinstance(meta.get("payload"), dict) else {}
        access = payload.get("user_access_token") or meta.get("user_access_token")
        refresh = payload.get("user_refresh_token") or meta.get("user_refresh_token")
        if not access:
            return None
        return get_darkplanner_key(str(access), str(refresh) if refresh else None,
                                   supabase_url=supabase_url, anon_key=anon_key, session=session)
    except Exception:  # noqa: BLE001 — fallback silencioso pro env
        return None


def resolve_sessao_syntax(script_file: str | None) -> dict | None:
    """Sessao do usuario (access+refresh) guardada no `.syntax_meta.json` irmao
    do roteiro. None quando nao ha meta ou nao ha token. Nunca levanta.

    Mesmo caminho de `resolve_darkplanner_key` -- o meta e o UNICO lugar da
    fabrica com JWT vivo. Serve pro degrau de visao falar com o `gemini-proxy`,
    que exige sessao de usuario (as chaves do pool sao por usuario).

    O refresh vem junto de proposito: o job pode ficar horas na fila e o access
    token dura 1h. Sem o refresh, a visao morreria calada em todo job que
    esperasse -- que e exatamente a armadilha que derrubou 7 cards na 0.30.0.
    """
    if not script_file:
        return None
    try:
        try:
            from .syntax_delivery import syntax_meta_path_for_script
        except ImportError:
            from auto_channel.syntax_delivery import syntax_meta_path_for_script
        meta_path = syntax_meta_path_for_script(script_file)
        if meta_path is None or not meta_path.exists():
            return None
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        payload = meta.get("payload") if isinstance(meta.get("payload"), dict) else {}
        access = payload.get("user_access_token") or meta.get("user_access_token")
        refresh = payload.get("user_refresh_token") or meta.get("user_refresh_token")
        if not access:
            return None
        return {"access_token": str(access),
                "refresh_token": str(refresh) if refresh else None}
    except Exception:  # noqa: BLE001
        return None
