# -*- mode: python ; coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
#
# PyInstaller spec for the RadeonVI Launcher onedir bundle (spec section 12).
# The exclude/prune lists follow the patterns of freaky-larp's
# linux/appimage/build.sh (https://gitlab.com/freaky-larp-group/freaky-larp
# @ 1d40a7e), GPL-3.0. See THIRD_PARTY_NOTICES.md.
#
# Run from the repository root (inner-build.sh does this):
#   pyinstaller --noconfirm --clean --distpath DIST --workpath WORK packaging/radeonvi-launcher.spec
# No UPX. Qt plugins and translations are pruned here; unused Qt shared
# libraries are pruned afterwards by inner-build.sh (DT_NEEDED fixed point).

import os
import re
from pathlib import Path


REPO = Path(SPECPATH).resolve().parent  # noqa: F821 - injected by PyInstaller
SRC = REPO / "src"
PKG = SRC / "radeonvi_launcher"


def _src_uses(module: str) -> bool:
    """True if any launcher source file imports ``PySide6.<module>``."""
    pattern = re.compile(rf"\bPySide6\.{module}\b|from PySide6 import[^\n]*\b{module}\b")
    for path in PKG.rglob("*.py"):
        try:
            if pattern.search(path.read_text(encoding="utf-8")):
                return True
        except OSError:
            continue
    return False


# QtNetwork is excluded unless the UI uses it (e.g. QLocalServer single instance).
EXCLUDED_QT = [
    "QtQml", "QtQuick", "QtQuickWidgets", "QtQuickControls2", "QtQuick3D",
    "QtWebEngineCore", "QtWebEngineWidgets", "QtWebEngineQuick", "QtWebChannel", "QtWebSockets",
    "Qt3DCore", "Qt3DRender", "Qt3DInput", "Qt3DLogic", "Qt3DAnimation", "Qt3DExtras",
    "QtMultimedia", "QtMultimediaWidgets", "QtPdf", "QtPdfWidgets", "QtSql", "QtTest",
    "QtBluetooth", "QtCharts", "QtDataVisualization", "QtDesigner", "QtOpenGLWidgets",
    "QtXml", "QtHelp", "QtUiTools", "QtConcurrent", "QtPositioning", "QtLocation",
    "QtRemoteObjects", "QtSensors", "QtSerialPort", "QtSerialBus", "QtNfc",
    "QtSpatialAudio", "QtTextToSpeech", "QtHttpServer", "QtScxml", "QtStateMachine",
    "QtVirtualKeyboard", "QtGraphs", "QtPrintSupport",
]
if not _src_uses("QtNetwork"):
    EXCLUDED_QT.append("QtNetwork")
EXCLUDES = [f"PySide6.{m}" for m in EXCLUDED_QT] + [
    "tkinter", "_tkinter", "turtle", "turtledemo", "idlelib", "lib2to3", "pydoc_data",
    "test", "distutils", "setuptools", "pip", "pytest", "_pytest",
]

# Qt plugins kept per category ("*" = whole category). Everything else goes.
KEEP_PLUGINS = {
    "platforms": {"libqxcb.so", "libqwayland.so", "libqwayland-generic.so", "libqwayland-egl.so",
                  "libqoffscreen.so"},
    "platformthemes": {"libqxdgdesktopportal.so"},
    "platforminputcontexts": {"libcomposeplatforminputcontextplugin.so",
                              "libibusplatforminputcontextplugin.so"},
    "imageformats": {"libqsvg.so", "libqjpeg.so", "libqpng.so"},
    "iconengines": {"libqsvgicon.so"},
    "wayland-shell-integration": "*",
    "wayland-decoration-client": "*",
    "wayland-graphics-integration-client": "*",
    "xcbglintegrations": "*",
}
KEEP_TRANSLATIONS = {"qtbase_en.qm", "qtbase_hu.qm"}
_PLUGIN_RE = re.compile(r"(?:^|/)PySide6/Qt/plugins/(?P<cat>[^/]+)/(?P<name>[^/]+)$")
_TRANSL_RE = re.compile(r"(?:^|/)PySide6/Qt/translations/(?P<name>[^/]+)$")
_DROP_DIRS = ("PySide6/Qt/qml/", "PySide6/Qt/resources/", "PySide6/Qt/libexec/",
              "PySide6/Qt/metatypes/", "PySide6/include/", "PySide6/typesystems/",
              "PySide6/glue/", "PySide6/scripts/", "PySide6/examples/")


def keep_entry(dest: str) -> bool:
    dest = dest.replace(os.sep, "/")
    if any(part in dest for part in _DROP_DIRS):
        return False
    m = _PLUGIN_RE.search(dest)
    if m:
        allowed = KEEP_PLUGINS.get(m.group("cat"))
        return allowed == "*" or (allowed is not None and m.group("name") in allowed)
    m = _TRANSL_RE.search(dest)
    if m:
        return m.group("name") in KEEP_TRANSLATIONS
    return True


def prune(toc):
    return [entry for entry in toc if keep_entry(entry[0])]


# Services and pages are selected by module name at runtime. Collect from
# the source tree before PyInstaller's Analysis sets up its search path.
hiddenimports = [
    ".".join(path.relative_to(SRC).with_suffix("").parts)
    for path in sorted(PKG.rglob("*.py")) if path.name != "__init__.py"
]
hiddenimports += ["PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets", "PySide6.QtSvg"]

datas = []
for sub in ("i18n", "assets"):
    folder = PKG / sub
    if folder.is_dir():
        datas.append((str(folder), f"radeonvi_launcher/{sub}"))

a = Analysis(  # noqa: F821
    [str(REPO / "packaging" / "pyi_entry.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=0,
)
# PyInstaller's generic Qt hook imports QtCore even for --play and --check.
# This Linux-only bundle locates Qt plugins in pyi_entry without loading Qt.
a.scripts = [entry for entry in a.scripts if entry[0] != "pyi_rth_pyside6"]
a.binaries = prune(a.binaries)
a.datas = prune(a.datas)

pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="radeonvi-launcher",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="radeonvi-launcher",
)
