# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Gamescope & overlays (spec 4.4): options, capability probe, argv builder,
command preview, MangoHud presets.

The launcher wraps the whole ``run-linux.sh`` invocation in gamescope, so the
engine needs no change::

    gamescope -W 3840 -H 2160 -f --hdr-enabled ... -- bash <engine>/scripts/run-linux.sh --4k --hdr --log ...

Options live in launcher.json under ``gamescope`` and ``mangohud``
(:data:`DEFAULTS`, :data:`MANGOHUD_DEFAULTS`). The builder only emits flags
the installed gamescope understands (:class:`GamescopeCaps` from
``gamescope --help``); options it cannot express are reported in
:attr:`GamescopeCommand.dropped` so the UI can say so. Older builds that
predate ``-F/--filter`` get ``-U`` (FSR) / ``-Y`` (NIS).

MangoHud: either the plain Vulkan layer (run-linux.sh ``--hud``, which reads
``MANGOHUD_CONFIGFILE``) or gamescope's ``--mangoapp``; never both, which
would draw two overlays (:func:`hud_plan`).

No Qt imports; all host access goes through an injected runner/which.
"""

from __future__ import annotations

import re
import shlex
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

from radeonvi_launcher.core.types import CommandRunner

FILTERS: tuple[str, ...] = ("linear", "nearest", "fsr", "nis", "pixel")
SCALERS: tuple[str, ...] = ("auto", "integer", "fit", "fill", "stretch")
MODES: tuple[str, ...] = ("fullscreen", "borderless", "windowed")
MANGOHUD_PRESETS: tuple[str, ...] = ("minimal", "full", "portwatch")
SHARPNESS_RANGE = (0, 20)
MAX_SIZE = 16384
MAX_REFRESH = 1000

#: launcher.json ``gamescope`` defaults. 0 means "gamescope's own default".
DEFAULTS: Mapping[str, Any] = MappingProxyType(
    {
        "enabled": False,
        "output_width": 0,
        "output_height": 0,
        "game_width": 0,
        "game_height": 0,
        "refresh": 0,
        "mode": "fullscreen",
        "vrr": False,
        "hdr": False,
        "filter": "",  # "" = gamescope default (linear)
        "scaler": "auto",
        "sharpness": None,  # None = gamescope default
        "framerate_limit": 0,
        "expose_wayland": False,
        "force_grab_cursor": False,
        "rt": False,
        "mangoapp": False,
        "extra_args": "",
    }
)

#: launcher.json ``mangohud`` defaults.
MANGOHUD_DEFAULTS: Mapping[str, Any] = MappingProxyType(
    {
        "enabled": False,
        "preset": "portwatch",
        #: True once the user edited ~/.config/radeonvi-launcher/mangohud.conf
        #: by hand; the launcher then never rewrites it from the preset.
        "custom_config": False,
    }
)


def config_validators() -> dict[str, Callable[[Any], bool]]:
    """Validators for ``gamescope.*``/``mangohud.*`` launcher.json keys."""

    def size(v: Any) -> bool:
        return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= MAX_SIZE

    def boolean(v: Any) -> bool:
        return isinstance(v, bool)

    def sharp(v: Any) -> bool:
        return v is None or (isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 20)

    return {
        "gamescope.enabled": boolean,
        "gamescope.output_width": size,
        "gamescope.output_height": size,
        "gamescope.game_width": size,
        "gamescope.game_height": size,
        "gamescope.refresh": lambda v: isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= MAX_REFRESH,
        "gamescope.mode": lambda v: v in MODES,
        "gamescope.vrr": boolean,
        "gamescope.hdr": boolean,
        "gamescope.filter": lambda v: v == "" or v in FILTERS,
        "gamescope.scaler": lambda v: v in SCALERS,
        "gamescope.sharpness": sharp,
        "gamescope.framerate_limit": lambda v: isinstance(v, int)
        and not isinstance(v, bool)
        and 0 <= v <= MAX_REFRESH,
        "gamescope.expose_wayland": boolean,
        "gamescope.force_grab_cursor": boolean,
        "gamescope.rt": boolean,
        "gamescope.mangoapp": boolean,
        "gamescope.extra_args": lambda v: isinstance(v, str) and "\x00" not in v and "\n" not in v,
        "mangohud.enabled": boolean,
        "mangohud.preset": lambda v: v in MANGOHUD_PRESETS,
        "mangohud.custom_config": boolean,
    }


# ===================================================================== options
@dataclass(frozen=True)
class GamescopeOptions:
    enabled: bool = False
    output_width: int = 0
    output_height: int = 0
    game_width: int = 0
    game_height: int = 0
    refresh: int = 0
    mode: str = "fullscreen"
    vrr: bool = False
    hdr: bool = False
    filter: str = ""
    scaler: str = "auto"
    sharpness: int | None = None
    framerate_limit: int = 0
    expose_wayland: bool = False
    force_grab_cursor: bool = False
    rt: bool = False
    mangoapp: bool = False
    extra_args: str = ""

    @classmethod
    def from_config(cls, data: Mapping[str, Any] | None) -> GamescopeOptions:
        """Build from the launcher.json ``gamescope`` object; bad values -> defaults."""
        data = dict(data or {})
        checks = config_validators()
        kwargs: dict[str, Any] = {}
        for f in fields(cls):
            if f.name not in data:
                continue
            value = data[f.name]
            check = checks.get(f"gamescope.{f.name}")
            if check is None or check(value):
                kwargs[f.name] = value
        return cls(**kwargs)

    def to_config(self) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}


@dataclass(frozen=True)
class GamescopeCaps:
    """What the installed gamescope supports (from ``--help``)."""

    path: str = ""
    version: str = ""
    flags: frozenset[str] = frozenset()

    @property
    def available(self) -> bool:
        return bool(self.path)

    def has(self, flag: str) -> bool:
        return flag in self.flags

    @property
    def legacy_upscaling(self) -> bool:
        """Pre-3.12 builds: ``-U``/``-Y`` instead of ``-F``."""
        return not self.has("--filter") and (self.has("--fsr-upscaling") or self.has("-U"))

    @classmethod
    def assume_modern(cls, path: str = "gamescope", version: str = "") -> GamescopeCaps:
        """Caps of a current gamescope (used for previews when none is installed)."""
        return cls(path=path, version=version, flags=MODERN_FLAGS)


MODERN_FLAGS: frozenset[str] = frozenset(
    {
        "-W", "--output-width", "-H", "--output-height", "-w", "--nested-width",
        "-h", "--nested-height", "-r", "--nested-refresh", "-S", "--scaler",
        "-F", "--filter", "--sharpness", "--fsr-sharpness", "--expose-wayland",
        "--rt", "--hdr-enabled", "--framerate-limit", "--mangoapp",
        "--adaptive-sync", "-b", "--borderless", "-f", "--fullscreen",
        "--force-grab-cursor",
    }
)  # fmt: skip

_FLAG_RE = re.compile(r"(?<![\w-])(--[a-z][a-z0-9-]*|-[A-Za-z])\b")
_VERSION_RE = re.compile(r"gamescope(?:\s+version)?\s+v?(\d+\.\d+(?:\.\d+)?(?:[-+.\w]*)?)", re.I)


def parse_help(text: str) -> frozenset[str]:
    """Flags mentioned at the start of ``--help`` option lines."""
    flags: set[str] = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("-"):
            continue
        head = re.split(r"\s{2,}|\t", stripped, maxsplit=1)[0]
        for m in _FLAG_RE.finditer(head):
            flags.add(m.group(1))
    return frozenset(flags)


def parse_version(text: str) -> str:
    m = _VERSION_RE.search(text)
    return m.group(1) if m else ""


def probe(
    run: CommandRunner,
    *,
    which: Callable[[str], str | None] = shutil.which,
    binary: str = "gamescope",
) -> GamescopeCaps:
    """Find gamescope and read its capabilities. Never raises."""
    path = which(binary)
    if not path:
        return GamescopeCaps()
    help_res = run([path, "--help"], timeout=5.0)
    flags = parse_help(help_res.stdout + "\n" + help_res.stderr)
    ver_res = run([path, "--version"], timeout=5.0)
    version = parse_version(ver_res.stdout + "\n" + ver_res.stderr)
    if not version:
        version = parse_version(help_res.stdout + "\n" + help_res.stderr)
    return GamescopeCaps(path=path, version=version, flags=flags)


# ===================================================================== builder
@dataclass(frozen=True)
class GamescopeCommand:
    """The gamescope prefix (ends with ``--``) and what had to be left out."""

    argv: tuple[str, ...]
    dropped: tuple[str, ...] = ()  # option names the installed gamescope lacks
    issues: tuple[str, ...] = ()  # i18n keys (launch.gamescope.issue.*)

    def wrap(self, inner: Sequence[str]) -> tuple[str, ...]:
        return (*self.argv, *inner)


def validate(opts: GamescopeOptions) -> tuple[str, ...]:
    """Plain-English problems with the options (i18n keys)."""
    issues: list[str] = []
    if bool(opts.output_width) != bool(opts.output_height):
        issues.append("launch.gamescope.issue.output_pair")
    if bool(opts.game_width) != bool(opts.game_height):
        issues.append("launch.gamescope.issue.game_pair")
    if (
        opts.filter in ("fsr", "nis")
        and opts.game_width
        and opts.output_width
        and opts.game_width >= opts.output_width
    ):
        issues.append("launch.gamescope.issue.filter_needs_smaller_game")
    if opts.hdr and not opts.expose_wayland:
        # run-linux.sh takes the HDR10 path only with a Wayland display
        issues.append("launch.gamescope.issue.hdr_needs_wayland")
    if opts.sharpness is not None and opts.filter not in ("fsr", "nis"):
        issues.append("launch.gamescope.issue.sharpness_unused")
    try:
        extra = shlex.split(opts.extra_args)
    except ValueError:
        issues.append("launch.gamescope.issue.extra_args_syntax")
    else:
        if "--" in extra:
            issues.append("launch.gamescope.issue.extra_args_separator")
    return tuple(issues)


def build(opts: GamescopeOptions, caps: GamescopeCaps | None = None) -> GamescopeCommand:
    """gamescope argv prefix for ``opts`` (ends with ``--``)."""
    caps = caps or GamescopeCaps.assume_modern()
    binary = caps.path or "gamescope"
    argv: list[str] = [binary]
    dropped: list[str] = []

    def add(name: str, flag: str, *values: str, alt: str = "") -> None:
        if caps.has(flag) or (alt and caps.has(alt)):
            argv.extend((flag if caps.has(flag) else alt, *values))
        else:
            dropped.append(name)

    if opts.output_width and opts.output_height:
        add("output_width", "-W", str(opts.output_width))
        add("output_height", "-H", str(opts.output_height))
    if opts.game_width and opts.game_height:
        add("game_width", "-w", str(opts.game_width))
        add("game_height", "-h", str(opts.game_height))
    if opts.refresh:
        add("refresh", "-r", str(opts.refresh))
    if opts.mode == "fullscreen":
        add("mode", "-f", alt="--fullscreen")
    elif opts.mode == "borderless":
        add("mode", "-b", alt="--borderless")
    if opts.vrr:
        add("vrr", "--adaptive-sync")
    if opts.hdr:
        add("hdr", "--hdr-enabled")
    if opts.filter:
        if caps.has("-F") or caps.has("--filter"):
            add("filter", "-F", opts.filter, alt="--filter")
        elif opts.filter == "fsr" and (caps.has("-U") or caps.has("--fsr-upscaling")):
            add("filter", "-U", alt="--fsr-upscaling")
        elif opts.filter == "nis" and (caps.has("-Y") or caps.has("--nis-upscaling")):
            add("filter", "-Y", alt="--nis-upscaling")
        elif opts.filter == "nearest" and caps.has("-n"):
            add("filter", "-n")
        else:
            dropped.append("filter")
    if opts.scaler and opts.scaler != "auto":
        if caps.has("-S") or caps.has("--scaler"):
            add("scaler", "-S", opts.scaler, alt="--scaler")
        elif opts.scaler == "integer" and caps.has("-i"):
            add("scaler", "-i")
        else:
            dropped.append("scaler")
    if opts.sharpness is not None and opts.filter in ("fsr", "nis"):
        add("sharpness", "--sharpness", str(opts.sharpness), alt="--fsr-sharpness")
    if opts.framerate_limit:
        add("framerate_limit", "--framerate-limit", str(opts.framerate_limit))
    if opts.expose_wayland:
        add("expose_wayland", "--expose-wayland")
    if opts.force_grab_cursor:
        add("force_grab_cursor", "--force-grab-cursor")
    if opts.rt:
        add("rt", "--rt")
    if opts.mangoapp:
        add("mangoapp", "--mangoapp")
    issues = list(validate(opts))
    try:
        extra = [a for a in shlex.split(opts.extra_args) if a != "--"]
    except ValueError:
        extra = []
    argv.extend(extra)
    argv.append("--")
    if not caps.available:
        issues.insert(0, "launch.gamescope.issue.missing")
    return GamescopeCommand(tuple(argv), tuple(dropped), tuple(dict.fromkeys(issues)))


def wrap(
    inner: Sequence[str],
    opts: GamescopeOptions,
    caps: GamescopeCaps | None = None,
) -> tuple[str, ...]:
    """``inner`` wrapped in gamescope when enabled, else ``inner`` unchanged."""
    if not opts.enabled:
        return tuple(inner)
    return build(opts, caps).wrap(inner)


def preview(argv: Sequence[str], *, home: str | Path | None = None) -> str:
    """One-line shell rendering for the live command preview (``~`` for home)."""
    text = shlex.join([str(a) for a in argv])
    if home:
        h = str(home).rstrip("/")
        if h:
            text = re.sub(rf"(?<![\w/]){re.escape(h)}(?=/|\s|'|$)", "~", text)
    return text


# ===================================================================== MangoHud
_MANGOHUD_COMMON = (
    "legacy_layout=false",
    "position=top-right",
    "font_size=20",
    "background_alpha=0.45",
    "toggle_hud=Shift_R+F12",
)

_MANGOHUD_BODY: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "minimal": ("fps", "fps_metrics=avg,0.01", "frametime=0", "gpu_stats=0", "cpu_stats=0"),
        "full": (
            "fps",
            "fps_metrics=avg,0.01,0.001",
            "frametime",
            "frame_timing",
            "histogram",
            "gpu_stats",
            "gpu_temp",
            "gpu_core_clock",
            "gpu_mem_clock",
            "gpu_power",
            "vram",
            "cpu_stats",
            "cpu_temp",
            "core_load",
            "ram",
            "engine_version",
            "vulkan_driver",
            "present_mode",
            "resolution",
            "wine",
        ),
        # PortWatch evidence: a visible FPS overlay in the 4K screenshot plus
        # a per-frame CSV log (>= 60 s, >= 300 frames). Shift_L+F2 starts and
        # stops logging; the bench runner autostarts it.
        "portwatch": (
            "fps",
            "fps_metrics=avg,0.01,0.001",
            "frametime",
            "frame_timing",
            "gpu_stats",
            "gpu_core_clock",
            "vram",
            "cpu_stats",
            "ram",
            "resolution",
            "present_mode",
            "engine_version",
            "toggle_logging=Shift_L+F2",
            "log_interval=0",
            "log_duration=0",
            "log_versioning",
        ),
    }
)


def mangohud_config_text(preset: str, *, log_dir: str | Path | None = None) -> str:
    """Contents of the launcher's MangoHud config for ``preset``."""
    if preset not in _MANGOHUD_BODY:
        raise ValueError(f"unknown MangoHud preset: {preset!r}")
    lines = [
        f"# RadeonVI Launcher MangoHud preset: {preset}",
        "# Generated from the preset; edit freely (the launcher then stops rewriting it).",
        *_MANGOHUD_COMMON,
        *_MANGOHUD_BODY[preset],
    ]
    if preset == "portwatch" and log_dir is not None:
        lines.append(f"output_folder={log_dir}")
    return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class HudPlan:
    """How the overlay is turned on for one launch."""

    run_linux_hud: bool = False  # pass --hud to run-linux.sh
    gamescope_mangoapp: bool = False  # --mangoapp on the gamescope argv
    env: Mapping[str, str] = field(default_factory=dict)  # e.g. MANGOHUD_CONFIGFILE


def hud_plan(
    gamescope: GamescopeOptions,
    mangohud: Mapping[str, Any],
    *,
    config_path: str | Path | None = None,
    caps: GamescopeCaps | None = None,
) -> HudPlan:
    """Decide between the MangoHud layer and gamescope's mangoapp.

    With gamescope enabled and ``--mangoapp`` available, mangoapp is used and
    run-linux.sh gets no ``--hud`` (one overlay, not two). ``config_path`` is
    the user copy (``Paths.mangohud_conf``) when it exists.
    """
    want = bool(mangohud.get("enabled")) or (gamescope.enabled and gamescope.mangoapp)
    if not want:
        return HudPlan()
    env: dict[str, str] = {}
    if config_path is not None:
        env["MANGOHUD_CONFIGFILE"] = str(config_path)
    caps = caps or GamescopeCaps.assume_modern()
    if gamescope.enabled and caps.has("--mangoapp") and (gamescope.mangoapp or mangohud.get("enabled")):
        return HudPlan(run_linux_hud=False, gamescope_mangoapp=True, env=env)
    return HudPlan(run_linux_hud=True, gamescope_mangoapp=False, env=env)


def with_hud(opts: GamescopeOptions, plan: HudPlan) -> GamescopeOptions:
    """``opts`` with ``mangoapp`` set as the plan decided."""
    return replace(opts, mangoapp=plan.gamescope_mangoapp)


__all__ = [
    "DEFAULTS",
    "FILTERS",
    "MANGOHUD_DEFAULTS",
    "MANGOHUD_PRESETS",
    "MODES",
    "MODERN_FLAGS",
    "SCALERS",
    "GamescopeCaps",
    "GamescopeCommand",
    "GamescopeOptions",
    "HudPlan",
    "build",
    "config_validators",
    "hud_plan",
    "mangohud_config_text",
    "parse_help",
    "parse_version",
    "preview",
    "probe",
    "validate",
    "with_hud",
    "write_mangohud_conf",
]


def write_mangohud_conf(
    paths: Any,
    preset: str,
    *,
    custom_config: bool = False,
    log_dir: str | Path | None = None,
) -> bool:
    """Write the preset to ``paths.mangohud_conf`` unless the user owns it.

    Returns True if the file was written. ``paths`` is a :class:`Paths`.
    """
    from radeonvi_launcher.core.linuxenv import atomic_write_text

    if custom_config:
        return False
    target = Path(paths.mangohud_conf)
    paths.assert_writable(target)
    text = mangohud_config_text(preset, log_dir=log_dir)
    try:
        if target.read_text(encoding="utf-8") == text:
            return False
    except (FileNotFoundError, UnicodeDecodeError):
        pass
    atomic_write_text(target, text, mode=0o644)
    return True
