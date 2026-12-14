# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Readiness checks, fixes and the fix execution policy (spec 4.2).

Every row of the Setup & Readiness page is a :class:`Check` registered here;
every action button is a :class:`Fix` or a UI action. Conventions for
:class:`CheckResult`:

* ``detail`` is an i18n key under ``setup.`` (``detail_args`` fill it);
* ``value`` is the detected value in mono with ``$HOME`` shortened to ``~``;
* ``fix_ids`` lists :class:`Fix` ids, best first. A fix is *safe* (no root,
  not destructive) when it may run from "Fix all safe items", FIX & PLAY and
  ``--fix safe``;
* ``data["ui_actions"]`` lists actions only the UI can do:
  ``pick_game_dir``, ``pick_proton``, ``pick_engine_source``, ``add_to_steam``,
  ``open_page:<page id>``;
* ``data["hint"]`` is a distro package command to *show* (never run);
* ``data["warnings"]`` holds extra i18n keys for notes on a READY row.

Root fixes go through ``pkexec`` only, after ``ctx.confirm(plan)`` returned
True; :meth:`ReadinessManager.apply_fix` refuses them otherwise.

No Qt imports.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from radeonvi_launcher import hostenv
from radeonvi_launcher.core import hardware as hwmod
from radeonvi_launcher.core import proton as protonmod
from radeonvi_launcher.core import runtimes as rtmod
from radeonvi_launcher.core import vkd3d as vkmod
from radeonvi_launcher.core.types import (
    Check,
    CheckContext,
    CheckGroup,
    CheckResult,
    CheckStatus,
    CommandResult,
    Emit,
    EngineInfo,
    EngineMode,
    Fix,
    FixPlan,
    HardwareInfo,
    ProtonInstall,
    TaskEvent,
    Vkd3dSource,
    null_emit,
    to_jsonable,
)

GAME_EXE = "game_scarlett_master.exe"
GAME_CONFIG = "MicrosoftGame.Config"
DEFAULT_MESA_MIN = "25.0"
NTSYNC_MIN_KERNEL = (6, 14)
DISK_MIN_BYTES = 10 * 1024**3
VRAM_OK = 12 * 1024**3
VRAM_MIN = 8 * 1024**3
ROOT_FIX_TIMEOUT = 600.0
SCAN_DEPTH = 3
SCAN_MAX_DIRS = 20000

READY = CheckStatus.READY
NEEDS = CheckStatus.NEEDS_ACTION
OPTIONAL = CheckStatus.OPTIONAL
UNSUPPORTED = CheckStatus.UNSUPPORTED
ERROR = CheckStatus.ERROR


class FixError(RuntimeError):
    """A fix failed; ``key`` is an i18n key under ``setup.error.``."""

    def __init__(self, key: str, message: str = "", **args: Any) -> None:
        super().__init__(message or key)
        self.key = key
        self.args_map = args


# ================================================================ helpers
def tilde(path: str | os.PathLike[str] | None, home: Path) -> str:
    """Privacy-safe display: ``$HOME`` -> ``~``."""
    if path is None or path == "":
        return ""
    s = os.fspath(path)
    h = os.fspath(home).rstrip("/")
    if h and (s == h or s.startswith(h + "/")):
        return "~" + s[len(h) :]
    return s


def cfg(ctx: CheckContext, key: str, default: Any = None) -> Any:
    node: Any = ctx.config
    for part in key.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return default
        node = node[part]
    return node


def which(name: str, ctx: CheckContext) -> Path | None:
    """``shutil.which`` against ``ctx.env['PATH']`` inside ``ctx.root``."""
    path = ctx.env.get("PATH") or os.defpath
    for d in path.split(os.pathsep):
        if not d or not os.path.isabs(d):
            continue
        cand = ctx.host_path(Path(d) / name)
        if cand.is_file() and os.access(cand, os.X_OK):
            return cand
    return None


def run_cmd(
    ctx: CheckContext,
    argv: Sequence[str],
    timeout: float = 5.0,
    env: Mapping[str, str] | None = None,
) -> CommandResult:
    if ctx.run is None:
        return CommandResult(tuple(argv), 127, "", "no runner")
    return ctx.run(list(argv), timeout=timeout, env=env)


def os_family(root: Path = Path("/")) -> str:
    """``arch`` / ``debian`` / ``fedora`` / ``suse`` / ``other`` from os-release."""
    text = ""
    for rel in ("/etc/os-release", "/usr/lib/os-release"):
        p = Path(rel) if root == Path("/") else root / rel.lstrip("/")
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
            break
        except OSError:
            continue
    fields: dict[str, str] = {}
    for line in text.splitlines():
        k, sep, v = line.partition("=")
        if sep:
            fields[k.strip()] = v.strip().strip('"').strip("'").lower()
    ids = [fields.get("ID", ""), *fields.get("ID_LIKE", "").split()]
    for ident in ids:
        if ident in ("arch", "archlinux", "cachyos", "endeavouros", "manjaro", "steamos", "holo", "garuda"):
            return "arch"
        if ident in ("debian", "ubuntu", "linuxmint", "pop", "elementary", "zorin"):
            return "debian"
        if ident in ("fedora", "rhel", "centos", "nobara", "bazzite"):
            return "fedora"
        if ident.startswith("opensuse") or ident in ("suse", "sles"):
            return "suse"
    return "other"


#: Package hints shown (never run) per distro family.
HINTS: Mapping[str, Mapping[str, str]] = {
    "vulkan_tools": {
        "arch": "sudo pacman -S --needed vulkan-tools",
        "debian": "sudo apt install vulkan-tools",
        "fedora": "sudo dnf install vulkan-tools",
        "suse": "sudo zypper install vulkan-tools",
    },
    "radv": {
        "arch": "sudo pacman -Syu --needed vulkan-radeon lib32-vulkan-radeon",
        "debian": "sudo apt install mesa-vulkan-drivers mesa-vulkan-drivers:i386",
        "fedora": "sudo dnf install mesa-vulkan-drivers mesa-vulkan-drivers.i686",
        "suse": "sudo zypper install libvulkan_radeon libvulkan_radeon-32bit",
    },
    "mesa_update": {
        "arch": "sudo pacman -Syu",
        "debian": "sudo apt update && sudo apt full-upgrade",
        "fedora": "sudo dnf upgrade --refresh",
        "suse": "sudo zypper dup",
    },
    "gamemode": {
        "arch": "sudo pacman -S --needed gamemode lib32-gamemode",
        "debian": "sudo apt install gamemode libgamemodeauto0:i386",
        "fedora": "sudo dnf install gamemode gamemode.i686",
        "suse": "sudo zypper install gamemode libgamemodeauto0-32bit",
    },
    "lib32_gamemode": {
        "arch": "sudo pacman -S --needed lib32-gamemode",
        "debian": "sudo apt install libgamemodeauto0:i386",
        "fedora": "sudo dnf install gamemode.i686",
        "suse": "sudo zypper install libgamemodeauto0-32bit",
    },
    "gamescope": {
        "arch": "sudo pacman -S --needed gamescope",
        "debian": "sudo apt install gamescope",
        "fedora": "sudo dnf install gamescope",
        "suse": "sudo zypper install gamescope",
    },
    "mangohud": {
        "arch": "sudo pacman -S --needed mangohud lib32-mangohud",
        "debian": "sudo apt install mangohud",
        "fedora": "sudo dnf install mangohud",
        "suse": "sudo zypper install mangohud",
    },
    "power_profiles": {
        "arch": "sudo pacman -S --needed power-profiles-daemon",
        "debian": "sudo apt install power-profiles-daemon",
        "fedora": "sudo dnf install power-profiles-daemon",
        "suse": "sudo zypper install power-profiles-daemon",
    },
    "python3": {
        "arch": "sudo pacman -S --needed python",
        "debian": "sudo apt install python3",
        "fedora": "sudo dnf install python3",
        "suse": "sudo zypper install python3",
    },
}


def hint(package: str, family: str) -> str:
    return HINTS.get(package, {}).get(family, "")


def kernel_version(ctx: CheckContext) -> tuple[int, ...]:
    hw = ctx.hardware
    return hw.kernel_version if hw else ()


def resolve_prefix(ctx: CheckContext) -> Path:
    """The Wine prefix run-linux.sh uses: WINEPREFIX > STEAM_COMPAT_DATA_PATH/pfx > XDG default."""
    pfx = ctx.env.get("WINEPREFIX", "")
    if pfx and os.path.isabs(pfx):
        return Path(pfx)
    compat = ctx.env.get("STEAM_COMPAT_DATA_PATH", "")
    if compat and os.path.isabs(compat):
        return Path(compat) / "pfx"
    return ctx.paths.engine_prefix


# ================================================================ game dir
def game_dir_from(ctx: CheckContext) -> tuple[Path | None, str]:
    """(dir, origin) where origin is ``config``/``env``/``""``."""
    raw = cfg(ctx, "paths.game_dir") or ""
    if raw:
        return Path(os.path.expanduser(str(raw))), "config"
    if ctx.env.get("GAME_DIR"):
        return Path(ctx.env["GAME_DIR"]), "env"
    if ctx.env.get("GAME_EXE"):
        return Path(ctx.env["GAME_EXE"]).parent, "env"
    return None, ""


def is_game_dir(path: Path) -> bool:
    return (path / GAME_EXE).is_file()


def scan_bases(paths: Any, root: Path = Path("/"), env: Mapping[str, str] | None = None) -> list[Path]:
    """Folders auto-scan looks into (spec 4.2)."""
    env = env or {}

    def host(p: Path) -> Path:
        return p if root == Path("/") else root / p.relative_to("/")

    home = paths.home
    bases: list[Path] = [host(home / "Games"), host(home / "games")]
    for sroot, _source in protonmod.steam_roots(home, root):
        for i, lib in enumerate(protonmod.library_folders(sroot)):
            lib_host = lib if i == 0 else host(lib)
            bases.append(lib_host / "steamapps" / "common")
    for top in ("/mnt", "/media"):
        try:
            bases.extend(sorted(p for p in host(Path(top)).iterdir() if p.is_dir()))
        except OSError:
            pass
    user = env.get("USER") or os.path.basename(os.fspath(home))
    try:
        bases.extend(sorted(p for p in host(Path("/run/media") / user).iterdir() if p.is_dir()))
    except OSError:
        pass
    out: list[Path] = []
    seen: set[str] = set()
    for b in bases:
        real = os.path.realpath(b)
        if real not in seen and b.is_dir():
            seen.add(real)
            out.append(b)
    return out


def scan_game_dirs(
    bases: Iterable[Path], depth: int = SCAN_DEPTH, cancel: Any = None
) -> list[Path]:
    """Folders containing the game exe, best first (with MicrosoftGame.Config, shortest)."""
    found: dict[str, Path] = {}
    visited = 0
    for base in bases:
        stack: list[tuple[Path, int]] = [(base, 0)]
        while stack:
            if cancel is not None and getattr(cancel, "cancelled", False):
                return list(found.values())
            d, level = stack.pop()
            visited += 1
            if visited > SCAN_MAX_DIRS:
                break
            if is_game_dir(d):
                found.setdefault(os.path.realpath(d), d)
                continue
            if level >= depth:
                continue
            try:
                children = [
                    c for c in d.iterdir() if c.is_dir() and not c.is_symlink() and not c.name.startswith(".")
                ]
            except OSError:
                continue
            stack.extend((c, level + 1) for c in sorted(children, reverse=True))
    return sorted(found.values(), key=lambda p: (not (p / GAME_CONFIG).is_file(), len(str(p)), str(p)))


# ================================================================ probe memo
class Probe:
    """Per-run memo of expensive facts shared by several checks."""

    def __init__(self, mgr: ReadinessManager, ctx: CheckContext) -> None:
        self.mgr = mgr
        self.ctx = ctx
        self._memo: dict[str, Any] = {}

    def _get(self, key: str, fn: Callable[[], Any]) -> Any:
        if key not in self._memo:
            self._memo[key] = fn()
        return self._memo[key]

    @property
    def hardware(self) -> HardwareInfo:
        def load() -> HardwareInfo:
            if self.ctx.hardware is not None:
                return self.ctx.hardware
            return hwmod.probe(sysfs=self.ctx.sysfs, root=self.ctx.root, env=self.ctx.env, run=self.ctx.run)

        return self._get("hardware", load)

    @property
    def engine(self) -> EngineInfo:
        return self._get("engine", self.mgr.engine_info)

    @property
    def protons(self) -> tuple[ProtonInstall, ...]:
        return self._get(
            "protons",
            lambda: protonmod.discover(
                self.ctx.paths.home, root=self.ctx.root, launcher_dir=self.ctx.paths.proton_dir
            ),
        )

    @property
    def proton_configured(self) -> str:
        return str(cfg(self.ctx, "paths.proton_dir") or self.ctx.env.get("PROTON_DIR", "") or "")

    @property
    def proton(self) -> ProtonInstall | None:
        return self._get(
            "proton", lambda: protonmod.select(self.protons, self.proton_configured, root=self.ctx.root)
        )

    @property
    def vkd3d(self) -> vkmod.Vkd3dState:
        def load() -> vkmod.Vkd3dState:
            eng = self.engine
            return vkmod.detect(
                paths=self.ctx.paths,
                env=self.ctx.env,
                config_dir=cfg(self.ctx, "paths.vkd3d_dir") or None,
                proton=self.proton,
                engine_root=eng.root,
                exe=eng.exe,
                prefix=resolve_prefix(self.ctx),
                root=self.ctx.root,
            )

        return self._get("vkd3d", load)

    @property
    def vulkan(self) -> tuple[tuple[hwmod.VulkanDevice, ...], int]:
        def load() -> tuple[tuple[hwmod.VulkanDevice, ...], int]:
            text, rc = hwmod.run_vulkaninfo(self.ctx.run)
            return hwmod.parse_vulkaninfo_summary(text), rc

        return self._get("vulkan", load)

    @property
    def family(self) -> str:
        return self._get("family", lambda: os_family(self.ctx.root))

    def gamemode_usable(self) -> bool:
        if self.ctx.env.get("LARP_GAMEMODE", "1") == "0":
            return False
        if which("gamemoderun", self.ctx) is None:
            return False
        exists, member = group_membership("gamemode", self.ctx)
        return member or not exists


def group_membership(group: str, ctx: CheckContext) -> tuple[bool, bool]:
    """(group exists, current user is a member)."""
    user = ctx.env.get("USER") or ctx.env.get("LOGNAME") or ""
    gid: int | None = None
    members: list[str] = []
    try:
        text = ctx.host_path(Path("/etc/group")).read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    for line in text.splitlines():
        parts = line.split(":")
        if len(parts) >= 4 and parts[0] == group:
            try:
                gid = int(parts[2])
            except ValueError:
                gid = None
            members = [m for m in parts[3].split(",") if m]
            break
    if gid is None and ctx.root == Path("/"):
        res = run_cmd(ctx, ["getent", "group", group])
        if res.ok and res.stdout.strip():
            parts = res.stdout.strip().split(":")
            if len(parts) >= 4:
                try:
                    gid = int(parts[2])
                except ValueError:
                    gid = None
                members = [m for m in parts[3].split(",") if m]
    if gid is None:
        return False, False
    if user and user in members:
        return True, True
    if ctx.root == Path("/"):
        try:
            if gid in os.getgroups() or gid == os.getgid():
                return True, True
        except OSError:
            pass
    return True, False


def _hostp(ctx: CheckContext, p: Path | str) -> Path:
    return ctx.host_path(Path(p))


def _result(status: CheckStatus, detail: str, value: str = "", fix_ids: Sequence[str] = (), **data: Any) -> CheckResult:
    args = data.pop("args", {})
    return CheckResult(status, detail=detail, value=value, fix_ids=tuple(fix_ids), detail_args=args, data=data)


# ================================================================ checks
class _Check(Check):
    """Base: holds the manager so checks can reach services and the probe memo."""

    def __init__(self, mgr: ReadinessManager) -> None:
        self.mgr = mgr

    def probe(self, ctx: CheckContext) -> Probe:
        return self.mgr.probe_for(ctx)


class GameDirCheck(_Check):
    id = "game_dir"
    group = CheckGroup.REQUIRED
    title_key = "setup.check.game_dir.title"
    why_key = "setup.check.game_dir.why"
    order = 10

    def run(self, ctx: CheckContext) -> CheckResult:
        home = ctx.paths.home
        d, origin = game_dir_from(ctx)
        actions = ("pick_game_dir",)
        if d is None:
            return _result(NEEDS, "setup.game_dir.detail.unset", fix_ids=("game_dir_scan",), ui_actions=actions)
        host = _hostp(ctx, d)
        if not host.is_dir():
            return _result(
                NEEDS, "setup.game_dir.detail.missing_dir", tilde(d, home), ("game_dir_scan",),
                ui_actions=actions, origin=origin,
            )
        if not is_game_dir(host):
            return _result(
                NEEDS, "setup.game_dir.detail.no_exe", tilde(d, home), ("game_dir_scan",),
                ui_actions=actions, origin=origin, args={"exe": GAME_EXE},
            )
        warnings = [] if (host / GAME_CONFIG).is_file() else ["setup.game_dir.warn.no_config"]
        return _result(READY, "setup.game_dir.detail.ok", tilde(d, home), ui_actions=actions,
                       origin=origin, warnings=warnings, path=str(d))


class EngineCheck(_Check):
    id = "engine"
    group = CheckGroup.REQUIRED
    title_key = "setup.check.engine.title"
    why_key = "setup.check.engine.why"
    order = 20

    def run(self, ctx: CheckContext) -> CheckResult:
        info = self.probe(ctx).engine
        home = ctx.paths.home
        actions = ("pick_engine_source", "open_page:engine")
        if info.mode is EngineMode.NONE or info.root is None:
            return _result(NEEDS, "setup.engine.detail.none", fix_ids=("engine_download", "engine_build"),
                           ui_actions=actions)
        exe = info.exe if info.exe is not None else None
        if exe is None or not _hostp(ctx, exe).is_file():
            fixes = ("engine_build",) if info.mode is EngineMode.SOURCE else ("engine_download",)
            return _result(NEEDS, "setup.engine.detail.no_exe", tilde(info.root, home), fixes,
                           ui_actions=actions, mode=info.mode.value)
        if info.mode is EngineMode.RELEASE and info.integrity_ok is False:
            return _result(NEEDS, "setup.engine.detail.integrity", _engine_value(info, home),
                           ("engine_download",), ui_actions=actions, mode=info.mode.value)
        detail = "setup.engine.detail.release" if info.mode is EngineMode.RELEASE else "setup.engine.detail.source"
        return _result(READY, detail, _engine_value(info, home), ui_actions=("open_page:engine",),
                       mode=info.mode.value, args={"tag": info.tag or "?", "commit": (info.commit or "")[:9]})


def _engine_value(info: EngineInfo, home: Path) -> str:
    bits = []
    if info.mode is EngineMode.RELEASE:
        bits.append(info.tag or "release")
    else:
        bits.append("source")
    if info.commit:
        bits.append(info.commit[:9])
    if info.root is not None:
        bits.append(tilde(info.root, home))
    return " · ".join(bits)


def newest_mtime(paths: Iterable[Path], *, suffixes: tuple[str, ...] = (), limit: int = 50000) -> float:
    """Newest mtime of files under ``paths`` (dirs walked; ``target``/``.git`` skipped)."""
    best = 0.0
    seen = 0
    for p in paths:
        if p.is_file():
            try:
                best = max(best, p.stat().st_mtime)
            except OSError:
                pass
            continue
        for dirpath, dirnames, filenames in os.walk(p):
            dirnames[:] = [d for d in dirnames if d not in ("target", ".git", "node_modules", "__pycache__")]
            for f in filenames:
                if suffixes and not f.endswith(suffixes):
                    continue
                seen += 1
                if seen > limit:
                    return best
                try:
                    best = max(best, os.stat(os.path.join(dirpath, f)).st_mtime)
                except OSError:
                    pass
    return best


class EngineFreshCheck(_Check):
    id = "engine_fresh"
    group = CheckGroup.RECOMMENDED
    title_key = "setup.check.engine_fresh.title"
    why_key = "setup.check.engine_fresh.why"
    order = 30
    depends_on = ("engine",)

    def run(self, ctx: CheckContext) -> CheckResult:
        info = self.probe(ctx).engine
        if info.mode is not EngineMode.SOURCE or info.root is None or info.exe is None:
            return _result(READY, "setup.engine_fresh.detail.not_source")
        fresh = info.fresh
        if fresh is None:
            fresh = source_is_fresh(_hostp(ctx, info.root), _hostp(ctx, info.exe), ctx)
        if fresh is None:
            return _result(OPTIONAL, "setup.engine_fresh.detail.unknown")
        if fresh:
            return _result(READY, "setup.engine_fresh.detail.ok")
        return _result(NEEDS, "setup.engine_fresh.detail.stale", fix_ids=("engine_build",))


def source_is_fresh(root: Path, exe: Path, ctx: CheckContext | None = None) -> bool | None:
    """vodka.exe newer than ``crates/** apps/** Cargo.lock`` and the last commit."""
    try:
        exe_m = exe.stat().st_mtime
    except OSError:
        return None
    src = newest_mtime([root / "crates", root / "apps", root / "Cargo.lock"],
                       suffixes=(".rs", ".toml", ".lock", ".hlsl", ".hlsli", ".h", ".c"))
    if ctx is not None and ctx.run is not None and (root / ".git").exists():
        res = run_cmd(ctx, ["git", "-C", str(root), "log", "-1", "--format=%ct"])
        if res.ok and res.stdout.strip().isdigit():
            src = max(src, float(res.stdout.strip()))
    if src == 0.0:
        return None
    return exe_m + 1 >= src


def shader_replace_dir(
    exe: Path, env: Mapping[str, str], host: Callable[[Path], Path] = lambda p: p
) -> Path | None:
    """Where vodka.exe looks for replacement DXILs (crates/larp-gpu shader_replace.rs).

    ``exe`` is already a host path; ``host`` maps ``LARP_SHADER_REPLACE``.
    """
    raw = env.get("LARP_SHADER_REPLACE", "")
    if raw:
        if re.match(r"^[A-Za-z]:\\", raw):  # Z:\home\... -> /home/...
            if raw[0].upper() == "Z":
                return host(Path(raw[2:].replace("\\", "/")))
            return None
        p = Path(raw)
        return host(p) if p.is_absolute() else exe.parent / p
    for cand in (exe.parent / "shader-replace", exe.parent.parent.parent / "shader-replace"):
        if cand.is_dir():
            return cand
    return None


class DxilCheck(_Check):
    id = "dxil"
    group = CheckGroup.REQUIRED
    title_key = "setup.check.dxil.title"
    why_key = "setup.check.dxil.why"
    order = 25
    depends_on = ("engine",)

    def run(self, ctx: CheckContext) -> CheckResult:
        info = self.probe(ctx).engine
        if info.root is None or info.exe is None:
            return _result(NEEDS, "setup.dxil.detail.no_engine", fix_ids=("engine_download", "engine_build"))
        rebuild = ("engine_build",) if info.mode is EngineMode.SOURCE else ("engine_download",)
        exe = _hostp(ctx, info.exe)
        d = shader_replace_dir(exe, ctx.env, ctx.host_path)
        if d is None or not d.is_dir():
            return _result(NEEDS, "setup.dxil.detail.missing", fix_ids=rebuild)
        dxils = list(d.glob("*.dxil"))
        heap2m = list((d / "heap-2097152").glob("*.dxil"))
        value = f"{len(dxils)} DXIL · 2M {len(heap2m)}"
        if not dxils:
            return _result(NEEDS, "setup.dxil.detail.empty", value, rebuild)
        if info.mode is EngineMode.RELEASE:
            missing = manifest_missing(_hostp(ctx, info.root), "shader-replace/")
            if missing:
                return _result(NEEDS, "setup.dxil.detail.manifest", value, rebuild, args={"count": len(missing)})
        else:
            src = newest_mtime([_hostp(ctx, info.root) / "shaders"], suffixes=(".hlsl", ".hlsli"))
            built = max((p.stat().st_mtime for p in dxils), default=0.0)
            if src and built and src > built + 1:
                return _result(NEEDS, "setup.dxil.detail.stale", value, rebuild)
        return _result(READY, "setup.dxil.detail.ok", value, args={"count": len(dxils), "count2m": len(heap2m)})


def manifest_missing(root: Path, prefix: str) -> list[str]:
    """Files under ``prefix`` that ENGINE_MANIFEST.json lists but the tree lacks."""
    try:
        data = json.loads((root / "ENGINE_MANIFEST.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, Mapping):
        return []
    out = []
    for rel in files:
        r = str(rel)
        if (r.startswith(prefix) or r.startswith("target/" + prefix)) and not (root / r).is_file():
            out.append(r)
    return out


class ProtonCheck(_Check):
    id = "proton"
    group = CheckGroup.REQUIRED
    title_key = "setup.check.proton.title"
    why_key = "setup.check.proton.why"
    order = 40

    def run(self, ctx: CheckContext) -> CheckResult:
        pr = self.probe(ctx)
        home = ctx.paths.home
        sel = pr.proton
        configured = pr.proton_configured
        actions = ("pick_proton",)
        if sel is None and configured:
            fixes = ("proton_auto",) if pr.protons else ("proton_download",)
            return _result(NEEDS, "setup.proton.detail.configured_invalid", tilde(configured, home), fixes,
                           ui_actions=actions)
        if sel is None:
            return _result(NEEDS, "setup.proton.detail.none", fix_ids=("proton_download",), ui_actions=actions)
        value = f"{sel.name} · {tilde(sel.path.parent, home)}"
        data = {"ui_actions": actions, "kind": sel.kind.value, "path": str(sel.path),
                "ntsync_env": protonmod.ntsync_env(sel)}
        if not sel.readable:
            return _result(NEEDS, "setup.proton.detail.unreadable", value, ("proton_download",), **data)
        if protonmod.is_too_old(sel):
            return _result(NEEDS, "setup.proton.detail.old_ge", value, ("proton_download",),
                           args={"name": sel.name, "min": f"GE-Proton11-{protonmod.GE11_MIN_MINOR}"}, **data)
        warnings = [n for n in sel.notes if n in (protonmod.NOTE_NOT_GE, protonmod.NOTE_FLATPAK)]
        return _result(READY, "setup.proton.detail.ok", value, warnings=warnings, args={"name": sel.name}, **data)


class Vkd3dCheck(_Check):
    id = "vkd3d"
    group = CheckGroup.REQUIRED
    title_key = "setup.check.vkd3d.title"
    why_key = "setup.check.vkd3d.why"
    order = 50

    def run(self, ctx: CheckContext) -> CheckResult:
        pr = self.probe(ctx)
        st = pr.vkd3d
        info = st.info
        home = ctx.paths.home
        need_min = str(pr.engine.requires.get("vkd3d_min", "") or "")
        base = {
            "source": info.source.value,
            "prefix_d3d12": st.prefix_d3d12,
            "prefix_d3d12core": st.prefix_d3d12core,
            "engine_syncs": st.engine_syncs,
            "symptom": vkmod.KNOWN_SYMPTOM,
        }
        if "d3d12" in st.appdir_dlls or "d3d12core" in st.appdir_dlls:
            return _result(NEEDS, "setup.vkd3d.detail.appdir", "", ui_actions=("open_page:engine",),
                           args={"dlls": ", ".join(st.appdir_dlls)}, **base)
        if st.custom_invalid:
            return _result(NEEDS, "setup.vkd3d.detail.custom_invalid", tilde(st.custom_invalid, home),
                           ("vkd3d_download",), **base)
        if info.source is Vkd3dSource.WINE_BUILTIN:
            return _result(NEEDS, "setup.vkd3d.detail.wine_builtin", "Wine builtin d3d12", ("vkd3d_download",),
                           args={"symptom": vkmod.KNOWN_SYMPTOM}, **base)
        if info.source is Vkd3dSource.MISSING:
            return _result(NEEDS, "setup.vkd3d.detail.missing", "", ("vkd3d_download",),
                           args={"symptom": vkmod.KNOWN_SYMPTOM}, **base)
        where = {
            Vkd3dSource.CUSTOM: "custom",
            Vkd3dSource.LAUNCHER: "launcher",
            Vkd3dSource.PROTON_BUILTIN: pr.proton.name if pr.proton else "Proton",
        }.get(info.source, info.source.value)
        value = f"vkd3d-proton {info.version or '?'} · {where}"
        if need_min and vkmod.version_at_least(info.version, need_min) is False:
            return _result(NEEDS, "setup.vkd3d.detail.too_old", value, ("vkd3d_download",),
                           args={"version": info.version, "min": need_min}, **base)
        detail = {
            Vkd3dSource.CUSTOM: "setup.vkd3d.detail.custom",
            Vkd3dSource.LAUNCHER: "setup.vkd3d.detail.launcher",
            Vkd3dSource.PROTON_BUILTIN: "setup.vkd3d.detail.proton",
        }[info.source]
        warnings: list[str] = []
        if info.source is Vkd3dSource.PROTON_BUILTIN and st.prefix_d3d12 == "wine_builtin":
            warnings.append("setup.vkd3d.warn.prefix_synced")
        return _result(READY, detail, value, warnings=warnings,
                       args={"version": info.version or "?", "where": where},
                       dir=str(info.dir) if info.dir else "", **base)


class DllOverridesCheck(_Check):
    id = "dll_overrides"
    group = CheckGroup.REQUIRED
    title_key = "setup.check.dll_overrides.title"
    why_key = "setup.check.dll_overrides.why"
    order = 55

    def run(self, ctx: CheckContext) -> CheckResult:
        value = ctx.env.get("WINEDLLOVERRIDES", "")
        if not value:
            return _result(READY, "setup.dll_overrides.detail.default")
        if vkmod.overrides_ok(ctx.env):
            return _result(READY, "setup.dll_overrides.detail.user_ok", "WINEDLLOVERRIDES")
        return _result(NEEDS, "setup.dll_overrides.detail.bad", "WINEDLLOVERRIDES",
                       ui_actions=("open_page:settings",), args={"needed": "d3d12=n;d3d12core=n"})


class D3dcompiler47Check(_Check):
    id = "d3dcompiler_47"
    group = CheckGroup.RECOMMENDED
    title_key = "setup.check.d3dcompiler_47.title"
    why_key = "setup.check.d3dcompiler_47.why"
    order = 125

    def run(self, ctx: CheckContext) -> CheckResult:
        home = ctx.paths.home
        pr = self.probe(ctx)
        raw_rt = cfg(ctx, "paths.runtime_dir") or ctx.env.get("VODKA_RUNTIME_DIR", "")
        rt_dir = Path(os.path.expanduser(str(raw_rt))) if raw_rt else (pr.engine.root or ctx.paths.runtime_dir)
        rt_dll = _hostp(ctx, rt_dir / "d3dcompiler_47.dll")
        rt_native = rt_dll.is_file() and not vkmod.is_wine_builtin(rt_dll)

        prefix = resolve_prefix(ctx)
        pfx_dll = _hostp(ctx, prefix / "drive_c" / "windows" / "system32" / "d3dcompiler_47.dll")
        pfx_exists = pfx_dll.is_file()
        pfx_builtin = pfx_exists and vkmod.is_wine_builtin(pfx_dll)
        pfx_native = pfx_exists and not pfx_builtin

        gpu = pr.hardware.gpu
        is_rdna2 = gpu is not None and gpu.arch == "RDNA2"
        copy_srv = (ctx.env.get("LARP_RT_COPY_SRV") == "1") or (
            is_rdna2 and ctx.env.get("LARP_RT_COPY_SRV", "1") == "1"
        )
        rt_disp = tilde(rt_dir, home)

        if pfx_native:
            return _result(READY, "setup.d3dcompiler_47.detail.ok", "native", args={"dir": rt_disp})
        if rt_native:
            warnings = ["setup.d3dcompiler_47.warn.prefix_synced"] if pfx_builtin else []
            return _result(
                READY,
                "setup.d3dcompiler_47.detail.runtime_sync",
                tilde(rt_dll, home),
                warnings=warnings,
                args={"dir": rt_disp},
            )
        if copy_srv:
            val = "Wine builtin" if pfx_builtin else "LARP_RT_COPY_SRV=1"
            return _result(OPTIONAL, "setup.d3dcompiler_47.detail.rdna2_copy_srv", val, args={"dir": rt_disp})
        if pfx_builtin:
            return _result(NEEDS, "setup.d3dcompiler_47.detail.wine_builtin", "Wine builtin", args={"dir": rt_disp})
        return _result(OPTIONAL, "setup.d3dcompiler_47.detail.missing", "", args={"dir": rt_disp})


class RuntimeDllsCheck(_Check):
    id = "runtime_dlls"
    group = CheckGroup.REQUIRED
    title_key = "setup.check.runtime_dlls.title"
    why_key = "setup.check.runtime_dlls.why"
    order = 60

    def run(self, ctx: CheckContext) -> CheckResult:
        home = ctx.paths.home
        raw = cfg(ctx, "paths.runtime_dir") or ctx.env.get("VODKA_RUNTIME_DIR", "")
        eng = self.probe(ctx).engine
        d: Path | None = Path(os.path.expanduser(str(raw))) if raw else eng.root
        if d is None:
            return _result(NEEDS, "setup.runtime_dlls.detail.unset", fix_ids=("runtime_download",))
        host = _hostp(ctx, d)
        status = rtmod.verify(host, hash_cache=self.mgr.hash_cache)
        value = tilde(d, home)
        if status.verified:
            return _result(READY, "setup.runtime_dlls.detail.ok", value)
        launcher_dir = os.path.realpath(_hostp(ctx, ctx.paths.runtime_dir)) == os.path.realpath(host)
        if status.layout_ok and not launcher_dir:
            return _result(READY, "setup.runtime_dlls.detail.unpinned", value,
                           warnings=["setup.runtime_dlls.warn.unpinned"],
                           components=list(status.problem_components))
        return _result(NEEDS, "setup.runtime_dlls.detail.missing", value, ("runtime_download",),
                       components=list(status.problem_components),
                       args={"components": ", ".join(status.problem_components) or "fsr, xess, SDL3"})


class VulkanRadvCheck(_Check):
    id = "vulkan_radv"
    group = CheckGroup.REQUIRED
    title_key = "setup.check.vulkan_radv.title"
    why_key = "setup.check.vulkan_radv.why"
    order = 70

    def run(self, ctx: CheckContext) -> CheckResult:
        pr = self.probe(ctx)
        hw = pr.hardware
        gpu = hw.gpu
        fam = pr.family
        if gpu is not None and not gpu.is_amd:
            return _result(UNSUPPORTED, "setup.vulkan_radv.detail.not_amd", gpu.name or gpu.pci_id)
        devices, rc = pr.vulkan
        if rc == 127:
            icd = any(
                _hostp(ctx, p).is_file()
                for p in (
                    "/usr/share/vulkan/icd.d/radeon_icd.x86_64.json",
                    "/usr/share/vulkan/icd.d/radeon_icd.json",
                    "/etc/vulkan/icd.d/radeon_icd.x86_64.json",
                )
            )
            if gpu is not None and gpu.driver == "amdgpu" and icd:
                return _result(READY, "setup.vulkan_radv.detail.no_vulkaninfo", gpu.name,
                               hint=hint("vulkan_tools", fam), warnings=["setup.vulkan_radv.warn.no_vulkaninfo"])
            return _result(NEEDS, "setup.vulkan_radv.detail.no_radv", gpu.name if gpu else "",
                           hint=hint("radv", fam) or hint("vulkan_tools", fam))
        if rc != 0 and not devices:
            return _result(ERROR, "setup.vulkan_radv.detail.failed", "", hint=hint("vulkan_tools", fam),
                           args={"code": rc})
        amd = [d for d in devices if d.vendor_id == 0x1002 and not d.is_cpu]
        radv = [d for d in amd if d.is_radv]
        if radv:
            d = radv[0]
            name = hwmod._clean_device_name(d.name)  # noqa: SLF001 - same package
            return _result(READY, "setup.vulkan_radv.detail.ok", f"{name} · RADV · Vulkan {d.api_version}",
                           args={"name": name})
        if amd:
            return _result(NEEDS, "setup.vulkan_radv.detail.not_radv", amd[0].driver_name,
                           hint=hint("radv", fam))
        if gpu is None and not devices:
            return _result(NEEDS, "setup.vulkan_radv.detail.no_gpu", hint=hint("radv", fam))
        return _result(UNSUPPORTED, "setup.vulkan_radv.detail.not_amd",
                       devices[0].name if devices else (gpu.name if gpu else ""))


class MesaCheck(_Check):
    id = "mesa"
    group = CheckGroup.RECOMMENDED
    title_key = "setup.check.mesa.title"
    why_key = "setup.check.mesa.why"
    order = 80

    def run(self, ctx: CheckContext) -> CheckResult:
        pr = self.probe(ctx)
        hw = pr.hardware
        if hw.gpu is not None and not hw.gpu.is_amd:
            return _result(UNSUPPORTED, "setup.mesa.detail.not_amd")
        version = hw.mesa_version
        if not version:
            devices, _rc = pr.vulkan
            version = next((d.mesa_version for d in devices if d.is_radv and d.mesa_version), "")
        minimum = str(pr.engine.requires.get("mesa_min", "") or DEFAULT_MESA_MIN)
        if not version:
            return _result(OPTIONAL, "setup.mesa.detail.unknown", hint=hint("vulkan_tools", pr.family))
        ok = vkmod.version_at_least(version, minimum)
        if ok is False:
            return _result(NEEDS, "setup.mesa.detail.old", f"Mesa {version}", hint=hint("mesa_update", pr.family),
                           args={"version": version, "min": minimum})
        return _result(READY, "setup.mesa.detail.ok", f"Mesa {version}", args={"version": version, "min": minimum})


class NtsyncCheck(_Check):
    id = "ntsync"
    group = CheckGroup.RECOMMENDED
    title_key = "setup.check.ntsync.title"
    why_key = "setup.check.ntsync.why"
    order = 90

    def run(self, ctx: CheckContext) -> CheckResult:
        pr = self.probe(ctx)
        hw = pr.hardware
        kv = hw.kernel_version
        present, rw = hwmod.ntsync_state(ctx.root)
        env_needed = protonmod.ntsync_env(pr.proton)
        data = {"env": env_needed}
        value = f"kernel {hw.kernel.split('-', 1)[0]}" if hw.kernel else ""
        if present and rw:
            warnings = ["setup.ntsync.warn.env"] if env_needed else []
            return _result(READY, "setup.ntsync.detail.ok", f"/dev/ntsync · {value}".rstrip(" ·"),
                           warnings=warnings, args={"env": " ".join(f"{k}={v}" for k, v in env_needed.items())},
                           **data)
        if kv and kv < NTSYNC_MIN_KERNEL:
            return _result(NEEDS, "setup.ntsync.detail.kernel_old", value,
                           args={"min": ".".join(map(str, NTSYNC_MIN_KERNEL))}, **data)
        if present:
            return _result(NEEDS, "setup.ntsync.detail.no_access", "/dev/ntsync", ("ntsync_access",), **data)
        return _result(NEEDS, "setup.ntsync.detail.not_loaded", value, ("ntsync_load",), **data)


class RebarCheck(_Check):
    id = "rebar"
    group = CheckGroup.RECOMMENDED
    title_key = "setup.check.rebar.title"
    why_key = "setup.check.rebar.why"
    order = 100

    def run(self, ctx: CheckContext) -> CheckResult:
        hw = self.probe(ctx).hardware
        gpu = hw.gpu
        if gpu is None:
            return _result(OPTIONAL, "setup.rebar.detail.unknown")
        if not gpu.is_amd:
            return _result(UNSUPPORTED, "setup.rebar.detail.not_amd")
        state = gpu.rebar
        if state is None and ctx.root == Path("/"):
            fallback = getattr(self.mgr.hardware_service(), "vulkan_rebar", None)
            if callable(fallback):
                try:
                    state = fallback()
                except Exception:  # noqa: BLE001
                    state = None
        bar = hwmod.format_bytes(gpu.bar0_bytes) if gpu.bar0_bytes else ""
        if state is True:
            return _result(READY, "setup.rebar.detail.on", f"BAR {bar}".strip() if bar else "on")
        if state is False:
            return _result(NEEDS, "setup.rebar.detail.off", f"BAR {bar}".strip() if bar else "off")
        return _result(OPTIONAL, "setup.rebar.detail.unknown")


LIB32_GAMEMODE = (
    "/usr/lib32/libgamemodeauto.so.0",
    "/usr/lib/i386-linux-gnu/libgamemodeauto.so.0",
    "/usr/lib/libgamemodeauto.so.0",
)


class GamemodeCheck(_Check):
    id = "gamemode"
    group = CheckGroup.RECOMMENDED
    title_key = "setup.check.gamemode.title"
    why_key = "setup.check.gamemode.why"
    order = 110

    def run(self, ctx: CheckContext) -> CheckResult:
        pr = self.probe(ctx)
        fam = pr.family
        if ctx.env.get("LARP_GAMEMODE", "1") == "0":
            return _result(OPTIONAL, "setup.gamemode.detail.disabled")
        runner = which("gamemoderun", ctx)
        if runner is None:
            return _result(NEEDS, "setup.gamemode.detail.missing", hint=hint("gamemode", fam))
        exists, member = group_membership("gamemode", ctx)
        if exists and not member:
            return _result(NEEDS, "setup.gamemode.detail.not_in_group", "gamemoderun", ("gamemode_group",),
                           args={"group": "gamemode"})
        warnings = []
        data: dict[str, Any] = {}
        if fam != "fedora" and not any(_hostp(ctx, p).exists() for p in LIB32_GAMEMODE[:2]):
            warnings.append("setup.gamemode.warn.lib32")
            data["hint"] = hint("lib32_gamemode", fam)
        return _result(READY, "setup.gamemode.detail.ok", "gamemoderun", warnings=warnings, **data)


class CpuGovernorCheck(_Check):
    id = "cpu_governor"
    group = CheckGroup.RECOMMENDED
    title_key = "setup.check.cpu_governor.title"
    why_key = "setup.check.cpu_governor.why"
    order = 120

    def run(self, ctx: CheckContext) -> CheckResult:
        pr = self.probe(ctx)
        hw = pr.hardware
        gov, epp, drv = hw.governor, hw.epp, hw.scaling_driver
        if not gov:
            return _result(OPTIONAL, "setup.cpu_governor.detail.unknown")
        value = " · ".join(x for x in (gov, epp, drv) if x)
        if gov != "powersave":
            return _result(READY, "setup.cpu_governor.detail.ok", value, args={"governor": gov})
        if epp and epp not in ("power", "balance_power"):
            return _result(READY, "setup.cpu_governor.detail.epp_ok", value, args={"epp": epp})
        if pr.gamemode_usable():
            return _result(READY, "setup.cpu_governor.detail.gamemode", value)
        fixes = ("governor_performance",) if which("powerprofilesctl", ctx) else ()
        return _result(NEEDS, "setup.cpu_governor.detail.powersave", value, fixes,
                       hint="" if fixes else hint("power_profiles", pr.family))


class VramCheck(_Check):
    id = "vram"
    group = CheckGroup.RECOMMENDED
    title_key = "setup.check.vram.title"
    why_key = "setup.check.vram.why"
    order = 130

    def run(self, ctx: CheckContext) -> CheckResult:
        gpu = self.probe(ctx).hardware.gpu
        if gpu is None or not gpu.vram_bytes:
            return _result(OPTIONAL, "setup.vram.detail.unknown")
        value = hwmod.format_bytes(gpu.vram_bytes)
        actions = ("open_recommendations",)
        if gpu.vram_bytes >= VRAM_OK - 512 * 1024**2:
            return _result(READY, "setup.vram.detail.ok", value)
        if gpu.vram_bytes >= VRAM_MIN - 512 * 1024**2:
            return _result(NEEDS, "setup.vram.detail.limited", value, ui_actions=actions)
        return _result(NEEDS, "setup.vram.detail.low", value, ui_actions=actions)


class SessionCheck(_Check):
    id = "session"
    group = CheckGroup.OPTIONAL
    title_key = "setup.check.session.title"
    why_key = "setup.check.session.why"
    order = 140

    def run(self, ctx: CheckContext) -> CheckResult:
        session = (ctx.env.get("XDG_SESSION_TYPE") or "").lower()
        desktop = ctx.env.get("XDG_CURRENT_DESKTOP", "")
        value = " · ".join(x for x in (session or "?", desktop) if x)
        if session == "wayland" or (not session and ctx.env.get("WAYLAND_DISPLAY")):
            return _result(READY, "setup.session.detail.wayland", value)
        if session == "x11":
            return _result(OPTIONAL, "setup.session.detail.x11", value)
        return _result(OPTIONAL, "setup.session.detail.unknown", value)


def free_bytes(path: Path) -> int | None:
    p = path
    while True:
        try:
            return shutil.disk_usage(p).free
        except OSError:
            if p.parent == p:
                return None
            p = p.parent


class DiskCheck(_Check):
    id = "disk"
    group = CheckGroup.RECOMMENDED
    title_key = "setup.check.disk.title"
    why_key = "setup.check.disk.why"
    order = 150

    def run(self, ctx: CheckContext) -> CheckResult:
        raw = ctx.env.get("LARP_CACHE_LINUX", "")
        cache = Path(raw) if raw and os.path.isabs(raw) else ctx.paths.engine_cache_root
        free = free_bytes(_hostp(ctx, cache))
        if free is None:
            return _result(OPTIONAL, "setup.disk.detail.unknown")
        value = f"{hwmod.format_bytes(free)} free · {tilde(cache, ctx.paths.home)}"
        if free >= DISK_MIN_BYTES:
            return _result(READY, "setup.disk.detail.ok", value, free=free)
        return _result(NEEDS, "setup.disk.detail.low", value, ui_actions=("open_page:caches",), free=free,
                       args={"free": hwmod.format_bytes(free), "min": hwmod.format_bytes(DISK_MIN_BYTES)})


def _version_of(ctx: CheckContext, binary: Path, args: Sequence[str] = ("--version",)) -> str:
    res = run_cmd(ctx, [str(binary), *args], timeout=3.0)
    text = (res.stdout or "") + "\n" + (res.stderr or "")
    m = re.search(r"v?(\d+\.\d+(?:\.\d+)?(?:[-.][0-9A-Za-z.]+)?)", text)
    return m.group(1) if m else ""


class GamescopeCheck(_Check):
    id = "gamescope"
    group = CheckGroup.OPTIONAL
    title_key = "setup.check.gamescope.title"
    why_key = "setup.check.gamescope.why"
    order = 160

    def run(self, ctx: CheckContext) -> CheckResult:
        b = which("gamescope", ctx)
        if b is None:
            return _result(OPTIONAL, "setup.gamescope.detail.missing", hint=hint("gamescope", self.probe(ctx).family))
        ver = _version_of(ctx, b)
        return _result(READY, "setup.gamescope.detail.ok", f"gamescope {ver}".strip(), version=ver)


class MangohudCheck(_Check):
    id = "mangohud"
    group = CheckGroup.OPTIONAL
    title_key = "setup.check.mangohud.title"
    why_key = "setup.check.mangohud.why"
    order = 170

    def run(self, ctx: CheckContext) -> CheckResult:
        b = which("mangohud", ctx)
        layer = any(
            _hostp(ctx, p).is_file()
            for p in (
                "/usr/share/vulkan/implicit_layer.d/MangoHud.x86_64.json",
                "/usr/share/vulkan/implicit_layer.d/MangoHud.json",
            )
        )
        if b is None and not layer:
            return _result(OPTIONAL, "setup.mangohud.detail.missing", hint=hint("mangohud", self.probe(ctx).family))
        ver = _version_of(ctx, b) if b is not None else ""
        return _result(READY, "setup.mangohud.detail.ok", f"MangoHud {ver}".strip(), version=ver)


class SteamShortcutCheck(_Check):
    id = "steam_shortcut"
    group = CheckGroup.OPTIONAL
    title_key = "setup.check.steam_shortcut.title"
    why_key = "setup.check.steam_shortcut.why"
    order = 180

    def run(self, ctx: CheckContext) -> CheckResult:
        appid = cfg(ctx, "steam.appid")
        if not appid:
            return _result(OPTIONAL, "setup.steam_shortcut.detail.not_added", ui_actions=("add_to_steam",))
        target = cfg(ctx, "steam.target") or ctx.env.get("APPIMAGE", "")
        if target and not _hostp(ctx, Path(str(target))).exists():
            return _result(NEEDS, "setup.steam_shortcut.detail.stale", tilde(str(target), ctx.paths.home),
                           ("steam_repoint",))
        return _result(READY, "setup.steam_shortcut.detail.ok", str(appid))


class PythonBenchCheck(_Check):
    id = "python_bench"
    group = CheckGroup.OPTIONAL
    title_key = "setup.check.python_bench.title"
    why_key = "setup.check.python_bench.why"
    order = 190

    def run(self, ctx: CheckContext) -> CheckResult:
        b = which("python3", ctx)
        if b is not None:
            res = run_cmd(ctx, [str(b), "--version"], timeout=3.0)
            m = re.search(r"Python (\d+)\.(\d+)(?:\.(\d+))?", (res.stdout or "") + (res.stderr or ""))
            if m and (int(m.group(1)), int(m.group(2))) >= (3, 9):
                ver = ".".join(g for g in m.groups() if g)
                return _result(READY, "setup.python_bench.detail.host", f"python3 {ver}")
        import importlib.util

        if importlib.util.find_spec("radeonvi_launcher.core.pyrunner") is not None:
            return _result(READY, "setup.python_bench.detail.frozen", "pyrunner")
        return _result(OPTIONAL, "setup.python_bench.detail.missing", hint=hint("python3", self.probe(ctx).family))


CHECK_CLASSES: tuple[type[_Check], ...] = (
    GameDirCheck,
    EngineCheck,
    DxilCheck,
    EngineFreshCheck,
    ProtonCheck,
    Vkd3dCheck,
    DllOverridesCheck,
    RuntimeDllsCheck,
    VulkanRadvCheck,
    MesaCheck,
    NtsyncCheck,
    RebarCheck,
    GamemodeCheck,
    CpuGovernorCheck,
    D3dcompiler47Check,
    VramCheck,
    SessionCheck,
    DiskCheck,
    GamescopeCheck,
    MangohudCheck,
    SteamShortcutCheck,
    PythonBenchCheck,
)

GROUP_ORDER: Mapping[CheckGroup, int] = {
    CheckGroup.REQUIRED: 0,
    CheckGroup.RECOMMENDED: 1,
    CheckGroup.OPTIONAL: 2,
}


# ================================================================ fixes
class _Fix(Fix):
    """Base: holds the manager (config, services, fetcher)."""

    needs_root: ClassVar[bool] = False

    def __init__(self, mgr: ReadinessManager) -> None:
        self.mgr = mgr

    def _set_config(self, key: str, value: Any) -> None:
        config = self.mgr.config
        if config is None:
            raise FixError("setup.error.no_config")
        config.set(key, value)
        config.save()


class GameDirScanFix(_Fix):
    id = "game_dir_scan"
    title_key = "setup.fix.game_dir_scan.title"
    safe = True

    def plan(self, ctx: CheckContext) -> FixPlan:
        return FixPlan(needs_root=False, summary="setup.fix.game_dir_scan.summary")

    def apply(self, ctx: CheckContext, emit: Emit) -> None:
        emit(TaskEvent.of_stage("setup.stage.scanning", task=self.id))
        bases = scan_bases(ctx.paths, ctx.root, ctx.env)
        found = scan_game_dirs(bases, cancel=ctx.cancel)
        ctx.cancel.raise_if_cancelled()
        if not found:
            raise FixError("setup.error.game_not_found")
        best = found[0]
        stored = best if ctx.root == Path("/") else Path("/") / best.relative_to(ctx.root)
        self._set_config("paths.game_dir", str(stored))
        emit(TaskEvent.of_done(task=self.id, data={"dir": str(stored), "candidates": [str(p) for p in found]}))


class EngineDownloadFix(_Fix):
    id = "engine_download"
    title_key = "setup.fix.engine_download.title"
    safe = True

    def plan(self, ctx: CheckContext) -> FixPlan:
        return FixPlan(needs_root=False, summary="setup.fix.engine_download.summary")

    def apply(self, ctx: CheckContext, emit: Emit) -> None:
        engine = self.mgr.engine_service()
        if engine is None:
            raise FixError("setup.error.unavailable", service="engine")
        if ctx.offline:
            raise FixError("setup.error.offline")
        releases = [r for r in engine.releases(refresh=True) if not r.draft and not r.prerelease]
        if not releases:
            raise FixError("setup.error.no_engine_release")
        engine.install(releases[0].tag, emit=emit, cancel=ctx.cancel)


class EngineBuildFix(_Fix):
    id = "engine_build"
    title_key = "setup.fix.engine_build.title"
    safe = False  # long-running; the user starts it explicitly

    def plan(self, ctx: CheckContext) -> FixPlan:
        return FixPlan(needs_root=False, summary="setup.fix.engine_build.summary")

    def apply(self, ctx: CheckContext, emit: Emit) -> None:
        engine = self.mgr.engine_service()
        if engine is None:
            raise FixError("setup.error.unavailable", service="engine")
        engine.build(None, emit=emit, cancel=ctx.cancel)


class ProtonDownloadFix(_Fix):
    id = "proton_download"
    title_key = "setup.fix.proton_download.title"
    safe = True

    def plan(self, ctx: CheckContext) -> FixPlan:
        dest = protonmod.default_install_dir(ctx.paths, ctx.root)
        return FixPlan(
            needs_root=False,
            summary="setup.fix.proton_download.summary",
            downloads=(protonmod.GE_RELEASES_LATEST,),
            command_preview=tilde(dest, ctx.paths.home),
        )

    def apply(self, ctx: CheckContext, emit: Emit) -> None:
        if ctx.offline:
            raise FixError("setup.error.offline")
        dest = protonmod.default_install_dir(ctx.paths, ctx.root)
        path = protonmod.install_ge_proton(
            dest,
            fetcher=self.mgr.fetcher,
            stage_root=ctx.paths.downloads_dir,
            emit=emit,
            cancel=ctx.cancel,
            release=self.mgr.ge_release,
        )
        if cfg(ctx, "paths.proton_dir"):
            self._set_config("paths.proton_dir", str(path))
        svc = self.mgr.proton_service()
        if svc is not None:
            svc.discover(refresh=True)


class ProtonAutoFix(_Fix):
    id = "proton_auto"
    title_key = "setup.fix.proton_auto.title"
    safe = True

    def plan(self, ctx: CheckContext) -> FixPlan:
        return FixPlan(needs_root=False, summary="setup.fix.proton_auto.summary")

    def apply(self, ctx: CheckContext, emit: Emit) -> None:
        self._set_config("paths.proton_dir", "")
        emit(TaskEvent.of_done(task=self.id))


class Vkd3dDownloadFix(_Fix):
    id = "vkd3d_download"
    title_key = "setup.fix.vkd3d_download.title"
    safe = True

    def plan(self, ctx: CheckContext) -> FixPlan:
        return FixPlan(
            needs_root=False,
            summary="setup.fix.vkd3d_download.summary",
            downloads=(vkmod.PINNED.url,),
            command_preview=tilde(ctx.paths.vkd3d_dir(vkmod.PINNED.version), ctx.paths.home),
        )

    def apply(self, ctx: CheckContext, emit: Emit) -> None:
        target = vkmod.install_pinned(
            ctx.paths, fetcher=self.mgr.fetcher, release=vkmod.PINNED, emit=emit, cancel=ctx.cancel
        )
        self._set_config("paths.vkd3d_dir", str(target))


class RuntimeDownloadFix(_Fix):
    id = "runtime_download"
    title_key = "setup.fix.runtime_download.title"
    safe = True

    def plan(self, ctx: CheckContext) -> FixPlan:
        return FixPlan(
            needs_root=False,
            summary="setup.fix.runtime_download.summary",
            downloads=rtmod.downloads_for(),
            command_preview=tilde(ctx.paths.runtime_dir, ctx.paths.home),
        )

    def apply(self, ctx: CheckContext, emit: Emit) -> None:
        ctx.paths.assert_writable(ctx.paths.runtime_dir)
        status = rtmod.install(
            ctx.paths.runtime_dir,
            fetcher=self.mgr.fetcher,
            stage_root=ctx.paths.downloads_dir,
            emit=emit,
            cancel=ctx.cancel,
        )
        if not status.verified:
            raise FixError("setup.error.verify_failed")
        self._set_config("paths.runtime_dir", str(ctx.paths.runtime_dir))


class _RootFix(_Fix):
    """Runs ``pkexec <argv>`` after ``ctx.confirm(plan)``."""

    needs_root = True
    safe = False
    relogin: ClassVar[bool] = False
    restart: ClassVar[bool] = False

    def root_argv(self, ctx: CheckContext) -> list[str]:
        raise NotImplementedError

    def plan(self, ctx: CheckContext) -> FixPlan:
        argv = ["pkexec", *self.root_argv(ctx)]
        return FixPlan(
            needs_root=True,
            command_preview=shlex.join(argv),
            argv=tuple(argv),
            summary=f"setup.fix.{self.id}.summary",
            relogin_required=self.relogin,
            restart_required=self.restart,
        )

    def apply(self, ctx: CheckContext, emit: Emit) -> None:
        plan = self.plan(ctx)
        if ctx.confirm is None or not ctx.confirm(plan):
            raise PermissionError(f"root fix {self.id} was not confirmed")
        ctx.cancel.raise_if_cancelled()
        emit(TaskEvent.of_line("$ " + plan.command_preview, stream="launcher", task=self.id))
        res = run_cmd(ctx, plan.argv, timeout=ROOT_FIX_TIMEOUT)
        for line in (res.stdout + res.stderr).splitlines():
            emit(TaskEvent.of_line(line, stream="stdout", task=self.id))
        if res.returncode in (126, 127) and not res.timed_out:
            raise FixError("setup.error.pkexec", code=res.returncode)
        if not res.ok:
            raise FixError("setup.error.command_failed", code=res.returncode)
        self.mgr.refresh_hardware()
        emit(TaskEvent.of_done(task=self.id, data={"relogin": self.relogin}))


NTSYNC_SCRIPT = (
    "modprobe ntsync && mkdir -p /etc/modules-load.d && "
    "printf 'ntsync\\n' > /etc/modules-load.d/ntsync.conf"
)
NTSYNC_RULE = 'KERNEL=="ntsync", TAG+="uaccess"'
NTSYNC_ACCESS_SCRIPT = (
    f"printf '%s\\n' '{NTSYNC_RULE}' > /etc/udev/rules.d/70-ntsync.rules && "
    "udevadm control --reload && udevadm trigger --name-match=ntsync"
)


class NtsyncLoadFix(_RootFix):
    id = "ntsync_load"
    title_key = "setup.fix.ntsync_load.title"

    def root_argv(self, ctx: CheckContext) -> list[str]:
        return ["sh", "-c", NTSYNC_SCRIPT]


class NtsyncAccessFix(_RootFix):
    id = "ntsync_access"
    title_key = "setup.fix.ntsync_access.title"

    def root_argv(self, ctx: CheckContext) -> list[str]:
        return ["sh", "-c", NTSYNC_ACCESS_SCRIPT]


class GamemodeGroupFix(_RootFix):
    id = "gamemode_group"
    title_key = "setup.fix.gamemode_group.title"
    relogin = True

    def root_argv(self, ctx: CheckContext) -> list[str]:
        user = ctx.env.get("USER") or ctx.env.get("LOGNAME") or ""
        if not re.fullmatch(r"[a-z_][a-z0-9_.-]*\$?", user or "", re.IGNORECASE):
            raise FixError("setup.error.no_user")
        return ["usermod", "-aG", "gamemode", user]


class GovernorPerformanceFix(_Fix):
    id = "governor_performance"
    title_key = "setup.fix.governor_performance.title"
    safe = False  # changes the system power profile (battery on laptops)

    def plan(self, ctx: CheckContext) -> FixPlan:
        return FixPlan(needs_root=False, command_preview="powerprofilesctl set performance",
                       argv=("powerprofilesctl", "set", "performance"),
                       summary="setup.fix.governor_performance.summary")

    def apply(self, ctx: CheckContext, emit: Emit) -> None:
        res = run_cmd(ctx, ["powerprofilesctl", "set", "performance"], timeout=15.0)
        if not res.ok:
            raise FixError("setup.error.command_failed", code=res.returncode)
        self.mgr.refresh_hardware()
        emit(TaskEvent.of_done(task=self.id))


class SteamRepointFix(_Fix):
    id = "steam_repoint"
    title_key = "setup.fix.steam_repoint.title"
    safe = True

    def plan(self, ctx: CheckContext) -> FixPlan:
        return FixPlan(needs_root=False, summary="setup.fix.steam_repoint.summary")

    def apply(self, ctx: CheckContext, emit: Emit) -> None:
        steam = self.mgr.services.get("steam") if self.mgr.services is not None else None
        for name in ("repoint", "add"):
            fn = getattr(steam, name, None)
            if callable(fn):
                fn()
                emit(TaskEvent.of_done(task=self.id))
                return
        raise FixError("setup.error.unavailable", service="steam")


FIX_CLASSES: tuple[type[_Fix], ...] = (
    GameDirScanFix,
    EngineDownloadFix,
    EngineBuildFix,
    ProtonDownloadFix,
    ProtonAutoFix,
    Vkd3dDownloadFix,
    RuntimeDownloadFix,
    NtsyncLoadFix,
    NtsyncAccessFix,
    GamemodeGroupFix,
    GovernorPerformanceFix,
    SteamRepointFix,
)


# ================================================================ policy
@dataclass(frozen=True)
class Summary:
    """Header numbers for the readiness ring and the dock sentence."""

    ready: int
    total: int
    attention: int  # NEEDS_ACTION + ERROR in all groups
    required_failing: tuple[str, ...] = ()
    recommended_failing: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlayGate:
    """What the PLAY button should do.

    ``state``: ``play`` | ``fix_and_play`` (safe fixes first) | ``blocked``.
    """

    state: str
    fix_ids: tuple[str, ...] = ()  # safe fixes FIX & PLAY runs, in order
    blocking: tuple[str, ...] = ()  # required check ids with no safe fix
    reason_key: str = ""


@dataclass
class _RunRecord:
    started: float = 0.0
    finished: float = 0.0
    results: dict[str, CheckResult] = field(default_factory=dict)


class ReadinessManager:
    """:class:`~radeonvi_launcher.core.services.ReadinessService` implementation."""

    def __init__(
        self,
        services: Any = None,
        *,
        fetcher: rtmod.Fetcher | None = None,
        engine_info: Callable[[], EngineInfo] | None = None,
        ge_release: Mapping[str, Any] | None = None,
    ) -> None:
        self.services = services
        self.fetcher = fetcher or rtmod.Fetcher()
        self.ge_release = ge_release  # tests inject a release JSON
        self._engine_info = engine_info
        self._checks: tuple[_Check, ...] = tuple(
            sorted((cls(self) for cls in CHECK_CLASSES), key=lambda c: (GROUP_ORDER[c.group], c.order))
        )
        self._by_id = {c.id: c for c in self._checks}
        self._fixes = {cls.id: cls(self) for cls in FIX_CLASSES}
        self._lock = threading.RLock()
        self._local = threading.local()
        self._record = _RunRecord()
        self.hash_cache: dict[tuple[str, float, int], str] = {}

    # ------------------------------------------------------------ access
    @property
    def config(self) -> Any:
        return getattr(self.services, "config", None) if self.services is not None else None

    def engine_service(self) -> Any:
        return getattr(self.services, "engine", None) if self.services is not None else None

    def proton_service(self) -> Any:
        return getattr(self.services, "proton", None) if self.services is not None else None

    def hardware_service(self) -> Any:
        return getattr(self.services, "hardware", None) if self.services is not None else None

    def engine_info(self) -> EngineInfo:
        if self._engine_info is not None:
            return self._engine_info()
        engine = self.engine_service()
        if engine is None:
            return EngineInfo(mode=EngineMode.NONE)
        try:
            return engine.info()
        except Exception:  # noqa: BLE001 - a broken engine service means "no engine"
            return EngineInfo(mode=EngineMode.NONE)

    def refresh_hardware(self) -> None:
        hw = self.hardware_service()
        if hw is not None:
            try:
                hw.probe(refresh=True)
            except Exception:  # noqa: BLE001
                pass

    def checks(self) -> tuple[Check, ...]:
        return self._checks

    def check(self, check_id: str) -> Check:
        return self._by_id[check_id]

    def fix(self, fix_id: str) -> Fix:
        try:
            return self._fixes[fix_id]
        except KeyError:
            raise KeyError(f"unknown fix id: {fix_id}") from None

    def fixes(self) -> tuple[Fix, ...]:
        return tuple(self._fixes.values())

    def results(self) -> Mapping[str, CheckResult]:
        with self._lock:
            return dict(self._record.results)

    def probe_for(self, ctx: CheckContext) -> Probe:
        current = getattr(self._local, "probe", None)
        if current is not None and current.ctx is ctx:
            return current
        return Probe(self, ctx)

    def _context(self, ctx: CheckContext | None) -> CheckContext:
        if ctx is not None:
            return ctx
        if self.services is None:
            raise ValueError("a CheckContext is required without services")
        return self.services.check_context()

    # ------------------------------------------------------------ running
    def run(
        self,
        ids: Iterable[str] | None = None,
        *,
        ctx: CheckContext | None = None,
        emit: Emit = null_emit,
    ) -> Mapping[str, CheckResult]:
        ctx = self._context(ctx)
        wanted = list(self._checks) if ids is None else [self._by_id[i] for i in ids if i in self._by_id]
        started = time.time()
        out: dict[str, CheckResult] = {}
        self._local.probe = Probe(self, ctx)
        try:
            for i, chk in enumerate(wanted):
                ctx.cancel.raise_if_cancelled()
                emit(TaskEvent.of_progress(i / max(1, len(wanted)), task="readiness"))
                try:
                    res = chk.run(ctx)
                except Exception as exc:  # noqa: BLE001 - spec: crash -> ERROR row
                    res = CheckResult(ERROR, detail="setup.detail.check_crashed",
                                      detail_args={"error": f"{type(exc).__name__}: {exc}"})
                out[chk.id] = res
                emit(TaskEvent(kind="line", text=f"{chk.id}: {res.status.value}", stream="launcher",
                               task="readiness", data={"id": chk.id, "status": res.status.value}))
        finally:
            self._local.probe = None
        with self._lock:
            if ids is None:
                self._record = _RunRecord(started, time.time(), dict(out))
            else:
                self._record.results.update(out)
                self._record.finished = time.time()
            merged = dict(self._record.results)
        emit(TaskEvent.of_done(task="readiness", data={"count": len(out)}))
        return merged

    def plan(self, fix_id: str, *, ctx: CheckContext | None = None) -> FixPlan:
        return self.fix(fix_id).plan(self._context(ctx))

    def apply_fix(
        self,
        fix_id: str,
        *,
        ctx: CheckContext | None = None,
        emit: Emit = null_emit,
    ) -> None:
        ctx = self._context(ctx)
        fix = self.fix(fix_id)
        plan = fix.plan(ctx)
        if plan.needs_root and (ctx.confirm is None):
            raise PermissionError(f"root fix {fix_id} needs a confirmation callback")
        fix.apply(ctx, emit)
        # re-run the checks this fix belongs to so the UI updates
        affected = [cid for cid, res in self.results().items() if fix_id in res.fix_ids]
        if affected:
            self.run(affected, ctx=ctx)

    def apply_safe(
        self,
        *,
        ctx: CheckContext | None = None,
        emit: Emit = null_emit,
        results: Mapping[str, CheckResult] | None = None,
        groups: Sequence[CheckGroup] = (CheckGroup.REQUIRED, CheckGroup.RECOMMENDED),
    ) -> dict[str, str]:
        """Run every safe fix for failing checks ("Fix all safe items" / ``--fix safe``).

        Returns ``{fix_id: "ok" | "<error>"}``. Root fixes are never run here.
        """
        ctx = self._context(ctx)
        res = results if results is not None else (self.results() or self.run(ctx=ctx))
        outcome: dict[str, str] = {}
        for fid in safe_fix_ids(self, res, groups=groups):
            try:
                ctx.cancel.raise_if_cancelled()
                self.fix(fid).apply(ctx, emit)
                outcome[fid] = "ok"
            except PermissionError as exc:
                outcome[fid] = f"refused: {exc}"
            except FixError as exc:
                outcome[fid] = exc.key
            except Exception as exc:  # noqa: BLE001
                if type(exc).__name__ == "TaskCancelled":
                    raise
                outcome[fid] = f"{type(exc).__name__}: {exc}"
        self.run(ctx=ctx)
        return outcome

    # ------------------------------------------------------------ engine self-check
    def engine_check(self, ctx: CheckContext | None = None, *, timeout: float = 60.0) -> list[EngineCheckLine] | None:
        """Run ``run-linux.sh --check`` of the configured engine (None if unsupported)."""
        ctx = self._context(ctx)
        info = self.engine_info()
        script = info.run_script
        if script is None or vkmod.engine_syncs_prefix(ctx.host_path(script)) is not True:
            return None
        probe = Probe(self, ctx)
        overlay: dict[str, str] = {}
        game, _origin = game_dir_from(ctx)
        if game is not None:
            overlay["GAME_DIR"] = str(game)
        if probe.proton is not None:
            overlay["PROTON_DIR"] = str(probe.proton.path)
        for key, env_key in (("paths.vkd3d_dir", "VKD3D_DLL_DIR"), ("paths.runtime_dir", "VODKA_RUNTIME_DIR")):
            value = cfg(ctx, key)
            if value:
                overlay[env_key] = str(value)
        res = run_cmd(ctx, ["bash", str(script), "--check"], timeout=timeout, env=overlay)
        return parse_engine_check(res.stdout)


def safe_fix_ids(
    mgr: ReadinessManager,
    results: Mapping[str, CheckResult],
    *,
    groups: Sequence[CheckGroup] = (CheckGroup.REQUIRED, CheckGroup.RECOMMENDED),
) -> list[str]:
    """First safe fix of each failing check, in display order, deduplicated."""
    out: list[str] = []
    for chk in mgr.checks():
        if chk.group not in groups:
            continue
        res = results.get(chk.id)
        if res is None or res.status is not NEEDS:
            continue
        for fid in res.fix_ids:
            try:
                fix = mgr.fix(fid)
            except KeyError:
                continue
            if fix.safe and not getattr(fix, "needs_root", False):
                if fid not in out:
                    out.append(fid)
                break
    return out


def summarize(checks: Sequence[Check], results: Mapping[str, CheckResult]) -> Summary:
    ready = total = attention = 0
    req: list[str] = []
    rec: list[str] = []
    for chk in checks:
        res = results.get(chk.id)
        if res is None:
            continue
        total += 1
        if res.ok:
            ready += 1
        if res.status in (NEEDS, ERROR):
            attention += 1
            if chk.group is CheckGroup.REQUIRED and res.status is NEEDS:
                req.append(chk.id)
            elif chk.group is CheckGroup.RECOMMENDED and res.status is NEEDS:
                rec.append(chk.id)
    return Summary(ready, total, attention, tuple(req), tuple(rec))


def play_gate(mgr: ReadinessManager, results: Mapping[str, CheckResult]) -> PlayGate:
    """PLAY / FIX & PLAY / disabled (only when a required check has no safe fix)."""
    blocking: list[str] = []
    fixable: list[str] = []
    for chk in mgr.checks():
        if chk.group is not CheckGroup.REQUIRED:
            continue
        res = results.get(chk.id)
        if res is None or res.status is not NEEDS:
            continue
        safe = [f for f in res.fix_ids if f in mgr._fixes and mgr._fixes[f].safe]  # noqa: SLF001
        if safe:
            if safe[0] not in fixable:
                fixable.append(safe[0])
        else:
            blocking.append(chk.id)
    if blocking:
        return PlayGate("blocked", tuple(fixable), tuple(blocking), "setup.gate.blocked")
    if fixable:
        return PlayGate("fix_and_play", tuple(fixable), (), "setup.gate.fix_and_play")
    return PlayGate("play")


def exit_code(checks: Sequence[Check], results: Mapping[str, CheckResult]) -> int:
    """``--check`` exit code: 0 ready, 1 action needed (required), 2 a check errored."""
    if any(r.status is ERROR for r in results.values()):
        return 2
    for chk in checks:
        res = results.get(chk.id)
        if chk.group is CheckGroup.REQUIRED and res is not None and res.status is NEEDS:
            return 1
    return 0


def report(
    checks: Sequence[Check],
    results: Mapping[str, CheckResult],
    tr: Callable[..., str] | None = None,
) -> list[dict[str, Any]]:
    """JSON-ready rows for ``--check --json`` and diagnostics."""
    rows = []
    for chk in checks:
        res = results.get(chk.id)
        if res is None:
            continue
        rows.append(
            {
                "id": chk.id,
                "group": chk.group.value,
                "status": res.status.value,
                "title": tr(chk.title_key) if tr else chk.title_key,
                "detail": res.render_detail(tr) if tr else res.detail,
                "value": res.value,
                "fix_ids": list(res.fix_ids),
                "data": to_jsonable(res.data),
            }
        )
    return rows


# ================================================================ engine --check
@dataclass(frozen=True)
class EngineCheckLine:
    level: str  # ok | info | warn | fail
    label: str
    detail: str


_CHECK_LINE = re.compile(r"^\s*\[\s*(ok|info|warn|FAIL)\s*\]\s+(.+?)\s{2,}(.*)$")


def parse_engine_check(text: str) -> list[EngineCheckLine]:
    """Parse ``run-linux.sh --check`` output (``  [warn] label   detail``)."""
    out: list[EngineCheckLine] = []
    for line in (text or "").splitlines():
        m = _CHECK_LINE.match(line)
        if m:
            out.append(EngineCheckLine(m.group(1).lower(), m.group(2).strip(), m.group(3).strip()))
    return out


def parse_print_env(text: str) -> tuple[dict[str, str], str]:
    """Parse ``run-linux.sh --print-env`` into (env, command line).

    The values come from the user's linux.env: never log or print them.
    """
    env: dict[str, str] = {}
    command = ""
    for line in (text or "").splitlines():
        if line.startswith("COMMAND="):
            command = line[len("COMMAND="):].strip()
            continue
        key, sep, value = line.partition("=")
        if sep and hostenv.is_valid_key(key):
            env[key] = value
    return env, command


def create_service(services: Any) -> ReadinessManager:
    return ReadinessManager(services)


__all__ = [
    "CHECK_CLASSES",
    "FIX_CLASSES",
    "HINTS",
    "EngineCheckLine",
    "FixError",
    "PlayGate",
    "Probe",
    "ReadinessManager",
    "Summary",
    "create_service",
    "exit_code",
    "game_dir_from",
    "group_membership",
    "hint",
    "os_family",
    "parse_engine_check",
    "parse_print_env",
    "play_gate",
    "report",
    "resolve_prefix",
    "safe_fix_ids",
    "scan_bases",
    "scan_game_dirs",
    "shader_replace_dir",
    "source_is_fresh",
    "summarize",
    "tilde",
    "which",
]
