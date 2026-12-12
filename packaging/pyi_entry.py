# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""PyInstaller entry script: the frozen binary behaves like ``python -m radeonvi_launcher``."""

import sys

from radeonvi_launcher.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
