# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Cards: ``bg.surfaceAlpha`` panels with a 1 px border and 10 px radius."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from radeonvi_launcher.ui import icons, theme
from radeonvi_launcher.ui.widgets.base import label


class Card(QFrame):
    """Card with an optional header (icon, eyebrow, title, right-side actions).

    Add content to :attr:`body` (a ``QVBoxLayout``). ``accent`` draws the
    border in an alert colour (e.g. ``"err"`` for a crashed last session).
    """

    def __init__(
        self,
        title: str = "",
        parent: QWidget | None = None,
        *,
        eyebrow: str = "",
        icon: str = "",
        padding: tuple[int, int] | None = None,
        spacing: int = 12,
    ) -> None:
        super().__init__(parent)
        self.setProperty("role", "card")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        py, px = padding or (int(theme.SIZES["card.padY"]), int(theme.SIZES["card.padX"]))
        outer = QVBoxLayout(self)
        outer.setContentsMargins(px, py, px, py)
        outer.setSpacing(spacing)
        self._header = QHBoxLayout()
        self._header.setSpacing(10)
        self._icon = QLabel(self)
        self._icon.setFixedSize(18, 18)
        self._icon.setVisible(False)
        self._eyebrow = label(eyebrow, "eyebrow", parent=self)
        self._eyebrow.setVisible(bool(eyebrow))
        self._title = label(title, "section", parent=self)
        self._title.setVisible(bool(title))
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(self._eyebrow)
        titles.addWidget(self._title)
        self._header.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignTop)
        self._header.addLayout(titles, 1)
        self._actions = QHBoxLayout()
        self._actions.setSpacing(6)
        self._header.addLayout(self._actions)
        outer.addLayout(self._header)
        self.body = QVBoxLayout()
        self.body.setSpacing(spacing)
        outer.addLayout(self.body)
        self._header_visible()
        if icon:
            self.set_icon(icon)

    def _header_visible(self) -> None:
        has_title = bool(self._title.text() or self._eyebrow.text())
        self._title.setVisible(bool(self._title.text()))
        self._eyebrow.setVisible(bool(self._eyebrow.text()))
        pm = self._icon.pixmap()
        self._icon.setVisible(has_title and pm is not None and not pm.isNull())

    def set_title(self, title: str, eyebrow: str | None = None) -> None:
        self._title.setText(title)
        if eyebrow is not None:
            self._eyebrow.setText(eyebrow)
        self._header_visible()

    def set_icon(self, name: str, color: str = "fg.muted") -> None:
        self._icon.setPixmap(icons.pixmap(name, color, 18))
        self._header_visible()

    def title_label(self) -> QLabel:
        return self._title

    def add_action(self, widget: QWidget) -> QWidget:
        self._actions.addWidget(widget)
        self._header_visible()
        return widget

    def add(self, widget: QWidget, stretch: int = 0) -> QWidget:
        self.body.addWidget(widget, stretch)
        return widget

    def set_accent(self, status: str | None) -> None:
        """Alert border (``err``/``warn``/``info``) or ``None`` for the default."""
        if status:
            tok = theme.status_token(status)
            self.setStyleSheet(
                f'QFrame[role="card"] {{ border: 1px solid {theme.with_alpha(tok, 0.55)}; }}'
            )
        else:
            self.setStyleSheet("")


class Divider(QFrame):
    """1 px row separator (``divider`` token)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", "divider")
        self.setFixedHeight(1)


class Section(QWidget):
    """Section header for pages: title + optional description + right widget."""

    def __init__(self, title: str, description: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.title = label(title, "section", parent=self)
        self.description = label(description, "desc", wrap=True, parent=self)
        self.description.setVisible(bool(description))
        col.addWidget(self.title)
        col.addWidget(self.description)
        lay.addLayout(col, 1)
        self.right = QHBoxLayout()
        lay.addLayout(self.right)


class PageHeader(QWidget):
    """Page title (24/700) with optional eyebrow, subtitle and actions."""

    def __init__(self, title: str, subtitle: str = "", parent: QWidget | None = None,
                 *, eyebrow: str = "") -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        col = QVBoxLayout()
        col.setSpacing(4)
        self.eyebrow = label(eyebrow, "eyebrowAccent", parent=self)
        self.eyebrow.setVisible(bool(eyebrow))
        self.title = label(title, "title", parent=self)
        self.subtitle = label(subtitle, "desc", wrap=True, parent=self)
        self.subtitle.setVisible(bool(subtitle))
        col.addWidget(self.eyebrow)
        col.addWidget(self.title)
        col.addWidget(self.subtitle)
        lay.addLayout(col, 1)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(8)
        lay.addLayout(self.actions)

    def set_texts(self, title: str, subtitle: str = "", eyebrow: str | None = None) -> None:
        self.title.setText(title)
        self.subtitle.setText(subtitle)
        self.subtitle.setVisible(bool(subtitle))
        if eyebrow is not None:
            self.eyebrow.setText(eyebrow)
            self.eyebrow.setVisible(bool(eyebrow))


__all__ = ["Card", "Divider", "PageHeader", "Section"]
