# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Entry point: ``python -m radeonvi_launcher``, the console script and the frozen binary.

All dispatch lives in :mod:`radeonvi_launcher.cli`; headless commands never
import PySide6.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    from radeonvi_launcher.cli import main as cli_main

    return int(cli_main(list(sys.argv[1:] if argv is None else argv)) or 0)


if __name__ == "__main__":
    sys.exit(main())
