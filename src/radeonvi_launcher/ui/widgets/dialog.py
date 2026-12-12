# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Themed dialogs (never a raw QMessageBox).

A frameless, translucent ``QDialog`` paints the ``0 24px 64px`` shadow
around a 14 px-radius card with a title, body, an optional command preview
(root actions show the exact ``pkexec`` command) and primary / secondary /
destructive buttons.
"""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QGuiApplication, QMouseEvent, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from radeonvi_launcher.i18n import tr
from radeonvi_launcher.ui import icons, theme
from radeonvi_launcher.ui.widgets.base import button, label

SHADOW = 28  # px of window margin used for the painted shadow


class CommandPreview(QFrame):
    """Mono, selectable command box with a Copy button."""

    def __init__(self, command: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", "commandPreview")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 6, 8)
        lay.setSpacing(8)
        prompt = QLabel("$", self)
        prompt.setStyleSheet(f"color: {theme.color('brand.red')};")
        lay.addWidget(prompt, 0, Qt.AlignmentFlag.AlignTop)
        self.text = QLabel(command, self)
        self.text.setWordWrap(True)
        self.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.text, 1)
        self.copy = button("", "ghost", icon="copy", parent=self, tooltip=tr("common.action.copy"))
        self.copy.setFixedSize(30, 30)
        self.copy.setMinimumHeight(30)
        self.copy.setStyleSheet("padding: 0;")
        self.copy.clicked.connect(self._copy)
        lay.addWidget(self.copy, 0, Qt.AlignmentFlag.AlignTop)

    def command(self) -> str:
        return self.text.text()

    def set_command(self, command: str) -> None:
        self.text.setText(command)

    def _copy(self) -> None:
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(self.text.text())
        self.copy.setIcon(icons.icon("check", "ok", 16))


class Dialog(QDialog):
    """``buttons``: ``(role, text)`` with role primary/secondary/destructive/
    ghost; the clicked role is available as :meth:`clicked_role`. Primary
    and destructive accept, others reject."""

    def __init__(
        self,
        title: str,
        body: str = "",
        parent: QWidget | None = None,
        *,
        icon: str = "",
        level: str = "info",
        command: str = "",
        buttons: Sequence[tuple[str, str]] | None = None,
        width: int = 460,
    ) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setModal(True)
        self.setWindowTitle(title)
        self._clicked = ""
        self._drag: QPoint | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(SHADOW, SHADOW - 8, SHADOW, SHADOW + 8)
        self.card = QFrame(self)
        self.card.setProperty("role", "dialog")
        self.card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.card.setFixedWidth(width)
        outer.addWidget(self.card)
        lay = QVBoxLayout(self.card)
        lay.setContentsMargins(24, 22, 24, 20)
        lay.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(12)
        if icon:
            badge = QLabel(self.card)
            badge.setFixedSize(36, 36)
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            tok = theme.status_token(level)
            badge.setStyleSheet(f"background: {theme.with_alpha(tok, 0.14)}; border-radius: 18px;")
            badge.setPixmap(icons.pixmap(icon, tok, 20))
            head.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)
        self.title = label(title, "section", wrap=True, parent=self.card)
        self.title.setStyleSheet("font-size: 17px; font-weight: 700;")
        head.addWidget(self.title, 1, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(head)
        self.body = label(body, "body", wrap=True, parent=self.card)
        self.body.setStyleSheet(f"color: {theme.color('fg.secondary')};")
        self.body.setVisible(bool(body))
        lay.addWidget(self.body)
        self.content = QVBoxLayout()
        self.content.setSpacing(10)
        lay.addLayout(self.content)
        self.command_preview: CommandPreview | None = None
        if command:
            cap = label(tr("shell.dialog.command"), "eyebrow", parent=self.card)
            lay.addWidget(cap)
            self.command_preview = CommandPreview(command, self.card)
            lay.addWidget(self.command_preview)
        lay.addSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        self.buttons: dict[str, QPushButton] = {}
        if buttons is None:
            buttons = (("secondary", tr("common.action.close")),)
        for role, text in buttons:
            b = button(text, role, parent=self.card)
            b.clicked.connect(lambda _=False, r=role: self._on_button(r))
            row.addWidget(b)
            self.buttons[role] = b
        if self.buttons:
            lay.addLayout(row)
        default = self.buttons.get("primary") or self.buttons.get("destructive")
        if default is not None:
            default.setDefault(True)
            default.setFocus()

    def clicked_role(self) -> str:
        return self._clicked

    def _on_button(self, role: str) -> None:
        self._clicked = role
        if role in ("primary", "destructive"):
            self.accept()
        else:
            self.reject()

    # dragging by any non-control area
    def mousePressEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        if self._drag is not None:
            self.move(e.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, _e: QMouseEvent) -> None:  # noqa: N802
        self._drag = None

    def showEvent(self, e: object) -> None:  # noqa: N802
        parent = self.parentWidget()
        self.adjustSize()
        if parent is not None:
            g = parent.window().frameGeometry()
            self.move(g.center() - self.rect().center())

    def paintEvent(self, _e: object) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        card = QRectF(self.card.geometry())
        rad = theme.RADII["dialog"]
        y_off = theme.SIZES["dialog.shadow.y"] / 3
        steps = 14
        for i in range(steps, 0, -1):
            spread = SHADOW * i / steps
            a = 0.55 * (1 - i / steps) ** 2 / steps * 3.2
            path = QPainterPath()
            path.addRoundedRect(card.adjusted(-spread, -spread + y_off, spread, spread + y_off),
                                rad + spread, rad + spread)
            p.fillPath(path, theme.qcolor("shadow.dialog", min(1.0, a)))


def confirm(
    parent: QWidget | None,
    title: str,
    body: str,
    *,
    confirm_text: str = "",
    cancel_text: str = "",
    command: str = "",
    destructive: bool = False,
    icon: str = "",
) -> bool:
    """Modal yes/no. Root actions pass ``command`` (the exact pkexec argv)."""
    role = "destructive" if destructive else "primary"
    dlg = Dialog(
        title,
        body,
        parent,
        icon=icon or ("triangle-alert" if destructive or command else "circle-help"),
        level="err" if destructive else ("warn" if command else "info"),
        command=command,
        buttons=(("secondary", cancel_text or tr("common.action.cancel")),
                 (role, confirm_text or tr("common.action.continue"))),
    )
    return dlg.exec() == QDialog.DialogCode.Accepted


def inform(parent: QWidget | None, title: str, body: str, *, level: str = "info") -> None:
    icon = {"ok": "circle-check", "warn": "triangle-alert", "err": "circle-x"}.get(level, "info")
    Dialog(title, body, parent, icon=icon, level=level,
           buttons=(("primary", tr("common.action.ok")),)).exec()


__all__ = ["SHADOW", "CommandPreview", "Dialog", "confirm", "inform"]
