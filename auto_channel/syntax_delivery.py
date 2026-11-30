from __future__ import annotations

import json
import os
import re
import shutil
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import quote
from urllib.request import Request, urlopen


def _slugify(value: str, fallback: str = "video") -> str:
    value = unicodedata.normalize("NFKD", value or "")
    value = value.encode("ascii", "ignore").decode("ascii")
    value = re.sub(r"[^a-zA-Z0-9]+", "_", value).strip("_").lower()
    return value or fallback


def _sanitize_filename(value: str, fallback: str = "video", max_length: int = 200) -> str:
    value = re.sub(r'[<>:"/\\|?*]', "", str(value or ""))
    value = re.sub(r"\s+", " ", value).strip()
    return value[:max_length] or fallback


def syntax_meta_path_for_script(script_file: str | None) -> Path | None:
    if not script_file:
        return None
    path = Path(script_file)
    return path.with_suffix(".syntax_meta.json")


def _load_meta(meta_path: Path | None) -> dict[str, Any] | None:
    if meta_path is None or not meta_path.exists():
        return None
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def syntax_overrides_for_script(script_file: str | None) -> dict[str, Any]:
    """Lê o `.syntax_meta.json` irmão do roteiro (gravado pela bridge com o payload
    do Syntax) e devolve os overrides que o pipeline deve honrar:
      - title: o título REAL do card (não o derivado do nome do arquivo c/ timestamp)
      - voice_id: a voz escolhida no Syntax (canal) — sobrescreve a da config do canal,
        no espírito do modelo BBB (voz por canal). Ausente (ex.: Retomar) => cai na config.
    Retorna {} quando não há meta/JWT. Nunca levanta."""
    try:
        meta = _load_meta(syntax_meta_path_for_script(script_file))
    except Exception:  # noqa: BLE001 — override é best-effort; nunca derruba o run
        return {}
    if not meta:
        return {}
    payload = meta.get("payload") if isinstance(meta.get("payload"), dict) else {}
    out: dict[str, Any] = {}
    title = meta.get("title") or payload.get("titulo") or payload.get("title")
    if title and str(title).strip():
        out["title"] = str(title).strip()
    voice_id = payload.get("voice_id") or meta.get("voice_id")
    if voice_id and str(voice_id).strip():
        out["voice_id"] = str(voice_id).strip()
    return out


def _canais_bases() -> list[Path]:
    """Onde procurar as pastas de canal NESTA máquina, em ordem de preferência."""
    bases: list[Path] = []
    env = os.environ.get("AUTO_CHANNEL_DELIVERY_BASE") or os.environ.get("CANAIS_DIR")
    if env:
        bases.append(Path(env))
    for letra in ("D", "C", "E", "F", "G", "H"):
        bases.append(Path(f"{letra}:/Canais"))
    home = os.environ.get("USERPROFILE") or os.environ.get("HOME")
    if home:
        bases.append(Path(home) / "Canais")
    return bases


def _fallback_base() -> Path:
    """Base de entrega quando o payload NÃO traz canal_pasta (ex.: canal sem 'Pasta
    local' cadastrada). Evita o vídeo ficar 'perdido' em runs/. Ordem: env
    AUTO_CHANNEL_DELIVERY_BASE -> D:\\Canais (convenção do usuário) -> <repo>/prontos."""
    env = os.environ.get("AUTO_CHANNEL_DELIVERY_BASE")
    if env:
        return Path(env)
    d_canais = Path("D:/Canais")
    if d_canais.exists():
        return d_canais
    return Path(__file__).resolve().parent / "prontos"


def _resolve_canal_pasta(raw: str) -> Path:
    """`channels.local_folder` do Supabase é COMPARTILHADO entre as máquinas
    (ex.: `D:\\Canais\\historias`), mas o PC do sócio pode não ter disco D: — aí o
    mkdir da entrega estoura e o card fica preso em Áudio pra sempre.

    Espelha o `resolveCanalPasta` do BBB (0.25.1): honra o caminho original quando
    ele existe (ou quando o drive existe e a pasta ainda vai ser criada); senão
    procura uma pasta de MESMO NOME nas bases de Canais desta máquina."""
    p = Path(str(raw))
    if p.exists():
        return p
    name = p.name or "canal"
    for base in _canais_bases():
        candidato = base / name
        if candidato.exists():
            return candidato
    anchor = p.anchor
    if anchor and Path(anchor).exists():
        return p  # drive existe: é só a 1ª entrega — o mkdir cria a pasta
    for base in _canais_bases():
        if base.exists():
            return base / name
    return _fallback_base() / _slugify(name, "canal")


def _target_root(meta: dict[str, Any], job: dict[str, Any] | None = None) -> Path:
    payload = meta.get("payload") if isinstance(meta.get("payload"), dict) else {}
    raw = (
        meta.get("output_dir")
        or payload.get("output_dir")
        or payload.get("canal_pasta_path")
        or meta.get("canal_pasta")
        or payload.get("canal_pasta")
    )
    if raw:
        return _resolve_canal_pasta(str(raw))
    # FALLBACK: nunca deixa o vídeo perdido no runs/ — entrega por canal.
    channel = str((job or {}).get("channel") or payload.get("canal") or payload.get("channel") or "").strip()
    return _fallback_base() / _slugify(channel, "canal")


def _target_path(meta: dict[str, Any], job: dict[str, Any] | None = None) -> Path:
    root = _target_root(meta, job)
    payload = meta.get("payload") if isinstance(meta.get("payload"), dict) else {}
    ciclo = meta.get("ciclo") or payload.get("ciclo")
    title = str(meta.get("title") or payload.get("titulo") or payload.get("title") or "video")
    raw_number = meta.get("numero_video") or payload.get("numero_video")
    try:
        number = int(raw_number)
    except (TypeError, ValueError):
        number = 0
    base_name = f"video {number} - {title}" if number > 0 else title
    target_dir = root / str(ciclo) / "prontos" if ciclo else root / "prontos"
    return target_dir / f"{_sanitize_filename(base_name)}.mp4"


def _write_meta(meta_path: Path, meta: dict[str, Any]) -> None:
    payload = json.dumps(meta, ensure_ascii=False, indent=2)
    tmp = meta_path.with_name(meta_path.name + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(meta_path)


def _payload(meta: dict[str, Any]) -> dict[str, Any]:
    payload = meta.get("payload")
    return payload if isinstance(payload, dict) else {}


def _http_request(method: str, url: str, *, headers: dict[str, str] | None = None,
                  body: dict[str, Any] | None = None) -> tuple[int, bytes]:
    data = json.dumps(body or {}).encode("utf-8") if body is not None else None
    req = Request(url, data=data, method=method, headers=headers or {})
    try:
        with urlopen(req, timeout=20) as res:  # noqa: S310 - configured Supabase URL from env
            return int(getattr(res, "status", 200)), res.read()
    except Exception as exc:  # noqa: BLE001 - normalize urllib HTTPError shape for caller
        status = int(getattr(exc, "code", 0) or 0)
        if status:
            try:
                return status, exc.read()
            except Exception:
                return status, str(exc).encode("utf-8")
        raise


def _refresh_supabase_token(refresh_token: str, *, http_request=None) -> str | None:
    supabase_url = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
    anon_key = os.environ.get("SUPABASE_ANON_KEY") or ""
    if not (supabase_url and anon_key and refresh_token):
        return None
    client = http_request or _http_request
    status, raw = client(
        "POST",
        f"{supabase_url}/auth/v1/token?grant_type=refresh_token",
        headers={
            "apikey": anon_key,
            "Content-Type": "application/json",
        },
        body={"refresh_token": refresh_token},
    )
    if not (200 <= status < 300):
        return None
    try:
        data = json.loads(raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw)
    except (TypeError, ValueError, AttributeError):
        return None
    token = data.get("access_token") if isinstance(data, dict) else None
    return str(token) if token else None


def patch_syntax_card(meta: dict[str, Any], *, http_request=None) -> dict[str, Any]:
    supabase_url = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
    anon_key = os.environ.get("SUPABASE_ANON_KEY") or ""
    pipeline_item_id = str(meta.get("pipeline_item_id") or _payload(meta).get("pipeline_item_id") or "").strip()
    access_token = str(_payload(meta).get("user_access_token") or meta.get("user_access_token") or "").strip()
    if not pipeline_item_id:
        return {"patched": False, "reason": "pipeline_item_id_missing"}
    if not (supabase_url and anon_key):
        return {"patched": False, "reason": "supabase_env_missing"}
    if not access_token:
        return {"patched": False, "reason": "user_access_token_missing"}

    client = http_request or _http_request
    url = f"{supabase_url}/rest/v1/pipeline_items?id=eq.{quote(pipeline_item_id, safe='')}"
    body = {"stage": "editing", "status": "on_track"}

    def _patch(token: str) -> tuple[int, bytes]:
        return client(
            "PATCH",
            url,
            headers={
                "apikey": anon_key,
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Prefer": "return=minimal",
            },
            body=body,
        )

    # NUNCA grant_type=refresh_token. O GoTrue rotaciona: gastar o refresh
    # da foto do payload invalida o que o Syntax guarda e o app cai no login.
    # 401 aqui e esperado em job longo; o reconciliador do renderer cobre.
    status, raw = _patch(access_token)
    refreshed = False
    if 200 <= status < 300:
        return {"patched": True, "pipeline_item_id": pipeline_item_id, "refreshed": refreshed}
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    return {
        "patched": False,
        "reason": "supabase_patch_failed",
        "status": status,
        "body": text[:500],
        "refreshed": refreshed,
    }


def deliver_output(job: dict[str, Any], video_path: str | None, *, http_request=None) -> dict[str, Any]:
    """Copy a completed AutoChannel MP4 back into the Syntax channel folder.

    This is intentionally best-effort. The MP4 copy is the primary delivery;
    the optional Supabase PATCH is recorded but never turns a ready MP4 into a
    failed job.
    """
    if not video_path:
        return {"delivered": False, "reason": "video_path_missing"}
    src = Path(video_path)
    if not src.exists():
        return {"delivered": False, "reason": "video_missing", "video_path": str(src)}
    meta_path = syntax_meta_path_for_script(str(job.get("script_file") or ""))
    meta = _load_meta(meta_path)
    if meta is None or meta_path is None:
        return {"delivered": False, "reason": "syntax_meta_missing"}
    target = _target_path(meta, job)  # sempre resolve (fallback por canal)

    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, target)
    meta["job_id"] = job.get("job_id") or meta.get("job_id")
    meta["delivered_video"] = str(target)
    meta["delivered_at_stage"] = "worker_complete"
    try:
        meta["syntax_patch"] = patch_syntax_card(meta, http_request=http_request)
    except Exception as exc:  # noqa: BLE001 - API status must never invalidate copied MP4
        meta["syntax_patch"] = {"patched": False, "reason": "patch_error", "error": str(exc)}
    _write_meta(meta_path, meta)
    return {
        "delivered": True,
        "delivered_video": str(target),
        "meta_file": str(meta_path),
        "syntax_patch": meta.get("syntax_patch"),
    }
