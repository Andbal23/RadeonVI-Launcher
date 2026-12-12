# SPDX-License-Identifier: GPL-3.0-or-later
"""core.steam: binary shortcuts.vdf round-trip, appid, add/remove shortcut & grid art."""

from __future__ import annotations

import unittest

from radeonvi_launcher.core import steam
from tests.unit.fixtures import temp_home


class SteamShortcutTest(unittest.TestCase):
    def test_appid_and_vdf_roundtrip(self) -> None:
        aid = steam.compute_shortcut_appid('"/usr/bin/radeonvi-launcher"', "RadeonVI")
        self.assertTrue(aid & 0x80000000)
        self.assertGreater(steam.rungameid(aid), 0)

        entries = [{"AppName": "RadeonVI", "Exe": '"/usr/bin/radeonvi-launcher"', "appid": aid, "IsHidden": 0}]
        raw = steam.dump_shortcuts_vdf(entries)
        parsed = steam.parse_shortcuts_vdf(raw)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["AppName"], "RadeonVI")
        self.assertEqual(parsed[0]["appid"], aid)

    def test_add_check_and_remove_shortcut(self) -> None:
        with temp_home() as home:
            cfg_dir = home / ".local/share/Steam/userdata/12345/config"
            cfg_dir.mkdir(parents=True)
            game_dir = home / "Games/Test"
            game_dir.mkdir(parents=True)
            (game_dir / "xbs_splash.png").write_bytes(b"PNG")
            exe = home / "bin/radeonvi-launcher"
            exe.parent.mkdir(parents=True)
            exe.write_text("#!/bin/sh\n", encoding="utf-8")
            exe.chmod(0o755)

            target = steam.LaunchTarget(exe, "--play", home, "appimage")
            res = steam.add_to_steam(home, target=target, game_dir=game_dir)
            self.assertEqual(res.users, ("12345",))
            self.assertTrue(steam.is_in_steam(home, target=target))
            self.assertTrue((cfg_dir / "grid").is_dir())

            rem = steam.remove_from_steam(home)
            self.assertEqual(rem.users, ("12345",))
            self.assertFalse(steam.is_in_steam(home, target=target))
