# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Build the :class:`LaunchSpec` shared by the GUI PLAY button and ``--play``.

The game always starts through the engine's own ``scripts/run-linux.sh`` so
the engine stays the single source of truth for Wine/vkd3d/RADV setup::

    [gamescope argv --] bash <engine>/scripts/run-linux.sh <res> <hdr> [--hud] --log <path> [args]

The launcher only exports what it resolved itself (spec 9): ``GAME_DIR``,
``PROTON_DIR``, ``VODKA_EXE`` and, when configured, ``VKD3D_DLL_DIR``,
``VODKA_RUNTIME_DIR`` and ``MANGOHUD_CONFIGFILE``. Managed scales also receive an F10 startup hint. Other options come from
``linux.env``, which run-linux.sh sources itself. Because the script sources
that file *after* the launcher exported its env, a key set in linux.env wins
over a one-off ``KEY=VALUE`` override; :func:`shadowed_keys` reports those
(names only, never values).

No Qt imports.
"""

from __future__ import annotations

import os
import shlex
import shutil
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from radeonvi_launcher import hostenv
from radeonvi_launcher.core.linuxenv import LinuxEnvDocument, LinuxEnvError
from radeonvi_launcher.core.types import EngineInfo, LaunchSpec

if TYPE_CHECKING:
    from radeonvi_launcher.core.services import Services

# Wide presets inherit the user's HDR preference and set only the output.
WIDE_SIZES = ("2560x1080", "3440x1440", "3840x1600", "5120x2160", "3840x1080", "5120x1440")

#: Quick launch presets (spec 4.1) -> run-linux.sh flags. ``custom`` passes no
#: resolution/HDR flags, so linux.env (LARP_RESOLUTION, LARP_HDR) decides.
PRESETS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "4k-hdr": ("--4k", "--hdr"),
        "4k-sdr": ("--4k", "--sdr"),
        "1440p-hdr": ("--1440p", "--hdr"),
        "custom": (),
        **{size: ("--resolution", size) for size in WIDE_SIZES},
    }
)
DEFAULT_PRESET = "4k-hdr"
GAME_EXE_NAME = "game_scarlett_master.exe"
ENGINE_EXE_NAME = "vodka.exe"
ENGINE_EXE_CANDIDATES: tuple[str, ...] = ("vodka.exe", "target/x86_64-pc-windows-msvc/release/vodka.exe")
RUN_SCRIPT = "scripts/run-linux.sh"

#: launcher.json keys read here (owner C defines the schema).
CFG_GAME_DIR = "paths.game_dir"
CFG_VKD3D_DIR = "paths.vkd3d_dir"
CFG_RUNTIME_DIR = "paths.runtime_dir"
CFG_PRESET = "active_preset"
CFG_PRESET_FALLBACK = "preset"


class LaunchError(Exception):
    """A launch cannot be built. ``key`` is an i18n key (``console.launch.error.*``)."""

    def __init__(self, key: str, fix_id: str = "", **args: Any) -> None:
        super().__init__(key)
        self.key = key
        self.fix_id = fix_id
        self.args_map = dict(args)

    def message(self) -> str:
        from radeonvi_launcher.i18n import tr

        return tr(self.key, **self.args_map)

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.message()


@dataclass(frozen=True)
class LaunchOptions:
    """One-off choices on top of the saved config (CLI flags / PLAY menu)."""

    preset: str | None = None
    hdr: bool | None = None  # None: from preset
    hud: bool | None = None  # None: config mangohud.enabled
    gamescope: bool | None = None  # None: config gamescope.enabled
    engine: str | None = None  # tag or path of an engine checkout/bundle
    overrides: Mapping[str, str | None] = field(default_factory=dict)
    extra_args: tuple[str, ...] = ()
    when: datetime | None = None  # log timestamp (tests)


def _cfg(services: Services, key: str, default: Any = None) -> Any:
    try:
        value = services.config.get(key, default)
    except Exception:  # noqa: BLE001 - a broken config must not crash the launch path
        return default
    return default if value is None else value


def parse_overrides(items: Iterable[str]) -> dict[str, str]:
    """``KEY=VALUE`` strings -> dict; raises :class:`LaunchError` on bad input."""
    out: dict[str, str] = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not sep or not hostenv.is_valid_key(key):
            raise LaunchError("console.launch.error.bad_override", item=item)
        if "\x00" in value:
            raise LaunchError("console.launch.error.bad_override", item=key)
        out[key] = value
    return out


def find_engine_exe(root: Path) -> Path | None:
    for rel in ENGINE_EXE_CANDIDATES:
        cand = root / rel
        if cand.is_file():
            return cand
    return None


def resolve_engine(services: Services, override: str | None = None) -> tuple[Path, Path]:
    """(engine root, vodka.exe) from ``--engine`` or the engine service."""
    if override:
        cand = Path(os.path.expanduser(override))
        if not cand.is_absolute() and "/" not in override and not cand.exists():
            try:
                cand = services.paths.engine_dir(override)
            except ValueError:
                raise LaunchError("console.launch.error.engine_override", value=override) from None
        root = cand.resolve() if cand.exists() else cand
        if not (root / RUN_SCRIPT).is_file():
            raise LaunchError("console.launch.error.engine_override", value=override)
        exe = find_engine_exe(root)
        if exe is None:
            raise LaunchError("console.launch.error.engine_exe", fix_id="engine", root=str(root))
        return root, exe

    try:
        info: EngineInfo = services.engine.info()
    except Exception as exc:  # noqa: BLE001
        raise LaunchError("console.launch.error.engine", fix_id="engine", reason=str(exc)) from exc
    if info.root is None or info.run_script is None or not info.run_script.is_file():
        raise LaunchError("console.launch.error.engine", fix_id="engine", reason="")
    exe = info.exe if info.exe is not None and info.exe.is_file() else find_engine_exe(info.root)
    if exe is None:
        raise LaunchError("console.launch.error.engine_exe", fix_id="engine", root=str(info.root))
    return info.root, exe


def resolve_wineprefix(services: Services, engine_env: Mapping[str, str] | None = None) -> Path:
    """The prefix run-linux.sh will use: linux.env > process env > XDG default."""
    env = dict(engine_env if engine_env is not None else _engine_env(services))
    for key in ("WINEPREFIX",):
        value = env.get(key) or os.environ.get(key, "")
        if value and os.path.isabs(value):
            return Path(value)
    compat = env.get("STEAM_COMPAT_DATA_PATH") or os.environ.get("STEAM_COMPAT_DATA_PATH", "")
    if compat and os.path.isabs(compat):
        return Path(compat) / "pfx"
    return services.paths.engine_prefix


def _engine_env(services: Services) -> Mapping[str, str]:
    try:
        return services.config.engine_env()
    except Exception:  # noqa: BLE001
        return {}


def _valid_vkd3d_dir(p: Path) -> bool:
    return (p / "d3d12" / "d3d12.dll").is_file() and (p / "d3d12core" / "d3d12core.dll").is_file()


def _valid_runtime_dir(p: Path) -> bool:
    return (p / "SDL3.dll").is_file() and (p / "fsr").is_dir() and (p / "xess").is_dir()


@dataclass(frozen=True)
class WrapPlan:
    """Gamescope prefix (ending with ``--``, empty when off) and HUD decision."""

    prefix: tuple[str, ...] = ()
    run_linux_hud: bool = False
    env: Mapping[str, str] = field(default_factory=dict)
    dropped: tuple[str, ...] = ()
    issues: tuple[str, ...] = ()


def wrap_plan(
    services: Services,
    base_env: Mapping[str, str],
    *,
    gamescope: bool | None = None,
    hud: bool | None = None,
) -> WrapPlan:
    """Gamescope argv and MangoHud plan from owner C's ``core.gamescope``.

    With gamescope on, MangoHud runs as ``--mangoapp`` when available (one
    overlay, not two); otherwise run-linux.sh gets ``--hud``.
    """
    gs_cfg = _cfg(services, "gamescope", {}) or {}
    mh_cfg = dict(_cfg(services, "mangohud", {}) or {})
    if hud is not None:
        mh_cfg["enabled"] = hud
    enabled = bool(gs_cfg.get("enabled", False)) if gamescope is None else gamescope
    conf = services.paths.mangohud_conf
    conf_path = conf if conf.is_file() else None
    try:
        from radeonvi_launcher.core import gamescope as gs  # owner C
    except ImportError:
        if enabled:
            raise LaunchError("console.launch.error.gamescope_builder") from None
        want = bool(mh_cfg.get("enabled"))
        env = {"MANGOHUD_CONFIGFILE": str(conf_path)} if want and conf_path else {}
        return WrapPlan((), want, env)

    opts = replace(gs.GamescopeOptions.from_config(gs_cfg), enabled=enabled)
    caps = None
    if enabled:
        caps = gs.probe(services.run, which=lambda b: shutil.which(b, path=base_env.get("PATH")))
        if not caps.available:
            raise LaunchError("console.launch.error.gamescope_missing")
    plan = gs.hud_plan(opts, mh_cfg, config_path=conf_path, caps=caps)
    if not enabled:
        return WrapPlan((), plan.run_linux_hud, dict(plan.env))
    cmd = gs.build(gs.with_hud(opts, plan), caps)
    prefix = list(cmd.argv)
    if not prefix or prefix[-1] != "--":
        prefix.append("--")
    return WrapPlan(tuple(prefix), plan.run_linux_hud, dict(plan.env), tuple(cmd.dropped), tuple(cmd.issues))


def build_spec(
    services: Services,
    options: LaunchOptions | None = None,
    *,
    base_env: Mapping[str, str] | None = None,
) -> LaunchSpec:
    """Resolve the full launch. Raises :class:`LaunchError` with an i18n key."""
    opts = options or LaunchOptions()
    paths = services.paths
    base = dict(os.environ if base_env is None else base_env)

    preset = opts.preset or _cfg(services, CFG_PRESET) or _cfg(services, CFG_PRESET_FALLBACK) or DEFAULT_PRESET
    if preset not in PRESETS:
        raise LaunchError("console.launch.error.preset", preset=str(preset), choices=", ".join(PRESETS))
    flags = list(PRESETS[preset])
    if opts.hdr is not None:
        flags = [f for f in flags if f not in ("--hdr", "--sdr")]
        flags.append("--hdr" if opts.hdr else "--sdr")

    # Game folder
    game_dir_raw = _cfg(services, CFG_GAME_DIR, "")
    if not game_dir_raw:
        raise LaunchError("console.launch.error.game_dir", fix_id="game_dir")
    game_dir = Path(os.path.expanduser(str(game_dir_raw)))
    if not (game_dir / GAME_EXE_NAME).is_file():
        raise LaunchError("console.launch.error.game_exe", fix_id="game_dir", exe=GAME_EXE_NAME)

    root, exe = resolve_engine(services, opts.engine)

    proton = None
    try:
        proton = services.proton.selected()
    except Exception:  # noqa: BLE001
        proton = None
    if proton is None:
        raise LaunchError("console.launch.error.proton", fix_id="proton")
    if not os.access(proton.wine, os.X_OK):
        raise LaunchError("console.launch.error.proton_wine", fix_id="proton", name=proton.name)

    plan = wrap_plan(services, base, gamescope=opts.gamescope, hud=opts.hud)
    if plan.run_linux_hud:
        flags.append("--hud")

    overlay: dict[str, str] = {
        "GAME_DIR": str(game_dir),
        "PROTON_DIR": str(proton.path),
        "VODKA_EXE": str(exe),
    }
    vkd3d_raw = _cfg(services, CFG_VKD3D_DIR, "")
    if vkd3d_raw:
        vkd3d_dir = Path(os.path.expanduser(str(vkd3d_raw)))
        if _valid_vkd3d_dir(vkd3d_dir):
            overlay["VKD3D_DLL_DIR"] = str(vkd3d_dir)
    runtime_raw = _cfg(services, CFG_RUNTIME_DIR, "")
    runtime_dir = Path(os.path.expanduser(str(runtime_raw))) if runtime_raw else paths.runtime_dir
    if _valid_runtime_dir(runtime_dir):
        overlay["VODKA_RUNTIME_DIR"] = str(runtime_dir)
    overlay.update(plan.env)
    # Pass a startup hint only when the launcher owns the active scale.
    # This also handles managed profiles written by older launchers.
    try:
        doc = LinuxEnvDocument.load(paths.linux_env)
        scale = doc.managed().get("LARP_UPSCALER_SCALE")
        if scale and not doc.shadowing("LARP_UPSCALER_SCALE"):
            engine_doc = LinuxEnvDocument.load(root / "linux.env")
            if not any(a.key == "LARP_UPSCALER_SCALE" for a in engine_doc.assignments()):
                overlay["RADEONVI_UPSCALER_SCALE"] = scale
    except (OSError, LinuxEnvError):
        pass  # The regular launch script still handles the user's file.

    overrides = dict(opts.overrides or {})
    for key in overrides:
        if not hostenv.is_valid_key(key):
            raise LaunchError("console.launch.error.bad_override", item=key)

    log_path = paths.play_log(opts.when)
    argv: list[str] = []
    argv.extend(plan.prefix)
    argv.extend(["bash", str(root / RUN_SCRIPT), *flags, "--log", str(log_path), *opts.extra_args])

    env = hostenv.child_env(overlay, overrides, base=base)
    shown = dict(overlay)
    shown.update({k: v for k, v in overrides.items() if v is not None})
    return LaunchSpec(
        argv=tuple(argv),
        env=env,
        cwd=root,
        log_path=log_path,
        wineprefix=resolve_wineprefix(services),
        env_overlay=shown,
        preset=preset,
        gamescope=bool(plan.prefix),
    )


def shadowed_keys(spec: LaunchSpec, engine_env: Mapping[str, str]) -> list[str]:
    """Keys the launcher sets that linux.env also sets (linux.env wins). Names only."""
    return sorted(k for k in spec.env_overlay if k in engine_env)


def dry_run_text(
    spec: LaunchSpec,
    *,
    base_env: Mapping[str, str] | None = None,
    engine_env: Mapping[str, str] | None = None,
) -> str:
    """Human-readable ``--dry-run`` output: argv, env diff, log path.

    The diff is between the launcher's own environment and the child env, so
    it never contains linux.env contents (run-linux.sh sources that itself).
    """
    base = dict(os.environ if base_env is None else base_env)
    diff = hostenv.diff_env(base, dict(spec.env))
    lines = [
        "argv: " + shlex.join(spec.argv),
        f"cwd: {spec.cwd}",
        f"log: {spec.log_path}",
        f"wineprefix: {spec.wineprefix}",
        f"preset: {spec.preset}" + (" (gamescope)" if spec.gamescope else ""),
        "env:",
    ]
    for key, value in diff.added:
        lines.append(f"  + {key}={value}")
    for key, _old, new in diff.changed:
        lines.append(f"  ~ {key}={new}")
    for key in diff.removed:
        lines.append(f"  - {key}")
    if diff.empty:
        lines.append("  (unchanged)")
    shadowed = shadowed_keys(spec, engine_env or {})
    if shadowed:
        lines.append("note: linux.env also sets " + ", ".join(shadowed) + " (its value wins)")
    return "\n".join(lines) + "\n"


def preset_flags(preset: str) -> Sequence[str]:
    return PRESETS[preset]


__all__ = [
    "DEFAULT_PRESET",
    "ENGINE_EXE_NAME",
    "GAME_EXE_NAME",
    "PRESETS",
    "RUN_SCRIPT",
    "LaunchError",
    "LaunchOptions",
    "build_spec",
    "dry_run_text",
    "find_engine_exe",
    "WrapPlan",
    "parse_overrides",
    "preset_flags",
    "resolve_engine",
    "resolve_wineprefix",
    "shadowed_keys",
    "wrap_plan",
]
