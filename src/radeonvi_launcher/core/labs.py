# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
#
# The run-record sanitizing, Markdown report and sanitized ZIP export are
# adapted from the RadeonVI launcher (https://github.com/Andbal23/RadeonVI,
# launcher/vodka_launcher.py: _sanitize_run_record, format_markdown_report,
# export_sanitized_zip), GPL-3.0, same author.
"""PortWatch Labs: lab history, benchmark runs, frame logs and evidence export.

* The engine's ``scripts/auto-bench.py`` records runs in
  ``$LARP_DATA_LINUX/lab_runs.json`` (newest first, 50 kept). The launcher
  only reads that file; ``VODKA_LAB_RECORD=0`` keeps a run out of it.
* Frame logs: MangoHud CSV (``frametime`` column, with MangoHud's system
  preamble), PresentMon/OCAT CSV (``MsBetweenPresents``) and CapFrameX JSON.
* PortWatch Lab (https://portwatch-vi.xyz/lab/) rules checked before export:
  a 4K output (3840x2160) rendered at 1440p (FSR/DLSS Quality, XeSS Ultra
  Quality), ray tracing declared on or off, no frame generation, a frame-time
  log of at least 300 frames and 60 s (PresentMon-style CSV), a 4K in-world
  screenshot, and 5+ minutes of play for full weight.
* :func:`frame_stats` reproduces the Lab's own ``frameStats`` numbers (same
  rounding) so what the launcher shows matches what the Lab computes.

Nothing here writes inside the engine data root or the save directory;
exports go to ``$XDG_STATE_HOME/radeonvi-launcher/labs-exports``.

No Qt imports.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import math
import os
import re
import signal
import struct
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from radeonvi_launcher import ENGINE_REPO, PORTWATCH_LAB_URL, __version__, hostenv
from radeonvi_launcher.core import logtail
from radeonvi_launcher.core.scrub import Scrubber
from radeonvi_launcher.core.types import CancelToken, Emit, ProcessState, TaskEvent, null_emit
from radeonvi_launcher.paths import Paths, utc_stamp

if TYPE_CHECKING:
    from radeonvi_launcher.core.services import Services

log = logging.getLogger("radeonvi_launcher.labs")

LAB_RUNS_NAME = "lab_runs.json"
ENGINE_REPO_URL = f"https://github.com/{ENGINE_REPO}"
BENCH_SCRIPT = "scripts/auto-bench.py"
GAME_APP_NAME = "vodka.exe"

# --------------------------------------------------------------- PortWatch rules
#: Mirrors LOG_RULE / EVIDENCE_SIZE of the PortWatch Lab (lab-hardware.js, lab-engine.js).
PW_MIN_FRAMES = 300
PW_MIN_SECONDS = 60.0
PW_MAX_FRAMES = 200_000
PW_FULL_WEIGHT_MINUTES = 5.0
PW_MAX_GENERATED = 0.01
PW_OUTPUT = (3840, 2160)
PW_RENDER = (2560, 1440)
PW_SIZE_MARGIN = 0.03
PW_MAX_AVG_FPS = 300.0
PW_SMOOTH_COV = 0.015
#: Upscaler settings that render 1440p for a 4K output (PortWatch UPSCALERS).
PW_UPSCALERS: Mapping[str, str] = MappingProxyType(
    {"fsr quality": "fsr", "dlss quality": "dlss", "xess ultra quality": "xess"}
)


@dataclass(frozen=True)
class LabPreset:
    id: str
    title_key: str
    res: str  # "--4k" | "--1440p"
    hdr: str  # "--hdr" | "--sdr"
    upscaler: str
    mode: str
    fg: str
    #: True when a run with this preset can be PortWatch evidence.
    portwatch: bool


#: auto-bench.py presets (same defaults as its ``preset_defaults`` table).
LAB_PRESETS: Mapping[str, LabPreset] = MappingProxyType(
    {
        "portwatch-rt": LabPreset("portwatch-rt", "labs.preset.portwatch_rt", "--4k", "--hdr", "fsr", "quality", "off", True),
        "4k-hdr-fg": LabPreset("4k-hdr-fg", "labs.preset.4k_hdr_fg", "--4k", "--hdr", "fsr", "balanced", "2x", False),
        "4k-hdr-balanced": LabPreset(
            "4k-hdr-balanced", "labs.preset.4k_hdr_balanced", "--4k", "--hdr", "fsr", "balanced", "off", False
        ),
        "1440p-hdr-quality": LabPreset(
            "1440p-hdr-quality", "labs.preset.1440p_hdr_quality", "--1440p", "--hdr", "fsr", "quality", "off", False
        ),
        "custom": LabPreset("custom", "labs.preset.custom", "--4k", "--hdr", "fsr", "balanced", "off", False),
    }
)
DEFAULT_LAB_PRESET = "portwatch-rt"
DEFAULT_FPS_CAP = 60
#: auto-bench.py phase lengths (s): static baseline, spin, and the evidence floor.
BENCH_SETTLE_SECS = 12
BENCH_SPIN_SECS = 20
BENCH_EVIDENCE_SECS = 70
BENCH_WARM_MAX_SECS = 60


class LabsError(Exception):
    """Labs action failed; ``key`` is an i18n key in the ``labs`` area."""

    def __init__(self, key: str, **args: Any) -> None:
        super().__init__(key)
        self.key = key
        self.args_map = dict(args)

    def message(self) -> str:
        from radeonvi_launcher.i18n import tr

        return tr(self.key, **self.args_map)


# =================================================================== history
def lab_runs_path(paths: Paths) -> Path:
    return paths.engine_data_root / LAB_RUNS_NAME


def load_runs(paths: Paths | None = None, *, path: Path | None = None) -> list[dict[str, Any]]:
    """Lab history, newest first. Unreadable/malformed files give ``[]``."""
    p = path or lab_runs_path(paths)  # type: ignore[arg-type]
    try:
        data = json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [r for r in data if isinstance(r, dict)]


def read_milestones(paths: Paths) -> dict[str, Any]:
    """The engine's progress file (read-only display)."""
    try:
        data = json.loads(paths.milestones_json.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _num(value: Any) -> float | None:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


@dataclass(frozen=True)
class RunSummary:
    """One row of the Labs master list."""

    id: str
    preset: str
    started_at: float | None
    resolution: str
    display: str
    upscaler: str
    frame_gen: str
    avg_fps: float | None
    p1_low_fps: float | None
    p01_low_fps: float | None
    ok: bool  # exit 0 and no critical errors
    has_frames: bool
    screenshots: int


def summarize(run: Mapping[str, Any]) -> RunSummary:
    cfg = run.get("settings_summary") or {}
    perf = run.get("performance") or {}
    stab = run.get("stability") or {}
    att = run.get("attachments") or {}
    exit_code = stab.get("exit_code", 0)
    crit = stab.get("critical_errors", 0)
    return RunSummary(
        id=str(run.get("id", "")),
        preset=str(run.get("preset", "custom")),
        started_at=_num(run.get("started_at")),
        resolution=str(cfg.get("resolution", "")),
        display=str(cfg.get("display", "")),
        upscaler=str(cfg.get("upscaler", "")),
        frame_gen=str(cfg.get("frame_gen", "Off")),
        avg_fps=_num(perf.get("avg_fps")),
        p1_low_fps=_num(perf.get("p1_low_fps")),
        p01_low_fps=_num(perf.get("p01_low_fps")),
        ok=(exit_code in (0, None)) and not crit,
        has_frames=bool((att.get("mangohud") or {}).get("path")),
        screenshots=len(att.get("screenshots") or []),
    )


# ================================================================ frame logs
class FrameLogError(ValueError):
    """Unusable frame-time file; ``key`` is an i18n key."""

    def __init__(self, key: str, **args: Any) -> None:
        super().__init__(key)
        self.key = key
        self.args_map = dict(args)


@dataclass(frozen=True)
class FrameLog:
    times_ms: tuple[float, ...]
    kinds: str = ""  # per frame: 'a' app, 'g' generated, '?' unknown ("" = all unknown)
    app: str = ""
    source: str = ""  # mangohud | presentmon | capframex

    @property
    def frames(self) -> int:
        return len(self.times_ms)


def _round2(v: float) -> float:
    return math.floor(v * 100 + 0.5) / 100


def _add_frame(times: list[float], kinds: list[str], value: Any, kind: str = "?") -> None:
    v = _num(value)
    if v is not None and 0 < v < 5000 and len(times) < PW_MAX_FRAMES:
        times.append(_round2(v))
        kinds.append(kind)


def parse_frame_log(text: str, file_name: str = "") -> FrameLog:
    """Parse MangoHud CSV, PresentMon/OCAT CSV or CapFrameX JSON frame times."""
    trimmed = text.strip().lstrip("﻿")
    times: list[float] = []
    kinds: list[str] = []
    app = ""
    if not trimmed:
        raise FrameLogError("labs.frames.error.empty")
    if trimmed.startswith("{"):
        try:
            data = json.loads(trimmed)
        except ValueError:
            raise FrameLogError("labs.frames.error.format") from None
        runs = data.get("Runs") or []
        run = (runs[0].get("CaptureData") if runs and isinstance(runs[0], dict) else None) or data.get("CaptureData") or {}
        for v in run.get("MsBetweenPresents") or run.get("FrameTimes") or []:
            _add_frame(times, kinds, v)
        info = data.get("Info") or {}
        app = str(info.get("ProcessName") or info.get("GameName") or "")
        source = "capframex"
    else:
        rows = list(csv.reader(io.StringIO(trimmed)))
        header_idx = None
        col = app_col = type_col = -1
        source = ""
        for i, row in enumerate(rows[:64]):
            head = [h.strip() for h in row]
            for name in ("MsBetweenPresents", "FrameTime", "MsBetweenDisplayChange", "msBetweenPresents"):
                if name in head:
                    col, source = head.index(name), "presentmon"
                    break
            else:
                if "frametime" in head:  # MangoHud: lower-case header after a system preamble
                    col, source = head.index("frametime"), "mangohud"
            if col >= 0:
                header_idx = i
                lowered = [h.lower() for h in head]
                app_col = next((j for j, h in enumerate(lowered) if h in ("application", "processname")), -1)
                type_col = lowered.index("frametype") if "frametype" in lowered else -1
                break
        if header_idx is None:
            raise FrameLogError("labs.frames.error.no_column")
        for row in rows[header_idx + 1 :]:
            if col >= len(row):
                continue
            kind = "?"
            if type_col >= 0 and type_col < len(row):
                t = row[type_col].strip()
                kind = "?" if not t else ("a" if t.lower() in ("application", "notset", "unspecified") else "g")
            _add_frame(times, kinds, row[col].strip(), kind)
            if not app and 0 <= app_col < len(row) and row[app_col].strip():
                app = row[app_col].strip()
    if len(times) < PW_MIN_FRAMES:
        raise FrameLogError("labs.frames.error.too_few", min=PW_MIN_FRAMES, frames=len(times))
    kind_str = "".join(kinds)
    if set(kind_str) <= {"?"}:
        kind_str = ""
    return FrameLog(tuple(times), kind_str, app or file_name, source)


def load_frame_log(path: os.PathLike[str] | str) -> FrameLog:
    p = Path(path)
    try:
        text = p.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        raise FrameLogError("labs.frames.error.unreadable") from None
    return parse_frame_log(text, p.name)


def _js_round1(v: float) -> float:
    """``Math.round(v * 10) / 10`` (JavaScript rounds .5 up)."""
    return math.floor(v * 10 + 0.5) / 10


def frame_stats(times: Sequence[float], kinds: str = "") -> dict[str, Any] | None:
    """The PortWatch Lab's ``frameStats`` plus a 0.1% low.

    ``frames``, ``seconds``, ``avg``, ``low1`` (1% low fps), ``cov`` (spread of
    frame times) and ``generated`` (share of generated frames) use the Lab's
    exact formulas and rounding; ``low01`` is the 0.1% low.
    """
    n = len(times)
    if not n:
        return None
    total = float(sum(times))
    if total <= 0:
        return None
    ordered = sorted(times, reverse=True)
    worst = ordered[: max(1, n // 100)]
    worst01 = ordered[: max(1, n // 1000)]
    mean = total / n
    sd = math.sqrt(sum((t - mean) ** 2 for t in times) / n)
    said = sum(1 for k in kinds if k in "ag")
    made = kinds.count("g")
    return {
        "frames": n,
        "seconds": math.floor(total / 100 + 0.5) / 10,
        "avg": _js_round1(1000 * n / total),
        "low1": _js_round1(1000 * len(worst) / sum(worst)),
        "low01": _js_round1(1000 * len(worst01) / sum(worst01)),
        "cov": math.floor((sd / mean) * 1000 + 0.5) / 1000 if mean else 0.0,
        "generated": math.floor((made / said) * 1000 + 0.5) / 1000 if said else 0.0,
    }


def presentmon_csv(frames: FrameLog, *, app: str = GAME_APP_NAME, process_id: int = 0) -> str:
    """PresentMon-style CSV the PortWatch Lab reads (``MsBetweenPresents``)."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["Application", "ProcessID", "TimeInSeconds", "MsBetweenPresents"])
    elapsed = 0.0
    for ms in frames.times_ms:
        elapsed += ms / 1000.0
        writer.writerow([app, process_id, f"{elapsed:.6f}", f"{ms:.2f}"])
    return out.getvalue()


# =============================================================== screenshots
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def png_size(path: os.PathLike[str] | str) -> tuple[int, int] | None:
    try:
        with open(path, "rb") as fh:
            head = fh.read(24)
    except OSError:
        return None
    if len(head) < 24 or head[:8] != PNG_MAGIC or head[12:16] != b"IHDR":
        return None
    w, h = struct.unpack(">II", head[16:24])
    return int(w), int(h)


def evidence_size_ok(width: int, height: int) -> bool:
    w, h = PW_OUTPUT
    return abs(width - w) <= w * PW_SIZE_MARGIN and abs(height - h) <= h * PW_SIZE_MARGIN


# ============================================================ PortWatch check
@dataclass(frozen=True)
class Issue:
    key: str  # i18n key, labs.pw.*
    hard: bool
    args: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PortWatchCheck:
    ok: bool  # no hard issue: usable as PortWatch evidence
    full_weight: bool  # ok and >= 5 minutes of play
    issues: tuple[Issue, ...]
    rt: str | None  # "on" | "off" | None (not declared)
    minutes: float | None
    stats: Mapping[str, Any] | None
    screenshots_4k: int

    @property
    def hard_issues(self) -> tuple[Issue, ...]:
        return tuple(i for i in self.issues if i.hard)


def rt_mode(run: Mapping[str, Any]) -> str | None:
    """Declared ray tracing: ``on``/``off`` or None when not stated."""
    raw = run.get("rt")
    if raw is None:
        raw = (run.get("settings_summary") or {}).get("ray_tracing")
    if isinstance(raw, bool):
        return "on" if raw else "off"
    text = str(raw or "").strip().lower()
    if text in ("on", "hw-rt", "rt", "hardware", "hw rt", "yes", "true", "1"):
        return "on"
    if text in ("off", "none", "no", "disabled", "false", "0"):
        return "off"
    return None


def _minutes(run: Mapping[str, Any]) -> float | None:
    perf = run.get("performance") or {}
    secs = _num(perf.get("session_duration_secs"))
    if secs is None:
        start, end = _num(run.get("started_at")), _num(run.get("ended_at"))
        if start is not None and end is not None and end >= start:
            secs = end - start
    if secs is None:
        secs = _num(run.get("minutes_played"))
        return secs
    return round(secs / 60.0, 2)


def check_portwatch(
    run: Mapping[str, Any],
    frames: FrameLog | None,
    screenshots: Iterable[os.PathLike[str] | str] = (),
) -> PortWatchCheck:
    """Check a run against the PortWatch Lab report rules (hard = refused)."""
    issues: list[Issue] = []
    cfg = run.get("settings_summary") or {}

    res = str(cfg.get("resolution", "")).lower()
    if not ("3840" in res and "2160" in res) and not res.startswith("4k"):
        issues.append(Issue("labs.pw.output_4k", True))
    upscaler = re.sub(r"\s+", " ", str(cfg.get("upscaler", "")).strip().lower())
    if upscaler not in PW_UPSCALERS:
        issues.append(Issue("labs.pw.upscaler", True, {"value": cfg.get("upscaler", "?")}))
    fg = str(cfg.get("frame_gen", "Off")).strip().lower()
    if fg not in ("off", "none", ""):
        issues.append(Issue("labs.pw.frame_gen", True))
    rt = rt_mode(run)
    if rt is None:
        issues.append(Issue("labs.pw.rt_undeclared", True))

    stats = frame_stats(frames.times_ms, frames.kinds) if frames is not None else None
    if stats is None:
        issues.append(Issue("labs.pw.no_frame_log", True))
    else:
        if stats["frames"] < PW_MIN_FRAMES:
            issues.append(Issue("labs.pw.too_few_frames", True, {"frames": stats["frames"], "min": PW_MIN_FRAMES}))
        if stats["seconds"] < PW_MIN_SECONDS:
            issues.append(Issue("labs.pw.too_short", True, {"seconds": stats["seconds"], "min": int(PW_MIN_SECONDS)}))
        if stats["generated"] > PW_MAX_GENERATED:
            issues.append(Issue("labs.pw.generated_frames", True))
        if not 0 < stats["avg"] <= PW_MAX_AVG_FPS:
            issues.append(Issue("labs.pw.avg_range", True, {"avg": stats["avg"]}))
        if stats["cov"] < PW_SMOOTH_COV:
            issues.append(Issue("labs.pw.too_smooth", False))

    shots_4k = 0
    for shot in screenshots:
        size = png_size(shot)
        if size is not None and evidence_size_ok(*size):
            shots_4k += 1
    if not shots_4k:
        issues.append(Issue("labs.pw.no_screenshot", True))

    minutes = _minutes(run)
    if minutes is not None and minutes < PW_FULL_WEIGHT_MINUTES:
        issues.append(Issue("labs.pw.short_play", False, {"minutes": minutes, "min": int(PW_FULL_WEIGHT_MINUTES)}))

    ok = not any(i.hard for i in issues)
    full = ok and minutes is not None and minutes >= PW_FULL_WEIGHT_MINUTES
    return PortWatchCheck(ok, full, tuple(issues), rt, minutes, stats, shots_4k)


# =================================================================== reports
def _attachment_paths(run: Mapping[str, Any]) -> tuple[list[Path], Path | None, Path | None]:
    att = run.get("attachments") or {}
    shots = [Path(str(s)) for s in att.get("screenshots") or [] if s]
    mango = att.get("mangohud") or {}
    frames = Path(str(mango["path"])) if mango.get("path") else None
    log_raw = run.get("log_path") or ""
    log_path = Path(str(log_raw)) if log_raw else None
    return shots, frames, log_path


def frames_for(run: Mapping[str, Any]) -> FrameLog | None:
    """Frame log attached to a run (MangoHud CSV), or None."""
    _shots, frames, _log = _attachment_paths(run)
    if frames is None or not frames.is_file():
        return None
    try:
        return load_frame_log(frames)
    except FrameLogError:
        return None


def format_markdown(run: Mapping[str, Any], *, check: PortWatchCheck | None = None) -> str:
    """Markdown summary for Discord/GitHub (already-scrubbed ``run`` expected)."""
    hw = run.get("hardware") or {}
    cfg = run.get("settings_summary") or {}
    perf = run.get("performance") or {}
    stab = run.get("stability") or {}
    static = perf.get("static") or {}
    spin = perf.get("spin") or {}
    repo_url = run.get("repo_url") or ENGINE_REPO_URL
    commit = run.get("git_commit", "")
    repo = f"[{repo_url}]({repo_url})" + (f" (`{commit}`)" if commit else "")
    stack = [
        p
        for p in (
            hw.get("driver"),
            hw.get("kernel") and f"Kernel {hw['kernel']}",
            hw.get("proton"),
            hw.get("vkd3d") and f"vkd3d {hw['vkd3d']}",
            hw.get("display_session"),
        )
        if p
    ]
    rt = rt_mode(run)
    lines = [
        f"### RadeonVI (Linux + AMD) PortWatch Lab report (`{run.get('id', 'unknown')}`)",
        f"- **Preset:** `{run.get('preset', 'custom')}` | **Build:** `{run.get('layer_version', 'unknown')}` | **Repo:** {repo}",
        f"- **Hardware:** {hw.get('gpu', 'AMD GPU')} ({hw.get('vram_gb', '?')} GB VRAM) | {hw.get('cpu', 'CPU')} | "
        f"{hw.get('ram_gb', '?')} GB RAM | {hw.get('os', 'Linux')}",
    ]
    if stack:
        lines.append(f"- **Linux stack:** {' | '.join(str(s) for s in stack)}")
    lines.append(
        f"- **Settings:** {cfg.get('resolution', '?')} | {cfg.get('display', '?')} | {cfg.get('upscaler', '?')} | "
        f"FG: {cfg.get('frame_gen', 'Off')} | RT: {rt or 'not declared'}"
    )
    lines.append(
        f"- **Performance:** **{perf.get('avg_fps', '?')} avg FPS** | **1% low: {perf.get('p1_low_fps', '?')} FPS** | "
        f"**0.1% low: {perf.get('p01_low_fps', '?')} FPS** | avg frame: {perf.get('avg_frametime_ms', '?')} ms"
    )
    mango = (run.get("attachments") or {}).get("mangohud") or {}
    if mango:
        lines.append(f"- **Frame log:** {mango.get('frames', '?')} frames over {mango.get('duration_secs', '?')} s in the world")
    if static:
        lines.append(
            f"- **Static baseline:** {static.get('avg_fps', '?')} avg FPS (1% low {static.get('p1_low_fps', '?')}, "
            f"0.1% low {static.get('p01_low_fps', '?')}, median present {static.get('median_present_ms', '?')} ms)"
        )
    if spin:
        lines.append(
            f"- **360° camera spin:** {spin.get('avg_fps', '?')} avg FPS (1% low {spin.get('p1_low_fps', '?')}, "
            f"0.1% low {spin.get('p01_low_fps', '?')}, p99 present {spin.get('p99_present_ms', '?')} ms)"
        )
    lines.append(
        f"- **Stability:** exit `{stab.get('exit_code', 0)}` | critical errors `{stab.get('critical_errors', 0)}` | "
        f"untranslated shaders `{stab.get('untranslated_shaders', 0)}` | quad-mask missing `{stab.get('quad_mask_missing', 0)}`"
    )
    if check is not None:
        s = check.stats or {}
        verdict = "meets the Lab rules" if check.ok else "does NOT meet the Lab rules"
        weight = "full weight" if check.full_weight else "reduced weight (under 5 min)" if check.ok else ""
        lines.append(
            f"- **PortWatch evidence:** {verdict}"
            + (f", {weight}" if weight else "")
            + (f" | log: {s.get('frames', '?')} frames over {s.get('seconds', '?')} s, "
               f"avg {s.get('avg', '?')} fps, 1% low {s.get('low1', '?')} fps" if s else "")
            + f" | 4K screenshots: {check.screenshots_4k}"
        )
    lines.append(
        "- **Rule:** 4K output (3840x2160) rendered at 1440p (FSR Quality), ray tracing declared, "
        f"no frame generation. Lab: {PORTWATCH_LAB_URL}"
    )
    return "\n".join(lines) + "\n"


def sanitize_run(
    run: Mapping[str, Any],
    scrubber: Scrubber,
    *,
    has_log: bool,
    shot_names: Sequence[str] | None = None,
    has_frames: bool = False,
) -> dict[str, Any]:
    """Scrubbed copy of a run record with attachment paths made archive-relative."""
    clean: dict[str, Any] = scrubber.obj(dict(run))
    clean["log_path"] = "play.log" if has_log else ""
    att = clean.setdefault("attachments", {})
    if shot_names is not None:
        att["screenshots"] = [f"screenshots/{n}" for n in shot_names]
        att["has_4k_evidence"] = bool(shot_names)
    elif isinstance(att.get("screenshots"), list):
        att["screenshots"] = [f"screenshots/{Path(str(s)).name}" for s in att["screenshots"]]
    mango = att.get("mangohud")
    if isinstance(mango, dict):
        mango["path"] = "mangohud-frames.csv" if has_frames else ""
    clean.setdefault("repo_url", ENGINE_REPO_URL)
    clean["exported_by"] = f"RadeonVI Launcher {__version__}"
    return clean


_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")
MAX_LOG_EXPORT_BYTES = 32 * 1024 * 1024


def _read_text_tail(path: Path, max_bytes: int) -> str:
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            return fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


@dataclass(frozen=True)
class ExportResult:
    path: Path
    check: PortWatchCheck
    files: tuple[str, ...]


def export_zip(
    run: Mapping[str, Any],
    dest_dir: os.PathLike[str] | str,
    *,
    scrubber: Scrubber,
    paths: Paths | None = None,
    when: datetime | None = None,
) -> ExportResult:
    """Sanitized evidence ZIP: lab_run.json, report.md, portwatch.json, play.log,
    mangohud-frames.csv, presentmon-frames.csv and screenshots/."""
    dest = Path(dest_dir)
    if paths is not None:
        paths.assert_writable(dest)
    dest.mkdir(parents=True, exist_ok=True)
    run_id = _SAFE_ID_RE.sub("-", str(run.get("id") or f"lab-{utc_stamp(when)}")).strip("-") or "lab"
    zip_path = dest / f"radeonvi-{run_id}.zip"
    if paths is not None:
        paths.assert_writable(zip_path)

    shots, frames_path, log_path = _attachment_paths(run)
    valid_shots = [s for s in shots if s.is_file() and png_size(s) is not None]
    frames = None
    frames_text = ""
    if frames_path is not None and frames_path.is_file():
        frames_text = _read_text_tail(frames_path, 64 * 1024 * 1024)
        try:
            frames = parse_frame_log(frames_text, frames_path.name)
        except FrameLogError:
            frames = None
    log_text = scrubber.text(_read_text_tail(log_path, MAX_LOG_EXPORT_BYTES)) if log_path and log_path.is_file() else ""
    check = check_portwatch(run, frames, valid_shots)

    names = [_unique_name(s.name, i) for i, s in enumerate(valid_shots)]
    clean = sanitize_run(run, scrubber, has_log=bool(log_text), shot_names=names, has_frames=bool(frames_text))
    pw = {
        "lab": PORTWATCH_LAB_URL,
        "ok": check.ok,
        "full_weight": check.full_weight,
        "rt": check.rt,
        "frame_generation": "none",
        "upscaler": PW_UPSCALERS.get(re.sub(r"\s+", " ", str((run.get("settings_summary") or {}).get("upscaler", "")).lower()), ""),
        "output": "3840x2160",
        "render": "2560x1440",
        "minutes": check.minutes,
        "log": check.stats,
        "screenshots_4k": check.screenshots_4k,
        "issues": [{"key": i.key, "hard": i.hard, "args": dict(i.args)} for i in check.issues],
    }
    files: list[str] = []
    tmp = zip_path.with_name(zip_path.name + ".part")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("lab_run.json", json.dumps(clean, indent=2, ensure_ascii=False))
        zf.writestr("report.md", format_markdown(clean, check=check))
        zf.writestr("portwatch.json", json.dumps(pw, indent=2))
        files += ["lab_run.json", "report.md", "portwatch.json"]
        if log_text:
            zf.writestr("play.log", log_text)
            files.append("play.log")
        if frames_text:
            zf.writestr("mangohud-frames.csv", scrubber.text(frames_text))
            files.append("mangohud-frames.csv")
        if frames is not None:
            zf.writestr("presentmon-frames.csv", presentmon_csv(frames))
            files.append("presentmon-frames.csv")
        for src, name in zip(valid_shots, names):
            zf.write(src, arcname=f"screenshots/{name}")
            files.append(f"screenshots/{name}")
    os.replace(tmp, zip_path)
    return ExportResult(zip_path, check, tuple(files))


def _unique_name(name: str, index: int) -> str:
    safe = _SAFE_ID_RE.sub("-", name) or f"shot-{index}.png"
    return f"{index:02d}-{safe}"


def upload(
    run: Mapping[str, Any],
    url: str,
    *,
    scrubber: Scrubber,
    opener: Callable[..., Any] | None = None,
    timeout: float = 10.0,
) -> int:
    """POST the sanitized run JSON to a custom endpoint (explicit user action).

    Only ``https://`` URLs (or ``http://localhost``) are accepted. Returns the
    HTTP status; raises :class:`LabsError` on failure.
    """
    parsed = urllib.parse.urlparse(url.strip())
    local = parsed.hostname in ("localhost", "127.0.0.1", "::1")
    if parsed.scheme not in ("https", "http") or (parsed.scheme == "http" and not local) or not parsed.hostname:
        raise LabsError("labs.upload.error.url")
    frames = frames_for(run)
    shots, _f, _l = _attachment_paths(run)
    check = check_portwatch(run, frames, [s for s in shots if s.is_file()])
    payload = sanitize_run(run, scrubber, has_log=False, has_frames=False)
    payload["portwatch"] = {"ok": check.ok, "rt": check.rt, "log": check.stats}
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url.strip(),
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": f"RadeonVI-Launcher/{__version__}"},
        method="POST",
    )
    if opener is None:
        context = None
        try:
            from radeonvi_launcher.core import certs  # owner B

            make = getattr(certs, "ssl_context", None) or getattr(certs, "create_default_context", None)
            context = make() if callable(make) else None
        except Exception:  # noqa: BLE001
            context = None

        def opener(r: urllib.request.Request, timeout: float) -> Any:  # noqa: F811
            return urllib.request.urlopen(r, timeout=timeout, context=context)

    try:
        with opener(req, timeout=timeout) as resp:
            return int(getattr(resp, "status", 200))
    except Exception as exc:  # noqa: BLE001
        raise LabsError("labs.upload.error.failed", reason=str(getattr(exc, "reason", exc))) from exc


# ===================================================================== bench
def estimate_duration_secs(preset: str, *, portwatch_evidence: bool = False) -> tuple[int, int]:
    """(measured window, typical total once shaders are warm) in seconds."""
    settle = BENCH_SETTLE_SECS
    if portwatch_evidence:
        settle = max(settle, BENCH_EVIDENCE_SECS - BENCH_SPIN_SECS)
    measured = settle + BENCH_SPIN_SECS
    return measured, measured + BENCH_WARM_MAX_SECS + 90


@dataclass(frozen=True)
class BenchSpec:
    argv: tuple[str, ...]
    env: Mapping[str, str]
    cwd: Path
    log_path: Path  # bench driver output (Console "Bench")
    game_log_path: Path  # game log passed to auto-bench --log (Console "Game")
    report_path: Path
    preset: str
    record: bool
    env_overlay: Mapping[str, str] = field(default_factory=dict)


def bench_args(
    engine_root: Path,
    preset: str,
    *,
    game_log: Path,
    report_path: Path,
    capture_screenshots: bool = False,
    portwatch_evidence: bool = False,
    fps_cap: int = DEFAULT_FPS_CAP,
) -> list[str]:
    """Script + arguments for auto-bench.py (without the interpreter)."""
    if preset not in LAB_PRESETS:
        raise LabsError("labs.bench.error.preset", preset=preset)
    if portwatch_evidence and not LAB_PRESETS[preset].portwatch:
        raise LabsError("labs.bench.error.evidence_preset", preset=preset)
    if not 1 <= int(fps_cap) <= 1000:
        raise LabsError("labs.bench.error.fps_cap")
    args = [
        str(engine_root / BENCH_SCRIPT),
        "--preset",
        preset,
        "--fps-cap",
        str(int(fps_cap)),
        "--log",
        str(game_log),
        "--report",
        str(report_path),
    ]
    if capture_screenshots:
        args.append("--capture-screenshots")
    if portwatch_evidence:
        args.append("--portwatch-evidence")
    return args


class LabsService:
    """``Services.get("labs")``: history, bench runs and exports."""

    def __init__(self, services: Services | None, *, paths: Paths | None = None) -> None:
        self._services = services
        self.paths = paths or (services.paths if services is not None else Paths.from_env())
        self._lock = threading.Lock()
        self._bench: subprocess.Popen[bytes] | None = None

    # ------------------------------------------------------------ history
    @property
    def runs_path(self) -> Path:
        return lab_runs_path(self.paths)

    def runs(self) -> list[dict[str, Any]]:
        return load_runs(self.paths)

    def summaries(self) -> list[RunSummary]:
        return [summarize(r) for r in self.runs()]

    def run(self, run_id: str) -> dict[str, Any] | None:
        return next((r for r in self.runs() if str(r.get("id")) == run_id), None)

    def milestones(self) -> dict[str, Any]:
        return read_milestones(self.paths)

    def presets(self) -> tuple[LabPreset, ...]:
        return tuple(LAB_PRESETS.values())

    def frames(self, run: Mapping[str, Any]) -> FrameLog | None:
        return frames_for(run)

    def check(self, run: Mapping[str, Any]) -> PortWatchCheck:
        shots, _f, _l = _attachment_paths(run)
        return check_portwatch(run, frames_for(run), [s for s in shots if s.is_file()])

    # ------------------------------------------------------------ exports
    def scrubber(self) -> Scrubber:
        private: dict[str, str] = {}
        if self._services is not None:
            game_dir = self._services.config.get("paths.game_dir", "")
            if game_dir:
                private[str(game_dir)] = "[GAME_DIR]"
        return Scrubber.for_host(home=self.paths.home, private_paths=private)

    def markdown(self, run: Mapping[str, Any]) -> str:
        sc = self.scrubber()
        return format_markdown(sanitize_run(run, sc, has_log=False), check=self.check(run))

    def export(self, run: Mapping[str, Any], dest_dir: Path | None = None) -> ExportResult:
        return export_zip(run, dest_dir or self.paths.labs_exports_dir, scrubber=self.scrubber(), paths=self.paths)

    def upload(self, run: Mapping[str, Any], url: str | None = None) -> int:
        target = url
        if not target and self._services is not None:
            target = self._services.config.engine_env().get("LABS_UPLOAD_URL", "")
        if not target:
            raise LabsError("labs.upload.error.no_url")
        return upload(run, target, scrubber=self.scrubber())

    # -------------------------------------------------------------- bench
    def build_bench(
        self,
        preset: str = DEFAULT_LAB_PRESET,
        *,
        record: bool = True,
        capture_screenshots: bool = False,
        portwatch_evidence: bool = False,
        fps_cap: int = DEFAULT_FPS_CAP,
        when: datetime | None = None,
        base_env: Mapping[str, str] | None = None,
    ) -> BenchSpec:
        """Resolve a benchmark run (raises LabsError / launch.LaunchError)."""
        from radeonvi_launcher.core import launch, pyrunner

        if self._services is None:
            raise RuntimeError("LabsService.build_bench needs Services")
        # Same exported env as PLAY (GAME_DIR, PROTON_DIR, VODKA_EXE, ...).
        lspec = launch.build_spec(
            self._services,
            launch.LaunchOptions(preset="custom", hud=False, gamescope=False, when=when),
            base_env=base_env,
        )
        root = lspec.cwd
        script = root / BENCH_SCRIPT
        if not script.is_file():
            raise LabsError("labs.bench.error.no_script")
        stamp = utc_stamp(when)
        report = self.paths.state_dir / "labs" / f"bench-{stamp}.json"
        args = bench_args(
            root,
            preset,
            game_log=lspec.log_path,
            report_path=report,
            capture_screenshots=capture_screenshots,
            portwatch_evidence=portwatch_evidence,
            fps_cap=fps_cap,
        )
        py = pyrunner.choose_python(env=base_env)
        overlay = dict(lspec.env_overlay)
        overrides: dict[str, str | None] = {}
        if preset == "portwatch-rt":
            overlay.pop("RADEONVI_UPSCALER_SCALE", None)
            overrides["RADEONVI_UPSCALER_SCALE"] = None
        if not record:
            overrides["VODKA_LAB_RECORD"] = "0"
        env = hostenv.child_env(overlay, overrides, base=os.environ if base_env is None else base_env)
        shown = dict(overlay)
        shown.update({k: v for k, v in overrides.items() if v is not None})
        return BenchSpec(
            argv=(*py.argv, *args),
            env=env,
            cwd=root,
            log_path=self.paths.bench_log(when),
            game_log_path=lspec.log_path,
            report_path=report,
            preset=preset,
            record=record,
            env_overlay=shown,
        )

    def bench_running(self) -> bool:
        proc = self._bench
        return proc is not None and proc.poll() is None

    def run_bench(
        self,
        spec: BenchSpec,
        *,
        emit: Emit = null_emit,
        cancel: CancelToken | None = None,
        echo: Callable[[str], None] | None = None,
    ) -> int:
        """Run auto-bench.py to completion; streams lines; returns its exit code."""
        cancel = cancel or CancelToken()
        if self._services is not None:
            state = self._services.launcher.poll()
            if state is not ProcessState.IDLE:
                raise LabsError("labs.bench.error.game_running")
        with self._lock:
            if self.bench_running():
                raise LabsError("labs.bench.error.busy")
            for p in (spec.log_path, spec.report_path, spec.game_log_path):
                self.paths.assert_writable(p)
                p.parent.mkdir(parents=True, exist_ok=True)
            emit(TaskEvent.of_stage("labs.bench.stage.starting", task="bench"))
            proc = subprocess.Popen(
                list(spec.argv),
                cwd=str(spec.cwd),
                env=dict(spec.env),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            self._bench = proc
        logtail.point_latest(self.paths, spec.game_log_path)
        watcher = threading.Thread(target=self._watch_cancel, args=(proc, cancel), daemon=True)
        watcher.start()
        flt = logtail.LogFilter()
        assert proc.stdout is not None
        with open(spec.log_path, "a", encoding="utf-8") as out:
            while True:
                chunk = proc.stdout.read1(65536) if hasattr(proc.stdout, "read1") else proc.stdout.read(65536)
                if not chunk:
                    break
                for line in flt.feed(chunk):
                    self._bench_line(out, line, emit, echo)
            for line in flt.flush():
                self._bench_line(out, line, emit, echo)
        code = proc.wait()
        with self._lock:
            self._bench = None
        logtail.prune_logs(self.paths, logtail.LogSource.BENCH)
        report = None
        try:
            report = json.loads(spec.report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            report = None
        data = {"exit_code": code, "cancelled": cancel.cancelled, "report": report, "preset": spec.preset}
        if cancel.cancelled:
            emit(TaskEvent.of_error("labs.bench.cancelled", task="bench", data=data))
        elif code == 0:
            emit(TaskEvent.of_done(task="bench", data=data))
        else:
            emit(TaskEvent.of_error("labs.bench.failed", task="bench", data=data))
        return code

    @staticmethod
    def _bench_line(out: io.TextIOBase, line: str, emit: Emit, echo: Callable[[str], None] | None) -> None:
        out.write(line + "\n")
        out.flush()
        if echo is not None:
            echo(line)
        try:
            emit(TaskEvent.of_line(line, stream="stdout", task="bench"))
        except Exception:  # noqa: BLE001
            pass

    def _watch_cancel(self, proc: subprocess.Popen[bytes], cancel: CancelToken) -> None:
        while proc.poll() is None:
            if cancel.wait(0.25):
                self._abort(proc)
                return

    @staticmethod
    def _abort(proc: subprocess.Popen[bytes]) -> None:
        """SIGTERM auto-bench (its cleanup stops the game), SIGKILL the tree after 10 s."""
        from radeonvi_launcher.core import process as proc_mod

        tree = proc_mod.process_tree(proc.pid)
        try:
            proc.send_signal(signal.SIGTERM)
        except OSError:
            pass
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and proc.poll() is None:
            time.sleep(0.1)
        left = proc_mod.alive_members(tree)
        if left:
            proc_mod.signal_process_tree(left, signal.SIGKILL)

    def abort(self) -> None:
        proc = self._bench
        if proc is not None and proc.poll() is None:
            self._abort(proc)


def create_service(services: Services) -> LabsService:
    return LabsService(services)


__all__ = [
    "DEFAULT_FPS_CAP",
    "DEFAULT_LAB_PRESET",
    "LAB_PRESETS",
    "PW_MIN_FRAMES",
    "PW_MIN_SECONDS",
    "BenchSpec",
    "ExportResult",
    "FrameLog",
    "FrameLogError",
    "Issue",
    "LabPreset",
    "LabsError",
    "LabsService",
    "PortWatchCheck",
    "RunSummary",
    "bench_args",
    "check_portwatch",
    "create_service",
    "estimate_duration_secs",
    "evidence_size_ok",
    "export_zip",
    "format_markdown",
    "frame_stats",
    "frames_for",
    "lab_runs_path",
    "load_frame_log",
    "load_runs",
    "parse_frame_log",
    "png_size",
    "presentmon_csv",
    "read_milestones",
    "rt_mode",
    "sanitize_run",
    "summarize",
    "upload",
]
