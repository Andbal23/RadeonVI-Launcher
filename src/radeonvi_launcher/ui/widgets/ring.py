# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Progress ring ("10/13 ready") and the spinning emblem ring (updater)."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QConicalGradient, QPainter, QPen
from PySide6.QtWidgets import QWidget

from radeonvi_launcher.ui import icons, theme
from radeonvi_launcher.ui.widgets.base import display_font, role_font
from radeonvi_launcher.ui.widgets.progress import _Animated


class ProgressRing(QWidget):
    """Ring with ``value/total`` in the centre and a caption below it.

    The arc uses the status colour: ok when complete, warn otherwise, or the
    ember gradient while ``busy``.
    """

    def __init__(self, size: int = 72, parent: QWidget | None = None, *, thickness: float = 6.0) -> None:
        super().__init__(parent)
        self._value = 0
        self._total = 0
        self._caption = ""
        self._status: str | None = None
        self._thickness = thickness
        self.setFixedSize(size, size)

    def set_value(self, value: int, total: int, caption: str = "", status: str | None = None) -> None:
        self._value, self._total, self._caption, self._status = value, total, caption, status
        self.update()

    def value(self) -> tuple[int, int]:
        return self._value, self._total

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.size()

    def paintEvent(self, _e: object) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        t = self._thickness
        r = QRectF(self.rect()).adjusted(t / 2 + 1, t / 2 + 1, -t / 2 - 1, -t / 2 - 1)
        p.setPen(QPen(theme.qcolor("bg.controlHover"), t))
        p.drawEllipse(r)
        frac = (self._value / self._total) if self._total else 0.0
        status = self._status or ("ok" if self._total and self._value >= self._total else "warn")
        pen = QPen(theme.qcolor(theme.status_token(status)), t)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        if frac > 0:
            p.drawArc(r, 90 * 16, int(-360 * 16 * frac))
        p.setPen(theme.qcolor("fg.primary"))
        p.setFont(display_font(self.height() * 0.24, 800))
        text = f"{self._value}/{self._total}" if self._total else "–"
        main = QRectF(self.rect()).adjusted(0, -6 if self._caption else 0, 0, -6 if self._caption else 0)
        p.drawText(main, int(Qt.AlignmentFlag.AlignCenter), text)
        if self._caption:
            f = role_font("caption")
            f.setPixelSize(max(9, int(self.height() * 0.13)))
            p.setFont(f)
            p.setPen(theme.qcolor("fg.muted"))
            p.drawText(QRectF(0, self.height() / 2 + 6, self.width(), 16),
                       int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop), self._caption)


class EmblemRing(_Animated):
    """App logo inside a spinning ember arc (updater dialog, splash)."""

    def __init__(self, size: int = 84, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._spinning = True
        self._state = "busy"  # busy | ok | err
        self._logo = None
        self.setFixedSize(size, size)

    def set_spinning(self, spinning: bool, state: str = "busy") -> None:
        self._spinning = spinning
        self._state = state
        self._sync_timer()
        self.update()

    def _wants_animation(self) -> bool:
        return self._spinning

    def paintEvent(self, _e: object) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        s = self.width()
        c = QPointF(s / 2, s / 2)
        # soft glow
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.qcolor("accent.glow", 0.10))
        p.drawEllipse(c, s / 2 - 2, s / 2 - 2)
        t = 3.0
        r = QRectF(t, t, s - 2 * t, s - 2 * t)
        p.setPen(QPen(theme.qcolor("bg.controlHover"), t))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(r)
        if self._state == "busy":
            angle = -self._phase(1100) * 360 if self._spinning else 0
            grad = QConicalGradient(c, angle)
            a, b = theme.GRADIENTS["ember"]
            grad.setColorAt(0.0, theme.qcolor(b))
            grad.setColorAt(0.35, theme.qcolor(a, 0.9))
            grad.setColorAt(0.36, theme.qcolor(a, 0.0))
            grad.setColorAt(1.0, theme.qcolor(a, 0.0))
            pen = QPen(grad, t)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawEllipse(r)
        else:
            p.setPen(QPen(theme.qcolor(theme.status_token(self._state)), t))
            p.drawEllipse(r)
        logo = int(s * 0.56)
        if self._logo is None:
            self._logo = icons.svg_pixmap(icons.asset_path("logo.svg"), logo, logo)
        p.drawPixmap(int((s - logo) / 2), int((s - logo) / 2), self._logo)


__all__ = ["EmblemRing", "ProgressRing"]
