# SPDX-License-Identifier: GPL-3.0-or-later
"""core.doctor: log diagnosis rules, exit code mapping, and FSR4 mismatch."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from radeonvi_launcher.core import doctor


class DoctorTest(unittest.TestCase):
    def test_diagnose_sample_lines_and_severity_ordering(self) -> None:
        lines = [
            "warn: --hud requested but MangoHud is not installed",
            "\x1b[31merr: host device: no D3D12 device 0x80004002\x1b[0m",
            "CRITICAL: FSR 4 requested (fp8) but 3.1.6 runs",
            "VK_ERROR_DEVICE_LOST on queue 0",
        ]
        diags = doctor.diagnose(lines)
        ids = [d.rule_id for d in diags]
        self.assertEqual(ids[:2], ["no_d3d12_device", "device_lost"])
        self.assertIn("fsr4_mismatch", ids)
        self.assertIn("mangohud_missing", ids)
        self.assertNotIn("\x1b", diags[0].sample)
        self.assertEqual(diags[0].fix_id, "vkd3d_download")

    def test_diagnose_file_and_exit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "play.log"
            p.write_text("vodka.exe not found in /x\n", encoding="utf-8")
            diags = doctor.diagnose_file(p)
            self.assertEqual([d.rule_id for d in diags], ["engine_missing"])

        ex = doctor.diagnose_exit(112)
        assert ex is not None
        self.assertEqual(ex.rule_id, "no_d3d12_device")
        self.assertIsNone(doctor.diagnose_exit(0))
        self.assertEqual(doctor.rule("game_dir").fix_id, "game_dir_scan")
