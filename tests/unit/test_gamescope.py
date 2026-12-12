# SPDX-License-Identifier: GPL-3.0-or-later
"""core.gamescope: capability probing, argv building, MangoHud plan, config write."""

from __future__ import annotations

import unittest

from radeonvi_launcher.core import gamescope as gs
from radeonvi_launcher.core.services import fake_runner
from radeonvi_launcher.core.types import CommandResult
from radeonvi_launcher.paths import Paths
from tests.unit.fixtures import home_env, temp_home

HELP_TEXT = """
Usage: gamescope [options...] -- [command...]
  -W, --output-width
  -H, --output-height
  -w, --nested-width
  -h, --nested-height
  -r, --nested-refresh
  -f, --fullscreen
  -b, --borderless
  --adaptive-sync
  --hdr-enabled
  -F, --filter
  -S, --scaler
  --sharpness
  --framerate-limit
  --expose-wayland
  --force-grab-cursor
  --rt
  --mangoapp
"""


class GamescopeTest(unittest.TestCase):
    def test_probe_and_build_modern_argv(self) -> None:
        runner = fake_runner({
            "gamescope": CommandResult(("gamescope",), 0, HELP_TEXT + "\ngamescope version 3.16.0\n", ""),
        })
        caps = gs.probe(runner, which=lambda b: "/usr/bin/gamescope" if b == "gamescope" else None)
        self.assertTrue(caps.available)
        for flag in ("--hdr-enabled", "-F", "--mangoapp"):
            self.assertTrue(caps.has(flag))

        opts = gs.GamescopeOptions(
            enabled=True,
            output_width=3840,
            output_height=2160,
            game_width=2560,
            game_height=1440,
            refresh=120,
            mode="fullscreen",
            vrr=True,
            hdr=True,
            filter="fsr",
            scaler="fit",
            sharpness=5,
            framerate_limit=60,
            expose_wayland=True,
            force_grab_cursor=True,
            rt=True,
            mangoapp=True,
        )
        cmd = gs.build(opts, caps)
        self.assertEqual(cmd.argv[0], "/usr/bin/gamescope")
        for flag in ("-W", "3840", "-H", "2160", "-w", "2560", "-h", "1440", "-r", "120", "-f",
                     "--adaptive-sync", "--hdr-enabled", "-F", "fsr", "-S", "fit", "--sharpness", "5",
                     "--framerate-limit", "60", "--expose-wayland", "--force-grab-cursor", "--rt", "--mangoapp"):
            self.assertIn(flag, cmd.argv)
        self.assertEqual(cmd.argv[-1], "--")

    def test_hud_plan_avoids_double_overlay(self) -> None:
        caps = gs.GamescopeCaps(path="gamescope", flags=gs.parse_help(HELP_TEXT))
        opts_on = gs.GamescopeOptions(enabled=True)
        plan = gs.hud_plan(opts_on, {"enabled": True}, config_path="/tmp/mh.conf", caps=caps)
        self.assertTrue(plan.gamescope_mangoapp)
        self.assertFalse(plan.run_linux_hud)

        opts_off = gs.GamescopeOptions(enabled=False)
        plan2 = gs.hud_plan(opts_off, {"enabled": True}, config_path="/tmp/mh.conf", caps=caps)
        self.assertFalse(plan2.gamescope_mangoapp)
        self.assertTrue(plan2.run_linux_hud)

    def test_write_mangohud_conf(self) -> None:
        with temp_home() as home:
            paths = Paths.from_env(home_env(home), home=home)
            wrote = gs.write_mangohud_conf(paths, "portwatch")
            self.assertTrue(wrote)
            self.assertTrue(paths.mangohud_conf.is_file())
            self.assertIn("toggle_logging=Shift_L+F2", paths.mangohud_conf.read_text(encoding="utf-8"))
