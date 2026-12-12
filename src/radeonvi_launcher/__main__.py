# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Entry point: ``python -m radeonvi_launcher`` and the frozen binary.

Phase 0 stub (owner E replaces it with ``cli.main()`` dispatch). It must
never import PySide6 for headless commands.
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if importlib.util.find_spec("radeonvi_launcher.cli") is not None:
        from radeonvi_launcher.cli import main as cli_main

        return int(cli_main(args) or 0)

    from radeonvi_launcher import APP_NAME, __version__

    if "--version" in args:
        print(f"{APP_NAME} {__version__}")
        return 0
    print(f"{APP_NAME} {__version__}: the CLI is not implemented yet.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
