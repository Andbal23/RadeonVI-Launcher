# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Desktop integration for the AppImage (spec sections 4.3, 7 and 11).

* :meth:`Integrator.integrate` writes
  ``$XDG_DATA_HOME/applications/io.github.andbal23.RadeonVILauncher.desktop``
  pointing at ``$APPIMAGE`` (with the *Play* and *Report* actions) and
  installs the hicolor icons taken from the mounted AppImage.
* :meth:`Integrator.unintegrate` removes only files carrying the
  ``X-RadeonVI-Launcher-Managed`` marker (or our exact icon names).
* :meth:`Integrator.install_to_applications` copies the running AppImage to
  ``~/Applications`` and re-points the entry.

Nothing here runs as root or touches system directories. No Qt imports.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from radeonvi_launcher import APP_ID, APP_NAME, APP_SLUG
from radeonvi_launcher.core.types import CancelToken, CommandRunner, Emit, TaskEvent, null_emit
from radeonvi_launcher.paths import Paths, resource_dir

DESKTOP_FILE = APP_ID + ".desktop"
ICON_NAME = APP_ID
MARKER_KEY = "X-RadeonVI-Launcher-Managed"
APPIMAGE_NAME = "RadeonVI-Launcher-x86_64.AppImage"
ICON_SIZES: tuple[int, ...] = (32, 64, 128, 256)

#: Localized strings for the generated entry (kept in sync with
#: packaging/io.github.andbal23.RadeonVILauncher.desktop).
DESKTOP_STRINGS: Mapping[str, Mapping[str, str]] = {
    "Name": {"": APP_NAME, "hu": APP_NAME},
    "GenericName": {"": "Game Launcher", "hu": "Játékindító"},
    "Comment": {
        "": "Set up, tune and launch the RadeonVI engine on Linux with AMD GPUs",
        "hu": "A RadeonVI motor beállítása, finomhangolása és indítása Linuxon, AMD GPU-val",
    },
}
ACTIONS: tuple[tuple[str, Mapping[str, str], tuple[str, ...]], ...] = (
    ("Play", {"": "Play", "hu": "Játék"}, ("--play",)),
    ("Report", {"": "Create diagnostic report", "hu": "Diagnosztikai jelentés"}, ("--diagnostics", "--open")),
)

_RESERVED = set(' \t\n"\'\\><~|&;$*?#()`')


class IntegrationError(RuntimeError):
    def __init__(self, message: str, *, key: str = "engine.integrate.error") -> None:
        super().__init__(message)
        self.key = key


# ============================================================ quoting
def quote_exec_arg(arg: str) -> str:
    """Quote one argument for a desktop-entry ``Exec`` key.

    Desktop Entry Specification: an argument with reserved characters is
    wrapped in double quotes, and ``"``, `````, ``$`` and ``\\`` are escaped
    with a backslash inside the quotes. ``%`` is doubled. The value-level
    escape rule is applied afterwards by :func:`escape_value`.
    """
    if "\n" in arg or "\x00" in arg:
        raise ValueError("Exec argument contains a newline or NUL")
    arg = arg.replace("%", "%%")
    if arg and not any(ch in _RESERVED for ch in arg):
        return arg
    escaped = re.sub(r'(["`$\\])', r"\\\1", arg)
    return f'"{escaped}"'


def escape_value(value: str) -> str:
    """Desktop-entry string escaping (backslash first, then control chars)."""
    return (
        value.replace("\\", "\\\\")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
        .replace("\r", "\\r")
    )


def unescape_value(value: str) -> str:
    """Inverse of :func:`escape_value`."""
    out, i = [], 0
    table = {"\\": "\\", "n": "\n", "t": "\t", "r": "\r", "s": " "}
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 1 < len(value) and value[i + 1] in table:
            out.append(table[value[i + 1]])
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def exec_line(program: str, args: Sequence[str] = ()) -> str:
    return escape_value(" ".join(quote_exec_arg(a) for a in (program, *args)))


def _localized(key: str, values: Mapping[str, str]) -> list[str]:
    lines = [f"{key}={escape_value(values[''])}"]
    for lang, text in values.items():
        if lang:
            lines.append(f"{key}[{lang}]={escape_value(text)}")
    return lines


def render_desktop_entry(program: os.PathLike[str] | str, *, icon: str = ICON_NAME) -> str:
    """The ``.desktop`` text for a launcher at ``program`` (absolute AppImage path)."""
    prog = os.fspath(program)
    lines = ["[Desktop Entry]", "Type=Application"]
    for key, values in DESKTOP_STRINGS.items():
        lines += _localized(key, values)
    lines += [
        f"Exec={exec_line(prog)} %U",
        f"TryExec={escape_value(prog)}",
        f"Icon={icon}",
        "Terminal=false",
        "Categories=Game;",
        "Keywords=RadeonVI;AMD;Proton;Vulkan;RADV;",
        f"StartupWMClass={APP_SLUG}",
        "SingleMainWindow=true",
        "Actions=" + "".join(f"{name};" for name, _, _ in ACTIONS),
        f"{MARKER_KEY}=true",
    ]
    for name, labels, args in ACTIONS:
        lines += ["", f"[Desktop Action {name}]"]
        lines += _localized("Name", labels)
        lines.append(f"Exec={exec_line(prog, args)}")
    return "\n".join(lines) + "\n"


def parse_desktop_entry(text: str) -> dict[str, dict[str, str]]:
    """Minimal ``[group] key=value`` parser (no unescaping)."""
    groups: dict[str, dict[str, str]] = {}
    current: dict[str, str] | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = groups.setdefault(line[1:-1], {})
            continue
        if current is not None and "=" in line:
            k, v = line.split("=", 1)
            current[k.strip()] = v.strip()
    return groups


def _unquote_exec_program(exec_value: str) -> str:
    """Program path of an ``Exec`` value written by :func:`exec_line`."""
    value = unescape_value(exec_value)
    if value.startswith('"'):
        out, i = [], 1
        while i < len(value):
            ch = value[i]
            if ch == "\\" and i + 1 < len(value):
                out.append(value[i + 1])
                i += 2
                continue
            if ch == '"':
                break
            out.append(ch)
            i += 1
        return "".join(out).replace("%%", "%")
    return value.split(" ", 1)[0].replace("%%", "%")


# ============================================================== status
@dataclass(frozen=True)
class IntegrationStatus:
    integrated: bool
    desktop_file: Path
    exec_path: Path | None = None
    #: True when the entry points at a file that no longer exists or is not
    #: the running AppImage.
    stale: bool = False
    managed: bool = False


def _atomic_write(path: Path, data: bytes, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


class Integrator:
    """App-menu entry + icons for the AppImage; ``~/Applications`` install."""

    def __init__(
        self,
        paths: Paths,
        *,
        env: Mapping[str, str] | None = None,
        run: CommandRunner | None = None,
        icon_sources: Mapping[str, Path] | None = None,
    ) -> None:
        self.paths = paths
        self._env = env
        self.run = run
        self._icon_sources = dict(icon_sources) if icon_sources is not None else None

    @property
    def env(self) -> Mapping[str, str]:
        return os.environ if self._env is None else self._env

    # ------------------------------------------------------------ paths
    @property
    def applications_dir(self) -> Path:
        return self.paths.data_home / "applications"

    @property
    def desktop_path(self) -> Path:
        return self.applications_dir / DESKTOP_FILE

    @property
    def icons_root(self) -> Path:
        return self.paths.data_home / "icons" / "hicolor"

    def icon_targets(self) -> dict[str, Path]:
        out = {
            str(size): self.icons_root / f"{size}x{size}" / "apps" / f"{ICON_NAME}.png" for size in ICON_SIZES
        }
        out["scalable"] = self.icons_root / "scalable" / "apps" / f"{ICON_NAME}.svg"
        return out

    @property
    def applications_home(self) -> Path:
        return self.paths.home / "Applications"

    def appimage(self) -> Path | None:
        value = self.env.get("APPIMAGE", "")
        if value and os.path.isabs(value) and os.path.isfile(value):
            return Path(value)
        return None

    def icon_sources(self) -> dict[str, Path]:
        """Icons shipped in the AppDir (``$RVL_APPDIR``/``$APPDIR``), else package assets."""
        if self._icon_sources is not None:
            return {k: v for k, v in self._icon_sources.items() if v.is_file()}
        found: dict[str, Path] = {}
        for key in ("RVL_APPDIR", "APPDIR"):
            root = self.env.get(key, "")
            if not root or not os.path.isabs(root):
                continue
            hicolor = Path(root) / "usr" / "share" / "icons" / "hicolor"
            for size in ICON_SIZES:
                p = hicolor / f"{size}x{size}" / "apps" / f"{ICON_NAME}.png"
                if p.is_file():
                    found.setdefault(str(size), p)
            svg = hicolor / "scalable" / "apps" / f"{ICON_NAME}.svg"
            if svg.is_file():
                found.setdefault("scalable", svg)
        if "scalable" not in found:
            for candidate in (resource_dir("assets") / "logo.svg", resource_dir("assets") / "icon.svg"):
                if candidate.is_file():
                    found["scalable"] = candidate
                    break
        return found

    # ------------------------------------------------------------ status
    def status(self) -> IntegrationStatus:
        path = self.desktop_path
        if not path.is_file():
            return IntegrationStatus(False, path)
        try:
            groups = parse_desktop_entry(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return IntegrationStatus(False, path)
        entry = groups.get("Desktop Entry", {})
        managed = entry.get(MARKER_KEY, "").lower() == "true"
        if entry.get("TryExec"):
            exec_path: Path | None = Path(unescape_value(entry["TryExec"]))
        elif entry.get("Exec"):
            exec_path = Path(_unquote_exec_program(entry["Exec"]))
        else:
            exec_path = None
        current = self.appimage()
        stale = exec_path is None or not exec_path.is_file()
        if not stale and current is not None:
            stale = os.path.realpath(exec_path) != os.path.realpath(current)
        return IntegrationStatus(True, path, exec_path, stale, managed)

    # ------------------------------------------------------------ actions
    def integrate(self, appimage: os.PathLike[str] | str | None = None) -> Path:
        """Write the desktop entry and icons for ``appimage`` (default ``$APPIMAGE``)."""
        target = Path(appimage) if appimage is not None else self.appimage()
        if target is None:
            raise IntegrationError("not running from an AppImage", key="updater.reason.not_appimage")
        target = Path(os.path.abspath(target))
        if not target.is_file():
            raise IntegrationError(f"{target} does not exist", key="engine.integrate.missing_target")
        existing = self.status()
        if existing.integrated and not existing.managed:
            raise IntegrationError(
                f"{self.desktop_path} exists and was not written by the launcher",
                key="engine.integrate.foreign_entry",
            )
        for dest in (self.desktop_path, *self.icon_targets().values()):
            self.paths.assert_writable(dest)
        sources = self.icon_sources()
        targets = self.icon_targets()
        for key, src in sources.items():
            if key in targets:
                _atomic_write(targets[key], src.read_bytes())
        _atomic_write(self.desktop_path, render_desktop_entry(target).encode("utf-8"))
        self._refresh_caches()
        return self.desktop_path

    def repoint(self, appimage: os.PathLike[str] | str) -> Path | None:
        """Re-point an existing managed entry at a new AppImage path (no-op if absent)."""
        st = self.status()
        if not st.integrated or not st.managed:
            return None
        return self.integrate(appimage)

    def unintegrate(self) -> list[Path]:
        """Remove the managed entry and our icons; returns the removed files."""
        removed: list[Path] = []
        st = self.status()
        if st.integrated and st.managed:
            self.desktop_path.unlink()
            removed.append(self.desktop_path)
        for path in self.icon_targets().values():
            if path.is_file() or path.is_symlink():
                path.unlink()
                removed.append(path)
        if removed:
            self._refresh_caches()
        return removed

    def install_to_applications(
        self,
        source: os.PathLike[str] | str | None = None,
        *,
        dest_dir: os.PathLike[str] | str | None = None,
        emit: Emit = null_emit,
        cancel: CancelToken | None = None,
    ) -> Path:
        """Copy the AppImage into ``~/Applications`` and (re)integrate it there."""
        src = Path(source) if source is not None else self.appimage()
        if src is None or not src.is_file():
            raise IntegrationError("not running from an AppImage", key="updater.reason.not_appimage")
        directory = Path(dest_dir) if dest_dir is not None else self.applications_home
        self.paths.assert_writable(directory)
        directory.mkdir(parents=True, exist_ok=True)
        dest = directory / APPIMAGE_NAME
        if dest.exists() and os.path.samefile(src, dest):
            return dest
        cancel = cancel or CancelToken()
        part = directory / f".{APPIMAGE_NAME}.part"
        total = src.stat().st_size
        done = 0
        try:
            with open(src, "rb") as fin, open(part, "wb") as fout:
                while True:
                    cancel.raise_if_cancelled()
                    chunk = fin.read(1024 * 1024)
                    if not chunk:
                        break
                    fout.write(chunk)
                    done += len(chunk)
                    emit(TaskEvent.of_progress(done / total if total else None, done_bytes=done,
                                               total_bytes=total, task="integrate"))
                fout.flush()
                os.fsync(fout.fileno())
            os.chmod(part, 0o755)
            os.replace(part, dest)
        except BaseException:
            with contextlib.suppress(OSError):
                part.unlink()
            raise
        st = self.status()
        if not st.integrated or st.managed:
            self.integrate(dest)
        emit(TaskEvent.of_done(task="integrate", data={"path": str(dest)}))
        return dest

    # ------------------------------------------------------------ helpers
    def _refresh_caches(self) -> None:
        """Best-effort ``update-desktop-database``; failures are ignored."""
        if self.run is None:
            return
        if shutil.which("update-desktop-database"):
            with contextlib.suppress(Exception):
                self.run(["update-desktop-database", os.fspath(self.applications_dir)], timeout=10.0)


def create_service(services: Any) -> Integrator:
    return Integrator(services.paths, run=services.run)


__all__ = [
    "ACTIONS",
    "APPIMAGE_NAME",
    "DESKTOP_FILE",
    "ICON_NAME",
    "ICON_SIZES",
    "MARKER_KEY",
    "IntegrationError",
    "IntegrationStatus",
    "Integrator",
    "create_service",
    "escape_value",
    "exec_line",
    "parse_desktop_entry",
    "quote_exec_arg",
    "render_desktop_entry",
]
