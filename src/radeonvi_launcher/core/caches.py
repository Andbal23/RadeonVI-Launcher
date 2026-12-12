# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
#
# The active/protected pipeline-folder model and the scandir size walk follow
# the cache_status module of the VIctory-xmem launcher
# (https://github.com/lobomfz/VIctory-xmem, launcher/victory_launcher/core/
# cache_status.py), GPL-3.0-or-later. See THIRD_PARTY_NOTICES.md.
"""Shader/pipeline cache inspection and safe pruning (spec 4.6).

Engine cache root (``$LARP_CACHE_LINUX``, default ``~/.cache/vodka-linux-amd``)::

    shaders/<xx>/<hash>          translated shaders
    pipelines/blobs-<16hex>/     compiled pipeline blobs, one folder per vkd3d host key
    pipelines/blobs, blobs-pix   fallback / capture folders (never pruned)
    pipelines/*.bin, *.txt       the title's creation lists (never pruned)
    images/larp-image-*.dll      prepared game images
    dstorage/                    DirectStorage cache
    mesa-cache/, vkd3d-cache/    driver caches (run-linux.sh points Mesa/vkd3d here)

The engine logs the active blob folder at start (``folder=blobs-<16hex>`` in the
"pipeline blobs: this host's entries" line). That folder is **active**; the
newest other ``blobs-*`` folder is its **companion** (the previous driver/vkd3d
host, kept so a rollback does not recompile). Both are protected. Only other
``blobs-<16hex>`` folders are prune candidates.

Safety (enforced here, not in the UI): pruning and clearing are refused while
the game runs; every target must be a real directory (no symlinks) inside its
cache root, and never inside the engine data root, the save directory or the
user's home itself.

No Qt imports.
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from radeonvi_launcher.core import logtail
from radeonvi_launcher.core.types import Emit, ProcessState, TaskEvent, null_emit
from radeonvi_launcher.paths import Paths, is_within

if TYPE_CHECKING:
    from radeonvi_launcher.core.services import Services

BLOB_DIR_RE = re.compile(r"^blobs-([0-9a-f]{16})$")
ACTIVE_LOG_RE = re.compile(r"\bblobs-([0-9a-f]{16})\b")
#: Pipeline folders that are never pruned.
FIXED_PROTECTED = frozenset({"blobs", "blobs-pix"})
#: Read this much of the play log when looking for the active folder.
LOG_SCAN_BYTES = 8 * 1024 * 1024


class CacheSafetyError(PermissionError):
    """A prune/clear target failed a containment check (never deleted)."""


class GameRunningError(RuntimeError):
    """Cache changes are refused while the game runs."""


def format_bytes(num: int) -> str:
    if num < 1024:
        return f"{num} B"
    val = float(num)
    for unit in ("KiB", "MiB", "GiB", "TiB"):
        val /= 1024.0
        if val < 1024.0 or unit == "TiB":
            return f"{val:.2f} {unit}" if unit in ("GiB", "TiB") else f"{val:.1f} {unit}"
    return f"{num} B"


def dir_stats(root: Path, *, suffix: str | None = None) -> tuple[int, int, float]:
    """(total bytes, file count [matching ``suffix``], newest mtime) without following symlinks."""
    total = files = 0
    try:
        newest = os.stat(root, follow_symlinks=False).st_mtime
    except OSError:
        return 0, 0, 0.0
    stack = [os.fspath(root)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                            newest = max(newest, entry.stat(follow_symlinks=False).st_mtime)
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            total += st.st_size
                            newest = max(newest, st.st_mtime)
                            if suffix is None or entry.name.endswith(suffix):
                                files += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return total, files, newest


@dataclass(frozen=True)
class CacheArea:
    """One row of the Shader Caches page."""

    id: str  # shaders | pipelines | images | dstorage | engine_mesa | engine_vkd3d | mesa | ...
    title_key: str
    path: Path
    exists: bool
    size: int = 0
    files: int = 0
    newest: float = 0.0
    clearable: bool = False  # offered by "Clear ... cache"


@dataclass(frozen=True)
class PipelineFolder:
    name: str
    path: Path
    key: str  # 16 hex digits, "" for blobs / blobs-pix
    size: int
    files: int
    newest: float
    active: bool = False
    protected: bool = False
    reason: str = ""  # i18n key: caches.reason.*


@dataclass(frozen=True)
class CacheReport:
    root: Path
    areas: tuple[CacheArea, ...]
    folders: tuple[PipelineFolder, ...]
    active_key: str = ""
    active_source: str = ""  # "log" | "newest" | ""
    candidates: tuple[PipelineFolder, ...] = field(default_factory=tuple)

    @property
    def total(self) -> int:
        return sum(a.size for a in self.areas)

    @property
    def reclaimable(self) -> int:
        return sum(f.size for f in self.candidates)


def active_key_from_log(text: str) -> str:
    """Active blob folder key announced in a play log ("" if none)."""
    keys = [m.group(1) for m in ACTIVE_LOG_RE.finditer(text) if "folder" in text[max(0, m.start() - 16) : m.start()]]
    if not keys:
        keys = ACTIVE_LOG_RE.findall(text)
    return keys[-1] if keys else ""


def detect_active_key(paths: Paths) -> str:
    """Active key from the newest play log (``logs/latest-play.log``)."""
    target = logtail.source_path(paths, logtail.LogSource.GAME)
    if target is None:
        return ""
    return active_key_from_log(logtail.read_head(target, LOG_SCAN_BYTES))


def scan_pipeline_folders(pipelines_dir: Path, *, active_key: str = "") -> tuple[tuple[PipelineFolder, ...], str]:
    """Folders under ``pipelines/`` with active/protected flags; returns (folders, source)."""
    raw: list[tuple[str, Path, str, int, int, float]] = []
    try:
        entries = sorted(os.scandir(pipelines_dir), key=lambda e: e.name)
    except OSError:
        return (), ""
    for entry in entries:
        try:
            if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                continue
        except OSError:
            continue
        m = BLOB_DIR_RE.match(entry.name)
        if not m and entry.name not in FIXED_PROTECTED:
            continue
        size, files, newest = dir_stats(Path(entry.path))
        raw.append((entry.name, Path(entry.path), m.group(1) if m else "", size, files, newest))

    keyed = [r for r in raw if r[2]]
    by_age = sorted(keyed, key=lambda r: (r[5], r[0]), reverse=True)
    source = ""
    active = ""
    if active_key and any(r[2] == active_key for r in keyed):
        active, source = active_key, "log"
    elif by_age:
        active, source = by_age[0][2], "newest"
    companion = next((r[2] for r in by_age if r[2] != active), "")

    out: list[PipelineFolder] = []
    for name, path, key, size, files, newest in raw:
        if not key:
            out.append(PipelineFolder(name, path, key, size, files, newest, False, True, "caches.reason.fixed"))
        elif key == active:
            reason = "caches.reason.active_log" if source == "log" else "caches.reason.active_newest"
            out.append(PipelineFolder(name, path, key, size, files, newest, True, True, reason))
        elif key == companion:
            out.append(PipelineFolder(name, path, key, size, files, newest, False, True, "caches.reason.companion"))
        else:
            out.append(PipelineFolder(name, path, key, size, files, newest))
    return tuple(out), source


def global_mesa_dirs(paths: Paths) -> tuple[Path, ...]:
    return (paths.cache_home / "mesa_shader_cache_db", paths.cache_home / "mesa_shader_cache")


def _area(area_id: str, path: Path, *, clearable: bool = False, suffix: str | None = None) -> CacheArea:
    try:
        exists = path.is_dir() and not path.is_symlink()
    except OSError:
        exists = False
    if not exists:
        return CacheArea(area_id, f"caches.area.{area_id}", path, False, clearable=clearable)
    size, files, newest = dir_stats(path, suffix=suffix)
    return CacheArea(area_id, f"caches.area.{area_id}", path, True, size, files, newest, clearable)


def scan(paths: Paths, *, active_key: str | None = None) -> CacheReport:
    root = paths.engine_cache_root
    if active_key is None:
        active_key = detect_active_key(paths)
    areas = [
        _area("shaders", root / "shaders"),
        _area("pipelines", root / "pipelines"),
        _area("images", root / "images"),
        _area("dstorage", root / "dstorage"),
        _area("engine_mesa", root / "mesa-cache", clearable=True),
        _area("engine_vkd3d", root / "vkd3d-cache", clearable=True),
    ]
    mesa_db, mesa_legacy = global_mesa_dirs(paths)
    areas.append(_area("mesa", mesa_db, clearable=True))
    areas.append(_area("mesa_legacy", mesa_legacy, clearable=True))
    folders, source = scan_pipeline_folders(root / "pipelines", active_key=active_key or "")
    active = next((f.key for f in folders if f.active), "")
    report = CacheReport(root, tuple(areas), folders, active, source)
    return CacheReport(root, report.areas, folders, active, source, tuple(prune_candidates(report, paths)))


# ------------------------------------------------------------------- safety
def _forbidden_roots(paths: Paths) -> tuple[Path, ...]:
    return (paths.engine_data_root, paths.saves_dir, paths.config_home, paths.data_dir, paths.state_dir)


def assert_safe_target(path: Path, allowed_root: Path, paths: Paths) -> None:
    """Raise :class:`CacheSafetyError` unless ``path`` may be deleted."""
    if path.is_symlink():
        raise CacheSafetyError(f"refusing symlink: {path}")
    real = Path(os.path.realpath(path))
    root = Path(os.path.realpath(allowed_root))
    if real == root or not is_within(real, root):
        raise CacheSafetyError(f"outside its cache root: {path}")
    home = Path(os.path.realpath(paths.home))
    if real in (Path("/"), home) or root in (Path("/"), home):
        raise CacheSafetyError(f"refusing to touch {path}")
    for forbidden in _forbidden_roots(paths):
        if is_within(real, forbidden) or is_within(forbidden, real):
            raise CacheSafetyError(f"inside a protected tree: {path}")
    paths.assert_writable(real)


def prune_candidates(report: CacheReport, paths: Paths) -> list[PipelineFolder]:
    """Inactive ``blobs-<16hex>`` folders that pass every safety check."""
    pipelines = report.root / "pipelines"
    out = []
    for f in report.folders:
        if f.active or f.protected or not f.key or not BLOB_DIR_RE.match(f.name):
            continue
        try:
            assert_safe_target(f.path, pipelines, paths)
        except (CacheSafetyError, PermissionError):
            continue
        out.append(f)
    return out


def _refuse_if_running(game_running: bool) -> None:
    if game_running:
        raise GameRunningError("caches.error.game_running")


def prune(
    paths: Paths,
    folders: Sequence[PipelineFolder],
    *,
    game_running: bool,
    emit: Emit = null_emit,
) -> int:
    """Delete the given candidate folders after re-checking them; returns bytes freed."""
    _refuse_if_running(game_running)
    pipelines = paths.engine_cache_root / "pipelines"
    fresh = scan(paths)
    allowed = {c.path for c in fresh.candidates}
    freed = 0
    for f in folders:
        if f.path not in allowed:
            raise CacheSafetyError(f"not a prune candidate (active, protected or changed): {f.path}")
        assert_safe_target(f.path, pipelines, paths)
    for f in folders:
        emit(TaskEvent.of_line(f.name, stream="launcher", task="caches.prune"))
        shutil.rmtree(f.path)
        freed += f.size
    emit(TaskEvent.of_done(task="caches.prune", data={"freed": freed, "count": len(folders)}))
    return freed


def clear_area(paths: Paths, area_id: str, *, game_running: bool, emit: Emit = null_emit) -> int:
    """Empty a clearable driver cache (Mesa or the engine's vkd3d cache)."""
    _refuse_if_running(game_running)
    targets = {
        "engine_mesa": (paths.engine_cache_root / "mesa-cache", paths.engine_cache_root),
        "engine_vkd3d": (paths.engine_cache_root / "vkd3d-cache", paths.engine_cache_root),
        "mesa": (global_mesa_dirs(paths)[0], paths.cache_home),
        "mesa_legacy": (global_mesa_dirs(paths)[1], paths.cache_home),
    }
    if area_id not in targets:
        raise CacheSafetyError(f"not a clearable cache: {area_id}")
    target, root = targets[area_id]
    if not target.exists():
        return 0
    assert_safe_target(target, root, paths)
    size, _files, _newest = dir_stats(target)
    for child in list(target.iterdir()):
        if child.is_symlink() or child.is_file():
            child.unlink()
        elif child.is_dir():
            assert_safe_target(child, target, paths)
            shutil.rmtree(child)
    emit(TaskEvent.of_done(task="caches.clear", data={"freed": size, "area": area_id}))
    return size


class CacheService:
    """``Services.get("caches")``."""

    def __init__(self, services: Services | None, *, paths: Paths | None = None) -> None:
        self._services = services
        self.paths = paths or (services.paths if services is not None else Paths.from_env())

    def _game_running(self) -> bool:
        if self._services is None:
            return False
        try:
            return self._services.launcher.poll() is not ProcessState.IDLE
        except Exception:  # noqa: BLE001
            return True  # be safe

    def scan(self) -> CacheReport:
        return scan(self.paths)

    def prune(self, folders: Iterable[PipelineFolder], *, emit: Emit = null_emit) -> int:
        return prune(self.paths, list(folders), game_running=self._game_running(), emit=emit)

    def clear(self, area_id: str, *, emit: Emit = null_emit) -> int:
        return clear_area(self.paths, area_id, game_running=self._game_running(), emit=emit)


def create_service(services: Services) -> CacheService:
    return CacheService(services)


__all__ = [
    "BLOB_DIR_RE",
    "CacheArea",
    "CacheReport",
    "CacheSafetyError",
    "CacheService",
    "GameRunningError",
    "PipelineFolder",
    "active_key_from_log",
    "assert_safe_target",
    "clear_area",
    "create_service",
    "detect_active_key",
    "dir_stats",
    "format_bytes",
    "global_mesa_dirs",
    "prune",
    "prune_candidates",
    "scan",
    "scan_pipeline_folders",
]
