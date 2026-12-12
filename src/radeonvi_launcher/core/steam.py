# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
#
# Binary shortcuts.vdf parsing/writing, the shortcut appid formula, Steam
# userdata discovery and grid-art copying are adapted from the freaky-larp
# launcher (https://gitlab.com/freaky-larp-group/freaky-larp @ 1d40a7e,
# linux/launcher/steam_shortcut.py), GPL-3.0. See THIRD_PARTY_NOTICES.md.
"""Non-Steam shortcut for ``radeonvi-launcher --play`` (spec 4.1, 7).

The shortcut runs the launcher headless (``--play``), so Steam Input, the
overlay (``LD_PRELOAD`` is kept by hostenv) and Big Picture work. Artwork is
copied from the user's own game folder at runtime; nothing is bundled.

Steam rewrites ``shortcuts.vdf`` when it exits, so changes made while Steam
runs may be lost; results carry ``steam_running`` so the UI can say
"restart Steam". A ``shortcuts.vdf.bak`` is written before every change.

No Qt imports.
"""

from __future__ import annotations

import os
import shutil
import struct
import sys
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from radeonvi_launcher import APP_SLUG
from radeonvi_launcher.core.process import PROC, read_cmdline

if TYPE_CHECKING:
    from radeonvi_launcher.core.services import Services

SHORTCUT_NAME = "RadeonVI"
PLAY_OPTION = "--play"
#: Steam userdata roots relative to $HOME (native, symlinks, Flatpak, Snap).
USERDATA_ROOTS: tuple[str, ...] = (
    ".local/share/Steam/userdata",
    ".steam/root/userdata",
    ".steam/steam/userdata",
    ".var/app/com.valvesoftware.Steam/.local/share/Steam/userdata",
    ".var/app/com.valvesoftware.Steam/data/Steam/userdata",
    "snap/steam/common/.local/share/Steam/userdata",
)
#: Game-folder artwork candidates per Steam grid slot (first existing wins).
ART_CANDIDATES: Mapping[str, tuple[str, ...]] = {
    "icon": ("xbs_logo_150.png", "xbs_logo_480.png", "xbs_logo_44.png", "xbs_logo_store.png"),
    "cover": ("xbs_logo_store.png", "xbs_logo_480.png", "xbs_splash.png"),
    "hero": ("xbs_splash.png", "xbs_logo_480.png"),
    "logo": ("xbs_logo_480.png", "xbs_logo_150.png", "xbs_logo_store.png"),
}


# =================================================================== binary vdf
def compute_shortcut_appid(exe: str, app_name: str) -> int:
    """Steam's unsigned 32-bit non-Steam shortcut appid."""
    return (zlib.crc32((exe + app_name).encode("utf-8")) | 0x80000000) & 0xFFFFFFFF


def rungameid(appid: int) -> int:
    """64-bit game id for ``steam://rungameid/<id>``."""
    return (appid << 32) | 0x02000000


def _read_cstr(data: bytes, pos: int) -> tuple[str, int]:
    end = data.index(b"\x00", pos)
    return data[pos:end].decode("utf-8", errors="replace"), end + 1


def _parse_map(data: bytes, pos: int) -> tuple[dict[str, Any], int]:
    out: dict[str, Any] = {}
    n = len(data)
    while pos < n:
        kind = data[pos]
        pos += 1
        if kind == 0x08:
            break
        key, pos = _read_cstr(data, pos)
        if kind == 0x00:
            val, pos = _parse_map(data, pos)
        elif kind == 0x01:
            val, pos = _read_cstr(data, pos)
        elif kind == 0x02:
            val = struct.unpack_from("<I", data, pos)[0]
            pos += 4
        elif kind == 0x07:
            val = struct.unpack_from("<Q", data, pos)[0]
            pos += 8
        else:
            raise ValueError(f"unsupported binary VDF field type 0x{kind:02x}")
        out[key] = val
    return out, pos


def parse_shortcuts_vdf(data: bytes) -> list[dict[str, Any]]:
    if not data:
        return []
    root, _ = _parse_map(data, 0)
    shortcuts = root.get("shortcuts", root.get("Shortcuts", {}))
    if not isinstance(shortcuts, dict):
        return []
    items = sorted(shortcuts.items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else 999_999)
    return [v for _, v in items if isinstance(v, dict)]


def _encode_map(obj: Mapping[str, Any]) -> bytes:
    buf = bytearray()
    for key, val in obj.items():
        kbytes = key.encode("utf-8") + b"\x00"
        if isinstance(val, Mapping):
            buf.append(0x00)
            buf.extend(kbytes)
            buf.extend(_encode_map(val))
        elif isinstance(val, bool):
            buf.append(0x02)
            buf.extend(kbytes)
            buf.extend(struct.pack("<I", int(val)))
        elif isinstance(val, int):
            if val > 0xFFFFFFFF:
                buf.append(0x07)
                buf.extend(kbytes)
                buf.extend(struct.pack("<Q", val & 0xFFFFFFFFFFFFFFFF))
            else:
                buf.append(0x02)
                buf.extend(kbytes)
                buf.extend(struct.pack("<I", val & 0xFFFFFFFF))
        else:
            buf.append(0x01)
            buf.extend(kbytes)
            buf.extend(str(val).encode("utf-8") + b"\x00")
    buf.append(0x08)
    return bytes(buf)


def dump_shortcuts_vdf(entries: Sequence[Mapping[str, Any]]) -> bytes:
    return _encode_map({"shortcuts": {str(i): dict(e) for i, e in enumerate(entries)}})


# =================================================================== discovery
def find_userdata_configs(home: os.PathLike[str] | str) -> list[Path]:
    """Existing ``userdata/<id>/config`` dirs (deduplicated by realpath)."""
    base = Path(home)
    seen: set[str] = set()
    out: list[Path] = []
    for rel in USERDATA_ROOTS:
        root = base / rel
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if not child.is_dir() or not child.name.isdigit() or child.name == "0":
                continue
            cfg = child / "config"
            real = os.path.realpath(cfg)
            if real in seen or not cfg.is_dir():
                continue
            seen.add(real)
            out.append(cfg)
    return out


def steam_running(proc_root: Path = PROC, uid: int | None = None) -> bool:
    uid = os.getuid() if uid is None else uid
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return False
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != uid:
                continue
        except OSError:
            continue
        args = read_cmdline(int(entry.name), proc_root)
        if not args:
            continue
        exe = args[0]
        if os.path.basename(exe) in ("steam", "steam.sh") or exe.endswith("ubuntu12_32/steam"):
            return True
    return False


@dataclass(frozen=True)
class LaunchTarget:
    exe: Path
    options: str  # Steam "launch options" (arguments)
    start_dir: Path
    kind: str  # appimage | frozen | installed | source


def launch_target(env: Mapping[str, str] | None = None, *, frozen: bool | None = None) -> LaunchTarget:
    """What the Steam shortcut runs: $APPIMAGE > frozen binary > installed script > python -m."""
    env = os.environ if env is None else env
    appimage = env.get("APPIMAGE", "")
    if appimage and os.path.isabs(appimage):
        p = Path(appimage)
        return LaunchTarget(p, PLAY_OPTION, p.parent, "appimage")
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if frozen:
        p = Path(sys.executable)
        return LaunchTarget(p, PLAY_OPTION, p.parent, "frozen")
    installed = shutil.which(APP_SLUG, path=env.get("PATH"))
    if installed:
        p = Path(installed)
        return LaunchTarget(p, PLAY_OPTION, p.parent, "installed")
    p = Path(sys.executable)
    return LaunchTarget(p, f"-m radeonvi_launcher {PLAY_OPTION}", Path(env.get("HOME", "/")), "source")


def _quoted(p: Path) -> str:
    return f'"{p}"'


def discover_art(game_dir: os.PathLike[str] | str | None) -> dict[str, Path]:
    if not game_dir:
        return {}
    gd = Path(game_dir)
    art: dict[str, Path] = {}
    for slot, names in ART_CANDIDATES.items():
        for name in names:
            cand = gd / name
            if cand.is_file():
                art[slot] = cand
                break
    return art


def _grid_files(appid: int) -> dict[str, tuple[str, ...]]:
    return {
        "icon": (f"{appid}_icon.png",),
        "cover": (f"{appid}p.png",),
        "hero": (f"{appid}_hero.png", f"{appid}.png"),
        "logo": (f"{appid}_logo.png",),
    }


def _is_ours(entry: Mapping[str, Any], exe_str: str | None = None) -> bool:
    if entry.get("AppName") != SHORTCUT_NAME:
        return False
    if exe_str is not None and entry.get("Exe") == exe_str:
        return True
    opts = str(entry.get("LaunchOptions", ""))
    exe = str(entry.get("Exe", "")).lower()
    return PLAY_OPTION in opts and ("radeonvi" in exe or "python" in exe)


def _write_vdf(cfg_dir: Path, entries: Sequence[Mapping[str, Any]]) -> None:
    vdf = cfg_dir / "shortcuts.vdf"
    if vdf.is_file() and vdf.stat().st_size:
        shutil.copy2(vdf, cfg_dir / "shortcuts.vdf.bak")
    tmp = cfg_dir / "shortcuts.vdf.rvl-tmp"
    tmp.write_bytes(dump_shortcuts_vdf(entries))
    os.replace(tmp, vdf)


def _read_vdf(cfg_dir: Path) -> list[dict[str, Any]]:
    vdf = cfg_dir / "shortcuts.vdf"
    if not vdf.is_file():
        return []
    raw = vdf.read_bytes()
    return parse_shortcuts_vdf(raw) if raw else []


@dataclass(frozen=True)
class ShortcutResult:
    appid: int
    name: str
    configs: tuple[Path, ...]
    steam_running: bool
    target: LaunchTarget | None = None

    @property
    def users(self) -> tuple[str, ...]:
        return tuple(c.parent.name for c in self.configs)


def add_to_steam(
    home: os.PathLike[str] | str,
    *,
    target: LaunchTarget | None = None,
    game_dir: os.PathLike[str] | str | None = None,
    proc_root: Path = PROC,
) -> ShortcutResult:
    """Add or update the shortcut (and its grid art) for every Steam user."""
    configs = find_userdata_configs(home)
    if not configs:
        raise FileNotFoundError("console.steam.error.no_userdata")
    target = target or launch_target()
    exe_str = _quoted(target.exe)
    appid = compute_shortcut_appid(exe_str, SHORTCUT_NAME)
    art = discover_art(game_dir)
    for cfg in configs:
        grid = cfg / "grid"
        icon_dest = ""
        if art:
            grid.mkdir(parents=True, exist_ok=True)
            for slot, names in _grid_files(appid).items():
                if slot in art:
                    for name in names:
                        shutil.copy2(art[slot], grid / name)
            if "icon" in art:
                icon_dest = str(grid / f"{appid}_icon.png")
        entries = [e for e in _read_vdf(cfg) if not _is_ours(e, exe_str)]
        entries.append(
            {
                "appid": appid,
                "AppName": SHORTCUT_NAME,
                "Exe": exe_str,
                "StartDir": _quoted(target.start_dir),
                "icon": icon_dest,
                "ShortcutPath": "",
                "LaunchOptions": target.options,
                "IsHidden": 0,
                "AllowDesktopConfig": 1,
                "AllowOverlay": 1,
                "OpenVR": 0,
                "Devkit": 0,
                "DevkitGameID": "",
                "DevkitOverrideAppID": 0,
                "LastPlayTime": 0,
                "FlatpakAppID": "",
                "tags": {},
            }
        )
        _write_vdf(cfg, entries)
    return ShortcutResult(appid, SHORTCUT_NAME, tuple(configs), steam_running(proc_root), target)


def find_shortcuts(home: os.PathLike[str] | str) -> list[tuple[Path, dict[str, Any]]]:
    """(config dir, entry) for every RadeonVI shortcut."""
    out = []
    for cfg in find_userdata_configs(home):
        try:
            entries = _read_vdf(cfg)
        except (OSError, ValueError):
            continue
        out.extend((cfg, e) for e in entries if _is_ours(e))
    return out


def is_in_steam(home: os.PathLike[str] | str, target: LaunchTarget | None = None) -> bool:
    target = target or launch_target()
    exe_str = _quoted(target.exe)
    return any(e.get("Exe") == exe_str for _cfg, e in find_shortcuts(home))


def shortcut_target_ok(home: os.PathLike[str] | str) -> bool | None:
    """None: no shortcut; True: every shortcut's Exe exists; False: some point nowhere."""
    found = find_shortcuts(home)
    if not found:
        return None
    return all(Path(str(e.get("Exe", "")).strip('"')).exists() for _cfg, e in found)


def remove_from_steam(home: os.PathLike[str] | str, *, proc_root: Path = PROC) -> ShortcutResult:
    """Remove every RadeonVI shortcut and the grid art the launcher copied."""
    changed: list[Path] = []
    appid = 0
    for cfg in find_userdata_configs(home):
        try:
            entries = _read_vdf(cfg)
        except (OSError, ValueError):
            continue
        ours = [e for e in entries if _is_ours(e)]
        if not ours:
            continue
        kept = [e for e in entries if not _is_ours(e)]
        _write_vdf(cfg, kept)
        for e in ours:
            appid = int(e.get("appid", 0) or 0) or compute_shortcut_appid(str(e.get("Exe", "")), SHORTCUT_NAME)
            for names in _grid_files(appid).values():
                for name in names:
                    p = cfg / "grid" / name
                    if p.is_file():
                        p.unlink()
        changed.append(cfg)
    return ShortcutResult(appid, SHORTCUT_NAME, tuple(changed), steam_running(proc_root))


class SteamService:
    """``Services.get("steam")``."""

    def __init__(self, services: Services | None, *, home: Path | None = None) -> None:
        self._services = services
        self.home = home or (services.paths.home if services is not None else Path.home())

    def _game_dir(self) -> str | None:
        if self._services is None:
            return None
        return self._services.config.get("paths.game_dir") or None

    def target(self) -> LaunchTarget:
        return launch_target()

    def is_added(self) -> bool:
        return is_in_steam(self.home, self.target())

    def target_ok(self) -> bool | None:
        return shortcut_target_ok(self.home)

    def add(self) -> ShortcutResult:
        result = add_to_steam(self.home, target=self.target(), game_dir=self._game_dir())
        self._remember(result.appid, list(result.users))
        return result

    def remove(self) -> ShortcutResult:
        result = remove_from_steam(self.home)
        self._remember(None, [])
        return result

    def _remember(self, appid: int | None, users: list[str]) -> None:
        if self._services is None:
            return
        try:
            self._services.config.set("steam.appid", appid)
            self._services.config.set("steam.users", users)
            self._services.config.save()
        except Exception:  # noqa: BLE001 - config errors must not undo the shortcut
            pass


def create_service(services: Services) -> SteamService:
    return SteamService(services)


__all__ = [
    "PLAY_OPTION",
    "SHORTCUT_NAME",
    "LaunchTarget",
    "ShortcutResult",
    "SteamService",
    "add_to_steam",
    "compute_shortcut_appid",
    "create_service",
    "discover_art",
    "dump_shortcuts_vdf",
    "find_shortcuts",
    "find_userdata_configs",
    "is_in_steam",
    "launch_target",
    "parse_shortcuts_vdf",
    "remove_from_steam",
    "rungameid",
    "shortcut_target_ok",
    "steam_running",
]
