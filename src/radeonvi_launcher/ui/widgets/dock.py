# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""84 px launch dock: readiness status, launch chips and the PLAY button,
with a 3 px progress line on the top edge while tasks run (spec 3.5)."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from radeonvi_launcher.ui import icons, theme
from radeonvi_launcher.ui.widgets.base import label
from radeonvi_launcher.ui.widgets.chips import ChipRow
from radeonvi_launcher.ui.widgets.pill import Dot
from radeonvi_launcher.ui.widgets.playbutton import GLOW, PlayButton
from radeonvi_launcher.ui.widgets.progress import ProgressLine


class LaunchDock(QFrame):
    """Signals: ``readinessClicked()`` (open Setup), ``play`` via
    :attr:`play_button`'s ``activated(PlayVisual)``."""

    readinessClicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", "dock")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(int(theme.SIZES["dock.h"]))
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.progress = ProgressLine(self)
        outer.addWidget(self.progress)
        row = QHBoxLayout()
        row.setContentsMargins(int(theme.SIZES["page.padX"]) - 4, 0, int(theme.SIZES["page.padX"]) - GLOW, 0)
        row.setSpacing(16)
        outer.addLayout(row, 1)

        # ---- readiness block (clickable)
        self.readiness = QPushButton(self)
        self.readiness.setProperty("variant", "ghost")
        self.readiness.setCursor(Qt.CursorShape.PointingHandCursor)
        self.readiness.setStyleSheet(
            "QPushButton { border: none; background: transparent; padding: 6px 8px; text-align: left; }"
            f"QPushButton:hover {{ background: {theme.color('bg.controlHover')}; }}"
        )
        rl = QHBoxLayout(self.readiness)
        rl.setContentsMargins(8, 4, 8, 4)
        rl.setSpacing(10)
        self.dot = Dot("info", 8, self.readiness, halo=True)
        rl.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(1)
        self.status_title = label("", "body", parent=self.readiness)
        self.status_title.setStyleSheet("font-weight: 700;")
        self.status_link = label("", "caption", parent=self.readiness)
        col.addWidget(self.status_title)
        col.addWidget(self.status_link)
        rl.addLayout(col)
        self.chev = label("", "caption", parent=self.readiness)
        self.chev.setPixmap(icons.pixmap("chevron-right", "fg.muted", 14))
        rl.addWidget(self.chev, 0, Qt.AlignmentFlag.AlignVCenter)
        self.readiness.setMinimumHeight(52)
        self.readiness.clicked.connect(self.readinessClicked.emit)
        row.addWidget(self.readiness, 0, Qt.AlignmentFlag.AlignVCenter)

        sep = QFrame(self)
        sep.setFixedSize(1, 32)
        sep.setStyleSheet(f"background: {theme.color('border')};")
        row.addWidget(sep, 0, Qt.AlignmentFlag.AlignVCenter)

        # ---- chips
        self.chips = ChipRow((), "plain", self)
        row.addWidget(self.chips, 1, Qt.AlignmentFlag.AlignVCenter)

        # ---- PLAY
        self.play_button = PlayButton(self)
        row.addWidget(self.play_button, 0, Qt.AlignmentFlag.AlignVCenter)

    # --------------------------------------------------------------- api
    def set_readiness(self, level: str, title: str, link: str) -> None:
        self.dot.set_status(level)
        self.status_title.setText(title)
        self.status_link.setText(link)
        self.readiness.setMinimumWidth(self.readiness.layout().sizeHint().width() + 16)

    def set_chips(self, chips: Sequence[str]) -> None:
        self.chips.set_items(chips)

    def set_progress(self, fraction: float | None, active: bool = True) -> None:
        self.progress.set_progress(fraction, active)


__all__ = ["LaunchDock"]
