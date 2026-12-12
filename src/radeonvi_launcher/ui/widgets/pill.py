# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Status pills: status colour at 14 % alpha behind status-coloured text.

Error and warning pills always carry an icon (spec 3.1: never colour alone).
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QFontMetrics, QPainter, QPainterPath
from PySide6.QtWidgets import QSizePolicy, QWidget

from radeonvi_launcher.core.types import CheckStatus
from radeonvi_launcher.ui import icons, theme
from radeonvi_launcher.ui.widgets.base import role_font

#: status -> default Lucide icon ("" = dot)
STATUS_ICONS: dict[str, str] = {
    "ready": "check",
    "ok": "check",
    "needs_action": "circle-alert",
    "warn": "circle-alert",
    "recommended": "sparkles",
    "checking": "loader-circle",
    "busy": "loader-circle",
    "info": "info",
    "error": "x",
    "err": "x",
    "optional": "",
    "unsupported": "minus",
    "muted": "",
    "accent": "",
}

#: CheckStatus -> i18n key of the pill label.
CHECK_STATUS_KEYS: dict[CheckStatus, str] = {
    CheckStatus.READY: "common.status.ready",
    CheckStatus.NEEDS_ACTION: "common.status.needs_action",
    CheckStatus.CHECKING: "common.status.checking",
    CheckStatus.OPTIONAL: "common.status.optional",
    CheckStatus.UNSUPPORTED: "common.status.unsupported",
    CheckStatus.ERROR: "common.status.error",
}


class Pill(QWidget):
    """Rounded status pill. ``status`` is any :data:`theme.STATUS_TOKENS` key."""

    PAD_X = 10
    HEIGHT = 22
    ICON = 12

    def __init__(self, text: str = "", status: str = "muted", parent: QWidget | None = None,
                 *, icon: str | None = None) -> None:
        super().__init__(parent)
        self._text = text
        self._status = status
        self._icon = icon
        self._font = role_font("pill")
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    # ----------------------------------------------------------------- api
    def text(self) -> str:
        return self._text

    def status(self) -> str:
        return self._status

    def set(self, text: str, status: str | None = None, icon: str | None = None) -> None:
        self._text = text
        if status is not None:
            self._status = status
        self._icon = icon
        self.updateGeometry()
        self.update()

    def set_check_status(self, status: CheckStatus, text: str) -> None:
        self.set(text, status.value)

    def _icon_name(self) -> str:
        return self._icon if self._icon is not None else STATUS_ICONS.get(self._status, "")

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetrics(self._font)
        w = fm.horizontalAdvance(self._text) + 2 * self.PAD_X
        w += (self.ICON + 5) if self._icon_name() else 11
        return QSize(w, self.HEIGHT)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def paintEvent(self, _e: object) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        tok = theme.status_token(self._status)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(r, r.height() / 2, r.height() / 2)
        p.fillPath(path, theme.qcolor(tok, theme.PILL_ALPHA))
        p.setPen(theme.qcolor(tok, 0.28))
        p.drawPath(path)
        x = self.PAD_X
        name = self._icon_name()
        cy = self.height() / 2
        if name:
            pm = icons.pixmap(name, tok, self.ICON, stroke_width=2.6)
            p.drawPixmap(int(x), int(cy - self.ICON / 2), pm)
            x += self.ICON + 5
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.qcolor(tok))
            p.drawEllipse(QRectF(x, cy - 3, 6, 6))
            x += 11
        p.setFont(self._font)
        p.setPen(theme.qcolor(tok))
        p.drawText(QRectF(x, 0, self.width() - x - self.PAD_X + 2, self.height()),
                   int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), self._text)


class Dot(QWidget):
    """Small status dot (status bar, dock, nav badges) with an optional halo."""

    def __init__(self, status: str = "ok", size: int = 8, parent: QWidget | None = None,
                 *, halo: bool = False) -> None:
        super().__init__(parent)
        self._status = status
        self._size = size
        self._halo = halo
        pad = 4 if halo else 0
        self.setFixedSize(size + 2 * pad, size + 2 * pad)

    def set_status(self, status: str) -> None:
        if status != self._status:
            self._status = status
            self.update()

    def status(self) -> str:
        return self._status

    def paintEvent(self, _e: object) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        tok = theme.status_token(self._status)
        c = QRectF(self.rect()).center()
        if self._halo:
            p.setBrush(theme.qcolor(tok, 0.22))
            p.drawEllipse(c, self.width() / 2, self.height() / 2)
        p.setBrush(theme.qcolor(tok))
        p.drawEllipse(c, self._size / 2, self._size / 2)


__all__ = ["CHECK_STATUS_KEYS", "STATUS_ICONS", "Dot", "Pill"]
