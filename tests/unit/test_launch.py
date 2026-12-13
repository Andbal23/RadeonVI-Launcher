# SPDX-License-Identifier: GPL-3.0-or-later
"""core.launch: LaunchSpec building, dry-run output, shadowed keys, errors."""

from __future__ import annotations

import unittest

from radeonvi_launcher.core import launch
from tests.unit.e_support import clean_env, fake_services, make_tree
from tests.unit.fixtures import temp_home


class LaunchTest(unittest.TestCase):
    def test_build_spec_and_dry_run(self) -> None:
        with temp_home() as home:
            tree = make_tree(home)
            svc = fake_services(tree, engine_env={"LARP_MIP_BIAS": "off"})
            opts = launch.LaunchOptions(
                preset="4k-hdr",
                hud=True,
                overrides={"LARP_MIP_BIAS": "auto", "LARP_FSR4": "int8"},
                extra_args=("--extra",),
            )
            spec = launch.build_spec(svc, opts, base_env=clean_env(tree))
            self.assertIn("--4k", spec.argv)
            self.assertIn("--hdr", spec.argv)
            self.assertIn("--hud", spec.argv)
            self.assertIn("--log", spec.argv)
            self.assertEqual(spec.argv[-1], "--extra")
            self.assertEqual(spec.env["GAME_DIR"], str(tree.game_dir))
            self.assertEqual(spec.env["PROTON_DIR"], str(tree.proton.path))
            self.assertEqual(spec.env["LARP_FSR4"], "int8")
            self.assertEqual(launch.shadowed_keys(spec, {"LARP_MIP_BIAS": "off"}), ["LARP_MIP_BIAS"])

            txt = launch.dry_run_text(spec, base_env=clean_env(tree), engine_env={"LARP_MIP_BIAS": "off"})
            self.assertIn("argv:", txt)
            self.assertIn("LARP_MIP_BIAS", txt)
            self.assertIn("env:", txt)

    def test_only_managed_scales_are_live_in_f10(self) -> None:
        from radeonvi_launcher.core.linuxenv import LinuxEnvDocument
        with temp_home() as home:
            tree = make_tree(home)
            svc = fake_services(tree)
            doc = LinuxEnvDocument()
            doc.set_managed({"LARP_UPSCALER_SCALE": "0.6667"})
            svc.paths.linux_env.parent.mkdir(exist_ok=True, parents=True)
            svc.paths.linux_env.write_text(doc.text())
            spec = launch.build_spec(svc, base_env=clean_env(tree))
            self.assertEqual(spec.env["RADEONVI_UPSCALER_SCALE"], "0.6667")
            doc.set_overrides({"LARP_UPSCALER_SCALE": "0.58"})
            svc.paths.linux_env.write_text(doc.text())
            spec = launch.build_spec(svc, base_env=clean_env(tree))
            self.assertNotIn("RADEONVI_UPSCALER_SCALE", spec.env)

    def test_wide_output_preserves_hdr_preference(self) -> None:
        with temp_home() as home:
            tree = make_tree(home)
            svc = fake_services(tree, engine_env={"LARP_HDR": "0"})
            for size in launch.WIDE_SIZES:
                spec = launch.build_spec(svc, launch.LaunchOptions(preset=size), base_env=clean_env(tree))
                index = spec.argv.index("--resolution")
                self.assertEqual(spec.argv[index + 1], size)
                self.assertNotIn("--4k", spec.argv)
                self.assertNotIn("--hdr", spec.argv)
                self.assertNotIn("--sdr", spec.argv)

    def test_invalid_preset_and_missing_game_raise(self) -> None:
        with temp_home() as home:
            tree = make_tree(home)
            svc = fake_services(tree)
            with self.assertRaises(launch.LaunchError) as ctx:
                launch.build_spec(svc, launch.LaunchOptions(preset="bad"))
            self.assertEqual(ctx.exception.key, "console.launch.error.preset")

            svc2 = fake_services(tree, config={"paths.game_dir": ""})
            with self.assertRaises(launch.LaunchError) as ctx2:
                launch.build_spec(svc2)
            self.assertEqual(ctx2.exception.fix_id, "game_dir")

            with self.assertRaises(launch.LaunchError):
                launch.parse_overrides(["NO_EQUALS"])
