# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""vkd3d-proton detection, version scan and the pinned download (spec 6).

VODKA needs vkd3d-proton's ``d3d12.dll``/``d3d12core.dll``. Wine's own
builtin d3d12 (upstream vkd3d) cannot create the host device next to DXVK's
dxgi and the game stops with ``no D3D12 device 0x80004002``. Wine marks its
PE builtins with the bytes ``Wine builtin DLL`` at offset 0x40, which is how
a broken prefix is recognised (stock GE-Proton run with plain ``wine`` leaves
those in ``system32`` because the ``proton`` script never ran).

Where the DLLs come from, in the order the launch uses them:

1. ``paths.vkd3d_dir`` in launcher.json (a launcher download -> LAUNCHER,
   anything else -> CUSTOM);
2. ``VKD3D_DLL_DIR`` from linux.env / the environment (CUSTOM);
3. Proton's own ``files/lib/wine/vkd3d-proton/x86_64-windows`` when the
   engine's ``run-linux.sh`` copies it into the prefix (newer scripts that
   have ``--check``), else whatever the prefix's ``system32`` holds
   (PROTON_BUILTIN when it is a real vkd3d-proton, WINE_BUILTIN when it is
   Wine's marker DLL or missing).

No Qt imports.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from radeonvi_launcher.core.runtimes import (
    DownloadError,
    Fetcher,
    VerificationError,
    decompress_zstd,
    install_file,
    safe_extract_tar,
    sha256_file,
)
from radeonvi_launcher.core.types import (
    CancelToken,
    Emit,
    ProtonInstall,
    TaskEvent,
    Vkd3dInfo,
    Vkd3dSource,
    null_emit,
)
from radeonvi_launcher.paths import Paths, is_within

WINE_BUILTIN_MARKER = b"Wine builtin DLL"
MARKER_OFFSET = 0x40
SCAN_LIMIT = 64 << 20  # vkd3d-proton DLLs are ~6 MiB
#: Error the game logs when Wine's builtin d3d12 is loaded.
KNOWN_SYMPTOM = "host device: no D3D12 device 0x80004002"

#: VKD3D_DLL_DIR layouts run-linux.sh accepts, in its order.
LAYOUTS: tuple[tuple[str, str], ...] = (
    ("d3d12/d3d12.dll", "d3d12core/d3d12core.dll"),
    ("d3d12.dll", "d3d12core.dll"),
    ("x64/d3d12.dll", "x64/d3d12core.dll"),
)


@dataclass(frozen=True)
class PinnedRelease:
    """A vkd3d-proton release the launcher can download and verify."""

    version: str
    url: str
    sha256: str
    size: int
    top: str  # folder inside the tarball
    dll_sha256: Mapping[str, str] = field(default_factory=dict)  # x64 DLL hashes


#: HansKristian-Work/vkd3d-proton v3.2 (2026-12-04). Hashes measured from the
#: release asset; the API digest agrees.
PINNED = PinnedRelease(
    version="3.2",
    url="https://github.com/HansKristian-Work/vkd3d-proton/releases/download/v3.2/vkd3d-proton-3.2.tar.zst",
    sha256="48c7bec7ce0846d045d97998a66a9d1a34bc7643ef6dae75a3cb81e810d08d9b",
    size=5739576,
    top="vkd3d-proton-3.2",
    dll_sha256={
        "d3d12.dll": "c53ef84c0948df474b71c50c70dfd3e885101af3a5582c276a48e181e760c90b",
        "d3d12core.dll": "9718e470804f3f1bd78fa2cb6af8dbecbb1b2184d2becab35b513723be8a5340",
    },
)


# ================================================================ DLL bytes
def dll_marker(path: os.PathLike[str] | str) -> bytes | None:
    """The 16 bytes at 0x40 (NULs stripped), or None if unreadable."""
    try:
        with open(path, "rb") as fh:
            fh.seek(MARKER_OFFSET)
            return fh.read(len(WINE_BUILTIN_MARKER)).replace(b"\x00", b"")
    except OSError:
        return None


def is_wine_builtin(path: os.PathLike[str] | str) -> bool:
    """True for Wine's placeholder/builtin PE DLLs ("Wine builtin DLL" at 0x40)."""
    return dll_marker(path) == WINE_BUILTIN_MARKER


_VER_ENGINE = re.compile(rb"\x00vkd3d\x00(\d+\.\d+(?:\.\d+)?)\x00")
_VER_SPEC = re.compile(rb"vkd3d-proton[^\x00]{0,64}?v(\d+\.\d+(?:\.\d+)?(?:-\d+-g[0-9a-f]+)?)")
_VER_BUILD = re.compile(rb"\x00v(\d+\.\d+(?:\.\d+)?(?:-\d+-g[0-9a-f]+)?)[\x21-\x7e]{0,40}\x00")


def scan_version(path: os.PathLike[str] | str) -> str:
    """vkd3d-proton version embedded in a DLL, ``""`` when not found.

    Looks for, in order: the spec pattern ``vkd3d-proton ... vX.Y[.Z][-N-gHASH]``,
    a NUL-terminated build tag ``vX.Y...`` (GE builds: ``v3.2-GE-Proton``) and
    the Vulkan engine version string (``vkd3d\\0 3.2.0``). Only DLLs that
    mention ``vkd3d`` are considered.
    """
    try:
        with open(path, "rb") as fh:
            data = fh.read(SCAN_LIMIT)
    except OSError:
        return ""
    if b"vkd3d" not in data:
        return ""
    m = _VER_SPEC.search(data)
    if m:
        return m.group(1).decode("ascii")
    if b"vkd3d-proton" in data:
        m = _VER_BUILD.search(data)
        if m:
            return m.group(1).decode("ascii")
    m = _VER_ENGINE.search(data)
    return m.group(1).decode("ascii") if m else ""


def is_vkd3d_proton(path: os.PathLike[str] | str) -> bool:
    """A real (non-Wine-builtin) DLL that mentions vkd3d-proton."""
    if not os.path.isfile(path) or is_wine_builtin(path):
        return False
    try:
        with open(path, "rb") as fh:
            return b"vkd3d-proton" in fh.read(SCAN_LIMIT)
    except OSError:
        return False


def version_tuple(version: str) -> tuple[int, ...]:
    """``"2.14.1-12-gabc"`` -> ``(2, 14, 1)``; ``"vkd3d-1.1-5799-g..."`` -> ``()``."""
    m = re.match(r"v?(\d+(?:\.\d+)*)", (version or "").strip())
    if not m:
        return ()
    return tuple(int(x) for x in m.group(1).split("."))


def version_at_least(version: str, minimum: str) -> bool | None:
    """None when either side is unknown/unparseable."""
    have, want = version_tuple(version), version_tuple(minimum)
    if not have or not want:
        return None
    n = max(len(have), len(want))
    return have + (0,) * (n - len(have)) >= want + (0,) * (n - len(want))


# ================================================================ layouts
def find_layout(root: os.PathLike[str] | str | None) -> tuple[Path, Path] | None:
    """(d3d12.dll, d3d12core.dll) for a VKD3D_DLL_DIR, or None."""
    if not root:
        return None
    base = Path(root)
    for a, b in LAYOUTS:
        if (base / a).is_file() and (base / b).is_file():
            return base / a, base / b
    return None


def proton_vkd3d_dir(proton: ProtonInstall | Path | None) -> Path | None:
    """Proton's ``files/lib{,64}/wine/vkd3d-proton/x86_64-windows`` if it has both DLLs."""
    if proton is None:
        return None
    base = proton.path if isinstance(proton, ProtonInstall) else Path(proton)
    for lib in ("lib", "lib64"):
        d = base / "files" / lib / "wine" / "vkd3d-proton" / "x86_64-windows"
        if (d / "d3d12.dll").is_file() and (d / "d3d12core.dll").is_file():
            return d
    return None


def proton_vkd3d_version(proton: ProtonInstall | Path | None) -> str:
    d = proton_vkd3d_dir(proton)
    if d is None:
        return ""
    v = scan_version(d / "d3d12core.dll") or scan_version(d / "d3d12.dll")
    if v:
        return v
    # "<commit> vkd3d-proton (vkd3d-1.1-5799-g16ff748bd)"
    try:
        text = (d.parent / "version").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    m = re.search(r"\(([^)]+)\)", text)
    return m.group(1).strip() if m else ""


def installed_versions(paths: Paths) -> tuple[tuple[str, Path], ...]:
    """Launcher-managed vkd3d-proton dirs with a valid layout, newest first."""
    out: list[tuple[str, Path]] = []
    try:
        entries = list(paths.vkd3d_root.iterdir())
    except OSError:
        return ()
    for d in entries:
        if d.is_dir() and find_layout(d):
            out.append((d.name, d))
    out.sort(key=lambda item: version_tuple(item[0]), reverse=True)
    return tuple(out)


# ================================================================ overrides
def override_is_native(overrides: str, dll: str) -> bool:
    """Whether a WINEDLLOVERRIDES value loads ``dll`` native first.

    Mirrors run-linux.sh ``override_is_native``: ``d3d12=n``,
    ``d3d12,d3d12core=n,b`` and ``d3d12.dll=n`` all count.
    """
    for entry in (overrides or "").split(";"):
        names, sep, mode = entry.partition("=")
        if not sep:
            continue
        for name in names.split(","):
            name = name.strip()
            if name.lower().endswith(".dll"):
                name = name[:-4]
            if name == dll:
                return mode.strip().startswith("n")
    return False


def overrides_ok(env: Mapping[str, str]) -> bool:
    """False when the user set WINEDLLOVERRIDES without native d3d12 + d3d12core."""
    value = env.get("WINEDLLOVERRIDES", "")
    if not value:
        return True
    return override_is_native(value, "d3d12") and override_is_native(value, "d3d12core")


def engine_syncs_prefix(run_script: Path | None) -> bool | None:
    """True if the engine's run-linux.sh copies vkd3d-proton into the prefix.

    Newer scripts (with ``--check``/``--print-env``) always use vkd3d-proton
    (``d3d12=n;d3d12core=n``) and sync Proton's DLLs into ``system32``.
    None when the script cannot be read.
    """
    if run_script is None:
        return None
    try:
        text = run_script.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return "--print-env" in text and "d3d12core=n" in text and "vkd3d-proton" in text


# ================================================================ detection
@dataclass(frozen=True)
class Vkd3dState:
    """What the next launch will load, plus prefix facts for the detail text."""

    info: Vkd3dInfo
    prefix_d3d12: str = "missing"  # missing | wine_builtin | vkd3d | other
    prefix_d3d12core: str = "missing"
    appdir_dlls: tuple[str, ...] = ()  # d3d12/d3d12core/dxgi beside vodka.exe
    custom_invalid: str = ""  # a VKD3D_DLL_DIR without the layout
    engine_syncs: bool | None = None
    proton_has_vkd3d: bool = False

    @property
    def source(self) -> Vkd3dSource:
        return self.info.source


def dll_state(path: Path) -> str:
    if not path.exists():
        return "missing"
    if is_wine_builtin(path):
        return "wine_builtin"
    if is_vkd3d_proton(path):
        return "vkd3d"
    return "other"


def _src_for_dir(d: Path, paths: Paths) -> Vkd3dSource:
    return Vkd3dSource.LAUNCHER if is_within(d, paths.vkd3d_root) else Vkd3dSource.CUSTOM


def _host(root: Path, p: Path) -> Path:
    if root == Path("/") or not p.is_absolute():
        return p
    return root / p.relative_to("/")


def detect(
    *,
    paths: Paths,
    env: Mapping[str, str],
    config_dir: str | os.PathLike[str] | None = None,
    proton: ProtonInstall | None = None,
    engine_root: Path | None = None,
    exe: Path | None = None,
    prefix: Path | None = None,
    root: Path = Path("/"),
) -> Vkd3dState:
    """Work out which d3d12 the next launch loads (see module docstring).

    All paths are host paths; ``root`` maps them into a fixture tree.
    ``prefix`` defaults to ``paths.engine_prefix``.
    """
    sys32 = _host(root, prefix or paths.engine_prefix) / "drive_c" / "windows" / "system32"
    engine_root = _host(root, engine_root) if engine_root else None
    exe = _host(root, exe) if exe else None
    p12 = dll_state(sys32 / "d3d12.dll")
    p12c = dll_state(sys32 / "d3d12core.dll")
    appdir: list[str] = []
    if exe is not None:
        for name in ("d3d12", "d3d12core", "dxgi"):
            if (exe.parent / f"{name}.dll").exists():
                appdir.append(name)
    run_script = engine_root / "scripts" / "run-linux.sh" if engine_root else None
    syncs = engine_syncs_prefix(run_script)
    pdir = proton_vkd3d_dir(proton)
    common = dict(
        prefix_d3d12=p12,
        prefix_d3d12core=p12c,
        appdir_dlls=tuple(appdir),
        engine_syncs=syncs,
        proton_has_vkd3d=pdir is not None,
    )

    invalid = ""
    for raw in (config_dir, env.get("VKD3D_DLL_DIR")):
        if not raw:
            continue
        d = _host(root, Path(raw))
        if find_layout(d):
            version = _dir_version(d)
            return Vkd3dState(Vkd3dInfo(_src_for_dir(Path(raw), paths), Path(raw), version), custom_invalid=invalid, **common)
        invalid = invalid or str(raw)

    if syncs is not False:
        # New engine script (or unknown): Proton's vkd3d-proton is copied in.
        if pdir is not None:
            return Vkd3dState(
                Vkd3dInfo(Vkd3dSource.PROTON_BUILTIN, pdir, proton_vkd3d_version(proton)),
                custom_invalid=invalid,
                **common,
            )
        if p12 == "vkd3d" and p12c == "vkd3d":
            return Vkd3dState(
                Vkd3dInfo(Vkd3dSource.PROTON_BUILTIN, sys32, scan_version(sys32 / "d3d12core.dll")),
                custom_invalid=invalid,
                **common,
            )
        source = Vkd3dSource.WINE_BUILTIN if p12 == "wine_builtin" else Vkd3dSource.MISSING
        return Vkd3dState(Vkd3dInfo(source, None, ""), custom_invalid=invalid, **common)

    # Old engine script: without VKD3D_DLL_DIR it sets no d3d12 override, so
    # Wine's builtin loads unless the user forces native d3d12 onto a real
    # vkd3d-proton in system32.
    forced_native = bool(env.get("WINEDLLOVERRIDES")) and overrides_ok(env)
    if forced_native and p12 == "vkd3d" and p12c in ("vkd3d", "other"):
        return Vkd3dState(
            Vkd3dInfo(Vkd3dSource.PROTON_BUILTIN, sys32, scan_version(sys32 / "d3d12core.dll")),
            custom_invalid=invalid,
            **common,
        )
    return Vkd3dState(Vkd3dInfo(Vkd3dSource.WINE_BUILTIN, None, ""), custom_invalid=invalid, **common)


def _dir_version(d: Path) -> str:
    meta = d / "vkd3d-proton.json"
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("version"):
            return str(data["version"])
    except (OSError, ValueError):
        pass
    layout = find_layout(d)
    if not layout:
        return ""
    return scan_version(layout[1]) or scan_version(layout[0])


# ================================================================ install
def install_pinned(
    paths: Paths,
    *,
    fetcher: Fetcher,
    release: PinnedRelease = PINNED,
    emit: Emit = null_emit,
    cancel: CancelToken | None = None,
) -> Path:
    """Download + verify the pinned vkd3d-proton into ``vkd3d-proton/<ver>/``.

    Returns the VKD3D_DLL_DIR (``d3d12/d3d12.dll`` + ``d3d12core/d3d12core.dll``).
    An already verified install is reused without downloading.
    """
    target = paths.vkd3d_dir(release.version)
    paths.assert_writable(target)
    if _verified(target, release):
        emit(TaskEvent.of_done(task="vkd3d", data={"dir": str(target), "reused": True}))
        return target
    paths.downloads_dir.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="vkd3d-", dir=paths.downloads_dir))
    try:
        emit(TaskEvent.of_stage("setup.stage.downloading", text=f"vkd3d-proton {release.version}", task="vkd3d"))
        archive = fetcher.download(
            release.url,
            stage / Path(release.url).name,
            sha256=release.sha256,
            size=release.size,
            emit=emit,
            cancel=cancel,
            task="vkd3d",
        )
        if cancel is not None:
            cancel.raise_if_cancelled()
        emit(TaskEvent.of_stage("setup.stage.extracting", text=archive.name, task="vkd3d"))
        tar = stage / "vkd3d.tar"
        if archive.name.endswith(".zst"):
            decompress_zstd(archive, tar)
        else:
            tar = archive
        out = stage / "x"
        safe_extract_tar(tar, out)
        x64 = out / release.top / "x64"
        if not (x64 / "d3d12.dll").is_file():
            found = next(iter(out.glob("*/x64/d3d12.dll")), None)
            if found is None:
                raise DownloadError("vkd3d-proton archive has no x64/d3d12.dll")
            x64 = found.parent
        emit(TaskEvent.of_stage("setup.stage.verifying", text=f"vkd3d-proton {release.version}", task="vkd3d"))
        for name, want in release.dll_sha256.items():
            if sha256_file(x64 / name).lower() != want.lower():
                raise VerificationError(f"vkd3d-proton {release.version}: {name} failed SHA-256 verification")
        install_file(x64 / "d3d12.dll", target / "d3d12" / "d3d12.dll")
        install_file(x64 / "d3d12core.dll", target / "d3d12core" / "d3d12core.dll")
        (target / "vkd3d-proton.json").write_text(
            json.dumps({"version": release.version, "url": release.url, "sha256": release.sha256}, indent=2) + "\n",
            encoding="utf-8",
        )
        emit(TaskEvent.of_done(task="vkd3d", data={"dir": str(target), "reused": False}))
        return target
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _verified(target: Path, release: PinnedRelease) -> bool:
    a = target / "d3d12" / "d3d12.dll"
    b = target / "d3d12core" / "d3d12core.dll"
    try:
        return (
            sha256_file(a).lower() == release.dll_sha256["d3d12.dll"]
            and sha256_file(b).lower() == release.dll_sha256["d3d12core.dll"]
        )
    except (OSError, KeyError):
        return False


__all__ = [
    "KNOWN_SYMPTOM",
    "LAYOUTS",
    "MARKER_OFFSET",
    "PINNED",
    "WINE_BUILTIN_MARKER",
    "PinnedRelease",
    "Vkd3dState",
    "detect",
    "dll_marker",
    "dll_state",
    "engine_syncs_prefix",
    "find_layout",
    "install_pinned",
    "installed_versions",
    "is_vkd3d_proton",
    "is_wine_builtin",
    "override_is_native",
    "overrides_ok",
    "proton_vkd3d_dir",
    "proton_vkd3d_version",
    "scan_version",
    "version_at_least",
    "version_tuple",
]
