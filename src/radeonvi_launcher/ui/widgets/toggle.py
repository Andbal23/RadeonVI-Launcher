# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Animated switch: 36x20 track, 14 px thumb, 120 ms ease-out."""

from __future__ import annotations

from PySide6.QtCore import Property, QPropertyAnimation, QRectF, QSize, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QAbstractButton, QSizePolicy, QWidget

from radeonvi_launcher.ui import theme
from radeonvi_launcher.ui.widgets.base import easing, lerp_color, motion


class Toggle(QAbstractButton):
    """Checkable switch; use ``toggled(bool)`` like a QCheckBox."""

    def __init__(self, checked: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self._t = 1.0 if checked else 0.0
        self._hover = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._anim = QPropertyAnimation(self, b"position", self)
        self._anim.setEasingCurve(easing(str(theme.MOTION["color.easing"])))
        self.toggled.connect(self._animate)

    def _get_pos(self) -> float:
        return self._t

    def _set_pos(self, v: float) -> None:
        self._t = v
        self.update()

    position = Property(float, _get_pos, _set_pos)

    def _animate(self, checked: bool) -> None:
        end = 1.0 if checked else 0.0
        dur = motion().ms("color.ms")
        if not dur or not self.isVisible():
            self._set_pos(end)
            return
        self._anim.stop()
        self._anim.setDuration(dur)
        self._anim.setStartValue(self._t)
        self._anim.setEndValue(end)
        self._anim.start()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(int(theme.SIZES["toggle.w"]) + 4, int(theme.SIZES["toggle.h"]) + 4)

    def enterEvent(self, e: object) -> None:  # noqa: N802
        self._hover = True
        self.update()

    def leaveEvent(self, e: object) -> None:  # noqa: N802
        self._hover = False
        self.update()

    def paintEvent(self, _e: object) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = theme.SIZES["toggle.w"], theme.SIZES["toggle.h"]
        track = QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)
        t = self._t
        enabled = self.isEnabled()
        off_bg = theme.qcolor("bg.controlHover" if self._hover else "bg.control")
        on_bg = theme.qcolor("accent.hover" if self._hover else "accent.fill")
        bg = lerp_color(off_bg, on_bg, t) if enabled else theme.qcolor("bg.control")
        p.setPen(lerp_color(theme.qcolor("borderStrong"), on_bg, t) if enabled else theme.qcolor("border"))
        p.setBrush(bg)
        p.drawRoundedRect(track.adjusted(0.5, 0.5, -0.5, -0.5), h / 2, h / 2)
        if self.hasFocus():
            p.setPen(theme.qcolor("brand.red", 0.7))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(track.adjusted(-2, -2, 2, 2), h / 2 + 2, h / 2 + 2)
        d = theme.SIZES["toggle.thumb"]
        m = (h - d) / 2
        x = track.left() + m + (w - d - 2 * m) * t
        thumb = QRectF(x, track.top() + m, d, d)
        p.setPen(Qt.PenStyle.NoPen)
        thumb_c = lerp_color(theme.qcolor("fg.secondary"), theme.qcolor("fg.onAccent"), t)
        p.setBrush(thumb_c if enabled else theme.qcolor("fg.disabled"))
        p.drawEllipse(thumb)


__all__ = ["Toggle"]
