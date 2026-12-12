# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Progress widgets: the dock's 3 px top line, a 6 px bar and a spinner.

Indeterminate animations sweep in 1.3 s and stop their timers when hidden
or idle, so the launcher stays at ~0 % CPU while the game runs.
"""

from __future__ import annotations

import time

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QWidget

from radeonvi_launcher.ui import theme
from radeonvi_launcher.ui.widgets.base import label, motion

_FRAME_MS = 33  # ~30 fps cap for every animation in the shell


def _ember_gradient(x0: float, x1: float, alpha: float = 1.0) -> QLinearGradient:
    g = QLinearGradient(QPointF(x0, 0), QPointF(x1, 0))
    a, b = theme.GRADIENTS["ember"]
    g.setColorAt(0.0, theme.qcolor(a, alpha))
    g.setColorAt(1.0, theme.qcolor(b, alpha))
    return g


class _Animated(QWidget):
    """Base: a ~30 fps timer that only runs while visible and active."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._timer = QTimer(self)
        self._timer.setInterval(_FRAME_MS)
        self._timer.timeout.connect(self.update)
        self._t0 = time.monotonic()

    def _wants_animation(self) -> bool:
        return False

    def _sync_timer(self) -> None:
        run = self._wants_animation() and self.isVisible() and not motion().reduce
        if run and not self._timer.isActive():
            self._t0 = time.monotonic()
            self._timer.start()
        elif not run and self._timer.isActive():
            self._timer.stop()

    def showEvent(self, e: object) -> None:  # noqa: N802
        self._sync_timer()

    def hideEvent(self, e: object) -> None:  # noqa: N802
        self._timer.stop()

    def _phase(self, period_ms: float) -> float:
        return ((time.monotonic() - self._t0) * 1000.0 % period_ms) / period_ms

    def is_animating(self) -> bool:
        return self._timer.isActive()


class ProgressLine(_Animated):
    """Thin line (dock top edge). ``fraction=None`` = indeterminate sweep;
    ``active=False`` hides the line entirely (keeps its height)."""

    def __init__(self, parent: QWidget | None = None, *, height: int | None = None) -> None:
        super().__init__(parent)
        self._fraction: float | None = None
        self._active = False
        self.setFixedHeight(int(height or theme.SIZES["dock.progress.h"]))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def set_progress(self, fraction: float | None, active: bool = True) -> None:
        self._fraction = None if fraction is None else max(0.0, min(1.0, float(fraction)))
        self._active = active
        self._sync_timer()
        self.update()

    def stop(self) -> None:
        self.set_progress(None, active=False)

    def is_active(self) -> bool:
        return self._active

    def _wants_animation(self) -> bool:
        return self._active and self._fraction is None

    def paintEvent(self, _e: object) -> None:  # noqa: N802
        if not self._active:
            return
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), theme.qcolor("brand.red", 0.12))
        if self._fraction is not None:
            p.fillRect(QRectF(0, 0, w * self._fraction, h), _ember_gradient(0, w))
            return
        if motion().reduce:
            p.fillRect(QRectF(0, 0, w, h), _ember_gradient(0, w, 0.6))
            return
        ph = self._phase(theme.MOTION["sweep.ms"])
        seg = w * 0.32
        x = -seg + (w + seg) * ph
        p.fillRect(QRectF(x, 0, seg, h), _ember_gradient(x, x + seg))


class ProgressBar(_Animated):
    """6 px rounded bar (updater, downloads) with an optional percent label."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._fraction: float | None = 0.0
        self.setFixedHeight(int(theme.SIZES["updater.bar.h"]))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_fraction(self, fraction: float | None) -> None:
        self._fraction = None if fraction is None else max(0.0, min(1.0, float(fraction)))
        self._sync_timer()
        self.update()

    def fraction(self) -> float | None:
        return self._fraction

    def _wants_animation(self) -> bool:
        return self._fraction is None

    def paintEvent(self, _e: object) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        rad = r.height() / 2
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.qcolor("bg.controlHover"))
        p.drawRoundedRect(r, rad, rad)
        if self._fraction is None:
            ph = self._phase(theme.MOTION["sweep.ms"])
            seg = r.width() * 0.3
            x = -seg + (r.width() + seg) * ph
            fill = QRectF(max(0.0, x), 0, min(seg, r.width() - x) if x >= 0 else seg + x, r.height())
        else:
            fill = QRectF(0, 0, r.width() * self._fraction, r.height())
        if fill.width() > 0:
            p.setBrush(_ember_gradient(0, r.width()))
            p.drawRoundedRect(fill, rad, rad)


class ProgressField(QWidget):
    """ProgressBar + mono percent readout on the right."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.bar = ProgressBar(self)
        self.percent = label("", "mono", parent=self)
        self.percent.setMinimumWidth(40)
        self.percent.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.bar, 1)
        lay.addWidget(self.percent)

    def set_fraction(self, fraction: float | None) -> None:
        self.bar.set_fraction(fraction)
        self.percent.setText("" if fraction is None else f"{int(round(fraction * 100))}%")


class Spinner(_Animated):
    """Small rotating arc (buttons, rows in ``checking`` state)."""

    def __init__(self, size: int = 16, parent: QWidget | None = None, *, color: str = "info",
                 width: float = 2.0) -> None:
        super().__init__(parent)
        self._size = size
        self._color = color
        self._width = width
        self._running = True
        self.setFixedSize(size, size)

    def set_running(self, running: bool) -> None:
        self._running = running
        self._sync_timer()
        self.update()

    def set_color(self, token: str) -> None:
        self._color = token
        self.update()

    def _wants_animation(self) -> bool:
        return self._running

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self._size, self._size)

    def paintEvent(self, _e: object) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self._width
        r = QRectF(self.rect()).adjusted(w, w, -w, -w)
        p.setPen(QPen(theme.qcolor(self._color, 0.22), w))
        p.drawEllipse(r)
        pen = QPen(theme.qcolor(self._color), w)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        start = 90 - self._phase(900) * 360 if self._running and not motion().reduce else 90
        p.drawArc(r, int(start * 16), int(-100 * 16))


__all__ = ["ProgressBar", "ProgressField", "ProgressLine", "Spinner"]
