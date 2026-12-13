# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
#
# The LD_LIBRARY_PATH_ORIG restore and PYTHON*/QT_* stripping follow the
# _start_script() environment handling of the freaky-larp launcher
# (https://gitlab.com/freaky-larp-group/freaky-larp @ 1d40a7e,
# linux/launcher/larp_launcher.py), GPL-3.0. See THIRD_PARTY_NOTICES.md.
"""Sanitized environment for every child process (spec section 9).

When the launcher runs frozen (PyInstaller onedir inside an AppImage) its own
process environment points at bundled libraries and Python/Qt runtimes. Those
must never leak into run-linux.sh, wine, gamescope, vulkaninfo, git, cargo,
pkexec, xdg-open or a host python3. Every child is spawned with
:func:`child_env`.

Rules, in order:

1. start from the given base (default ``os.environ``);
2. ``LD_LIBRARY_PATH``: restore from ``LD_LIBRARY_PATH_ORIG`` (set by the
   PyInstaller bootloader); otherwise unset it when frozen, keep it when
   running from source;
3. drop ``PYTHONHOME``/``PYTHONPATH``/..., every ``QT_*``/``QML*``/``_PYI_*``/
   ``_MEIPASS*`` key, AppImage keys (``APPDIR``, ``APPIMAGE``, ``ARGV0``,
   ``OWD``, ``RVL_APPDIR``) and ``SSL_CERT_*`` keys the launcher set itself;
4. remove ``PATH``/``XDG_DATA_DIRS``/... entries that point inside the
   AppImage mount or the PyInstaller bundle;
5. keep ``LD_PRELOAD`` (Steam overlay, MangoHud);
6. layer the launcher overlay, then one-off overrides (``None`` unsets).

No Qt imports.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

#: Exact keys always removed from child environments.
DROP_KEYS: frozenset[str] = frozenset(
    {
        "PYTHONHOME",
        "PYTHONPATH",
        "PYTHONNOUSERSITE",
        "PYTHONEXECUTABLE",
        "PYTHONSAFEPATH",
        "LD_LIBRARY_PATH_ORIG",
        "APPDIR",
        "APPIMAGE",
        "ARGV0",
        "OWD",
        "RVL_APPDIR",
    }
)

#: Key prefixes always removed from child environments.
DROP_PREFIXES: tuple[str, ...] = ("QT_", "QML", "_PYI_", "_MEIPASS", "PYINSTALLER_")

#: Colon-separated path lists that may carry entries from the bundle.
PATH_LIST_KEYS: tuple[str, ...] = (
    "PATH",
    "XDG_DATA_DIRS",
    "XDG_CONFIG_DIRS",
    "LD_LIBRARY_PATH",
    "GST_PLUGIN_SYSTEM_PATH",
    "GST_PLUGIN_PATH",
)

#: Keys that are never touched, even if they would match a rule above.
KEEP_KEYS: frozenset[str] = frozenset({"LD_PRELOAD"})

_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# SSL_CERT_FILE / SSL_CERT_DIR (or any key) that the launcher itself exported
# into os.environ, so they can be removed again for children.
_launcher_set: set[str] = set()


def note_launcher_env(*keys: str) -> None:
    """Record keys the launcher exported into its own ``os.environ``.

    ``certs.py`` calls this if it ever sets ``SSL_CERT_FILE``/``SSL_CERT_DIR``;
    :func:`child_env` then strips those keys so children see the host values.
    """
    _launcher_set.update(keys)


def forget_launcher_env(*keys: str) -> None:
    """Undo :func:`note_launcher_env` (mainly for tests)."""
    if not keys:
        _launcher_set.clear()
    else:
        _launcher_set.difference_update(keys)


def is_frozen(env: Mapping[str, str] | None = None) -> bool:
    """True when running from a PyInstaller bundle or an AppImage."""
    env = os.environ if env is None else env
    return bool(
        getattr(sys, "frozen", False)
        or hasattr(sys, "_MEIPASS")
        or env.get("APPIMAGE")
        or env.get("RVL_APPDIR")
    )


def bundle_roots(env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Directories that belong to the running bundle (AppImage mount, _MEIPASS)."""
    env = os.environ if env is None else env
    roots: list[str] = []
    for key in ("RVL_APPDIR", "APPDIR"):
        value = env.get(key)
        if value and os.path.isabs(value):
            roots.append(os.path.normpath(value))
    meipass = getattr(sys, "_MEIPASS", None)
    if isinstance(meipass, str) and meipass:
        roots.append(os.path.normpath(meipass))
    # dedupe, keep order
    return tuple(dict.fromkeys(roots))


def is_valid_key(key: str) -> bool:
    """POSIX-ish env var name check (letters, digits, underscore; no leading digit)."""
    return bool(_KEY_RE.match(key))


def _inside(entry: str, roots: Iterable[str]) -> bool:
    norm = os.path.normpath(entry)
    for root in roots:
        if norm == root or norm.startswith(root.rstrip("/") + "/"):
            return True
    return False


def _clean_path_list(value: str, roots: tuple[str, ...]) -> str:
    parts = [p for p in value.split(":") if p and not _inside(p, roots)]
    return ":".join(dict.fromkeys(parts))


def _should_drop(key: str) -> bool:
    if key in KEEP_KEYS:
        return False
    if key in DROP_KEYS or key in _launcher_set:
        return True
    return key.startswith(DROP_PREFIXES)


def child_env(
    overlay: Mapping[str, str | None] | None = None,
    overrides: Mapping[str, str | None] | None = None,
    *,
    base: Mapping[str, str] | None = None,
    frozen: bool | None = None,
) -> dict[str, str]:
    """Return a sanitized environment dict for a child process.

    ``overlay`` is the launcher-managed env (``GAME_DIR``, ``PROTON_DIR``,
    ``VKD3D_DLL_DIR``, ``VODKA_RUNTIME_DIR``, ``VODKA_EXE``, ...).
    ``overrides`` are one-off user ``KEY=VALUE`` values and win over the
    overlay. A ``None`` value removes the key.

    ``base`` defaults to ``os.environ``; ``frozen`` defaults to
    :func:`is_frozen` of the base env. Both are parameters for tests.
    """
    src = dict(os.environ if base is None else base)
    if frozen is None:
        frozen = is_frozen(src)
    roots = bundle_roots(src)

    orig_ld = src.get("LD_LIBRARY_PATH_ORIG")
    env: dict[str, str] = {k: v for k, v in src.items() if not _should_drop(k)}

    if orig_ld is not None:
        if frozen:
            # A restart from <= 0.1.4 can leave an earlier AppImage in
            # PyInstaller's saved path. Its mount differs from APPDIR.
            orig_ld = ":".join(
                entry for entry in orig_ld.split(":")
                if not os.path.normpath(entry).endswith("/usr/bin/radeonvi-launcher/_internal")
            )
        if orig_ld:
            env["LD_LIBRARY_PATH"] = orig_ld
        else:
            env.pop("LD_LIBRARY_PATH", None)
    elif frozen:
        env.pop("LD_LIBRARY_PATH", None)

    if roots:
        for key in PATH_LIST_KEYS:
            if key in env:
                cleaned = _clean_path_list(env[key], roots)
                if cleaned:
                    env[key] = cleaned
                else:
                    env.pop(key, None)

    for layer in (overlay, overrides):
        if not layer:
            continue
        for key, value in layer.items():
            if not is_valid_key(key):
                raise ValueError(f"invalid environment variable name: {key!r}")
            if value is None:
                env.pop(key, None)
                continue
            value = str(value)
            if "\x00" in value:
                raise ValueError(f"NUL byte in value of {key}")
            env[key] = value
    return env


@dataclass(frozen=True)
class EnvDiff:
    """Difference between two environments (for ``--dry-run`` and diagnostics)."""

    added: tuple[tuple[str, str], ...]
    changed: tuple[tuple[str, str, str], ...]  # (key, old, new)
    removed: tuple[str, ...]

    @property
    def empty(self) -> bool:
        return not (self.added or self.changed or self.removed)


def diff_env(before: Mapping[str, str], after: Mapping[str, str]) -> EnvDiff:
    """Sorted key-level diff of two environment mappings."""
    added = tuple(sorted((k, after[k]) for k in after.keys() - before.keys()))
    removed = tuple(sorted(before.keys() - after.keys()))
    changed = tuple(
        sorted((k, before[k], after[k]) for k in before.keys() & after.keys() if before[k] != after[k])
    )
    return EnvDiff(added=added, changed=changed, removed=removed)


__all__ = [
    "DROP_KEYS",
    "DROP_PREFIXES",
    "KEEP_KEYS",
    "PATH_LIST_KEYS",
    "EnvDiff",
    "bundle_roots",
    "child_env",
    "diff_env",
    "forget_launcher_env",
    "is_frozen",
    "is_valid_key",
    "note_launcher_env",
]
