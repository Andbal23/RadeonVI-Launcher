# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Slider: 4 px groove with the ember gradient fill and a 16 px handle with
a 2 px brand-red ring (painted, so it also looks right without QSS)."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QLinearGradient, QMouseEvent, QPainter
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSlider, QStyle, QStyleOptionSlider, QWidget

from radeonvi_launcher.ui import theme
from radeonvi_launcher.ui.widgets.base import label, no_wheel


class Slider(QSlider):
    def __init__(self, minimum: int = 0, maximum: int = 100, value: int = 0,
                 parent: QWidget | None = None, *, step: int = 1, wheel: bool = False) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setRange(minimum, maximum)
        self.setSingleStep(step)
        self.setPageStep(step * 5)
        self.setValue(value)
        self.setMinimumHeight(24)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hover = False
        if not wheel:
            no_wheel(self)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(200, 24)

    def enterEvent(self, e: object) -> None:  # noqa: N802
        self._hover = True
        self.update()

    def leaveEvent(self, e: object) -> None:  # noqa: N802
        self._hover = False
        self.update()

    def mousePressEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        # jump to the click position instead of paging
        if e.button() == Qt.MouseButton.LeftButton:
            opt = QStyleOptionSlider()
            self.initStyleOption(opt)
            span = max(1, self.width() - 16)
            v = QStyle.sliderValueFromPosition(self.minimum(), self.maximum(),
                                               int(e.position().x() - 8), span)
            self.setValue(v)
        super().mousePressEvent(e)

    def _fraction(self) -> float:
        rng = self.maximum() - self.minimum()
        return 0.0 if rng <= 0 else (self.value() - self.minimum()) / rng

    def paintEvent(self, _e: object) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        hs = theme.SIZES["slider.handle"]
        g = theme.SIZES["slider.groove"]
        cy = self.height() / 2
        left, right = hs / 2, self.width() - hs / 2
        groove = QRectF(left, cy - g / 2, right - left, g)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.qcolor("bg.controlHover"))
        p.drawRoundedRect(groove, g / 2, g / 2)
        x = left + (right - left) * self._fraction()
        enabled = self.isEnabled()
        if enabled:
            grad = QLinearGradient(QPointF(left, 0), QPointF(right, 0))
            a, b = theme.GRADIENTS["ember"]
            grad.setColorAt(0.0, theme.qcolor(a))
            grad.setColorAt(1.0, theme.qcolor(b))
            p.setBrush(grad)
        else:
            p.setBrush(theme.qcolor("fg.disabled"))
        p.drawRoundedRect(QRectF(left, cy - g / 2, x - left, g), g / 2, g / 2)
        ring = theme.SIZES["slider.ring"]
        if enabled and (self._hover or self.isSliderDown() or self.hasFocus()):
            p.setBrush(theme.qcolor("brand.red", 0.18))
            p.drawEllipse(QPointF(x, cy), hs / 2 + 5, hs / 2 + 5)
        p.setBrush(theme.qcolor("brand.red" if enabled else "borderStrong"))
        p.drawEllipse(QPointF(x, cy), hs / 2, hs / 2)
        p.setBrush(theme.qcolor("fg.primary" if enabled else "fg.disabled"))
        p.drawEllipse(QPointF(x, cy), hs / 2 - ring, hs / 2 - ring)


class SliderField(QWidget):
    """Slider plus a right-aligned mono value readout (``fmt(value)``)."""

    valueChanged = Signal(int)

    def __init__(self, minimum: int, maximum: int, value: int, parent: QWidget | None = None,
                 *, step: int = 1, fmt: Callable[[int], str] = str, width: int = 220) -> None:
        super().__init__(parent)
        self._fmt = fmt
        self.slider = Slider(minimum, maximum, value, self, step=step)
        self.slider.setFixedWidth(width)
        self.readout: QLabel = label(fmt(value), "mono", parent=self)
        self.readout.setMinimumWidth(64)
        self.readout.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        lay.addWidget(self.slider)
        lay.addWidget(self.readout)
        self.slider.valueChanged.connect(self._changed)

    def _changed(self, v: int) -> None:
        self.readout.setText(self._fmt(v))
        self.valueChanged.emit(v)

    def value(self) -> int:
        return self.slider.value()

    def set_value(self, v: int) -> None:
        self.slider.setValue(v)


__all__ = ["Slider", "SliderField"]
