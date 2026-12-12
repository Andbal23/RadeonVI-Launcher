# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""The engine's per-title ``settings.ini``: section-aware, lossless round trip.

Format (engine ``crates/larp-hle/src/settings/file.rs``): ``key = value``
lines under ``[picture]`` / ``[untested]`` headers, ``;`` or ``#`` comments,
an inline comment cut at the first ``;`` or ``#`` of the value. The engine
finds a key in any section (the last line of a key wins) and its own writer
replaces that one line, or appends a new key at the end of its section.
Values are ``default`` (the title's/layer's own value), one of the option's
choice texts (any case) or a number equal to a choice's value.

This module mirrors that behaviour exactly and keeps everything else of the
file: comments, blank lines, unknown keys, CRLF line ends, a UTF-8 BOM and a
missing final newline. Legacy flat files (no section headers, as older
launchers wrote) are read the same way and can be migrated into sections.

Write policy. The file lives beside the game's saves, inside
``Paths.saves_dir``, which the launcher treats as read-only. Writes are
therefore OFF unless :data:`WRITES_ENABLED` is switched on by a reviewed
change (or a caller passes ``enabled=True``, which only tests do). While off,
the Settings page applies the options that have an engine environment
variable through linux.env (the variable wins over the file, as the engine
documents) and shows the others read-only ("change it in the F10 menu").
When on, a write is still refused while the game runs (the game's F10 menu
owns the file then), never creates the directory, re-reads the file and
applies only the changed keys on top of what is there, keeps one
``settings.ini.bak-<UTC>`` per session and passes
:meth:`Paths.assert_writable` with an allow-list of exactly those files.

No Qt imports.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from radeonvi_launcher.core.linuxenv import atomic_write_text
from radeonvi_launcher.paths import Paths, utc_stamp

#: Reviewed switch for writing settings.ini (inside the protected data dir).
#: Decision pending with the lead/user; keep False until approved.
WRITES_ENABLED = False

SECTION_PICTURE = "picture"
SECTION_UNTESTED = "untested"
SECTIONS: tuple[str, ...] = (SECTION_PICTURE, SECTION_UNTESTED)
DEFAULT = "default"

BOM = "﻿"


class SettingsIniWriteBlocked(PermissionError):
    """A write to settings.ini was refused; ``reason`` is an i18n key."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def writes_enabled() -> bool:
    return bool(WRITES_ENABLED)


@dataclass(frozen=True)
class IniEntry:
    lineno: int  # 1-based
    section: str  # "" before the first header
    key: str
    value: str  # trimmed, inline comment removed

    def __repr__(self) -> str:
        return f"IniEntry(lineno={self.lineno}, section={self.section!r}, key={self.key!r})"


def _entry(line: str) -> tuple[str, str] | None:
    """``(key, value)`` of a ``key = value`` line, as the engine reads it."""
    t = line.strip()
    if not t or t[0] in ";#[":
        return None
    if "=" not in t:
        return None
    key, value = t.split("=", 1)
    for i, ch in enumerate(value):
        if ch in ";#":
            value = value[:i]
            break
    return key.strip(), value.strip()


def _header(line: str) -> str | None:
    t = line.strip()
    if t.startswith("[") and t.endswith("]") and len(t) >= 2:
        return t[1:-1].strip()
    return None


def _validate(key: str, value: str) -> None:
    for name, text in (("key", key), ("value", value)):
        if not isinstance(text, str):
            raise ValueError(f"settings.ini {name} must be a string")
        if any(c in text for c in "\r\n\x00"):
            raise ValueError(f"settings.ini {name} contains a line break or NUL")
    if not key or "=" in key or key[0] in ";#[" or key != key.strip():
        raise ValueError(f"invalid settings.ini key: {key!r}")
    if value != value.strip() or ";" in value or "#" in value:
        raise ValueError(f"settings.ini value of {key} cannot hold ';', '#' or edge spaces")


class SettingsIni:
    """A settings.ini kept as its lines, edited one line at a time."""

    def __init__(
        self,
        lines: Iterable[str] = (),
        *,
        eol: str = "\n",
        bom: bool = False,
        trailing_newline: bool = True,
        exists: bool = True,
    ) -> None:
        self._lines: list[str] = list(lines)
        self.eol = eol
        self.bom = bom
        self.trailing_newline = trailing_newline
        #: False when loaded from a missing file.
        self.exists = exists

    # ---------------------------------------------------------------- parse
    @classmethod
    def parse(cls, text: str | bytes) -> SettingsIni:
        if isinstance(text, bytes):
            text = text.decode("utf-8", errors="surrogateescape")
        bom = text.startswith(BOM)
        if bom:
            text = text[1:]
        crlf = text.count("\r\n")
        lf = text.count("\n") - crlf
        eol = "\r\n" if crlf > lf else "\n"
        norm = text.replace("\r\n", "\n")
        trailing = norm.endswith("\n")
        lines = norm.split("\n")
        if trailing:
            lines.pop()
        if norm == "":
            lines = []
            trailing = True
        return cls(lines, eol=eol, bom=bom, trailing_newline=trailing)

    @classmethod
    def load(cls, path: os.PathLike[str] | str) -> SettingsIni:
        """Read ``path`` (read-only). A missing file gives an empty document."""
        try:
            data = Path(path).read_bytes()
        except FileNotFoundError:
            return cls(exists=False)
        return cls.parse(data)

    def __repr__(self) -> str:
        return f"SettingsIni(lines={len(self._lines)}, entries={len(self.entries())}, eol={self.eol!r})"

    @property
    def lines(self) -> tuple[str, ...]:
        return tuple(self._lines)

    # ----------------------------------------------------------------- read
    def entries(self) -> list[IniEntry]:
        out: list[IniEntry] = []
        section = ""
        for i, line in enumerate(self._lines):
            head = _header(line)
            if head is not None:
                section = head
                continue
            kv = _entry(line)
            if kv is not None:
                out.append(IniEntry(i + 1, section, kv[0], kv[1]))
        return out

    def values(self) -> dict[str, str]:
        """Key -> value; the last line of a key wins (engine behaviour)."""
        out: dict[str, str] = {}
        for e in self.entries():
            out[e.key] = e.value
        return out

    def get(self, key: str, default: str | None = None) -> str | None:
        return self.values().get(key, default)

    def sections(self) -> tuple[str, ...]:
        seen: list[str] = []
        for line in self._lines:
            head = _header(line)
            if head is not None and head not in seen:
                seen.append(head)
        return tuple(seen)

    def is_legacy_flat(self) -> bool:
        """True for a file with entries but no section header."""
        return bool(self.entries()) and not self.sections()

    def stray_lines(self) -> tuple[int, ...]:
        """Lines that are neither entries, comments, blank nor headers."""
        out = []
        for i, line in enumerate(self._lines):
            t = line.strip()
            plain = not t or t[0] in ";#" or (t.startswith("[") and t.endswith("]"))
            if not plain and _entry(line) is None:
                out.append(i + 1)
        return tuple(out)

    def duplicates(self) -> dict[str, tuple[int, ...]]:
        lines: dict[str, list[int]] = {}
        for e in self.entries():
            lines.setdefault(e.key, []).append(e.lineno)
        return {k: tuple(v) for k, v in lines.items() if len(v) > 1}

    # ----------------------------------------------------------------- edit
    def set(self, key: str, value: str, section: str = SECTION_PICTURE) -> None:
        """Engine ``File::set``: replace the key's last line, or append it at
        the end of ``section`` (creating the section at the end of the file)."""
        _validate(key, value)
        line = f"{key} = {value}"
        for i in range(len(self._lines) - 1, -1, -1):
            kv = _entry(self._lines[i])
            if kv is not None and kv[0] == key:
                self._lines[i] = line
                return
        header = f"[{section}]"
        start = next((i for i, ln in enumerate(self._lines) if ln.strip() == header), None)
        if start is None:
            if self._lines:
                self._lines.append("")
            self._lines.append(header)
            self._lines.append(line)
            return
        end = next(
            (i for i in range(start + 1, len(self._lines)) if self._lines[i].strip().startswith("[")),
            len(self._lines),
        )
        after = next(
            (i for i in range(end - 1, start, -1) if _entry(self._lines[i]) is not None),
            start,
        )
        self._lines.insert(after + 1, line)

    def update(self, changes: Mapping[str, str | None], section_for: Callable[[str], str | None]) -> None:
        """Apply ``{key: value}``; None means ``default``."""
        for key, value in changes.items():
            self.set(key, DEFAULT if value is None else value, section_for(key) or SECTION_PICTURE)

    def migrate_legacy(self, section_for: Callable[[str], str | None]) -> bool:
        """Put the entries of a flat file under their sections.

        Known keys (``section_for`` returns a section) move, in file order,
        under ``[picture]``/``[untested]`` at the end; their comment lines
        directly above move with them. Unknown keys, other comments and blank
        lines stay where they are. Returns True if anything moved.
        """
        if not self.is_legacy_flat():
            return False
        groups: dict[str, list[str]] = {s: [] for s in SECTIONS}
        keep: list[str] = []
        pending_comments: list[str] = []
        seen_entry = False
        for line in self._lines:
            t = line.strip()
            if t.startswith((";", "#")):
                if seen_entry:
                    pending_comments.append(line)
                else:
                    keep.append(line)  # the file's header comment stays on top
                continue
            kv = _entry(line)
            seen_entry = seen_entry or kv is not None
            section = section_for(kv[0]) if kv else None
            if kv and section:
                groups.setdefault(section, []).extend(pending_comments)
                groups[section].append(f"{kv[0]} = {kv[1]}")
            else:
                keep.extend(pending_comments)
                keep.append(line)
            pending_comments = []
        keep.extend(pending_comments)
        if not any(groups.values()):
            return False
        while keep and not keep[-1].strip():
            keep.pop()
        for section, body in groups.items():
            if not body:
                continue
            if keep:
                keep.append("")
            keep.append(f"[{section}]")
            keep.extend(body)
        self._lines = keep
        return True

    # --------------------------------------------------------------- render
    def text(self) -> str:
        body = self.eol.join(self._lines)
        if self._lines and self.trailing_newline:
            body += self.eol
        return (BOM if self.bom else "") + body


# ===================================================================== save
_backup_lock = threading.Lock()
_backed_up: set[str] = set()


def reset_session_backups() -> None:
    with _backup_lock:
        _backed_up.clear()


def backup_path(paths: Paths, when: datetime | None = None) -> Path:
    return paths.settings_ini.with_name(f"settings.ini.bak-{utc_stamp(when)}")


def save_changes(
    paths: Paths,
    changes: Mapping[str, str | None],
    section_for: Callable[[str], str | None],
    *,
    game_running: bool,
    enabled: bool | None = None,
    migrate: bool = True,
    now: datetime | None = None,
) -> Path:
    """Apply ``changes`` to the current settings.ini on disk and write it.

    Raises :class:`SettingsIniWriteBlocked` (reason i18n key) when writes are
    disabled, the game runs, or the file's folder does not exist (the
    launcher never creates folders inside the game data dir).
    """
    if not (writes_enabled() if enabled is None else enabled):
        raise SettingsIniWriteBlocked("settings.reason.ini_readonly")
    if game_running:
        raise SettingsIniWriteBlocked("settings.reason.game_running")
    target = paths.settings_ini
    if not target.parent.is_dir():
        raise SettingsIniWriteBlocked("settings.reason.no_ini")
    doc = SettingsIni.load(target)
    old_text = doc.text() if doc.exists else None
    if migrate:
        doc.migrate_legacy(section_for)
    doc.update(changes, section_for)
    new_text = doc.text()
    if old_text == new_text:
        return target
    bak = backup_path(paths, now)
    paths.assert_writable(target, allow=(target, bak))
    real = os.path.realpath(os.fspath(target))
    with _backup_lock:
        need_backup = doc.exists and real not in _backed_up
        if need_backup:
            paths.assert_writable(bak, allow=(target, bak))
            Path(bak).write_bytes(Path(real).read_bytes())
        _backed_up.add(real)
    atomic_write_text(target, new_text, mode=0o644, errors="surrogateescape")
    return target


__all__ = [
    "DEFAULT",
    "SECTIONS",
    "SECTION_PICTURE",
    "SECTION_UNTESTED",
    "WRITES_ENABLED",
    "IniEntry",
    "SettingsIni",
    "SettingsIniWriteBlocked",
    "backup_path",
    "reset_session_backups",
    "save_changes",
    "writes_enabled",
]
