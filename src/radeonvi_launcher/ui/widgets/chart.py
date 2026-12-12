# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Line chart for PortWatch Labs (FPS over time, frame times), QPainter only.

* any number of series (``x``, ``y`` sequences) with a theme colour token,
  optional gradient area fill;
* horizontal reference lines (target FPS, 1 % low) with labels;
* nice axis ticks (:func:`models.nice_ticks`), mono tick labels;
* hover crosshair with a value tooltip box.

Large inputs are decimated to ~2 points per pixel (min/max per bucket) so
a 20 000-frame MangoHud CSV still paints instantly.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QFontMetrics, QLinearGradient, QMouseEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from radeonvi_launcher.ui import theme
from radeonvi_launcher.ui.widgets.base import role_font
from radeonvi_launcher.ui.widgets.models import nice_ticks


@dataclass
class Series:
    name: str
    x: Sequence[float]
    y: Sequence[float]
    color: str = "brand.red"
    fill: bool = True
    width: float = 1.6


@dataclass
class RefLine:
    value: float
    label: str = ""
    color: str = "fg.muted"
    dashed: bool = True


def decimate(xs: Sequence[float], ys: Sequence[float], buckets: int) -> list[tuple[float, float]]:
    """Min/max decimation preserving spikes; returns (x, y) pairs."""
    n = min(len(xs), len(ys))
    pts = [(float(xs[i]), float(ys[i])) for i in range(n) if math.isfinite(ys[i]) and math.isfinite(xs[i])]
    if len(pts) <= buckets * 2 or buckets <= 0:
        return pts
    out: list[tuple[float, float]] = []
    size = len(pts) / buckets
    for b in range(buckets):
        chunk = pts[int(b * size): int((b + 1) * size)] or pts[-1:]
        lo = min(chunk, key=lambda p: p[1])
        hi = max(chunk, key=lambda p: p[1])
        out.extend(sorted((lo, hi), key=lambda p: p[0]) if lo is not hi else [lo])
    return out


class LineChart(QWidget):
    PAD_L, PAD_R, PAD_T, PAD_B = 46, 14, 16, 26

    def __init__(self, parent: QWidget | None = None, *, y_label: str = "", x_label: str = "",
                 y_min: float | None = 0.0) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setMinimumHeight(160)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._series: list[Series] = []
        self._refs: list[RefLine] = []
        self._y_label = y_label
        self._x_label = x_label
        self._y_min = y_min
        self._hover_x: float | None = None
        self._x_fmt = lambda v: f"{v:g}s"
        self._y_fmt = lambda v: f"{v:g}"
        self._cache: dict[tuple[int, int], list[tuple[float, float]]] = {}
        self._empty_text = ""

    # --------------------------------------------------------------- api
    def set_series(self, series: Sequence[Series]) -> None:
        self._series = list(series)
        self._cache.clear()
        self.update()

    def add_series(self, s: Series) -> None:
        self._series.append(s)
        self._cache.clear()
        self.update()

    def series(self) -> list[Series]:
        return list(self._series)

    def set_reference_lines(self, refs: Sequence[RefLine]) -> None:
        self._refs = list(refs)
        self.update()

    def set_formatters(self, x_fmt=None, y_fmt=None) -> None:  # type: ignore[no-untyped-def]
        if x_fmt:
            self._x_fmt = x_fmt
        if y_fmt:
            self._y_fmt = y_fmt
        self.update()

    def set_labels(self, y_label: str = "", x_label: str = "") -> None:
        self._y_label, self._x_label = y_label, x_label
        self.update()

    def set_empty_text(self, text: str) -> None:
        self._empty_text = text
        self.update()

    def clear(self) -> None:
        self.set_series([])
        self.set_reference_lines([])

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(520, 220)

    # ------------------------------------------------------------ ranges
    def _bounds(self) -> tuple[float, float, float, float] | None:
        xs: list[float] = []
        ys: list[float] = []
        for s in self._series:
            n = min(len(s.x), len(s.y))
            xs.extend(float(v) for v in s.x[:n] if math.isfinite(v))
            ys.extend(float(v) for v in s.y[:n] if math.isfinite(v))
        if not xs or not ys:
            return None
        ys.extend(r.value for r in self._refs)
        y0 = min(ys) if self._y_min is None else min(self._y_min, min(ys))
        y1 = max(ys)
        if y1 - y0 < 1e-9:
            y1 = y0 + 1
        return min(xs), max(xs), y0, y1

    def _plot_rect(self) -> QRectF:
        return QRectF(self.PAD_L, self.PAD_T, max(10, self.width() - self.PAD_L - self.PAD_R),
                      max(10, self.height() - self.PAD_T - self.PAD_B))

    # ------------------------------------------------------------ events
    def mouseMoveEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        r = self._plot_rect()
        x = e.position().x()
        self._hover_x = x if r.left() <= x <= r.right() else None
        self.update()

    def leaveEvent(self, _e: object) -> None:  # noqa: N802
        self._hover_x = None
        self.update()

    def resizeEvent(self, _e: object) -> None:  # noqa: N802
        self._cache.clear()

    # ------------------------------------------------------------- paint
    def paintEvent(self, _e: object) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self._plot_rect()
        mono = theme.font("mono")
        mono.setPixelSize(10)
        p.setFont(mono)
        fm = QFontMetrics(mono)
        b = self._bounds()
        if b is None:
            p.setPen(theme.qcolor("fg.muted"))
            p.setFont(role_font("caption"))
            p.drawText(QRectF(self.rect()), int(Qt.AlignmentFlag.AlignCenter), self._empty_text)
            return
        x0, x1, y0, y1 = b
        yt = nice_ticks(y0, y1, 5)
        ylo, yhi = yt[0], yt[-1]
        if x1 - x0 < 1e-9:
            x1 = x0 + 1
        xt = [t for t in nice_ticks(x0, x1, max(3, int(r.width() / 90))) if x0 - 1e-9 <= t <= x1 + 1e-9]

        def mx(v: float) -> float:
            return r.left() + (v - x0) / (x1 - x0) * r.width()

        def my(v: float) -> float:
            return r.bottom() - (v - ylo) / (yhi - ylo) * r.height()

        # grid + y ticks
        for t in yt:
            y = my(t)
            p.setPen(QPen(theme.qcolor("divider"), 1))
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            p.setPen(theme.qcolor("fg.muted"))
            p.drawText(QRectF(0, y - 8, r.left() - 8, 16),
                       int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter), self._y_fmt(t))
        for t in xt:
            x = mx(t)
            p.setPen(theme.qcolor("fg.muted"))
            p.drawText(QRectF(x - 40, r.bottom() + 6, 80, 14), int(Qt.AlignmentFlag.AlignHCenter), self._x_fmt(t))
        p.setPen(QPen(theme.qcolor("border"), 1))
        p.drawLine(QPointF(r.left(), r.bottom()), QPointF(r.right(), r.bottom()))
        if self._y_label:
            p.setPen(theme.qcolor("fg.muted"))
            p.drawText(QRectF(r.left() + 6, r.top() - 2, 200, 14), int(Qt.AlignmentFlag.AlignLeft), self._y_label)

        # series
        p.save()
        p.setClipRect(r.adjusted(-1, -2, 1, 1))
        buckets = max(10, int(r.width()))
        decimated: list[list[tuple[float, float]]] = []
        for i, s in enumerate(self._series):
            key = (i, buckets)
            pts = self._cache.get(key)
            if pts is None:
                pts = decimate(s.x, s.y, buckets)
                self._cache[key] = pts
            decimated.append(pts)
            if len(pts) < 2:
                continue
            path = QPainterPath(QPointF(mx(pts[0][0]), my(pts[0][1])))
            for x, y in pts[1:]:
                path.lineTo(mx(x), my(y))
            if s.fill:
                area = QPainterPath(path)
                area.lineTo(mx(pts[-1][0]), r.bottom())
                area.lineTo(mx(pts[0][0]), r.bottom())
                area.closeSubpath()
                g = QLinearGradient(QPointF(0, r.top()), QPointF(0, r.bottom()))
                g.setColorAt(0, theme.qcolor(s.color, 0.28))
                g.setColorAt(1, theme.qcolor(s.color, 0.0))
                p.fillPath(area, g)
            pen = QPen(theme.qcolor(s.color), s.width)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.drawPath(path)
        p.restore()

        # reference lines
        for ref in self._refs:
            y = my(ref.value)
            pen = QPen(theme.qcolor(ref.color, 0.9), 1)
            if ref.dashed:
                pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            if ref.label:
                w = fm.horizontalAdvance(ref.label) + 10
                box = QRectF(r.right() - w, y - 15, w, 14)
                p.fillRect(box, theme.qcolor("bg.console", 0.85))
                p.setPen(theme.qcolor(ref.color))
                p.drawText(box, int(Qt.AlignmentFlag.AlignCenter), ref.label)

        # hover crosshair
        if self._hover_x is not None and decimated:
            hx = self._hover_x
            xv = x0 + (hx - r.left()) / r.width() * (x1 - x0)
            p.setPen(QPen(theme.qcolor("fg.muted", 0.6), 1, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(hx, r.top()), QPointF(hx, r.bottom()))
            lines = [self._x_fmt(round(xv, 1))]
            for s, pts in zip(self._series, decimated):
                if not pts:
                    continue
                near = min(pts, key=lambda pt: abs(pt[0] - xv))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(theme.qcolor(s.color))
                p.drawEllipse(QPointF(mx(near[0]), my(near[1])), 3.5, 3.5)
                lines.append(f"{s.name}: {self._y_fmt(round(near[1], 1))}")
            w = max(fm.horizontalAdvance(t) for t in lines) + 16
            h = fm.height() * len(lines) + 10
            bx = hx + 10 if hx + 10 + w < r.right() else hx - 10 - w
            box = QRectF(bx, r.top() + 6, w, h)
            p.setPen(QPen(theme.qcolor("borderStrong"), 1))
            p.setBrush(theme.qcolor("bg.control", 0.96))
            p.drawRoundedRect(box, 6, 6)
            p.setPen(theme.qcolor("fg.primary"))
            for i, t in enumerate(lines):
                p.drawText(QRectF(bx + 8, box.top() + 5 + i * fm.height(), w - 16, fm.height()),
                           int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), t)


__all__ = ["LineChart", "RefLine", "Series", "decimate"]
