# SPDX-License-Identifier: GPL-3.0-or-later
"""core.pyrunner: python interpreter choice and stdlib-only --pyrun execution."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from radeonvi_launcher.core import pyrunner
from radeonvi_launcher.core.services import fake_runner
from radeonvi_launcher.core.types import CommandResult


class PyrunnerTest(unittest.TestCase):
    def test_choose_python_and_run_script(self) -> None:
        runner = fake_runner({"python3": CommandResult(("python3",), 0, "3.12.2\n")})
        ch = pyrunner.choose_python(frozen=True, run=runner, env={"PATH": "/usr/bin"})
        self.assertEqual(ch.kind, "host")
        argv = pyrunner.script_argv("/tmp/auto-bench.py", ["--runs", "1"], frozen=True, run=runner, env={"PATH": "/usr/bin"})
        self.assertEqual(argv, ["/usr/bin/python3", "/tmp/auto-bench.py", "--runs", "1"])

        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "demo.py"
            out_file = Path(td) / "out.txt"
            script.write_text(
                f"import sys, pathlib; pathlib.Path({str(out_file)!r}).write_text(','.join(sys.argv[1:]))\n",
                encoding="utf-8",
            )
            rc = pyrunner.run_script([str(script), "a", "b"])
            self.assertEqual(rc, 0)
            self.assertEqual(out_file.read_text(encoding="utf-8"), "a,b")
