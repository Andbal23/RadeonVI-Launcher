# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
#
# The save-folder layout (saves/, storage/) and archive naming follow the
# freaky-larp launcher (https://gitlab.com/freaky-larp-group/freaky-larp
# @ 1d40a7e, linux/launcher/larp_launcher.py), GPL-3.0. See THIRD_PARTY_NOTICES.md.
"""Game saves: listing and backup ZIPs. The save directory is READ-ONLY here.

The engine keeps saves under ``$LARP_DATA_LINUX/7952987A/{saves,storage}``
next to ``settings.ini``. This module only ever *reads* that tree: files are
opened ``rb`` and archived into ``$XDG_DATA_HOME/radeonvi-launcher/save-backups``.
There is no restore or delete here (restore is an optional Phase 4 feature).

No Qt imports.
"""

from __future__ import annotations

import os
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from radeonvi_launcher.core.types import Emit, TaskEvent, null_emit
from radeonvi_launcher.paths import SETTINGS_INI_NAME, Paths, ProtectedPathError, is_within, utc_stamp

if TYPE_CHECKING:
    from radeonvi_launcher.core.services import Services

SAVE_FOLDERS: tuple[str, ...] = ("saves", "storage")
BACKUP_PREFIX = "saves-"
KEEP_BACKUPS = 20


@dataclass(frozen=True)
class SaveFile:
    rel: str  # posix path relative to the save root
    size: int
    mtime: float


@dataclass(frozen=True)
class SaveSummary:
    root: Path
    exists: bool
    files: tuple[SaveFile, ...] = ()

    @property
    def count(self) -> int:
        return len(self.files)

    @property
    def total_bytes(self) -> int:
        return sum(f.size for f in self.files)

    @property
    def newest(self) -> float:
        return max((f.mtime for f in self.files), default=0.0)


def list_saves(paths: Paths, *, include_settings: bool = True) -> SaveSummary:
    """Files under saves/ and storage/ (plus settings.ini), symlinks skipped."""
    root = paths.saves_dir
    if not root.is_dir():
        return SaveSummary(root, False)
    files: list[SaveFile] = []
    for sub in SAVE_FOLDERS:
        folder = root / sub
        if not folder.is_dir() or folder.is_symlink():
            continue
        for dirpath, dirnames, filenames in os.walk(folder, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if not os.path.islink(os.path.join(dirpath, d)))
            for name in sorted(filenames):
                full = Path(dirpath) / name
                try:
                    if full.is_symlink() or not full.is_file():
                        continue
                    st = full.stat()
                except OSError:
                    continue
                files.append(SaveFile(full.relative_to(root).as_posix(), st.st_size, st.st_mtime))
    if include_settings:
        ini = root / SETTINGS_INI_NAME
        try:
            if ini.is_file() and not ini.is_symlink():
                st = ini.stat()
                files.append(SaveFile(SETTINGS_INI_NAME, st.st_size, st.st_mtime))
        except OSError:
            pass
    return SaveSummary(root, True, tuple(files))


@dataclass(frozen=True)
class BackupResult:
    path: Path
    files: int
    bytes: int


def backup(
    paths: Paths,
    dest: os.PathLike[str] | str | None = None,
    *,
    when: datetime | None = None,
    emit: Emit = null_emit,
) -> BackupResult:
    """Zip the saves into ``dest`` (default: ``save-backups/saves-<UTC>.zip``).

    Raises :class:`FileNotFoundError` when there is nothing to back up and
    :class:`ProtectedPathError` if ``dest`` would be inside the save directory.
    """
    summary = list_saves(paths)
    if not summary.files:
        raise FileNotFoundError("caches.saves.error.empty")
    target = Path(dest) if dest is not None else paths.save_backups_dir / f"{BACKUP_PREFIX}{utc_stamp(when)}.zip"
    if is_within(target, paths.saves_dir):
        raise ProtectedPathError(f"refusing to write a backup inside the save directory: {target}")
    paths.assert_writable(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".part")
    root = summary.root
    total = 0
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for i, f in enumerate(summary.files):
                src = root / f.rel
                info = zipfile.ZipInfo.from_file(src, arcname=f.rel)
                info.compress_type = zipfile.ZIP_DEFLATED
                with open(src, "rb") as fh, zf.open(info, "w") as out:
                    while True:
                        chunk = fh.read(1024 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
                total += f.size
                emit(TaskEvent.of_progress((i + 1) / len(summary.files), task="saves.backup"))
        os.replace(tmp, target)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    result = BackupResult(target, len(summary.files), total)
    emit(TaskEvent.of_done(task="saves.backup", data={"path": str(target), "files": result.files}))
    return result


def list_backups(paths: Paths) -> list[Path]:
    d = paths.save_backups_dir
    if not d.is_dir():
        return []
    files = [p for p in d.glob(f"{BACKUP_PREFIX}*.zip") if p.is_file() and not p.is_symlink()]
    return sorted(files, key=lambda p: p.name, reverse=True)


def prune_backups(paths: Paths, keep: int = KEEP_BACKUPS) -> list[Path]:
    """Delete old launcher-made backups (only inside save-backups/)."""
    removed = []
    for old in list_backups(paths)[max(1, keep) :]:
        paths.assert_writable(old)
        if not is_within(old, paths.save_backups_dir):
            continue
        try:
            old.unlink()
            removed.append(old)
        except OSError:
            pass
    return removed


class SavesService:
    """``Services.get("saves")``: summary, backup, backups folder."""

    def __init__(self, paths: Paths) -> None:
        self.paths = paths

    @property
    def folder(self) -> Path:
        return self.paths.saves_dir

    @property
    def backups_folder(self) -> Path:
        return self.paths.save_backups_dir

    def summary(self) -> SaveSummary:
        return list_saves(self.paths)

    def backup(self, dest: Path | None = None, *, emit: Emit = null_emit) -> BackupResult:
        result = backup(self.paths, dest, emit=emit)
        if dest is None:
            prune_backups(self.paths)
        return result

    def backups(self) -> list[Path]:
        return list_backups(self.paths)


def create_service(services: Services) -> SavesService:
    return SavesService(services.paths)


__all__ = [
    "KEEP_BACKUPS",
    "SAVE_FOLDERS",
    "BackupResult",
    "SaveFile",
    "SaveSummary",
    "SavesService",
    "backup",
    "create_service",
    "list_backups",
    "list_saves",
    "prune_backups",
]
