# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Log doctor: known log patterns -> plain-English diagnosis + readiness fix.

Used by the Console page's Doctor strip, the Last session card and the
diagnostics summary. Each :class:`Rule` names the readiness check to open
(``check_id``) and the :class:`~radeonvi_launcher.core.types.Fix` that
resolves it (``fix_id``, may be empty). Texts are i18n keys under
``setup.doctor.<rule>.{title,detail}``.

Patterns come from the engine's own messages (``scripts/run-linux.sh`` and
``crates/larp-gpu``). No Qt imports.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass

SEVERITY_ORDER = {"error": 0, "warn": 1, "info": 2}
SAMPLE_CHARS = 300
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


@dataclass(frozen=True)
class Rule:
    id: str
    pattern: re.Pattern[str]
    severity: str = "error"  # error | warn | info
    check_id: str = ""  # readiness row to open
    fix_id: str = ""  # Fix that resolves it ("" = guidance only)
    action: str = ""  # UI action: "report", "open_recommendations", "open_page:<id>"

    @property
    def title_key(self) -> str:
        return f"setup.doctor.{self.id}.title"

    @property
    def detail_key(self) -> str:
        return f"setup.doctor.{self.id}.detail"


@dataclass(frozen=True)
class Diagnosis:
    rule_id: str
    severity: str
    title_key: str
    detail_key: str
    check_id: str = ""
    fix_id: str = ""
    action: str = ""
    first_line: int = 0  # 1-based line number of the first match
    count: int = 0
    sample: str = ""  # first matching line, ANSI-stripped and truncated


def _r(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


RULES: tuple[Rule, ...] = (
    Rule(
        "no_d3d12_device",
        _r(r"no (?:host )?D3D12 device|0x80004002|Unknown interface query 17399d75"),
        "error",
        "vkd3d",
        "vkd3d_download",
    ),
    Rule(
        "dll_overrides",
        _r(r"WINEDLLOVERRIDES is set without d3d12=n"),
        "error",
        "dll_overrides",
        "",
        "open_page:settings",
    ),
    Rule("no_vkd3d", _r(r"no vkd3d-proton found"), "error", "vkd3d", "vkd3d_download"),
    Rule("vkd3d_dir", _r(r"VKD3D_DLL_DIR has no d3d12\.dll"), "warn", "vkd3d", "vkd3d_download"),
    Rule("engine_missing", _r(r"vodka\.exe not found"), "error", "engine", "engine_download"),
    Rule("proton_missing", _r(r"Proton wine binary not found"), "error", "proton", "proton_download"),
    Rule("proton_old", _r(r"older than GE-Proton11-16"), "warn", "proton", "proton_download"),
    Rule("game_dir", _r(r"GAME_EXE or GAME_DIR must point"), "error", "game_dir", "game_dir_scan"),
    Rule(
        "dxil_missing",
        _r(r"no replacement shaders|replacement shaders?.{0,40}(?:missing|not found)"),
        "error",
        "dxil",
        "engine_build",
    ),
    Rule(
        "device_lost",
        _r(
            r"VK_ERROR_DEVICE_LOST|device removed|DXGI_ERROR_DEVICE_(?:REMOVED|HUNG|RESET)"
            r"|amdgpu.{0,80}ring \S+ timeout|GPU reset"
        ),
        "error",
        "vulkan_radv",
        "",
        "report",
    ),
    Rule(
        "out_of_memory",
        _r(r"VK_ERROR_OUT_OF_DEVICE_MEMORY|E_OUTOFMEMORY|device out of memory|out of video memory"),
        "warn",
        "vram",
        "",
        "open_recommendations",
    ),
    Rule("mangohud_missing", _r(r"--hud requested but MangoHud is not installed"), "info", "mangohud"),
    Rule(
        "shader_pass",
        _r(r"host ray tracing: a pass of ours does not compile"),
        "warn",
        "",
        "",
        "report",
    ),
    Rule(
        "prefix_broken",
        _r(r"could not load kernel32\.dll|wineserver.{0,40}version mismatch|could not load ntdll"),
        "error",
        "proton",
        "",
        "report",
    ),
    Rule(
        "fsr4_mismatch",
        _r(r"CRITICAL:\s*FSR 4 requested"),
        "warn",
        "",
        "",
        "open_page:settings",
    ),
)

#: Exit codes with a known meaning (run-linux.sh / vodka.exe).
EXIT_CODES = {112: "no_d3d12_device"}


def clean_line(line: str) -> str:
    """Strip ANSI and CR, keep it printable and short."""
    line = _ANSI.sub("", line).replace("\r", "").rstrip("\n")
    return line if len(line) <= SAMPLE_CHARS else line[: SAMPLE_CHARS - 1] + "…"


def diagnose(lines: Iterable[str], rules: Iterable[Rule] = RULES) -> tuple[Diagnosis, ...]:
    """One :class:`Diagnosis` per matched rule, most severe and earliest first."""
    rules = tuple(rules)
    first: dict[str, tuple[int, str]] = {}
    counts: dict[str, int] = {}
    for n, raw in enumerate(lines, start=1):
        if not raw:
            continue
        for rule in rules:
            if rule.pattern.search(raw):
                counts[rule.id] = counts.get(rule.id, 0) + 1
                if rule.id not in first:
                    first[rule.id] = (n, clean_line(raw))
    out = [
        Diagnosis(
            rule_id=rule.id,
            severity=rule.severity,
            title_key=rule.title_key,
            detail_key=rule.detail_key,
            check_id=rule.check_id,
            fix_id=rule.fix_id,
            action=rule.action,
            first_line=first[rule.id][0],
            count=counts[rule.id],
            sample=first[rule.id][1],
        )
        for rule in rules
        if rule.id in first
    ]
    out.sort(key=lambda d: (SEVERITY_ORDER.get(d.severity, 9), d.first_line))
    return tuple(out)


def diagnose_text(text: str) -> tuple[Diagnosis, ...]:
    return diagnose(text.splitlines())


def diagnose_file(path: os.PathLike[str] | str, *, tail_bytes: int = 8 << 20) -> tuple[Diagnosis, ...]:
    """Diagnose the last ``tail_bytes`` of a log (UTF-8, invalid bytes replaced)."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - tail_bytes))
            data = fh.read()
    except OSError:
        return ()
    text = data.decode("utf-8", errors="replace")
    if size > tail_bytes:
        text = text.split("\n", 1)[-1]  # drop the partial first line
    return diagnose_text(text)


def diagnose_exit(code: int | None) -> Diagnosis | None:
    """Diagnosis for a known game exit code (e.g. 112: no host D3D12 device)."""
    if code is None or code not in EXIT_CODES:
        return None
    rule = next(r for r in RULES if r.id == EXIT_CODES[code])
    return Diagnosis(
        rule_id=rule.id,
        severity=rule.severity,
        title_key=rule.title_key,
        detail_key=rule.detail_key,
        check_id=rule.check_id,
        fix_id=rule.fix_id,
        action=rule.action,
        sample=f"exit code {code}",
    )


def rule(rule_id: str) -> Rule:
    for r in RULES:
        if r.id == rule_id:
            return r
    raise KeyError(rule_id)


__all__ = [
    "EXIT_CODES",
    "RULES",
    "Diagnosis",
    "Rule",
    "clean_line",
    "diagnose",
    "diagnose_exit",
    "diagnose_file",
    "diagnose_text",
    "rule",
]
