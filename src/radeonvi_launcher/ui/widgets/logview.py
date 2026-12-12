# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Coloured mono log view with a line-number gutter, follow mode, a filter
and a 20 000-line cap (spec 4.8)."""

from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QPlainTextEdit, QWidget

from radeonvi_launcher.ui import theme
from radeonvi_launcher.ui.widgets.models import classify_log_line, strip_ansi

MAX_LINES = 20_000


class _Gutter(QWidget):
    def __init__(self, view: LogView) -> None:
        super().__init__(view)
        self._view = view

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self._view.gutter_width(), 0)

    def paintEvent(self, e: object) -> None:  # noqa: N802
        self._view.paint_gutter(self, e)


class LogView(QPlainTextEdit):
    """Append lines with :meth:`append_line` / :meth:`append_lines`.

    ``kind`` defaults to :func:`models.classify_log_line`; colours come from
    ``theme.LOG_TOKENS``. ``follow`` keeps the view pinned to the end unless
    the user scrolled up.
    """

    def __init__(self, parent: QWidget | None = None, *, max_lines: int = MAX_LINES,
                 gutter: bool = True) -> None:
        super().__init__(parent)
        self.setProperty("role", "console")
        self.setReadOnly(True)
        self.setUndoRedoEnabled(False)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setMaximumBlockCount(max_lines)
        self.setFont(theme.font("mono"))
        self.follow = True
        self._filter = ""
        self._all: list[tuple[str, str]] = []
        self._max = max_lines
        self._formats = {kind: self._fmt(tok) for kind, tok in theme.LOG_TOKENS.items()}
        self._gutter = _Gutter(self) if gutter else None
        if self._gutter is not None:
            self.blockCountChanged.connect(lambda _n: self._update_margins())
            self.updateRequest.connect(self._on_update_request)
            self._update_margins()

    @staticmethod
    def _fmt(token: str) -> QTextCharFormat:
        f = QTextCharFormat()
        f.setForeground(theme.qcolor(token))
        return f

    # --------------------------------------------------------------- data
    def append_line(self, text: str, kind: str | None = None) -> None:
        self.append_lines([text], kind)

    def append_lines(self, lines: Iterable[str], kind: str | None = None) -> None:
        bar = self.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 2
        cur = QTextCursor(self.document())
        cur.movePosition(QTextCursor.MoveOperation.End)
        cur.beginEditBlock()
        for raw in lines:
            text = strip_ansi(raw.rstrip("\n"))
            k = kind or classify_log_line(text)
            self._all.append((text, k))
            if self._filter and self._filter not in text.lower():
                continue
            if not self.document().isEmpty():
                cur.insertBlock()
            cur.insertText(text, self._formats.get(k, self._formats["default"]))
        cur.endEditBlock()
        if len(self._all) > self._max:
            del self._all[: len(self._all) - self._max]
        if self.follow and at_end:
            bar.setValue(bar.maximum())

    def set_filter(self, text: str) -> None:
        self._filter = text.strip().lower()
        lines = list(self._all)
        self._all = []
        self.document().clear()
        self.append_lines((t for t, _k in lines), None)

    def clear_view(self) -> None:
        self._all.clear()
        self.document().clear()

    def line_count(self) -> int:
        return self.blockCount() if not self.document().isEmpty() else 0

    def plain_text(self) -> str:
        return self.toPlainText()

    # ------------------------------------------------------------- gutter
    def gutter_width(self) -> int:
        digits = max(3, len(str(max(1, self.blockCount()))))
        return 14 + QFontMetrics(self.font()).horizontalAdvance("9") * digits

    def _update_margins(self) -> None:
        self.setViewportMargins(self.gutter_width() if self._gutter else 0, 0, 0, 0)

    def _on_update_request(self, rect: QRect, dy: int) -> None:
        if self._gutter is None:
            return
        if dy:
            self._gutter.scroll(0, dy)
        else:
            self._gutter.update(0, rect.y(), self._gutter.width(), rect.height())

    def resizeEvent(self, e: object) -> None:  # noqa: N802
        super().resizeEvent(e)  # type: ignore[arg-type]
        if self._gutter is not None:
            cr = self.contentsRect()
            self._gutter.setGeometry(QRect(cr.left(), cr.top(), self.gutter_width(), cr.height()))

    def paint_gutter(self, gutter: QWidget, _e: object) -> None:
        p = QPainter(gutter)
        p.fillRect(gutter.rect(), theme.qcolor("bg.console"))
        p.setPen(theme.qcolor("border"))
        p.drawLine(gutter.width() - 1, 0, gutter.width() - 1, gutter.height())
        p.setFont(self.font())
        muted: QColor = theme.qcolor("fg.disabled")
        block = self.firstVisibleBlock()
        num = block.blockNumber()
        top = round(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
        bottom = top + round(self.blockBoundingRect(block).height())
        fm_h = QFontMetrics(self.font()).height()
        while block.isValid() and top <= gutter.height():
            if block.isVisible() and bottom >= 0:
                p.setPen(muted)
                p.drawText(0, top, gutter.width() - 8, fm_h, int(Qt.AlignmentFlag.AlignRight), str(num + 1))
            block = block.next()
            top = bottom
            bottom = top + round(self.blockBoundingRect(block).height())
            num += 1


__all__ = ["MAX_LINES", "LogView"]
