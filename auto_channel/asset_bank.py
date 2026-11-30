"""Banco de assets CROSS-VÍDEO (F3) — reusa imagens/clipes já gerados entre vídeos
do MESMO canal, pra não gerar "várias e várias" a mesma atmosfera (candeeiro, fogo,
mãos no tacho, texturas). O material já existe: cada geração do DP fica salva em
disco; este banco indexa por prompt normalizado e devolve o arquivo em vez de gerar.

Chave = sha256(canal | kind | model | aspect | prompt_normalizado[ | duração]).
Como o Style Card é fixo por canal, prompts de atmosfera recorrentes colidem na
mesma chave entre vídeos -> hit. Personagens variam por vídeo -> não colidem (bom:
não reusa protagonista errado).

POLÍTICA ANTI-STRIKE (YouTube pune repetição; o usuário é firme nisso —
feedback-sem-placeholder-so-jogadores):
  - never_same_video: um asset nunca aparece 2× no mesmo vídeo;
  - max_uses: teto de vídeos em que um asset pode aparecer (default 4);
  - max_fraction: fração MÁXIMA das cenas novas de um vídeo que pode vir do banco
    (default 0.4 -> sempre ≥60% material fresco);
  - o reuso ainda ganha variação de movimento (Ken Burns/motion) no editor.
Tudo atrás de `bank.enabled` (default off) -> zero mudança sem ligar.
"""
from __future__ import annotations

import hashlib
import re
import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path


def _norm_prompt(p: str) -> str:
    return re.sub(r"\s+", " ", (p or "").strip().lower())


def bank_key(*, channel: str, kind: str, prompt: str, model: str | None = None,
             aspect: str | None = None, duration: int | None = None) -> str:
    parts = [channel or "", kind or "", model or "", aspect or "", _norm_prompt(prompt)]
    if duration:
        parts.append(str(int(duration)))
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


@dataclass
class BankPolicy:
    never_same_video: bool = True
    max_uses: int = 4          # em quantos vídeos, no máximo, um asset reaparece
    max_fraction: float = 0.4  # teto da fração de cenas novas do vídeo vindas do banco


class AssetBank:
    def __init__(self, db_path, storage_dir, *, enabled: bool = True,
                 policy: BankPolicy | None = None):
        self.enabled = enabled
        self.policy = policy or BankPolicy()
        self.db_path = Path(db_path)
        self.storage_dir = Path(storage_dir)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(self.db_path))
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS assets (
                key TEXT PRIMARY KEY, channel TEXT NOT NULL, kind TEXT NOT NULL,
                path TEXT NOT NULL, prompt TEXT, model TEXT, aspect TEXT,
                uses INTEGER NOT NULL DEFAULT 0, created_at TEXT DEFAULT (datetime('now'))
            )"""
        )
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS uses_log (
                key TEXT, video_id TEXT, created_at TEXT DEFAULT (datetime('now'))
            )"""
        )
        self._db.commit()

    # ---------------------------------------------------------------- queries
    def _row(self, key: str) -> sqlite3.Row | None:
        cur = self._db.execute("SELECT * FROM assets WHERE key=?", (key,))
        return cur.fetchone()

    def has(self, key: str) -> bool:
        return self._row(key) is not None

    def uses(self, key: str) -> int:
        row = self._row(key)
        return int(row["uses"]) if row else 0

    # ---------------------------------------------------------------- register
    def register(self, *, key: str, channel: str, kind: str, src_path,
                 prompt: str = "", model: str | None = None,
                 aspect: str | None = None) -> str:
        """Copia o arquivo gerado pro storage do banco e indexa. Idempotente por key.
        Retorna o caminho ARMAZENADO (dentro do banco)."""
        src = Path(src_path)
        existing = self._row(key)
        if existing and Path(existing["path"]).exists():
            return existing["path"]
        sub = self.storage_dir / channel / (kind + "s")
        sub.mkdir(parents=True, exist_ok=True)
        dst = sub / f"{key}{src.suffix or '.bin'}"
        if src.exists() and not dst.exists():
            shutil.copy2(src, dst)
        self._db.execute(
            """INSERT INTO assets(key, channel, kind, path, prompt, model, aspect)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(key) DO UPDATE SET path=excluded.path""",
            (key, channel, kind, str(dst), prompt, model, aspect),
        )
        self._db.commit()
        return str(dst)

    # ---------------------------------------------------------------- lookup
    def lookup(self, key: str, *, video_id: str, used_this_video: set,
               bank_used: int, total_planned: int) -> str | None:
        """Devolve o caminho de um asset reusável se a POLÍTICA permitir; senão None
        (o caller gera fresco)."""
        if not self.enabled:
            return None
        if self.policy.never_same_video and key in used_this_video:
            return None
        # teto de fração: sempre sobra material fresco no vídeo
        if total_planned > 0 and self.policy.max_fraction is not None:
            if bank_used >= self.policy.max_fraction * total_planned:
                return None
        row = self._row(key)
        if not row:
            return None
        if int(row["uses"]) >= self.policy.max_uses:
            return None
        if not Path(row["path"]).exists():
            return None
        return row["path"]

    # ---------------------------------------------------------------- record
    def record_use(self, key: str, video_id: str) -> None:
        self._db.execute("UPDATE assets SET uses = uses + 1 WHERE key=?", (key,))
        self._db.execute(
            "INSERT INTO uses_log(key, video_id) VALUES(?,?)", (key, video_id)
        )
        self._db.commit()

    def close(self) -> None:
        try:
            self._db.close()
        except Exception:
            pass


# ══════════════════════════════════════════════════════════════════════════════
# Integração com o pipeline (pré-passo reuso + pós-passo registro). Genéricos:
# operam em qualquer objeto beat com .order/.kind/.image_prompt/.image_file/.clip_file.
# ══════════════════════════════════════════════════════════════════════════════
def apply_bank_reuse(bank: "AssetBank | None", beats, *, channel: str, model: str | None,
                     aspect: str | None, video_id: str, target_dir) -> tuple[int, set]:
    """PRÉ-PASSO: para cada beat de geração (tem image_prompt, ainda sem arquivo),
    tenta reusar do banco. Em hit: copia o arquivo pro target_dir, seta image_file
    (+clip_file p/ still), record_use. Retorna (nº reusados, set de orders reusados)."""
    if bank is None:
        return 0, set()

    def _has_file(b) -> bool:
        for attr in ("image_file", "clip_file"):
            v = getattr(b, attr, None)
            if v and Path(v).exists():
                return True
        return False

    gen = [b for b in beats if (getattr(b, "image_prompt", "") or "").strip() and not _has_file(b)]
    total = len(gen)
    target = Path(target_dir)
    target.mkdir(parents=True, exist_ok=True)
    used_keys: set = set()
    hit_orders: set = set()
    bank_used = 0
    for b in gen:
        k = bank_key(channel=channel, kind="image", prompt=b.image_prompt, model=model, aspect=aspect)
        hit = bank.lookup(k, video_id=video_id, used_this_video=used_keys,
                          bank_used=bank_used, total_planned=total)
        if not hit:
            continue
        dst = target / f"beat_{b.order:03d}{Path(hit).suffix or '.jpg'}"
        shutil.copy2(hit, dst)
        b.image_file = str(dst.resolve())
        if getattr(b, "kind", None) == "still":
            b.clip_file = b.image_file       # still: clip = imagem (Ken Burns no editor)
        used_keys.add(k)
        hit_orders.add(b.order)
        bank_used += 1
        bank.record_use(k, video_id)
    return bank_used, hit_orders


def register_generated(bank: "AssetBank | None", beats, hit_orders: set, *,
                       channel: str, model: str | None, aspect: str | None) -> int:
    """PÓS-PASSO: indexa no banco as imagens GERADAS neste run (não as reusadas)."""
    if bank is None:
        return 0
    n = 0
    for b in beats:
        if getattr(b, "order", None) in hit_orders:
            continue
        prompt = (getattr(b, "image_prompt", "") or "").strip()
        img = getattr(b, "image_file", None)
        if not prompt or not (img and Path(img).exists()):
            continue
        actual_model = getattr(b, "image_model", None) or model
        k = bank_key(
            channel=channel, kind="image", prompt=prompt,
            model=actual_model, aspect=aspect,
        )
        if bank.has(k):
            continue
        bank.register(key=k, channel=channel, kind="image", src_path=img,
                      prompt=prompt, model=actual_model, aspect=aspect)
        n += 1
    return n
