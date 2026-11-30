"""Carrega arquivos de metodologia (skills) e injeta no prompt do Claude.

Suporta DOIS formatos (resolvidos por `load_skill`):

1. **Flat** — `skills/<name>.md` (frontmatter removido). Formato histórico.
2. **Pasta** — uma skill estilo Anthropic com `SKILL.md` + `references/*.md`. Como o
   pipeline é headless (o modelo roda via HTTP e NÃO tem acesso a arquivos), os
   arquivos de `references/` são INLINADOS no corpo — senão as instruções "abra
   references/X.md" da SKILL.md ficariam apontando pra arquivos que o modelo não
   consegue abrir. Procurada em `skills/<name>/SKILL.md` e em `<pacote>/<name>/SKILL.md`.

Mantém o pipeline headless: editar a metodologia = editar o(s) .md, sem mexer em código.
"""
from __future__ import annotations

import re
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent
SKILLS_DIR = PKG_DIR / "skills"
_CACHE: dict[str, str] = {}

_FRONTMATTER = re.compile(r"^---\s*\n.*?\n---\s*\n", re.DOTALL)


class SkillNotFound(FileNotFoundError):
    """Skill de metodologia não encontrada."""


def clear_cache() -> None:
    _CACHE.clear()


def _strip(text: str) -> str:
    text = text.replace("\r\n", "\n")          # CRLF -> LF (Windows)
    return _FRONTMATTER.sub("", text, count=1).strip()


def _resolve(name: str) -> Path | None:
    """Resolve o `name` (ou path) pra um arquivo .md flat ou uma pasta com SKILL.md.

    Ordem: path direto → flat em skills/ → pasta em skills/ → pasta no pacote.
    """
    cand = Path(name)
    if cand.suffix == ".md" and cand.is_file():
        return cand
    if cand.is_dir() and (cand / "SKILL.md").is_file():
        return cand / "SKILL.md"
    flat = SKILLS_DIR / f"{name}.md"
    if flat.is_file():
        return flat
    for base in (SKILLS_DIR, PKG_DIR):
        skill_md = base / name / "SKILL.md"
        if skill_md.is_file():
            return skill_md
    return None


def _inline_references(skill_md: Path) -> str:
    """Carrega SKILL.md + inlina todos os references/*.md no corpo (pipeline headless)."""
    body = _strip(skill_md.read_text(encoding="utf-8"))
    refs_dir = skill_md.parent / "references"
    if not refs_dir.is_dir():
        return body
    ref_files = sorted(p for p in refs_dir.glob("*.md") if p.is_file())
    if not ref_files:
        return body
    parts = [
        body,
        "\n\n---\n\n"
        "# MATERIAIS DE REFERÊNCIA (já incluídos abaixo)\n\n"
        "Você está num pipeline AUTOMÁTICO e NÃO tem acesso a arquivos: todo o conteúdo "
        "dos arquivos de `references/` citados acima já está colado aqui. Use-o diretamente "
        "— não tente abrir nem ler arquivo nenhum.",
    ]
    for rf in ref_files:
        parts.append(f"\n\n## references/{rf.name}\n\n{_strip(rf.read_text(encoding='utf-8'))}")
    return "".join(parts)


def load_skill(name: str) -> str:
    """Retorna o corpo (sem frontmatter) da skill — flat ou pasta (refs inlinados)."""
    if name in _CACHE:
        return _CACHE[name]
    resolved = _resolve(name)
    if resolved is None:
        raise SkillNotFound(f"skill '{name}' não encontrada (flat skills/{name}.md "
                            f"nem pasta */{name}/SKILL.md)")
    if resolved.name == "SKILL.md":
        text = _inline_references(resolved)
    else:
        text = _strip(resolved.read_text(encoding="utf-8"))
    _CACHE[name] = text
    return text
