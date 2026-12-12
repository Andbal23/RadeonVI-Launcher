# SPDX-License-Identifier: GPL-3.0-or-later
"""core.diagnostics: sanitized diagnostic report collection, ZIP, and issue URL."""

from __future__ import annotations

import unittest
import zipfile

from radeonvi_launcher.core import diagnostics
from radeonvi_launcher.core.scrub import Scrubber
from radeonvi_launcher.core.types import CommandResult, GpuInfo, HardwareInfo
from tests.unit.e_support import fake_services, make_tree
from tests.unit.fixtures import temp_home


class DiagnosticsTest(unittest.TestCase):
    def test_collect_and_write_zip_scrubs_pii_and_keeps_versions(self) -> None:
        with temp_home() as home:
            tree = make_tree(home)
            tree.paths.ensure()
            play_log = tree.paths.play_log()
            play_log.write_text(
                f"Mesa 26.0.1 path={home}/secret user@example.com 10.20.30.40\n"
                "err: host device: no D3D12 device 0x80004002\n",
                encoding="utf-8",
            )
            from radeonvi_launcher.core import logtail

            logtail.point_latest(tree.paths, play_log)
            hw = HardwareInfo(gpus=(GpuInfo("0:3:0", 0x1002, 0x73BF, "RX 6800 XT", "RDNA2"),), mesa_version="26.0.1")
            runner = lambda argv, timeout=5.0, env=None: CommandResult(tuple(argv), 0, "ok\n", "")
            svc = fake_services(tree, run=runner, engine_env={"GITHUB_TOKEN": "ghp_secret123", "LARP_FSR4": "int8"})
            svc.hardware.info = hw
            scrubber = Scrubber(home=str(home), user="tester", host="secretbox")

            report = diagnostics.collect(svc, scrubber=scrubber, include_system=True, run_readiness=True)
            self.assertIn("no D3D12 device", "\n".join(report.highlights))
            self.assertNotIn("user@example.com", report.summary_md)
            self.assertIn("https://github.com/Andbal23/RadeonVI/issues/new", report.issue_url)

            zpath = diagnostics.write_zip(report, tree.paths.diagnostics_dir, paths=tree.paths)
            self.assertTrue(zpath.is_file())
            with zipfile.ZipFile(zpath) as zf:
                self.assertIn("summary.md", zf.namelist())
                env_item = [n for n in zf.namelist() if "linux" in n]
                if env_item:
                    content = zf.read(env_item[0]).decode("utf-8")
                    self.assertNotIn("ghp_secret123", content)
                log_txt = zf.read("play.log").decode("utf-8")
                self.assertIn("26.0.1", log_txt)
                self.assertNotIn("user@example.com", log_txt)
                self.assertNotIn("10.20.30.40", log_txt)
