# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""RadeonVI Launcher: desktop launcher for the RadeonVI engine on Linux/AMD.

This module must stay import-cheap: it never imports PySide6 so headless
commands (``--play``, ``--check``, ...) start fast and work without Qt.
"""

from __future__ import annotations

from pathlib import Path

APP_NAME = "RadeonVI Launcher"
#: Slug used for XDG directories, the binary name and log prefixes.
APP_SLUG = "radeonvi-launcher"
#: Reverse-DNS id used for the .desktop file, metainfo and Qt desktopFileName.
APP_ID = "io.github.andbal23.RadeonVILauncher"
#: GitHub coordinates.
LAUNCHER_REPO = "Andbal23/RadeonVI-Launcher"
ENGINE_REPO = "Andbal23/RadeonVI"
#: Public PortWatch lab (not the MiniXS playability portal).
PORTWATCH_LAB_URL = "https://portwatch-vi.xyz/lab/"


def _read_version() -> str:
    try:
        from radeonvi_launcher._version import VERSION  # generated at build time

        return str(VERSION)
    except ImportError:
        pass
    # Source checkout: <repo>/src/radeonvi_launcher/__init__.py -> <repo>/VERSION
    candidate = Path(__file__).resolve().parent.parent.parent / "VERSION"
    try:
        text = candidate.read_text(encoding="utf-8").strip()
    except OSError:
        return "0.0.0+unknown"
    return text or "0.0.0+unknown"


__version__ = _read_version()

__all__ = [
    "APP_ID",
    "APP_NAME",
    "APP_SLUG",
    "ENGINE_REPO",
    "LAUNCHER_REPO",
    "PORTWATCH_LAB_URL",
    "__version__",
]
