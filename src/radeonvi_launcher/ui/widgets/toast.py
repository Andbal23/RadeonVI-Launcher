# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Toasts: bottom-right above the dock, 4 s, optional action button."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, QPropertyAnimation, Qt, QTimer, Signal
from PySide6.QtWidgets import QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QToolButton, QWidget

from radeonvi_launcher.ui import icons, theme
from radeonvi_launcher.ui.widgets.base import button, label, motion

LEVEL_ICONS = {"ok": "circle-check", "info": "info", "warn": "triangle-alert", "err": "circle-x"}


class Toast(QFrame):
    closed = Signal()
    actionTriggered = Signal()

    def __init__(self, text: str, level: str = "info", parent: QWidget | None = None,
                 *, action_text: str = "", timeout_ms: int | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", "toast")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.level = level
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 8, 10)
        lay.setSpacing(10)
        self._bar = QFrame(self)
        self._bar.setFixedWidth(3)
        self._bar.setStyleSheet(f"background: {theme.color(theme.status_token(level))}; border-radius: 1px;")
        lay.addWidget(self._bar)
        ic = QLabel(self)
        ic.setPixmap(icons.pixmap(LEVEL_ICONS.get(level, "info"), theme.status_token(level), 18))
        lay.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
        self.label = label(text, "body", wrap=True, parent=self)
        self.label.setMaximumWidth(320)
        lay.addWidget(self.label, 1)
        self.action: QWidget | None = None
        if action_text:
            self.action = button(action_text, "link", parent=self)
            self.action.clicked.connect(self._on_action)  # type: ignore[attr-defined]
            lay.addWidget(self.action)
        close = QToolButton(self)
        close.setIcon(icons.icon("x", "fg.muted", 14, active_color="fg.primary"))
        close.setAutoRaise(True)
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.setStyleSheet("QToolButton { border: none; background: transparent; min-height: 0; padding: 4px; }")
        close.clicked.connect(self.dismiss)
        lay.addWidget(close, 0, Qt.AlignmentFlag.AlignTop)
        self._effect = QGraphicsOpacityEffect(self)
        self._effect.setOpacity(1.0)
        self.setGraphicsEffect(self._effect)
        self._fade = QPropertyAnimation(self._effect, b"opacity", self)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.dismiss)
        self._timeout = int(theme.MOTION["toast.ms"]) if timeout_ms is None else timeout_ms
        self._closing = False

    def start(self) -> None:
        if self._timeout > 0:
            self._timer.start(self._timeout)
        dur = motion().ms("page.ms")
        if dur:
            self._fade.stop()
            self._fade.setDuration(dur)
            self._fade.setStartValue(0.0)
            self._fade.setEndValue(1.0)
            self._fade.start()

    def enterEvent(self, e: object) -> None:  # noqa: N802
        self._timer.stop()  # hovering keeps the toast open

    def leaveEvent(self, e: object) -> None:  # noqa: N802
        if self._timeout > 0 and not self._closing:
            self._timer.start(max(1500, self._timeout // 2))

    def _on_action(self) -> None:
        self.actionTriggered.emit()
        self.dismiss()

    def dismiss(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._timer.stop()
        dur = motion().ms("page.ms")
        if dur and self.isVisible():
            self._fade.stop()
            self._fade.setDuration(dur)
            self._fade.setStartValue(self._effect.opacity())
            self._fade.setEndValue(0.0)
            self._fade.finished.connect(self._finish)
            self._fade.start()
        else:
            self._finish()

    def _finish(self) -> None:
        self.hide()
        self.closed.emit()
        self.deleteLater()


class ToastHost(QObject):
    """Stacks toasts in the bottom-right corner of ``host`` above ``bottom_margin``."""

    MAX = 3

    def __init__(self, host: QWidget, *, bottom_margin: int = 0, right_margin: int = 24) -> None:
        super().__init__(host)
        self._host = host
        self._bottom = bottom_margin
        self._right = right_margin
        self._toasts: list[Toast] = []
        host.installEventFilter(self)

    def set_bottom_margin(self, px: int) -> None:
        self._bottom = px
        self._relayout()

    def show(self, text: str, level: str = "info", *, action_text: str = "",
             on_action: Callable[[], None] | None = None, timeout_ms: int | None = None) -> Toast:
        t = Toast(text, level, self._host, action_text=action_text, timeout_ms=timeout_ms)
        if on_action is not None:
            t.actionTriggered.connect(on_action)
        t.closed.connect(lambda tt=t: self._remove(tt))
        self._toasts.append(t)
        while len(self._toasts) > self.MAX:
            self._toasts[0].dismiss()
            self._toasts.pop(0)
        t.adjustSize()
        t.show()
        t.raise_()
        self._relayout()
        t.start()
        return t

    def toasts(self) -> list[Toast]:
        return list(self._toasts)

    def _remove(self, t: Toast) -> None:
        if t in self._toasts:
            self._toasts.remove(t)
        self._relayout()

    def _relayout(self) -> None:
        y = self._host.height() - self._bottom - 16
        for t in reversed(self._toasts):
            t.adjustSize()
            w = min(t.sizeHint().width(), 440)
            t.resize(w, t.sizeHint().height())
            y -= t.height()
            t.move(self._host.width() - self._right - w, y)
            y -= 10

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if obj is self._host and event.type() == QEvent.Type.Resize:
            self._relayout()
        return False


__all__ = ["LEVEL_ICONS", "Toast", "ToastHost"]
