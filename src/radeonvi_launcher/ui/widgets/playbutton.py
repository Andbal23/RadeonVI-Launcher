# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""The PLAY <-> STOP morphing button (spec 4.1 / 3.3).

The morph idea (a 4-vertex polygon interpolated from the play triangle to
the stop square, label cross-fade, 260 ms OutCubic) follows the PlayStop
button in freaky-larp's launcher (https://gitlab.com/freaky-larp-group/
freaky-larp @1d40a7e, GPL-3.0); colours, glow, states and spinner are new.
The glow is painted in ``paintEvent`` (no QGraphicsEffect).
"""

from __future__ import annotations

import time

from PySide6.QtCore import (
    Property,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QAbstractButton, QSizePolicy, QWidget

from radeonvi_launcher.i18n import tr
from radeonvi_launcher.ui import theme
from radeonvi_launcher.ui.widgets.base import display_font, easing, lerp_color, motion
from radeonvi_launcher.ui.widgets.models import PlayVisual

GLOW = 12  # px reserved around the button for the painted glow


class PlayButton(QAbstractButton):
    """Emits ``activated(PlayVisual)`` on click with the state it showed."""

    activated = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._visual = PlayVisual.PLAY
        self._prev_label = ""
        self._t = 0.0  # 0 = play look, 1 = stop look
        self._fade = 1.0  # label cross-fade progress
        self._hover = False
        self._pressed = False
        self._blocked = False
        self._t0 = time.monotonic()
        w, h = int(theme.SIZES["play.w"]), int(theme.SIZES["play.h"])
        self.setFixedSize(QSize(w + 2 * GLOW, h + 2 * GLOW))
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("PLAY")
        self._morph = QPropertyAnimation(self, b"morph", self)
        self._morph.setEasingCurve(easing(str(theme.MOTION["morph.easing"])))
        self._fader = QPropertyAnimation(self, b"fade", self)
        self._fader.setEasingCurve(easing("OutCubic"))
        self._spin = QTimer(self)
        self._spin.setInterval(33)
        self._spin.timeout.connect(self.update)
        self.clicked.connect(lambda: self.activated.emit(self._visual))

    # -------------------------------------------------------- properties
    def _get_morph(self) -> float:
        return self._t

    def _set_morph(self, v: float) -> None:
        self._t = v
        self.update()

    morph = Property(float, _get_morph, _set_morph)

    def _get_fade(self) -> float:
        return self._fade

    def _set_fade(self, v: float) -> None:
        self._fade = v
        self.update()

    fade = Property(float, _get_fade, _set_fade)

    # --------------------------------------------------------------- api
    def visual(self) -> PlayVisual:
        return self._visual

    def label_text(self, visual: PlayVisual | None = None) -> str:
        v = visual or self._visual
        return tr(f"play.button.{v.value}")

    def set_visual(self, visual: PlayVisual, *, enabled: bool = True, tooltip: str = "") -> None:
        """Switch state; animates the morph and label cross-fade."""
        busy = visual in (PlayVisual.STARTING, PlayVisual.STOPPING)
        self._blocked = not enabled and not busy
        self.setEnabled(enabled)
        self.setToolTip(tooltip)
        if visual is self._visual:
            self.update()
            return
        self._prev_label = self.label_text()
        self._visual = visual
        self.setAccessibleName(self.label_text())
        target = 1.0 if visual in (PlayVisual.STOP, PlayVisual.STOPPING) else 0.0
        dur = motion().ms("morph.ms")
        for anim, start, end in ((self._morph, self._t, target), (self._fader, 0.0, 1.0)):
            anim.stop()
            if dur and self.isVisible():
                anim.setDuration(dur)
                anim.setStartValue(start)
                anim.setEndValue(end)
                anim.start()
        if not dur or not self.isVisible():
            self._t, self._fade = target, 1.0
        if busy and not self._spin.isActive():
            self._t0 = time.monotonic()
            self._spin.start()
        elif not busy:
            self._spin.stop()
        self.update()

    def is_blocked(self) -> bool:
        return self._blocked

    def retranslate(self) -> None:
        self._prev_label = ""
        self.setAccessibleName(self.label_text())
        self.update()

    def hideEvent(self, e: object) -> None:  # noqa: N802
        self._spin.stop()

    def showEvent(self, e: object) -> None:  # noqa: N802
        if self._visual in (PlayVisual.STARTING, PlayVisual.STOPPING):
            self._spin.start()

    # ------------------------------------------------------------ events
    def enterEvent(self, e: object) -> None:  # noqa: N802
        self._hover = True
        self.update()

    def leaveEvent(self, e: object) -> None:  # noqa: N802
        self._hover = False
        self.update()

    def mousePressEvent(self, e: object) -> None:  # noqa: N802
        if self._blocked:
            return
        self._pressed = True
        self.update()
        super().mousePressEvent(e)  # type: ignore[arg-type]

    def mouseReleaseEvent(self, e: object) -> None:  # noqa: N802
        self._pressed = False
        self.update()
        if self._blocked:
            return
        super().mouseReleaseEvent(e)  # type: ignore[arg-type]

    def hitButton(self, pos: object) -> bool:  # noqa: N802
        return self._button_rect().contains(QPointF(pos))  # type: ignore[arg-type]

    # ------------------------------------------------------------- paint
    def _button_rect(self) -> QRectF:
        return QRectF(self.rect()).adjusted(GLOW, GLOW, -GLOW, -GLOW)

    def paintEvent(self, _e: object) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self._button_rect()
        rad = theme.RADII["button"] + 2
        t = self._t
        busy = self._visual in (PlayVisual.STARTING, PlayVisual.STOPPING)
        blocked = self._blocked and not busy
        hover = self._hover and not blocked and not busy
        # ---- glow (play look only), painted as soft concentric outlines
        glow_a = (1.0 - t) * (0.0 if blocked else (1.0 if hover else 0.7))
        if glow_a > 0.01:
            p.setBrush(Qt.BrushStyle.NoBrush)
            for i in range(GLOW, 0, -1):
                a = glow_a * 0.38 * (1.0 - i / GLOW) ** 2.2 * 0.55
                p.setPen(QPen(theme.qcolor("brand.red", a), 2.0))
                p.drawRoundedRect(r.adjusted(-i, -i + 3, i, i + 3), rad + i, rad + i)
        # ---- fill
        path = QPainterPath()
        path.addRoundedRect(r, rad, rad)
        if blocked:
            p.fillPath(path, theme.qcolor("bg.control"))
            p.setPen(QPen(theme.qcolor("borderStrong"), 1))
            p.drawPath(path)
        else:
            play_top = theme.qcolor("accent.hover" if hover else "accent.fill")
            play_bot = theme.qcolor("accent.fill" if hover else "accent.pressed")
            if self._pressed:
                play_top = play_bot = theme.qcolor("accent.pressed")
            stop_top = theme.qcolor("bg.controlHover" if hover else "bg.control")
            stop_bot = theme.qcolor("bg.control" if hover else "bg.rail")
            g = QLinearGradient(r.topLeft(), r.bottomLeft())
            g.setColorAt(0.0, lerp_color(play_top, stop_top, t))
            g.setColorAt(1.0, lerp_color(play_bot, stop_bot, t))
            p.fillPath(path, g)
            # inner top highlight
            p.setPen(QPen(theme.qcolor("fg.onAccent", 0.18 * (1 - t)), 1))
            p.drawLine(QPointF(r.left() + rad, r.top() + 1), QPointF(r.right() - rad, r.top() + 1))
            if t > 0.01:
                p.setPen(QPen(theme.qcolor("brand.red", t), float(theme.SIZES["stop.border"])))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(r.adjusted(0.75, 0.75, -0.75, -0.75), rad, rad)
        if self.hasFocus() and not blocked:
            p.setPen(QPen(theme.qcolor("fg.primary", 0.85), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(-3, -3, 3, 3), rad + 3, rad + 3)

        fg = theme.qcolor("fg.disabled" if blocked else "fg.onAccent")
        # ---- label metrics (icon + text centred as a group)
        font = display_font(theme.TYPE["play"].size_px, 800, theme.TYPE["play"].letter_spacing_em)
        p.setFont(font)
        fm = p.fontMetrics()
        text = self.label_text()
        icon_w, gap = 18.0, 12.0
        tw = fm.horizontalAdvance(text) - font.letterSpacing()
        total = icon_w + gap + tw
        x0 = r.center().x() - total / 2
        cy = r.center().y()
        # ---- icon: spinner, or play triangle morphing into a stop square
        p.setPen(Qt.PenStyle.NoPen)
        if busy:
            ring = QRectF(x0 + 1, cy - 8, 16, 16)
            p.setPen(QPen(theme.qcolor("fg.onAccent", 0.25), 2.2))
            p.drawEllipse(ring)
            pen = QPen(fg, 2.2)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            ang = 90 - ((time.monotonic() - self._t0) * 400 % 360)
            p.drawArc(ring, int(ang * 16), -110 * 16)
        else:
            cx, s = x0 + icon_w / 2, 8.0
            play = [QPointF(cx - s * 0.70, cy - s), QPointF(cx + s * 0.95, cy),
                    QPointF(cx + s * 0.95, cy), QPointF(cx - s * 0.70, cy + s)]
            q = s * 0.78
            stop = [QPointF(cx - q, cy - q), QPointF(cx + q, cy - q),
                    QPointF(cx + q, cy + q), QPointF(cx - q, cy + q)]
            poly = QPolygonF([QPointF(a.x() + (b.x() - a.x()) * t, a.y() + (b.y() - a.y()) * t)
                              for a, b in zip(play, stop)])
            p.setBrush(theme.qcolor("brand.red") if t > 0.5 and not blocked else fg)
            p.setPen(QPen(p.brush().color(), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                          Qt.PenJoinStyle.RoundJoin))
            p.drawPolygon(poly)
        # ---- label cross-fade with an 8 px rise
        tx = x0 + icon_w + gap
        rise = float(theme.MOTION["page.risePx"])
        f = self._fade
        if self._prev_label and f < 0.999:
            c = theme.qcolor("fg.disabled" if blocked else "fg.onAccent", 1 - f)
            p.setPen(c)
            p.drawText(QRectF(tx, r.top() - f * rise, r.right() - tx, r.height()),
                       int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), self._prev_label)
        c = theme.qcolor("fg.disabled" if blocked else "fg.onAccent", f)
        p.setPen(c)
        p.drawText(QRectF(tx, r.top() + (1 - f) * rise, r.right() - tx, r.height()),
                   int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text)


__all__ = ["GLOW", "PlayButton"]
