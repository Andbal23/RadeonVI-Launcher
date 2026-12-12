# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Sticky "N unsaved changes · Discard · Save" bar (spec 4.3, Ctrl+S)."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QWidget

from radeonvi_launcher.i18n import tr
from radeonvi_launcher.ui import icons
from radeonvi_launcher.ui.widgets.base import button, label


class UnsavedBar(QFrame):
    """Hidden while ``count == 0``. ``set_blocked(reason)`` disables Save
    (e.g. settings.ini while the game runs) and shows the reason."""

    saveRequested = Signal()
    discardRequested = Signal()

    def __init__(self, parent: QWidget | None = None, *, shortcut_host: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", "unsavedBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._count = 0
        self._blocked = ""
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 8, 10, 8)
        lay.setSpacing(10)
        ic = QLabel(self)
        ic.setPixmap(icons.pixmap("circle-dot", "warn", 16))
        lay.addWidget(ic)
        self.text = label("", "body", parent=self)
        self.text.setStyleSheet("font-weight: 600;")
        lay.addWidget(self.text)
        self.reason = label("", "caption", parent=self)
        lay.addWidget(self.reason, 1)
        self.discard = button(tr("common.action.discard"), "ghost", parent=self)
        self.save = button(tr("common.action.save"), "primary", icon="save", parent=self)
        self.discard.clicked.connect(self.discardRequested.emit)
        self.save.clicked.connect(self._save)
        lay.addWidget(self.discard)
        lay.addWidget(self.save)
        if shortcut_host is not None:
            sc = QShortcut(QKeySequence.StandardKey.Save, shortcut_host)
            sc.activated.connect(self._save)
        self.setVisible(False)

    def _save(self) -> None:
        if self._count and not self._blocked:
            self.saveRequested.emit()

    def count(self) -> int:
        return self._count

    def set_count(self, n: int) -> None:
        self._count = max(0, int(n))
        self.text.setText(tr("shell.unsaved.count", count=self._count))
        self.setVisible(self._count > 0)

    def set_blocked(self, reason: str = "") -> None:
        self._blocked = reason
        self.reason.setText(reason)
        self.save.setEnabled(not reason)

    def retranslate(self) -> None:
        self.discard.setText(tr("common.action.discard"))
        self.save.setText(tr("common.action.save"))
        self.set_count(self._count)


__all__ = ["UnsavedBar"]
