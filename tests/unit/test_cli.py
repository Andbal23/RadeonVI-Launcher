# SPDX-License-Identifier: GPL-3.0-or-later
"""cli: headless fast path (no PySide6 import), --play --dry-run, --check, --selftest."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from radeonvi_launcher import cli
from radeonvi_launcher.core.types import CheckResult, CheckStatus
from tests.unit.e_support import fake_services, make_tree
from tests.unit.fixtures import temp_home


class CliTest(unittest.TestCase):
    def test_version_and_selftest_do_not_import_qt(self) -> None:
        code = (
            "import sys; from radeonvi_launcher import cli; "
            "rc = cli.main(['--selftest']); "
            "assert rc == 0; "
            "assert 'PySide6' not in sys.modules, 'PySide6 imported!'"
        )
        src_root = str(Path(cli.__file__).resolve().parents[1])
        env = dict(os.environ, PYTHONPATH=src_root)
        res = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)

    def test_play_dry_run_and_check_json(self) -> None:
        with temp_home() as home:
            tree = make_tree(home)
            svc = fake_services(tree)
            out, err = io.StringIO(), io.StringIO()
            rc = cli.main(["--play", "--dry-run", "LARP_FSR4=int8", "--", "--foo"], services=svc, out=out, err=err)
            self.assertEqual(rc, 0, err.getvalue())
            self.assertIn("run-linux.sh", out.getvalue())
            self.assertIn("LARP_FSR4=int8", out.getvalue())
            self.assertIn("--foo", out.getvalue())

            # --check --json exit codes
            from radeonvi_launcher.core.types import Check, CheckGroup

            class DummyCheck(Check):
                id = "game_dir"
                group = CheckGroup.REQUIRED
                title_key = "setup.check.game_dir.title"

                def run(self, ctx):
                    return CheckResult(CheckStatus.READY)

            svc.readiness._checks = (DummyCheck(),)
            svc.readiness._canned = {"game_dir": CheckResult(CheckStatus.NEEDS_ACTION, "setup.game_dir.detail.none")}
            out2, err2 = io.StringIO(), io.StringIO()
            rc2 = cli.main(["--check", "--json"], services=svc, out=out2, err=err2)
            self.assertEqual(rc2, cli.EXIT_ACTION)
            payload = json.loads(out2.getvalue())
            self.assertEqual(payload["exit_code"], cli.EXIT_ACTION)
