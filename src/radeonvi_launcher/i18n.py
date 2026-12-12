# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Translations: ``tr(key, **fmt)``, language selection, retranslate hooks.

Catalog layout: ``i18n/<lang>/<area>.json``. Each file is a flat JSON object
whose keys are *relative to the area*; the full key is ``"<area>.<key>"``::

    i18n/en/play.json   {"title": "RadeonVI", "dock.ready": "Ready to play"}
    tr("play.dock.ready")  -> "Ready to play"

Values are strings with ``str.format`` placeholders (``"{count} items"``) or,
for plurals, an object ``{"one": "...", "other": "..."}`` selected by the
``count`` keyword (Hungarian uses ``other`` for most counted nouns too, but
both forms must exist for parity checks).

Lookup order: current language, then English, then the key itself (and the
key is recorded in :meth:`Translator.missing`). Formatting never raises: an
unknown placeholder is left as ``{name}``.

This module never imports PySide6 at import time. The UI subscribes with
:func:`on_language_changed`, or calls :func:`qt_language_signal` (lazy Qt
import) to get a ``languageChanged(str)`` signal for ``retranslateUi`` hooks.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from radeonvi_launcher.paths import resource_dir

#: Translation areas; one owner per area (README "Ownership").
AREAS: tuple[str, ...] = (
    "common",
    "shell",
    "play",
    "setup",
    "settings",
    "launch",
    "engine",
    "caches",
    "labs",
    "console",
    "updater",
)

#: Supported UI languages, in menu order. ``auto`` follows the locale.
LANGUAGES: tuple[str, ...] = ("en", "hu")
FALLBACK = "en"
AUTO = "auto"

#: Native names for the language picker (never translated).
LANGUAGE_NAMES: Mapping[str, str] = {"en": "English", "hu": "Magyar"}

PLURAL_FORMS: tuple[str, ...] = ("one", "other")


class _SafeDict(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def detect_language(env: Mapping[str, str] | None = None) -> str:
    """Pick a supported language from ``LANGUAGE``/``LC_ALL``/``LC_MESSAGES``/``LANG``."""
    env = os.environ if env is None else env
    candidates: list[str] = []
    language = env.get("LANGUAGE", "")
    if language:
        candidates.extend(language.split(":"))
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = env.get(var, "")
        if value:
            candidates.append(value)
    for raw in candidates:
        code = raw.split(".", 1)[0].split("@", 1)[0].split("_", 1)[0].strip().lower()
        if code in ("c", "posix", ""):
            continue
        if code in LANGUAGES:
            return code
        # first real locale decides; unsupported language -> English
        return FALLBACK
    return FALLBACK


def plural_form(lang: str, count: int | float) -> str:
    """CLDR cardinal category for the supported languages (en, hu: one/other)."""
    return "one" if count == 1 else "other"


class Translator:
    """Loads catalogs from ``root`` and resolves keys for the current language."""

    def __init__(self, root: os.PathLike[str] | str | None = None, language: str = AUTO) -> None:
        self._root = Path(root) if root is not None else resource_dir("i18n")
        self._lock = threading.RLock()
        self._catalogs: dict[str, dict[str, Any]] = {}
        self._missing: set[str] = set()
        self._listeners: list[Callable[[str], None]] = []
        self._requested = AUTO
        self._language = FALLBACK
        self.set_language(language, notify=False)

    # -------------------------------------------------------------- catalogs
    @property
    def root(self) -> Path:
        return self._root

    def load_catalog(self, lang: str) -> dict[str, Any]:
        """Read every ``<area>.json`` for ``lang`` (cached). Bad files are skipped."""
        with self._lock:
            cached = self._catalogs.get(lang)
            if cached is not None:
                return cached
            catalog: dict[str, Any] = {}
            lang_dir = self._root / lang
            for area in AREAS:
                path = lang_dir / f"{area}.json"
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(data, dict):
                    continue
                for key, value in data.items():
                    if isinstance(value, (str, dict)):
                        catalog[f"{area}.{key}"] = value
            self._catalogs[lang] = catalog
            return catalog

    def reload(self) -> None:
        with self._lock:
            self._catalogs.clear()
            self._missing.clear()

    def keys(self, lang: str = FALLBACK) -> frozenset[str]:
        return frozenset(self.load_catalog(lang))

    def missing(self) -> frozenset[str]:
        """Keys looked up that exist in no catalog (for tests and --verbose)."""
        with self._lock:
            return frozenset(self._missing)

    # -------------------------------------------------------------- language
    @property
    def language(self) -> str:
        """Effective language code (``en``/``hu``)."""
        return self._language

    @property
    def requested(self) -> str:
        """What the user picked: ``auto``, ``en`` or ``hu``."""
        return self._requested

    def set_language(
        self,
        lang: str | None,
        *,
        env: Mapping[str, str] | None = None,
        notify: bool = True,
    ) -> str:
        """Select ``auto``/``en``/``hu``; returns the effective language.

        Unknown values fall back to ``auto``. Listeners run only when the
        effective language changes.
        """
        requested = (lang or AUTO).strip().lower()
        if requested not in LANGUAGES and requested != AUTO:
            requested = AUTO
        effective = detect_language(env) if requested == AUTO else requested
        with self._lock:
            changed = effective != self._language
            self._requested = requested
            self._language = effective
            listeners = list(self._listeners)
        if notify and changed:
            for cb in listeners:
                cb(effective)
        return effective

    def on_language_changed(self, callback: Callable[[str], None]) -> Callable[[], None]:
        """Register ``callback(lang)``; returns an unsubscribe function."""
        with self._lock:
            self._listeners.append(callback)

        def unsubscribe() -> None:
            with self._lock:
                if callback in self._listeners:
                    self._listeners.remove(callback)

        return unsubscribe

    # ------------------------------------------------------------ translate
    def lookup(self, key: str, lang: str | None = None) -> Any | None:
        """Raw catalog value for ``key`` (current language, then English) or None."""
        for code in dict.fromkeys((lang or self._language, FALLBACK)):
            value = self.load_catalog(code).get(key)
            if value is not None:
                return value
        return None

    def tr(self, key: str, /, **fmt: Any) -> str:
        """Translate ``key`` and format it with ``fmt``. Never raises."""
        value = self.lookup(key)
        if value is None:
            with self._lock:
                self._missing.add(key)
            return key
        if isinstance(value, dict):
            count = fmt.get("count", fmt.get("n"))
            form = plural_form(self._language, count) if isinstance(count, (int, float)) else "other"
            value = value.get(form) or value.get("other") or next(
                (v for v in value.values() if isinstance(v, str)), key
            )
        if not isinstance(value, str):
            return key
        if not fmt:
            return value
        try:
            return value.format_map(_SafeDict(fmt))
        except (ValueError, IndexError, AttributeError, KeyError):
            return value


# ---------------------------------------------------------------- module API
_default: Translator | None = None
_qt_bridge: Any = None
_default_lock = threading.Lock()


def translator() -> Translator:
    """Process-wide translator (created lazily from the bundled catalogs)."""
    global _default
    with _default_lock:
        if _default is None:
            _default = Translator()
        return _default


def install(t: Translator) -> Translator:
    """Replace the process-wide translator (tests, ``--lang``)."""
    global _default
    with _default_lock:
        _default = t
    if _qt_bridge is not None:
        t.on_language_changed(_qt_bridge.languageChanged.emit)
    return t


def tr(key: str, /, **fmt: Any) -> str:
    return translator().tr(key, **fmt)


def set_language(lang: str | None, *, env: Mapping[str, str] | None = None) -> str:
    return translator().set_language(lang, env=env)


def current_language() -> str:
    return translator().language


def on_language_changed(callback: Callable[[str], None]) -> Callable[[], None]:
    return translator().on_language_changed(callback)


def qt_language_signal() -> Any:
    """Return a QObject with ``languageChanged(str)`` wired to the translator.

    Imports PySide6 lazily; call only from GUI code after QApplication exists.
    Widgets connect ``bridge.languageChanged`` to their ``retranslate()``.
    """
    global _qt_bridge
    if _qt_bridge is not None:
        return _qt_bridge
    from PySide6.QtCore import QObject, Signal  # noqa: PLC0415 - lazy by design

    class LanguageBridge(QObject):
        languageChanged = Signal(str)

    bridge = LanguageBridge()
    on_language_changed(bridge.languageChanged.emit)
    _qt_bridge = bridge
    return bridge


__all__ = [
    "AREAS",
    "AUTO",
    "FALLBACK",
    "LANGUAGES",
    "LANGUAGE_NAMES",
    "PLURAL_FORMS",
    "Translator",
    "current_language",
    "detect_language",
    "install",
    "on_language_changed",
    "plural_form",
    "qt_language_signal",
    "set_language",
    "tr",
    "translator",
]
