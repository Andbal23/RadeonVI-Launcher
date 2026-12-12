# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Lucide icon loader with recolouring (icons: ISC, see assets/lucide/LICENSE.txt).

The SVG text helpers (:func:`icon_names`, :func:`svg_markup`) are pure Python
so they can be tested without Qt. :func:`icon` / :func:`pixmap` render with
QtSvg and are cached per (name, colour, size, stroke, dpr).

Colours are theme *tokens* (``"fg.secondary"``) or CSS colours produced by
:mod:`radeonvi_launcher.ui.theme`; never literals in calling code.
"""

from __future__ import annotations

import functools
import re
from pathlib import Path
from typing import Any

from radeonvi_launcher.paths import resource_dir
from radeonvi_launcher.ui import theme

#: Icon used when a requested name is not bundled.
FALLBACK_ICON = "circle-help"

_STROKE_RE = re.compile(r'stroke-width="[0-9.]+"')
_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)


def lucide_dir() -> Path:
    return resource_dir("assets") / "lucide"


def asset_path(name: str) -> Path:
    """Path of a top-level asset (``logo.svg``, ``fallback-backdrop.svg``...)."""
    return resource_dir("assets") / name


@functools.lru_cache(maxsize=1)
def icon_names() -> frozenset[str]:
    """Names of every bundled Lucide icon."""
    try:
        return frozenset(p.stem for p in lucide_dir().glob("*.svg"))
    except OSError:
        return frozenset()


def has_icon(name: str) -> bool:
    return name in icon_names()


def resolve_color(color: str) -> str:
    """Theme token -> CSS colour; CSS colours pass through (validated)."""
    if color in theme.TOKENS:
        return theme.color(color)
    theme.parse_color(color)  # raises ValueError for junk
    return color


def _rgb_and_opacity(css: str) -> tuple[str, float]:
    r, g, b, a = theme.parse_color(css)
    return f"#{r:02X}{g:02X}{b:02X}", a


@functools.lru_cache(maxsize=512)
def svg_markup(name: str, color: str = "fg.primary", stroke_width: float | None = None) -> str:
    """SVG text of icon ``name`` with ``currentColor`` replaced by ``color``.

    Unknown names fall back to :data:`FALLBACK_ICON`. ``stroke_width``
    overrides Lucide's default of 2 (on a 24 px grid).
    """
    if not has_icon(name):
        name = FALLBACK_ICON
    text = (lucide_dir() / f"{name}.svg").read_text(encoding="utf-8")
    text = _COMMENT_RE.sub("", text).strip()
    rgb, alpha = _rgb_and_opacity(resolve_color(color))
    text = text.replace("currentColor", rgb)
    if alpha < 1.0:
        text = text.replace("<svg", f'<svg opacity="{alpha:.3f}"', 1)
    if stroke_width is not None:
        text = _STROKE_RE.sub(f'stroke-width="{stroke_width:g}"', text, count=1)
    return text


# ------------------------------------------------------------------ Qt
def _render(svg: str, size: int, dpr: float) -> Any:
    from PySide6.QtCore import QByteArray, Qt  # noqa: PLC0415
    from PySide6.QtGui import QPainter, QPixmap  # noqa: PLC0415
    from PySide6.QtSvg import QSvgRenderer  # noqa: PLC0415

    px = max(1, int(round(size * dpr)))
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(p)
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


@functools.lru_cache(maxsize=1024)
def _cached_pixmap(name: str, color: str, size: int, stroke: float | None, dpr: float) -> Any:
    return _render(svg_markup(name, color, stroke), size, dpr)


def _dpr() -> float:
    from PySide6.QtGui import QGuiApplication  # noqa: PLC0415

    app = QGuiApplication.instance()
    if app is None:
        return 1.0
    return max(1.0, float(app.devicePixelRatio()))  # type: ignore[attr-defined]


def pixmap(
    name: str,
    color: str = "fg.primary",
    size: int = 16,
    *,
    stroke_width: float | None = None,
    dpr: float | None = None,
) -> Any:
    """``QPixmap`` of a recoloured Lucide icon (HiDPI aware)."""
    return _cached_pixmap(name, color, int(size), stroke_width, dpr or _dpr())


def icon(
    name: str,
    color: str = "fg.secondary",
    size: int = 16,
    *,
    active_color: str | None = None,
    disabled_color: str = "fg.disabled",
    stroke_width: float | None = None,
) -> Any:
    """``QIcon`` with Normal / Active (hover) / Disabled / Selected modes."""
    from PySide6.QtGui import QIcon  # noqa: PLC0415

    ic = QIcon()
    normal = pixmap(name, color, size, stroke_width=stroke_width)
    ic.addPixmap(normal, QIcon.Mode.Normal)
    act = pixmap(name, active_color or color, size, stroke_width=stroke_width)
    ic.addPixmap(act, QIcon.Mode.Active)
    ic.addPixmap(act, QIcon.Mode.Selected)
    ic.addPixmap(pixmap(name, disabled_color, size, stroke_width=stroke_width), QIcon.Mode.Disabled)
    return ic


def svg_pixmap(path: Path | str, width: int, height: int | None = None, dpr: float | None = None) -> Any:
    """Render any SVG file (logo, backdrop) to a pixmap of the given logical size."""
    text = Path(path).read_text(encoding="utf-8")
    return _render_rect(text, width, height or width, dpr or _dpr())


def _render_rect(svg: str, w: int, h: int, dpr: float) -> Any:
    from PySide6.QtCore import QByteArray, QRectF, Qt  # noqa: PLC0415
    from PySide6.QtGui import QPainter, QPixmap  # noqa: PLC0415
    from PySide6.QtSvg import QSvgRenderer  # noqa: PLC0415

    pm = QPixmap(max(1, int(w * dpr)), max(1, int(h * dpr)))
    pm.fill(Qt.GlobalColor.transparent)
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    renderer.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatioByExpanding)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    renderer.render(p, QRectF(0, 0, pm.width(), pm.height()))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


@functools.lru_cache(maxsize=8)
def app_icon() -> Any:
    """Window/app ``QIcon`` built from ``assets/logo.svg`` at common sizes."""
    from PySide6.QtGui import QIcon  # noqa: PLC0415

    ic = QIcon()
    for s in (16, 24, 32, 48, 64, 128, 256):
        ic.addPixmap(svg_pixmap(asset_path("logo.svg"), s, s, dpr=1.0))
    return ic


def clear_cache() -> None:
    icon_names.cache_clear()
    svg_markup.cache_clear()
    _cached_pixmap.cache_clear()
    app_icon.cache_clear()


__all__ = [
    "FALLBACK_ICON",
    "app_icon",
    "asset_path",
    "clear_cache",
    "has_icon",
    "icon",
    "icon_names",
    "lucide_dir",
    "pixmap",
    "resolve_color",
    "svg_markup",
    "svg_pixmap",
]
