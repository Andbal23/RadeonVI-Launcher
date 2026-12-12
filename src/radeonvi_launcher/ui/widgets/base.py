# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Small shared helpers for the widget set."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QEasingCurve, QObject, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from radeonvi_launcher.ui import icons, theme


# ------------------------------------------------------------- motion
class _Motion(QObject):
    """Process-wide motion preference ("Reduce motion" in Settings)."""

    changed = Signal(bool)

    def __init__(self) -> None:
        super().__init__()
        self._reduce = False

    @property
    def reduce(self) -> bool:
        return self._reduce

    def set_reduce(self, value: bool) -> None:
        value = bool(value)
        if value != self._reduce:
            self._reduce = value
            self.changed.emit(value)

    def ms(self, key: str) -> int:
        """Duration from ``theme.MOTION[key]``; 0 when motion is reduced."""
        return 0 if self._reduce else int(theme.MOTION[key])


_motion: _Motion | None = None


def motion() -> _Motion:
    global _motion
    if _motion is None:
        _motion = _Motion()
    return _motion


def easing(name: str) -> QEasingCurve:
    return QEasingCurve(getattr(QEasingCurve.Type, name, QEasingCurve.Type.OutCubic))


# ------------------------------------------------------------ colours
def lerp_color(a: QColor, b: QColor, t: float) -> QColor:
    t = max(0.0, min(1.0, t))
    return QColor.fromRgbF(
        a.redF() + (b.redF() - a.redF()) * t,
        a.greenF() + (b.greenF() - a.greenF()) * t,
        a.blueF() + (b.blueF() - a.blueF()) * t,
        a.alphaF() + (b.alphaF() - a.alphaF()) * t,
    )


def status_color(status: str, alpha: float | None = None) -> QColor:
    return theme.qcolor(theme.status_token(status), alpha)


# -------------------------------------------------------------- fonts
DISPLAY_FAMILY = "Archivo Expanded"


def display_font(px: float, weight: int = 800, spacing_em: float = 0.0) -> QFont:
    """Expanded Archivo for the hero title, wordmark and PLAY label."""
    f = QFont()
    f.setFamilies([DISPLAY_FAMILY, theme.FONT_UI, *theme.FONT_UI_FALLBACKS])
    f.setPixelSize(max(1, int(round(px))))
    f.setWeight(QFont.Weight(weight))
    if spacing_em:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, px * spacing_em)
    return f


def role_font(role: str, *, weight: int | None = None, px: float | None = None) -> QFont:
    f = theme.font(role)
    st = theme.TYPE[role]
    if st.letter_spacing_em:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, (px or st.size_px) * st.letter_spacing_em)
    if weight is not None:
        f.setWeight(QFont.Weight(weight))
    if px is not None:
        f.setPixelSize(int(round(px)))
    return f


def elide(text: str, font: QFont, width: int) -> str:
    return QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, max(0, width))


# ------------------------------------------------------------ widgets
def set_prop(widget: QWidget, name: str, value: Any) -> None:
    """Set a QSS-driving dynamic property and repolish when it changed."""
    if widget.property(name) != value:
        widget.setProperty(name, value)
        theme.repolish(widget)


def label(
    text: str = "",
    role: str = "body",
    *,
    wrap: bool = False,
    selectable: bool = False,
    parent: QWidget | None = None,
) -> QLabel:
    lab = QLabel(text, parent)
    lab.setProperty("role", role)
    lab.setWordWrap(wrap)
    if selectable:
        lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    if role in ("eyebrow", "eyebrowAccent", "display", "wordmark"):
        # QSS cannot express letter-spacing / caps: apply the font directly
        lab.setFont(role_font(role))
    return lab


def button(
    text: str = "",
    variant: str = "secondary",
    *,
    icon: str | None = None,
    icon_color: str | None = None,
    parent: QWidget | None = None,
    tooltip: str = "",
) -> QPushButton:
    """Themed push button. ``variant``: primary/secondary/ghost/destructive/link."""
    b = QPushButton(text, parent)
    b.setProperty("variant", variant)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if icon:
        default = {
            "primary": "fg.onAccent",
            "destructive": "err",
            "link": "info",
        }.get(variant, "fg.secondary")
        b.setIcon(icons.icon(icon, icon_color or default, 16, active_color=icon_color or (
            "fg.primary" if variant in ("secondary", "ghost") else default)))
    if tooltip:
        b.setToolTip(tooltip)
    if variant != "link":
        b.setMinimumHeight(int(theme.SIZES["button.h"]))
    return b


def hbox(*items: Any, spacing: int = 8, margins: tuple[int, int, int, int] = (0, 0, 0, 0)) -> QHBoxLayout:
    lay = QHBoxLayout()
    lay.setSpacing(spacing)
    lay.setContentsMargins(*margins)
    _fill(lay, items)
    return lay


def vbox(*items: Any, spacing: int = 8, margins: tuple[int, int, int, int] = (0, 0, 0, 0)) -> QVBoxLayout:
    lay = QVBoxLayout()
    lay.setSpacing(spacing)
    lay.setContentsMargins(*margins)
    _fill(lay, items)
    return lay


def _fill(lay: QHBoxLayout | QVBoxLayout, items: tuple[Any, ...]) -> None:
    for it in items:
        if it is None:
            continue
        if it == "stretch":
            lay.addStretch(1)
        elif isinstance(it, int):
            lay.addSpacing(it)
        elif isinstance(it, QLayout):
            lay.addLayout(it)
        else:
            lay.addWidget(it)


def expanding(widget: QWidget, h: bool = True, v: bool = False) -> QWidget:
    widget.setSizePolicy(
        QSizePolicy.Policy.Expanding if h else QSizePolicy.Policy.Preferred,
        QSizePolicy.Policy.Expanding if v else QSizePolicy.Policy.Preferred,
    )
    return widget


def clear_layout(lay: QLayout) -> None:
    while lay.count():
        item = lay.takeAt(0)
        w = item.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


# ----------------------------------------------------------- no wheel
class NoWheelFilter(QObject):
    """Ignore wheel events on unfocused value widgets so page scrolling never
    changes a setting by accident (pattern from freaky-larp's NoWheel)."""

    def eventFilter(self, obj: QObject, event: Any) -> bool:  # noqa: N802
        from PySide6.QtCore import QEvent  # noqa: PLC0415

        if event.type() == QEvent.Type.Wheel and isinstance(obj, QWidget) and not obj.hasFocus():
            event.ignore()
            return True
        return False


_nowheel: NoWheelFilter | None = None


def no_wheel(widget: QWidget) -> QWidget:
    global _nowheel
    if _nowheel is None:
        _nowheel = NoWheelFilter()
    if isinstance(widget, (QComboBox, QSlider, QAbstractSpinBox)):
        widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    widget.installEventFilter(_nowheel)
    return widget


__all__ = [
    "DISPLAY_FAMILY",
    "NoWheelFilter",
    "button",
    "clear_layout",
    "display_font",
    "easing",
    "elide",
    "expanding",
    "hbox",
    "label",
    "lerp_color",
    "motion",
    "no_wheel",
    "role_font",
    "set_prop",
    "status_color",
    "vbox",
]
