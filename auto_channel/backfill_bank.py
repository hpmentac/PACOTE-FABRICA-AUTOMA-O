"""Backfill do banco de assets (F3) a partir dos runs JÁ existentes: indexa as
imagens já geradas (com seus prompts) pra o banco ter material desde o 1º vídeo
novo — em vez de só começar a reusar do 2º vídeo em diante.

Uso:
    py -3.10 -m auto_channel.backfill_bank --channel ecosdasenzala --niche-sub escrav
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

try:
    from auto_channel.asset_bank import AssetBank, BankPolicy, bank_key
except ImportError:  # pragma: no cover
    from .asset_bank import AssetBank, BankPolicy, bank_key


def backfill(runs_dir, bank: AssetBank, *, channel: str, model: str, aspect: str,
             niche_sub: str | None = None) -> dict:
    """Varre runs_dir/*/spec.json e registra no banco cada imagem gerada (com
    image_prompt + arquivo em disco). `niche_sub`: só runs cujo niche/sub_niche
    contém essa string (pra não misturar canais). Retorna stats."""
    stats = {"runs": 0, "registered": 0, "skipped_existing": 0, "no_file": 0, "no_prompt": 0}
    for spec_path in sorted(Path(runs_dir).glob("*/spec.json")):
        try:
            spec = json.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if niche_sub:
            hay = f"{spec.get('niche', '')} {spec.get('sub_niche', '')}".lower()
            if niche_sub.lower() not in hay:
                continue
        stats["runs"] += 1
        run_dir = spec_path.parent
        for beat in spec.get("beats", []):
            prompt = (beat.get("image_prompt") or "").strip()
            if not prompt:
                stats["no_prompt"] += 1
                continue
            img = beat.get("image_file") or beat.get("clip_file")
            if not (img and Path(img).exists()):
                cand = run_dir / "flow_images" / f"beat_{int(beat.get('order', 0)):03d}.jpg"
                img = str(cand) if cand.exists() else None
            if not (img and Path(img).exists()):
                stats["no_file"] += 1
                continue
            k = bank_key(channel=channel, kind="image", prompt=prompt, model=model, aspect=aspect)
            if bank.has(k):
                stats["skipped_existing"] += 1
                continue
            bank.register(key=k, channel=channel, kind="image", src_path=img,
                          prompt=prompt, model=model, aspect=aspect)
            stats["registered"] += 1
    return stats


def _default_bank(bank_dir: str | None) -> AssetBank:
    root = Path(bank_dir) if bank_dir else (Path(__file__).resolve().parent / "bank")
    return AssetBank(root / "bank.sqlite3", root / "store", enabled=True, policy=BankPolicy())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Backfill do banco de assets a partir dos runs existentes.")
    ap.add_argument("--channel", required=True, help="slug do canal (chave do banco)")
    ap.add_argument("--runs-dir", default=str(Path(__file__).resolve().parent / "runs"))
    ap.add_argument("--bank-dir", default=None, help="default: auto_channel/bank")
    ap.add_argument("--model", default="nano_banana_2")
    ap.add_argument("--aspect", default="16:9")
    ap.add_argument("--niche-sub", default=None, help="filtra runs por niche/sub_niche (ex: escrav)")
    args = ap.parse_args(argv)

    bank = _default_bank(args.bank_dir)
    stats = backfill(args.runs_dir, bank, channel=args.channel, model=args.model,
                     aspect=args.aspect, niche_sub=args.niche_sub)
    bank.close()
    print(f"backfill '{args.channel}': {stats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
