# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Banners and the single-slot banner area (spec 3.5 banner policy).

One banner is visible at a time, chosen by :class:`models.BannerQueue`
priority; the others hide behind an "N more" expander. Every banner is
dismissible by id.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QToolButton, QVBoxLayout, QWidget

from radeonvi_launcher.i18n import tr
from radeonvi_launcher.ui import icons, theme
from radeonvi_launcher.ui.widgets.base import button, clear_layout, label
from radeonvi_launcher.ui.widgets.models import BannerQueue, BannerSpec

LEVEL_ICONS = {"ok": "circle-check", "info": "info", "warn": "triangle-alert", "err": "circle-x"}


class Banner(QFrame):
    """Signals ``actionTriggered(str action_id)``, ``dismissed(str id)``."""

    actionTriggered = Signal(str)
    dismissed = Signal(str)

    def __init__(self, spec: BannerSpec, parent: QWidget | None = None, *, compact: bool = False) -> None:
        super().__init__(parent)
        self.spec = spec
        self.setProperty("role", "banner")
        self.setProperty("level", spec.level)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 8 if compact else 10, 8, 8 if compact else 10)
        lay.setSpacing(12)
        ic = QLabel(self)
        ic.setPixmap(icons.pixmap(LEVEL_ICONS.get(spec.level, "info"), theme.status_token(spec.level), 18))
        lay.addWidget(ic, 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(1)
        self.title = label(spec.title, "body", parent=self)
        self.title.setStyleSheet("font-weight: 700;")
        self.title.setVisible(bool(spec.title))
        self.text = label(spec.text, "desc", wrap=True, parent=self)
        self.text.setVisible(bool(spec.text))
        col.addWidget(self.title)
        col.addWidget(self.text)
        lay.addLayout(col, 1)
        self.action = None
        if spec.action_text:
            self.action = button(spec.action_text, "secondary", parent=self)
            self.action.setMinimumHeight(30)
            self.action.clicked.connect(lambda: self.actionTriggered.emit(spec.action_id))
            lay.addWidget(self.action, 0, Qt.AlignmentFlag.AlignVCenter)
        self.close_button = None
        if spec.dismissible:
            close = QToolButton(self)
            close.setIcon(icons.icon("x", "fg.muted", 16, active_color="fg.primary"))
            close.setAutoRaise(True)
            close.setToolTip(tr("common.action.dismiss"))
            close.setCursor(Qt.CursorShape.PointingHandCursor)
            close.setStyleSheet("QToolButton { border: none; background: transparent; padding: 4px; min-height: 0; }"
                                f"QToolButton:hover {{ background: {theme.color('bg.controlHover')}; }}")
            close.clicked.connect(lambda: self.dismissed.emit(spec.id))
            lay.addWidget(close, 0, Qt.AlignmentFlag.AlignVCenter)
            self.close_button = close


class BannerArea(QWidget):
    """Renders a :class:`BannerQueue`: the top banner plus an "N more" toggle."""

    actionTriggered = Signal(str, str)  # (banner id, action id)

    def __init__(self, queue: BannerQueue | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.queue = queue or BannerQueue()
        self._expanded = False
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(6)
        self.refresh()

    def push(self, spec: BannerSpec) -> None:
        self.queue.push(spec)
        self.refresh()

    def remove(self, banner_id: str) -> None:
        self.queue.remove(banner_id)
        self.refresh()

    def visible_banners(self) -> list[Banner]:
        out = []
        for i in range(self._lay.count()):
            w = self._lay.itemAt(i).widget()
            if isinstance(w, Banner):
                out.append(w)
        return out

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = expanded
        self.refresh()

    def refresh(self) -> None:
        clear_layout(self._lay)
        active = self.queue.active()
        self.setVisible(bool(active))
        if not active:
            return
        shown = active if self._expanded else active[:1]
        for spec in shown:
            b = Banner(spec, self, compact=len(shown) > 1)
            b.dismissed.connect(self._dismiss)
            b.actionTriggered.connect(lambda aid, bid=spec.id: self.actionTriggered.emit(bid, aid))
            self._lay.addWidget(b)
        hidden = len(active) - 1
        if hidden > 0:
            more = button(
                tr("shell.banner.less") if self._expanded else tr("shell.banner.more", count=hidden),
                "link", parent=self,
            )
            more.setIcon(icons.icon("chevron-up" if self._expanded else "chevron-down", "info", 14))
            more.clicked.connect(lambda: self.set_expanded(not self._expanded))
            row = QHBoxLayout()
            row.setContentsMargins(4, 0, 0, 0)
            row.addWidget(more)
            row.addStretch(1)
            self._lay.addLayout(row)

    def _dismiss(self, banner_id: str) -> None:
        self.queue.dismiss(banner_id)
        self.refresh()


__all__ = ["Banner", "BannerArea", "LEVEL_ICONS"]
