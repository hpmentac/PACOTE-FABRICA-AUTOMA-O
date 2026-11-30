"""Transporte visual estrito e compartilhado por uma execucao da Fabrica.

O transporte ausente significa OpenAI. Gemini existe por compatibilidade, mas
so entra quando o canal o escolhe explicitamente. O Vexira NUNCA analisa
imagem: o transporte "provider" foi removido em 2026-08-17 (decisao do
usuario) — escolhe-lo virou erro de configuracao local, sem chamada de rede.
"""
from __future__ import annotations

import collections
import json
import os
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Callable


MODELO_OPENAI_PADRAO = "gpt-5.6-luna"
MODELO_GEMINI_PADRAO = "gemini-3.5-flash-lite"
_OPENAI_URL = "https://api.openai.com/v1/chat/completions"
_ESPERAS_OPENAI = (2.0, 5.0, 12.0)
_TRANSPORTES = {"openai", "gemini"}


class VisionConfigurationError(RuntimeError):
    """Configuracao local invalida; nenhuma chamada de rede foi feita."""


class VisionTransportError(RuntimeError):
    """Falha sanitizada de transporte, sem corpo, cabecalho ou credencial."""

    def __init__(
        self,
        status: int | None,
        message: str,
        transient: bool,
        *,
        abre_circuito: bool = True,
    ):
        self.status = status
        self.category = str(message or "transport_error")
        self.transient = bool(transient)
        self.abre_circuito = bool(abre_circuito)
        rotulo = str(status) if status is not None else "rede"
        super().__init__(f"visao status={rotulo} categoria={self.category}")


def _dict(valor) -> dict:
    return valor if isinstance(valor, dict) else {}


def _positivo(valor) -> bool:
    try:
        return float(valor) > 0
    except (TypeError, ValueError):
        return False


def visao_necessaria(config: dict) -> bool:
    """Diz se esta execucao realmente passara por alguma decisao visual."""
    if not isinstance(config, dict):
        return False
    real = _dict(config.get("real_images"))
    if not real.get("vision_enabled", False):
        return False
    vd = _dict(config.get("visual_director"))
    mix = _dict(vd.get("media_mix"))
    cleanup = _dict(real.get("watermark_cleanup"))
    return bool(
        vd.get("real_em_todos", False)
        or _positivo(mix.get("real"))
        or cleanup.get("enabled", False)
    )


def _transporte(config: dict) -> str:
    real = _dict(_dict(config).get("real_images"))
    transporte = str(real.get("vision_transporte") or "openai").strip().lower()
    if transporte not in _TRANSPORTES:
        permitidos = ", ".join(sorted(_TRANSPORTES))
        raise VisionConfigurationError(
            f"Transporte de visao '{transporte}' invalido; use {permitidos}."
        )
    return transporte


def validar_config_visao(
    config: dict,
    environ: Mapping[str, str] | None = None,
) -> None:
    """Valida credenciais locais sem acessar a rede e sem fallback implicito."""
    real = _dict(_dict(config).get("real_images"))
    if not real.get("vision_enabled", False):
        return
    env = os.environ if environ is None else environ
    transporte = _transporte(config)

    if transporte == "openai":
        if not str(env.get("OPENAI_API_KEY") or "").strip():
            raise VisionConfigurationError(
                "OpenAI sem chave. Configure em Syntax > Configuracoes > "
                "OpenAI - Visao do acervo."
            )
        return

    sessao = _dict(real.get("sessao"))
    if not str(sessao.get("access_token") or "").strip():
        raise VisionConfigurationError(
            "Gemini selecionado, mas a sessao do Syntax esta indisponivel."
        )
    if not str(env.get("SUPABASE_URL") or "").strip() or not str(
        env.get("SUPABASE_ANON_KEY") or ""
    ).strip():
        raise VisionConfigurationError(
            "Gemini selecionado, mas SUPABASE_URL/SUPABASE_ANON_KEY estao ausentes."
        )


class VisionSession:
    """Circuit breaker e contagem de uma unica execucao de video."""

    def __init__(
        self,
        transport: str,
        model: str,
        request_fn: Callable[[str, str], str],
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
    ):
        self.transport = transport
        self.model = model
        self._request_fn = request_fn
        self._sleep = sleep_fn
        self._condition = threading.Condition()
        self._state = "new"  # new -> probing -> ready | open
        self._reason: VisionTransportError | None = None
        self._calls: collections.Counter[str] = collections.Counter()
        self._local_failures: collections.Counter[str] = collections.Counter()

    def _circuit_error(self) -> VisionTransportError:
        reason = self._reason
        if reason is None:
            return VisionTransportError(None, "circuit_open", transient=False)
        return VisionTransportError(reason.status, reason.category, reason.transient)

    def _wait_or_claim_probe(self) -> bool:
        with self._condition:
            while self._state == "probing":
                self._condition.wait()
            if self._state == "open":
                raise self._circuit_error()
            if self._state == "new":
                self._state = "probing"
                return True
            return False

    def _open(self, error: VisionTransportError) -> None:
        with self._condition:
            if self._reason is None:
                self._reason = error
            self._state = "open"
            self._condition.notify_all()

    def _mark_ready(self, was_probe: bool) -> None:
        if not was_probe:
            return
        with self._condition:
            if self._state == "probing":
                self._state = "ready"
            self._condition.notify_all()

    def _ensure_not_open(self) -> None:
        with self._condition:
            if self._state == "open":
                raise self._circuit_error()

    def _ask_with_retry(self, b64: str, prompt: str, *, etapa: str) -> str:
        ultimo: VisionTransportError | None = None
        for tentativa in range(len(_ESPERAS_OPENAI) + 1):
            self._ensure_not_open()
            with self._condition:
                self._calls[str(etapa)] += 1
            try:
                resposta = self._request_fn(b64, prompt)
                if not isinstance(resposta, str):
                    raise VisionTransportError(
                        None, "malformed_response", transient=False
                    )
                return resposta
            except VisionTransportError as exc:
                ultimo = exc
            except Exception as exc:  # noqa: BLE001 - fronteira de rede injetavel
                ultimo = VisionTransportError(None, "network", transient=True)
                ultimo.__cause__ = exc

            if not ultimo.transient or tentativa >= len(_ESPERAS_OPENAI):
                raise ultimo
            self._sleep(_ESPERAS_OPENAI[tentativa])

        raise ultimo or VisionTransportError(None, "network", transient=True)

    def ask(self, b64: str, prompt: str, *, etapa: str) -> str:
        was_probe = self._wait_or_claim_probe()
        try:
            resposta = self._ask_with_retry(b64, prompt, etapa=etapa)
        except VisionTransportError as exc:
            if exc.abre_circuito:
                self._open(exc)
            else:
                with self._condition:
                    self._local_failures[exc.category] += 1
                # Um painel invalido nao diz que chave/modelo/transporte cairam.
                # Se ele era a sonda inicial, libera as outras threads em ready.
                self._mark_ready(was_probe)
            raise
        self._mark_ready(was_probe)
        return resposta

    def snapshot(self) -> dict[str, object]:
        with self._condition:
            chamadas = dict(self._calls)
            reason = self._reason
            return {
                "transporte": self.transport,
                "modelo": self.model,
                "chamadas": chamadas,
                "total": sum(chamadas.values()),
                "circuito": "aberto" if self._state == "open" else "fechado",
                "status": reason.status if reason else None,
                "categoria": reason.category if reason else None,
                "falhas_locais": dict(self._local_failures),
            }


def _status_error(status: int) -> VisionTransportError:
    if status == 429:
        return VisionTransportError(status, "rate_limit", transient=True)
    if status >= 500:
        return VisionTransportError(status, "server_error", transient=True)
    if status == 401:
        return VisionTransportError(status, "authentication", transient=False)
    if status == 403:
        return VisionTransportError(status, "permission_or_quota", transient=False)
    return VisionTransportError(status, "http_error", transient=False)


_CODIGOS_IMAGEM_LOCAIS = {
    "invalid_image",
    "invalid_image_url",
    "unsupported_image",
    "image_too_large",
    "content_policy_violation",
    "moderation_blocked",
    "safety_violation",
}


def _erro_openai_http(exc: urllib.error.HTTPError) -> VisionTransportError:
    """Classifica somente categorias fixas e descarta o corpo imediatamente."""
    status = int(exc.code)
    if status != 400:
        return _status_error(status)
    try:
        bruto = exc.read(64 * 1024)
        payload = json.loads(bruto)
        erro = _dict(_dict(payload).get("error"))
    except Exception:  # noqa: BLE001 - corpo externo pode nem ser JSON
        erro = {}

    codigo = str(erro.get("code") or "").strip().lower()
    mensagem = str(erro.get("message") or "").strip().lower()
    if codigo in _CODIGOS_IMAGEM_LOCAIS:
        categoria = (
            "image_policy"
            if codigo in {
                "content_policy_violation",
                "moderation_blocked",
                "safety_violation",
            }
            else "invalid_image"
        )
        return VisionTransportError(
            status,
            categoria,
            transient=False,
            abre_circuito=False,
        )
    if "image" in mensagem and any(
        trecho in mensagem
        for trecho in (
            "not allowed",
            "safety system",
            "content policy",
            "moderation",
            "nsfw",
            "captcha",
        )
    ):
        return VisionTransportError(
            status,
            "image_policy",
            transient=False,
            abre_circuito=False,
        )
    if any(
        trecho in mensagem
        for trecho in (
            "invalid image",
            "unsupported image",
            "image data",
            "image format",
            "image too large",
        )
    ):
        return VisionTransportError(
            status,
            "invalid_image",
            transient=False,
            abre_circuito=False,
        )
    return _status_error(status)


def _perguntar_openai(
    b64: str,
    pergunta: str,
    *,
    modelo: str,
    chave: str,
) -> str:
    corpo = json.dumps(
        {
            "model": modelo,
            "max_completion_tokens": 300,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{b64}",
                                "detail": "low",
                            },
                        },
                        {"type": "text", "text": pergunta},
                    ],
                }
            ],
        }
    ).encode()
    req = urllib.request.Request(
        _OPENAI_URL,
        data=corpo,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {chave}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=90) as response:
            dados = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise _erro_openai_http(exc) from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise VisionTransportError(None, "network", transient=True) from exc
    except (ValueError, TypeError) as exc:
        raise VisionTransportError(
            None, "malformed_response", transient=False
        ) from exc
    try:
        return dados["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise VisionTransportError(
            None, "malformed_response", transient=False
        ) from exc


def _renovar(base: str, anon: str, refresh_token: str) -> str | None:
    req = urllib.request.Request(
        f"{base}/auth/v1/token?grant_type=refresh_token",
        data=json.dumps({"refresh_token": refresh_token}).encode(),
        headers={"Content-Type": "application/json", "apikey": anon},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            return json.loads(response.read()).get("access_token")
    except Exception:  # noqa: BLE001 - renovacao e uma tentativa recuperavel
        return None


def _perguntar_gemini(
    b64: str,
    pergunta: str,
    *,
    sessao: dict,
    modelo: str,
    base: str,
    anon: str,
) -> str:
    corpo = {
        "action": "generate",
        "purpose": "generation",
        "model_override": modelo,
        "contents": [
            {
                "parts": [
                    {"inline_data": {"mime_type": "image/jpeg", "data": b64}},
                    {"text": pergunta},
                ]
            }
        ],
        "generation_config": {"temperature": 0, "maxOutputTokens": 300},
    }

    def post(jwt: str):
        req = urllib.request.Request(
            f"{base}/functions/v1/gemini-proxy",
            data=json.dumps(corpo).encode(),
            headers={
                "Content-Type": "application/json",
                "apikey": anon,
                "Authorization": f"Bearer {jwt}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=90) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read())
            except Exception:
                return exc.code, {}
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise VisionTransportError(None, "network", transient=True) from exc

    access = str(sessao.get("access_token") or "")
    status, resposta = post(access)

    def chave_morta(st, resp):
        if st != 400:
            return False
        detalhes = _dict(_dict(resp).get("details"))
        erro = _dict(detalhes.get("error"))
        return "api key not valid" in str(erro.get("message", "")).lower()

    excluidas: list[str] = []
    while (status == 429 or chave_morta(status, resposta)) and len(excluidas) < 6:
        key_id = _dict(resposta).get("key_id")
        if not key_id or key_id in excluidas:
            break
        excluidas.append(str(key_id))
        corpo["exclude_ids"] = excluidas
        status, resposta = post(str(sessao.get("access_token") or access))

    if status != 200:
        raise _status_error(status)
    try:
        return resposta["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError) as exc:
        raise VisionTransportError(
            None, "malformed_response", transient=False
        ) from exc


def criar_sessao_visao(
    config: dict,
    *,
    request_fn: Callable[[str, str], str] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> VisionSession | None:
    """Cria uma sessao estrita; nunca troca de provider por falta de chave."""
    real = _dict(_dict(config).get("real_images"))
    if not real.get("vision_enabled", False):
        return None
    validar_config_visao(config)
    transporte = _transporte(config)

    if transporte == "openai":
        modelo = MODELO_OPENAI_PADRAO
        chave = str(os.environ.get("OPENAI_API_KEY") or "").strip()
        pergunta = request_fn or (
            lambda b64, prompt: _perguntar_openai(
                b64, prompt, modelo=modelo, chave=chave
            )
        )
    else:
        # `_transporte` ja validou o valor: aqui so resta "gemini".
        modelo = str(real.get("vision_modelo") or MODELO_GEMINI_PADRAO)
        sessao = _dict(real.get("sessao"))
        base = str(os.environ.get("SUPABASE_URL") or "").rstrip("/")
        anon = str(os.environ.get("SUPABASE_ANON_KEY") or "")
        pergunta = request_fn or (
            lambda b64, prompt: _perguntar_gemini(
                b64,
                prompt,
                sessao=sessao,
                modelo=modelo,
                base=base,
                anon=anon,
            )
        )

    return VisionSession(
        transporte,
        modelo,
        pergunta,
        sleep_fn=sleep_fn,
    )
