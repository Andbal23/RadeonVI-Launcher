# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Chips (row hints, launch chips) and mono key tags."""

from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QFontMetrics, QPainter, QPainterPath
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QWidget

from radeonvi_launcher.ui import theme
from radeonvi_launcher.ui.widgets.base import clear_layout, role_font


class Chip(QWidget):
    """Small rounded chip. ``tone``: info / warn / muted / accent / ok / err /
    ``plain`` (neutral surface chip used for launch chips) / ``key`` (mono)."""

    def __init__(self, text: str, tone: str = "muted", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._text = text
        self._tone = tone
        self._font = theme.font("mono") if tone == "key" else role_font("chip")
        if tone == "key":
            self._font.setPixelSize(11)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def text(self) -> str:
        return self._text

    def tone(self) -> str:
        return self._tone

    def set_text(self, text: str) -> None:
        self._text = text
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetrics(self._font)
        pad = 9 if self._tone == "plain" else 7
        return QSize(fm.horizontalAdvance(self._text) + 2 * pad, 22 if self._tone == "plain" else 20)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def paintEvent(self, _e: object) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        rad = theme.RADII["chip"]
        path.addRoundedRect(r, rad, rad)
        if self._tone == "plain":
            p.fillPath(path, theme.qcolor("fg.primary", 0.06))
            p.setPen(theme.qcolor("fg.primary", 0.10))
            p.drawPath(path)
            fg = theme.qcolor("fg.secondary")
        elif self._tone == "key":
            p.fillPath(path, theme.qcolor("bg.control"))
            p.setPen(theme.qcolor("border"))
            p.drawPath(path)
            fg = theme.qcolor("fg.muted")
        else:
            tok = theme.status_token(self._tone)
            p.fillPath(path, theme.qcolor(tok, theme.PILL_ALPHA))
            fg = theme.qcolor(tok)
        p.setPen(fg)
        p.setFont(self._font)
        p.drawText(self.rect(), int(Qt.AlignmentFlag.AlignCenter), self._text)


class KeyTag(Chip):
    """Mono tag showing a technical key name (``LARP_HDR``)."""

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, "key", parent)


class ChipRow(QWidget):
    """Horizontal row of chips; ``separator`` draws a middle dot between them."""

    def __init__(self, items: Iterable[str] = (), tone: str = "plain", parent: QWidget | None = None,
                 *, spacing: int = 6) -> None:
        super().__init__(parent)
        self._tone = tone
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(spacing)
        self._items: list[str] = []
        self.set_items(items)

    def items(self) -> list[str]:
        return list(self._items)

    def set_items(self, items: Iterable[str], tones: Iterable[str] | None = None) -> None:
        self._items = list(items)
        clear_layout(self._lay)
        tone_list = list(tones) if tones is not None else []
        for i, text in enumerate(self._items):
            tone = tone_list[i] if i < len(tone_list) else self._tone
            self._lay.addWidget(Chip(text, tone, self))
        self._lay.addStretch(1)


def caption_join(items: Iterable[str]) -> QLabel:
    """Plain caption label ``a · b · c``."""
    lab = QLabel("  ·  ".join(items))
    lab.setProperty("role", "caption")
    return lab


__all__ = ["Chip", "ChipRow", "KeyTag", "caption_join"]
