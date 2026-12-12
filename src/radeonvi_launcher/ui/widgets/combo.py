# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Combo box with value ids, plain-English descriptions and no-wheel scrolling."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from PySide6.QtCore import QModelIndex, QRect, QSize, Qt
from PySide6.QtGui import QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QComboBox,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)

from radeonvi_launcher.ui import icons, theme
from radeonvi_launcher.ui.widgets.base import no_wheel, role_font

DESCRIPTION_ROLE = int(Qt.ItemDataRole.UserRole) + 1


class _DescDelegate(QStyledItemDelegate):
    """Two-line popup items: label + description (caption)."""

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:  # noqa: N802
        desc = index.data(DESCRIPTION_ROLE)
        return QSize(option.rect.width(), 46 if desc else 30)

    def paint(self, p: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = option.rect.adjusted(2, 1, -2, -1)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        if selected or hover:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.qcolor("accent.soft" if selected else "bg.controlHover"))
            p.drawRoundedRect(r, 4, 4)
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        desc = index.data(DESCRIPTION_ROLE)
        f = role_font("body")
        p.setFont(f)
        p.setPen(theme.qcolor("fg.primary"))
        tr = r.adjusted(10, 0, -10, 0)
        if desc:
            p.drawText(QRect(tr.left(), tr.top() + 5, tr.width(), 20),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), text)
            cf = role_font("caption")
            p.setFont(cf)
            p.setPen(theme.qcolor("fg.muted"))
            el = QFontMetrics(cf).elidedText(str(desc), Qt.TextElideMode.ElideRight, tr.width())
            p.drawText(QRect(tr.left(), tr.top() + 24, tr.width(), 16),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), el)
        else:
            p.drawText(tr, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), text)
        p.restore()


class Combo(QComboBox):
    """``items``: ``(value, label)`` or ``(value, label, description)``."""

    def __init__(self, items: Sequence[tuple[Any, ...]] = (), parent: QWidget | None = None,
                 *, wheel: bool = False) -> None:
        super().__init__(parent)
        self.setItemDelegate(_DescDelegate(self))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(int(theme.SIZES["button.h"]))
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        if not wheel:
            no_wheel(self)
        self.set_items(items)

    def set_items(self, items: Sequence[tuple[Any, ...]]) -> None:
        current = self.value()
        self.blockSignals(True)
        self.clear()
        for it in items:
            value, text = it[0], it[1]
            self.addItem(str(text), value)
            if len(it) > 2 and it[2]:
                self.setItemData(self.count() - 1, it[2], DESCRIPTION_ROLE)
                self.setItemData(self.count() - 1, it[2], Qt.ItemDataRole.ToolTipRole)
        self.blockSignals(False)
        if current is not None:
            self.set_value(current)

    def value(self) -> Any:
        return self.currentData() if self.count() else None

    def set_value(self, value: Any) -> bool:
        idx = self.findData(value)
        if idx >= 0:
            self.setCurrentIndex(idx)
            return True
        return False

    def sizeHint(self) -> QSize:  # noqa: N802
        s = super().sizeHint()
        return QSize(s.width() + 12, max(s.height(), int(theme.SIZES["button.h"])))

    def paintEvent(self, e: Any) -> None:  # noqa: N802
        super().paintEvent(e)
        p = QPainter(self)
        tok = "fg.secondary" if self.isEnabled() else "fg.disabled"
        pm = icons.pixmap("chevron-down", tok, 16)
        p.drawPixmap(self.width() - 26, (self.height() - 16) // 2, pm)


__all__ = ["DESCRIPTION_ROLE", "Combo"]
