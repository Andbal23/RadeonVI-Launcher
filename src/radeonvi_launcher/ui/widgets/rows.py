# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Rows: title + one-line description on the left, a control on the right.

Used by Settings (plain-English rows with chips and key tags) and Setup &
Readiness (status pill, detected value in mono, actions, "Why this matters"
expander). The layout follows the rows-card idea from freaky-larp's
launcher (GPL-3.0), reimplemented for the Ember tokens.
"""

from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from radeonvi_launcher.ui import icons, theme
from radeonvi_launcher.ui.widgets.base import label
from radeonvi_launcher.ui.widgets.card import Divider
from radeonvi_launcher.ui.widgets.chips import Chip, KeyTag


class Row(QWidget):
    """One row. ``control`` sits right-aligned; ``leading`` (e.g. a Pill)
    sits before the title. ``expandable`` adds a chevron that reveals
    :attr:`details` (a ``QVBoxLayout``)."""

    toggled = Signal(bool)

    def __init__(
        self,
        title: str,
        description: str = "",
        control: QWidget | None = None,
        parent: QWidget | None = None,
        *,
        leading: QWidget | None = None,
        chips: Iterable[tuple[str, str]] = (),
        key: str = "",
        value: str = "",
        expandable: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setMinimumHeight(int(theme.SIZES["row.minH"]))
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        py, px = int(theme.SIZES["row.padY"]), int(theme.SIZES["row.padX"])
        outer = QVBoxLayout(self)
        outer.setContentsMargins(px, py, px, py)
        outer.setSpacing(8)
        top = QHBoxLayout()
        top.setSpacing(12)
        outer.addLayout(top)

        if leading is not None:
            top.addWidget(leading, 0, Qt.AlignmentFlag.AlignVCenter)
        text = QVBoxLayout()
        text.setSpacing(3)
        title_line = QHBoxLayout()
        title_line.setSpacing(8)
        self.title = label(title, "body", parent=self)
        self.title.setStyleSheet("font-weight: 600;")
        title_line.addWidget(self.title)
        self._chips = QHBoxLayout()
        self._chips.setSpacing(6)
        title_line.addLayout(self._chips)
        self.key_tag = KeyTag(key, self) if key else None
        if self.key_tag is not None:
            title_line.addWidget(self.key_tag)
        title_line.addStretch(1)
        text.addLayout(title_line)
        self.description = label(description, "desc", wrap=True, parent=self)
        self.description.setVisible(bool(description))
        text.addWidget(self.description)
        self.value = label(value, "mono", selectable=True, parent=self)
        self.value.setVisible(bool(value))
        self.value.setStyleSheet(f"color: {theme.color('fg.muted')};")
        text.addWidget(self.value)
        top.addLayout(text, 1)

        self._controls = QHBoxLayout()
        self._controls.setSpacing(8)
        top.addLayout(self._controls)
        if control is not None:
            self.set_control(control)

        self._chevron: QToolButton | None = None
        self.details_frame = QFrame(self)
        self.details = QVBoxLayout(self.details_frame)
        self.details.setContentsMargins(0, 4, 0, 0)
        self.details.setSpacing(8)
        self.details_frame.setVisible(False)
        outer.addWidget(self.details_frame)
        if expandable:
            self._chevron = QToolButton(self)
            self._chevron.setAutoRaise(True)
            self._chevron.setCursor(Qt.CursorShape.PointingHandCursor)
            self._chevron.setStyleSheet("QToolButton { border: none; background: transparent; padding: 4px; }"
                                        f"QToolButton:hover {{ background: {theme.color('bg.controlHover')}; }}")
            self._chevron.clicked.connect(lambda: self.set_expanded(not self.details_frame.isVisible()))
            top.addWidget(self._chevron, 0, Qt.AlignmentFlag.AlignVCenter)
            self._update_chevron()
        for text_, tone in chips:
            self.add_chip(text_, tone)

    # ----------------------------------------------------------------- api
    def set_control(self, widget: QWidget) -> QWidget:
        widget.setSizePolicy(QSizePolicy.Policy.Fixed, widget.sizePolicy().verticalPolicy())
        self._controls.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)
        return widget

    def add_chip(self, text: str, tone: str = "info") -> Chip:
        chip = Chip(text, tone, self)
        self._chips.addWidget(chip)
        return chip

    def set_texts(self, title: str, description: str = "") -> None:
        self.title.setText(title)
        self.description.setText(description)
        self.description.setVisible(bool(description))

    def set_value(self, value: str) -> None:
        self.value.setText(value)
        self.value.setVisible(bool(value))

    def set_expanded(self, expanded: bool) -> None:
        self.details_frame.setVisible(expanded)
        self._update_chevron()
        self.toggled.emit(expanded)

    def is_expanded(self) -> bool:
        return self.details_frame.isVisible()

    def _update_chevron(self) -> None:
        if self._chevron is not None:
            name = "chevron-up" if self.details_frame.isVisible() else "chevron-down"
            self._chevron.setIcon(icons.icon(name, "fg.muted", 16, active_color="fg.primary"))


class RowsCard(QFrame):
    """Card of rows separated by dividers, with an optional group header."""

    def __init__(self, title: str = "", parent: QWidget | None = None, *, description: str = "") -> None:
        super().__init__(parent)
        self.setProperty("role", "card")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 6, 0, 6)
        self._lay.setSpacing(0)
        self.header: QLabel | None = None
        if title:
            head = QVBoxLayout()
            head.setContentsMargins(int(theme.SIZES["row.padX"]), 10, int(theme.SIZES["row.padX"]), 6)
            head.setSpacing(2)
            self.header = label(title, "eyebrow", parent=self)
            head.addWidget(self.header)
            if description:
                head.addWidget(label(description, "caption", wrap=True, parent=self))
            self._lay.addLayout(head)
        self._rows: list[Row] = []

    def add_row(self, row: Row) -> Row:
        if self._rows:
            div = Divider(self)
            div.setContentsMargins(16, 0, 16, 0)
            self._lay.addWidget(div)
        self._rows.append(row)
        self._lay.addWidget(row)
        return row

    def rows(self) -> list[Row]:
        return list(self._rows)


__all__ = ["Row", "RowsCard"]
