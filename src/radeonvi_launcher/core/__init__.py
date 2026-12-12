# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Qt-free core logic. Nothing under ``core/`` may import PySide6.

Every function that touches the filesystem takes ``root=``/``sysfs=`` style
parameters so tests can run against fixture trees.
"""
