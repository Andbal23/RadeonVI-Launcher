# SPDX-License-Identifier: GPL-3.0-or-later
"""core.settings_ini: lossless round trip, engine-compatible edits, guarded writes."""

from __future__ import annotations

import os
import unittest
from datetime import datetime, timezone
from pathlib import Path

from radeonvi_launcher.core import catalog, settings_ini
from radeonvi_launcher.core.settings_ini import SettingsIni, SettingsIniWriteBlocked
from radeonvi_launcher.paths import Paths
from tests.unit.fixtures import fixture, home_env, temp_home

NOW = datetime(2026, 12, 12, 10, 15, tzinfo=timezone.utc)


class RoundTripTest(unittest.TestCase):
    def test_every_fixture_round_trips_byte_for_byte(self) -> None:
        for name in ("crlf_bom.ini", "legacy_flat.ini", "sectioned.ini", "no_newline.ini"):
            data = fixture("ini", name).read_bytes()
            doc = SettingsIni.parse(data)
            self.assertEqual(doc.text().encode("utf-8"), data, name)

    def test_crlf_and_bom_survive_an_edit(self) -> None:
        doc = SettingsIni.load(fixture("ini", "crlf_bom.ini"))
        self.assertTrue(doc.bom)
        self.assertEqual(doc.eol, "\r\n")
        doc.set("vignette", "off")
        doc.set("gamma", "15")
        raw = doc.text().encode("utf-8")
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(raw.count(b"\r\n"), raw.count(b"\n"))
        self.assertIn(b"vignette = off\r\ntaa = 1\r\ngamma = 15\r\n", raw)

    def test_missing_final_newline_is_kept(self) -> None:
        doc = SettingsIni.load(fixture("ini", "no_newline.ini"))
        doc.set("gamma", "20")
        self.assertEqual(doc.text(), "[picture]\ngamma = 20")

    def test_missing_file_is_empty(self) -> None:
        doc = SettingsIni.load("/nonexistent/settings.ini")
        self.assertFalse(doc.exists)
        self.assertEqual(doc.values(), {})
        doc.set("upscaler", "fsr", "picture")
        self.assertEqual(doc.text(), "[picture]\nupscaler = fsr\n")


class ReadTest(unittest.TestCase):
    def setUp(self) -> None:
        self.doc = SettingsIni.load(fixture("ini", "sectioned.ini"))

    def test_values_follow_the_engine(self) -> None:
        values = self.doc.values()
        # the last line of a key wins, in any section
        self.assertEqual(values["upscaler"], "xess")
        self.assertEqual(values["upscaler_mode"], "default")
        self.assertEqual(values["unknown_future_key"], "7")
        entry = [e for e in self.doc.entries() if e.key == "upscaler"][0]
        self.assertEqual(entry.value, "FSR")  # inline comment cut, case kept
        self.assertEqual(entry.section, "picture")
        self.assertEqual(self.doc.duplicates(), {"upscaler": (7, 15)})
        self.assertEqual(self.doc.sections(), ("picture", "untested"))
        self.assertFalse(self.doc.is_legacy_flat())

    def test_strays(self) -> None:
        doc = SettingsIni.parse("[picture]\nnot a key value line\nok = 1\n")
        self.assertEqual(doc.stray_lines(), (2,))


class EditTest(unittest.TestCase):
    def test_set_replaces_the_last_line_of_a_key(self) -> None:
        doc = SettingsIni.load(fixture("ini", "sectioned.ini"))
        doc.set("upscaler", "fsr")
        lines = doc.lines
        self.assertEqual(lines[6], "upscaler = FSR ; inline comment")
        self.assertEqual(lines[14], "upscaler = fsr")

    def test_new_key_goes_after_the_last_entry_of_its_section(self) -> None:
        doc = SettingsIni.load(fixture("ini", "sectioned.ini"))
        doc.set("taa", "0", "picture")
        lines = doc.lines
        self.assertEqual(lines[lines.index("unknown_future_key = 7") + 1], "taa = 0")
        doc.set("water_quality", "high", "untested")
        self.assertEqual(doc.lines[-1], "water_quality = high")

    def test_new_section_is_appended(self) -> None:
        doc = SettingsIni.parse("; only a comment\n")
        doc.set("map_msaa", "on", "untested")
        self.assertEqual(doc.text(), "; only a comment\n\n[untested]\nmap_msaa = on\n")

    def test_update_maps_none_to_default(self) -> None:
        doc = SettingsIni.parse("[picture]\nvignette = off\n")
        doc.update({"vignette": None, "taa": "1"}, catalog.section_for)
        self.assertEqual(doc.values(), {"vignette": "default", "taa": "1"})

    def test_invalid_values_are_rejected(self) -> None:
        doc = SettingsIni.parse("")
        for key, value in (("a", "x;y"), ("a", "x#y"), ("a", " x"), ("a=b", "1"), ("a", "x\ny"), ("", "1")):
            with self.assertRaises(ValueError):
                doc.set(key, value)

    def test_legacy_flat_file_migrates_into_sections(self) -> None:
        doc = SettingsIni.load(fixture("ini", "legacy_flat.ini"))
        self.assertTrue(doc.is_legacy_flat())
        before = doc.values()
        self.assertTrue(doc.migrate_legacy(catalog.section_for))
        self.assertEqual(doc.values(), before)  # same values, engine reads any section
        self.assertEqual(
            doc.lines,
            (
                "; written by an older launcher",
                "my_custom_key = 5",
                "",
                "[picture]",
                "vignette = 0",
                "; keep my heat haze",
                "heat_haze = off",
                "",
                "[untested]",
                "lod_scale = 1.5",
            ),
        )
        self.assertFalse(doc.migrate_legacy(catalog.section_for))


class SaveTest(unittest.TestCase):
    def setUp(self) -> None:
        settings_ini.reset_session_backups()

    def _paths(self, home: Path) -> Paths:
        return Paths.from_env(home_env(home), home=home)

    def test_writes_are_off_by_default(self) -> None:
        self.assertFalse(settings_ini.WRITES_ENABLED)
        with temp_home() as home:
            paths = self._paths(home)
            paths.saves_dir.mkdir(parents=True)
            paths.settings_ini.write_text("[picture]\n", encoding="utf-8")
            with self.assertRaises(SettingsIniWriteBlocked) as ctx:
                settings_ini.save_changes(paths, {"taa": "0"}, catalog.section_for, game_running=False)
            self.assertEqual(ctx.exception.reason, "settings.reason.ini_readonly")
            self.assertEqual(paths.settings_ini.read_text(encoding="utf-8"), "[picture]\n")
            self.assertEqual(sorted(os.listdir(paths.saves_dir)), ["settings.ini"])

    def test_blocked_while_the_game_runs(self) -> None:
        with temp_home() as home:
            paths = self._paths(home)
            paths.saves_dir.mkdir(parents=True)
            with self.assertRaises(SettingsIniWriteBlocked) as ctx:
                settings_ini.save_changes(paths, {"taa": "0"}, catalog.section_for, game_running=True, enabled=True)
            self.assertEqual(ctx.exception.reason, "settings.reason.game_running")

    def test_never_creates_the_game_folder(self) -> None:
        with temp_home() as home:
            paths = self._paths(home)
            with self.assertRaises(SettingsIniWriteBlocked) as ctx:
                settings_ini.save_changes(paths, {"taa": "0"}, catalog.section_for, game_running=False, enabled=True)
            self.assertEqual(ctx.exception.reason, "settings.reason.no_ini")
            self.assertFalse(paths.engine_data_root.exists())

    def test_enabled_write_rebases_and_backs_up_once(self) -> None:
        with temp_home() as home:
            paths = self._paths(home)
            paths.saves_dir.mkdir(parents=True)
            (paths.saves_dir / "saves").mkdir()
            (paths.saves_dir / "saves" / "slot1.sav").write_bytes(b"save")
            original = "﻿; mine\r\n[picture]\r\nvignette = on\r\n"
            paths.settings_ini.write_text(original, encoding="utf-8", newline="")
            settings_ini.save_changes(
                paths, {"vignette": "off", "taa": "0"}, catalog.section_for, game_running=False, enabled=True, now=NOW
            )
            bak = paths.saves_dir / "settings.ini.bak-20261212T101500Z"
            self.assertEqual(bak.read_text(encoding="utf-8", newline=""), original)
            text = paths.settings_ini.read_bytes().decode("utf-8")
            self.assertEqual(text, "﻿; mine\r\n[picture]\r\nvignette = off\r\ntaa = 0\r\n")

            # the game's F10 menu changes the file; our next save keeps its change
            paths.settings_ini.write_text(text.replace("taa = 0", "taa = 2"), encoding="utf-8", newline="")
            settings_ini.save_changes(paths, {"gamma": "20"}, catalog.section_for, game_running=False,
                                      enabled=True, now=datetime(2026, 12, 12, 11, 0, tzinfo=timezone.utc))
            values = SettingsIni.load(paths.settings_ini).values()
            self.assertEqual(values, {"vignette": "off", "taa": "2", "gamma": "20"})
            backups = sorted(p.name for p in paths.saves_dir.iterdir() if p.name.startswith("settings.ini.bak"))
            self.assertEqual(backups, ["settings.ini.bak-20261212T101500Z"])  # once per session
            # saves untouched, no temp files left behind
            self.assertEqual((paths.saves_dir / "saves" / "slot1.sav").read_bytes(), b"save")
            self.assertEqual(sorted(os.listdir(paths.saves_dir)),
                             ["saves", "settings.ini", "settings.ini.bak-20261212T101500Z"])

    def test_unchanged_file_is_not_rewritten(self) -> None:
        with temp_home() as home:
            paths = self._paths(home)
            paths.saves_dir.mkdir(parents=True)
            paths.settings_ini.write_text("[picture]\ntaa = 0\n", encoding="utf-8")
            os.utime(paths.settings_ini, (1, 1))
            settings_ini.save_changes(paths, {"taa": "0"}, catalog.section_for, game_running=False, enabled=True)
            self.assertEqual(paths.settings_ini.stat().st_mtime, 1)
            self.assertEqual(os.listdir(paths.saves_dir), ["settings.ini"])


if __name__ == "__main__":
    unittest.main()
