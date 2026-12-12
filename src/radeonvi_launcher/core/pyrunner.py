# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Run the engine's stdlib-only Python scripts (``scripts/auto-bench.py``).

Preference order for the interpreter:

1. from a source checkout: the interpreter running the launcher;
2. frozen (AppImage): the host ``python3`` when it is 3.9 or newer;
3. frozen fallback: the launcher binary itself with the hidden
   ``--pyrun SCRIPT [ARGS...]`` command, which executes the script with the
   bundled interpreter (:func:`run_script`).

The stdlib modules auto-bench.py needs are imported in :func:`_bundle_hint`
so PyInstaller collects them into the frozen bundle.

No Qt imports.
"""

from __future__ import annotations

import os
import runpy
import shutil
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from radeonvi_launcher import hostenv
from radeonvi_launcher.core.types import CommandRunner

PYRUN_FLAG = "--pyrun"
MIN_HOST_PYTHON = (3, 9)


@dataclass(frozen=True)
class PythonChoice:
    argv: tuple[str, ...]  # prefix to put before "<script> <args>"
    kind: str  # "self" | "host" | "frozen"
    version: str = ""


def _probe_host_python(run: CommandRunner | None, env: Mapping[str, str]) -> tuple[str, str] | None:
    exe = shutil.which("python3", path=env.get("PATH"))
    if exe is None:
        return None
    if run is None:
        from radeonvi_launcher.core.services import subprocess_runner

        run = subprocess_runner
    res = run([exe, "-c", "import sys; print('%d.%d.%d' % sys.version_info[:3])"], timeout=5.0)
    if not res.ok:
        return None
    version = res.stdout.strip()
    try:
        parts = tuple(int(p) for p in version.split(".")[:2])
    except ValueError:
        return None
    if parts < MIN_HOST_PYTHON:
        return None
    return exe, version


def choose_python(
    *,
    frozen: bool | None = None,
    run: CommandRunner | None = None,
    env: Mapping[str, str] | None = None,
    executable: str | None = None,
) -> PythonChoice:
    """Interpreter prefix for stdlib-only scripts (see module docstring)."""
    env = hostenv.child_env(base=os.environ if env is None else env)
    frozen = hostenv.is_frozen() if frozen is None else frozen
    executable = executable or sys.executable
    if not frozen:
        return PythonChoice((executable,), "self", "%d.%d.%d" % sys.version_info[:3])
    host = _probe_host_python(run, env)
    if host is not None:
        return PythonChoice((host[0],), "host", host[1])
    # The frozen binary: $APPIMAGE when inside an AppImage, else sys.executable.
    binary = os.environ.get("APPIMAGE") or executable
    return PythonChoice((binary, PYRUN_FLAG), "frozen", "%d.%d.%d" % sys.version_info[:3])


def script_argv(script: os.PathLike[str] | str, args: Sequence[str] = (), **kw: object) -> list[str]:
    choice = choose_python(**kw)  # type: ignore[arg-type]
    return [*choice.argv, os.fspath(script), *args]


def run_script(argv: Sequence[str]) -> int:
    """``--pyrun SCRIPT [ARGS...]``: execute SCRIPT as ``__main__``; returns exit code."""
    if not argv:
        print("usage: --pyrun SCRIPT [ARGS...]", file=sys.stderr)
        return 2
    script = Path(argv[0])
    if not script.is_file():
        print(f"--pyrun: no such script: {script}", file=sys.stderr)
        return 2
    _bundle_hint()
    old_argv, old_path = sys.argv[:], sys.path[:]
    sys.argv = [str(script), *argv[1:]]
    sys.path.insert(0, str(script.resolve().parent))
    try:
        runpy.run_path(str(script), run_name="__main__")
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        if isinstance(code, int):
            return code
        print(code, file=sys.stderr)
        return 1
    finally:
        sys.argv, sys.path = old_argv, old_path
    return 0


def _bundle_hint() -> None:
    """Imports that make PyInstaller bundle what auto-bench.py uses."""
    import argparse  # noqa: F401
    import csv  # noqa: F401
    import fcntl  # noqa: F401
    import io  # noqa: F401
    import math  # noqa: F401
    import platform  # noqa: F401
    import statistics  # noqa: F401
    import struct  # noqa: F401
    import tempfile  # noqa: F401
    import uuid  # noqa: F401


__all__ = ["MIN_HOST_PYTHON", "PYRUN_FLAG", "PythonChoice", "choose_python", "run_script", "script_argv"]
