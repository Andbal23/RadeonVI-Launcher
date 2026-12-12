# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
#
# LogFilter (incremental UTF-8 decode + ANSI/CR cleanup) is adapted from the
# freaky-larp launcher (https://gitlab.com/freaky-larp-group/freaky-larp
# @ 1d40a7e, linux/launcher/larp_launcher.py), GPL-3.0. See THIRD_PARTY_NOTICES.md.
"""Log sources, incremental tailing and the launcher's own log file (spec 4.8).

* :class:`LogFilter` turns raw bytes into clean lines (UTF-8 safe across
  chunk boundaries, ANSI escapes removed, carriage-return progress lines
  collapsed to their last state).
* :class:`Tail` follows one file and survives truncation (run-linux.sh
  truncates the play log at start) and replacement (log rotation).
* :func:`classify` maps a line to a colour role of the console view:
  ``launcher``/``warn``/``err``/``perf``/``default`` (``ui.theme.LOG_TOKENS``).
* :class:`LogService` (``Services.get("logs")``) resolves the Game / Launcher /
  Build / Bench sources to files.

No Qt imports.
"""

from __future__ import annotations

import codecs
import logging
import logging.handlers
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING

from radeonvi_launcher.core.scrub import ANSI_RE
from radeonvi_launcher.paths import Paths

if TYPE_CHECKING:
    from radeonvi_launcher.core.services import Services

#: Keep this many play/build/bench logs of each kind (spec 8: play logs keep 20).
KEEP_LOGS = 20
#: Launcher log rotation: 5 files of 1 MB (spec 8).
LAUNCHER_LOG_BYTES = 1024 * 1024
LAUNCHER_LOG_BACKUPS = 5
#: Read at most this much from the end of a file when a view opens.
DEFAULT_TAIL_BYTES = 2 * 1024 * 1024


class LogFilter:
    """Decode streaming output and remove terminal formatting from complete lines."""

    def __init__(self) -> None:
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self.pending = ""

    def feed(self, data: bytes) -> list[str]:
        self.pending += self.decoder.decode(data)
        *lines, self.pending = self.pending.split("\n")
        return [self.clean(line) for line in lines]

    def flush(self) -> list[str]:
        tail = self.pending + self.decoder.decode(b"", final=True)
        self.pending = ""
        self.decoder.reset()
        return [self.clean(tail)] if tail else []

    def reset(self) -> None:
        self.pending = ""
        self.decoder.reset()

    @staticmethod
    def clean(line: str) -> str:
        return ANSI_RE.sub("", line.rstrip("\r").rsplit("\r", 1)[-1])


class Tail:
    """Incremental reader of one log file.

    ``read_new()`` returns the complete lines appended since the last call.
    When the file shrinks (truncated) or is replaced (different inode), it
    starts again from the top and ``reset_count`` increments so views can
    clear themselves. Missing files yield nothing.
    """

    def __init__(self, path: os.PathLike[str] | str, *, from_end_bytes: int | None = None) -> None:
        self.path = Path(path)
        self._filter = LogFilter()
        self._pos = 0
        self._ino: tuple[int, int] | None = None
        self.reset_count = 0
        self._initial_skip = from_end_bytes
        self._skip_partial = False

    def _identity(self, st: os.stat_result) -> tuple[int, int]:
        return (st.st_dev, st.st_ino)

    def read_new(self, max_bytes: int = 4 * 1024 * 1024) -> list[str]:
        try:
            st = os.stat(self.path)
        except OSError:
            return []
        ident = self._identity(st)
        if self._ino is None:
            self._ino = ident
            if self._initial_skip is not None and st.st_size > self._initial_skip:
                self._pos = st.st_size - self._initial_skip
                self._skip_partial = True
            self._initial_skip = None
        elif ident != self._ino or st.st_size < self._pos:
            self._ino = ident
            self._pos = 0
            self._filter.reset()
            self.reset_count += 1
        if st.st_size <= self._pos:
            return []
        try:
            with open(self.path, "rb") as fh:
                fh.seek(self._pos)
                data = fh.read(max_bytes)
        except OSError:
            return []
        self._pos += len(data)
        lines = self._filter.feed(data)
        if self._skip_partial:
            # Started mid-file: the first line is probably cut.
            self._skip_partial = False
            if lines:
                lines = lines[1:]
        return lines

    def flush(self) -> list[str]:
        return self._filter.flush()


def tail_lines(path: os.PathLike[str] | str, count: int = 200, *, max_bytes: int = DEFAULT_TAIL_BYTES) -> list[str]:
    """Last ``count`` clean lines of a file (reads at most ``max_bytes``)."""
    p = Path(path)
    try:
        size = p.stat().st_size
        with open(p, "rb") as fh:
            start = max(0, size - max_bytes)
            fh.seek(start)
            data = fh.read()
    except OSError:
        return []
    f = LogFilter()
    lines = f.feed(data) + f.flush()
    if start > 0 and lines:
        lines = lines[1:]
    return lines[-count:] if count > 0 else lines


def read_head(path: os.PathLike[str] | str, max_bytes: int = 4 * 1024 * 1024) -> str:
    """First ``max_bytes`` of a text file, decoded leniently ('' if unreadable)."""
    try:
        with open(path, "rb") as fh:
            return fh.read(max_bytes).decode("utf-8", errors="replace")
    except OSError:
        return ""


# ---------------------------------------------------------------- classify
_LAUNCHER_RE = re.compile(r"^(?:==>|\s{4}[A-Z][\w /-]{1,14}:\s|\[radeonvi-launcher\]|\[launcher\])")
_ERR_RE = re.compile(
    r"(?i)(?:\berror\b|\berr:|\bfatal\b|panic|unhandled exception|0x80004002|no d3d12 device|"
    r"VK_ERROR_\w+|device[ _](?:lost|removed|hung)|0x887a0005|ACO ERROR|GPUVM|segmentation fault|"
    r"out of memory|\bcrash)"
)
_WARN_RE = re.compile(r"(?i)(?:\bwarn(?:ing)?\b|\bfixme:|\bdeprecated\b|\btip:)")
_PERF_RE = re.compile(r"(?i)(?:\d+(?:\.\d+)?\s+fps\b|ms/frame|times between presents|frame ?time|1% low)")


def classify(line: str) -> str:
    """Colour role for a console line: launcher/err/warn/perf/default."""
    if _ERR_RE.search(line):
        return "err"
    if _LAUNCHER_RE.search(line):
        return "launcher"
    if _WARN_RE.search(line):
        return "warn"
    if _PERF_RE.search(line):
        return "perf"
    return "default"


# -------------------------------------------------------------- perf lines
#: The engine's periodic frame line (same pattern as scripts/auto-bench.py).
FPS_RE = re.compile(
    r"(?P<fps>\d+\.\d+)\s+fps,\s+(?P<ms>\d+\.\d+)\s+ms/frame\s+\((?P<prep>\d+\.\d+)\s+ms preparing:.*?\),"
    r"\s+(?P<draws>\d+)\s+draws/frame"
)
#: Frames with fewer draws are menus/loading screens, not the world.
IN_WORLD_MIN_DRAWS = 500


def perf_summary(lines: Iterable[str], *, min_draws: int = IN_WORLD_MIN_DRAWS) -> dict[str, float | int] | None:
    """Average in-world FPS from engine frame lines (None when there are none)."""
    fps: list[float] = []
    for line in lines:
        m = FPS_RE.search(line)
        if m and int(m.group("draws")) >= min_draws:
            fps.append(float(m.group("fps")))
    if not fps:
        return None
    return {"samples": len(fps), "avg_fps": round(sum(fps) / len(fps), 1), "min_fps": min(fps), "max_fps": max(fps)}


# -------------------------------------------------------------- FSR log parse
_FSR_HEADER_RE = re.compile(r"run-linux:\s+fsr4=(\S+)\s+provider=(\S+)\s+gen=(\S+)\s+gc=(\S+)")
_FSR_RUNS_RE = re.compile(r'\bruns="([^"]+)"')
_FSR_CRITICAL_RE = re.compile(r"CRITICAL:\s*FSR 4 requested\s*\(([^)]+)\)\s*but\s+(\S+)\s+runs")


@dataclass(frozen=True)
class FsrLogStatus:
    """FSR version & provider parsed from a play log (plan §3)."""

    requested_mode: str = ""
    provider: str = ""
    gen: str = ""
    gc: str = ""
    running_version: str = ""
    mismatch: bool = False


def parse_fsr_log(lines: Iterable[str] | str) -> FsrLogStatus | None:
    """Extract FSR 4 header and ``runs="..."`` version from log text/lines."""
    seq = lines.splitlines() if isinstance(lines, str) else lines
    req = prov = gen = gc = running = ""
    critical = False
    for line in seq:
        m = _FSR_HEADER_RE.search(line)
        if m:
            req, prov, gen, gc = m.groups()
        rm = _FSR_RUNS_RE.search(line)
        if rm:
            running = rm.group(1)
        cm = _FSR_CRITICAL_RE.search(line)
        if cm:
            critical = True
            if not req:
                req = cm.group(1)
            if not running:
                running = cm.group(2)
    if not (req or running or critical):
        return None
    mismatch = critical or (bool(req) and req != "off" and bool(running) and not running.startswith("4."))
    return FsrLogStatus(
        requested_mode=req,
        provider=prov,
        gen=gen,
        gc=gc,
        running_version=running,
        mismatch=mismatch,
    )


# ----------------------------------------------------------------- sources
class LogSource(str, Enum):
    GAME = "game"
    LAUNCHER = "launcher"
    BUILD = "build"
    BENCH = "bench"


_SOURCE_GLOBS = {
    LogSource.GAME: "play-*.log",
    LogSource.BUILD: "build-*.log",
    LogSource.BENCH: "bench-*.log",
}


def newest(paths: Iterable[Path]) -> Path | None:
    best: tuple[float, str, Path] | None = None
    for p in paths:
        try:
            if p.is_symlink() or not p.is_file():
                continue
            key = (p.stat().st_mtime, p.name, p)
        except OSError:
            continue
        if best is None or key[:2] > best[:2]:
            best = key
    return best[2] if best else None


def source_path(paths: Paths, source: LogSource | str) -> Path | None:
    """File currently backing a console source (None if there is none yet)."""
    source = LogSource(source)
    if source is LogSource.LAUNCHER:
        return paths.launcher_log if paths.launcher_log.exists() else None
    if source is LogSource.GAME:
        latest = paths.latest_play_log
        try:
            if latest.exists():
                return latest.resolve()
        except OSError:
            pass
    return newest(paths.logs_dir.glob(_SOURCE_GLOBS[source])) if paths.logs_dir.is_dir() else None


def list_logs(paths: Paths, source: LogSource | str) -> list[Path]:
    """All log files of a source, newest first."""
    source = LogSource(source)
    if source is LogSource.LAUNCHER:
        files = [paths.launcher_log, *sorted(paths.logs_dir.glob("launcher.log.*"))]
        return [f for f in files if f.is_file()]
    if not paths.logs_dir.is_dir():
        return []
    files = [p for p in paths.logs_dir.glob(_SOURCE_GLOBS[source]) if p.is_file() and not p.is_symlink()]
    return sorted(files, key=lambda p: (p.stat().st_mtime, p.name), reverse=True)


def prune_logs(paths: Paths, source: LogSource | str, keep: int = KEEP_LOGS, *, protect: Iterable[Path] = ()) -> list[Path]:
    """Delete all but the newest ``keep`` logs of a source; returns deleted files."""
    source = LogSource(source)
    if source is LogSource.LAUNCHER:
        return []  # rotated by the logging handler
    protected = {os.path.realpath(p) for p in protect}
    removed: list[Path] = []
    for old in list_logs(paths, source)[max(0, keep) :]:
        if os.path.realpath(old) in protected:
            continue
        paths.assert_writable(old)
        try:
            old.unlink()
            removed.append(old)
        except OSError:
            pass
    return removed


def point_latest(paths: Paths, target: Path) -> None:
    """Make ``logs/latest-play.log`` a relative symlink to ``target``."""
    link = paths.latest_play_log
    paths.assert_writable(link)
    link.parent.mkdir(parents=True, exist_ok=True)
    tmp = link.with_name(link.name + ".tmp")
    try:
        if tmp.is_symlink() or tmp.exists():
            tmp.unlink()
        rel = os.path.relpath(target, link.parent)
        os.symlink(rel, tmp)
        os.replace(tmp, link)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


# ------------------------------------------------------- launcher logging
_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def setup_launcher_logging(paths: Paths, *, verbose: bool = False, stderr: bool = False) -> logging.Logger:
    """Configure the ``radeonvi_launcher`` logger: rotating file (5 x 1 MB).

    Safe to call more than once; handlers are replaced, not stacked.
    """
    logger = logging.getLogger("radeonvi_launcher")
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    for h in list(logger.handlers):
        if getattr(h, "_rvl", False):
            logger.removeHandler(h)
            h.close()
    try:
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(
            paths.launcher_log,
            maxBytes=LAUNCHER_LOG_BYTES,
            backupCount=LAUNCHER_LOG_BACKUPS,
            encoding="utf-8",
            delay=True,
        )
        fh.setFormatter(logging.Formatter(_LOG_FORMAT))
        fh._rvl = True  # type: ignore[attr-defined]
        logger.addHandler(fh)
    except OSError:
        pass
    if stderr or verbose:
        sh = logging.StreamHandler()
        sh.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
        sh.setLevel(logging.DEBUG if verbose else logging.WARNING)
        sh._rvl = True  # type: ignore[attr-defined]
        logger.addHandler(sh)
    logger.propagate = False
    return logger


# ------------------------------------------------------------------ service
@dataclass(frozen=True)
class LogInfo:
    source: LogSource
    path: Path | None
    size: int = 0
    mtime: float = 0.0


class LogService:
    """``Services.get("logs")``: console sources for the Console & Logs page."""

    SOURCES: tuple[LogSource, ...] = (LogSource.GAME, LogSource.LAUNCHER, LogSource.BUILD, LogSource.BENCH)

    def __init__(self, paths: Paths) -> None:
        self.paths = paths

    def sources(self) -> tuple[LogSource, ...]:
        return self.SOURCES

    def info(self, source: LogSource | str) -> LogInfo:
        src = LogSource(source)
        p = source_path(self.paths, src)
        if p is None:
            return LogInfo(src, None)
        try:
            st = p.stat()
        except OSError:
            return LogInfo(src, p)
        return LogInfo(src, p, st.st_size, st.st_mtime)

    def path(self, source: LogSource | str) -> Path | None:
        return source_path(self.paths, source)

    def tail(self, source: LogSource | str, *, from_end_bytes: int | None = DEFAULT_TAIL_BYTES) -> Tail | None:
        p = source_path(self.paths, source)
        return Tail(p, from_end_bytes=from_end_bytes) if p is not None else None

    def logs(self, source: LogSource | str) -> list[Path]:
        return list_logs(self.paths, source)

    @property
    def folder(self) -> Path:
        return self.paths.logs_dir


def create_service(services: Services) -> LogService:
    return LogService(services.paths)


__all__ = [
    "DEFAULT_TAIL_BYTES",
    "FPS_RE",
    "IN_WORLD_MIN_DRAWS",
    "KEEP_LOGS",
    "FsrLogStatus",
    "LogFilter",
    "LogInfo",
    "LogService",
    "LogSource",
    "Tail",
    "classify",
    "create_service",
    "list_logs",
    "newest",
    "parse_fsr_log",
    "perf_summary",
    "point_latest",
    "prune_logs",
    "read_head",
    "setup_launcher_logging",
    "source_path",
    "tail_lines",
]
