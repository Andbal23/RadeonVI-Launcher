# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""About page (spec 4.9): logo, versions, links, licence, credits, disclaimer."""

from __future__ import annotations

import platform
from typing import Any

from PySide6 import __version__ as pyside_version
from PySide6.QtCore import QUrl, Qt, qVersion
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from radeonvi_launcher import ENGINE_REPO, LAUNCHER_REPO, PORTWATCH_LAB_URL, __version__
from radeonvi_launcher.core.services import Services
from radeonvi_launcher.core.types import EngineInfo, EngineMode
from radeonvi_launcher.i18n import tr
from radeonvi_launcher.ui import icons, theme
from radeonvi_launcher.ui.widgets.base import button, label
from radeonvi_launcher.ui.widgets.card import Card
from radeonvi_launcher.ui.widgets.rail import Wordmark

LINKS: tuple[tuple[str, str, str], ...] = (
    ("about.link.engine", f"https://github.com/{ENGINE_REPO}", "package"),
    ("about.link.launcher", f"https://github.com/{LAUNCHER_REPO}", "git-branch"),
    ("about.link.issues", f"https://github.com/{ENGINE_REPO}/issues", "bug"),
    ("about.link.portwatch", PORTWATCH_LAB_URL, "flask-conical"),
)


class AboutPage(QWidget):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Page")
        self.services = services
        self._engine = ""
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(18)

        head = QHBoxLayout()
        head.setSpacing(18)
        logo = QLabel(self)
        logo.setPixmap(icons.svg_pixmap(icons.asset_path("logo.svg"), 84, 84))
        head.addWidget(logo, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(6)
        col.addWidget(Wordmark(22, self))
        self.tagline = label("", "desc", wrap=True, parent=self)
        col.addWidget(self.tagline)
        self.version = label(f"v{__version__}", "mono", parent=self)
        col.addWidget(self.version)
        col.addStretch(1)
        head.addLayout(col, 1)
        root.addLayout(head)

        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(16)
        # versions
        self.versions = Card("", self, icon="info")
        self._vgrid = QGridLayout()
        self._vgrid.setHorizontalSpacing(18)
        self._vgrid.setVerticalSpacing(6)
        self.versions.body.addLayout(self._vgrid)
        self.copy_info = button("", "secondary", icon="copy", parent=self.versions)
        self.copy_info.clicked.connect(self._copy_info)
        row = QHBoxLayout()
        row.addWidget(self.copy_info)
        row.addStretch(1)
        self.versions.body.addLayout(row)
        grid.addWidget(self.versions, 0, 0)
        # links
        self.links = Card("", self, icon="link")
        self._link_buttons = []
        for key, url, ic in LINKS:
            b = button("", "link", icon=ic, parent=self.links)
            b.setToolTip(url)
            b.clicked.connect(lambda _=False, u=url: QDesktopServices.openUrl(QUrl(u)))
            self._link_buttons.append((key, b))
            self.links.add(b)
        grid.addWidget(self.links, 0, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        root.addLayout(grid)

        self.license = Card("", self, icon="book-open")
        self.license_text = label("", "desc", wrap=True, parent=self.license)
        self.license.add(self.license_text)
        root.addWidget(self.license)
        self.credits = Card("", self, icon="heart")
        self.credits_text = label("", "desc", wrap=True, parent=self.credits)
        self.credits.add(self.credits_text)
        root.addWidget(self.credits)
        self.disclaimer = label("", "caption", wrap=True, parent=self)
        root.addWidget(self.disclaimer)
        root.addStretch(1)
        self.retranslate()

    def bind_shell(self, shell: Any) -> None:
        shell.bus.engineChanged.connect(self._set_engine)

    def _set_engine(self, info: EngineInfo) -> None:
        if info.mode is EngineMode.NONE:
            self._engine = "—"
        else:
            self._engine = " · ".join(x for x in (info.tag, info.commit[:7] if info.commit else "",
                                                  info.mode.value) if x)
        self._fill_versions()

    def version_rows(self) -> list[tuple[str, str]]:
        return [
            (tr("shell.about.launcher"), __version__),
            (tr("shell.about.engine"), self._engine or "—"),
            (tr("shell.about.qt"), f"{qVersion()} / {pyside_version}"),
            (tr("shell.about.python"), platform.python_version()),
        ]

    def _fill_versions(self) -> None:
        from radeonvi_launcher.ui.widgets.base import clear_layout  # noqa: PLC0415

        clear_layout(self._vgrid)
        for r, (k, v) in enumerate(self.version_rows()):
            self._vgrid.addWidget(label(k, "caption", parent=self.versions), r, 0)
            val = label(v, "mono", selectable=True, parent=self.versions)
            self._vgrid.addWidget(val, r, 1)
        self._vgrid.setColumnStretch(1, 1)

    def _copy_info(self) -> None:
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText("\n".join(f"{k}: {v}" for k, v in self.version_rows()))

    def retranslate(self) -> None:
        self.tagline.setText(tr("shell.about.tagline"))
        self.versions.set_title(tr("shell.about.versions"))
        self.copy_info.setText(tr("shell.about.copy_info"))
        self.links.set_title(tr("shell.about.links"))
        for key, b in self._link_buttons:
            b.setText(tr(f"shell.{key}"))
        self.license.set_title(tr("shell.about.license"))
        self.license_text.setText(tr("shell.about.license.text"))
        self.credits.set_title(tr("shell.about.credits"))
        self.credits_text.setText(tr("shell.about.credits.text"))
        self.disclaimer.setText(tr("shell.about.disclaimer"))
        self._fill_versions()


def create_page(services: Services, parent: QWidget | None = None) -> QWidget:
    return AboutPage(services, parent)


__all__ = ["LINKS", "AboutPage", "create_page"]
