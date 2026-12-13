# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Qt-free view models for the shell and widgets.

Everything here is plain Python so it is unit-tested without a display:
banner priority, the PLAY button decision, readiness summaries, dock chips,
status-bar segments, log-line classification, chart axis ticks and small
formatters. Widgets only render what these functions return.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from radeonvi_launcher.core.launch import WIDE_SIZES
from radeonvi_launcher.core.types import (
    Check,
    CheckGroup,
    CheckResult,
    CheckStatus,
    EngineInfo,
    EngineMode,
    HardwareInfo,
    ProcessState,
    ProtonInstall,
)

# ================================================================ banners
#: Banner kinds by priority (spec 3.5): lower number wins the single slot.
BANNER_PRIORITY: Mapping[str, int] = {
    "crash": 1,
    "readiness": 2,
    "launcher_update": 3,
    "engine_update": 4,
    "recommendations": 5,
    "info": 9,
}


@dataclass(frozen=True)
class BannerSpec:
    """One banner. ``id`` is stable so dismissals can be remembered."""

    id: str
    kind: str = "info"
    level: str = "info"  # ok | warn | err | info
    title: str = ""
    text: str = ""
    action_text: str = ""
    action_id: str = ""  # opaque; the shell maps it to a handler
    dismissible: bool = True

    @property
    def priority(self) -> int:
        return BANNER_PRIORITY.get(self.kind, BANNER_PRIORITY["info"])


class BannerQueue:
    """Priority queue for the single banner slot.

    ``dismissed`` ids are filtered out; ``on_dismiss`` is called with the id
    so the shell can persist it (``launcher.json: dismissed_banners``).
    """

    def __init__(
        self,
        dismissed: Iterable[str] = (),
        on_dismiss: Callable[[str], None] | None = None,
    ) -> None:
        self._items: dict[str, BannerSpec] = {}
        self._order: dict[str, int] = {}
        self._seq = 0
        self.dismissed: set[str] = set(dismissed)
        self._on_dismiss = on_dismiss

    def push(self, spec: BannerSpec) -> None:
        """Add or replace a banner (replacing keeps its original order)."""
        if spec.id not in self._order:
            self._seq += 1
            self._order[spec.id] = self._seq
        self._items[spec.id] = spec

    def remove(self, banner_id: str) -> None:
        self._items.pop(banner_id, None)
        self._order.pop(banner_id, None)

    def clear_kind(self, kind: str) -> None:
        for bid in [b.id for b in self._items.values() if b.kind == kind]:
            self.remove(bid)

    def dismiss(self, banner_id: str) -> None:
        spec = self._items.get(banner_id)
        if spec is not None and not spec.dismissible:
            return
        self.dismissed.add(banner_id)
        if self._on_dismiss is not None:
            self._on_dismiss(banner_id)

    def active(self) -> list[BannerSpec]:
        """Non-dismissed banners, highest priority first, then oldest first."""
        items = [b for b in self._items.values() if b.id not in self.dismissed]
        return sorted(items, key=lambda b: (b.priority, self._order[b.id]))

    def visible(self) -> BannerSpec | None:
        items = self.active()
        return items[0] if items else None

    def hidden_count(self) -> int:
        return max(0, len(self.active()) - 1)

    def __len__(self) -> int:
        return len(self.active())


# ============================================================== readiness
_FAILING = (CheckStatus.NEEDS_ACTION, CheckStatus.ERROR)


@dataclass(frozen=True)
class ReadinessSummary:
    total: int = 0
    ready: int = 0
    checking: int = 0
    required_failing: tuple[str, ...] = ()
    recommended_failing: tuple[str, ...] = ()
    unsupported: tuple[str, ...] = ()
    known: bool = False  # False until the first readiness run produced results

    @property
    def attention(self) -> int:
        return len(self.required_failing) + len(self.recommended_failing)

    @property
    def blocking(self) -> bool:
        return bool(self.required_failing)

    def level(self) -> str:
        """Dock dot level: ok / warn / err / info (checking or unknown)."""
        if not self.known or self.checking:
            return "info"
        if self.required_failing:
            return "err"
        if self.recommended_failing:
            return "warn"
        return "ok"


def _groups(checks: Sequence[Check]) -> dict[str, CheckGroup]:
    out: dict[str, CheckGroup] = {}
    for c in checks:
        try:
            out[c.id] = CheckGroup(c.group)
        except (AttributeError, ValueError):
            continue
    return out


def summarize_readiness(
    results: Mapping[str, CheckResult],
    checks: Sequence[Check] = (),
) -> ReadinessSummary:
    """Count readiness results; checks without a known group count as required."""
    groups = _groups(checks)
    req: list[str] = []
    rec: list[str] = []
    unsup: list[str] = []
    ready = checking = 0
    for cid, res in results.items():
        group = groups.get(cid, CheckGroup.REQUIRED)
        if res.status is CheckStatus.READY:
            ready += 1
        elif res.status is CheckStatus.CHECKING:
            checking += 1
        elif res.status is CheckStatus.UNSUPPORTED:
            # informational (e.g. non-AMD GPU); never blocks PLAY
            unsup.append(cid)
        elif res.status in _FAILING:
            if group is CheckGroup.REQUIRED:
                req.append(cid)
            elif group is CheckGroup.RECOMMENDED:
                rec.append(cid)
    return ReadinessSummary(
        total=len(results),
        ready=ready,
        checking=checking,
        required_failing=tuple(req),
        recommended_failing=tuple(rec),
        unsupported=tuple(unsup),
        known=bool(results),
    )


# ================================================================== PLAY
class PlayVisual(str, Enum):
    """What the PLAY button shows (spec 4.1)."""

    PLAY = "play"
    FIX_AND_PLAY = "fix_and_play"
    STARTING = "starting"
    STOP = "stop"
    STOPPING = "stopping"


@dataclass(frozen=True)
class PlayDecision:
    visual: PlayVisual
    enabled: bool = True
    tooltip_key: str = ""  # i18n key explaining a disabled button
    tooltip_args: Mapping[str, Any] = field(default_factory=dict)
    fix_ids: tuple[str, ...] = ()  # safe fixes to run before launching

    @property
    def label_key(self) -> str:
        return f"play.button.{self.visual.value}"


def decide_play(
    state: ProcessState,
    results: Mapping[str, CheckResult],
    checks: Sequence[Check] = (),
    *,
    is_safe_fix: Callable[[str], bool] = lambda _fid: False,
    busy: bool = False,
) -> PlayDecision:
    """Map the process state and readiness to the PLAY button.

    * running states win (STARTING / STOP / STOPPING);
    * a failing *required* check whose fixes are all safe -> FIX & PLAY;
    * a failing required check without an automatic fix -> disabled PLAY
      with a tooltip naming the first blocker;
    * ``busy`` (a fix or install task runs) disables PLAY.
    """
    if state is ProcessState.STARTING:
        return PlayDecision(PlayVisual.STARTING, enabled=False)
    if state is ProcessState.RUNNING:
        return PlayDecision(PlayVisual.STOP)
    if state is ProcessState.STOPPING:
        return PlayDecision(PlayVisual.STOPPING, enabled=False)

    summary = summarize_readiness(results, checks)
    if busy:
        return PlayDecision(PlayVisual.PLAY, enabled=False, tooltip_key="play.tooltip.busy")
    if not summary.required_failing:
        return PlayDecision(PlayVisual.PLAY)

    fixes: list[str] = []
    for cid in summary.required_failing:
        res = results[cid]
        safe = [f for f in res.fix_ids if is_safe_fix(f)]
        if not safe:
            return PlayDecision(
                PlayVisual.PLAY,
                enabled=False,
                tooltip_key="play.tooltip.blocked",
                tooltip_args={"check": cid},
            )
        fixes.append(safe[0])
    return PlayDecision(
        PlayVisual.FIX_AND_PLAY,
        tooltip_key="play.tooltip.fix_and_play",
        tooltip_args={"count": len(fixes)},
        fix_ids=tuple(dict.fromkeys(fixes)),
    )


def readiness_sentence(
    summary: ReadinessSummary,
    *,
    engine_update: bool = False,
    running: bool = False,
) -> tuple[str, dict[str, Any]]:
    """i18n key + args for the hero / dock readiness sentence."""
    if running:
        return "play.ready.running", {}
    if not summary.known:
        return "play.ready.checking", {}
    if summary.checking:
        return "play.ready.checking", {}
    if summary.required_failing:
        return "play.ready.required", {"count": len(summary.required_failing)}
    if engine_update:
        return "play.ready.engine_update", {}
    if summary.recommended_failing:
        return "play.ready.recommended", {"count": len(summary.recommended_failing)}
    return "play.ready.ok", {}


# ================================================================= chips
#: Launch presets (spec 4.1): id -> (resolution, dynamic range).
PRESETS: Mapping[str, tuple[str, str]] = {
    "4k-hdr": ("4K", "HDR10"),
    "4k-sdr": ("4K", "SDR"),
    "1440p-hdr": ("1440p", "HDR10"),
    "custom": ("", ""),
    **{size: (size, "") for size in WIDE_SIZES},
}
DEFAULT_PRESET = "4k-hdr"

_TRUE = {"1", "true", "yes", "on"}


def _truthy(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in _TRUE


def _dig(tree: Mapping[str, Any], dotted: str, default: Any = None) -> Any:
    node: Any = tree
    for part in dotted.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return default
        node = node[part]
    return node


_CHIP_TEXT = {"play.chip.custom": "Custom", "play.chip.overlay": "FPS overlay"}


def launch_chips(
    config: Mapping[str, Any],
    engine_env: Mapping[str, str] | None = None,
    tr: Callable[[str], str] | None = None,
) -> list[str]:
    """Short chips for the dock / hero: ``4K · HDR10 · 60 FPS · Gamescope``.

    Reads ``preset``, ``fps_cap``, ``upscaler``, ``gamescope.enabled`` and
    ``mangohud.enabled`` from launcher.json and ``LARP_PERF_OVERLAY`` from the
    engine env. Unknown values are skipped, never invented.
    """
    env = engine_env or {}
    t = tr or _CHIP_TEXT.__getitem__
    chips: list[str] = []
    preset = str(config.get("active_preset") or config.get("preset") or DEFAULT_PRESET)
    res, rng = PRESETS.get(preset, ("", ""))
    if not res:
        res = env.get("LARP_RESOLUTION") or t("play.chip.custom")
    if not rng:
        rng = {"1": "HDR10", "0": "SDR"}.get(env.get("LARP_HDR", ""), "")
    chips.extend([res, rng])
    upscaler = _dig(config, "upscaler")
    if isinstance(upscaler, str) and upscaler:
        chips.append(upscaler)
    fps = _dig(config, "fps_cap")
    if isinstance(fps, (int, float)) and not isinstance(fps, bool) and fps > 0:
        chips.append(f"{int(fps)} FPS")
    if _truthy(_dig(config, "gamescope.enabled", False)):
        chips.append("Gamescope")
    if _truthy(_dig(config, "mangohud.enabled", False)) or _truthy(env.get("LARP_PERF_OVERLAY", "")):
        chips.append(t("play.chip.overlay"))
    return [c for c in chips if c]


# ============================================================ status bar
@dataclass(frozen=True)
class StatusSegment:
    text: str
    tone: str = ""  # "" (plain) or a status name drawn as a coloured dot
    tooltip: str = ""


def _gib(n: int | None) -> str:
    if not n:
        return ""
    gib = n / 1024**3
    return f"{gib:.0f} GB" if gib >= 1 else f"{n / 1024**2:.0f} MB"


def status_segments(
    hardware: HardwareInfo | None,
    proton: ProtonInstall | None,
    engine: EngineInfo | None,
    launcher_version: str,
) -> tuple[list[StatusSegment], list[StatusSegment]]:
    """(left, right) status-bar segments (spec 3.5)."""
    left: list[StatusSegment] = []
    gpu = hardware.gpu if hardware else None
    if gpu is not None:
        name = gpu.name or gpu.pci_id
        left.append(StatusSegment(name))
        vram = _gib(gpu.vram_bytes)
        if vram:
            left.append(StatusSegment(vram))
        if gpu.rebar is not None:
            left.append(StatusSegment("ReBAR on" if gpu.rebar else "ReBAR off", "ok" if gpu.rebar else "warn"))
    elif hardware is not None:
        left.append(StatusSegment("GPU ?", "muted"))
    if hardware is not None and hardware.mesa_version:
        left.append(StatusSegment(f"Mesa {hardware.mesa_version}"))
    if proton is not None:
        left.append(StatusSegment(proton.name))
    else:
        left.append(StatusSegment("Proton ?", "warn"))
    if hardware is not None:
        if hardware.ntsync_present and hardware.ntsync_rw:
            left.append(StatusSegment("ntsync", "ok"))
        elif hardware.ntsync_present:
            left.append(StatusSegment("ntsync", "warn"))
        else:
            left.append(StatusSegment("ntsync", "muted"))

    right: list[StatusSegment] = []
    if engine is not None and engine.mode is not EngineMode.NONE:
        ident = engine.tag or (engine.commit[:7] if engine.commit else "")
        right.append(StatusSegment(f"engine {ident}".strip()))
    else:
        right.append(StatusSegment("engine —", "warn"))
    right.append(StatusSegment(f"launcher {launcher_version}"))
    right.append(StatusSegment("F9 overlay"))
    return left, right


# =============================================================== logs
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_ERR_RE = re.compile(
    r"(\berr(or)?\b|\bfail(ed|ure)?\b|\bfatal\b|\bpanic|0x8000[0-9a-f]{4}|VK_ERROR_\w+|not found|"
    r"\bfixme:.*\bd3d12\b)",
    re.I,
)
_WARN_RE = re.compile(r"(\bwarn(ing)?\b|\bfixme\b|\bdeprecated\b)", re.I)
_PERF_RE = re.compile(r"(\bfps\b|frametime|\b1% low\b|\bperf\b|\bavg\b.*\bms\b)", re.I)
_LAUNCHER_RE = re.compile(r"^\s*(\[(radeonvi|launcher|rvl)\]|radeonvi-launcher:|>>>)", re.I)


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text).replace("\r", "")


def classify_log_line(text: str) -> str:
    """Log-view colour kind: launcher / err / warn / perf / default."""
    if _LAUNCHER_RE.search(text):
        return "launcher"
    if _ERR_RE.search(text):
        return "err"
    if _WARN_RE.search(text):
        return "warn"
    if _PERF_RE.search(text):
        return "perf"
    return "default"


# ================================================================ chart
def nice_ticks(lo: float, hi: float, target: int = 5) -> list[float]:
    """Round tick values covering [lo, hi] (Heckbert's nice numbers)."""
    if not (math.isfinite(lo) and math.isfinite(hi)):
        return [0.0, 1.0]
    if hi < lo:
        lo, hi = hi, lo
    if hi == lo:
        hi = lo + 1.0
    span = _nice(hi - lo, False)
    step = _nice(span / max(1, target - 1), True)
    start = math.floor(lo / step) * step
    stop = math.ceil(hi / step) * step
    ticks = []
    v = start
    while v <= stop + step * 0.5:
        ticks.append(round(v, 10))
        v += step
    return ticks


def _nice(x: float, rnd: bool) -> float:
    exp = math.floor(math.log10(x)) if x > 0 else 0
    f = x / 10**exp
    if rnd:
        nf = 1 if f < 1.5 else 2 if f < 3 else 5 if f < 7 else 10
    else:
        nf = 1 if f <= 1 else 2 if f <= 2 else 5 if f <= 5 else 10
    return nf * 10**exp


def percentile(values: Sequence[float], pct: float) -> float:
    """Linear-interpolated percentile (``pct`` in 0..100); NaN for no data."""
    data = sorted(v for v in values if math.isfinite(v))
    if not data:
        return math.nan
    if len(data) == 1:
        return data[0]
    k = (len(data) - 1) * max(0.0, min(100.0, pct)) / 100.0
    f = math.floor(k)
    c = min(len(data) - 1, f + 1)
    return data[f] + (data[c] - data[f]) * (k - f)


def low_fps(frametimes_ms: Sequence[float], pct: float = 1.0) -> float:
    """"1% low" FPS: 1000 / the (100 - pct)th percentile frame time."""
    ft = percentile(frametimes_ms, 100.0 - pct)
    return 1000.0 / ft if ft and math.isfinite(ft) and ft > 0 else math.nan


# ============================================================ formatting
def format_duration(seconds: float | None) -> str:
    """``1h 05m`` / ``12m 03s`` / ``42s``; ``—`` for unknown."""
    if seconds is None or not math.isfinite(seconds) or seconds < 0:
        return "—"
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}h {m:02d}m"
    if m:
        return f"{m}m {sec:02d}s"
    return f"{sec}s"


def format_bytes(n: int | float | None) -> str:
    if n is None or n < 0:
        return "—"
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    v = float(n)
    for unit in units:
        if v < 1024 or unit == units[-1]:
            return f"{v:.0f} {unit}" if unit == "B" else f"{v:.1f} {unit}"
        v /= 1024
    return f"{v:.1f} TiB"  # pragma: no cover


def release_bullets(body: str, limit: int = 5) -> list[str]:
    """First ``limit`` bullet lines of markdown release notes (``-``/``*``/``1.``)."""
    out: list[str] = []
    for raw in (body or "").splitlines():
        line = raw.strip()
        m = re.match(r"^(?:[-*+]|\d+[.)])\s+(.*)$", line)
        if not m:
            continue
        text = re.sub(r"\*\*|__|`", "", m.group(1)).strip()
        text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
        if text:
            out.append(text)
        if len(out) >= limit:
            break
    return out


__all__ = [
    "BANNER_PRIORITY",
    "DEFAULT_PRESET",
    "PRESETS",
    "BannerQueue",
    "BannerSpec",
    "PlayDecision",
    "PlayVisual",
    "ReadinessSummary",
    "StatusSegment",
    "classify_log_line",
    "decide_play",
    "format_bytes",
    "format_duration",
    "launch_chips",
    "low_fps",
    "nice_ticks",
    "percentile",
    "readiness_sentence",
    "release_bullets",
    "status_segments",
    "strip_ansi",
    "summarize_readiness",
]
