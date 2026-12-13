# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""``launcher.json``: load/save (atomic), schema version, migrations, defaults.

The file is ``$XDG_CONFIG_HOME/radeonvi-launcher/launcher.json``. Schema v1
(every key optional; :data:`DEFAULTS` fills the gaps on read)::

    schema_version          1
    language                "auto" | "en" | "hu"
    paths.game_dir          str | null
    paths.engine.mode       "release" | "source" | "none"
    paths.engine.tag        str | null        (release mode: engines/<tag>/)
    paths.engine.previous_tag str | null      (rollback target)
    paths.engine.source_dir str | null        (source mode checkout)
    paths.proton_dir / vkd3d_dir / runtime_dir   str | null
    engines.keep            int  (installed engine versions to keep, 2)
    active_preset           key in core.launch.PRESETS, including wide output sizes
    gamescope.*             see core.gamescope.DEFAULTS
    mangohud.*              see core.gamescope.MANGOHUD_DEFAULTS
    ui.geometry             str | null (Qt saveGeometry, base64)
    ui.last_page            page id
    ui.reduce_motion / backdrop / show_keys / minimize_on_play   bool
    update.channel          "stable" | "beta"
    update.auto_check       bool
    update.last_check       float | null (epoch seconds)
    update.skipped          [tag, ...]
    steam.appid             int | null
    steam.users             [str, ...]
    recommendations.declined [hardware signature, ...]
    dismissed_banners       [banner id, ...]

Unknown keys are kept as they are (a newer launcher's data survives an older
one), and a file with a newer ``schema_version`` is never downgraded. A file
that is not valid JSON is moved aside to ``launcher.json.corrupt-<UTC>`` and
the defaults are used.

:class:`LauncherConfig` implements ``core.services.ConfigService``; its
:meth:`engine_env` is the effective result of sourcing the user's
``linux.env`` and then ``<engine root>/linux.env`` (the order run-linux.sh
uses). No Qt imports.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from radeonvi_launcher.core import launch, linuxenv
from radeonvi_launcher.paths import LINUX_ENV_NAME, Paths, utc_stamp

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1

PRESETS = tuple(launch.PRESETS)
LANG_CHOICES: tuple[str, ...] = ("auto", "en", "hu")
ENGINE_MODES: tuple[str, ...] = ("release", "source", "none")
CHANNELS: tuple[str, ...] = ("stable", "beta")


def _gamescope_defaults() -> dict[str, Any]:
    # Imported lazily to keep the module graph simple (gamescope imports nothing of ours).
    from radeonvi_launcher.core.gamescope import DEFAULTS as GS, MANGOHUD_DEFAULTS as MH

    return {"gamescope": copy.deepcopy(dict(GS)), "mangohud": copy.deepcopy(dict(MH))}


def _base_defaults() -> dict[str, Any]:
    data: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "language": "en",
        "paths": {
            "game_dir": None,
            "engine": {"mode": "none", "tag": None, "previous_tag": None, "source_dir": None},
            "proton_dir": None,
            "vkd3d_dir": None,
            "runtime_dir": None,
        },
        "engines": {"keep": 2},
        "active_preset": "4k-hdr",
        "ui": {
            "geometry": None,
            "last_page": "play",
            "reduce_motion": False,
            "backdrop": True,
            "show_keys": False,
            "minimize_on_play": True,
        },
        "update": {"channel": "stable", "auto_check": True, "last_check": None, "skipped": []},
        "steam": {"appid": None, "users": []},
        "recommendations": {"declined": []},
        "dismissed_banners": [],
    }
    data.update(_gamescope_defaults())
    return data


DEFAULTS: Mapping[str, Any] = _base_defaults()


class ConfigError(ValueError):
    """Invalid value for a known launcher.json key."""


# ------------------------------------------------------------------ validation
def _opt_str(v: Any) -> bool:
    return v is None or isinstance(v, str)


def _bool(v: Any) -> bool:
    return isinstance(v, bool)


def _one_of(*choices: Any) -> Callable[[Any], bool]:
    return lambda v: v in choices


def _str_list(v: Any) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def _int_range(lo: int, hi: int, *, optional: bool = False) -> Callable[[Any], bool]:
    def check(v: Any) -> bool:
        if v is None:
            return optional
        return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi

    return check


def _opt_number(v: Any) -> bool:
    return v is None or (isinstance(v, (int, float)) and not isinstance(v, bool))


#: Type checks for known leaf keys. Unknown keys are accepted as-is.
VALIDATORS: Mapping[str, Callable[[Any], bool]] = {
    "schema_version": lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 1,
    "language": _one_of(*LANG_CHOICES),
    "paths.game_dir": _opt_str,
    "paths.engine.mode": _one_of(*ENGINE_MODES),
    "paths.engine.tag": _opt_str,
    "paths.engine.previous_tag": _opt_str,
    "paths.engine.source_dir": _opt_str,
    "paths.proton_dir": _opt_str,
    "paths.vkd3d_dir": _opt_str,
    "paths.runtime_dir": _opt_str,
    "engines.keep": _int_range(1, 20),
    "active_preset": _one_of(*PRESETS),
    "ui.geometry": _opt_str,
    "ui.last_page": lambda v: isinstance(v, str) and bool(v),
    "ui.reduce_motion": _bool,
    "ui.backdrop": _bool,
    "ui.show_keys": _bool,
    "ui.minimize_on_play": _bool,
    "update.channel": _one_of(*CHANNELS),
    "update.auto_check": _bool,
    "update.last_check": _opt_number,
    "update.skipped": _str_list,
    "steam.appid": _int_range(0, 2**32 - 1, optional=True),
    "steam.users": _str_list,
    "recommendations.declined": _str_list,
    "dismissed_banners": _str_list,
}


def _extra_validators() -> dict[str, Callable[[Any], bool]]:
    from radeonvi_launcher.core.gamescope import config_validators

    return dict(config_validators())


# ------------------------------------------------------------------ helpers
def _split(key: str) -> list[str]:
    parts = key.split(".")
    if not key or any(not p for p in parts):
        raise ConfigError(f"invalid config key: {key!r}")
    return parts


def _lookup(tree: Mapping[str, Any], parts: list[str]) -> tuple[bool, Any]:
    node: Any = tree
    for part in parts:
        if not isinstance(node, Mapping) or part not in node:
            return False, None
        node = node[part]
    return True, node


def deep_merge(base: Mapping[str, Any], over: Mapping[str, Any]) -> dict[str, Any]:
    """Recursive merge; ``over`` wins, dicts merge, other values replace."""
    out = copy.deepcopy(dict(base))
    for k, v in over.items():
        if isinstance(v, Mapping) and isinstance(out.get(k), Mapping):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _jsonable(value: Any) -> Any:
    try:
        return json.loads(json.dumps(value))
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"value is not JSON serializable: {exc}") from None


# ------------------------------------------------------------------ migrations
def _migrate_0_to_1(data: dict[str, Any]) -> dict[str, Any]:
    """Pre-release flat files: top-level ``game_dir``/``proton_dir``/... keys."""
    paths = data.setdefault("paths", {})
    if not isinstance(paths, dict):
        paths = data["paths"] = {}
    for key in ("game_dir", "proton_dir", "vkd3d_dir", "runtime_dir"):
        if key in data and key not in paths:
            paths[key] = data.pop(key)
    if "engine_dir" in data:
        engine = paths.setdefault("engine", {})
        if isinstance(engine, dict) and "source_dir" not in engine:
            engine["source_dir"] = data.pop("engine_dir")
            engine.setdefault("mode", "source")
    if "lang" in data and "language" not in data:
        data["language"] = data.pop("lang")
    data["schema_version"] = 1
    return data


#: ``{from_version: fn(data) -> data}``; applied in order up to SCHEMA_VERSION.
MIGRATIONS: Mapping[int, Callable[[dict[str, Any]], dict[str, Any]]] = {0: _migrate_0_to_1}


def migrate(data: Mapping[str, Any]) -> tuple[dict[str, Any], int]:
    """Bring ``data`` to :data:`SCHEMA_VERSION`. Returns ``(data, from_version)``.

    A newer version is left as it is (never downgraded).
    """
    out = copy.deepcopy(dict(data))
    version = out.get("schema_version", 0)
    if not isinstance(version, int) or isinstance(version, bool) or version < 0:
        version = 0
    start = version
    while version < SCHEMA_VERSION:
        step = MIGRATIONS.get(version)
        if step is None:
            raise ConfigError(f"no migration from schema {version}")
        out = step(out)
        version += 1
        out["schema_version"] = version
    if version == SCHEMA_VERSION and out.get("preset") in PRESETS and "active_preset" not in out:
        out["active_preset"] = out.pop("preset")
    return out, start


# ------------------------------------------------------------------ service
class LauncherConfig:
    """launcher.json + effective engine env. Thread-safe."""

    def __init__(self, paths: Paths, *, environ: Mapping[str, str] | None = None) -> None:
        self._paths = paths
        self._environ = environ
        self._lock = threading.RLock()
        self._data: dict[str, Any] = {}
        self._dirty = False
        self._validators: dict[str, Callable[[Any], bool]] = dict(VALIDATORS)
        self._validators.update(_extra_validators())
        #: i18n key of the last load problem ("" if none).
        self.load_error = ""
        #: schema version the file had before migration (None: no file).
        self.loaded_version: int | None = None
        self._env_cache: tuple[tuple[Any, ...], dict[str, str]] | None = None
        self.reload()

    # ------------------------------------------------------------ protocol
    @property
    def path(self) -> Path:
        return self._paths.launcher_json

    @property
    def paths(self) -> Paths:
        return self._paths

    @property
    def dirty(self) -> bool:
        return self._dirty

    def get(self, key: str, default: Any = None) -> Any:
        parts = _split(key)
        with self._lock:
            found, value = _lookup(self._data, parts)
            if not found:
                found, value = _lookup(DEFAULTS, parts)
            if not found:
                return default
            if isinstance(value, Mapping):
                _f, dflt = _lookup(DEFAULTS, parts)
                if isinstance(dflt, Mapping):
                    value = deep_merge(dflt, value)
            return copy.deepcopy(value)

    def set(self, key: str, value: Any) -> None:
        parts = _split(key)
        value = _jsonable(value)
        check = self._validators.get(key)
        if check is not None and not check(value):
            raise ConfigError(f"invalid value for {key}")
        if isinstance(value, dict):
            for sub_key, sub_value in _flatten(value, key):
                sub_check = self._validators.get(sub_key)
                if sub_check is not None and not sub_check(sub_value):
                    raise ConfigError(f"invalid value for {sub_key}")
        with self._lock:
            node = self._data
            for part in parts[:-1]:
                child = node.get(part)
                if not isinstance(child, dict):
                    child = {}
                    node[part] = child
                node = child
            if node.get(parts[-1], _MISSING) != value:
                node[parts[-1]] = value
                self._dirty = True

    def unset(self, key: str) -> None:
        """Remove ``key`` so the default applies again."""
        parts = _split(key)
        with self._lock:
            node: Any = self._data
            for part in parts[:-1]:
                node = node.get(part) if isinstance(node, dict) else None
                if node is None:
                    return
            if isinstance(node, dict) and parts[-1] in node:
                del node[parts[-1]]
                self._dirty = True

    def snapshot(self) -> Mapping[str, Any]:
        with self._lock:
            return deep_merge(DEFAULTS, self._data)

    def raw(self) -> dict[str, Any]:
        """The stored tree without defaults (what save() writes)."""
        with self._lock:
            return copy.deepcopy(self._data)

    def save(self) -> None:
        with self._lock:
            data = copy.deepcopy(self._data)
            current = data.get("schema_version")
            if not isinstance(current, int) or current < SCHEMA_VERSION:
                data["schema_version"] = SCHEMA_VERSION
            text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
            self._paths.assert_writable(self.path)
            linuxenv.atomic_write_text(self.path, text, mode=0o600)
            self._data = data
            self._dirty = False

    def reload(self) -> None:
        with self._lock:
            self.load_error = ""
            self.loaded_version = None
            try:
                raw_text = self.path.read_text(encoding="utf-8")
            except FileNotFoundError:
                self._data = {"schema_version": SCHEMA_VERSION}
                self._dirty = False
                return
            except (OSError, UnicodeDecodeError):
                log.warning("launcher.json could not be read; using defaults")
                self.load_error = "settings.config.error.unreadable"
                self._data = {"schema_version": SCHEMA_VERSION}
                self._dirty = False
                return
            try:
                data = json.loads(raw_text)
                if not isinstance(data, dict):
                    raise ValueError("not an object")
            except ValueError:
                self._quarantine()
                self.load_error = "settings.config.error.corrupt"
                self._data = {"schema_version": SCHEMA_VERSION}
                self._dirty = False
                return
            try:
                migrated, start = migrate(data)
            except ConfigError:
                self._quarantine()
                self.load_error = "settings.config.error.corrupt"
                self._data = {"schema_version": SCHEMA_VERSION}
                self._dirty = False
                return
            self.loaded_version = start
            self._data = _drop_invalid(migrated, self._validators)
            self._dirty = start < SCHEMA_VERSION or self._data != migrated

    def _quarantine(self) -> None:
        bad = self.path.with_name(f"{self.path.name}.corrupt-{utc_stamp()}")
        try:
            os.replace(self.path, bad)
            log.warning("launcher.json was not valid JSON; moved aside to %s", bad.name)
        except OSError:
            pass

    # ------------------------------------------------------------ engine env
    def engine_root(self) -> Path | None:
        """Engine root from the config (source checkout or installed tag)."""
        mode = self.get("paths.engine.mode")
        if mode == "source":
            src = self.get("paths.engine.source_dir")
            return Path(src) if isinstance(src, str) and os.path.isabs(src) else None
        if mode == "release":
            tag = self.get("paths.engine.tag")
            if isinstance(tag, str) and tag:
                try:
                    return self._paths.engine_dir(tag)
                except ValueError:
                    return None
        return None

    def env_files(self) -> tuple[Path, ...]:
        """linux.env files run-linux.sh sources, in order."""
        files = [self._paths.linux_env]
        root = self.engine_root()
        if root is not None:
            files.append(root / LINUX_ENV_NAME)
        return tuple(files)

    def engine_env(self) -> Mapping[str, str]:
        """Keys set by the linux.env files after sourcing them (cached by mtime)."""
        files = self.env_files()
        key: list[Any] = [str(f) for f in files]
        for f in files:
            try:
                st = f.stat()
                key.append((st.st_mtime_ns, st.st_size))
            except OSError:
                key.append(None)
        cache_key = tuple(key)
        with self._lock:
            if self._env_cache is not None and self._env_cache[0] == cache_key:
                return dict(self._env_cache[1])
        base = dict(os.environ if self._environ is None else self._environ)
        base.setdefault("HOME", str(self._paths.home))
        try:
            env = linuxenv.read_effective(files, base, home=str(self._paths.home))
        except (OSError, linuxenv.LinuxEnvError):
            env = {}
        with self._lock:
            self._env_cache = (cache_key, env)
        return dict(env)

    def effective_paths(self) -> Paths:
        """:class:`Paths` with linux.env overrides (``LARP_DATA_LINUX``, ...) applied."""
        env = dict(os.environ if self._environ is None else self._environ)
        env.update(self.engine_env())
        env.setdefault("HOME", str(self._paths.home))
        resolved = Paths.from_env(env, home=self._paths.home)
        # launcher-owned XDG roots stay as given; only engine roots follow linux.env
        return Paths(
            home=self._paths.home,
            config_home=self._paths.config_home,
            data_home=self._paths.data_home,
            cache_home=self._paths.cache_home,
            state_home=self._paths.state_home,
            engine_data_root=resolved.engine_data_root,
            engine_cache_root=resolved.engine_cache_root,
            engine_compat_data=resolved.engine_compat_data,
            engine_prefix=resolved.engine_prefix,
        )

    # ------------------------------------------------------------ helpers
    def decline_recommendations(self, signature: str) -> None:
        declined = list(self.get("recommendations.declined", []))
        if signature not in declined:
            declined.append(signature)
            self.set("recommendations.declined", declined)

    def recommendations_declined(self, signature: str) -> bool:
        return signature in (self.get("recommendations.declined", []) or [])

    def dismiss_banner(self, banner_id: str) -> None:
        dismissed = list(self.get("dismissed_banners", []))
        if banner_id not in dismissed:
            dismissed.append(banner_id)
            self.set("dismissed_banners", dismissed)

    def banner_dismissed(self, banner_id: str) -> bool:
        return banner_id in (self.get("dismissed_banners", []) or [])


_MISSING = object()


def _flatten(tree: Mapping[str, Any], prefix: str) -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    for k, v in tree.items():
        full = f"{prefix}.{k}" if prefix else str(k)
        out.append((full, v))
        if isinstance(v, Mapping):
            out.extend(_flatten(v, full))
    return out


def _drop_invalid(data: dict[str, Any], validators: Mapping[str, Callable[[Any], bool]]) -> dict[str, Any]:
    """Remove known keys whose stored value fails validation (default applies)."""
    out = copy.deepcopy(data)
    for key, value in _flatten(data, ""):
        check = validators.get(key)
        if check is None or check(value):
            continue
        parts = key.split(".")
        node: Any = out
        for part in parts[:-1]:
            node = node.get(part) if isinstance(node, dict) else None
            if node is None:
                break
        if isinstance(node, dict):
            node.pop(parts[-1], None)
            log.warning("launcher.json: invalid value for %s ignored", key)
    return out


def create_service(services: Any) -> LauncherConfig:
    """``SERVICE_FACTORIES['config']``."""
    return LauncherConfig(services.paths)


__all__ = [
    "CHANNELS",
    "DEFAULTS",
    "ENGINE_MODES",
    "LANG_CHOICES",
    "MIGRATIONS",
    "PRESETS",
    "SCHEMA_VERSION",
    "VALIDATORS",
    "ConfigError",
    "LauncherConfig",
    "create_service",
    "deep_merge",
    "migrate",
]
