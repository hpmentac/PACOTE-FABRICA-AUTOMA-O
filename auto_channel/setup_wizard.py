"""Intake interativo de canal — 7 perguntas que montam o `visual_director.*` no
`channels/<slug>.json`. Espelha o agente Visual Director do DarkPlanner.

Uso: `python -m auto_channel.run setup --channel <slug>`
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


MIXES = {
    "v": {"label": "Apenas video (sem stills geradas)", "mix": {"stock": 0.40, "still": 0.0, "flow": 0.60}},
    "i": {"label": "Apenas imagens (sem clipes Veo)",   "mix": {"stock": 0.0,  "still": 0.85, "flow": 0.15}},
    "m": {"label": "Misto (stock + still + flow)",       "mix": {"stock": 0.50, "still": 0.35, "flow": 0.15}},
}

MIX_RATIOS = {
    "a": ("70/30", {"stock": 0.70, "still": 0.20, "flow": 0.10}),
    "b": ("50/50", {"stock": 0.50, "still": 0.35, "flow": 0.15}),
    "c": ("30/70", {"stock": 0.30, "still": 0.55, "flow": 0.15}),
}


def _ask(prompt: str, *, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    resp = input(f"{prompt}{suffix}: ").strip()
    return resp or default


def _ask_choice(prompt: str, choices: dict[str, str], *, default: str) -> str:
    while True:
        opts = " | ".join(f"[{k}] {v}" for k, v in choices.items())
        resp = input(f"{prompt}\n  {opts}\n  > [{default}] ").strip().lower() or default
        if resp in choices:
            return resp
        print(f"  resposta invalida; escolha entre {list(choices)}")


def _ask_yes_no(prompt: str, *, default: str = "n") -> bool:
    resp = _ask(prompt + " (s/n)", default=default).lower()
    return resp.startswith("s") or resp.startswith("y")


def _load_template(channels_dir: Path) -> dict[str, Any]:
    """Tenta usar fatos_mecanicos.json como base; senao, dict minimo."""
    template = channels_dir / "fatos_mecanicos.json"
    if template.exists():
        return json.loads(template.read_text(encoding="utf-8"))
    return {
        "channel": "",
        "niche": "",
        "sub_niche": "",
        "format": "16:9",
        "target_duration_seconds": 600,
        "claude_model": "claude-sonnet-4-6",
        "voice": {},
        "broll": {"base_queries": []},
        "editor": {},
        "subtitle": {},
        "flow": {},
    }


def run_setup(channel_slug: str, channels_dir: Path) -> Path:
    print(f"\n=== Setup do canal '{channel_slug}' ===")
    print("Vou fazer 7 perguntas e gravar em channels/<slug>.json.")
    print("Estilo do agente Visual Director (Dark Planner).\n")

    path = channels_dir / f"{channel_slug}.json"
    if path.exists():
        print(f"  Canal '{channel_slug}' ja existe; vou ATUALIZAR apenas o bloco visual_director.")
        config: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    else:
        print(f"  Canal NOVO; vou copiar de fatos_mecanicos.json como base.")
        config = _load_template(channels_dir)
        config["channel"] = channel_slug

    if not path.exists():
        config["niche"] = _ask("Nicho (ex.: automotivo, financas, biblico)", default=config.get("niche", ""))
        config["sub_niche"] = _ask("Sub-nicho (ex.: caminhoes, investimentos)", default=config.get("sub_niche", ""))

    print("\n1) Estilo visual (linha unica resumindo lente, paleta, luz, mood). Sera o Style Card travado.")
    print("   Ex: 'documentary cinematic 35mm, golden hour, warm orange/teal, hands-on industrial mood'")
    style_card = _ask("   Style Card", default="documentary cinematic, natural light, restrained palette")

    print("\n2) Tipo de saida visual:")
    mix_choice = _ask_choice("   Escolha", {k: v["label"] for k, v in MIXES.items()}, default="m")
    mix = dict(MIXES[mix_choice]["mix"])

    if mix_choice == "m":
        print("\n3) Proporcao do misto:")
        ratio_choice = _ask_choice(
            "   Escolha", {k: f"{ratio} (stock/gerado)" for k, (ratio, _) in MIX_RATIOS.items()}, default="b",
        )
        mix = dict(MIX_RATIOS[ratio_choice][1])
    else:
        print("\n3) Proporcao: pulado (so faz sentido em misto).")

    print("\n4) Personagem / objeto recorrente (opcional, ENTER para pular).")
    print("   Ex: 'caminhao Scania R450 branco, faroles LED' OU 'Pastor John, 55, terno preto, biblia na mao'")
    char = _ask("   Personagem", default="")
    descriptors = [char] if char else []

    print("\n5) Politica de audio nos clipes Veo:")
    audio_policy = _ask_choice(
        "   Escolha",
        {"a": "ambient_only (so audio ambiente; sem falas)", "b": "with_sfx (ambiente + SFX livres)"},
        default="a",
    )
    audio_policy_val = "ambient_only" if audio_policy == "a" else "with_sfx"

    print("\n6) Texto em cena? (logos, legendas dentro do video gerado)")
    allow_text = _ask_yes_no("   Permitir texto nas cenas?", default="n")

    print("\n7) Idioma do roteiro:")
    language = _ask("   Idioma", default=config.get("language", "pt-BR"))

    print("\n8) (Bonus) Referencia visual: URL, caminho de imagem ou texto descritivo (ENTER pra pular).")
    refs = _ask("   Referencia", default="")

    vd_block = {
        "enabled": True,
        "style_card": style_card,
        "media_mix": mix,
        "character_descriptors": descriptors,
        "reference_notes": refs,
        "audio_policy": audio_policy_val,
        "allow_scene_text": allow_text,
    }
    config["visual_director"] = vd_block
    config["language"] = language

    print("\n=== RESUMO ===")
    print(json.dumps({"visual_director": vd_block, "language": language}, ensure_ascii=False, indent=2))

    if not _ask_yes_no("\nSalvar?", default="s"):
        print("Abortado, nada foi gravado.")
        return path

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nOK -> {path}")
    return path
