"""Theme constants for the auto_channel desktop UI.

Warm cinematic dark palette — combines with history/storytelling niches
(Fatos Mecanicos, Ecos da Senzala, etc).

Import-safe: this module does NOT import customtkinter at the top so that
unit tests / dry imports work even if the user hasn't installed the GUI
dependency yet. ``apply_theme()`` is the only function that touches CTk.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Color palette (warm dark / cinematic)
# ---------------------------------------------------------------------------

# Backgrounds
BG_PRIMARY = "#1a1612"      # main window / content
BG_SECONDARY = "#252019"    # sidebar / cards
BG_TERTIARY = "#2f2820"     # hover / elevated
BG_INPUT = "#1f1a14"        # entries / textboxes

# Accents
ACCENT_AMBER = "#C8814A"    # primary action / active state
ACCENT_AMBER_HOVER = "#D9925B"
ACCENT_GREEN = "#5FB39A"    # success / done jobs
ACCENT_RED = "#D87B5F"      # error / failed jobs
ACCENT_YELLOW = "#E0B255"   # warning / pending

# Text
TEXT_PRIMARY = "#F5E6D3"    # main copy (warm white)
TEXT_MUTED = "#8B7E6E"      # secondary copy / hints
TEXT_DIM = "#5C5247"        # placeholder / disabled

# Borders / separators
BORDER = "#3A3128"

# ---------------------------------------------------------------------------
# Typography
# ---------------------------------------------------------------------------

FONT_FAMILY = "Segoe UI"
FONT_FAMILY_MONO = "Cascadia Mono"  # falls back to Consolas on older Win

FONT_TITLE = (FONT_FAMILY, 22, "bold")
FONT_SUBTITLE = (FONT_FAMILY, 16, "bold")
FONT_BODY = (FONT_FAMILY, 13)
FONT_BODY_BOLD = (FONT_FAMILY, 13, "bold")
FONT_SMALL = (FONT_FAMILY, 11)
FONT_SMALL_BOLD = (FONT_FAMILY, 11, "bold")
FONT_MONO = (FONT_FAMILY_MONO, 12)
FONT_MONO_SMALL = (FONT_FAMILY_MONO, 10)

# Sidebar logo
FONT_LOGO = (FONT_FAMILY, 18, "bold")

# ---------------------------------------------------------------------------
# Spacing (px)
# ---------------------------------------------------------------------------

PAD_XS = 4
PAD_SM = 8
PAD_MD = 12
PAD_LG = 16
PAD_XL = 24

# Sidebar geometry
SIDEBAR_WIDTH = 200
SIDEBAR_BTN_HEIGHT = 38

# Window — mantidos pequenos pra caber em laptops 1366x768 / 1536x864 sem cortar.
# A janela e RESIZABLE, entao o usuario pode esticar pro tamanho que quiser.
WINDOW_MIN_W = 1100
WINDOW_MIN_H = 680

# Corner radius
RADIUS_SM = 4
RADIUS_MD = 6
RADIUS_LG = 10


def apply_theme() -> None:
    """Set CustomTkinter global appearance (dark mode + custom color theme).

    Safe to call multiple times. Imports CTk lazily so that ``from auto_channel.ui
    import theme`` does not require the GUI package to be installed.
    """
    try:
        import customtkinter as ctk
    except ImportError:  # pragma: no cover
        return
    ctk.set_appearance_mode("dark")
    # CTk only ships 3 stock themes — "dark-blue" is the most neutral and we
    # override colors per-widget via fg_color/text_color anyway.
    ctk.set_default_color_theme("dark-blue")


__all__ = [
    # palette
    "BG_PRIMARY", "BG_SECONDARY", "BG_TERTIARY", "BG_INPUT",
    "ACCENT_AMBER", "ACCENT_AMBER_HOVER", "ACCENT_GREEN", "ACCENT_RED", "ACCENT_YELLOW",
    "TEXT_PRIMARY", "TEXT_MUTED", "TEXT_DIM", "BORDER",
    # fonts
    "FONT_FAMILY", "FONT_FAMILY_MONO",
    "FONT_TITLE", "FONT_SUBTITLE", "FONT_BODY", "FONT_BODY_BOLD",
    "FONT_SMALL", "FONT_SMALL_BOLD", "FONT_MONO", "FONT_MONO_SMALL", "FONT_LOGO",
    # spacing
    "PAD_XS", "PAD_SM", "PAD_MD", "PAD_LG", "PAD_XL",
    "SIDEBAR_WIDTH", "SIDEBAR_BTN_HEIGHT",
    "WINDOW_MIN_W", "WINDOW_MIN_H",
    "RADIUS_SM", "RADIUS_MD", "RADIUS_LG",
    # functions
    "apply_theme",
]
