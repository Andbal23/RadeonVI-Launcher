# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
""""RadeonVI Ember" design tokens and the global Qt stylesheet (spec section 3).

This is the ONLY module that may contain colour literals. Widgets and pages
read :data:`TOKENS` via :func:`color` / :func:`qcolor` / :func:`with_alpha`,
fonts via :func:`font`, sizes via :data:`SIZES`/:data:`SPACING`/:data:`RADII`
and timings via :data:`MOTION`.

The module imports PySide6 lazily (only :func:`qcolor`, :func:`font`,
:func:`apply`), so tests and tools can read tokens without Qt.

Stylesheet conventions (set with ``widget.setProperty(name, value)``; call
:func:`repolish` after changing a property at runtime):

======================  ==================================================
Selector                Values
======================  ==================================================
``QLabel[role=...]``    display, wordmark, title, section, eyebrow,
                        eyebrowAccent, body, desc, caption, mono, link
``QLabel[pill=...]``    ok, warn, err, info, muted, accent (status pills)
``QLabel[chip=...]``    info, warn, muted, accent (row chips/key tags)
``QPushButton[variant]`` primary, secondary (default), ghost, destructive,
                        link, nav (rail item; ``active=true`` when selected)
``QFrame[role=...]``    card, dock, rail, statusbar, console, divider,
                        banner (+ ``level`` ok/warn/err/info), dialog,
                        commandPreview, unsavedBar, toast
``QWidget#...``         ``AppRoot`` (central widget), ``Page`` (page body)
======================  ==================================================
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

# ================================================================ colours
_TOKENS: dict[str, str] = {
    # backgrounds
    "bg.rail": "#08080C",
    "bg.canvas": "#0E0E14",
    "bg.surface": "#15151D",
    "bg.surfaceAlpha": "rgba(21, 21, 29, 0.90)",  # surface over the backdrop
    "bg.control": "#1C1C26",
    "bg.controlHover": "#252532",
    "bg.console": "#07070A",
    # lines
    "border": "#262633",
    "borderStrong": "#383848",
    "divider": "rgba(255, 255, 255, 0.06)",
    # text
    "fg.primary": "#F3F3F7",
    "fg.secondary": "#B0B0C0",
    "fg.muted": "#82829A",
    "fg.disabled": "#4A4A5A",
    "fg.onAccent": "#FFFFFF",
    # brand / accent
    "brand.red": "#ED1C24",
    "accent.fill": "#D7141E",
    "accent.hover": "#EA2630",
    "accent.pressed": "#B10F18",
    "accent.soft": "rgba(237, 28, 36, 0.14)",
    "accent.glow": "rgba(237, 28, 36, 0.38)",
    "ember": "#FF6A3D",
    # status
    "info": "#22D3EE",
    "ok": "#2FD27A",
    "warn": "#F5B938",
    "err": "#FF5468",
    # log view line colours
    "log.launcher": "#7DD3FC",
    "log.warn": "#FDE68A",
    "log.err": "#FDA4AF",
    "log.perf": "#86EFAC",
    "log.default": "#C8CCD6",
    # painted effects
    "shadow.dialog": "rgba(0, 0, 0, 0.55)",
    "scrim": "#08080C",
    # fallback backdrop (low-poly ridge) and app icon
    "backdrop.base": "#101018",
    "backdrop.ridge": "#161622",
    "icon.bg": "#0C0A12",
    "icon.fg": "#F4F4F6",
}

#: Read-only token table: name -> CSS colour string (``#RRGGBB`` or ``rgba()``).
TOKENS: Mapping[str, str] = MappingProxyType(_TOKENS)

#: Two-stop gradients (start token, end token).
GRADIENTS: Mapping[str, tuple[str, str]] = MappingProxyType(
    {
        "ember": ("brand.red", "ember"),  # progress bars, slider fill, icon "I"
    }
)

#: Status name -> colour token. Pills use the colour at :data:`PILL_ALPHA`.
STATUS_TOKENS: Mapping[str, str] = MappingProxyType(
    {
        "ready": "ok",
        "ok": "ok",
        "needs_action": "warn",
        "warn": "warn",
        "recommended": "warn",
        "checking": "info",
        "busy": "info",
        "info": "info",
        "optional": "fg.muted",
        "unsupported": "fg.muted",
        "muted": "fg.muted",
        "error": "err",
        "err": "err",
        "accent": "brand.red",
    }
)
PILL_ALPHA = 0.14

#: Log line kind -> token (Console & Logs, build logs).
LOG_TOKENS: Mapping[str, str] = MappingProxyType(
    {
        "launcher": "log.launcher",
        "warn": "log.warn",
        "err": "log.err",
        "perf": "log.perf",
        "default": "log.default",
    }
)

_HEX_RE = re.compile(r"^#([0-9a-fA-F]{6})([0-9a-fA-F]{2})?$")
_RGBA_RE = re.compile(
    r"^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*(?:,\s*([0-9.]+)\s*)?\)$"
)


def parse_color(value: str) -> tuple[int, int, int, float]:
    """Parse ``#RRGGBB``, ``#RRGGBBAA`` or ``rgba(r, g, b, a)`` into (r, g, b, a)."""
    value = value.strip()
    m = _HEX_RE.match(value)
    if m:
        rgb = m.group(1)
        alpha = int(m.group(2), 16) / 255 if m.group(2) else 1.0
        return int(rgb[0:2], 16), int(rgb[2:4], 16), int(rgb[4:6], 16), alpha
    m = _RGBA_RE.match(value)
    if m:
        r, g, b = (int(m.group(i)) for i in (1, 2, 3))
        a = float(m.group(4)) if m.group(4) is not None else 1.0
        if max(r, g, b) > 255 or not 0.0 <= a <= 1.0:
            raise ValueError(f"colour out of range: {value}")
        return r, g, b, a
    raise ValueError(f"unsupported colour: {value!r}")


def color(token: str) -> str:
    """CSS colour string for ``token`` (raises KeyError for unknown tokens)."""
    return _TOKENS[token]


def rgba_tuple(token: str) -> tuple[int, int, int, float]:
    return parse_color(_TOKENS[token])


def with_alpha(token: str, alpha: float) -> str:
    """``rgba()`` string of ``token``'s RGB with ``alpha`` (0..1)."""
    r, g, b, _ = rgba_tuple(token)
    return f"rgba({r}, {g}, {b}, {max(0.0, min(1.0, alpha)):.3f})"


def status_token(status: str) -> str:
    return STATUS_TOKENS.get(status, "fg.muted")


def pill_colors(status: str) -> tuple[str, str]:
    """(background, foreground) CSS colours for a status pill."""
    tok = status_token(status)
    return with_alpha(tok, PILL_ALPHA), color(tok)


def relative_luminance(token_or_hex: str) -> float:
    """WCAG relative luminance (alpha ignored)."""
    value = _TOKENS.get(token_or_hex, token_or_hex)
    r, g, b, _ = parse_color(value)

    def chan(c: int) -> float:
        s = c / 255
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    return 0.2126 * chan(r) + 0.7152 * chan(g) + 0.0722 * chan(b)


def contrast_ratio(fg: str, bg: str) -> float:
    """WCAG contrast ratio between two tokens or hex colours."""
    a, b = relative_luminance(fg), relative_luminance(bg)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


# ============================================================= typography
FONT_UI = "Archivo"
FONT_MONO = "JetBrains Mono"
FONT_UI_FALLBACKS: tuple[str, ...] = ("Inter", "Noto Sans", "DejaVu Sans", "sans-serif")
FONT_MONO_FALLBACKS: tuple[str, ...] = ("DejaVu Sans Mono", "Noto Sans Mono", "monospace")


@dataclass(frozen=True)
class TextStyle:
    size_px: float
    weight: int = 400
    letter_spacing_em: float = 0.0
    uppercase: bool = False
    mono: bool = False
    italic: bool = False
    line_height: float = 1.3
    color: str = "fg.primary"


TYPE: Mapping[str, TextStyle] = MappingProxyType(
    {
        "display": TextStyle(40, 800, -0.02, line_height=1.1),
        "wordmark": TextStyle(15, 800, 0.18, uppercase=True),
        "title": TextStyle(24, 700, line_height=1.2),
        "section": TextStyle(15, 650),
        "eyebrow": TextStyle(11, 700, 0.12, uppercase=True, color="fg.muted"),
        "eyebrowAccent": TextStyle(11, 700, 0.12, uppercase=True, color="brand.red"),
        "body": TextStyle(13.5, 400, line_height=1.45),
        "desc": TextStyle(12.5, 400, color="fg.secondary"),
        "caption": TextStyle(11.5, 400, color="fg.muted"),
        "play": TextStyle(17, 800, 0.16, uppercase=True, color="fg.onAccent"),
        "mono": TextStyle(12, 400, mono=True, color="log.default"),
        "status": TextStyle(11.5, 400, mono=True, color="fg.secondary"),
        "button": TextStyle(13, 600),
        "pill": TextStyle(11.5, 700, 0.02),
        "chip": TextStyle(11, 600),
    }
)


# ======================================================= spacing & shape
#: 4 px grid steps.
SPACING: tuple[int, ...] = (4, 8, 12, 16, 20, 24, 32, 40, 56)

RADII: Mapping[str, int] = MappingProxyType(
    {"chip": 4, "control": 6, "button": 6, "card": 10, "dock": 10, "dialog": 14, "pill": 999}
)

SIZES: Mapping[str, float] = MappingProxyType(
    {
        # window / shell
        "window.w": 1280,
        "window.h": 800,
        "window.minW": 960,
        "window.minH": 620,
        "rail.w": 224,
        "dock.h": 84,
        "statusbar.h": 28,
        "dock.progress.h": 3,
        "nav.item.h": 36,
        "nav.bar.w": 3,
        "nav.bar.inset": 8,
        "banner.maxVisible": 1,
        # page / card / row
        "page.padX": 32,
        "page.padTop": 28,
        "card.padY": 16,
        "card.padX": 20,
        "row.minH": 56,
        "row.padY": 12,
        "row.padX": 16,
        "rightColumn.w": 360,
        # controls
        "button.h": 34,
        "play.w": 208,
        "play.h": 54,
        "stop.border": 1.5,
        "toggle.w": 36,
        "toggle.h": 20,
        "toggle.thumb": 14,
        "slider.groove": 4,
        "slider.handle": 16,
        "slider.ring": 2,
        "segmented.underline": 2,
        "focus.ring": 2,
        "border": 1,
        "icon.sm": 16,
        "icon.md": 20,
        # updater dialog
        "updater.card.w": 340,
        "updater.bar.h": 6,
        # dialog shadow: 0 24px 64px shadow.dialog
        "dialog.shadow.y": 24,
        "dialog.shadow.blur": 64,
        # Play page scrims
        "scrim.top.h": 120,
        "scrim.top.from": 0.85,
        "scrim.bottom.frac": 0.45,
        "scrim.bottom.to": 0.95,
        "scrim.left.frac": 0.55,
        "scrim.left.alpha": 0.70,
    }
)

MOTION: Mapping[str, Any] = MappingProxyType(
    {
        "color.ms": 120,
        "color.easing": "OutQuad",
        "page.ms": 160,
        "page.risePx": 8,
        "morph.ms": 260,
        "morph.easing": "OutCubic",
        "splash.ms": 600,
        "sweep.ms": 1300,
        "backdrop.maxFps": 30,
        "toast.ms": 4000,
        "poll.visible.ms": 2000,  # external game detection
        "poll.hidden.ms": 10000,
    }
)


def space(step: int) -> int:
    """``space(0)`` = 4 px ... ``space(8)`` = 56 px."""
    return SPACING[step]


# ===================================================================== QSS
def _px(value: float) -> str:
    return f"{int(round(value))}px"


def _font_decl(role: str) -> str:
    st = TYPE[role]
    fam = FONT_MONO if st.mono else FONT_UI
    fallbacks = FONT_MONO_FALLBACKS if st.mono else FONT_UI_FALLBACKS
    families = ", ".join(f'"{f}"' if " " in f or f[0].isupper() else f for f in (fam, *fallbacks))
    weight = min(900, max(100, int(round(st.weight / 100.0)) * 100))
    style = "italic" if st.italic else "normal"
    return (
        f"font-family: {families}; font-size: {_px(st.size_px)}; "
        f"font-weight: {weight}; font-style: {style}; color: {color(st.color)};"
    )


def stylesheet() -> str:
    """Global application stylesheet built from the tokens."""
    c = color
    r = RADII
    s = SIZES
    grad = (
        "qlineargradient(x1:0, y1:0, x2:1, y2:0, "
        f"stop:0 {c(GRADIENTS['ember'][0])}, stop:1 {c(GRADIENTS['ember'][1])})"
    )
    ui_families = ", ".join(f'"{f}"' for f in (FONT_UI, *FONT_UI_FALLBACKS[:-1])) + ", sans-serif"
    mono_families = ", ".join(f'"{f}"' for f in (FONT_MONO, *FONT_MONO_FALLBACKS[:-1])) + ", monospace"

    parts: list[str] = []
    add = parts.append

    # ---- base
    add(
        f"""
QWidget {{
    font-family: {ui_families};
    font-size: {_px(TYPE['body'].size_px)};
    color: {c('fg.primary')};
    selection-background-color: {c('accent.soft')};
    selection-color: {c('fg.primary')};
}}
QMainWindow, QDialog, QWidget#AppRoot {{
    background-color: {c('bg.canvas')};
}}
QWidget#Page {{
    background: transparent;
}}
QWidget:disabled {{
    color: {c('fg.disabled')};
}}
QToolTip {{
    background-color: {c('bg.control')};
    color: {c('fg.primary')};
    border: 1px solid {c('borderStrong')};
    border-radius: {r['control']}px;
    padding: 6px 8px;
}}
"""
    )

    # ---- labels by role
    for role in (
        "display",
        "wordmark",
        "title",
        "section",
        "eyebrow",
        "eyebrowAccent",
        "body",
        "desc",
        "caption",
        "mono",
    ):
        add(f'QLabel[role="{role}"] {{ {_font_decl(role)} }}')
    add(f'QLabel[role="mono"] {{ font-family: {mono_families}; }}')
    add(
        f'QLabel[role="link"] {{ color: {c("info")}; }}\n'
        f'QLabel[role="link"]:hover {{ text-decoration: underline; }}'
    )

    # ---- pills and chips
    for status in ("ok", "warn", "err", "info", "muted", "accent"):
        bg, fg = pill_colors(status)
        add(
            f'QLabel[pill="{status}"] {{ background-color: {bg}; color: {fg}; '
            f"border-radius: 10px; padding: 2px 10px; font-size: {_px(TYPE['pill'].size_px)}; "
            f"font-weight: 700; }}"
        )
        add(
            f'QLabel[chip="{status}"] {{ background-color: {bg}; color: {fg}; '
            f"border-radius: {r['chip']}px; padding: 1px 6px; "
            f"font-size: {_px(TYPE['chip'].size_px)}; font-weight: 600; }}"
        )
    add(
        f'QLabel[chip="key"] {{ background-color: {c("bg.control")}; color: {c("fg.muted")}; '
        f"border: 1px solid {c('border')}; border-radius: {r['chip']}px; padding: 1px 6px; "
        f"font-family: {mono_families}; font-size: 11px; }}"
    )

    # ---- frames
    add(
        f"""
QFrame[role="card"] {{
    background-color: {c('bg.surfaceAlpha')};
    border: 1px solid {c('border')};
    border-radius: {r['card']}px;
}}
QFrame[role="dock"] {{
    background-color: {c('bg.surfaceAlpha')};
    border-top: 1px solid {c('border')};
}}
QFrame[role="rail"] {{
    background-color: {c('bg.rail')};
    border-right: 1px solid {c('border')};
}}
QFrame[role="statusbar"] {{
    background-color: {c('bg.rail')};
    border-top: 1px solid {c('border')};
}}
QFrame[role="statusbar"] QLabel {{
    font-family: {mono_families};
    font-size: {_px(TYPE['status'].size_px)};
    color: {c('fg.secondary')};
}}
QFrame[role="console"] {{
    background-color: {c('bg.console')};
    border: 1px solid {c('border')};
    border-radius: {r['card']}px;
}}
QFrame[role="divider"] {{
    background-color: {c('divider')};
    border: none;
    min-height: 1px;
    max-height: 1px;
}}
QFrame[role="dialog"] {{
    background-color: {c('bg.surface')};
    border: 1px solid {c('borderStrong')};
    border-radius: {r['dialog']}px;
}}
QFrame[role="commandPreview"] {{
    background-color: {c('bg.console')};
    border: 1px solid {c('border')};
    border-radius: {r['control']}px;
}}
QFrame[role="commandPreview"] QLabel {{
    font-family: {mono_families};
    font-size: {_px(TYPE['mono'].size_px)};
    color: {c('log.default')};
}}
QFrame[role="unsavedBar"], QFrame[role="toast"] {{
    background-color: {c('bg.control')};
    border: 1px solid {c('borderStrong')};
    border-radius: {r['card']}px;
}}
"""
    )
    for level in ("ok", "warn", "err", "info"):
        add(
            f'QFrame[role="banner"][level="{level}"] {{ background-color: {with_alpha(level, 0.10)}; '
            f"border: 1px solid {with_alpha(level, 0.45)}; border-radius: {r['card']}px; }}"
        )

    # ---- buttons
    btn_h = int(s["button.h"])
    add(
        f"""
QPushButton, QToolButton {{
    min-height: {btn_h - 2}px;
    padding: 0 14px;
    border-radius: {r['button']}px;
    border: 1px solid {c('borderStrong')};
    background-color: {c('bg.control')};
    color: {c('fg.primary')};
    font-weight: 600;
}}
QPushButton:hover, QToolButton:hover {{
    background-color: {c('bg.controlHover')};
}}
QPushButton:pressed, QToolButton:pressed {{
    background-color: {c('bg.rail')};
}}
QPushButton:focus, QToolButton:focus {{
    border: {int(s['focus.ring'])}px solid {c('brand.red')};
}}
QPushButton:disabled, QToolButton:disabled {{
    color: {c('fg.disabled')};
    border-color: {c('border')};
    background-color: {c('bg.control')};
}}
QPushButton[variant="primary"] {{
    background-color: {c('accent.fill')};
    border: 1px solid {c('accent.fill')};
    color: {c('fg.onAccent')};
}}
QPushButton[variant="primary"]:hover {{
    background-color: {c('accent.hover')};
    border-color: {c('accent.hover')};
}}
QPushButton[variant="primary"]:pressed {{
    background-color: {c('accent.pressed')};
    border-color: {c('accent.pressed')};
}}
QPushButton[variant="primary"]:focus {{
    border: {int(s['focus.ring'])}px solid {c('fg.primary')};
}}
QPushButton[variant="primary"]:disabled {{
    background-color: {c('bg.control')};
    border-color: {c('border')};
    color: {c('fg.disabled')};
}}
QPushButton[variant="ghost"] {{
    background-color: transparent;
    border: 1px solid {c('borderStrong')};
}}
QPushButton[variant="ghost"]:hover {{
    background-color: {c('bg.controlHover')};
}}
QPushButton[variant="destructive"] {{
    background-color: transparent;
    border: 1px solid {c('err')};
    color: {c('err')};
}}
QPushButton[variant="destructive"]:hover {{
    background-color: {with_alpha('err', 0.14)};
}}
QPushButton[variant="link"] {{
    background: transparent;
    border: none;
    padding: 0;
    min-height: 0;
    color: {c('info')};
}}
QPushButton[variant="link"]:hover {{
    text-decoration: underline;
}}
QPushButton[variant="nav"] {{
    background: transparent;
    border: none;
    border-radius: {r['control']}px;
    text-align: left;
    padding: 0 12px 0 20px;
    min-height: {int(s['nav.item.h'])}px;
    color: {c('fg.secondary')};
    font-weight: 600;
}}
QPushButton[variant="nav"]:hover {{
    background-color: {c('bg.control')};
    color: {c('fg.primary')};
}}
QPushButton[variant="nav"][active="true"] {{
    background-color: {c('bg.surface')};
    color: {c('fg.primary')};
}}
"""
    )

    # ---- inputs
    add(
        f"""
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background-color: {c('bg.control')};
    border: 1px solid {c('borderStrong')};
    border-radius: {r['control']}px;
    padding: 6px 10px;
    color: {c('fg.primary')};
}}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    min-height: {btn_h - 14}px;
}}
QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QComboBox:hover {{
    background-color: {c('bg.controlHover')};
}}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus,
QDoubleSpinBox:focus, QComboBox:focus {{
    border: 1px solid {c('brand.red')};
}}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {{
    color: {c('fg.disabled')};
    border-color: {c('border')};
}}
QLineEdit[invalid="true"], QPlainTextEdit[invalid="true"] {{
    border: 1px solid {c('err')};
}}
QComboBox::drop-down {{
    border: none;
    width: 24px;
}}
QComboBox QAbstractItemView {{
    background-color: {c('bg.control')};
    border: 1px solid {c('borderStrong')};
    selection-background-color: {c('accent.soft')};
    selection-color: {c('fg.primary')};
    outline: none;
    padding: 4px;
}}
QPlainTextEdit[role="console"], QTextEdit[role="console"] {{
    background-color: {c('bg.console')};
    color: {c('log.default')};
    font-family: {mono_families};
    font-size: {_px(TYPE['mono'].size_px)};
    border: 1px solid {c('border')};
    border-radius: {r['card']}px;
}}
QCheckBox, QRadioButton {{
    spacing: 8px;
}}
QCheckBox::indicator, QRadioButton::indicator {{
    width: 16px;
    height: 16px;
    border: 1px solid {c('borderStrong')};
    background-color: {c('bg.control')};
}}
QCheckBox::indicator {{
    border-radius: 4px;
}}
QRadioButton::indicator {{
    border-radius: 8px;
}}
QCheckBox::indicator:checked, QRadioButton::indicator:checked {{
    background-color: {c('accent.fill')};
    border-color: {c('accent.fill')};
}}
"""
    )

    # ---- lists, menus, tabs
    add(
        f"""
QListView, QTreeView, QTableView {{
    background-color: {c('bg.surface')};
    border: 1px solid {c('border')};
    border-radius: {r['card']}px;
    outline: none;
}}
QListView::item, QTreeView::item {{
    padding: 6px 8px;
}}
QListView::item:hover, QTreeView::item:hover {{
    background-color: {c('bg.controlHover')};
}}
QListView::item:selected, QTreeView::item:selected, QTableView::item:selected {{
    background-color: {c('accent.soft')};
    color: {c('fg.primary')};
}}
QHeaderView::section {{
    background-color: {c('bg.rail')};
    color: {c('fg.muted')};
    border: none;
    border-bottom: 1px solid {c('border')};
    padding: 6px 8px;
}}
QMenu {{
    background-color: {c('bg.control')};
    border: 1px solid {c('borderStrong')};
    border-radius: {r['control']}px;
    padding: 4px;
}}
QMenu::item {{
    padding: 6px 16px;
    border-radius: 4px;
}}
QMenu::item:selected {{
    background-color: {c('accent.soft')};
}}
QMenu::separator {{
    height: 1px;
    background: {c('divider')};
    margin: 4px 8px;
}}
QTabBar {{
    background-color: {c('bg.rail')};
}}
QTabBar::tab {{
    background: transparent;
    color: {c('fg.secondary')};
    padding: 8px 14px;
    border-bottom: {int(s['segmented.underline'])}px solid transparent;
}}
QTabBar::tab:selected {{
    background-color: {c('accent.soft')};
    color: {c('fg.primary')};
    border-bottom: {int(s['segmented.underline'])}px solid {c('brand.red')};
}}
QTabBar::tab:hover:!selected {{
    color: {c('fg.primary')};
}}
"""
    )

    # ---- progress, slider, scrollbars
    add(
        f"""
QProgressBar {{
    background-color: {c('bg.control')};
    border: none;
    border-radius: 3px;
    max-height: {int(s['updater.bar.h'])}px;
    text-align: center;
    color: transparent;
}}
QProgressBar::chunk {{
    background: {grad};
    border-radius: 3px;
}}
QSlider::groove:horizontal {{
    height: {int(s['slider.groove'])}px;
    background: {c('bg.control')};
    border-radius: 2px;
}}
QSlider::sub-page:horizontal {{
    background: {grad};
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    width: {int(s['slider.handle']) - 2 * int(s['slider.ring'])}px;
    height: {int(s['slider.handle']) - 2 * int(s['slider.ring'])}px;
    margin: -{(int(s['slider.handle']) - int(s['slider.groove'])) // 2}px 0;
    background: {c('fg.primary')};
    border: {int(s['slider.ring'])}px solid {c('brand.red')};
    border-radius: {int(s['slider.handle']) // 2}px;
}}
QSlider::handle:horizontal:disabled {{
    background: {c('fg.disabled')};
    border-color: {c('borderStrong')};
}}
QScrollArea, QScrollArea > QWidget > QWidget {{
    background: transparent;
    border: none;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 2px;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 10px;
    margin: 2px;
}}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
    background: {c('borderStrong')};
    border-radius: 3px;
    min-height: 24px;
    min-width: 24px;
}}
QScrollBar::handle:hover {{
    background: {c('fg.disabled')};
}}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{
    background: none;
    border: none;
    width: 0;
    height: 0;
}}
"""
    )
    return "\n".join(p.strip("\n") for p in parts) + "\n"


# ======================================================== Qt helpers (lazy)
def qcolor(token: str, alpha: float | None = None) -> Any:
    """``QColor`` for ``token`` (optionally overriding alpha). Imports Qt lazily."""
    from PySide6.QtGui import QColor  # noqa: PLC0415

    r, g, b, a = rgba_tuple(token)
    qc = QColor(r, g, b)
    qc.setAlphaF(a if alpha is None else max(0.0, min(1.0, alpha)))
    return qc


def font(role: str) -> Any:
    """``QFont`` for a :data:`TYPE` role (pixel size, weight, letter spacing)."""
    from PySide6.QtGui import QFont  # noqa: PLC0415

    st = TYPE[role]
    families = [FONT_MONO, *FONT_MONO_FALLBACKS] if st.mono else [FONT_UI, *FONT_UI_FALLBACKS]
    f = QFont()
    f.setFamilies(families)
    f.setPixelSize(max(1, int(round(st.size_px))))
    f.setWeight(QFont.Weight(min(1000, max(1, st.weight))))
    f.setItalic(st.italic)
    if st.letter_spacing_em:
        f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 100.0 + st.letter_spacing_em * 100.0)
    if st.uppercase:
        f.setCapitalization(QFont.Capitalization.AllUppercase)
    if st.mono:
        f.setStyleHint(QFont.StyleHint.Monospace)
    return f


def repolish(widget: Any) -> None:
    """Re-apply the stylesheet after a dynamic property change."""
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def apply(app: Any) -> None:
    """Install the stylesheet and a matching palette on a ``QApplication``."""
    from PySide6.QtGui import QPalette  # noqa: PLC0415

    pal = app.palette()
    roles = {
        QPalette.ColorRole.Window: "bg.canvas",
        QPalette.ColorRole.WindowText: "fg.primary",
        QPalette.ColorRole.Base: "bg.control",
        QPalette.ColorRole.AlternateBase: "bg.surface",
        QPalette.ColorRole.Text: "fg.primary",
        QPalette.ColorRole.Button: "bg.control",
        QPalette.ColorRole.ButtonText: "fg.primary",
        QPalette.ColorRole.Highlight: "accent.fill",
        QPalette.ColorRole.HighlightedText: "fg.onAccent",
        QPalette.ColorRole.ToolTipBase: "bg.control",
        QPalette.ColorRole.ToolTipText: "fg.primary",
        QPalette.ColorRole.Link: "info",
        QPalette.ColorRole.PlaceholderText: "fg.muted",
    }
    for role, tok in roles.items():
        pal.setColor(role, qcolor(tok))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, qcolor("fg.disabled"))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, qcolor("fg.disabled"))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, qcolor("fg.disabled"))
    app.setPalette(pal)
    app.setStyleSheet(stylesheet())


__all__ = [
    "FONT_MONO",
    "FONT_MONO_FALLBACKS",
    "FONT_UI",
    "FONT_UI_FALLBACKS",
    "GRADIENTS",
    "LOG_TOKENS",
    "MOTION",
    "PILL_ALPHA",
    "RADII",
    "SIZES",
    "SPACING",
    "STATUS_TOKENS",
    "TOKENS",
    "TYPE",
    "TextStyle",
    "apply",
    "color",
    "contrast_ratio",
    "font",
    "parse_color",
    "pill_colors",
    "qcolor",
    "relative_luminance",
    "repolish",
    "rgba_tuple",
    "space",
    "status_token",
    "stylesheet",
    "with_alpha",
]
