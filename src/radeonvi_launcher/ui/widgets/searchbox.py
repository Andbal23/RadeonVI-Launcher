# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Search field with a leading icon, a clear button and an optional Ctrl+F."""

from __future__ import annotations

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import QLineEdit, QWidget

from radeonvi_launcher.ui import icons, theme


class SearchBox(QLineEdit):
    """``search(str)`` is emitted debounced (150 ms) after typing stops."""

    search = Signal(str)

    def __init__(self, placeholder: str = "", parent: QWidget | None = None,
                 *, shortcut_host: QWidget | None = None, debounce_ms: int = 150) -> None:
        super().__init__(parent)
        self.setPlaceholderText(placeholder)
        self.setClearButtonEnabled(True)
        self.setMinimumHeight(int(theme.SIZES["button.h"]))
        self.addAction(QAction(icons.icon("search", "fg.muted", 16), "", self),
                       QLineEdit.ActionPosition.LeadingPosition)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(debounce_ms)
        self._timer.timeout.connect(lambda: self.search.emit(self.text().strip()))
        self.textChanged.connect(lambda _t: self._timer.start())
        if shortcut_host is not None:
            sc = QShortcut(QKeySequence.StandardKey.Find, shortcut_host)
            sc.activated.connect(self.focus_all)

    def focus_all(self) -> None:
        self.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.selectAll()

    def keyPressEvent(self, e: object) -> None:  # noqa: N802
        if getattr(e, "key", lambda: None)() == Qt.Key.Key_Escape and self.text():
            self.clear()
            return
        super().keyPressEvent(e)  # type: ignore[arg-type]


__all__ = ["SearchBox"]
