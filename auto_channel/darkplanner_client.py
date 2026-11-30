from __future__ import annotations

import json as _json
import os
import time
from typing import Any

import requests

# Full API docs live in the global Claude skill `dark-planner`
# (~/.claude/skills/dark-planner/). Base + auth below mirror it.


class DarkPlannerError(RuntimeError):
    pass


class DarkPlannerClient:
    """REST client for the Dark Planner public Audio API (TTS).

    Docs: skill `dark-planner` · https://app.darkplanner.com.br/api-docs
    Auth: header `X-API-Key: dpk_...` on every request. Async job API:
      POST /generate -> job_id -> poll GET /status/{job_id} -> GET /download/{job_id}
    The /download response returns URLs for the MP3, a word-by-word SRT, and an
    8s-block "SRT VEO". This replaced Talkify as the voice provider.
    """

    BASE_URL = "https://app.darkplanner.com.br/api/v1/audio"

    def __init__(self, api_key: str | None = None, *, session: requests.Session | None = None):
        self.api_key = api_key or os.environ.get("DARKPLANNER_API_KEY") or ""
        if not self.api_key:
            raise DarkPlannerError(
                "DARKPLANNER_API_KEY não definido. Gere a key em app.darkplanner.com.br → "
                "'Meu Plano' → 'Gerar Chave de API' (mostrada 1x) e exporte: "
                "setx DARKPLANNER_API_KEY dpk_sua_chave"
            )
        self._session = session or requests.Session()
        self._session.headers.update({
            "X-API-Key": self.api_key,
            "Accept": "application/json",
        })

    # ----------------------------------------------------------- core request

    def _format_error(self, method: str, path: str, resp: requests.Response) -> str:
        detail = ""
        try:
            body = resp.json()
            if isinstance(body, dict):
                detail = str(body.get("error") or body.get("message") or "").strip()
        except Exception:
            detail = (resp.text or "")[:300]
        hint = {
            400: "requisição inválida (texto curto/longo ou parâmetro inválido)",
            401: "API key inválida, não encontrada ou revogada",
            403: "plano não autorizado, assinatura inativa ou limite de IPs",
            404: "job não encontrado",
            500: "erro interno do servidor",
        }.get(resp.status_code, "")
        msg = f"HTTP {resp.status_code} em {method} {path}"
        if detail:
            msg += f" — {detail}"
        elif hint:
            msg += f" — {hint}"
        return msg

    def _request(self, method: str, path: str, *, expect_json: bool = True, **kwargs) -> Any:
        url = path if path.startswith("http") else self.BASE_URL + path
        kwargs.setdefault("timeout", 120)
        last_exc: Exception | None = None
        attempts = 5
        backoff = 5  # segundos; dobra a cada 5xx (5/10/20/40)
        for attempt in range(attempts):
            try:
                resp = self._session.request(method, url, **kwargs)
            except Exception as exc:  # erro de rede: transitório, retenta
                last_exc = exc
                time.sleep(2)
                continue
            if resp.status_code == 429:
                wait = resp.headers.get("Retry-After", "5")
                try:
                    wait_s = max(1, int(float(wait)))
                except (TypeError, ValueError):
                    wait_s = 5
                time.sleep(wait_s)
                continue
            # 5xx é TRANSITÓRIO: o servidor pode até ter completado o job (o BBB teve
            # um job que completou mas devolveu 500 num poll e foi pra quarentena à toa).
            # Backoff e retenta; só desiste na última tentativa. (mesmo padrão do BBB
            # darkplanner-client após o incidente do "500 fantasma", 0.24.2)
            if resp.status_code >= 500:
                last_exc = DarkPlannerError(self._format_error(method, path, resp))
                if attempt < attempts - 1:
                    time.sleep(backoff)
                    backoff = min(backoff * 2, 40)
                    continue
                raise last_exc
            if resp.status_code >= 400:  # 4xx (≠429): permanente, não retenta
                raise DarkPlannerError(self._format_error(method, path, resp))
            if not expect_json:
                return resp.content
            ct = resp.headers.get("content-type", "")
            if "application/json" not in ct:
                return resp.text
            try:
                return resp.json()
            except ValueError as exc:
                # 2xx com JSON malformado/truncado (JSONDecodeError ⊂ ValueError) —
                # acontece com o servidor sob carga. É TRANSITÓRIO: mesmo caminho do
                # 5xx (backoff + retenta). Garante que _request NUNCA propague uma
                # exceção fora de DarkPlannerError (o poll_job depende disso pra
                # sobreviver a hiccups sem derrubar um job que segue no servidor).
                last_exc = DarkPlannerError(
                    f"resposta 2xx com JSON inválido em {method} {path}: {exc}"
                )
                if attempt < attempts - 1:
                    time.sleep(backoff)
                    backoff = min(backoff * 2, 40)
                    continue
                raise last_exc
        if isinstance(last_exc, DarkPlannerError):
            raise last_exc  # 5xx persistente após todas as tentativas
        if last_exc is not None:
            raise DarkPlannerError(f"Conexão falhou em {method} {path}: {last_exc}")
        raise DarkPlannerError(f"Rate limit (429) persistente em {method} {path}")

    @staticmethod
    def _fetch_file(url: str, timeout: int = 180) -> bytes:
        """Download a CDN artifact (mp3/srt). The CDN doesn't need the API key."""
        with requests.get(url, timeout=timeout) as r:
            r.raise_for_status()
            return r.content

    # ----------------------------------------------------------- read endpoints

    def list_voices(self) -> list[dict]:
        data = self._request("GET", "/voices")
        if isinstance(data, dict):
            return data.get("voices", [])
        return data if isinstance(data, list) else []

    def usage(self) -> dict:
        data = self._request("GET", "/usage")
        return data if isinstance(data, dict) else {}

    def multivoice_info(self) -> dict:
        data = self._request("GET", "/multivoice/info")
        return data if isinstance(data, dict) else {}

    # ----------------------------------------------------------- generate / poll

    def create_job(self, text: str, voice_id: str, *, title: str | None = None,
                   speed: float | None = None, volume: float | None = None,
                   subtitle_words: int | None = None, subtitle_case: str | None = None,
                   subtitle_natural_break: bool | None = None,
                   is_multivoice: bool | None = None) -> str:
        """POST /generate. Returns the job_id."""
        body: dict[str, Any] = {"text": text, "voice_id": voice_id}
        for key, val in (
            ("title", title), ("speed", speed), ("volume", volume),
            ("subtitle_words", subtitle_words), ("subtitle_case", subtitle_case),
            ("subtitle_natural_break", subtitle_natural_break),
            ("is_multivoice", is_multivoice),
        ):
            if val is not None:
                body[key] = val
        data = self._request(
            "POST", "/generate",
            data=_json.dumps(body),
            headers={"Content-Type": "application/json"},
        )
        job_id = data.get("job_id") if isinstance(data, dict) else None
        if not job_id:
            raise DarkPlannerError(f"/generate não retornou job_id: {data!r}")
        return job_id

    def get_status(self, job_id: str) -> str:
        data = self._request("GET", f"/status/{job_id}")
        return (data.get("status") if isinstance(data, dict) else "") or ""

    def poll_job(self, job_id: str, *, timeout_s: float = 900.0, interval: float = 5.0) -> None:
        """Poll /status until 'completed'. Raises on 'failed' or timeout.

        Um erro TRANSITÓRIO num getStatus (rede/5xx que sobreviveu ao retry do
        _request) NÃO derruba o poll: o job segue processando no servidor, então
        só logamos e tentamos de novo. Só desistimos no timeout global ou num
        'failed' explícito. (evita perder um vídeo pronto por um hiccup no poll)
        """
        elapsed = 0.0
        while elapsed < timeout_s:
            try:
                status = self.get_status(job_id)
            except DarkPlannerError as exc:
                print(f"  AVISO: poll do job {job_id} falhou transitoriamente ({exc}); "
                      f"o job segue no servidor, tentando de novo.", flush=True)
                status = ""
            if status == "completed":
                return
            if status == "failed":
                raise DarkPlannerError(f"Job {job_id} terminou em 'failed'.")
            time.sleep(interval)
            elapsed += interval
        raise DarkPlannerError(f"Job {job_id} não completou em {timeout_s:.0f}s.")

    def get_download(self, job_id: str) -> dict:
        """GET /download/{job_id} -> {audio_url, srt_url, srt_veo_url}."""
        data = self._request("GET", f"/download/{job_id}")
        if not isinstance(data, dict) or not data.get("audio_url"):
            raise DarkPlannerError(f"/download sem audio_url para {job_id}: {data!r}")
        return data

    # ----------------------------------------------------------- convenience

    def download_audio(self, urls: dict) -> bytes:
        return self._fetch_file(urls["audio_url"])

    def download_srt(self, urls: dict) -> str | None:
        url = urls.get("srt_url")
        if not url:
            return None
        return self._fetch_file(url).decode("utf-8", "replace")

    def download_srt_veo(self, urls: dict) -> str | None:
        url = urls.get("srt_veo_url")
        if not url:
            return None
        return self._fetch_file(url).decode("utf-8", "replace")
