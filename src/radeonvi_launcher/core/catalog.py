# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Plain-English catalog of every setting the launcher shows (spec 4.3).

Three stores:

* ``ini``: the engine's per-title ``settings.ini`` keys. Source of truth:
  ``crates/larp-game/src/settings.rs`` (keys, sections, choice texts, the
  environment variable that wins over the file, when a change takes effect).
  ``tests/unit/fixtures/ini/settings.rs.txt`` is a reference copy; a unit
  test keeps this table in step with it.
* ``env``: switches ``scripts/run-linux.sh`` or the engine read from the
  environment (written into the managed block of ``linux.env``). Defaults
  are what run-linux.sh exports when the key is unset.
* ``app``: launcher.json keys of the Launcher tab.

Item ids are ``"<store>.<key>"`` (``ini.upscaler``, ``env.LARP_MIP_BIAS``,
``app.ui.reduce_motion``). Other modules (recommendations, labs) refer to
settings by these ids. Text lives in ``i18n/<lang>/settings.json`` under
``<id>.title`` / ``<id>.desc``; choice labels under ``choice.*`` keys.

Routing. ``settings.ini`` sits inside the protected game data folder and is
read-only while :func:`core.settings_ini.writes_enabled` is False. An ini
option that has an engine variable is then applied through linux.env (the
variable wins over the file, as the engine documents); one without stays
read-only ("change it in the in-game F10 menu"). See :class:`SettingsDraft`.

No Qt imports.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any

from radeonvi_launcher.core import linuxenv, settings_ini
from radeonvi_launcher.core.launch import WIDE_SIZES
from radeonvi_launcher.core.types import HardwareInfo

AMD, NVIDIA, INTEL = "amd", "nvidia", "intel"
_VENDOR_IDS: Mapping[int, str] = MappingProxyType({0x1002: AMD, 0x10DE: NVIDIA, 0x8086: INTEL})


class Store(str, Enum):
    INI = "ini"
    ENV = "env"
    APP = "app"


class Tab(str, Enum):
    GRAPHICS = "graphics"
    DISPLAY = "display"
    PERFORMANCE = "performance"
    ADVANCED = "advanced"
    LAUNCHER = "launcher"


class Control(str, Enum):
    CHOICE = "choice"  # combo / segmented
    TOGGLE = "toggle"
    SLIDER = "slider"  # numeric with min/max/step
    NUMBER = "number"  # spin box with an "Auto" state (None)
    TEXT = "text"


class When(str, Enum):
    NOW = "now"  # applies while the game runs
    RESET = "reset"  # applies while running, renderer rebuilds its resources
    START = "start"  # next game start


class Chip(str, Enum):
    RECOMMENDED = "recommended"  # info
    REWARM = "rewarm"  # warn: next start re-warms the pipeline cache
    RESTART = "restart"  # muted: takes effect at the next game start
    EXPERIMENTAL = "experimental"  # warn


#: Chip -> (i18n key, theme status token)
CHIP_STYLE: Mapping[Chip, tuple[str, str]] = MappingProxyType(
    {
        Chip.RECOMMENDED: ("settings.chip.recommended", "info"),
        Chip.REWARM: ("settings.chip.rewarm", "warn"),
        Chip.RESTART: ("settings.chip.restart", "muted"),
        Chip.EXPERIMENTAL: ("settings.chip.experimental", "warn"),
    }
)

TAB_ORDER: tuple[Tab, ...] = (Tab.GRAPHICS, Tab.DISPLAY, Tab.PERFORMANCE, Tab.ADVANCED, Tab.LAUNCHER)


# ===================================================================== engine
#: Engine ``pipeline/manifest.rs`` RUNTIME_ONLY: LARP_*/VKD3D_* variables that
#: do NOT change the warm pipeline manifest identity. Every other exported
#: LARP_*/VKD3D_* variable does, so changing it makes the next start re-warm.
RUNTIME_ONLY_VARS: frozenset[str] = frozenset(
    """
    LARP_UPLOAD_ARENA_SHARED LARP_UPLOAD_ARENA_AHEAD LARP_HEAP_GROW_ONE LARP_UPLOAD_HEAP_RETAIN
    LARP_ASYNC_RESIDENT LARP_MIPS_READ_POOL LARP_TEXTURE_ALLOC_INFO_CACHE LARP_TEXHEAP_FAST_SEARCH
    LARP_THIN_PRIORITY LARP_THIN_CORES LARP_BG_ECORES LARP_PIPELINE_BANNER LARP_IN_WORLD_PIPELINE_WORKERS
    LARP_HITCH_MS LARP_RR_PREWARM_SR LARP_PRELOAD LARP_KEEP_GRAPHICS_PIPELINES LARP_KEEP_DRAWN_PIPELINES
    LARP_KEEP_WORLD_LOAD LARP_KEPT_MIPS_MB LARP_STREAM_THIN LARP_QUAD_PREWARM LARP_QUAD_VARIANT_WAIT
    LARP_PIPELINE_WAIT_MS LARP_PIPELINE_HOLD_PRIORITY LARP_PIPELINE_BLOBS_MEMORY_MB LARP_WORKER_STACK_MB
    LARP_LOG LARP_CARD_TIMES LARP_TRACY_FINE LARP_TRACY_WAIT LARP_WARM_MANIFEST LARP_STALL_S LARP_STACKS
    LARP_STACKS_AT_KILL LARP_TITLE_WATCHDOG LARP_SUBMIT_AHEAD LARP_HIDE_PIPELINE_BANNER LARP_GAME_LANGUAGE
    LARP_WEATHER_FIX LARP_VSYNC LARP_NO_TEARING LARP_PERF_OVERLAY LARP_OVERLAY_THEME LARP_DLSS_PRESET
    LARP_XESS_FG LARP_MOUSE_RAW_THREAD LARP_INPUT_SCRIPT LARP_PROMPTS LARP_MNK_BINDINGS LARP_DS_TRIGGERS
    LARP_DS_TRIGGER_STRENGTH LARP_DS_TRIGGER_RUMBLE LARP_DS_HAPTICS LARP_DS_LIGHTBAR LARP_DS_TOUCHPAD
    LARP_DS_SDL LARP_OWNED LARP_DSTORAGE_CACHE_GB LARP_SUBRENDER_WORKERS LARP_ASYNC_COMPUTE LARP_HEAP_DIRECT
    LARP_OBJECT_DIRECT LARP_ANISO_MIN LARP_BARRIER_MERGE LARP_SHED_DXIL LARP_COMPACT_TEXTURES LARP_GPU_DETILE
    LARP_DLSS_KEEP_SR LARP_MMCSS_RELAY LARP_ALIAS_TILED LARP_LATEWARP_PATH
    """.split()
)
RUNTIME_ONLY_PREFIXES: tuple[str, ...] = ("LARP_PRELOAD_", "LARP_LOG_", "LARP_FRAME_WARP")


def affects_warm_identity(var: str) -> bool:
    """Engine ``affects_blobs``: does an exported ``var`` change the warm manifest?"""
    if not linuxenv.should_export(var):
        return False  # script-only: never reaches the game
    key = var.upper()
    return (
        (key.startswith("LARP_") or key.startswith("VKD3D_"))
        and key not in RUNTIME_ONLY_VARS
        and not any(key.startswith(p) for p in RUNTIME_ONLY_PREFIXES)
    )


# ===================================================================== model
@dataclass(frozen=True)
class Choice:
    """One offered value. ``value`` is what the store holds (choice text for
    ini, the variable's text for env, a JSON value for app)."""

    value: Any
    label_key: str = ""  # i18n key; "" shows ``value`` literally
    vendors: tuple[str, ...] = ()  # only shown on these GPU vendors

    def label(self, tr: Callable[[str], str] | None = None) -> str:
        if self.label_key and tr is not None:
            return tr(self.label_key)
        return str(self.value)


@dataclass(frozen=True)
class Cond:
    """A visibility/enable rule.

    * ``kind="value"``: the effective value of item ``ref`` is (or, with
      ``negate``, is not) one of ``values``;
    * ``kind="hw"``: hardware fact ``ref`` (``rebar``, ``wayland``) holds;
      unknown facts count as holding.
    """

    kind: str
    ref: str
    values: tuple[Any, ...] = ()
    negate: bool = False
    reason_key: str = ""


@dataclass(frozen=True)
class Item:
    id: str
    store: Store
    key: str  # ini key, env var, or dotted launcher.json key
    tab: Tab
    group: str
    control: Control
    choices: tuple[Choice, ...] = ()
    #: Effective value when the store holds nothing (ini "default", env unset).
    #: None = the title's own value (unknown to the launcher).
    default: Any = None
    default_by_vendor: Mapping[str, Any] = field(default_factory=dict)
    default_label_key: str = ""
    env: str | None = None  # ini: engine variable that wins over the file
    section: str | None = None  # ini section
    when: When = When.NOW
    experimental: bool = False
    #: ini route: the change is part of the pipeline identity (screen effects)
    rewarm_ini: bool = False
    vendors: tuple[str, ...] = ()  # only shown on these GPU vendors
    hidden: bool = False  # in the catalog for validation/search, never listed
    visible_if: tuple[Cond, ...] = ()
    enabled_if: tuple[Cond, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None
    unit: str = ""
    order: int = 0
    keywords: tuple[str, ...] = ()
    #: ini choice text -> env text, when they differ (e.g. upscaler_mode)
    env_values: Mapping[str, str] = field(default_factory=dict)
    on_value: Any = None  # toggles
    off_value: Any = None
    advanced_note_key: str = ""

    @property
    def title_key(self) -> str:
        return f"settings.{self.id}.title"

    @property
    def desc_key(self) -> str:
        if self.store is Store.INI and self.section == settings_ini.SECTION_UNTESTED:
            return "settings.group.untested.item_desc"
        return f"settings.{self.id}.desc"

    @property
    def tag(self) -> str:
        """Mono key tag shown with "Show technical names"."""
        if self.store is Store.INI:
            return f"{self.key}" + (f" · {self.env}" if self.env else "")
        return self.key

    def choice_values(self, vendor: str | None = None) -> tuple[Any, ...]:
        return tuple(c.value for c in self.visible_choices(vendor))

    def visible_choices(self, vendor: str | None = None) -> tuple[Choice, ...]:
        if vendor is None:
            return self.choices
        return tuple(c for c in self.choices if not c.vendors or vendor in c.vendors)

    def default_for(self, vendor: str | None) -> Any:
        if vendor is not None and vendor in self.default_by_vendor:
            return self.default_by_vendor[vendor]
        return self.default


def _c(value: Any, label_key: str = "", vendors: tuple[str, ...] = ()) -> Choice:
    return Choice(value, label_key, vendors)


def _lit(*values: str) -> tuple[Choice, ...]:
    return tuple(Choice(v) for v in values)


_SWITCH = (_c("off", "settings.choice.off"), _c("on", "settings.choice.on"))
_QUALITY = (
    _c("low", "settings.choice.low"),
    _c("medium", "settings.choice.medium"),
    _c("high", "settings.choice.high"),
    _c("ultra", "settings.choice.ultra"),
)
_DRAW = _lit("20%", "30%", "40%", "50%", "60%", "70%", "80%", "90%", "100%", "125%", "150%")
_DENSITY = _lit("0%", "10%", "25%", "40%", "50%", "65%", "75%", "85%", "100%", "125%", "150%")
_RESOLUTIONS = (
    "3840x2400",
    "3840x2160",
    "2560x1600",
    "2560x1440",
    "1920x1200",
    "1920x1080",
    "1680x1050",
    "1664x936",
    "1280x800",
    "1280x720",
    *WIDE_SIZES,
)

_UPSCALER_ON = Cond("value", "ini.upscaler", ("off",), negate=True)
_FSR_ON = Cond("value", "ini.upscaler", ("fsr",))
_FG_ON = Cond("value", "ini.frame_generation", ("off",), negate=True)
_HDR_ON = Cond("value", "env.LARP_HDR", ("0",), negate=True)
_MB_ON = Cond("value", "ini.motion_blur", ("off",), negate=True)
_REBAR = Cond("hw", "rebar", reason_key="settings.reason.needs_rebar")
_WAYLAND = Cond("hw", "wayland", reason_key="settings.reason.needs_wayland")

P, U = settings_ini.SECTION_PICTURE, settings_ini.SECTION_UNTESTED


def _ini(
    key: str,
    tab: Tab,
    group: str,
    choices: tuple[Choice, ...],
    *,
    env: str | None = None,
    when: When = When.NOW,
    section: str = P,
    control: Control = Control.CHOICE,
    **kw: Any,
) -> Item:
    return Item(
        id=f"ini.{key}",
        store=Store.INI,
        key=key,
        tab=tab,
        group=group,
        control=control,
        choices=choices,
        env=env,
        section=section,
        when=when,
        **kw,
    )


def _env(key: str, tab: Tab, group: str, control: Control, **kw: Any) -> Item:
    return Item(id=f"env.{key}", store=Store.ENV, key=key, tab=tab, group=group, control=control, **kw)


def _app(key: str, group: str, control: Control, **kw: Any) -> Item:
    return Item(id=f"app.{key}", store=Store.APP, key=key, tab=Tab.LAUNCHER, group=group, control=control, **kw)


def _toggle_env(key: str, tab: Tab, group: str, default: str, **kw: Any) -> Item:
    return _env(
        key,
        tab,
        group,
        Control.TOGGLE,
        choices=(_c("0", "settings.choice.off"), _c("1", "settings.choice.on")),
        default=default,
        on_value="1",
        off_value="0",
        **kw,
    )


# ------------------------------------------------------------- picture (ini)
_PICTURE: tuple[Item, ...] = (
    # resolution and hdr are given at launch by run-linux.sh (LARP_RESOLUTION
    # from --4k/--1440p, LARP_HDR always exported); the env items below own them.
    _ini("resolution", Tab.DISPLAY, "output", _lit(*_RESOLUTIONS), env="LARP_RESOLUTION",
         when=When.START, hidden=True),
    _ini("display_mode", Tab.DISPLAY, "output",
         (_c("borderless", "settings.choice.borderless"), _c("windowed", "settings.choice.windowed")),
         env="LARP_DISPLAY_MODE", default="borderless", order=30),
    _ini("hdr", Tab.DISPLAY, "hdr", _SWITCH, env="LARP_HDR", when=When.START, hidden=True),
    _ini("frame_rate", Tab.GRAPHICS, "frame", _lit("20", "30", "40", "60"), env="LARP_FRAME_RATE",
         default_label_key="settings.default.title", order=10, keywords=("fps", "cap", "limit")),
    _ini("upscaler", Tab.GRAPHICS, "upscaling",
         (_c("off", "settings.choice.upscaler.off"), _c("dlss", "settings.choice.upscaler.dlss", (NVIDIA,)),
          _c("fsr", "settings.choice.upscaler.fsr"), _c("xess", "settings.choice.upscaler.xess")),
         env="LARP_UPSCALER", when=When.RESET, default="fsr", default_by_vendor={NVIDIA: "dlss"},
         order=20, keywords=("fsr", "xess", "dlss", "taau")),
    _ini("upscaler_mode", Tab.GRAPHICS, "upscaling",
         (_c("native", "settings.choice.mode.native"), _c("ultra quality", "settings.choice.mode.ultra_quality"),
          _c("quality", "settings.choice.mode.quality"), _c("balanced", "settings.choice.mode.balanced"),
          _c("performance", "settings.choice.mode.performance"),
          _c("ultra performance", "settings.choice.mode.ultra_performance")),
         env="LARP_UPSCALER_SCALE", when=When.RESET, default="performance", visible_if=(_UPSCALER_ON,),
         env_values={"native": "1", "ultra quality": "0.77", "quality": "0.6667", "balanced": "0.58",
                     "performance": "0.5", "ultra performance": "0.3334"},
         order=21),
    _ini("upscaler_sharpening", Tab.GRAPHICS, "upscaling",
         (_c("off", "settings.choice.off"), *_lit("0.1", "0.2", "0.3", "0.4", "0.5", "0.6", "0.7", "0.8", "0.9", "1")),
         env="LARP_SHARPENING", default="0.2", visible_if=(_UPSCALER_ON,), order=22),
    _ini("upscaler_sharpener", Tab.GRAPHICS, "upscaling",
         (_c("rcas", "settings.choice.sharpener.rcas"), _c("cas", "settings.choice.sharpener.cas")),
         env="LARP_SHARPENER", default="rcas", vendors=(NVIDIA,), order=23),
    _env("LARP_FSR4", Tab.GRAPHICS, "upscaling", Control.CHOICE,
         choices=(
             _c("auto", "settings.choice.fsr4.auto"),
             _c("off", "settings.choice.fsr4.off"),
             _c("int8", "settings.choice.fsr4.int8"),
             _c("int8_lite", "settings.choice.fsr4.int8_lite"),
             _c("int8_rdna2", "settings.choice.fsr4.int8_rdna2"),
             _c("fp8", "settings.choice.fsr4.fp8"),
         ),
         default="auto", when=When.START, visible_if=(_FSR_ON,), order=24,
         keywords=("fsr4", "upscaler", "fp8", "int8")),
    _ini("ray_reconstruction", Tab.GRAPHICS, "upscaling", _SWITCH, env="LARP_RR", default="off",
         vendors=(NVIDIA,), order=24),
    _ini("frame_generation", Tab.GRAPHICS, "framegen",
         (_c("off", "settings.choice.off"), _c("2x"), _c("3x", vendors=(NVIDIA, INTEL)),
          _c("4x", vendors=(NVIDIA, INTEL))),
         env="LARP_FRAME_GENERATION", default="off", order=40, keywords=("fg", "framegen")),
    _ini("frame_generator", Tab.GRAPHICS, "framegen",
         (_c("dlss", "settings.choice.upscaler.dlss", (NVIDIA,)), _c("fsr", "settings.choice.upscaler.fsr"),
          _c("xess", "settings.choice.upscaler.xess")),
         env="LARP_FRAME_GENERATOR", default="fsr", default_by_vendor={NVIDIA: "dlss"},
         visible_if=(_FG_ON,), order=41),
    _ini("reflex", Tab.GRAPHICS, "frame",
         (_c("off", "settings.choice.off"), _c("on", "settings.choice.on"), _c("boost", "settings.choice.boost")),
         env="LARP_REFLEX", default="on", vendors=(NVIDIA,), order=15),
    _ini("frame_warp", Tab.GRAPHICS, "frame", _SWITCH, default="off", hidden=True),
    _ini("texture_detail", Tab.GRAPHICS, "detail",
         (_c("full", "settings.choice.texture.full"), _c("1 level down", "settings.choice.texture.down1"),
          _c("2 levels down", "settings.choice.texture.down2")),
         env="LARP_TEXTURE_DETAIL", default="full",
         env_values={"full": "0", "1 level down": "1", "2 levels down": "2"}, order=50,
         keywords=("vram", "memory")),
    _ini("depth_of_field", Tab.GRAPHICS, "effects", _SWITCH, env="LARP_DEPTH_OF_FIELD", when=When.START,
         default="on", experimental=True, rewarm_ini=True, order=70, keywords=("dof", "blur")),
    _ini("first_person", Tab.GRAPHICS, "camera", _SWITCH, env="LARP_FIRST_PERSON", default="off", order=90,
         keywords=("fpv", "camera", "f7")),
    _ini("vignette", Tab.GRAPHICS, "effects", _SWITCH, env="LARP_VIGNETTE", when=When.START, default="on",
         experimental=True, rewarm_ini=True, order=71),
    _ini("aim_vignette", Tab.GRAPHICS, "effects", _SWITCH, env="LARP_AIM_VIGNETTE", when=When.START,
         default="on", experimental=True, order=72),
    _ini("dark_edges", Tab.GRAPHICS, "effects", _SWITCH, env="LARP_DARK_EDGES", when=When.START, default="on",
         experimental=True, rewarm_ini=True, order=73),
    _ini("heat_haze", Tab.GRAPHICS, "effects", _SWITCH, env="LARP_HEAT_HAZE", when=When.START, default="on",
         experimental=True, rewarm_ini=True, order=74, keywords=("shimmer",)),
    _ini("draw_scale", Tab.GRAPHICS, "detail", _DRAW, env="LARP_DRAW_SCALE", default="100%", order=51,
         keywords=("lod", "distance")),
    _ini("crowd_density", Tab.GRAPHICS, "detail", _DENSITY, env="LARP_CROWD_DENSITY", default="100%", order=52,
         keywords=("pedestrians", "npc")),
    _ini("traffic_density", Tab.GRAPHICS, "detail", _DENSITY, env="LARP_TRAFFIC_DENSITY", default="100%",
         order=53, keywords=("cars", "vehicles")),
    _ini("scaling_mode", Tab.GRAPHICS, "title", _lit("1/1", "1/2", "2/3", "3/4", "4/5", "5/6", "7/8", "9/10",
                                                       "11/12", "14/15", "29/30"),
         when=When.RESET, default_label_key="settings.default.title", order=80),
    _ini("taa", Tab.GRAPHICS, "title",
         (_c("0", "settings.choice.taa.0"), _c("1", "settings.choice.taa.1"), _c("2", "settings.choice.taa.2")),
         when=When.RESET, default_label_key="settings.default.title", order=81, keywords=("anti-aliasing", "aa")),
    _ini("motion_blur", Tab.GRAPHICS, "title", _SWITCH, env="LARP_MOTION_BLUR", when=When.RESET,
         default_label_key="settings.default.title", order=82),
    _ini("motion_blur_limit", Tab.GRAPHICS, "title", _lit("4", "8", "12", "16", "24", "32"),
         default_label_key="settings.default.title", visible_if=(_MB_ON,), order=83),
    _ini("motion_blur_scale", Tab.GRAPHICS, "title", _lit("0.25", "0.5", "0.75", "1", "1.5", "2"),
         default_label_key="settings.default.title", visible_if=(_MB_ON,), order=84),
    _ini("gamma", Tab.DISPLAY, "picture", _lit(*(str(n) for n in range(31))),
         default_label_key="settings.default.title", order=60),
    _ini("sync_interval", Tab.DISPLAY, "picture", _lit("1", "2", "3", "4"), when=When.RESET,
         default_label_key="settings.default.title", order=61),
)

# ------------------------------------------------------------- untested (ini)
_Q = "quality"
_UNTESTED_SPEC: tuple[tuple[str, Any, str], ...] = (
    ("desired_fps", ("30", "40", "60"), "now"),
    ("directional_shadow_quality", _Q, "reset"),
    ("global_illumination_quality", _Q, "reset"),
    ("graphics_quality_preset", ("0", "1", "2", "3"), "now"),
    ("lighting_quality", _Q, "now"),
    ("local_shadow_quality", _Q, "reset"),
    ("mirror_quality", _Q, "reset"),
    ("particle_quality", _Q, "now"),
    ("reflection_quality", _Q, "start"),
    ("subsurface_scatter_quality", _Q, "reset"),
    ("tessellation", _Q, "now"),
    ("texture_quality", _Q, "now"),
    ("volumetrics_quality", _Q, "now"),
    ("water_quality", _Q, "now"),
    ("async_compute_enabled", "switch", "now"),
    ("alpha_transmission", _Q, "now"),
    ("bvh_quality", _Q, "now"),
    ("damage_models_enabled", "switch", "now"),
    ("decal_quality", _Q, "now"),
    ("decoration_resolution_shift", ("0", "1", "2", "3"), "reset"),
    ("deepsurface_quality", _Q, "reset"),
    ("directional_screen_space_shadow_quality", ("0", "1", "2", "3"), "now"),
    ("fur_display_quality", _Q, "now"),
    ("grass_lod", ("0.25", "0.5", "0.75", "1", "1.5", "2", "4"), "now"),
    ("hair_gpu_memory_budget", _Q, "now"),
    ("hair_simulation_quality", _Q, "now"),
    ("lod_scale", ("0.25", "0.5", "0.75", "1", "1.5", "2", "4"), "now"),
    ("tex_lod_scale_global", ("0.25", "0.5", "0.75", "1", "1.5", "2", "4"), "now"),
    ("tex_lod_scale_mat_high", ("0.0625", "0.125", "0.1875", "0.25", "0.375", "0.5", "1"), "now"),
    ("tex_lod_scale_mat_med", ("0.125", "0.25", "0.375", "0.5", "0.75", "1", "2"), "now"),
    ("tex_lod_scale_mat_low", ("0.25", "0.5", "0.75", "1", "1.5", "2", "4"), "now"),
    ("tex_lod_scale_buildings", ("0.25", "0.5", "0.75", "1", "1.5", "2", "4"), "now"),
    ("tex_lod_scale_objects", ("0.25", "0.5", "0.75", "1", "1.5", "2", "4"), "now"),
    ("tex_lod_scale_hd", ("0.25", "0.5", "0.75", "1", "1.5", "2", "4"), "now"),
    ("tex_lod_scale_orphan_hd", ("0.25", "0.5", "0.75", "1", "1.5", "2", "4"), "now"),
    ("tex_lod_scale_lod", ("0.5", "1", "1.5", "2", "3", "4", "8"), "now"),
    ("tex_lod_scale_slod1", ("1", "2", "3", "4", "6", "8", "16"), "now"),
    ("tex_lod_scale_slod2", ("2", "4", "6", "8", "12", "16", "32"), "now"),
    ("tex_lod_scale_slod3", ("4", "8", "12", "16", "24", "32", "64"), "now"),
    ("tex_lod_scale_slod4", ("8", "16", "24", "32", "48", "64", "128"), "now"),
    ("small_cull_threshold", ("0", "0.5", "1", "2", "4"), "now"),
    ("max_tex_upgrades_per_frame", ("1", "2", "5", "10", "20", "40"), "now"),
    ("texture_streaming_quality", _Q, "now"),
    ("lens_flares_screen_res_div_exponent", ("0", "1", "2", "3", "4"), "now"),
    ("ped_max_texture_quality", _Q, "now"),
    ("ped_prop_max_texture_quality", _Q, "now"),
    ("pom_quality", _Q, "now"),
    ("rt_directional_shadows", _Q, "now"),
    ("rt_local_shadows", _Q, "now"),
    ("rt_lod_light_shadows", "switch", "now"),
    ("rt_dynamic_shadows", "switch", "now"),
    ("shadow_alpha_shadow_quality", _Q, "now"),
    ("shadow_alpha_tinted_shadows", "switch", "now"),
    ("shadow_grass_shadows", _Q, "now"),
    ("shadow_long_shadows", "switch", "now"),
    ("shadow_particle_shadows", "switch", "now"),
    ("shadow_soft_shadows", _Q, "reset"),
    ("sharpen_intensity", ("0", "0.25", "0.5", "0.75", "1", "1.25", "1.5", "2"), "now"),
    ("ssro_sample_count", ("1", "2", "4", "8"), "now"),
    ("transfer_queues_enabled", "switch", "now"),
    ("tree_quality", _Q, "now"),
    ("tree_tessellation_enabled", "switch", "now"),
    ("imposter_quality", _Q, "now"),
    ("vehicle_lod_bias", ("-1", "-0.5", "0", "0.5", "1"), "now"),
    ("vehicle_max_texture_quality", _Q, "now"),
    ("vehicle_hd_count", ("0", "1", "2", "3", "4", "6", "8"), "now"),
    ("volumetrics_lighting_quality", _Q, "reset"),
    ("volumetrics_raymarch_resolution_unclamped", "switch", "reset"),
    ("water_lighting_quality", _Q, "reset"),
    ("water_reflection_res_x", ("256", "512", "1024", "2048"), "now"),
    ("water_reflection_res_y", ("128", "256", "512", "1024"), "now"),
    ("water_reflection_ssr", "switch", "now"),
    ("water_simulation_quality", _Q, "reset"),
    ("water_surface_wave_sim_quality", _Q, "now"),
    ("water_tessellation_quality", _Q, "now"),
    ("weapon_max_texture_quality", _Q, "now"),
    ("world_height_shadow_quality", ("0", "1", "2", "3"), "now"),
    ("map_msaa", "switch", "now"),
    ("vrs_enabled", "switch", "now"),
    ("timecycle_quality", _Q, "now"),
    ("manual_mip_bias", ("-2", "-1", "-0.5", "0", "0.5", "1"), "now"),
)


def _untested_items() -> tuple[Item, ...]:
    out = []
    for n, (key, choices, when) in enumerate(_UNTESTED_SPEC):
        if choices == _Q:
            ch = _QUALITY
        elif choices == "switch":
            ch = _SWITCH
        else:
            ch = _lit(*choices)
        out.append(
            _ini(key, Tab.ADVANCED, "untested", ch, section=U, when=When(when),
                 default_label_key="settings.default.title", order=1000 + n)
        )
    return tuple(out)


# ------------------------------------------------------------------- env
_ENV_ITEMS: tuple[Item, ...] = (
    # Graphics
    _env("LARP_RT", Tab.GRAPHICS, "raytracing", Control.CHOICE,
         choices=(_c("hardware", "settings.choice.rt.hardware"), _c("off", "settings.choice.off")),
         default="hardware", when=When.START, order=60, keywords=("rt", "ray tracing", "dxr", "portwatch")),
    # Display & HDR
    _env("LARP_RESOLUTION", Tab.DISPLAY, "output", Control.CHOICE, choices=_lit(*_RESOLUTIONS),
         default=None, default_label_key="settings.default.preset", when=When.START, order=10,
         keywords=("4k", "1440p", "size", "ultrawide", "21:9", "32:9")),
    _env("WAYLANDDRV_PRIMARY_MONITOR", Tab.DISPLAY, "output", Control.TEXT, default=None,
         default_label_key="settings.default.auto", when=When.START, order=20, visible_if=(_HDR_ON,),
         keywords=("monitor", "display", "screen")),
    _env("LARP_HDR", Tab.DISPLAY, "hdr", Control.CHOICE,
         choices=(_c("1", "settings.choice.on"), _c("0", "settings.choice.off")),
         default=None, default_label_key="settings.default.auto", when=When.START, order=40,
         enabled_if=(_WAYLAND,), keywords=("hdr10", "wayland")),
    _env("LARP_HDR_PAPER_WHITE", Tab.DISPLAY, "hdr", Control.SLIDER, default="150", minimum=80, maximum=500,
         step=10, unit="nits", when=When.START, order=41, visible_if=(_HDR_ON,), enabled_if=(_WAYLAND,),
         keywords=("brightness", "nits")),
    _toggle_env("LARP_VSYNC", Tab.DISPLAY, "picture", "0", when=When.START, order=62, keywords=("tearing",)),
    # Performance
    _env("LARP_PERF_OVERLAY", Tab.PERFORMANCE, "overlay", Control.CHOICE,
         choices=(_c("0", "settings.choice.off"), _c("simple", "settings.choice.overlay.simple"),
                  _c("full", "settings.choice.overlay.full")),
         default="0", when=When.START, order=10, keywords=("fps", "f9", "hud")),
    _toggle_env("LARP_ASYNC_COMPUTE", Tab.PERFORMANCE, "gpu", "1", when=When.START, order=20),
    _env("LARP_MIP_BIAS", Tab.PERFORMANCE, "gpu", Control.CHOICE,
         choices=(_c("off", "settings.choice.off"), _c("auto-soft", "settings.choice.mip.auto_soft"),
                  _c("auto", "settings.choice.mip.auto")),
         default="auto-soft", when=When.START, order=21, keywords=("texture", "sharpness", "lod")),
    _env("LARP_ANISO_MIN", Tab.PERFORMANCE, "gpu", Control.CHOICE,
         choices=(_c("off", "settings.choice.off"), *(_c(n, f"settings.choice.aniso.{n}") for n in ("2", "4", "8", "16"))),
         default="off", when=When.START, order=26, keywords=("texture", "anisotropic", "filtering", "af")),
    _toggle_env("LARP_HEAP_DIRECT", Tab.PERFORMANCE, "gpu", "1", when=When.START, experimental=True,
                enabled_if=(_REBAR,), order=22, keywords=("rebar", "sam", "gpu upload")),
    _toggle_env("LARP_OBJECT_DIRECT", Tab.PERFORMANCE, "gpu", "0", when=When.START, experimental=True,
                enabled_if=(_REBAR,), order=25, keywords=("rebar", "sam", "buffer uploads")),
    _env("LARP_STREAM_THIN", Tab.PERFORMANCE, "memory", Control.CHOICE,
         choices=(_c("off", "settings.choice.off"), _c("pool", "settings.choice.thin.pool"),
                  _c("on", "settings.choice.on")),
         default="off", when=When.START, order=31, keywords=("texture", "vram", "portwatch")),
    _toggle_env("LARP_INLINE_COPIES", Tab.PERFORMANCE, "gpu", "1", when=When.START, order=23),
    _env("LARP_RT_FAST_TRACE", Tab.PERFORMANCE, "gpu", Control.CHOICE,
         choices=(_c("all", "settings.choice.fast_trace.all"), _c("top", "settings.choice.fast_trace.tlas"),
                  _c("off", "settings.choice.off")),
         default=None, default_label_key="settings.default.auto", when=When.START, order=24,
         keywords=("ray tracing", "bvh")),
    _toggle_env("LARP_SUBMIT_AHEAD", Tab.PERFORMANCE, "gpu", "0", when=When.START, experimental=True,
                order=27, keywords=("submit", "queue", "cpu", "thread")),
    _toggle_env("LARP_WEATHER_FIX", Tab.PERFORMANCE, "fixes", "1", when=When.START, order=40,
                keywords=("heat haze", "shimmer")),
    _toggle_env("LARP_OPT_RELEASE_HELD", Tab.PERFORMANCE, "memory", "1", when=When.START, order=32),
    _env("LARP_CARD_BUDGET_MB", Tab.PERFORMANCE, "memory", Control.NUMBER, default=None,
         default_label_key="settings.default.auto", minimum=0, maximum=65536, step=256, unit="MB",
         when=When.START, order=30, keywords=("vram", "budget")),
    _toggle_env("LARP_GAMEMODE", Tab.PERFORMANCE, "system", "1", when=When.START, order=50),
    _toggle_env("LARP_IONICE", Tab.PERFORMANCE, "system", "1", when=When.START, order=51, keywords=("io",)),
    # Advanced
    _env("LARP_SKIP_INTRO", Tab.ADVANCED, "startup", Control.CHOICE,
         choices=(_c("off", "settings.choice.off"), _c("1", "settings.choice.intro.boot"),
                  _c("all", "settings.choice.intro.all")),
         default="off", when=When.START, order=10, keywords=("movies", "logos")),
    _env("LARP_FSR4_PROVIDER", Tab.ADVANCED, "fsr4", Control.CHOICE,
         choices=(_c("sdk", "settings.choice.fsr4_provider.sdk"),
                  _c("driver", "settings.choice.fsr4_provider.driver")),
         default="sdk", when=When.START, order=10, keywords=("fsr4", "amdxc64", "amdxcffx64", "driver")),
)

# ------------------------------------------------------------------- app
_APP_ITEMS: tuple[Item, ...] = (
    _app("language", "general", Control.CHOICE,
         choices=(_c("auto", "settings.choice.lang.auto"), _c("en"), _c("hu")), default="en", order=10),
    _app("ui.reduce_motion", "general", Control.TOGGLE, default=False, on_value=True, off_value=False, order=20),
    _app("ui.backdrop", "general", Control.TOGGLE, default=True, on_value=True, off_value=False, order=21),
    _app("ui.minimize_on_play", "general", Control.TOGGLE, default=True, on_value=True, off_value=False,
         order=22),
    _app("ui.show_keys", "general", Control.TOGGLE, default=False, on_value=True, off_value=False, order=23),
    _app("update.channel", "updates", Control.CHOICE,
         choices=(_c("stable", "settings.choice.channel.stable"), _c("beta", "settings.choice.channel.beta")),
         default="stable", order=30),
    _app("update.auto_check", "updates", Control.TOGGLE, default=True, on_value=True, off_value=False, order=31),
)

ITEMS: tuple[Item, ...] = _PICTURE + _untested_items() + _ENV_ITEMS + _APP_ITEMS
BY_ID: Mapping[str, Item] = MappingProxyType({i.id: i for i in ITEMS})
INI_ITEMS: Mapping[str, Item] = MappingProxyType({i.key: i for i in ITEMS if i.store is Store.INI})
ENV_ITEMS: Mapping[str, Item] = MappingProxyType({i.key: i for i in ITEMS if i.store is Store.ENV})

#: Groups per tab in display order (i18n ``settings.group.<name>``).
GROUPS: Mapping[Tab, tuple[str, ...]] = MappingProxyType(
    {
        Tab.GRAPHICS: ("preset", "frame", "upscaling", "framegen", "detail", "raytracing", "effects", "title",
                       "camera"),
        Tab.DISPLAY: ("output", "hdr", "picture"),
        Tab.PERFORMANCE: ("overlay", "gpu", "memory", "fixes", "system"),
        Tab.ADVANCED: ("startup", "fsr4", "overrides", "effective", "untested"),
        Tab.LAUNCHER: ("general", "updates", "integration"),
    }
)


def item(item_id: str) -> Item:
    try:
        return BY_ID[item_id]
    except KeyError:
        raise KeyError(f"unknown settings item: {item_id}") from None


def items_for(tab: Tab, *, include_hidden: bool = False) -> tuple[Item, ...]:
    out = [i for i in ITEMS if i.tab is tab and (include_hidden or not i.hidden)]
    order = {g: n for n, g in enumerate(GROUPS.get(tab, ()))}
    return tuple(sorted(out, key=lambda i: (order.get(i.group, 99), i.order, i.id)))


def section_for(key: str) -> str | None:
    """settings.ini section of ``key`` (None for keys the catalog does not know)."""
    it = INI_ITEMS.get(key)
    return it.section if it else None


def vendor_of(hw: HardwareInfo | None) -> str | None:
    gpu = hw.gpu if hw is not None else None
    if gpu is None:
        return None
    return _VENDOR_IDS.get(gpu.vendor_id)


def fsr4_choices_for(hw: HardwareInfo | None) -> tuple[str, ...]:
    """Valid ``LARP_FSR4`` options tailored to the detected GPU generation."""
    gpu = hw.gpu if hw is not None else None
    if gpu is None or not gpu.is_amd:
        return ("off", "auto")
    if gpu.arch == "RDNA4":
        return ("auto", "fp8", "int8", "int8_lite", "off")
    if gpu.arch == "RDNA3":
        if gpu.discrete:
            return ("auto", "int8", "int8_lite", "off")
        return ("auto", "int8_lite", "int8", "off")
    if gpu.arch == "RDNA2":
        return ("auto", "int8_rdna2", "int8", "int8_lite", "off")
    return ("off", "auto")


# ===================================================================== values
def normalize_ini(it: Item, text: str | None) -> str | None:
    """Engine ``parse``: settings.ini text -> canonical choice text, None for
    ``default``; unknown values are returned unchanged (kept, flagged)."""
    if text is None:
        return None
    t = text.strip()
    if t.lower() == settings_ini.DEFAULT or t == "":
        return None
    for c in it.choices:
        if str(c.value).lower() == t.lower():
            return str(c.value)
    num = _to_float(t)
    if num is not None:
        for c in it.choices:
            cv = _choice_number(it, str(c.value))
            if cv is not None and abs(cv - num) < 1e-4:
                return str(c.value)
    return t


def _to_float(text: str) -> float | None:
    try:
        t = text.strip()
        if t.endswith("%"):
            return float(t[:-1]) / 100.0
        return float(t)
    except ValueError:
        return None


_MODE_SCALE = {
    "native": 1.0,
    "ultra quality": 0.77,
    "quality": 2.0 / 3.0,
    "balanced": 0.58,
    "performance": 0.5,
    "ultra performance": 1.0 / 3.0,
}
_INDEXED = {
    "texture_detail": ("full", "1 level down", "2 levels down"),
    "frame_generation": ("off", "2x", "3x", "4x"),
    "upscaler": ("off", "dlss", "fsr", "xess"),
    "frame_generator": ("", "dlss", "fsr", "xess"),
    "reflex": ("off", "on", "boost"),
    "upscaler_sharpener": ("rcas", "cas"),
    "display_mode": ("windowed", "borderless"),
    "scaling_mode": ("1/1", "1/2", "2/3", "3/4", "4/5", "5/6", "7/8", "9/10", "11/12", "14/15", "29/30"),
}


def _choice_number(it: Item, text: str) -> float | None:
    """The number the engine stores for a choice (settings.rs ``c(text, value)``)."""
    if it.key == "upscaler_mode":
        return _MODE_SCALE.get(text)
    if it.key in _INDEXED:
        seq = _INDEXED[it.key]
        return float(seq.index(text)) if text in seq else None
    if text in ("off", "on"):
        return 0.0 if text == "off" else 1.0
    if text in ("low", "medium", "high", "ultra"):
        return float(("low", "medium", "high", "ultra").index(text))
    if "x" in text and it.key == "resolution":
        return None
    return _to_float(text)


def ini_to_env(it: Item, value: str) -> str:
    """Choice text -> the text the engine variable ``it.env`` accepts."""
    if value in it.env_values:
        return it.env_values[value]
    return value


def env_to_ini(it: Item, text: str | None) -> str | None:
    """Engine variable text -> the ini choice it selects (unknown: as-is)."""
    if text is None:
        return None
    t = text.strip()
    for choice_text, env_text in it.env_values.items():
        if t == env_text:
            return choice_text
    if it.key == "upscaler_mode":
        num = _to_float(t)
        if num is not None:
            best = min(_MODE_SCALE.items(), key=lambda kv: abs(kv[1] - num))
            if abs(best[1] - num) < 0.01:
                return best[0]
        return t
    if it.key == "frame_generation" and t in ("0", "1", "2", "3", "4"):
        return {"0": "off", "1": "2x", "2": "2x", "3": "3x", "4": "4x"}[t]
    if it.key in ("upscaler", "frame_generator") and t in ("0", "1", "2", "3"):
        seq = _INDEXED[it.key]
        idx = int(t)
        return seq[idx] if seq[idx] else t
    if it.choices and set(c.value for c in it.choices) <= {"off", "on"}:
        low = t.lower()
        if low in ("0", "off", "false", "no"):
            return "off"
        if low in ("1", "on", "true", "yes"):
            return "on"
    if it.key == "display_mode":
        low = t.lower()
        if low in ("windowed", "window", "0"):
            return "windowed"
        if low in ("borderless", "borderless-fullscreen", "borderless_fullscreen", "fullscreen", "exclusive", "1"):
            return "borderless"
    if it.key in ("draw_scale", "crowd_density", "traffic_density"):
        num = _to_float(t)
        if num is not None:
            for c in it.choices:
                if abs((_to_float(str(c.value)) or -1) - num) < 1e-4:
                    return str(c.value)
    return normalize_ini(it, t)


def validate(it: Item, value: Any, *, vendor: str | None = None) -> str | None:
    """None if ``value`` is acceptable for ``it`` (None = default), else an i18n key."""
    if value is None:
        return None
    if it.store is Store.APP:
        if it.control is Control.TOGGLE:
            return None if isinstance(value, bool) else "settings.error.value"
        if it.choices and value not in it.choice_values():
            return "settings.error.choice"
        return None
    if not isinstance(value, str):
        return "settings.error.value"
    try:
        linuxenv.validate_value(it.key, value)
    except linuxenv.LinuxEnvError:
        return "settings.error.value"
    if it.control in (Control.CHOICE, Control.TOGGLE) and it.choices:
        allowed = {str(c.value) for c in it.visible_choices(vendor)}
        return None if value in allowed else "settings.error.choice"
    if it.control in (Control.SLIDER, Control.NUMBER):
        try:
            num = float(value)
        except ValueError:
            return "settings.error.number"
        if it.minimum is not None and num < it.minimum:
            return "settings.error.range"
        if it.maximum is not None and num > it.maximum:
            return "settings.error.range"
        if it.control is Control.NUMBER and not num.is_integer():
            return "settings.error.number"
        return None
    if it.store is Store.INI:
        try:
            settings_ini._validate(it.key, value)
        except ValueError:
            return "settings.error.value"
    return None


# ===================================================================== search
def _fold(text: str) -> str:
    norm = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in norm if not unicodedata.combining(ch))


def search(
    query: str,
    items: Iterable[Item] = ITEMS,
    *,
    lookup: Callable[[str, str], Any] | None = None,
    languages: Sequence[str] = ("en", "hu"),
) -> tuple[Item, ...]:
    """Items whose EN/HU title or description, key, or keywords match ``query``.

    ``lookup(key, lang)`` returns a raw catalog string (default: the
    process translator's :meth:`Translator.lookup`). Every word of the query
    must match; accents and case are ignored.
    """
    words = [_fold(w) for w in query.split() if w.strip()]
    if not words:
        return tuple(i for i in items if not i.hidden)
    if lookup is None:
        from radeonvi_launcher.i18n import translator

        lookup = translator().lookup
    out = []
    for it in items:
        if it.hidden:
            continue
        hay = [it.key, it.env or "", it.id, *it.keywords]
        for lang in languages:
            for key in (it.title_key, it.desc_key):
                val = lookup(key, lang)
                if isinstance(val, str):
                    hay.append(val)
        blob = _fold(" ".join(hay))
        if all(w in blob for w in words):
            out.append(it)
    return tuple(out)


# ===================================================================== presets
#: Graphics presets (Settings > Graphics). Values are ini choice texts.
GRAPHICS_PRESETS: Mapping[str, Mapping[str, str]] = MappingProxyType(
    {
        "performance": MappingProxyType(
            {
                "ini.upscaler": "fsr",
                "ini.upscaler_mode": "performance",
                "ini.upscaler_sharpening": "0.2",
                "env.LARP_MIP_BIAS": "off",
                "ini.draw_scale": "80%",
                "ini.crowd_density": "75%",
                "ini.traffic_density": "75%",
            }
        ),
        "balanced": MappingProxyType(
            {
                "ini.upscaler": "fsr",
                "ini.upscaler_mode": "balanced",
                "ini.upscaler_sharpening": "0.4",
                "env.LARP_MIP_BIAS": "auto-soft",
                "ini.depth_of_field": "off",
                "ini.heat_haze": "off",
                "ini.motion_blur": "off",
                "ini.draw_scale": "100%",
                "ini.crowd_density": "100%",
                "ini.traffic_density": "100%",
            }
        ),
        "quality": MappingProxyType(
            {
                "ini.upscaler": "fsr",
                "ini.upscaler_mode": "quality",
                "ini.upscaler_sharpening": "0.4",
                "env.LARP_MIP_BIAS": "auto-soft",
                "ini.depth_of_field": "off",
                "ini.heat_haze": "off",
                "ini.motion_blur": "off",
                "ini.draw_scale": "100%",
                "ini.crowd_density": "100%",
                "ini.traffic_density": "100%",
            }
        ),
    }
)
CUSTOM_PRESET = "custom"
PROFILE_KEYS = tuple(dict.fromkeys(k for profile in GRAPHICS_PRESETS.values() for k in profile))
#: Env items whose explicit value (even when equal to the item's default) must
#: still be written to linux.env so hwdetect.sh tier defaults cannot override them.
EXPLICIT_ENV_KEYS: frozenset[str] = frozenset({"env.LARP_STREAM_THIN"})


def detect_preset(effective: Callable[[str], Any]) -> str:
    """Preset whose values all match ``effective(item_id)``, else ``custom``."""
    for name, values in GRAPHICS_PRESETS.items():
        if all(effective(k) == v for k, v in values.items()):
            return name
    return CUSTOM_PRESET


# ===================================================================== PortWatch
#: PortWatch Lab (https://portwatch-vi.xyz/lab/) submission rules for settings:
#: 4K output from 1440p FSR Quality, no frame generation, streaming-pressure
#: texture thinning off. RT on/off is allowed but must be declared.
PORTWATCH_RULES: Mapping[str, str] = MappingProxyType(
    {
        "env.LARP_RESOLUTION": "3840x2160",
        "ini.upscaler": "fsr",
        "ini.upscaler_mode": "quality",
        "ini.frame_generation": "off",
        "env.LARP_STREAM_THIN": "off",
    }
)


@dataclass(frozen=True)
class PortwatchIssue:
    item_id: str
    expected: str
    actual: Any
    message_key: str


def portwatch_check(effective: Callable[[str], Any], *, launch_preset: str | None = None) -> tuple[PortwatchIssue, ...]:
    """Rule violations for a run with these settings.

    ``LARP_RESOLUTION`` unset follows the launch preset (``4k-*`` gives
    3840x2160, ``1440p-*`` 2560x1440).
    """
    issues = []
    for item_id, expected in PORTWATCH_RULES.items():
        actual = effective(item_id)
        if item_id == "env.LARP_RESOLUTION":
            if launch_preset in WIDE_SIZES:
                actual = launch_preset
            elif launch_preset and launch_preset.startswith("1440p"):
                actual = "2560x1440"
            elif (launch_preset or "").startswith("4k") or (launch_preset is None and actual is None):
                actual = "3840x2160"
        if actual != expected:
            issues.append(
                PortwatchIssue(item_id, expected, actual, f"settings.portwatch.{item_id.split('.', 1)[1].lower()}")
            )
    return tuple(issues)


def portwatch_rt_declared(effective: Callable[[str], Any]) -> str:
    """``"on"`` or ``"off"``: the ray tracing state a PortWatch run must declare."""
    return "off" if effective("env.LARP_RT") == "off" else "on"


# ===================================================================== state
@dataclass(frozen=True)
class ItemState:
    visible: bool
    enabled: bool
    reason_key: str = ""  # why disabled/read-only
    chips: tuple[Chip, ...] = ()
    route: Store | None = None  # where a change would be written; None = read-only
    source: str = "default"  # default | ini | env | override | env_user | engine_env | app
    #: linux.env line (outside the managed block) that overrides a launcher value
    conflict_line: int | None = None


def _hw_fact(name: str, hw: HardwareInfo | None, env: Mapping[str, str] | None) -> bool | None:
    if name == "rebar":
        gpu = hw.gpu if hw is not None else None
        return None if gpu is None else gpu.rebar
    if name == "wayland":
        session = (hw.session_type if hw is not None else "") or (env or {}).get("XDG_SESSION_TYPE", "")
        if not session:
            return None
        return session.lower() == "wayland"
    return None


# ===================================================================== draft
@dataclass(frozen=True)
class Change:
    item_id: str
    old: Any
    new: Any


@dataclass(frozen=True)
class SaveResult:
    env_written: bool = False
    ini_written: bool = False
    app_written: bool = False
    saved: tuple[str, ...] = ()  # item ids saved
    blocked: tuple[tuple[str, str], ...] = ()  # (item id, reason i18n key), still pending


class SettingsDraft:
    """Explicit-save edit session over settings.ini, linux.env and launcher.json.

    ``config`` is a ConfigService (``get``/``set``/``save``). Pending changes
    live in memory until :meth:`save`; :meth:`discard` drops them.
    """

    def __init__(
        self,
        *,
        paths: Any,
        config: Any,
        hardware: HardwareInfo | None = None,
        ini_path: Path | None = None,
        ini_writable: bool | None = None,
        engine_env: Mapping[str, str] | None = None,
        session_env: Mapping[str, str] | None = None,
    ) -> None:
        self.paths = paths
        self.config = config
        self.hardware = hardware
        self.vendor = vendor_of(hardware) or AMD
        self.ini_path = Path(ini_path) if ini_path is not None else Path(paths.settings_ini)
        self.ini_writable = settings_ini.writes_enabled() if ini_writable is None else ini_writable
        #: effective values of ``<engine root>/linux.env`` (sourced after ours: wins)
        self.engine_env = dict(engine_env or {})
        self.session_env = dict(session_env or {})
        #: item id -> recommended value (from core.recommendations)
        self.recommended: dict[str, Any] = {}
        self._pending: dict[str, Any] = {}
        self._overrides_pending: dict[str, str] | None = None
        self._reset_managed = False
        self.reload()

    # ------------------------------------------------------------ loading
    def reload(self) -> None:
        self.env_doc = linuxenv.LinuxEnvDocument.load(self.paths.linux_env)
        self.ini_doc = settings_ini.SettingsIni.load(self.ini_path)
        self._managed = self.env_doc.managed()
        self._file_env = self.env_doc.effective(complete=False)
        self._assignments = {a.key: a for a in self.env_doc.assignments() if a.value is not None}
        unmanaged = linuxenv.LinuxEnvDocument(self.env_doc.lines)
        unmanaged.reset_managed()
        self._file_env_unmanaged = unmanaged.effective(complete=False)
        self._ini_values = self.ini_doc.values()

    # ------------------------------------------------------------ reading
    def _env_text(self, var: str, *, without_managed: bool = False) -> tuple[str | None, str]:
        """(value, source) of an engine variable as run-linux.sh would see it."""
        if var in self.engine_env:
            return self.engine_env[var], "engine_env"
        env = self._file_env_unmanaged if without_managed else self._file_env
        if var in env:
            a = self._assignments.get(var)
            if without_managed or a is None:
                return env[var], "env_user"
            src = {linuxenv.BLOCK_MANAGED: "env", linuxenv.BLOCK_OVERRIDES: "override"}.get(a.block, "env_user")
            return env[var], src
        return None, "default"

    def saved(self, item_id: str) -> Any:
        """Value currently stored (None = default/unset)."""
        return self._saved_with_source(item(item_id))[0]

    def _saved_with_source(self, it: Item, *, without_managed: bool = False) -> tuple[Any, str]:
        if it.store is Store.APP:
            raw = getattr(self.config, "raw", None)
            if callable(raw):
                found, value = _dig(raw(), it.key)
                return (value, "app") if found else (None, "default")
            sentinel = object()
            value = self.config.get(it.key, sentinel)
            return (None, "default") if value is sentinel else (value, "app")
        if it.store is Store.ENV:
            return self._env_text(it.key, without_managed=without_managed)
        # ini: the engine variable wins over the file
        if it.env:
            text, src = self._env_text(it.env, without_managed=without_managed)
            if text is not None:
                return env_to_ini(it, text), src
        raw_value = self._ini_values.get(it.key)
        if raw_value is not None:
            norm = normalize_ini(it, raw_value)
            return norm, ("ini" if norm is not None else "default")
        return None, "default"

    def _baseline(self, it: Item) -> Any:
        """What the item will be after saving with no pending change for it."""
        if self._reset_managed and self._route(it) is Store.ENV:
            return self._saved_with_source(it, without_managed=True)[0]
        return self._saved_with_source(it)[0]

    def _same(self, it: Item, a: Any, b: Any) -> bool:
        if it.store is Store.INI or it.id in PROFILE_KEYS or it.id in EXPLICIT_ENV_KEYS:
            # Explicit defaults override the title's file and launch script.
            return a == b
        dflt = it.default_for(self.vendor)
        return (dflt if a is None else a) == (dflt if b is None else b)

    def value(self, item_id: str) -> Any:
        """Pending value if changed, else what is saved (None = default)."""
        if item_id in self._pending:
            return self._pending[item_id]
        return self._baseline(item(item_id))

    def effective(self, item_id: str) -> Any:
        """Value with defaults filled in (None only if the title decides)."""
        it = item(item_id)
        v = self.value(item_id)
        return it.default_for(self.vendor) if v is None else v

    # ------------------------------------------------------------ routing
    def _key_for_env(self, it: Item) -> str | None:
        if it.store is Store.ENV:
            return it.key
        if it.store is Store.INI:
            return it.env
        return None

    def _route(self, it: Item) -> Store | None:
        if it.store is Store.APP:
            return Store.APP
        if it.store is Store.ENV:
            return Store.ENV
        if self.ini_writable:
            return Store.INI
        return Store.ENV if it.env else None

    def route(self, item_id: str) -> Store | None:
        return self._route(item(item_id))

    # ------------------------------------------------------------ editing
    def set(self, item_id: str, value: Any) -> None:
        it = item(item_id)
        if self._route(it) is None:
            raise PermissionError("settings.reason.ini_readonly")
        if it.control is Control.TOGGLE and isinstance(value, bool) and it.store is not Store.APP:
            value = it.on_value if value else it.off_value
        if isinstance(value, (int, float)) and not isinstance(value, bool) and it.store is not Store.APP:
            value = str(int(value)) if float(value).is_integer() else str(value)
        err = validate(it, value, vendor=self.vendor)
        if err:
            raise ValueError(err)
        if (
            value is not None
            and it.store is Store.ENV
            and it.id not in PROFILE_KEYS
            and it.id not in EXPLICIT_ENV_KEYS
            and value == it.default_for(self.vendor)
        ):
            value = None  # equal to the default: store nothing (no env churn)
        if self._same(it, value, self._baseline(it)):
            self._pending.pop(item_id, None)
        else:
            self._pending[item_id] = value

    def reset(self, item_id: str) -> None:
        self.set(item_id, None)

    def apply(self, values: Mapping[str, Any]) -> list[tuple[str, str]]:
        """Set several values; returns ``(item_id, error_key)`` for the rejected."""
        errors = []
        for item_id, value in values.items():
            try:
                self.set(item_id, value)
            except PermissionError as exc:
                errors.append((item_id, str(exc)))
            except (ValueError, KeyError) as exc:
                errors.append((item_id, str(exc.args[0]) if exc.args else "settings.error.value"))
        return errors

    def diff(self, values: Mapping[str, Any]) -> list[Change]:
        """``Current -> proposed`` rows for values that differ (recommendations dialog)."""
        out = []
        for item_id, proposed in values.items():
            if item_id not in BY_ID:
                continue
            current = self.effective(item_id)
            target = item(item_id).default_for(self.vendor) if proposed is None else proposed
            if current != target:
                out.append(Change(item_id, current, target))
        return out

    def changes(self) -> list[Change]:
        out = [Change(i, self._baseline(item(i)), v) for i, v in self._pending.items()]
        if self._overrides_pending is not None and self._overrides_pending != self.env_doc.overrides():
            out.append(Change("env.overrides", self.env_doc.overrides(), dict(self._overrides_pending)))
        return out

    @property
    def count(self) -> int:
        return len(self.changes()) + (1 if self._reset_managed and self._managed else 0)

    @property
    def dirty(self) -> bool:
        return self.count > 0

    def discard(self) -> None:
        self._pending.clear()
        self._overrides_pending = None
        self._reset_managed = False

    # ------------------------------------------------------------ presets
    def preset(self) -> str:
        return detect_preset(self.effective)

    def _saved_profile(self) -> str:
        def effective(key: str) -> Any:
            value = self.saved(key)
            return item(key).default_for(self.vendor) if value is None else value
        return detect_preset(effective)

    def apply_preset(self, name: str) -> list[tuple[str, str]]:
        if name == CUSTOM_PRESET:
            # Only restore keys the presets own. Display, frame cap and
            # generation settings are independent of graphics quality.
            custom = self.config.get("graphics.custom", {})
            if self._saved_profile() == CUSTOM_PRESET or not isinstance(custom, dict) or not custom:
                for key in PROFILE_KEYS:
                    self._pending.pop(key, None)
                return []
            return self.apply({k: custom[k] for k in PROFILE_KEYS if k in custom})
        if name not in GRAPHICS_PRESETS:
            raise KeyError(name)
        return self.apply(GRAPHICS_PRESETS[name])

    def portwatch_issues(self, launch_preset: str | None = None) -> tuple[PortwatchIssue, ...]:
        return portwatch_check(self.effective, launch_preset=launch_preset)

    # ------------------------------------------------------------ overrides
    def overrides(self) -> dict[str, str]:
        if self._overrides_pending is not None:
            return dict(self._overrides_pending)
        return self.env_doc.overrides()

    def set_overrides_text(self, text: str) -> list[tuple[int, str]]:
        values, errors = linuxenv.parse_override_lines(text)
        if not errors:
            self._overrides_pending = values
        return errors

    def unknown_override_keys(self) -> tuple[str, ...]:
        """Override keys the catalog does not know (highlighted in the editor)."""
        known = set(ENV_ITEMS) | {i.env for i in ITEMS if i.env}
        return tuple(k for k in self.overrides() if k not in known)

    def reset_managed(self) -> None:
        """Mark every launcher-managed linux.env key for removal (saved on save())."""
        self._reset_managed = True
        for item_id in list(self._pending):
            if self._route(item(item_id)) is Store.ENV:
                del self._pending[item_id]

    def effective_ini(self) -> dict[str, str]:
        """Effective ``settings.ini`` values including env overrides and pending edits."""
        out: dict[str, str] = {}
        for key, it in INI_ITEMS.items():
            val = self.effective(it.id)
            if val is not None:
                out[key] = str(val)
        return out

    def effective_env(self, *, include_pending: bool = False) -> dict[str, str]:
        """Read-only view: keys the linux.env files set (shown in Advanced)."""
        out = dict(self._file_env)
        out.update(self.engine_env)
        if include_pending:
            for item_id, value in self._pending.items():
                it = item(item_id)
                if self._route(it) is not Store.ENV:
                    continue
                key = self._key_for_env(it)
                if not key or key in self.engine_env or self.env_doc.shadowing(key) is not None:
                    continue
                if value is None:
                    out.pop(key, None)
                elif it.store is Store.INI:
                    out[key] = ini_to_env(it, str(value))
                else:
                    out[key] = str(value)
        return out

    # ------------------------------------------------------------ state
    def _cond(self, c: Cond) -> bool:
        if c.kind == "hw":
            fact = _hw_fact(c.ref, self.hardware, self.session_env)
            ok = True if fact is None else fact
        else:
            ok = self.effective(c.ref) in c.values
        return not ok if c.negate else ok

    def state(self, item_id: str, *, game_running: bool = False) -> ItemState:
        it = item(item_id)
        visible = not it.hidden
        if it.vendors and self.vendor not in it.vendors:
            visible = False
        if visible and not all(self._cond(c) for c in it.visible_if):
            visible = False
        route = self._route(it)
        enabled, reason = True, ""
        for c in it.enabled_if:
            if not self._cond(c):
                enabled, reason = False, c.reason_key
                break
        if route is None:
            enabled, reason = False, "settings.reason.ini_readonly"
        elif route is Store.INI and game_running:
            enabled, reason = False, "settings.reason.game_running"
        _value, source = self._saved_with_source(it)
        conflict = None
        env_key = self._key_for_env(it) if route is Store.ENV else None
        if env_key:
            if env_key in self.engine_env:
                source = "engine_env"
            shadow = self.env_doc.shadowing(env_key)
            if shadow is not None:
                conflict = shadow.lineno
        chips: list[Chip] = []
        if item_id in self.recommended:
            chips.append(Chip.RECOMMENDED)
        if self._rewarm(it, route):
            chips.append(Chip.REWARM)
        if it.when is When.START or game_running:
            chips.append(Chip.RESTART)
        if it.experimental:
            chips.append(Chip.EXPERIMENTAL)
        return ItemState(visible, enabled, reason, tuple(chips), route, source, conflict)

    def _rewarm(self, it: Item, route: Store | None) -> bool:
        if route is Store.ENV:
            key = self._key_for_env(it)
            return bool(key) and affects_warm_identity(key)  # type: ignore[arg-type]
        if route is Store.INI:
            return it.rewarm_ini
        return False

    # ------------------------------------------------------------ save
    def save(self, *, game_running: bool = False) -> SaveResult:
        """Write pending changes. settings.ini changes are kept pending (and
        reported in ``blocked``) while the game runs or writes are disabled."""
        env_changes: dict[str, str | None] = {}
        ini_changes: dict[str, str | None] = {}
        app_changes: dict[str, Any] = {}
        blocked: list[tuple[str, str]] = []
        saved: list[str] = []
        for item_id, value in self._pending.items():
            it = item(item_id)
            route = self._route(it)
            if route is Store.APP:
                app_changes[it.key] = value
            elif route is Store.ENV:
                key = self._key_for_env(it)
                assert key is not None
                if value is None:
                    env_changes[key] = None
                elif it.store is Store.INI:
                    env_changes[key] = ini_to_env(it, str(value))
                else:
                    env_changes[key] = str(value)
            elif route is Store.INI:
                if game_running:
                    blocked.append((item_id, "settings.reason.game_running"))
                    continue
                ini_changes[it.key] = value
                if it.env and it.env in self._managed:
                    env_changes[it.env] = None  # the file owns it now
            else:
                blocked.append((item_id, "settings.reason.ini_readonly"))
                continue
            saved.append(item_id)

        env_written = ini_written = app_written = False
        if ini_changes:
            try:
                settings_ini.save_changes(
                    self.paths, ini_changes, section_for, game_running=game_running,
                    enabled=self.ini_writable,
                )
                ini_written = True
            except settings_ini.SettingsIniWriteBlocked as exc:
                for k in ini_changes:
                    iid = INI_ITEMS[k].id
                    blocked.append((iid, exc.reason))
                    saved.remove(iid)
                    if INI_ITEMS[k].env in env_changes:
                        env_changes.pop(INI_ITEMS[k].env)  # type: ignore[arg-type]

        if env_changes or self._reset_managed or self._overrides_pending is not None:
            doc = linuxenv.LinuxEnvDocument.load(self.paths.linux_env)  # fresh: rebase
            if self._reset_managed:
                doc.reset_managed()
            doc.update_managed(env_changes)
            if self._overrides_pending is not None:
                doc.set_overrides(self._overrides_pending)
            env_written = linuxenv.save(
                doc,
                self.paths.linux_env,
                backup_path=self.paths.linux_env_backup,
                assert_writable=self.paths.assert_writable,
            )

        if any(key in saved for key in PROFILE_KEYS) and not blocked:
            if self.preset() == CUSTOM_PRESET:
                app_changes["graphics.custom"] = {k: self.value(k) for k in PROFILE_KEYS}
            elif self._saved_profile() == CUSTOM_PRESET:
                app_changes["graphics.custom"] = {k: self.saved(k) for k in PROFILE_KEYS}

        # Explicit display edits must not be overridden by an older quick preset.
        if "LARP_RESOLUTION" in env_changes or "LARP_HDR" in env_changes:
            app_changes["active_preset"] = "custom"

        if app_changes:
            for key, value in app_changes.items():
                if value is None:
                    unset = getattr(self.config, "unset", None)
                    if callable(unset):
                        unset(key)
                    else:
                        self.config.set(key, item(f"app.{key}").default)
                else:
                    self.config.set(key, value)
            self.config.save()
            app_written = True

        for item_id in saved:
            self._pending.pop(item_id, None)
        self._overrides_pending = None
        self._reset_managed = False
        self.reload()
        return SaveResult(env_written, ini_written, app_written, tuple(saved), tuple(blocked))


def override_warnings(values: Mapping[str, str]) -> list[tuple[str, str]]:
    """Warnings for the overrides editor: ``(key, i18n_key)``."""
    out: list[tuple[str, str]] = []
    managed = set(ENV_ITEMS) | {i.env for i in ITEMS if i.env}
    for key, value in values.items():
        if key == "WINEDLLOVERRIDES":
            parts = {p.strip().replace(" ", "") for p in value.split(";")}
            if not ({"d3d12=n", "d3d12=n,b"} & parts and {"d3d12core=n", "d3d12core=n,b"} & parts):
                out.append((key, "settings.overrides.warn.winedlloverrides"))
        elif key in managed:
            out.append((key, "settings.overrides.warn.managed_key"))
        if key == "LARP_STREAM_THIN" and value.strip().lower() not in ("0", "off", "false", "no"):
            out.append((key, "settings.overrides.warn.portwatch"))
    return out


def _dig(tree: Mapping[str, Any], dotted: str) -> tuple[bool, Any]:
    node: Any = tree
    for part in dotted.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return False, None
        node = node[part]
    return True, node


def i18n_keys() -> tuple[str, ...]:
    """Every settings.* key the catalog refers to (for the parity test)."""
    keys: list[str] = []
    for it in ITEMS:
        if it.hidden:
            continue
        keys.append(it.title_key)
        keys.append(it.desc_key)
        if it.default_label_key:
            keys.append(it.default_label_key)
        for c in it.choices:
            if c.label_key:
                keys.append(c.label_key)
        for cond in (*it.visible_if, *it.enabled_if):
            if cond.reason_key:
                keys.append(cond.reason_key)
    for tab in TAB_ORDER:
        keys.append(f"settings.tab.{tab.value}")
        for g in GROUPS[tab]:
            keys.append(f"settings.group.{g}")
    for k, _style in CHIP_STYLE.values():
        keys.append(k)
    for name in (*GRAPHICS_PRESETS, CUSTOM_PRESET):
        keys.append(f"settings.preset.{name}")
    for item_id in PORTWATCH_RULES:
        keys.append(f"settings.portwatch.{item_id.split('.', 1)[1].lower()}")
    return tuple(dict.fromkeys(keys))


__all__ = [
    "BY_ID",
    "CHIP_STYLE",
    "CUSTOM_PRESET",
    "ENV_ITEMS",
    "GRAPHICS_PRESETS",
    "GROUPS",
    "INI_ITEMS",
    "ITEMS",
    "PORTWATCH_RULES",
    "RUNTIME_ONLY_VARS",
    "TAB_ORDER",
    "Change",
    "Chip",
    "Choice",
    "Cond",
    "Control",
    "Item",
    "ItemState",
    "PortwatchIssue",
    "SaveResult",
    "SettingsDraft",
    "Store",
    "Tab",
    "When",
    "affects_warm_identity",
    "detect_preset",
    "env_to_ini",
    "fsr4_choices_for",
    "i18n_keys",
    "ini_to_env",
    "item",
    "items_for",
    "normalize_ini",
    "override_warnings",
    "portwatch_check",
    "portwatch_rt_declared",
    "search",
    "section_for",
    "validate",
    "vendor_of",
]
