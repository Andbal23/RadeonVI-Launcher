# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""XDG path resolution for the launcher and the engine it drives (spec section 8).

Everything here is pure: :meth:`Paths.from_env` takes an explicit ``env``
mapping and ``home`` so tests can point the whole tree at a temp dir.

Two families of paths live here:

* launcher-owned (``$XDG_*_HOME/radeonvi-launcher``): created on demand by
  :meth:`Paths.ensure`;
* engine-owned (``vodka-linux-amd``): ``linux.env`` (shared with
  ``scripts/run-linux.sh``), the engine data/cache roots, the Wine prefix and
  the game's save directory. The launcher never creates these, and the saves
  directory is read-only for every launcher code path: use
  :meth:`Paths.assert_writable` before any write or delete.

No Qt imports.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from radeonvi_launcher import APP_SLUG

#: Directory name the engine (``scripts/run-linux.sh``) uses under XDG roots.
ENGINE_SLUG = "vodka-linux-amd"
#: Title id folder under the engine data root that holds settings.ini and saves.
TITLE_ID = "7952987A"

LINUX_ENV_NAME = "linux.env"
SETTINGS_INI_NAME = "settings.ini"


class ProtectedPathError(PermissionError):
    """Raised when launcher code tries to write inside a protected tree (saves)."""


def utc_stamp(when: datetime | None = None) -> str:
    """Return a filesystem-safe UTC timestamp such as ``20261212T101500Z``."""
    when = when or datetime.now(timezone.utc)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _xdg(env: Mapping[str, str], var: str, home: Path, default_rel: str) -> Path:
    """Resolve one XDG base dir. Per the XDG spec, relative values are invalid."""
    value = env.get(var, "")
    if value and os.path.isabs(value):
        return Path(value)
    return home / default_rel


def _abs_env(env: Mapping[str, str], var: str) -> Path | None:
    value = env.get(var, "")
    if value and os.path.isabs(value):
        return Path(value)
    return None


def is_within(path: os.PathLike[str] | str, root: os.PathLike[str] | str) -> bool:
    """True if ``path`` is ``root`` or inside it, after resolving symlinks and ``..``.

    Works for paths that do not exist yet (``strict=False``).
    """
    p = os.path.realpath(os.fspath(path))
    r = os.path.realpath(os.fspath(root))
    try:
        return os.path.commonpath([p, r]) == r
    except ValueError:  # different drives / mixed absolute+relative
        return False


def package_dir() -> Path:
    """Directory of the installed package (works from source and PyInstaller onedir)."""
    return Path(__file__).resolve().parent


def resource_dir(name: str) -> Path:
    """Bundled data directory inside the package, e.g. ``assets`` or ``i18n``.

    PyInstaller builds must place data files at ``radeonvi_launcher/<name>``
    inside the bundle so this resolves the same way as from source.
    """
    return package_dir() / name


@dataclass(frozen=True)
class Paths:
    """Resolved locations. Construct with :meth:`from_env`; all fields are absolute."""

    home: Path
    config_home: Path
    data_home: Path
    cache_home: Path
    state_home: Path
    #: ``$LARP_DATA_LINUX`` or ``$XDG_DATA_HOME/vodka-linux-amd/data``.
    engine_data_root: Path
    #: ``$LARP_CACHE_LINUX`` or ``$XDG_CACHE_HOME/vodka-linux-amd``.
    engine_cache_root: Path
    #: ``$STEAM_COMPAT_DATA_PATH`` or ``$XDG_DATA_HOME/vodka-linux-amd/proton_compat``.
    engine_compat_data: Path
    #: ``$WINEPREFIX`` or ``<engine_compat_data>/pfx``.
    engine_prefix: Path

    # ------------------------------------------------------------------ build
    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        home: os.PathLike[str] | str | None = None,
    ) -> Paths:
        """Resolve all paths from ``env`` (default ``os.environ``).

        Pass a merged mapping (process env + parsed ``linux.env``) to honour
        engine overrides such as ``LARP_DATA_LINUX`` the same way run-linux.sh
        does.
        """
        env = os.environ if env is None else env
        if home is None:
            home_s = env.get("HOME") or os.path.expanduser("~")
            home_p = Path(home_s)
        else:
            home_p = Path(home)
        if not home_p.is_absolute():
            raise ValueError(f"home must be absolute: {home_p!s}")

        config_home = _xdg(env, "XDG_CONFIG_HOME", home_p, ".config")
        data_home = _xdg(env, "XDG_DATA_HOME", home_p, ".local/share")
        cache_home = _xdg(env, "XDG_CACHE_HOME", home_p, ".cache")
        state_home = _xdg(env, "XDG_STATE_HOME", home_p, ".local/state")

        engine_data_root = _abs_env(env, "LARP_DATA_LINUX") or data_home / ENGINE_SLUG / "data"
        engine_cache_root = _abs_env(env, "LARP_CACHE_LINUX") or cache_home / ENGINE_SLUG
        engine_compat = (
            _abs_env(env, "STEAM_COMPAT_DATA_PATH") or data_home / ENGINE_SLUG / "proton_compat"
        )
        engine_prefix = _abs_env(env, "WINEPREFIX") or engine_compat / "pfx"

        return cls(
            home=home_p,
            config_home=config_home,
            data_home=data_home,
            cache_home=cache_home,
            state_home=state_home,
            engine_data_root=engine_data_root,
            engine_cache_root=engine_cache_root,
            engine_compat_data=engine_compat,
            engine_prefix=engine_prefix,
        )

    # --------------------------------------------------------- launcher config
    @property
    def config_dir(self) -> Path:
        return self.config_home / APP_SLUG

    @property
    def launcher_json(self) -> Path:
        return self.config_dir / "launcher.json"

    @property
    def mangohud_conf(self) -> Path:
        return self.config_dir / "mangohud.conf"

    # ------------------------------------------------- engine shared config
    @property
    def engine_config_dir(self) -> Path:
        return self.config_home / ENGINE_SLUG

    @property
    def linux_env(self) -> Path:
        """``linux.env`` shared with run-linux.sh (managed block only; see linuxenv)."""
        return self.engine_config_dir / LINUX_ENV_NAME

    @property
    def linux_env_backup(self) -> Path:
        return self.engine_config_dir / (LINUX_ENV_NAME + ".bak")

    # ------------------------------------------------------- launcher data
    @property
    def data_dir(self) -> Path:
        return self.data_home / APP_SLUG

    @property
    def engines_dir(self) -> Path:
        return self.data_dir / "engines"

    def engine_dir(self, tag: str) -> Path:
        _check_component(tag)
        return self.engines_dir / tag

    @property
    def source_checkout_dir(self) -> Path:
        return self.data_dir / "src" / "RadeonVI"

    @property
    def vkd3d_root(self) -> Path:
        return self.data_dir / "vkd3d-proton"

    def vkd3d_dir(self, version: str) -> Path:
        _check_component(version)
        return self.vkd3d_root / version

    @property
    def runtime_dir(self) -> Path:
        return self.data_dir / "runtime"

    @property
    def proton_dir(self) -> Path:
        """Launcher-managed Proton installs (used only when no Steam root exists)."""
        return self.data_dir / "proton"

    @property
    def save_backups_dir(self) -> Path:
        return self.data_dir / "save-backups"

    @property
    def icons_dir(self) -> Path:
        return self.data_dir / "icons"

    # ------------------------------------------------------ launcher cache
    @property
    def cache_dir(self) -> Path:
        return self.cache_home / APP_SLUG

    @property
    def downloads_dir(self) -> Path:
        return self.cache_dir / "downloads"

    @property
    def github_cache_dir(self) -> Path:
        return self.cache_dir / "github"

    @property
    def backdrop_cache_dir(self) -> Path:
        return self.cache_dir / "backdrop"

    # ------------------------------------------------------ launcher state
    @property
    def state_dir(self) -> Path:
        return self.state_home / APP_SLUG

    @property
    def logs_dir(self) -> Path:
        return self.state_dir / "logs"

    @property
    def launcher_log(self) -> Path:
        return self.logs_dir / "launcher.log"

    def play_log(self, when: datetime | None = None) -> Path:
        return self.logs_dir / f"play-{utc_stamp(when)}.log"

    @property
    def latest_play_log(self) -> Path:
        return self.logs_dir / "latest-play.log"

    def build_log(self, when: datetime | None = None) -> Path:
        return self.logs_dir / f"build-{utc_stamp(when)}.log"

    def bench_log(self, when: datetime | None = None) -> Path:
        return self.logs_dir / f"bench-{utc_stamp(when)}.log"

    @property
    def diagnostics_dir(self) -> Path:
        return self.state_dir / "diagnostics"

    @property
    def labs_exports_dir(self) -> Path:
        return self.state_dir / "labs-exports"

    @property
    def last_session_json(self) -> Path:
        return self.state_dir / "last_session.json"

    # ------------------------------------------------- engine-owned (read)
    @property
    def saves_dir(self) -> Path:
        """Game save + settings folder. READ-ONLY for the launcher (backup *from* only)."""
        return self.engine_data_root / TITLE_ID

    @property
    def settings_ini(self) -> Path:
        """Game settings file. Writes go through core.settings_ini only (allow-listed)."""
        return self.saves_dir / SETTINGS_INI_NAME

    @property
    def milestones_json(self) -> Path:
        return self.state_home / ENGINE_SLUG / "milestones.json"

    # --------------------------------------------------------------- helpers
    def launcher_dirs(self) -> tuple[Path, ...]:
        """Directories the launcher owns and may create."""
        return (
            self.config_dir,
            self.data_dir,
            self.engines_dir,
            self.vkd3d_root,
            self.runtime_dir,
            self.save_backups_dir,
            self.icons_dir,
            self.cache_dir,
            self.downloads_dir,
            self.github_cache_dir,
            self.backdrop_cache_dir,
            self.state_dir,
            self.logs_dir,
            self.diagnostics_dir,
            self.labs_exports_dir,
        )

    def ensure(self) -> None:
        """Create launcher-owned directories (never engine dirs or saves)."""
        for d in self.launcher_dirs():
            self.assert_writable(d)
            d.mkdir(parents=True, exist_ok=True)

    def is_protected(self, path: os.PathLike[str] | str) -> bool:
        """True if ``path`` is inside the game's save directory."""
        return is_within(path, self.saves_dir)

    def assert_writable(
        self,
        path: os.PathLike[str] | str,
        *,
        allow: tuple[os.PathLike[str] | str, ...] = (),
    ) -> None:
        """Raise :class:`ProtectedPathError` if ``path`` is inside the saves dir.

        ``allow`` lists exact files that a specific, reviewed code path may
        write (the only intended use is ``settings_ini`` and its ``.bak-*``
        siblings from ``core.settings_ini``). Directories are never allowed.
        """
        if not self.is_protected(path):
            return
        real = os.path.realpath(os.fspath(path))
        for allowed in allow:
            if real == os.path.realpath(os.fspath(allowed)) and real != os.path.realpath(
                os.fspath(self.saves_dir)
            ):
                return
        raise ProtectedPathError(f"refusing to write inside the game save directory: {path!s}")


def _check_component(name: str) -> None:
    """Reject tags/versions that would escape their parent directory."""
    if not name or name in {".", ".."} or "/" in name or "\x00" in name:
        raise ValueError(f"invalid path component: {name!r}")


__all__ = [
    "ENGINE_SLUG",
    "LINUX_ENV_NAME",
    "SETTINGS_INI_NAME",
    "TITLE_ID",
    "Paths",
    "ProtectedPathError",
    "is_within",
    "package_dir",
    "resource_dir",
    "utc_stamp",
]
