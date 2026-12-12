# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Segmented control on a ``bg.rail`` track; the active segment is
``accent.soft`` with a 2 px brand-red underline (spec 3.3)."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import (
    Property,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import QFontMetrics, QKeyEvent, QMouseEvent, QPainter, QPainterPath
from PySide6.QtWidgets import QSizePolicy, QWidget

from radeonvi_launcher.ui import icons, theme
from radeonvi_launcher.ui.widgets.base import easing, motion, role_font


class Segmented(QWidget):
    """Items are ``(id, label)`` or ``(id, label, icon)``.

    Signals: ``currentChanged(int)``, ``currentIdChanged(str)``.
    """

    currentChanged = Signal(int)
    currentIdChanged = Signal(str)

    PAD_X = 14
    HEIGHT = 34

    def __init__(self, items: Sequence[tuple[str, ...]] = (), parent: QWidget | None = None,
                 *, expand: bool = False) -> None:
        super().__init__(parent)
        self._items: list[tuple[str, str, str]] = []
        self._current = -1
        self._hover = -1
        self._pos = 0.0  # animated index of the highlight
        self._expand = expand
        self._font = role_font("button")
        self._anim = QPropertyAnimation(self, b"highlight", self)
        self._anim.setEasingCurve(easing("OutCubic"))
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding if expand else QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Fixed,
        )
        self.set_items(items)

    # ---------------------------------------------------------- property
    def _get_highlight(self) -> float:
        return self._pos

    def _set_highlight(self, v: float) -> None:
        self._pos = v
        self.update()

    highlight = Property(float, _get_highlight, _set_highlight)

    # --------------------------------------------------------------- api
    def set_items(self, items: Sequence[tuple[str, ...]]) -> None:
        self._items = []
        for it in items:
            ident, text = it[0], it[1]
            ic = it[2] if len(it) > 2 else ""
            self._items.append((ident, text, ic))
        if self._items and not 0 <= self._current < len(self._items):
            self._current = 0
            self._pos = 0.0
        self.updateGeometry()
        self.update()

    def set_labels(self, labels: Sequence[str]) -> None:
        """Retranslate: replace labels in order, keeping ids/icons."""
        self._items = [(i, labels[n] if n < len(labels) else t, ic)
                       for n, (i, t, ic) in enumerate(self._items)]
        self.updateGeometry()
        self.update()

    def count(self) -> int:
        return len(self._items)

    def current_index(self) -> int:
        return self._current

    def current_id(self) -> str:
        return self._items[self._current][0] if 0 <= self._current < len(self._items) else ""

    def set_current_index(self, index: int, *, animate: bool = True) -> None:
        if not 0 <= index < len(self._items) or index == self._current:
            return
        self._current = index
        dur = motion().ms("morph.ms") if animate else 0
        if dur and self.isVisible():
            self._anim.stop()
            self._anim.setDuration(int(dur * 0.8))
            self._anim.setStartValue(self._pos)
            self._anim.setEndValue(float(index))
            self._anim.start()
        else:
            self._pos = float(index)
            self.update()
        self.currentChanged.emit(index)
        self.currentIdChanged.emit(self._items[index][0])

    def set_current_id(self, ident: str, *, animate: bool = True) -> None:
        for n, (i, _t, _ic) in enumerate(self._items):
            if i == ident:
                self.set_current_index(n, animate=animate)
                return

    # ------------------------------------------------------------ layout
    def _widths(self) -> list[float]:
        fm = QFontMetrics(self._font)
        nat = [fm.horizontalAdvance(t) + 2 * self.PAD_X + (22 if ic else 0) for _i, t, ic in self._items]
        if self._expand and nat:
            avail = self.width() - 6
            if avail > sum(nat):
                return [avail / len(nat)] * len(nat)
        return [float(w) for w in nat]

    def _rects(self) -> list[QRectF]:
        out, x = [], 3.0
        for w in self._widths():
            out.append(QRectF(x, 3, w, self.height() - 6))
            x += w
        return out

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(int(sum(self._widths()) + 6), self.HEIGHT)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint() if not self._expand else QSize(60, self.HEIGHT)

    def _index_at(self, x: float) -> int:
        for n, r in enumerate(self._rects()):
            if r.left() <= x < r.right():
                return n
        return -1

    # ------------------------------------------------------------ events
    def mouseMoveEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        idx = self._index_at(e.position().x())
        if idx != self._hover:
            self._hover = idx
            self.update()

    def leaveEvent(self, _e: object) -> None:  # noqa: N802
        self._hover = -1
        self.update()

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            idx = self._index_at(e.position().x())
            if idx >= 0:
                self.set_current_index(idx)

    def keyPressEvent(self, e: QKeyEvent) -> None:  # noqa: N802
        if e.key() in (Qt.Key.Key_Left, Qt.Key.Key_Up):
            self.set_current_index(max(0, self._current - 1))
        elif e.key() in (Qt.Key.Key_Right, Qt.Key.Key_Down):
            self.set_current_index(min(len(self._items) - 1, self._current + 1))
        else:
            super().keyPressEvent(e)

    # ------------------------------------------------------------- paint
    def paintEvent(self, _e: object) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        track = QPainterPath()
        rad = theme.RADII["control"] + 1
        track.addRoundedRect(r, rad, rad)
        p.fillPath(track, theme.qcolor("bg.rail"))
        p.setPen(theme.qcolor("border"))
        p.drawPath(track)
        rects = self._rects()
        if not rects:
            return
        # animated highlight between neighbouring rects
        lo = max(0, min(len(rects) - 1, int(self._pos)))
        hi = min(len(rects) - 1, lo + 1)
        t = self._pos - lo
        a, b = rects[lo], rects[hi]
        hl = QRectF(a.left() + (b.left() - a.left()) * t, a.top(),
                    a.width() + (b.width() - a.width()) * t, a.height())
        if self._hover >= 0 and self._hover != self._current:
            hp = QPainterPath()
            hp.addRoundedRect(rects[self._hover], rad - 2, rad - 2)
            p.fillPath(hp, theme.qcolor("bg.control"))
        hpth = QPainterPath()
        hpth.addRoundedRect(hl, rad - 2, rad - 2)
        p.fillPath(hpth, theme.qcolor("accent.soft"))
        ul = int(theme.SIZES["segmented.underline"])
        p.fillRect(QRectF(hl.left() + 8, hl.bottom() - ul, hl.width() - 16, ul), theme.qcolor("brand.red"))
        if self.hasFocus():
            p.setPen(theme.qcolor("brand.red", 0.6))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), rad, rad)
        p.setFont(self._font)
        for n, ((_i, text, ic), rect) in enumerate(zip(self._items, rects)):
            active = n == self._current
            tok = "fg.primary" if active or n == self._hover else "fg.secondary"
            if not self.isEnabled():
                tok = "fg.disabled"
            tr = QRectF(rect)
            if ic:
                fm = QFontMetrics(self._font)
                total = 16 + 6 + fm.horizontalAdvance(text)
                x0 = rect.center().x() - total / 2
                p.drawPixmap(int(x0), int(rect.center().y() - 8),
                             icons.pixmap(ic, "brand.red" if active else tok, 16))
                tr = QRectF(x0 + 22, rect.top(), rect.width(), rect.height())
                p.setPen(theme.qcolor(tok))
                p.drawText(tr, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text)
            else:
                p.setPen(theme.qcolor(tok))
                p.drawText(tr, int(Qt.AlignmentFlag.AlignCenter), text)


__all__ = ["Segmented"]
