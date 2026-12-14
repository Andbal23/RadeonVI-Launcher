# SPDX-License-Identifier: GPL-3.0-or-later
"""core.labs: lab_runs.json, MangoHud CSV parse, PortWatch check, markdown, sanitized ZIP."""

from __future__ import annotations

import json
import unittest
import zipfile

from radeonvi_launcher.core import labs
from radeonvi_launcher.core.scrub import Scrubber
from radeonvi_launcher.paths import Paths
from tests.unit.fixtures import fixture, home_env, temp_home


class LabsTest(unittest.TestCase):
    def test_parse_mangohud_csv_stats_and_markdown(self) -> None:
        header = fixture("logs", "mangohud-sample-header.txt").read_text(encoding="utf-8")
        rows = "\n".join("62.5,16.0,0,0,0,0,0" for _ in range(300)) + "\n"
        fl = labs.parse_frame_log(header + "\n" + rows, "mh.csv")
        self.assertEqual(fl.source, "mangohud")
        self.assertEqual(fl.frames, 300)
        stats = labs.frame_stats(fl.times_ms, fl.kinds)
        self.assertAlmostEqual(stats["avg"], 62.5, places=1)
        csv_text = labs.presentmon_csv(fl)
        self.assertIn("MsBetweenPresents", csv_text)

    def test_portwatch_check_sanitize_and_export_zip(self) -> None:
        with temp_home() as home:
            paths = Paths.from_env(home_env(home), home=home)
            log_file = home / "play.log"
            log_file.write_text(f"HOME={home} user@example.com 192.168.1.10\n", encoding="utf-8")
            frames_file = home / "frames.csv"
            header = fixture("logs", "mangohud-sample-header.txt").read_text(encoding="utf-8")
            # >= 300 frames and >= 60s total (300 * 210ms = 63s)
            rows = "\n".join("4.7,210.0,0,0,0,0,0" for _ in range(300)) + "\n"
            frames_file.write_text(header + "\n" + rows, encoding="utf-8")

            run = {
                "id": "run-1",
                "preset": "portwatch-rt",
                "started_at": 1_800_000_000,
                "settings_summary": {
                    "resolution": "3840x2160",
                    "display": "HDR10",
                    "upscaler": "FSR Quality",
                    "frame_gen": "Off",
                    "ray_tracing": "On",
                },
                "performance": {"avg_fps": 64.2, "p1_low_fps": 55.0, "p01_low_fps": 49.0},
                "stability": {"exit_code": 0, "critical_errors": 0},
                "log_path": str(log_file),
                "attachments": {
                    "mangohud": {"path": str(frames_file)},
                    "screenshots": [],
                },
            }
            runs_file = labs.lab_runs_path(paths)
            runs_file.parent.mkdir(parents=True, exist_ok=True)
            runs_file.write_text(json.dumps([run]), encoding="utf-8")
            loaded = labs.load_runs(paths)
            self.assertEqual(len(loaded), 1)
            self.assertTrue(labs.summarize(loaded[0]).ok)

            pw = labs.check_portwatch(run, frames=labs.load_frame_log(frames_file), screenshots=[])
            self.assertIn("labs.pw.no_screenshot", [i.key for i in pw.hard_issues])
            md = labs.format_markdown(run, check=pw)
            self.assertIn("https://portwatch-vi.xyz/lab/", md)

            scrubber = Scrubber(home=str(home), user="tester", host="myhost")
            res = labs.export_zip(run, paths.labs_exports_dir, scrubber=scrubber, paths=paths)
            self.assertTrue(res.path.is_file())
            with zipfile.ZipFile(res.path) as zf:
                names = set(zf.namelist())
                self.assertIn("lab_run.json", names)
                self.assertIn("report.md", names)
                joined = zf.read("play.log").decode("utf-8")
                self.assertNotIn("user@example.com", joined)
                self.assertNotIn("192.168.1.10", joined)

    def test_build_bench_portwatch_rt_clears_upscaler_scale(self) -> None:
        from tests.unit.e_support import fake_services, make_tree

        with temp_home() as home:
            tree = make_tree(home)
            (tree.engine_root / "scripts" / "auto-bench.py").write_text("print('ok')\n", encoding="utf-8")
            tree.paths.linux_env.parent.mkdir(parents=True, exist_ok=True)
            tree.paths.linux_env.write_text(
                "# >>> radeonvi-launcher managed >>>\n"
                "export LARP_UPSCALER_SCALE=0.5\n"
                "# <<< radeonvi-launcher managed <<<\n",
                encoding="utf-8",
            )
            svc = fake_services(tree)
            svc.labs = labs.LabsService(svc)
            spec = svc.labs.build_bench("portwatch-rt", base_env={"PATH": "/usr/bin", "RADEONVI_UPSCALER_SCALE": "0.5"})
            self.assertNotIn("RADEONVI_UPSCALER_SCALE", spec.env)
            self.assertNotIn("RADEONVI_UPSCALER_SCALE", spec.env_overlay)
