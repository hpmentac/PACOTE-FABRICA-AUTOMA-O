"""HTTP chokepoint para chamadas Claude via VEXIRA (shortcut Anthropic-compat).

Provider unico: Vexira. Endpoint default `https://api.vexira.org/anthropic/v1/messages`.
NAO USAMOS API direta da Anthropic — toda chamada vai pro gateway Vexira (mesmo
protocolo, mesma chave Anthropic-compat com header `x-api-key + anthropic-version`).

Env vars:
    CLAUDE_API_KEY      chave Vexira (csk-...)
    CLAUDE_BASE_URL     override do endpoint (default: Vexira /anthropic/v1/messages)
    CLAUDE_MODEL        modelo (ex.: claude-sonnet-4-6)
    CLAUDE_MAX_TOKENS   max tokens de output (default 8192)
    CLAUDE_HEADERS_JSON JSON com headers extras (opcional)
    CLAUDE_ANTHROPIC_VERSION  header da API (default "2023-06-01")
    CLAUDE_PROVIDER     opcional; aceito por compat com .env antigo, mas ignorado

Nunca persistir CLAUDE_API_KEY em arquivo versionado (CLAUDE.md §11).
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable
from urllib import error as urlerror
from urllib import request as urlrequest


_VEXIRA_BASE_URL = "https://api.vexira.org/anthropic/v1/messages"

# HTTP status PERMANENTES: retry nao adianta (chave invalida, prompt malformado/
# acima do limite, modelo inexistente). Distingui-los de transitorios evita 3x
# chamadas garantidamente falhas + backoff por call (12 chamadas inuteis num
# multipass de 4 calls antes de abortar, escondendo que era so "troque a chave").
_PERMANENT_STATUS = {400, 401, 403, 404, 422}

_SECRET_RE = re.compile(r"(csk-[A-Za-z0-9]{4})[A-Za-z0-9]+")


class ClaudeApiError(RuntimeError):
    """Raised when the Claude API call did not return a valid JSON object."""


class ClaudeApiPermanentError(ClaudeApiError):
    """Erro PERMANENTE (4xx de auth/bad-request) — nao deve ser re-tentado."""


def _redact(s: str) -> str:
    """Mascara chaves csk-... que o gateway possa ecoar no corpo de erro."""
    return _SECRET_RE.sub(r"\1***", s or "")


def _extract_json_object(text: str) -> dict[str, Any]:
    """Robustly pull the structured JSON object out of the API response text.

    Copiado/adaptado de claude_cli._extract_json_object (mantemos a tolerancia
    a envelopes `result`/`content`/`structured_output` caso o provider seja um
    proxy que embrulhe a resposta)."""
    text = (text or "").strip()
    if not text:
        raise ClaudeApiError("Claude returned empty output")
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            raise ClaudeApiError("Claude output did not contain JSON")
        candidate = text[start : end + 1]
        try:
            value = json.loads(candidate)
        except json.JSONDecodeError:
            # Fallback: repara JSON malformado do LLM (vírgula faltando entre
            # itens, trailing comma, aspas) — causa raiz do "Visual Director
            # lote N falhou: Expecting ',' delimiter" em roteiros longos, onde
            # o Claude ocasionalmente esquece um separador num JSON de ~30k chars.
            try:
                from json_repair import repair_json
                value = json.loads(repair_json(candidate))
            except Exception as exc:  # noqa: BLE001
                raise ClaudeApiError(f"Claude JSON inválido e irreparável: {exc}")
    if isinstance(value, dict) and isinstance(value.get("structured_output"), dict):
        return value["structured_output"]
    if isinstance(value, dict) and "result" in value:
        result = value["result"]
        if isinstance(result, str):
            return _extract_json_object(result)
        if isinstance(result, dict):
            return result
    if isinstance(value, dict) and "content" in value:
        content = value["content"]
        if isinstance(content, str):
            return _extract_json_object(content)
        if isinstance(content, list):
            joined = "\n".join(
                item.get("text", "") if isinstance(item, dict) else str(item)
                for item in content
            )
            return _extract_json_object(joined)
    if not isinstance(value, dict):
        raise ClaudeApiError("Claude JSON root must be an object")
    return value


def _build_headers(api_key: str) -> dict[str, str]:
    """Headers padrao Vexira (shortcut Anthropic-compat: x-api-key + anthropic-version)."""
    extra: dict[str, str] = {}
    raw_extra = os.environ.get("CLAUDE_HEADERS_JSON")
    if raw_extra:
        try:
            extra = json.loads(raw_extra)
            if not isinstance(extra, dict):
                extra = {}
        except json.JSONDecodeError:
            extra = {}
    base = {
        "content-type": "application/json",
        "x-api-key": api_key,
        "anthropic-version": os.environ.get("CLAUDE_ANTHROPIC_VERSION", "2023-06-01"),
    }
    base.update({k.lower(): v for k, v in extra.items()})
    return base


def _build_payload(prompt: str, *, model: str, max_tokens: int) -> dict[str, Any]:
    return {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": prompt}],
    }


def _extract_text_from_response(body: dict[str, Any]) -> str:
    """Pulls the assistant text out of the API response envelope."""
    if not isinstance(body, dict):
        raise ClaudeApiError("API response is not a JSON object")
    if isinstance(body.get("content"), list):
        parts = []
        for block in body["content"]:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        if parts:
            return "\n".join(parts)
    if isinstance(body.get("output_text"), str):
        return body["output_text"]
    if isinstance(body.get("text"), str):
        return body["text"]
    choices = body.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict):
            msg = first.get("message") or {}
            if isinstance(msg, dict) and isinstance(msg.get("content"), str):
                return msg["content"]
    if isinstance(body.get("completion"), str):
        return body["completion"]
    raise ClaudeApiError(f"could not extract text from response: keys={list(body)[:8]}")


def _http_post(url: str, headers: dict[str, str], payload: dict[str, Any],
               timeout_s: int) -> tuple[int, str]:
    data = json.dumps(payload).encode("utf-8")
    req = urlrequest.Request(url, data=data, headers=headers, method="POST")
    try:
        with urlrequest.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return int(resp.status), raw
    except urlerror.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        return int(e.code), body


def _call_once(prompt: str, *, model: str, timeout_s: int,
               max_tokens: int | None = None) -> str:
    api_key = os.environ.get("CLAUDE_API_KEY")
    if not api_key:
        raise ClaudeApiError(
            "CLAUDE_API_KEY ausente. Coloque no .env (CLAUDE_API_KEY=csk-...) "
            "ou inline: $env:CLAUDE_API_KEY = '...'."
        )
    base_url = os.environ.get("CLAUDE_BASE_URL") or _VEXIRA_BASE_URL
    if max_tokens is None:
        max_tokens = int(os.environ.get("CLAUDE_MAX_TOKENS", "8192"))
    headers = _build_headers(api_key)
    payload = _build_payload(prompt, model=model, max_tokens=int(max_tokens))
    status, raw = _http_post(base_url, headers, payload, timeout_s)
    if status >= 400:
        snippet = _redact(raw.strip()[:1500])
        if status in _PERMANENT_STATUS:
            raise ClaudeApiPermanentError(
                f"HTTP {status} (permanente — nao adianta retry; verifique a chave/modelo/prompt): {snippet}"
            )
        raise ClaudeApiError(f"HTTP {status}: {snippet}")
    try:
        body = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ClaudeApiError(f"resposta nao-JSON: {e}")
    return _extract_text_from_response(body)


def run_claude_json(
    prompt: str,
    *,
    build_fn: Callable[[dict[str, Any]], Any],
    claude_cmd: str | None = None,  # aceito p/ compat com call-sites antigos; ignorado
    model: str | None = None,
    timeout_s: int = 600,
    cwd: Path | None = None,        # aceito p/ compat; ignorado
    attempts: int = 3,
    label: str = "claude",
    max_tokens: int | None = None,
) -> Any:
    """Runner GENERICO de 1 prompt -> JSON validado, com retry e backoff.

    Mesma assinatura do antigo claude_cli.run_claude_json (+ `max_tokens` opcional
    pra atos/revisao longos que precisam de >8192 tokens de saida). Os parametros
    `claude_cmd` e `cwd` sao aceitos por compatibilidade mas IGNORADOS (nao ha mais
    subprocess). `build_fn(raw_dict)` constroi/valida o resultado (levanta -> retry).

    Erros PERMANENTES (chave invalida, prompt malformado: 4xx auth/bad-request)
    NAO sao re-tentados — levanta na hora pra nao gastar 3x chamadas inuteis."""
    del claude_cmd, cwd  # silencia linters
    chosen_model = model or os.environ.get("CLAUDE_MODEL")
    if not chosen_model:
        raise ClaudeApiError(
            "modelo nao informado: passe model=... ou defina CLAUDE_MODEL no ambiente."
        )
    attempts = max(1, attempts)
    last_err: Exception | None = None
    last_out = ""
    backoff = 2.0
    effective_prompt = prompt
    for attempt in range(1, attempts + 1):
        t0 = time.time()
        try:
            text = _call_once(effective_prompt, model=chosen_model,
                              timeout_s=timeout_s, max_tokens=max_tokens)
        except ClaudeApiPermanentError:
            # Chave invalida / prompt malformado / modelo inexistente: retry e
            # garantia de desperdicio. Aborta imediatamente com a causa real.
            raise
        except Exception as exc:
            last_err = exc
            print(f"  [{label}] erro ({exc}) tentativa {attempt}/{attempts}; retry em {backoff:.0f}s...", flush=True)
            time.sleep(backoff)
            backoff = min(backoff * 2, 30.0)
            continue
        elapsed = time.time() - t0
        try:
            raw = _extract_json_object(text)
            result = build_fn(raw)
            print(f"  [{label}] OK em {elapsed:.1f}s", flush=True)
            return result
        except Exception as exc:
            last_err = exc
            last_out = (text or "").strip()[:1500]
            # Na proxima tentativa, avisa o modelo que a saida anterior nao era JSON
            # valido (modelos que teimam em devolver texto cru repetem igual senao).
            effective_prompt = (
                prompt + "\n\nIMPORTANTE: sua resposta anterior NAO era um objeto JSON "
                "valido. Responda SOMENTE com o objeto JSON pedido, sem nenhum texto fora dele."
            )
            print(f"  [{label}] saida invalida tentativa {attempt}/{attempts}; retry...", flush=True)
            continue
    raise ClaudeApiError(
        f"{label} falhou apos {attempts} tentativas: {last_err}\nUltima saida:\n{last_out}"
    )


def _resolve_models_url() -> str:
    """Deriva a URL do endpoint /models a partir do base_url do /messages.

    Override explicito: CLAUDE_MODELS_URL. Senao: pega CLAUDE_BASE_URL (ou o
    default Vexira) e troca o sufixo `/messages` por `/models`.
    """
    override = os.environ.get("CLAUDE_MODELS_URL")
    if override:
        return override
    base = os.environ.get("CLAUDE_BASE_URL") or _VEXIRA_BASE_URL
    if base.endswith("/messages"):
        return base[: -len("/messages")] + "/models"
    return base.rstrip("/") + "/models"


def _http_get(url: str, headers: dict[str, str], timeout_s: int) -> tuple[int, str]:
    req = urlrequest.Request(url, headers=headers, method="GET")
    try:
        with urlrequest.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return int(resp.status), raw
    except urlerror.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        return int(e.code), body


def list_models(timeout_s: int = 30) -> list[dict[str, Any]]:
    """GET /models no Vexira. Retorna lista de dicts com `id`.

    Util pra descobrir quais modelos a chave tem acesso.
    Levanta ClaudeApiError em HTTP>=400 ou resposta nao parseavel.
    """
    api_key = os.environ.get("CLAUDE_API_KEY")
    if not api_key:
        raise ClaudeApiError(
            "CLAUDE_API_KEY ausente. Coloque no .env ou inline."
        )
    url = _resolve_models_url()
    headers = _build_headers(api_key)
    status, raw = _http_get(url, headers, timeout_s)
    if status >= 400:
        raise ClaudeApiError(f"HTTP {status} em GET {url}: {raw.strip()[:1500]}")
    try:
        body = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ClaudeApiError(f"resposta nao-JSON de /models: {e}")
    if isinstance(body, dict) and isinstance(body.get("data"), list):
        return [m for m in body["data"] if isinstance(m, dict)]
    if isinstance(body, list):
        return [m for m in body if isinstance(m, dict)]
    raise ClaudeApiError(f"formato inesperado de /models: keys={list(body)[:8] if isinstance(body, dict) else type(body)}")


def smoke_test(prompt: str = "diga ola em 3 palavras", model: str | None = None,
               timeout_s: int = 60) -> str:
    """Smoke 1-call: bate no provider e retorna o texto bruto da resposta.

    Sem JSON parse, sem retry agressivo. Usar interativamente pra validar que
    PROVIDER+KEY+BASE_URL+MODEL estao corretos antes de rodar o pipeline.
    """
    chosen = model or os.environ.get("CLAUDE_MODEL")
    if not chosen:
        raise ClaudeApiError("modelo nao informado: passe model=... ou defina CLAUDE_MODEL.")
    return _call_once(prompt, model=chosen, timeout_s=timeout_s)


if __name__ == "__main__":
    import sys
    try:
        from auto_channel.env_loader import ensure_env_loaded
        ensure_env_loaded()
    except Exception:
        pass
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "list-models":
        try:
            for m in list_models():
                print(m.get("id", m))
        except ClaudeApiError as e:
            print(f"ERRO: {e}", file=sys.stderr)
            sys.exit(1)
    elif cmd == "smoke":
        prompt = sys.argv[2] if len(sys.argv) > 2 else "diga ola em 3 palavras"
        try:
            print(smoke_test(prompt))
        except ClaudeApiError as e:
            print(f"ERRO: {e}", file=sys.stderr)
            sys.exit(1)
    else:
        print("usage: python -m auto_channel.claude_api {list-models|smoke <prompt>}")
        sys.exit(2)
