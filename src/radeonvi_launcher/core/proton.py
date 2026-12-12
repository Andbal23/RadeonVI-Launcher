# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Proton / GE-Proton discovery, ranking and the GE-Proton download (spec 6).

Scanned locations (all relative to ``home`` and ``root`` so tests can use
fixture trees):

* Steam roots: ``~/.local/share/Steam``, ``~/.steam/root``, ``~/.steam/steam``,
  Flatpak ``~/.var/app/com.valvesoftware.Steam/{data,.local/share}/Steam`` and
  Snap ``~/snap/steam/common/.local/share/Steam``; per root
  ``compatibilitytools.d/*`` and ``steamapps/common/Proton*`` of every library
  in ``steamapps/libraryfolders.vdf``;
* system dirs ``/usr/{,local/}share/steam/compatibilitytools.d``;
* the launcher's own ``proton/`` dir (used when there is no Steam).

An install is valid when ``files/bin/wine`` is executable. Symlinks such as
"Proton-GE Latest" are resolved and deduplicated by realpath. Ranking:
GE-Proton (newest first) > Proton-CachyOS > Proton Experimental > Proton N >
other.

Discovery ideas adapted from freaky-larp ``detect_protons``
(https://gitlab.com/freaky-larp-group/freaky-larp@1d40a7e, GPL-3.0).

No Qt imports.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import threading
from collections.abc import Iterable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from radeonvi_launcher.core.runtimes import DownloadError, Fetcher, safe_extract_tar
from radeonvi_launcher.core.types import (
    CancelToken,
    Emit,
    ProtonInstall,
    ProtonKind,
    TaskEvent,
    null_emit,
)
from radeonvi_launcher.paths import Paths

FLATPAK_STEAM_ID = "com.valvesoftware.Steam"

#: (relative path under $HOME, source label), native first.
STEAM_ROOTS: tuple[tuple[str, str], ...] = (
    (".local/share/Steam", "steam"),
    (".steam/root", "steam"),
    (".steam/steam", "steam"),
    (f".var/app/{FLATPAK_STEAM_ID}/data/Steam", "flatpak"),
    (f".var/app/{FLATPAK_STEAM_ID}/.local/share/Steam", "flatpak"),
    ("snap/steam/common/.local/share/Steam", "snap"),
)
SYSTEM_TOOL_DIRS: tuple[str, ...] = (
    "/usr/share/steam/compatibilitytools.d",
    "/usr/local/share/steam/compatibilitytools.d",
)
GE_RELEASES_LATEST = "https://api.github.com/repos/GloriousEggroll/proton-ge-custom/releases/latest"

#: GE-Proton11 builds before -16 crash RADV once host ray tracing starts
#: (engine run-linux.sh warning).
GE11_MIN_MINOR = 16

KIND_ORDER: Mapping[ProtonKind, int] = {
    ProtonKind.GE: 0,
    ProtonKind.CACHYOS: 1,
    ProtonKind.EXPERIMENTAL: 2,
    ProtonKind.VALVE: 3,
    ProtonKind.OTHER: 4,
}

NOTE_FLATPAK = "setup.proton.note.flatpak"
NOTE_UNREADABLE = "setup.proton.note.unreadable"
NOTE_OLD_GE = "setup.proton.note.old_ge"
NOTE_NOT_GE = "setup.proton.note.not_ge"


# ================================================================ VDF
def _vdf_tokens(text: str) -> Iterable[str]:
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
        elif ch == "/" and text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
        elif ch in "{}":
            yield ch
            i += 1
        elif ch == '"':
            i += 1
            buf: list[str] = []
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n:
                    nxt = text[i + 1]
                    buf.append({"n": "\n", "t": "\t", "\\": "\\", '"': '"'}.get(nxt, nxt))
                    i += 2
                    continue
                buf.append(text[i])
                i += 1
            i += 1
            yield "\x00" + "".join(buf)  # mark as string (may be empty)
        else:
            j = i
            while j < n and not text[j].isspace() and text[j] not in '{}"':
                j += 1
            yield "\x00" + text[i:j]
            i = j


def parse_vdf(text: str) -> dict[str, Any]:
    """Parse Valve KeyValues text (libraryfolders.vdf, config.vdf).

    Keys are kept as written; nested blocks become dicts. Malformed input
    yields whatever parsed before the error.
    """
    root: dict[str, Any] = {}
    stack: list[dict[str, Any]] = [root]
    key: str | None = None
    for tok in _vdf_tokens(text):
        if tok == "{":
            child: dict[str, Any] = {}
            if key is not None:
                stack[-1][key] = child
            stack.append(child)
            key = None
        elif tok == "}":
            if len(stack) > 1:
                stack.pop()
            key = None
        else:
            s = tok[1:]
            if key is None:
                key = s
            else:
                stack[-1][key] = s
                key = None
    return root


def library_folders(steam_root: Path) -> tuple[Path, ...]:
    """Library paths from ``steamapps/libraryfolders.vdf`` (the root itself first)."""
    out: list[Path] = [steam_root]
    vdf = steam_root / "steamapps" / "libraryfolders.vdf"
    try:
        data = parse_vdf(vdf.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return tuple(out)
    block = next((v for k, v in data.items() if k.lower() == "libraryfolders" and isinstance(v, dict)), {})
    for value in block.values():
        path = value.get("path") if isinstance(value, dict) else value if isinstance(value, str) else None
        if path and os.path.isabs(path):
            p = Path(path)
            if p not in out:
                out.append(p)
    return tuple(out)


# ================================================================ classify
def proton_label(path: Path) -> str:
    """Second field of Proton's ``version`` file (``"1796543759 GE-Proton11-17"``)."""
    try:
        first = (path / "version").read_text(encoding="utf-8", errors="replace").splitlines()[0]
    except (OSError, IndexError):
        return ""
    parts = first.split()
    return parts[-1] if len(parts) >= 2 else ""


def classify(name: str, label: str = "") -> tuple[ProtonKind, tuple[int, ...]]:
    """(kind, version) from the folder name and/or version label."""
    for text in (label, name):
        m = re.search(r"GE-Proton(\d+)-(\d+)", text or "", re.IGNORECASE)
        if m:
            return ProtonKind.GE, (int(m.group(1)), int(m.group(2)))
    joined = f"{label} {name}".lower()
    if "cachyos" in joined:
        m = re.search(r"(\d+)\.(\d+)(?:-(\d{8}))?", joined)
        ver = tuple(int(x) for x in m.groups() if x) if m else ()
        return ProtonKind.CACHYOS, ver
    if re.search(r"proton[-_ ]?ge|ge[-_ ]?proton", joined):
        return ProtonKind.GE, ()
    if "experimental" in joined:
        return ProtonKind.EXPERIMENTAL, ()
    m = re.match(r"proton\s+(\d+)(?:\.(\d+))?", name.strip(), re.IGNORECASE)
    if m:
        return ProtonKind.VALVE, tuple(int(x) for x in m.groups() if x)
    return ProtonKind.OTHER, ()


def is_valid(path: Path) -> bool:
    wine = path / "files" / "bin" / "wine"
    return wine.is_file() and os.access(wine, os.X_OK)


def _readable(path: Path) -> bool:
    wine = path / "files" / "bin" / "wine"
    return os.access(path, os.R_OK | os.X_OK) and os.access(wine, os.R_OK | os.X_OK)


def make_install(path: Path, source: str = "custom") -> ProtonInstall:
    """Build a :class:`ProtonInstall` for one folder (no validity check)."""
    label = proton_label(path)
    kind, version = classify(path.name, label)
    name = path.name
    if label and len(label) <= 32 and label.lower() not in name.lower():
        name = f"{path.name} ({label})"
    readable = _readable(path)
    notes: list[str] = []
    if source == "flatpak":
        notes.append(NOTE_FLATPAK)
    if not readable:
        notes.append(NOTE_UNREADABLE)
    if kind is ProtonKind.GE and len(version) == 2 and version[0] == 11 and version[1] < GE11_MIN_MINOR:
        notes.append(NOTE_OLD_GE)
    elif kind is not ProtonKind.GE:
        notes.append(NOTE_NOT_GE)
    return ProtonInstall(
        name=name,
        path=path,
        realpath=Path(os.path.realpath(path)),
        kind=kind,
        version=version,
        source=source,
        readable=readable,
        notes=tuple(notes),
    )


def rank_key(p: ProtonInstall) -> tuple[Any, ...]:
    return (
        0 if p.readable else 1,
        KIND_ORDER.get(p.kind, 9),
        tuple(-v for v in p.version) if p.version else (1,),
        p.name.lower(),
    )


def is_too_old(p: ProtonInstall) -> bool:
    return NOTE_OLD_GE in p.notes


# ================================================================ discovery
def _host(root: Path, path: str | Path) -> Path:
    p = Path(path)
    return p if root == Path("/") or not p.is_absolute() else root / p.relative_to("/")


def steam_roots(home: Path, root: Path = Path("/")) -> tuple[tuple[Path, str], ...]:
    """Existing Steam roots, deduplicated by realpath, native first."""
    out: list[tuple[Path, str]] = []
    seen: set[str] = set()
    for rel, source in STEAM_ROOTS:
        p = _host(root, home / rel)
        if not p.is_dir():
            continue
        real = os.path.realpath(p)
        if real in seen:
            continue
        seen.add(real)
        out.append((p, source))
    return tuple(out)


def candidate_dirs(
    home: Path, root: Path = Path("/"), launcher_dir: Path | None = None
) -> tuple[tuple[Path, str], ...]:
    """Every (folder, source) that may hold a Proton build."""
    cands: list[tuple[Path, str]] = []

    def add_children(d: Path, source: str, pattern: str | None = None) -> None:
        try:
            children = sorted(d.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return
        for c in children:
            if pattern and not c.name.lower().startswith(pattern):
                continue
            cands.append((c, source))

    for sroot, source in steam_roots(home, root):
        add_children(sroot / "compatibilitytools.d", source)
        for i, lib in enumerate(library_folders(sroot)):
            # entry 0 is the (already mapped) root; vdf paths are host paths
            lib_host = lib if i == 0 else _host(root, lib)
            add_children(lib_host / "steamapps" / "common", source, "proton")
    for sysdir in SYSTEM_TOOL_DIRS:
        add_children(_host(root, sysdir), "system")
    if launcher_dir is not None:
        add_children(launcher_dir, "launcher")
    return tuple(cands)


def discover(
    home: Path,
    *,
    root: Path = Path("/"),
    launcher_dir: Path | None = None,
    extra: Iterable[Path] = (),
) -> tuple[ProtonInstall, ...]:
    """All valid Proton installs, ranked best first."""
    found: dict[str, ProtonInstall] = {}
    cands = [*((Path(p), "custom") for p in extra), *candidate_dirs(home, root, launcher_dir)]
    for path, source in cands:
        if not is_valid(path):
            continue
        inst = make_install(path, source)
        key = str(inst.realpath)
        prev = found.get(key)
        if prev is None:
            found[key] = inst
        elif prev.path.is_symlink() and not path.is_symlink():
            found[key] = inst  # prefer the concrete folder over "… Latest" links
    return tuple(sorted(found.values(), key=rank_key))


def ntsync_env(proton: ProtonInstall | Path | None) -> dict[str, str]:
    """Env that enables ntsync when running this Proton's ``wine`` directly.

    Proton's ``proton`` script sets ``WINENTSYNC=1``; run-linux.sh runs
    ``wine`` itself, so builds whose wineserver still reads ``WINENTSYNC``
    (GE-Proton10) need it exported. Wine 11 based builds (GE-Proton11) use
    ``/dev/ntsync`` automatically and return ``{}``.
    """
    if proton is None:
        return {}
    base = proton.path if isinstance(proton, ProtonInstall) else Path(proton)
    for rel in ("files/bin/wineserver", "files/lib/wine/x86_64-unix/ntdll.so"):
        try:
            with open(base / rel, "rb") as fh:
                if b"WINENTSYNC" in fh.read(64 << 20):
                    return {"WINENTSYNC": "1"}
        except OSError:
            continue
    return {}


def select(
    installs: tuple[ProtonInstall, ...], configured: str = "", *, root: Path = Path("/")
) -> ProtonInstall | None:
    """The configured Proton (if valid), else the best readable discovered one.

    A configured folder that is not a valid Proton yields None so the caller
    can report it instead of silently using another build.
    """
    if configured:
        path = Path(os.path.expanduser(configured))
        host = _host(root, path)
        real = Path(os.path.realpath(host))
        for inst in installs:
            if inst.realpath == real:
                return replace(inst, path=host) if inst.path != host else inst
        if is_valid(host):
            return make_install(host, "custom")
        return None
    return next((p for p in installs if p.readable), installs[0] if installs else None)


# ================================================================ install
def default_install_dir(paths: Paths, root: Path = Path("/")) -> Path:
    """Where a downloaded GE-Proton goes: the first Steam root's
    ``compatibilitytools.d``, or the launcher's ``proton/`` without Steam."""
    roots = steam_roots(paths.home, root)
    if roots:
        return roots[0][0] / "compatibilitytools.d"
    return paths.proton_dir


def parse_sha512sum(text: str, filename: str) -> str:
    """Hash for ``filename`` from a ``sha512sum`` file (single-entry files too)."""
    lines = [ln.split() for ln in text.splitlines() if ln.strip()]
    for parts in lines:
        if len(parts) >= 2 and parts[-1].lstrip("*").endswith(filename):
            return parts[0].lower()
    if len(lines) == 1 and re.fullmatch(r"[0-9a-fA-F]{128}", lines[0][0]):
        return lines[0][0].lower()
    raise DownloadError(f"no SHA-512 for {filename}")


def install_ge_proton(
    dest_dir: Path,
    *,
    fetcher: Fetcher,
    stage_root: Path,
    release: Mapping[str, Any] | None = None,
    emit: Emit = null_emit,
    cancel: CancelToken | None = None,
) -> Path:
    """Download the latest GE-Proton, verify its ``.sha512sum`` and unpack it
    into ``dest_dir``. Returns the install folder (reused when present)."""
    rel = release if release is not None else fetcher.get_json(GE_RELEASES_LATEST)
    assets = {a.get("name", ""): a for a in rel.get("assets", []) if isinstance(a, dict)}
    tarball = next((n for n in assets if n.endswith(".tar.gz")), "")
    sums = next((n for n in assets if n.endswith(".sha512sum")), "")
    if not tarball or not sums:
        raise DownloadError("GE-Proton release has no .tar.gz + .sha512sum")
    name = tarball[: -len(".tar.gz")]
    if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
        raise DownloadError(f"unexpected GE-Proton asset name: {tarball}")
    target = dest_dir / name
    if is_valid(target):
        emit(TaskEvent.of_done(task="proton", data={"dir": str(target), "reused": True}))
        return target
    emit(TaskEvent.of_stage("setup.stage.downloading", text=name, task="proton"))
    sha512 = parse_sha512sum(fetcher.get_text(assets[sums]["browser_download_url"]), tarball)
    stage_root.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="proton-", dir=stage_root))
    dest_dir.mkdir(parents=True, exist_ok=True)
    unpack = Path(tempfile.mkdtemp(prefix=".rvl-unpack-", dir=dest_dir))
    try:
        archive = fetcher.download(
            assets[tarball]["browser_download_url"],
            stage / tarball,
            sha512=sha512,
            size=int(assets[tarball].get("size") or 0) or None,
            emit=emit,
            cancel=cancel,
            task="proton",
        )
        if cancel is not None:
            cancel.raise_if_cancelled()
        emit(TaskEvent.of_stage("setup.stage.extracting", text=name, task="proton"))
        safe_extract_tar(archive, unpack, "r:gz")
        top = unpack / name
        if not top.is_dir():
            dirs = [d for d in unpack.iterdir() if d.is_dir()]
            if len(dirs) != 1:
                raise DownloadError("GE-Proton archive has an unexpected layout")
            top = dirs[0]
        if not is_valid(top):
            raise DownloadError("GE-Proton archive has no files/bin/wine")
        os.replace(top, target)
        emit(TaskEvent.of_done(task="proton", data={"dir": str(target), "reused": False}))
        return target
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        shutil.rmtree(unpack, ignore_errors=True)


# ================================================================ service
class ProtonManager:
    """:class:`~radeonvi_launcher.core.services.ProtonService` implementation."""

    def __init__(
        self,
        paths: Paths,
        *,
        config: Any = None,
        root: Path = Path("/"),
    ) -> None:
        self._paths = paths
        self._config = config
        self._root = Path(root)
        self._lock = threading.Lock()
        self._cache: tuple[ProtonInstall, ...] | None = None

    def discover(self, refresh: bool = False) -> tuple[ProtonInstall, ...]:
        with self._lock:
            if self._cache is None or refresh:
                self._cache = discover(
                    self._paths.home, root=self._root, launcher_dir=self._paths.proton_dir
                )
            return self._cache

    def configured_dir(self) -> str:
        """``paths.proton_dir`` from launcher.json, else ``PROTON_DIR`` from linux.env."""
        if self._config is None:
            return ""
        value = self._config.get("paths.proton_dir") or ""
        if not value:
            try:
                value = self._config.engine_env().get("PROTON_DIR", "")
            except Exception:  # noqa: BLE001 - config may not be ready
                value = ""
        return str(value or "")

    def selected(self) -> ProtonInstall | None:
        return select(self.discover(), self.configured_dir())

    def install_latest(
        self,
        *,
        fetcher: Fetcher,
        emit: Emit = null_emit,
        cancel: CancelToken | None = None,
        release: Mapping[str, Any] | None = None,
    ) -> Path:
        dest = default_install_dir(self._paths, self._root)
        path = install_ge_proton(
            dest,
            fetcher=fetcher,
            stage_root=self._paths.downloads_dir,
            release=release,
            emit=emit,
            cancel=cancel,
        )
        self.discover(refresh=True)
        return path


def create_service(services: Any) -> ProtonManager:
    return ProtonManager(services.paths, config=getattr(services, "config", None))


__all__ = [
    "GE11_MIN_MINOR",
    "GE_RELEASES_LATEST",
    "KIND_ORDER",
    "NOTE_FLATPAK",
    "NOTE_NOT_GE",
    "NOTE_OLD_GE",
    "NOTE_UNREADABLE",
    "STEAM_ROOTS",
    "SYSTEM_TOOL_DIRS",
    "ProtonManager",
    "candidate_dirs",
    "classify",
    "create_service",
    "default_install_dir",
    "discover",
    "install_ge_proton",
    "is_too_old",
    "is_valid",
    "library_folders",
    "make_install",
    "ntsync_env",
    "parse_sha512sum",
    "parse_vdf",
    "proton_label",
    "rank_key",
    "select",
    "steam_roots",
]
