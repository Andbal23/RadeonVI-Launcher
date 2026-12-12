# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""28 px mono status bar: hardware/Proton on the left, versions on the right."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QFontMetrics, QPainter
from PySide6.QtWidgets import QFrame, QSizePolicy, QWidget

from radeonvi_launcher.ui import theme
from radeonvi_launcher.ui.widgets.models import StatusSegment


class StatusBar(QFrame):
    """Painted for crisp separators and coloured dots; text elides from the
    left group first when the window is narrow."""

    SEP = "·"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", "statusbar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(int(theme.SIZES["statusbar.h"]))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._left: list[StatusSegment] = []
        self._right: list[StatusSegment] = []
        self._font = theme.font("status")

    def set_segments(self, left: Sequence[StatusSegment], right: Sequence[StatusSegment]) -> None:
        self._left, self._right = list(left), list(right)
        self.setToolTip("\n".join(s.tooltip for s in (*self._left, *self._right) if s.tooltip))
        self.update()

    def segments(self) -> tuple[list[StatusSegment], list[StatusSegment]]:
        return list(self._left), list(self._right)

    def text(self) -> str:
        """Plain text of all segments (tests, accessibility)."""
        return "  ·  ".join(s.text for s in (*self._left, *self._right))

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(800, self.height())

    def _seg_width(self, fm: QFontMetrics, s: StatusSegment) -> int:
        return fm.horizontalAdvance(s.text) + (12 if s.tone else 0)

    def _draw(self, p: QPainter, fm: QFontMetrics, segs: Sequence[StatusSegment], x: float,
              limit: float) -> float:
        cy = self.height() / 2
        sep_w = fm.horizontalAdvance(f"  {self.SEP}  ")
        for i, s in enumerate(segs):
            if i:
                if x + sep_w > limit:
                    break
                p.setPen(theme.qcolor("fg.disabled"))
                p.drawText(QRectF(x, 0, sep_w, self.height()), int(Qt.AlignmentFlag.AlignCenter), self.SEP)
                x += sep_w
            w = self._seg_width(fm, s)
            avail = limit - x
            if avail <= 12:
                break
            if s.tone:
                tok = theme.status_token(s.tone)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(theme.qcolor(tok, 0.22))
                p.drawEllipse(QRectF(x - 1, cy - 4.5, 9, 9))
                p.setBrush(theme.qcolor(tok))
                p.drawEllipse(QRectF(x + 1, cy - 2.5, 5, 5))
                x += 12
                w -= 12
            text = fm.elidedText(s.text, Qt.TextElideMode.ElideRight, int(min(w, limit - x)))
            p.setPen(theme.qcolor("fg.secondary"))
            p.drawText(QRectF(x, 0, w + 2, self.height()),
                       int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text)
            x += fm.horizontalAdvance(text)
        return x

    def paintEvent(self, e: object) -> None:  # noqa: N802
        super().paintEvent(e)  # type: ignore[arg-type]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setFont(self._font)
        fm = QFontMetrics(self._font)
        pad = 14
        sep_w = fm.horizontalAdvance(f"  {self.SEP}  ")
        right_w = sum(self._seg_width(fm, s) for s in self._right) + sep_w * max(0, len(self._right) - 1)
        right_x = max(self.width() / 2, self.width() - pad - right_w)
        self._draw(p, fm, self._left, pad, right_x - 24)
        self._draw(p, fm, self._right, right_x, self.width() - pad)


__all__ = ["StatusBar"]
