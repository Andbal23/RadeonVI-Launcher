"""Shared fixture helpers for unit tests (stdlib only).

Rules for fixture data (see README "Ownership"):
* never commit real personal paths, user names, e-mails, host names or game
  install folder names; use ``/home/user``, ``tester``, ``example.org``;
* never copy a real ``linux.env``; write minimal synthetic ones;
* tests that need a writable tree build it under a temp dir with
  :func:`temp_home`.

Layout (each owner adds files under their directory):
    sysfs/       fake /sys trees (hardware, ReBAR, governor)       - A
    vulkaninfo/  ``vulkaninfo --summary`` outputs                  - A
    steam/       fake Steam roots, compatibilitytools.d            - A
    vdf/         libraryfolders.vdf, shortcuts.vdf                 - A / E
    ini/         settings.ini variants, settings.rs reference copy - C
    env/         synthetic linux.env files                         - C
    releases/    GitHub Releases API JSON, SHA256SUMS              - B
    engine/      ENGINE_MANIFEST.json, fake engine trees           - B
    logs/        play/build/bench logs, MangoHud CSV               - E
    i18n/        small catalogs for i18n unit tests                - lead
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent


def fixture(*parts: str) -> Path:
    """Path of a committed fixture file or directory."""
    return FIXTURES.joinpath(*parts)


def home_env(home: os.PathLike[str] | str, **extra: str) -> dict[str, str]:
    """Minimal environment for a fake home with no XDG overrides."""
    env = {"HOME": os.fspath(home), "USER": "tester", "LANG": "C.UTF-8"}
    env.update(extra)
    return env


@contextmanager
def temp_home() -> Iterator[Path]:
    """Temporary fake ``$HOME`` that is removed afterwards."""
    with tempfile.TemporaryDirectory(prefix="rvl-test-home-") as tmp:
        yield Path(tmp)
