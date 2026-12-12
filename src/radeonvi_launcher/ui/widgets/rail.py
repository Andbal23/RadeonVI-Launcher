# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Left navigation rail (224 px): brand header, grouped nav items with
badges, and a footer with About and the language switch (spec 3.5)."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QFontMetrics, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from radeonvi_launcher.i18n import tr
from radeonvi_launcher.ui import icons, theme
from radeonvi_launcher.ui.widgets.base import display_font, label, role_font


class Wordmark(QWidget):
    """"RADEON" in fg.primary + "VI" in brand.red, 15/800, 0.18em tracking."""

    def __init__(self, px: float = 15, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._font = display_font(px, 800, theme.TYPE["wordmark"].letter_spacing_em)
        fm = QFontMetrics(self._font)
        self.setFixedSize(fm.horizontalAdvance("RADEONVI") + 2, fm.height())

    def paintEvent(self, _e: object) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.setFont(self._font)
        fm = p.fontMetrics()
        y = fm.ascent()
        p.setPen(theme.qcolor("fg.primary"))
        p.drawText(0, y, "RADEON")
        p.setPen(theme.qcolor("brand.red"))
        p.drawText(fm.horizontalAdvance("RADEON"), y, "VI")


class Logo(QLabel):
    def __init__(self, size: int = 30, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.setPixmap(icons.svg_pixmap(icons.asset_path("logo.svg"), size, size))


class NavItem(QAbstractButton):
    """Rail item: icon + label + badge. Active: ``bg.surface`` fill and a
    3 px brand-red bar inset 8 px (spec 3.5)."""

    def __init__(self, page_id: str, icon: str, text: str, parent: QWidget | None = None,
                 *, compact: bool = False) -> None:
        super().__init__(parent)
        self.page_id = page_id
        self._icon = icon
        self._active = False
        self._hover = False
        self._badge: tuple[str, str] | None = None  # (text, status); text "" = dot
        self._compact = compact
        self.setText(text)
        self.setCheckable(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setFixedHeight(int(theme.SIZES["nav.item.h"]) + (0 if compact else 2))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._font = role_font("button")
        self.setAccessibleName(text)

    def set_active(self, active: bool) -> None:
        if active != self._active:
            self._active = active
            self.update()

    def is_active(self) -> bool:
        return self._active

    def set_badge(self, text: str | None, status: str = "warn") -> None:
        """``None`` clears; ``""`` shows a dot; otherwise a count chip."""
        self._badge = None if text is None else (text, status)
        self.update()

    def badge(self) -> tuple[str, str] | None:
        return self._badge

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(200, self.height())

    def enterEvent(self, e: object) -> None:  # noqa: N802
        self._hover = True
        self.update()

    def leaveEvent(self, e: object) -> None:  # noqa: N802
        self._hover = False
        self.update()

    def paintEvent(self, _e: object) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0, 1, 0, -1)
        rad = theme.RADII["control"]
        if self._active or self._hover:
            path = QPainterPath()
            path.addRoundedRect(r, rad, rad)
            p.fillPath(path, theme.qcolor("bg.surface" if self._active else "bg.control"))
        if self._active:
            inset = theme.SIZES["nav.bar.inset"]
            bw = theme.SIZES["nav.bar.w"]
            bar = QRectF(r.left(), r.top() + inset, bw, r.height() - 2 * inset)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.qcolor("brand.red"))
            p.drawRoundedRect(bar, bw / 2, bw / 2)
        if self.hasFocus():
            p.setPen(theme.qcolor("brand.red", 0.7))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), rad, rad)
        tok = "fg.primary" if (self._active or self._hover) else "fg.secondary"
        ic_tok = "brand.red" if self._active else ("fg.primary" if self._hover else "fg.muted")
        x = 14
        p.drawPixmap(x, int(r.center().y() - 9), icons.pixmap(self._icon, ic_tok, 18))
        x += 18 + 12
        right = r.right() - 10
        if self._badge is not None:
            text, status = self._badge
            tok_b = theme.status_token(status)
            if text:
                bf = role_font("chip")
                bf.setWeight(bf.Weight.Bold)
                fm = QFontMetrics(bf)
                bw_ = max(20, fm.horizontalAdvance(text) + 12)
                br = QRectF(right - bw_, r.center().y() - 9, bw_, 18)
                path = QPainterPath()
                path.addRoundedRect(br, 9, 9)
                p.fillPath(path, theme.qcolor(tok_b, 0.18))
                p.setPen(theme.qcolor(tok_b))
                p.setFont(bf)
                p.drawText(br, int(Qt.AlignmentFlag.AlignCenter), text)
                right = br.left() - 6
            else:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(theme.qcolor(tok_b, 0.25))
                p.drawEllipse(QRectF(right - 12, r.center().y() - 6, 12, 12))
                p.setBrush(theme.qcolor(tok_b))
                p.drawEllipse(QRectF(right - 9, r.center().y() - 3, 6, 6))
                right -= 18
        p.setFont(self._font)
        p.setPen(theme.qcolor(tok))
        text = QFontMetrics(self._font).elidedText(self.text(), Qt.TextElideMode.ElideRight, int(right - x))
        p.drawText(QRectF(x, r.top(), right - x, r.height()),
                   int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text)


class Rail(QFrame):
    """Signals ``pageRequested(str)``, ``languageRequested(str)``."""

    pageRequested = Signal(str)
    languageRequested = Signal(str)

    def __init__(self, pages: Sequence[object], groups: Sequence[tuple[str, str | None]],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", "rail")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(int(theme.SIZES["rail.w"]))
        self._items: dict[str, NavItem] = {}
        self._group_labels: dict[str, QLabel] = {}
        self._pages = list(pages)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 18, 12, 14)
        lay.setSpacing(2)

        # ---- header
        head = QHBoxLayout()
        head.setContentsMargins(6, 0, 0, 0)
        head.setSpacing(10)
        head.addWidget(Logo(32, self))
        col = QVBoxLayout()
        col.setSpacing(3)
        self.wordmark = Wordmark(15, self)
        col.addWidget(self.wordmark)
        self.version_label = label("", "caption", parent=self)
        self.version_label.setFont(theme.font("mono"))
        self.version_label.setStyleSheet(f"font-size: 11px; color: {theme.color('fg.muted')};")
        col.addWidget(self.version_label)
        head.addLayout(col, 1)
        lay.addLayout(head)
        lay.addSpacing(22)

        # ---- groups
        by_group: dict[str, list[object]] = {}
        for spec in self._pages:
            by_group.setdefault(getattr(spec, "group", "main"), []).append(spec)
        footer: list[object] = []
        for gid, header_key in groups:
            if gid == "hidden":
                continue
            specs = by_group.get(gid, [])
            if not specs:
                continue
            if gid == "footer":
                footer = specs
                continue
            if header_key:
                lay.addSpacing(14)
                gl = label(tr(header_key), "eyebrow", parent=self)
                gl.setContentsMargins(14, 0, 0, 4)
                self._group_labels[header_key] = gl
                lay.addWidget(gl)
            for spec in specs:
                lay.addWidget(self._make_item(spec))
        lay.addStretch(1)

        # ---- footer: About + language
        sep = QFrame(self)
        sep.setProperty("role", "divider")
        lay.addWidget(sep)
        lay.addSpacing(6)
        for spec in footer:
            lay.addWidget(self._make_item(spec, compact=True))
        self.language_item = NavItem("__language__", "languages", "", self, compact=True)
        self.language_item.clicked.connect(self._cycle_language)
        lay.addWidget(self.language_item)
        self._language = "auto"
        self.retranslate()

    def _make_item(self, spec: object, compact: bool = False) -> NavItem:
        pid = getattr(spec, "id")
        item = NavItem(pid, getattr(spec, "icon"), tr(getattr(spec, "title_key")), self, compact=compact)
        shortcut = getattr(spec, "shortcut", "")
        if shortcut:
            item.setToolTip(shortcut)
        item.clicked.connect(lambda _=False, p=pid: self.pageRequested.emit(p))
        self._items[pid] = item
        return item

    # --------------------------------------------------------------- api
    def item(self, page_id: str) -> NavItem:
        return self._items[page_id]

    def items(self) -> dict[str, NavItem]:
        return dict(self._items)

    def set_active(self, page_id: str) -> None:
        for pid, it in self._items.items():
            it.set_active(pid == page_id)

    def set_badge(self, page_id: str, text: str | None, status: str = "warn") -> None:
        if page_id in self._items:
            self._items[page_id].set_badge(text, status)

    def set_versions(self, launcher: str, engine: str = "") -> None:
        text = f"v{launcher}"
        if engine:
            text += f" · {tr('shell.rail.engine')} {engine}"
        self.version_label.setText(text)

    def set_language(self, code: str) -> None:
        self._language = code
        self.retranslate()

    def _cycle_language(self) -> None:
        order = ["auto", "en", "hu"]
        nxt = order[(order.index(self._language) + 1) % len(order)] if self._language in order else "auto"
        self.languageRequested.emit(nxt)

    def retranslate(self) -> None:
        for spec in self._pages:
            pid = getattr(spec, "id")
            if pid in self._items:
                self._items[pid].setText(tr(getattr(spec, "title_key")))
                self._items[pid].setAccessibleName(self._items[pid].text())
                self._items[pid].update()
        for key, gl in self._group_labels.items():
            gl.setText(tr(key))
        lang_name = tr(f"shell.language.{self._language}")
        self.language_item.setText(f"{tr('shell.rail.language')}: {lang_name}")
        self.language_item.update()


__all__ = ["Logo", "NavItem", "Rail", "Wordmark"]
