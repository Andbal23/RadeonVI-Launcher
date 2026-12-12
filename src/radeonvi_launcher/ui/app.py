# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Qt application setup, fonts, theme, single-instance lock, and GUI selftest."""

from __future__ import annotations

import argparse
import hashlib
import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from PySide6.QtCore import QByteArray, QCoreApplication, QTimer, Qt
from PySide6.QtGui import QFontDatabase, QGuiApplication
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication

from radeonvi_launcher import APP_ID, APP_NAME, APP_SLUG, __version__, i18n
from radeonvi_launcher.core.logtail import setup_launcher_logging
from radeonvi_launcher.core.services import Services
from radeonvi_launcher.paths import Paths, resource_dir
from radeonvi_launcher.ui import icons, theme
from radeonvi_launcher.ui.mainwindow import MainWindow
from radeonvi_launcher.ui.pages import PAGES

log = logging.getLogger(__name__)

_FONTS_LOADED = False


def load_fonts() -> int:
    """Register bundled Archivo and JetBrains Mono TTFs; returns loaded count."""
    global _FONTS_LOADED  # noqa: PLW0603
    if _FONTS_LOADED:
        return 0
    fonts_dir = resource_dir("assets") / "fonts"
    loaded = 0
    if fonts_dir.is_dir():
        for ttf in sorted(fonts_dir.glob("*.ttf")):
            if QFontDatabase.addApplicationFont(str(ttf)) >= 0:
                loaded += 1
    _FONTS_LOADED = True
    return loaded


def create_app(argv: Sequence[str] | None = None) -> QApplication:
    """Create or reuse ``QApplication``, apply RadeonVI Ember theme and fonts."""
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        app = QApplication(list(argv) if argv is not None else sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setDesktopFileName(APP_ID)
    app.setOrganizationName("RadeonVI")
    load_fonts()
    theme.apply(app)
    app.setFont(theme.font("body"))
    app.setWindowIcon(icons.app_icon())
    return app


def instance_socket_name(paths: Paths) -> str:
    """Per-user single-instance socket name."""
    digest = hashlib.sha1(str(paths.config_dir).encode("utf-8")).hexdigest()[:12]
    return f"{APP_SLUG}-{digest}"


class SingleInstance:
    """QLocalServer single-instance guard (spec 3.5)."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.server: QLocalServer | None = None

    def try_notify_existing(self, payload: bytes = b"raise\n", timeout_ms: int = 250) -> bool:
        sock = QLocalSocket()
        sock.connectToServer(self.name)
        if not sock.waitForConnected(timeout_ms):
            return False
        sock.write(QByteArray(payload))
        sock.flush()
        sock.waitForBytesWritten(timeout_ms)
        sock.disconnectFromServer()
        return True

    def listen(self, on_activate: Any) -> bool:
        server = QLocalServer()
        if not server.listen(self.name):
            QLocalServer.removeServer(self.name)
            if not server.listen(self.name):
                return False

        def _incoming() -> None:
            while server.hasPendingConnections():
                conn = server.nextPendingConnection()
                if conn is not None:
                    conn.waitForReadyRead(100)
                    conn.close()
                    conn.deleteLater()
            on_activate()

        server.newConnection.connect(_incoming)
        self.server = server
        return True

    def close(self) -> None:
        if self.server is not None:
            self.server.close()
            self.server = None


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    p.add_argument("--widget-gallery", action="store_true")
    p.add_argument("--page", default=None)
    p.add_argument("--lang", choices=("auto", "en", "hu"), default=None)
    p.add_argument("--verbose", "-v", action="store_true")
    return p


def _raise_window(win: MainWindow) -> None:
    if win.isMinimized():
        win.showNormal()
    win.show()
    win.raise_()
    win.activateWindow()


def selftest(*, screens_dir: Path | str | None = None) -> int:
    """Offscreen/xvfb GUI smoke check: build MainWindow and visit every page."""
    app = create_app(["radeonvi-launcher", "--selftest"])
    services = Services.fake()
    win = MainWindow(services, autostart=False)
    win.resize(1280, 800)
    win.show()
    out_dir: Path | None = None
    raw_dir = screens_dir or os.environ.get("RVL_SELFTEST_SCREENS", "")
    if raw_dir:
        out_dir = Path(raw_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
    for spec in PAGES:
        win.navigate(spec.id, animate=False)
        for _ in range(3):
            QCoreApplication.processEvents()
        if out_dir is not None:
            win.grab().save(str(out_dir / f"{spec.id}.png"))
    win.close()
    QCoreApplication.processEvents()
    _ = app  # keep alive until after close
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    args, _unknown = _build_arg_parser().parse_known_args(raw)

    if args.widget_gallery:
        app = create_app(["radeonvi-launcher", *raw])
        from radeonvi_launcher.ui.widgets.gallery import WidgetGallery  # noqa: PLC0415

        gallery = WidgetGallery()
        gallery.show()
        return int(app.exec())

    paths = Paths.from_env()
    paths.ensure()
    setup_launcher_logging(paths, verbose=args.verbose)

    app = create_app(["radeonvi-launcher", *raw])
    single = SingleInstance(instance_socket_name(paths))
    if single.try_notify_existing():
        return 0

    services = Services.create(paths, allow_fakes=True)
    lang_pref = args.lang or str(services.config.get("language", "auto") or "auto")
    i18n.set_language(lang_pref)

    win = MainWindow(services, start_page=args.page)
    single.listen(lambda: QTimer.singleShot(0, lambda: _raise_window(win)))

    # Set initial language/DPI sanity cleanly on Wayland/X11
    QGuiApplication.setApplicationDisplayName(APP_NAME)
    win.show()
    try:
        return int(app.exec())
    finally:
        single.close()


__all__ = [
    "SingleInstance",
    "create_app",
    "instance_socket_name",
    "load_fonts",
    "main",
    "selftest",
]
