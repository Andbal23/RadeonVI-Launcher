# SPDX-License-Identifier: GPL-3.0-or-later
"""core.saves: read-only save listing and backup ZIP outside saves_dir."""

from __future__ import annotations

import unittest
import zipfile

from radeonvi_launcher.core import saves
from radeonvi_launcher.paths import Paths, ProtectedPathError
from tests.unit.e_support import tree_snapshot
from tests.unit.fixtures import home_env, temp_home


class SavesBackupTest(unittest.TestCase):
    def test_backup_never_modifies_saves_dir(self) -> None:
        with temp_home() as home:
            paths = Paths.from_env(home_env(home), home=home)
            paths.ensure()
            (paths.saves_dir / "saves").mkdir(parents=True)
            (paths.saves_dir / "storage").mkdir(parents=True)
            (paths.saves_dir / "saves" / "slot1.sav").write_bytes(b"SAVE1")
            (paths.saves_dir / "storage" / "profile.dat").write_bytes(b"PROF")
            (paths.saves_dir / "settings.ini").write_text("[picture]\n", encoding="utf-8")

            before = tree_snapshot(paths.saves_dir)
            res = saves.backup(paths)
            after = tree_snapshot(paths.saves_dir)
            self.assertEqual(before, after)
            self.assertEqual(res.files, 3)
            self.assertTrue(res.path.is_file())
            with zipfile.ZipFile(res.path) as zf:
                self.assertEqual(set(zf.namelist()), {"saves/slot1.sav", "storage/profile.dat", "settings.ini"})

            with self.assertRaises(ProtectedPathError):
                saves.backup(paths, dest=paths.saves_dir / "bad.zip")
