# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Hardware -> setting suggestions, with per-hardware decline memory (spec 5).

:func:`recommend` is pure: it takes the hardware snapshot, the current
``settings.ini`` values and the effective engine env and returns
:class:`Recommendation` rows ("Current -> Recommended"). Applying them is the
Settings page's job (owner C writes ``settings.ini``/``linux.env``); this
module only decides what to suggest and remembers declines in launcher.json
under ``recommendations.declined`` as ``[{"signature", "ids", "at"}]``.

PortWatch rules shape the defaults: 4K output from 1440p FSR Quality, a
60 FPS cap (the run is GPU-bound), no frame generation for submissions and
``LARP_STREAM_THIN=off`` for 4K texture parity.

No Qt imports.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from radeonvi_launcher.core.hardware import GIB, MIB, hardware_signature
from radeonvi_launcher.core.types import HardwareInfo

SETTINGS_INI = "settings_ini"
LINUX_ENV = "linux_env"
CFG_DECLINED = "recommendations.declined"

#: Engine defaults from run-linux.sh, used when a key is unset.
ENGINE_DEFAULTS: Mapping[str, str] = {
    "LARP_HEAP_DIRECT": "1",
    "LARP_STREAM_THIN": "off",
    "LARP_GAMEMODE": "1",
    "LARP_HDR": "1",  # run-linux.sh turns HDR on under Wayland when unset
    "LARP_HDR_PAPER_WHITE": "200",
    "LARP_CARD_BUDGET_MB": "",
}
#: settings.ini defaults when the key is missing (crates/larp-game settings.rs).
SETTINGS_DEFAULTS: Mapping[str, str] = {
    "texture_detail": "full",
    "frame_generation": "off",
    "upscaler_mode": "performance",
}

CHIP_RECOMMENDED = "recommended"
CHIP_REWARM = "rewarm"
CHIP_RESTART = "restart"
CHIP_EXPERIMENTAL = "experimental"
CHIP_NOT_PORTWATCH = "not_portwatch"


@dataclass(frozen=True)
class Recommendation:
    """One suggested change. ``value == ""`` for an env key means "unset (Auto)"."""

    id: str
    target: str  # SETTINGS_INI | LINUX_ENV
    key: str
    value: str
    current: str = ""
    reason_key: str = ""
    reason_args: Mapping[str, Any] = field(default_factory=dict)
    chips: tuple[str, ...] = (CHIP_RECOMMENDED,)

    def __post_init__(self) -> None:
        object.__setattr__(self, "chips", tuple(self.chips))
        object.__setattr__(self, "reason_args", dict(self.reason_args))

    @property
    def title_key(self) -> str:
        return f"setup.rec.{self.id}.title"

    @property
    def changes(self) -> bool:
        return str(self.current).strip().lower() != str(self.value).strip().lower()

    @property
    def experimental(self) -> bool:
        return CHIP_EXPERIMENTAL in self.chips


def _env(env: Mapping[str, str], key: str) -> str:
    value = env.get(key)
    return ENGINE_DEFAULTS.get(key, "") if value is None else str(value)


def _ini(settings: Mapping[str, str], key: str) -> str:
    value = settings.get(key)
    return SETTINGS_DEFAULTS.get(key, "") if value is None else str(value)


def conservative_budget_mb(vram_bytes: int) -> int:
    """VRAM budget for cards under 12 GB: 75 % of VRAM, 256 MB steps, >= 4096."""
    mb = int(vram_bytes / MIB * 0.75)
    return max(4096, mb - mb % 256)


def recommend(
    hw: HardwareInfo,
    *,
    settings: Mapping[str, str] | None = None,
    env: Mapping[str, str] | None = None,
    last_lab_fps: float | None = None,
    streaming_pressure: bool = False,
    hdr_capable: bool | None = None,
    only_changes: bool = True,
) -> tuple[Recommendation, ...]:
    """Suggestions for this hardware. ``only_changes`` drops rows already in place."""
    settings = settings or {}
    env = env or {}
    out: list[Recommendation] = []
    gpu = hw.gpu
    vram = gpu.vram_bytes if gpu else None

    # --- textures and VRAM budget
    if vram:
        gb = round(vram / GIB)
        if vram >= 15.5 * GIB:
            out.append(Recommendation("texture_full", SETTINGS_INI, "texture_detail", "full",
                                      _ini(settings, "texture_detail"), "setup.rec.reason.vram_16",
                                      {"vram": gb}, (CHIP_RECOMMENDED, CHIP_RESTART)))
            out.append(Recommendation("budget_auto", LINUX_ENV, "LARP_CARD_BUDGET_MB", "",
                                      _env(env, "LARP_CARD_BUDGET_MB"), "setup.rec.reason.budget_auto", {"vram": gb}))
        elif vram >= 11.5 * GIB:
            if streaming_pressure:
                out.append(Recommendation("texture_down", SETTINGS_INI, "texture_detail", "1 level down",
                                          _ini(settings, "texture_detail"), "setup.rec.reason.streaming",
                                          {"vram": gb}, (CHIP_RECOMMENDED, CHIP_RESTART)))
        else:
            out.append(Recommendation("texture_down", SETTINGS_INI, "texture_detail", "1 level down",
                                      _ini(settings, "texture_detail"), "setup.rec.reason.vram_low",
                                      {"vram": gb}, (CHIP_RECOMMENDED, CHIP_RESTART)))
            budget = str(conservative_budget_mb(vram))
            out.append(Recommendation("budget_conservative", LINUX_ENV, "LARP_CARD_BUDGET_MB", budget,
                                      _env(env, "LARP_CARD_BUDGET_MB"), "setup.rec.reason.budget_low",
                                      {"vram": gb, "budget": budget}))

    # --- ReBAR-fed heap (Experimental)
    if gpu is not None and gpu.rebar:
        out.append(Recommendation("heap_direct", LINUX_ENV, "LARP_HEAP_DIRECT", "1",
                                  _env(env, "LARP_HEAP_DIRECT"), "setup.rec.reason.rebar",
                                  chips=(CHIP_RECOMMENDED, CHIP_EXPERIMENTAL)))

    # --- HDR10 on an HDR-capable Wayland session
    wayland = hw.session_type == "wayland"
    if wayland and hdr_capable is not False:
        out.append(Recommendation("hdr", LINUX_ENV, "LARP_HDR", "1", _env(env, "LARP_HDR"),
                                  "setup.rec.reason.hdr"))
        out.append(Recommendation("paper_white", LINUX_ENV, "LARP_HDR_PAPER_WHITE", "200",
                                  _env(env, "LARP_HDR_PAPER_WHITE"), "setup.rec.reason.paper_white"))

    # --- PortWatch-shaped picture defaults
    out.append(Recommendation("fps_cap", SETTINGS_INI, "frame_rate", "60", _ini(settings, "frame_rate"),
                              "setup.rec.reason.fps_cap"))
    out.append(Recommendation("upscaler", SETTINGS_INI, "upscaler", "fsr", _ini(settings, "upscaler"),
                              "setup.rec.reason.upscaler", chips=(CHIP_RECOMMENDED, CHIP_REWARM)))
    out.append(Recommendation("upscaler_mode", SETTINGS_INI, "upscaler_mode", "quality",
                              _ini(settings, "upscaler_mode"), "setup.rec.reason.upscaler_mode"))
    out.append(Recommendation("stream_thin", LINUX_ENV, "LARP_STREAM_THIN", "off",
                              _env(env, "LARP_STREAM_THIN"), "setup.rec.reason.stream_thin"))

    # --- frame generation only with >= 60 base FPS (never for PortWatch)
    fg_now = _ini(settings, "frame_generation")
    if last_lab_fps is not None and last_lab_fps >= 60:
        out.append(Recommendation("frame_generation", SETTINGS_INI, "frame_generation", "2x", fg_now,
                                  "setup.rec.reason.fg_on", {"fps": round(last_lab_fps)},
                                  (CHIP_RECOMMENDED, CHIP_NOT_PORTWATCH)))
    elif fg_now not in ("", "off"):
        args = {"fps": round(last_lab_fps)} if last_lab_fps is not None else {"fps": "?"}
        out.append(Recommendation("frame_generation", SETTINGS_INI, "frame_generation", "off", fg_now,
                                  "setup.rec.reason.fg_off", args))

    # --- powersave governor -> GameMode
    if hw.governor == "powersave" and hw.epp in ("", "power", "balance_power"):
        out.append(Recommendation("gamemode", LINUX_ENV, "LARP_GAMEMODE", "1", _env(env, "LARP_GAMEMODE"),
                                  "setup.rec.reason.gamemode"))

    if only_changes:
        out = [r for r in out if r.changes]
    return tuple(out)


def split_by_target(recs: Iterable[Recommendation]) -> dict[str, dict[str, str]]:
    """``{"settings_ini": {key: value}, "linux_env": {key: value}}`` for the appliers."""
    out: dict[str, dict[str, str]] = {SETTINGS_INI: {}, LINUX_ENV: {}}
    for r in recs:
        out.setdefault(r.target, {})[r.key] = r.value
    return out


# ================================================================ declines
def declined_ids(declined: Any, signature: str) -> frozenset[str]:
    """Ids declined for ``signature`` from the launcher.json list."""
    ids: set[str] = set()
    if not isinstance(declined, list):
        return frozenset()
    for entry in declined:
        if isinstance(entry, Mapping) and entry.get("signature") == signature:
            ids.update(str(i) for i in entry.get("ids", ()) if i)
    return frozenset(ids)


def with_decline(declined: Any, signature: str, ids: Iterable[str], now: float | None = None) -> list[dict[str, Any]]:
    """New ``recommendations.declined`` list with ``ids`` added for ``signature``."""
    out: list[dict[str, Any]] = [dict(e) for e in declined if isinstance(e, Mapping)] if isinstance(declined, list) else []
    merged = set(declined_ids(out, signature)) | {str(i) for i in ids}
    out = [e for e in out if e.get("signature") != signature]
    if merged:
        out.append({
            "signature": signature,
            "ids": sorted(merged),
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        })
    return out


class RecommendationService:
    """``services.get("recommendations")``: suggestions for the current host."""

    def __init__(self, services: Any = None) -> None:
        self.services = services

    @property
    def _config(self) -> Any:
        return getattr(self.services, "config", None)

    def signature(self, hw: HardwareInfo | None = None) -> str:
        return hardware_signature(hw or self.services.hardware.probe())

    def recommend(
        self,
        *,
        settings: Mapping[str, str] | None = None,
        env: Mapping[str, str] | None = None,
        last_lab_fps: float | None = None,
        streaming_pressure: bool = False,
        hdr_capable: bool | None = None,
        include_declined: bool = False,
        hw: HardwareInfo | None = None,
    ) -> tuple[Recommendation, ...]:
        hw = hw or self.services.hardware.probe()
        if env is None and self._config is not None:
            try:
                env = self._config.engine_env()
            except Exception:  # noqa: BLE001
                env = {}
        recs = recommend(
            hw,
            settings=settings,
            env=env,
            last_lab_fps=last_lab_fps,
            streaming_pressure=streaming_pressure,
            hdr_capable=hdr_capable,
        )
        if include_declined:
            return recs
        gone = self.declined(hw)
        return tuple(r for r in recs if r.id not in gone)

    def declined(self, hw: HardwareInfo | None = None) -> frozenset[str]:
        if self._config is None:
            return frozenset()
        return declined_ids(self._config.get(CFG_DECLINED, []), self.signature(hw))

    def decline(self, ids: Sequence[str], hw: HardwareInfo | None = None) -> None:
        if self._config is None:
            return
        new = with_decline(self._config.get(CFG_DECLINED, []), self.signature(hw), ids)
        self._config.set(CFG_DECLINED, new)
        self._config.save()

    def clear_declined(self) -> None:
        if self._config is None:
            return
        self._config.set(CFG_DECLINED, [])
        self._config.save()


def create_service(services: Any) -> RecommendationService:
    return RecommendationService(services)


__all__ = [
    "CFG_DECLINED",
    "CHIP_EXPERIMENTAL",
    "CHIP_NOT_PORTWATCH",
    "CHIP_RECOMMENDED",
    "CHIP_RESTART",
    "CHIP_REWARM",
    "ENGINE_DEFAULTS",
    "LINUX_ENV",
    "SETTINGS_INI",
    "Recommendation",
    "RecommendationService",
    "conservative_budget_mb",
    "create_service",
    "declined_ids",
    "recommend",
    "split_by_target",
    "with_decline",
]
