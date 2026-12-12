# SPDX-License-Identifier: GPL-3.0-or-later
"""core.caches: cache scan, active/companion protection, containment safety, prune/clear."""

from __future__ import annotations

import os
import unittest

from radeonvi_launcher.core import caches, logtail
from radeonvi_launcher.paths import Paths
from tests.unit.fixtures import home_env, temp_home


class CachesSafetyTest(unittest.TestCase):
    def test_scan_and_prune_protect_active_companion_fixed_and_saves(self) -> None:
        with temp_home() as home:
            paths = Paths.from_env(home_env(home), home=home)
            paths.ensure()
            pdir = paths.engine_cache_root / "pipelines"
            active = pdir / "blobs-0000000000000001"
            comp = pdir / "blobs-0000000000000002"
            stale = pdir / "blobs-0000000000000003"
            fixed = pdir / "blobs"
            for idx, d in enumerate((stale, comp, active, fixed)):
                d.mkdir(parents=True)
                f = d / "pipe.pso"
                f.write_bytes(b"X" * 100)
                t = 1_700_000_000 + idx * 100
                os.utime(f, (t, t))
                os.utime(d, (t, t))

            # Log announces active key 0000000000000001
            log_file = paths.play_log()
            log_file.write_text("pipeline blobs: this host's entries folder=blobs-0000000000000001\n", encoding="utf-8")
            logtail.point_latest(paths, log_file)

            report = caches.scan(paths)
            self.assertEqual(report.active_key, "0000000000000001")
            cand_names = [c.name for c in report.candidates]
            self.assertEqual(cand_names, ["blobs-0000000000000003"])

            # Refuses while game runs
            with self.assertRaises(caches.GameRunningError):
                caches.prune(paths, report.candidates, game_running=True)

            # Prunes only stale candidate
            freed = caches.prune(paths, report.candidates, game_running=False)
            self.assertEqual(freed, 100)
            self.assertFalse(stale.exists())
            self.assertTrue(active.exists())
            self.assertTrue(comp.exists())
            self.assertTrue(fixed.exists())

            # Safety guard refuses saves_dir or paths outside cache root
            paths.saves_dir.mkdir(parents=True)
            with self.assertRaises(caches.CacheSafetyError):
                caches.assert_safe_target(paths.saves_dir, paths.engine_cache_root, paths)
            with self.assertRaises(caches.CacheSafetyError):
                caches.assert_safe_target(home, paths.engine_cache_root, paths)

            # Clear Mesa cache works safely
            mesa = paths.cache_home / "mesa_shader_cache_db"
            mesa.mkdir(parents=True)
            (mesa / "index").write_bytes(b"12345")
            cleared = caches.clear_area(paths, "mesa", game_running=False)
            self.assertEqual(cleared, 5)
            self.assertEqual(list(mesa.iterdir()), [])
