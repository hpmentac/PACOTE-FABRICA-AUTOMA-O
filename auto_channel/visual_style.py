"""Resolve a camada de estilo visual opcional de cada canal.

O Visual Director continua sendo a metodologia universal. Este módulo cuida
somente da estética substituível e mantém os arquivos do usuário fora do
manifesto gerenciado pelo atualizador da Fábrica.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal


PKG_DIR = Path(__file__).resolve().parent
VISUAL_SKILLS_DIR = PKG_DIR / "user_data" / "visual_skills"
MAX_SKILL_BYTES = 512 * 1024
MIN_SKILL_CHARS = 80

_FRONTMATTER = re.compile(r"^---\s*\n.*?\n---\s*\n", re.DOTALL)
_NON_SLUG = re.compile(r"[^a-z0-9]+")

VisualStyleStatus = Literal["default", "custom", "invalid"]


@dataclass(frozen=True)
class VisualStyleSelection:
    """Resultado seguro da resolução estética de um canal."""

    status: VisualStyleStatus
    slug: str
    body: str
    anchor: str
    skill_path: Path
    warning: str = ""

    @property
    def is_custom(self) -> bool:
        return self.status == "custom"


def normalize_channel_slug(value: str) -> str:
    """Converte nome/slug do canal em filename estável e sem travessia."""
    folded = unicodedata.normalize("NFKD", str(value or ""))
    ascii_only = folded.encode("ascii", "ignore").decode("ascii").lower()
    return _NON_SLUG.sub("_", ascii_only).strip("_") or "canal"


def channel_slug(config: dict[str, Any]) -> str:
    return normalize_channel_slug(str(config.get("slug") or config.get("channel") or "canal"))


def visual_style_paths(
    config_or_slug: dict[str, Any] | str,
    *,
    data_dir: Path | None = None,
) -> tuple[Path, Path]:
    slug = (
        channel_slug(config_or_slug)
        if isinstance(config_or_slug, dict)
        else normalize_channel_slug(config_or_slug)
    )
    root = Path(data_dir) if data_dir is not None else VISUAL_SKILLS_DIR
    return root / f"{slug}.md", root / f"{slug}.json"


def _strip_frontmatter(text: str) -> str:
    normalized = text.replace("\r\n", "\n").lstrip("\ufeff")
    return _FRONTMATTER.sub("", normalized, count=1).strip()


def _heading_key(line: str) -> str:
    raw = line.strip().lstrip("#").strip()
    folded = unicodedata.normalize("NFKD", raw)
    return folded.encode("ascii", "ignore").decode("ascii").casefold()


def extract_style_anchor(body: str, *, max_chars: int = 1200) -> str:
    """Extrai uma âncora curta para travar prompts finais de imagem e vídeo.

    Skills criadas pela UI usam `## Âncora do estilo`. Para skills importadas,
    o início do corpo é um fallback deliberado e limitado.
    """
    lines = body.splitlines()
    start: int | None = None
    for index, line in enumerate(lines):
        if not line.lstrip().startswith("#"):
            continue
        if _heading_key(line) in {
            "ancora do estilo",
            "ancora visual",
            "style anchor",
            "visual style anchor",
        }:
            start = index + 1
            break

    if start is not None:
        selected: list[str] = []
        for line in lines[start:]:
            if line.lstrip().startswith("#"):
                break
            if line.strip():
                selected.append(line.strip())
        anchor = " ".join(selected).strip()
        if anchor:
            return anchor[:max_chars].rstrip()

    fallback = " ".join(
        line.strip()
        for line in lines
        if line.strip() and not line.lstrip().startswith("#")
    )
    return fallback[:max_chars].rstrip()


def _invalid(slug: str, skill_path: Path, message: str) -> VisualStyleSelection:
    return VisualStyleSelection(
        status="invalid",
        slug=slug,
        body="",
        anchor="",
        skill_path=skill_path,
        warning=message,
    )


def resolve_visual_style(
    config: dict[str, Any],
    *,
    data_dir: Path | None = None,
) -> VisualStyleSelection:
    """Resolve custom > padrão, sempre retornando fallback não bloqueante."""
    slug = channel_slug(config)
    skill_path, binding_path = visual_style_paths(slug, data_dir=data_dir)

    if not binding_path.is_file():
        return VisualStyleSelection("default", slug, "", "", skill_path)

    try:
        if binding_path.stat().st_size > 64 * 1024:
            return _invalid(slug, skill_path, "cadastro da skill visual é grande demais; usando padrão")
        binding = json.loads(binding_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return _invalid(slug, skill_path, f"cadastro da skill visual inválido ({exc}); usando padrão")

    if not isinstance(binding, dict) or binding.get("schema_version") != 1:
        return _invalid(slug, skill_path, "cadastro da skill visual incompatível; usando padrão")
    if binding.get("active") is not True:
        return VisualStyleSelection("default", slug, "", "", skill_path)
    if not skill_path.is_file():
        return _invalid(slug, skill_path, "skill visual personalizada não encontrada; usando padrão")

    try:
        if skill_path.stat().st_size > MAX_SKILL_BYTES:
            return _invalid(slug, skill_path, "skill visual personalizada é grande demais; usando padrão")
        body = _strip_frontmatter(skill_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return _invalid(slug, skill_path, f"skill visual personalizada ilegível ({exc}); usando padrão")

    if len(body) < MIN_SKILL_CHARS:
        return _invalid(slug, skill_path, "skill visual personalizada muito curta; usando padrão")
    anchor = extract_style_anchor(body)
    if len(anchor) < 12:
        return _invalid(slug, skill_path, "skill visual sem descrição estética útil; usando padrão")

    return VisualStyleSelection(
        status="custom",
        slug=slug,
        body=body,
        anchor=anchor,
        skill_path=skill_path,
    )


__all__ = [
    "MAX_SKILL_BYTES",
    "MIN_SKILL_CHARS",
    "VISUAL_SKILLS_DIR",
    "VisualStyleSelection",
    "channel_slug",
    "extract_style_anchor",
    "normalize_channel_slug",
    "resolve_visual_style",
    "visual_style_paths",
]
