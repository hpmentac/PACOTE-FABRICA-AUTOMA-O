"""Cliente HTTP do Dark Planner Desktop (FastAPI local 127.0.0.1:7812).

Substitui o subsistema auto_channel/flow_engine/ (167KB Playwright frágil) por chamadas
HTTP autenticadas ao DP-core rodando no mesmo PC. Mantém auto_channel como dono do
pipeline editorial (Channel DNA + Claude + Pexels + Remotion + FFmpeg) e delega só o
Stage 4 (Flow Nano Banana + Veo) pro DP.

Vantagens vs flow_engine local:
  - Rotação de contas com cooldown/strike automático (DP gerencia)
  - Gemini rewriter pra prompts rejeitados por filtro de conteúdo (PUBLIC_ERROR_UNSAFE_*)
  - Cookies criptografados em SQLCipher
  - Tier ladder VPN + bridge XOR com extensão Chrome
  - curl_cffi com TLS fingerprint de Chrome real

Auth dual:
  - X-API-Key: rotas "públicas" (projects, jobs, media, upload, upscale)  — RECOMENDADO
  - X-Session-Token: rotas "internas" (accounts, config, status, capabilities, auth)
    Necessário só pra ler lista de contas e capabilities. Token muda a cada boot do app
    (capturado pelo patch do app.asar em runtime_dump/dp_token.txt).

Uso:
    from auto_channel.flow_dp_backend import DPDesktopClient

    dp = DPDesktopClient(api_key="dpk_xxx", session_token="opcional_pra_reads_internos")
    dp.health()                                       # {"ok": True}
    accounts = dp.list_accounts()                     # exige session_token
    proj = dp.create_project("meu_canal", account_id=accounts[0]["account_id"])
    job_id = dp.submit_image_job(proj["project_id"], prompt="...", model="nano_banana_2")
    dp.poll_job(job_id, timeout_s=600)
    img_bytes = dp.download_job_file(job_id)
"""
from __future__ import annotations

import json
import mimetypes
import os
import re
import time
import unicodedata
from pathlib import Path
from typing import Any

import requests


class DPError(RuntimeError):
    """Falha em chamada ao Dark Planner Desktop."""


# Expressoes COMPLETAS de "bati o teto do modelo". Evite marcadores soltos como
# "credit"/"limit": eles casam o e-mail creditoia20@gmail.com e mensagens como
# "safety limit", trocando de modelo por um erro que NAO e de quota.
_QUOTA_ERROR_PATTERNS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"\bquota[_ ]?(?:exceeded|exhausted|reached)\b",
    r"\bquota\b.*\b(?:exceeded|exhausted|reached|esgotad[ao]|excedid[ao]|atingid[ao])\b",
    r"\bcota\b.*\b(?:esgotad[ao]|excedid[ao]|atingid[ao])\b",
    r"\b(?:credit|credits|credito|creditos|crédito|créditos)\b.*"
    r"\b(?:insufficient|exhausted|exceeded|esgotad[ao]|excedid[ao])\b",
    r"\b(?:insufficient|insuficiente|sem|no)\s+"
    r"(?:credit|credits|credito|creditos|crédito|créditos)\b",
    r"\bresource[_ ]exhausted\b",
    r"\btoo many requests?\b",
    r"\brate[ -]?limit(?:ed|ing)?\b",
    r"\bhttp\s*429\b",
    r"\b(?:daily\s+limit|limite\s+di[aá]rio)\b",
    r"\blimite\s+(?:esgotad[ao]|excedid[ao]|atingid[ao])\b",
    r"\blimite\s+(?:de\s+)?(?:cr[eé]ditos?|gera(?:cao|coes|ção|ções))\b",
    r"\bsem\s+gera(?:cao|coes|ção|ções)\b",
))


def is_quota_error(exc) -> bool:
    """True se a falha é claramente de LIMITE do modelo (cota/crédito/rate) — o
    sinal pra tentar o próximo modelo da cadeia. Aceita Exception ou str."""
    text = unicodedata.normalize("NFC", str(exc or ""))
    return bool(text) and any(pattern.search(text) for pattern in _QUOTA_ERROR_PATTERNS)


def is_pending_stall_error(exc) -> bool:
    """True quando o DP cancelou um job que nunca saiu de ``pending``.

    O caller pode tentar o proximo modelo da cadeia sem confundir esse caso com
    safety filter, falha de conexao ou erro de prompt.
    """
    text = unicodedata.normalize("NFC", str(exc or "")).casefold()
    return "fila do dp afogada/parada" in text and "abortado" in text


class DPDesktopClient:
    """Cliente HTTP do Dark Planner Desktop rodando localmente."""

    DEFAULT_BASE_URL = "http://127.0.0.1:7812"
    # O DP sobe na 7812 se ela estiver livre; ocupada, ele sobe na seguinte. A
    # doc oficial pede em negrito pra NAO hardcodar. Ver `descobrir_base_url`.
    PORTAS_CANDIDATAS = (7812, 7813, 7814, 7815, 7816)
    DEFAULT_TIMEOUT = 30

    # Modelos disponíveis. Fonte da verdade = o DP em runtime (o /api/jobs rejeita
    # slug inválido com "Válidos: ..."; ver listar-modelos.ps1). Confirmado ao vivo
    # 2026-07-13: nano_banana_2 | nano_banana_2_lite | nano_banana_pro (imagen_4 SAIU).
    IMAGE_MODELS = ("nano_banana_2", "nano_banana_2_lite", "nano_banana_pro")
    VIDEO_MODELS = (
        "abra",                    # Omni Flash
        "veo_3_1_lite",            # paga créditos
        "veo_3_1_fast",            # paga mais
        "veo_3_1_quality",         # paga muito mais
        "veo_3_1_lite_relaxed",    # ★ fila grátis (Lower Priority) — é o que LO usa hoje
    )
    ASPECTS = ("16:9", "9:16", "1:1", "3:4", "4:3")
    VIDEO_DURATIONS = (4, 6, 8)

    # Status code retryable (além de 429)
    RETRYABLE_STATUS = {408, 429, 502, 503, 504}

    def __init__(
        self,
        api_key: str | None = None,
        session_token: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        fila_timeout_s: float | None = None,
        *,
        timeout: int = DEFAULT_TIMEOUT,
        session: requests.Session | None = None,
        token_file: str | Path | None = None,
    ):
        self.api_key = api_key or os.environ.get("DARKPLANNER_DESKTOP_API_KEY") or ""
        if not self.api_key:
            raise DPError(
                "DARKPLANNER_DESKTOP_API_KEY não definida. Encontre em "
                "Dark Planner Desktop UI → Configurações → API Key, ou via "
                "GET http://127.0.0.1:7812/api/config (campo api_key, exige X-Session-Token)."
            )
        self.session_token = session_token or os.environ.get("DARKPLANNER_DESKTOP_TOKEN")
        self.base_url = base_url.rstrip("/")
        # Teto pra ESPERA NA FILA do DP (None = sem teto). Vive no cliente, nao em
        # cada chamada: e propriedade do run inteiro, e passar por parametro
        # obrigava a manter 5 call sites em sincronia — um esquecido daria a um
        # beat regra diferente da dos vizinhos, em silencio.
        self.fila_timeout_s = fila_timeout_s
        self.timeout = timeout
        self._s = session or requests.Session()
        # Caminho do dp_token.txt — usado pra RE-LER o session_token quando ele
        # fica stale (DP reinicia/auto-atualiza no meio de um video -> 401).
        self._token_file = token_file

    def _refresh_session_token(self) -> bool:
        """Re-le o dp_token.txt e atualiza o session_token. True se mudou.

        O DP roda o token a cada boot/auto-update do app; sem este refresh, um 401
        numa rota interna derrubava o video inteiro com erro criptico em vez de
        so reautenticar (CLAUDE.md S2A)."""
        if not self._token_file:
            return False
        try:
            dump = load_token_dump(self._token_file)
        except Exception:
            return False
        new_tok = dump.get("SESSION_TOKEN") or None
        if new_tok and new_tok != self.session_token:
            self.session_token = new_tok
            return True
        return False

    # ----------------------------------------------------------- internals
    def _headers(self, *, internal: bool = False, json_body: bool = False) -> dict[str, str]:
        h: dict[str, str] = {}
        if internal:
            if not self.session_token:
                raise DPError(
                    "Endpoint interno exige X-Session-Token. Re-leia o dp_token.txt do patch "
                    "do Electron (em runtime_dump/dp_token.txt) ou passe session_token=... "
                    "no construtor. O token muda a cada boot do app."
                )
            h["X-Session-Token"] = self.session_token
        else:
            h["X-API-Key"] = self.api_key
        if json_body:
            h["Content-Type"] = "application/json"
        return h

    def _request(
        self,
        method: str,
        path: str,
        *,
        internal: bool = False,
        json_body: Any = None,
        retries: int = 5,
        **kwargs,
    ) -> requests.Response:
        url = self.base_url + path
        body = json.dumps(json_body) if json_body is not None else None
        headers = self._headers(internal=internal, json_body=body is not None)
        last_err: Exception | None = None
        token_refreshed = False
        for attempt in range(retries):
            try:
                r = self._s.request(
                    method, url, headers=headers, data=body, timeout=self.timeout, **kwargs
                )
            except requests.RequestException as e:
                last_err = e
                time.sleep(min(2 ** attempt, 30))
                continue
            if r.status_code in self.RETRYABLE_STATUS and attempt < retries - 1:
                wait = r.headers.get("Retry-After", str(2 ** attempt))
                try:
                    wait_s = max(1, int(float(wait)))
                except (TypeError, ValueError):
                    wait_s = 2 ** attempt
                time.sleep(min(wait_s, 30))
                continue
            # Token STALE (DP reiniciou/auto-atualizou no meio do video): 401/403
            # numa rota interna. Re-le o dp_token.txt 1x e tenta de novo com o
            # token fresco — em vez de derrubar o video todo (CLAUDE.md S2A).
            if internal and r.status_code in (401, 403) and not token_refreshed:
                token_refreshed = True
                if self._refresh_session_token():
                    headers = self._headers(internal=internal, json_body=body is not None)
                    continue
            return r
        if last_err is not None:
            raise DPError(f"Falha de conexão em {method} {path}: {last_err}")
        raise DPError(f"Status retryable persistente em {method} {path}")

    def _decode(self, r: requests.Response, ctx: str) -> Any:
        if r.status_code >= 400:
            detail = ""
            try:
                payload = r.json()
                if isinstance(payload, dict):
                    detail = str(payload.get("detail") or payload.get("error") or "")
            except Exception:
                detail = (r.text or "")[:300]
            raise DPError(f"HTTP {r.status_code} em {ctx}: {detail}")
        ct = r.headers.get("Content-Type", "")
        return r.json() if "application/json" in ct else r.text

    # ----------------------------------------------------------- system
    def health(self) -> dict:
        """Endpoint público. Não exige auth."""
        r = self._s.get(f"{self.base_url}/health", timeout=self.timeout)
        return self._decode(r, "GET /health")

    def status(self) -> dict:
        """Live state: orchestrator, workers, jobs, extension. Exige X-Session-Token."""
        return self._decode(
            self._request("GET", "/api/status", internal=True),
            "GET /api/status",
        )

    def capabilities(self) -> dict:
        """Modelos, tiers, créditos, error_messages. Exige X-Session-Token."""
        return self._decode(
            self._request("GET", "/api/capabilities", internal=True),
            "GET /api/capabilities",
        )

    def auth_status(self) -> dict:
        return self._decode(
            self._request("GET", "/api/auth/status", internal=True),
            "GET /api/auth/status",
        )

    def get_dp_config(self) -> dict:
        """GET /api/config — retorna config completa do DP. Exige session_token."""
        return self._decode(
            self._request("GET", "/api/config", internal=True),
            "GET /api/config",
        )

    def poll_and_download(self, job_id: str, out_path: Path, *,
                         timeout_s: float = 1800.0,
                         interval: float = 5.0,
                         on_progress=None,
                         cancel_event=None,
                         fila_timeout_s: float | None = None) -> tuple[str, Path]:
        """Bloqueia ate job=done, baixa pro disco. Pra usar em ThreadPoolExecutor.

        `timeout_s` mede PROCESSAMENTO; espera na fila do DP tem teto proprio em
        `fila_timeout_s` (None = sem teto). Ver `poll_job`.
        """
        self.poll_job(job_id, timeout_s=timeout_s, interval=interval,
                      on_progress=on_progress, cancel_event=cancel_event,
                      fila_timeout_s=fila_timeout_s)
        data = self.download_job_file(job_id)
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(data)
        return job_id, out_path

    # ----------------------------------------------------------- accounts
    def list_accounts(self) -> list[dict]:
        """Retorna lista de contas Google logadas. Exige X-Session-Token."""
        data = self._decode(
            self._request("GET", "/api/accounts", internal=True),
            "GET /api/accounts",
        )
        return data if isinstance(data, list) else []

    def list_accounts_summary(self) -> list[dict]:
        """GET /api/accounts/summary — contas + `can_generate` + `cooldown_minutes`.

        Rota PUBLICA: exige so a X-API-Key, ao contrario de `/api/accounts`, que
        pede token de sessao e por isso vive caindo em 401 no modo key-only.

        E a unica fonte que responde "essa conta consegue gerar AGORA". Sem ela
        o DP aceita o projeto com 201 e os jobs ficam `pending` pra sempre, sem
        erro nenhum — a falha muda que ja custou um video inteiro na 0.31.1.

        DP antigo nao tem essa rota; quem chama trata a excecao e segue.
        """
        data = self._decode(
            self._request("GET", "/api/accounts/summary"),
            "GET /api/accounts/summary",
        )
        return data if isinstance(data, list) else []

    def choose_account(self, *, allowed_type: str = "video") -> str:
        """DP-core escolhe automaticamente a melhor conta pra esse tipo de job."""
        data = self._decode(
            self._request("GET", f"/api/accounts/choose?type={allowed_type}", internal=True),
            "GET /api/accounts/choose",
        )
        if isinstance(data, dict) and data.get("account_id"):
            return data["account_id"]
        raise DPError(f"choose_account retornou vazio: {data!r}")

    # ----------------------------------------------------------- projects
    def create_project(
        self, name: str, account_id: str, *, custom_path: str | None = None
    ) -> dict:
        """Cria projeto local + dispara job de criação do projeto Google. Retorna
        {project_id, name, account_id, create_job_id, output_path}.
        """
        body: dict[str, Any] = {"name": name, "account_id": account_id}
        if custom_path:
            body["custom_path"] = custom_path
        return self._decode(
            self._request("POST", "/api/projects", json_body=body),
            "POST /api/projects",
        )

    def list_projects(self) -> list[dict]:
        data = self._decode(
            self._request("GET", "/api/projects"), "GET /api/projects"
        )
        return data if isinstance(data, list) else []

    def delete_project(
        self, project_id: int, *, delete_files: bool = False, delete_google: bool = False
    ) -> dict:
        q = (
            f"?delete_files={'true' if delete_files else 'false'}"
            f"&delete_google={'true' if delete_google else 'false'}"
        )
        return self._decode(
            self._request("DELETE", f"/api/projects/{project_id}{q}"),
            f"DELETE /api/projects/{project_id}",
        )

    def set_rewrite_enabled(self, project_id: int, enabled: bool) -> dict:
        """Liga/desliga o Gemini rewriter pra esse projeto. Precisa de gemini_api_key
        configurada via /api/config (UI do DP → Configurações → Gemini API Key).
        """
        return self._decode(
            self._request(
                "PATCH",
                f"/api/projects/{project_id}/rewrite-enabled",
                internal=True,
                json_body={"enabled": bool(enabled)},
            ),
            f"PATCH /api/projects/{project_id}/rewrite-enabled",
        )

    # ----------------------------------------------------------- jobs (generic)
    def submit_job(
        self,
        project_id: int,
        *,
        type_: str,
        params: dict[str, Any],
        account_id: str | None = None,
    ) -> str:
        """Submit genérico. Retorna job_id. Use os helpers submit_image_job /
        submit_video_job pra types comuns; este método é pra casos avançados.
        """
        body: dict[str, Any] = {"type": type_, "params": params}
        if account_id:
            body["account_id"] = account_id
        data = self._decode(
            self._request("POST", f"/api/projects/{project_id}/jobs", json_body=body),
            f"POST /api/projects/{project_id}/jobs ({type_})",
        )
        if isinstance(data, dict) and data.get("job_id"):
            return data["job_id"]
        raise DPError(f"submit_job sem job_id: {data!r}")

    def submit_image_job(
        self,
        project_id: int,
        *,
        prompt: str,
        model: str = "nano_banana_2",
        aspect: str = "16:9",
        account_id: str | None = None,
        outputs: int = 1,
        type_: str = "image",
        reference_image_ids: list[str] | None = None,
        source_images: list[str] | None = None,
    ) -> str:
        """Submete geração de imagem (Nano Banana / Imagen). Retorna job_id.

        reference_image_ids: lista de media_ids (vindos de upload_ingredient/
        wait_for_media_id) pra usar como ingredientes. Nano Banana 2/Pro aceita
        até `max_refs` (vide /api/capabilities — fallback 10); Imagen 4 até 3.
        """
        params: dict[str, Any] = {
            "prompt": prompt,
            "model": model,
            "aspect_ratio": aspect,
            "outputs": outputs,
        }
        if reference_image_ids:
            params["reference_image_ids"] = list(reference_image_ids)
        # DP atual (1.x) tambem aceita refs locais do grid, no formato
        # ``grid:<upload_job_id>``. Em image_generate lazy, use junto com a tag
        # ``[ingredient_name]`` no prompt: o grid preserva a fonte/auditoria e a
        # tag faz o resolver subir o arquivo local no primeiro uso.
        if source_images:
            params["source_images"] = list(source_images)
        return self.submit_job(project_id, type_=type_, params=params, account_id=account_id)

    def submit_video_job(
        self,
        project_id: int,
        *,
        prompt: str,
        model: str = "veo_3_1_lite_relaxed",
        aspect: str = "16:9",
        duration: int = 8,
        ref_image_job_id: str | None = None,
        start_image_id: str | None = None,
        end_image_id: str | None = None,
        reference_image_ids: list[str] | None = None,
        account_id: str | None = None,
        outputs: int = 1,
        type_: str = "video",
    ) -> str:
        """Submete geração de vídeo (Veo). Retorna job_id.

        Modos suportados (combine como quiser — Flow decide o type real):
          - t2v:       só `prompt` (sem refs)
          - i2v:       `start_image_id` = media_id pra animar (frame inicial)
          - i2v_end:   `start_image_id` + `end_image_id` (transição entre 2 frames)
          - r2v:       `reference_image_ids` = lista de media_ids (ingredientes)
          - frames + elements: combina `start/end_image_id` + `reference_image_ids`

        `ref_image_job_id` (legacy): se setado, vira reference_image_job_id no params.
        Pra continuidade com a UI moderna, prefira start_image_id (vindo de
        wait_for_media_id) em vez do ref_image_job_id.
        """
        params: dict[str, Any] = {
            "prompt": prompt,
            "model": model,
            "aspect_ratio": aspect,
            "duration": duration,
            "outputs": outputs,
        }
        if ref_image_job_id:
            params["reference_image_job_id"] = ref_image_job_id
        if start_image_id:
            params["start_image_id"] = start_image_id
        if end_image_id:
            params["end_image_id"] = end_image_id
        if reference_image_ids:
            params["reference_image_ids"] = list(reference_image_ids)
        return self.submit_job(
            project_id,
            type_=type_,
            params=params,
            account_id=account_id,
        )

    # ----------------------------------------------------------- ingredients (upload)
    def upload_ingredient(
        self,
        project_id: int,
        file_path: str | Path,
        account_id: str,
        *,
        ingredient_name: str | None = None,
    ) -> str:
        """Sobe uma imagem como ingrediente. Cria job tipo ``image_upload``.

        Builds atuais podem concluir ``done`` em modo lazy com ``media_id=None``;
        o media_id aparece quando a referencia nomeada e usada pela primeira vez.

        ingredient_name: nome amigável enviado NO multipart inicial. O worker do
        DP usa esse campo para decidir que o upload e uma referencia do Flow;
        mandar so no PUT posterior pode terminar ``done`` com ``media_id=null``.
        Retorna o job_id do upload.
        """
        path = Path(file_path)
        if not path.exists():
            raise DPError(f"Arquivo de ingrediente não existe: {path}")
        url = f"{self.base_url}/api/projects/{project_id}/upload"
        headers = self._headers()  # X-API-Key — endpoint é "público"
        with path.open("rb") as fh:
            mime_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            files = {"file": (path.name, fh, mime_type)}
            data = {"account_id": account_id}
            if ingredient_name:
                data["ingredient_name"] = ingredient_name
            r = self._s.post(url, headers=headers, files=files, data=data, timeout=self.timeout)
        result = self._decode(r, f"POST /api/projects/{project_id}/upload")
        if not isinstance(result, dict) or not result.get("job_id"):
            raise DPError(f"upload_ingredient sem job_id: {result!r}")
        return result["job_id"]

    def rename_ingredient(self, job_id: str, name: str) -> dict:
        """PUT /api/jobs/{id}/ingredient-name — atribui/renomeia o ingrediente."""
        return self._decode(
            self._request(
                "PUT",
                f"/api/jobs/{job_id}/ingredient-name",
                json_body={"name": name},
            ),
            f"PUT /api/jobs/{job_id}/ingredient-name",
        )

    def wait_for_media_id(
        self,
        job_id: str,
        *,
        timeout_s: float = 60.0,
        interval: float = 2.0,
        allow_local_reference: bool = False,
    ) -> str | None:
        """Bloqueia até o upload virar status='done' e retornar `media_id`.

        Equivale ao `uploadImageAndWaitMediaId` do JS da UI (timeout default 60s).
        """
        elapsed = 0.0
        while elapsed < timeout_s:
            job = self.get_job(job_id)
            status = job.get("status", "")
            if status == "done":
                media_id = job.get("media_id")
                if not media_id:
                    if allow_local_reference:
                        return None
                    raise DPError(
                        f"Upload {job_id} done mas sem media_id: {job!r}"
                    )
                return media_id
            if status in ("failed", "deleted", "cancelled"):
                err = job.get("error") or job.get("result") or status
                raise DPError(f"Upload {job_id} terminou em '{status}': {err}")
            time.sleep(interval)
            elapsed += interval
        raise DPError(f"Upload {job_id} sem media_id após {timeout_s:.0f}s")

    def upload_reference_and_wait(
        self,
        project_id: int,
        file_path: str | Path,
        account_id: str,
        *,
        ingredient_name: str | None = None,
        timeout_s: float = 60.0,
    ) -> tuple[str, str | None]:
        """Upload para referencia de imagem, tolerando o contrato local do DP 1.x.

        Builds antigos devolvem ``media_id``; alguns builds atuais guardam o
        arquivo no job ``image_upload`` e terminam com ``media_id=null``. Nesse
        segundo caso o caller usa ``source_images=['grid:<job_id>']`` E inclui
        ``[ingredient_name]`` no prompt para disparar o upload lazy ao Google.
        """
        job_id = self.upload_ingredient(
            project_id, file_path, account_id, ingredient_name=ingredient_name
        )
        media_id = self.wait_for_media_id(
            job_id,
            timeout_s=timeout_s,
            allow_local_reference=True,
        )
        return job_id, media_id

    def upload_ingredient_and_wait(
        self,
        project_id: int,
        file_path: str | Path,
        account_id: str,
        *,
        ingredient_name: str | None = None,
        timeout_s: float = 60.0,
    ) -> tuple[str, str]:
        """Conveniência: upload + wait media_id num passo. Retorna (job_id, media_id)."""
        job_id = self.upload_ingredient(
            project_id, file_path, account_id, ingredient_name=ingredient_name
        )
        media_id = self.wait_for_media_id(job_id, timeout_s=timeout_s)
        return job_id, media_id

    # ----------------------------------------------------------- ingredient packs (library)
    def list_ingredient_packs(self) -> list[dict]:
        """GET /api/ingredient-packs — biblioteca global de packs reutilizáveis."""
        data = self._decode(
            self._request("GET", "/api/ingredient-packs", internal=True),
            "GET /api/ingredient-packs",
        )
        return data if isinstance(data, list) else []

    def create_ingredient_pack(self, name: str) -> dict:
        """POST /api/ingredient-packs (multipart: name). Retorna {id, name, ...}."""
        url = f"{self.base_url}/api/ingredient-packs"
        headers = self._headers(internal=True)
        r = self._s.post(
            url, headers=headers, data={"name": name}, timeout=self.timeout
        )
        return self._decode(r, "POST /api/ingredient-packs")

    def rename_ingredient_pack(self, pack_id: int, name: str) -> dict:
        url = f"{self.base_url}/api/ingredient-packs/{pack_id}"
        headers = self._headers(internal=True)
        r = self._s.put(
            url, headers=headers, data={"name": name}, timeout=self.timeout
        )
        return self._decode(r, f"PUT /api/ingredient-packs/{pack_id}")

    def delete_ingredient_pack(self, pack_id: int) -> dict:
        return self._decode(
            self._request("DELETE", f"/api/ingredient-packs/{pack_id}"),
            f"DELETE /api/ingredient-packs/{pack_id}",
        )

    def add_pack_item(
        self, pack_id: int, file_path: str | Path, *, name: str | None = None
    ) -> dict:
        """POST /api/ingredient-packs/{id}/items — sobe arquivo direto pro pack."""
        path = Path(file_path)
        if not path.exists():
            raise DPError(f"Arquivo de pack item não existe: {path}")
        url = f"{self.base_url}/api/ingredient-packs/{pack_id}/items"
        headers = self._headers(internal=True)
        with path.open("rb") as fh:
            files = {"file": (path.name, fh, "application/octet-stream")}
            data = {"name": name} if name else None
            r = self._s.post(
                url, headers=headers, files=files, data=data, timeout=self.timeout
            )
        return self._decode(r, f"POST /api/ingredient-packs/{pack_id}/items")

    def add_pack_item_from_job(
        self, pack_id: int, source_job_id: str, *, name: str | None = None
    ) -> dict:
        """POST /api/ingredient-packs/{id}/items/from-job — promove um job de geração
        (image done) pra item do pack, sem re-upload.
        """
        url = f"{self.base_url}/api/ingredient-packs/{pack_id}/items/from-job"
        headers = self._headers(internal=True)
        data: dict[str, Any] = {"job_id": source_job_id}
        if name:
            data["name"] = name
        r = self._s.post(url, headers=headers, data=data, timeout=self.timeout)
        return self._decode(r, f"POST /api/ingredient-packs/{pack_id}/items/from-job")

    def remove_pack_item(self, pack_id: int, item_id: int) -> dict:
        return self._decode(
            self._request(
                "DELETE", f"/api/ingredient-packs/{pack_id}/items/{item_id}"
            ),
            f"DELETE /api/ingredient-packs/{pack_id}/items/{item_id}",
        )

    def import_pack_to_project(self, project_id: int, pack_id: int) -> dict:
        """POST /api/projects/{id}/ingredients/import-pack — copia todos os items do
        pack pro projeto (cada um vira upload com media_id próprio).
        """
        return self._decode(
            self._request(
                "POST",
                f"/api/projects/{project_id}/ingredients/import-pack",
                json_body={"pack_id": int(pack_id)},
            ),
            f"POST /api/projects/{project_id}/ingredients/import-pack",
        )

    # ----------------------------------------------------------- jobs (read/control)
    def get_job(self, job_id: str) -> dict:
        return self._decode(
            self._request("GET", f"/api/jobs/{job_id}"),
            f"GET /api/jobs/{job_id}",
        )

    # Status em que o job AINDA NAO COMECOU — esta na fila do DP, esperando vaga.
    STATUS_NA_FILA = frozenset({"", "pending", "queued", "submitted", "waiting", "created"})
    # Teto do intervalo de poll enquanto o job espera na fila (ver poll_job).
    POLL_NA_FILA_MAX_S = 20.0

    def poll_job(
        self,
        job_id: str,
        *,
        timeout_s: float = 1200.0,
        interval: float = 5.0,
        on_progress=None,
        cancel_event=None,
        fila_timeout_s: float | None = None,
    ) -> dict:
        """Bloqueia até status='done'. Raises em failed/deleted/timeout/cancelado.

        ⚠️ `timeout_s` mede o tempo TRABALHANDO, nao o tempo desde o envio.

        Isso e o que permite mandar mais jobs do que o DP processa de uma vez e
        deixar ELE liberar no ritmo dele — que e o jeito certo, porque quem sabe
        quantas vagas existem e o DP, nao nos. Contando desde o envio, o job que
        espera na fila gasta o proprio prazo esperando: com 500 beats e 3 vagas,
        os primeiros passam e o meio inteiro morre de espera, marcado como falha
        de geracao quando o DP ia entregar. Quem desistiu foi o nosso lado.

        `fila_timeout_s` e o teto SEPARADO pra espera na fila (None = sem teto).
        Quem chama com um `cancel_event` do StallGuard pode deixar None: aquele
        detector ja mata fila parada de verdade, olhando a conta inteira. Sem
        guard, passe um teto — senao um job que o DP engoliu pendura a thread.

        on_progress: callback opcional (status, elapsed_total) -> None.
        cancel_event: threading.Event — abortar cedo em vez de esperar o prazo.
        """
        teto_fila = fila_timeout_s if fila_timeout_s is not None else self.fila_timeout_s
        elapsed = 0.0
        trabalhando_s = 0.0   # so conta depois que o job SAI da fila
        comecou = False
        last_status = ""
        while True:
            if comecou:
                if trabalhando_s >= timeout_s:
                    raise DPError(
                        f"Job {job_id} nao completou em {timeout_s:.0f}s de PROCESSAMENTO "
                        f"(esperou {elapsed - trabalhando_s:.0f}s na fila antes; "
                        f"ultimo status='{last_status}')"
                    )
            elif teto_fila is not None and elapsed >= teto_fila:
                raise DPError(
                    f"Job {job_id} ficou {elapsed:.0f}s na fila do DP sem comecar "
                    f"(teto {teto_fila:.0f}s, ultimo status='{last_status}'). "
                    f"O DP pode estar sem vaga ou a conta sem cota."
                )
            if cancel_event is not None and cancel_event.is_set():
                try:
                    self.cancel_job(job_id)
                    cancel_result = "cancelado no Dark Planner"
                except Exception as exc:
                    cancel_result = f"falha ao cancelar no Dark Planner: {exc}"
                raise DPError(
                    f"Job {job_id} abortado (fila do DP afogada/parada; "
                    f"{cancel_result})"
                )
            job = self.get_job(job_id)
            status = job.get("status", "")
            if on_progress is not None and status != last_status:
                try:
                    on_progress(status, elapsed)
                except Exception:
                    pass
            last_status = status
            if status == "done":
                return job
            if status in ("failed", "deleted", "cancelled"):
                err = job.get("error") or job.get("result") or status
                raise DPError(f"Job {job_id} terminou em '{status}': {err}")
            # A saida da fila e IRREVERSIVEL aqui: uma vez visto trabalhando, o
            # relogio de processamento nao volta a congelar. Um status que oscile
            # de volta pra "pending" (retry interno do DP) nao pode devolver prazo
            # cheio pro job, senao um job que trava alternando status roda pra
            # sempre — que e o oposto do que este metodo protege.
            if not comecou and status not in self.STATUS_NA_FILA:
                comecou = True
            # Job AINDA na fila nao precisa de granularidade de 5s: ele nao vai
            # mudar de estado por causa da nossa pergunta. Com 30 em voo por conta
            # a maioria esta esperando, e perguntar rapido a todos so afoga a API
            # local do DP (3 contas × 30 jobs a cada 5s = 18 req/s so de poll).
            # Assim que o job COMECA, volta pro intervalo normal, que e onde a
            # granularidade importa de verdade.
            espera = interval if comecou else min(interval * 4, self.POLL_NA_FILA_MAX_S)
            time.sleep(espera)
            elapsed += espera
            if comecou:
                trabalhando_s += espera

    def download_job_file(
        self,
        job_id: str,
        *,
        post_done_retries: int = 8,
        retry_delay: float = 2.5,
    ) -> bytes:
        """Baixa o arquivo final do job (mp4 / png / jpg conforme o tipo).

        Race condition conhecida do DP: o status pode virar 'done' alguns segundos
        ANTES do binário ficar disponível em /api/jobs/{id}/file (escrita no disco
        leva ~2-10s pós-conclusão da geração no Google Flow). Retentamos em 404
        'Arquivo ainda não disponível' até `post_done_retries`.
        """
        last_err: str = ""
        for attempt in range(post_done_retries):
            r = self._request("GET", f"/api/jobs/{job_id}/file")
            if r.status_code < 400:
                return r.content
            txt = (r.text or "")[:300]
            last_err = f"HTTP {r.status_code}: {txt}"
            # Transient 404 — arquivo ainda não escrito; vale retry
            if r.status_code == 404 and "ainda" in txt.lower():
                if attempt < post_done_retries - 1:
                    time.sleep(retry_delay)
                    continue
            # Outros erros = fatal
            raise DPError(f"download_job_file({job_id}) {last_err}")
        raise DPError(
            f"download_job_file({job_id}) arquivo não disponibilizou após "
            f"{post_done_retries} retries ({last_err})"
        )

    def retry_job(self, job_id: str) -> dict:
        return self._decode(
            self._request("POST", f"/api/jobs/{job_id}/retry"),
            f"POST /api/jobs/{job_id}/retry",
        )

    def cancel_job(self, job_id: str) -> dict:
        return self._decode(
            self._request("POST", f"/api/jobs/{job_id}/cancel"),
            f"POST /api/jobs/{job_id}/cancel",
        )

    # ----------------------------------------------------------- convenience
    def generate_image_to_disk(
        self,
        project_id: int,
        *,
        prompt: str,
        out_path: Path,
        model: str = "nano_banana_2",
        aspect: str = "16:9",
        account_id: str | None = None,
        timeout_s: float = 600.0,
        on_progress=None,
    ) -> tuple[str, Path]:
        """Submete imagem → poll → baixa pro disco. Retorna (job_id, path_final)."""
        job_id = self.submit_image_job(
            project_id, prompt=prompt, model=model, aspect=aspect, account_id=account_id
        )
        self.poll_job(job_id, timeout_s=timeout_s, on_progress=on_progress)
        data = self.download_job_file(job_id)
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(data)
        return job_id, out_path

    def generate_video_to_disk(
        self,
        project_id: int,
        *,
        prompt: str,
        out_path: Path,
        model: str = "veo_3_1_lite_relaxed",
        aspect: str = "16:9",
        duration: int = 8,
        ref_image_job_id: str | None = None,
        account_id: str | None = None,
        timeout_s: float = 1800.0,
        on_progress=None,
    ) -> tuple[str, Path]:
        job_id = self.submit_video_job(
            project_id,
            prompt=prompt,
            model=model,
            aspect=aspect,
            duration=duration,
            ref_image_job_id=ref_image_job_id,
            account_id=account_id,
        )
        self.poll_job(job_id, timeout_s=timeout_s, on_progress=on_progress)
        data = self.download_job_file(job_id)
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(data)
        return job_id, out_path


def load_token_dump(path: str | Path) -> dict[str, str]:
    """Lê o dp_token.txt que o patch do Electron escreve no boot do app.

    Formato KEY=VALUE por linha (API_URL, SESSION_TOKEN, FINGERPRINT, PID, TS, APP_VERSION).
    """
    out: dict[str, str] = {}
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    for raw in text.splitlines():
        line = raw.strip()
        if not line or "=" not in line:
            continue
        key, _, val = line.partition("=")
        out[key.strip()] = val.strip()
    return out


def descobrir_base_url(
    preferida: str | None = None,
    *,
    portas: tuple[int, ...] = DPDesktopClient.PORTAS_CANDIDATAS,
    timeout_s: float = 2.0,
) -> str | None:
    """Acha o DP Desktop pelo /health. Devolve a URL viva, ou None se nao achar.

    Porque isto existe: a porta do DP NAO e fixa — "padrao 7812; sobe em outra se
    ocupada" (doc oficial). Com a porta cravada, uma maquina onde algo ja ocupou a
    7812 nunca acha o DP, e o sintoma que chega no operador e um generico "Dark
    Planner nao esta respondendo" — que manda a pessoa reiniciar um app que ja
    estava aberto e funcionando.

    A preferida (env/config) e tentada PRIMEIRO e sempre: quem configurou na mao
    manda, e assim uma instancia fora do intervalo continua valendo. A varredura
    e so a rede de seguranca.
    """
    import requests as _rq

    tentativas: list[str] = []
    if preferida:
        tentativas.append(preferida.rstrip("/"))
    tentativas += [f"http://127.0.0.1:{porta}" for porta in portas]

    vistas: set[str] = set()
    for url in tentativas:
        if url in vistas:
            continue
        vistas.add(url)
        try:
            r = _rq.get(f"{url}/health", timeout=timeout_s)
            if r.ok and (r.json() or {}).get("ok"):
                return url
        except Exception:
            continue
    return None

