"""SkillsView — editor/instalador das skills de roteiro por canal.

Cada canal usa, por convencao de nome, a skill ``skills/skill-roteiro-<slug>.md``
(com fallback automatico para ``skill-roteiro-default.md`` quando o canal nao
tem a sua). Essa skill e a METODOLOGIA EDITORIAL que o roteirista IA injeta no
prompt quando o pipeline roda em modo ``--title``.

Esta tela deixa o usuario:
    * escolher um canal (ou a skill ``default``) num dropdown;
    * editar a skill markdown completa (frontmatter + corpo) numa textbox grande;
    * salvar -> grava em ``skills/skill-roteiro-<slug>.md`` (UTF-8, LF) e limpa o
      cache do ``skill_loader`` pra surtir efeito imediato;
    * importar de um .md/.txt (ex.: um blueprint pronto da pasta de Downloads);
    * abrir no editor externo do sistema.

Sem perda de edicao ao trocar de canal: cada slug tem um buffer em memoria.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import customtkinter as ctk
    from tkinter import filedialog
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "customtkinter is required for the auto_channel UI. "
        "Install with: pip install customtkinter"
    ) from exc

from .. import theme as T

# auto_channel/ui/views/skills.py -> auto_channel/
_PKG_ROOT = Path(__file__).resolve().parents[2]
_CHANNELS_DIR = _PKG_ROOT / "channels"
_SKILLS_DIR = _PKG_ROOT / "skills"

_DEFAULT_SLUG = "default"
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


def _skill_path(slug: str) -> Path:
    return _SKILLS_DIR / f"skill-roteiro-{slug}.md"


def _skeleton(slug: str, channel_name: str) -> str:
    """Esqueleto pre-preenchido quando a skill ainda nao existe."""
    nice = channel_name or slug.replace("_", " ").title()
    return (
        "---\n"
        f"name: skill-roteiro-{slug}\n"
        f"description: Metodologia editorial do canal {nice} — descreva em 1-2 linhas "
        "o estilo/nicho (usada como contexto pelo roteirista IA).\n"
        "---\n\n"
        f"# Roteiro — {nice}\n\n"
        "Voce esta escrevendo a NARRACAO COMPLETA de um video do canal. Saida: APENAS o\n"
        "texto corrido da narracao em paragrafos, prontos para voiceover. Sem markdown,\n"
        "sem headings, sem timestamps, sem rotulos de cena, sem notas.\n\n"
        "## Objetivo\n\n"
        "(Cole/escreva aqui a metodologia do canal: arco dramatico, hook obrigatorio,\n"
        "voz e publico, regras de estrutura, exemplos. Quanto mais especifico, melhor\n"
        "fica o roteiro.)\n"
    )


class SkillsView(ctk.CTkFrame):
    """Editor das skills de roteiro (uma por canal + a default)."""

    def __init__(self, master, app: Optional[Any] = None, **kwargs) -> None:
        super().__init__(master, fg_color=T.BG_PRIMARY, corner_radius=0, **kwargs)
        self.app = app

        # buffers em memoria por slug (evita perder edicao ao trocar de canal)
        self._buffers: Dict[str, str] = {}
        self._saved: Dict[str, str] = {}      # ultima versao em disco por slug
        self._channel_names: Dict[str, str] = {}
        self._slugs: List[str] = []
        self._current: Optional[str] = None

        self.grid_rowconfigure(2, weight=1)
        self.grid_columnconfigure(0, weight=1)

        self._build_header()
        self._build_toolbar()
        self._build_editor()
        self._build_footer()

        self._reload_channels()

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------
    def _build_header(self) -> None:
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=T.PAD_XL, pady=(T.PAD_XL, T.PAD_SM))
        header.grid_columnconfigure(0, weight=1)

        title_wrap = ctk.CTkFrame(header, fg_color="transparent")
        title_wrap.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            title_wrap, text="Skills de Roteiro",
            font=T.FONT_TITLE, text_color=T.TEXT_PRIMARY, anchor="w",
        ).pack(side="left")
        ctk.CTkLabel(
            title_wrap, text=f"  ·  {_SKILLS_DIR}",
            font=T.FONT_MONO_SMALL, text_color=T.TEXT_DIM, anchor="w",
        ).pack(side="left", padx=(T.PAD_SM, 0))

        ctk.CTkButton(
            header, text="Recarregar canais",
            command=self._reload_channels,
            width=150, height=32, corner_radius=T.RADIUS_MD,
            fg_color=T.BG_TERTIARY, hover_color=T.BORDER,
            text_color=T.TEXT_PRIMARY, font=T.FONT_SMALL_BOLD,
        ).grid(row=0, column=1, sticky="e")

    def _build_toolbar(self) -> None:
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.grid(row=1, column=0, sticky="ew", padx=T.PAD_XL, pady=(0, T.PAD_SM))
        bar.grid_columnconfigure(3, weight=1)

        ctk.CTkLabel(
            bar, text="Canal:", font=T.FONT_BODY_BOLD,
            text_color=T.TEXT_MUTED,
        ).grid(row=0, column=0, sticky="w", padx=(0, T.PAD_SM))

        self._channel_menu = ctk.CTkOptionMenu(
            bar, values=["—"], command=self._on_channel_change,
            width=240, height=32, corner_radius=T.RADIUS_MD,
            fg_color=T.BG_TERTIARY, button_color=T.BG_TERTIARY,
            button_hover_color=T.BORDER, text_color=T.TEXT_PRIMARY,
            font=T.FONT_BODY,
        )
        self._channel_menu.grid(row=0, column=1, sticky="w")

        # status pill (existe / novo)
        self._status_pill = ctk.CTkLabel(
            bar, text="", font=T.FONT_SMALL_BOLD,
            corner_radius=12, fg_color=T.BG_TERTIARY,
            text_color=T.TEXT_MUTED, width=120, height=26,
        )
        self._status_pill.grid(row=0, column=2, sticky="w", padx=(T.PAD_MD, 0))

        # contadores (chars / palavras / frontmatter)
        self._counters = ctk.CTkLabel(
            bar, text="", font=T.FONT_MONO_SMALL,
            text_color=T.TEXT_DIM, anchor="e",
        )
        self._counters.grid(row=0, column=3, sticky="e")

    def _build_editor(self) -> None:
        wrap = ctk.CTkFrame(
            self, fg_color=T.BG_SECONDARY, corner_radius=T.RADIUS_LG,
            border_color=T.BORDER, border_width=1,
        )
        wrap.grid(row=2, column=0, sticky="nsew", padx=T.PAD_XL, pady=(0, T.PAD_SM))
        wrap.grid_rowconfigure(0, weight=1)
        wrap.grid_columnconfigure(0, weight=1)

        self._editor = ctk.CTkTextbox(
            wrap, fg_color=T.BG_INPUT, text_color=T.TEXT_PRIMARY,
            corner_radius=T.RADIUS_MD, font=T.FONT_MONO,
            wrap="word", undo=True,
            scrollbar_button_color=T.BG_TERTIARY,
            scrollbar_button_hover_color=T.BORDER,
        )
        self._editor.grid(row=0, column=0, sticky="nsew", padx=T.PAD_SM, pady=T.PAD_SM)
        # recomputa contadores/dirty a cada tecla
        self._editor.bind("<KeyRelease>", lambda _e: self._on_text_changed())

    def _build_footer(self) -> None:
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=3, column=0, sticky="ew", padx=T.PAD_XL, pady=(0, T.PAD_XL))
        footer.grid_columnconfigure(2, weight=1)

        self._btn_save = ctk.CTkButton(
            footer, text="Salvar skill",
            command=self._on_save,
            width=150, height=36, corner_radius=T.RADIUS_MD,
            fg_color=T.ACCENT_AMBER, hover_color=T.ACCENT_AMBER_HOVER,
            text_color="#1a1612", font=T.FONT_BODY_BOLD,
        )
        self._btn_save.grid(row=0, column=0, sticky="w")

        ctk.CTkButton(
            footer, text="Reverter",
            command=self._on_revert,
            width=110, height=36, corner_radius=T.RADIUS_MD,
            fg_color=T.BG_TERTIARY, hover_color=T.BORDER,
            text_color=T.TEXT_PRIMARY, font=T.FONT_SMALL_BOLD,
        ).grid(row=0, column=1, sticky="w", padx=(T.PAD_SM, 0))

        # mensagem de status (salvo / erro)
        self._msg = ctk.CTkLabel(
            footer, text="", font=T.FONT_SMALL,
            text_color=T.TEXT_MUTED, anchor="e",
        )
        self._msg.grid(row=0, column=2, sticky="e", padx=T.PAD_SM)

        ctk.CTkButton(
            footer, text="Importar .md/.txt",
            command=self._on_import,
            width=150, height=36, corner_radius=T.RADIUS_MD,
            fg_color=T.BG_TERTIARY, hover_color=T.BORDER,
            text_color=T.TEXT_PRIMARY, font=T.FONT_SMALL_BOLD,
        ).grid(row=0, column=3, sticky="e", padx=(0, T.PAD_SM))

        ctk.CTkButton(
            footer, text="Abrir externo",
            command=self._on_open_external,
            width=130, height=36, corner_radius=T.RADIUS_MD,
            fg_color=T.BG_TERTIARY, hover_color=T.BORDER,
            text_color=T.TEXT_PRIMARY, font=T.FONT_SMALL_BOLD,
        ).grid(row=0, column=4, sticky="e")

    # ------------------------------------------------------------------
    # Channel discovery / load
    # ------------------------------------------------------------------
    def _reload_channels(self) -> None:
        self._channel_names = {}
        slugs: List[str] = []
        if _CHANNELS_DIR.exists():
            for p in sorted(_CHANNELS_DIR.glob("*.json")):
                if p.name.endswith(".bak") or ".bak." in p.name:
                    continue
                slug = p.stem
                name = slug
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    name = str(data.get("channel") or slug)
                    slug = str(data.get("slug") or p.stem)
                except Exception:
                    pass
                slugs.append(slug)
                self._channel_names[slug] = name
        # default sempre presente (skill-roteiro-default.md)
        if _DEFAULT_SLUG not in slugs:
            slugs.append(_DEFAULT_SLUG)
        self._channel_names.setdefault(_DEFAULT_SLUG, "(skill default / fallback)")
        self._slugs = slugs

        labels = [self._label_for(s) for s in slugs]
        self._channel_menu.configure(values=labels or ["—"])

        # mantem selecao atual se ainda existe; senao primeira
        target = self._current if self._current in slugs else (slugs[0] if slugs else None)
        if target is None:
            return
        self._channel_menu.set(self._label_for(target))
        self._load_slug(target)

    def _label_for(self, slug: str) -> str:
        name = self._channel_names.get(slug, slug)
        exists = "●" if _skill_path(slug).exists() else "○"
        return f"{exists}  {name}  ({slug})"

    def _slug_from_label(self, label: str) -> Optional[str]:
        m = re.search(r"\(([a-z0-9_]+)\)\s*$", label.strip())
        if m:
            return m.group(1)
        return None

    def _on_channel_change(self, label: str) -> None:
        slug = self._slug_from_label(label)
        if not slug:
            return
        # salva edicao atual no buffer antes de trocar
        self._flush_editor_to_buffer()
        self._load_slug(slug)

    def _load_slug(self, slug: str) -> None:
        self._current = slug
        # buffer em memoria tem prioridade (edicao nao salva), senao disco, senao esqueleto
        if slug in self._buffers:
            text = self._buffers[slug]
        else:
            path = _skill_path(slug)
            if path.exists():
                text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
            else:
                text = _skeleton(slug, self._channel_names.get(slug, ""))
            self._saved[slug] = text if path.exists() else ""
            self._buffers[slug] = text

        self._editor.delete("1.0", "end")
        self._editor.insert("1.0", text)
        self._set_msg("")
        self._refresh_status()

    # ------------------------------------------------------------------
    # Edit / status
    # ------------------------------------------------------------------
    def _editor_text(self) -> str:
        return self._editor.get("1.0", "end-1c")

    def _flush_editor_to_buffer(self) -> None:
        if self._current is not None:
            self._buffers[self._current] = self._editor_text()

    def _on_text_changed(self) -> None:
        if self._current is not None:
            self._buffers[self._current] = self._editor_text()
        self._refresh_status()

    def _is_dirty(self) -> bool:
        if self._current is None:
            return False
        return self._buffers.get(self._current, "") != self._saved.get(self._current, "")

    def _refresh_status(self) -> None:
        if self._current is None:
            return
        slug = self._current
        text = self._editor_text()
        exists = _skill_path(slug).exists()
        dirty = self._is_dirty()

        # pill: novo / em disco / alterado
        if dirty:
            self._status_pill.configure(text="• alterado", fg_color=T.ACCENT_YELLOW, text_color="#1a1612")
        elif exists:
            self._status_pill.configure(text="● em disco", fg_color=T.BG_TERTIARY, text_color=T.ACCENT_GREEN)
        else:
            self._status_pill.configure(text="○ nao salvo", fg_color=T.BG_TERTIARY, text_color=T.TEXT_MUTED)

        # contadores + validacao de frontmatter
        chars = len(text)
        words = len(text.split())
        fm_ok, fm_msg = self._validate_frontmatter(text)
        fm_tag = "frontmatter OK" if fm_ok else f"frontmatter: {fm_msg}"
        self._counters.configure(
            text=f"{chars:,} chars · {words:,} palavras · {fm_tag}",
            text_color=(T.TEXT_DIM if fm_ok else T.ACCENT_RED),
        )

        # botao salvar destacado quando ha mudanca
        self._btn_save.configure(
            fg_color=T.ACCENT_AMBER if dirty else T.BG_TERTIARY,
            text_color="#1a1612" if dirty else T.TEXT_MUTED,
        )

    @staticmethod
    def _validate_frontmatter(text: str) -> tuple[bool, str]:
        m = _FRONTMATTER_RE.match(text.lstrip("﻿"))
        if not m:
            return False, "ausente (--- ... ---)"
        block = m.group(1)
        if "name:" not in block:
            return False, "falta name:"
        if "description:" not in block:
            return False, "falta description:"
        return True, ""

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _on_save(self) -> None:
        if self._current is None:
            return
        slug = self._current
        text = self._editor_text()

        fm_ok, fm_msg = self._validate_frontmatter(text)
        if not fm_ok:
            self._set_msg(f"nao salvo: {fm_msg}", error=True)
            return
        if len(text.strip()) < 50:
            self._set_msg("nao salvo: skill muito curta", error=True)
            return

        path = _skill_path(slug)
        try:
            _SKILLS_DIR.mkdir(parents=True, exist_ok=True)
            # normaliza LF e garante newline final
            normalized = text.replace("\r\n", "\n").rstrip() + "\n"
            path.write_text(normalized, encoding="utf-8")
        except Exception as e:  # pragma: no cover
            self._set_msg(f"erro ao salvar: {e}", error=True)
            return

        # invalida cache do skill_loader pra surtir efeito imediato no proximo run
        try:
            from auto_channel import skill_loader
            skill_loader.clear_cache()
        except Exception:
            pass

        self._saved[slug] = normalized
        self._buffers[slug] = normalized
        # reflete o "●" no label do dropdown
        self._channel_menu.configure(values=[self._label_for(s) for s in self._slugs])
        self._channel_menu.set(self._label_for(slug))
        self._set_msg(f"salvo: {path.name}")
        self._refresh_status()

    def _on_revert(self) -> None:
        if self._current is None:
            return
        slug = self._current
        self._buffers.pop(slug, None)
        self._load_slug(slug)
        self._set_msg("revertido para a versao em disco")

    def _on_import(self) -> None:
        if self._current is None:
            return
        try:
            path = filedialog.askopenfilename(
                title="Importar metodologia (.md/.txt)",
                filetypes=[("Markdown/Texto", "*.md *.txt *.markdown"), ("Todos", "*.*")],
            )
        except Exception as e:  # pragma: no cover
            self._set_msg(f"erro no dialogo: {e}", error=True)
            return
        if not path:
            return
        try:
            raw = Path(path).read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
        except Exception as e:
            self._set_msg(f"erro ao ler: {e}", error=True)
            return

        # se o arquivo importado NAO tem frontmatter, embrulha com um esqueleto valido
        if not _FRONTMATTER_RE.match(raw.lstrip("﻿")):
            slug = self._current
            nice = self._channel_names.get(slug, slug)
            header = (
                "---\n"
                f"name: skill-roteiro-{slug}\n"
                f"description: Metodologia editorial do canal {nice} (importada).\n"
                "---\n\n"
            )
            raw = header + raw.lstrip()

        self._editor.delete("1.0", "end")
        self._editor.insert("1.0", raw)
        self._on_text_changed()
        self._set_msg(f"importado de {Path(path).name} — revise e salve")

    def _on_open_external(self) -> None:
        if self._current is None:
            return
        path = _skill_path(self._current)
        # se ainda nao existe, salva o buffer atual primeiro (pra ter o que abrir)
        if not path.exists():
            self._on_save()
            if not path.exists():
                return
        try:
            if sys.platform.startswith("win"):
                os.startfile(str(path))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception as e:  # pragma: no cover
            self._set_msg(f"erro ao abrir: {e}", error=True)

    # ------------------------------------------------------------------
    def _set_msg(self, text: str, *, error: bool = False) -> None:
        try:
            self._msg.configure(
                text=text,
                text_color=T.ACCENT_RED if error else T.ACCENT_GREEN if text else T.TEXT_MUTED,
            )
        except Exception:
            pass


__all__ = ["SkillsView"]
