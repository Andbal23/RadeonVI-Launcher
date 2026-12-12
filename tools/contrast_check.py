#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""WCAG 2.1 contrast check for RadeonVI Ember theme tokens (spec section 3.1).

Usage::

    python3 tools/contrast_check.py

Exit status: 0 if all checked pairs pass, 1 if any fail. Stdlib only.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from radeonvi_launcher.ui import theme  # noqa: E402

#: (fg_token, bg_token, minimum_ratio, label)
PAIRS: tuple[tuple[str, str, float, str], ...] = (
    ("fg.primary", "bg.canvas", 7.0, "primary text on canvas (AAA)"),
    ("fg.primary", "bg.surface", 7.0, "primary text on surface (AAA)"),
    ("fg.primary", "bg.rail", 7.0, "primary text on rail (AAA)"),
    ("fg.primary", "bg.control", 7.0, "primary text on control (AAA)"),
    ("fg.secondary", "bg.surface", 4.5, "secondary text on surface (AA)"),
    ("fg.secondary", "bg.canvas", 4.5, "secondary text on canvas (AA)"),
    ("fg.muted", "bg.surface", 4.5, "muted text on surface (AA)"),
    ("fg.muted", "bg.rail", 4.5, "muted text on rail (AA)"),
    ("fg.onAccent", "accent.fill", 4.5, "button label on accent fill (AA)"),
    ("info", "bg.surface", 4.5, "info text on surface (AA)"),
    ("ok", "bg.surface", 4.5, "ok text on surface (AA)"),
    ("warn", "bg.surface", 4.5, "warn text on surface (AA)"),
    ("err", "bg.surface", 4.5, "err text on surface (AA)"),
    ("log.launcher", "bg.console", 4.5, "launcher log on console (AA)"),
    ("log.warn", "bg.console", 4.5, "warn log on console (AA)"),
    ("log.err", "bg.console", 4.5, "err log on console (AA)"),
    ("log.perf", "bg.console", 4.5, "perf log on console (AA)"),
    ("log.default", "bg.console", 4.5, "default log on console (AA)"),
)


def run_check() -> list[str]:
    failures: list[str] = []
    for fg, bg, minimum, desc in PAIRS:
        ratio = theme.contrast_ratio(fg, bg)
        status = "PASS" if ratio >= minimum else "FAIL"
        print(f"[{status}] {ratio:5.2f}:1 (min {minimum:.1f}:1)  {fg} on {bg} — {desc}")
        if ratio < minimum:
            failures.append(f"{fg} on {bg}: {ratio:.2f} < {minimum:.1f}")
    return failures


def main() -> int:
    failures = run_check()
    if failures:
        print(f"contrast_check: {len(failures)} failure(s)", file=sys.stderr)
        return 1
    print(f"contrast_check: all {len(PAIRS)} pairs passed", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
