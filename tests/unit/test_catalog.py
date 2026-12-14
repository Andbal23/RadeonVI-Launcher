# SPDX-License-Identifier: GPL-3.0-or-later
"""core.catalog: settings.rs parity, FSR 4, MIP_BIAS/RCAS defaults, SettingsDraft."""

from __future__ import annotations

import re
import unittest

from radeonvi_launcher.core import catalog
from radeonvi_launcher.core.services import FakeConfig
from radeonvi_launcher.core.types import GpuInfo, HardwareInfo
from radeonvi_launcher.i18n import Translator
from radeonvi_launcher.paths import Paths
from tests.unit.fixtures import fixture, home_env, temp_home


class CatalogParityTest(unittest.TestCase):
    def test_every_ini_key_in_settings_rs_is_cataloged(self) -> None:
        src = fixture("ini", "settings.rs.txt").read_text(encoding="utf-8")
        # settings.rs defines keys with `key: "foo"` or `("foo", ...)` in picture/untested tables
        rs_keys = set(re.findall(r'^\s*(?:Key::new|k|p|u)\(\s*"([a-z0-9_]+)"', src, re.MULTILINE))
        for k in rs_keys:
            self.assertIn(k, catalog.INI_ITEMS, f"missing in catalog: {k}")

    def test_fsr4_mip_bias_and_rcas_defaults(self) -> None:
        self.assertEqual(catalog.item("ini.upscaler_sharpening").default, "0.2")
        self.assertEqual(catalog.item("env.LARP_MIP_BIAS").default, "auto-soft")
        self.assertEqual(catalog.item("env.LARP_FSR4").default, "auto")
        self.assertEqual(catalog.item("env.LARP_FSR4_PROVIDER").default, "sdk")
        self.assertEqual(catalog.item("env.LARP_SUBMIT_AHEAD").default, "0")
        self.assertFalse(catalog.affects_warm_identity("LARP_SUBMIT_AHEAD"))
        self.assertIsNone(catalog.item("env.LARP_RT_FAST_TRACE").default)
        self.assertIsNone(catalog.validate(catalog.item("env.LARP_RT_FAST_TRACE"), "top"))

        rdna4 = HardwareInfo(gpus=(GpuInfo("0:3:0", 0x1002, 0x7550, arch="RDNA4", discrete=True),))
        rdna3_d = HardwareInfo(gpus=(GpuInfo("0:3:0", 0x1002, 0x744C, arch="RDNA3", discrete=True),))
        rdna3_apu = HardwareInfo(gpus=(GpuInfo("0:3:0", 0x1002, 0x15BF, arch="RDNA3", discrete=False),))
        rdna2 = HardwareInfo(gpus=(GpuInfo("0:3:0", 0x1002, 0x73BF, arch="RDNA2", discrete=True),))
        self.assertIn("fp8", catalog.fsr4_choices_for(rdna4))
        self.assertNotIn("fp8", catalog.fsr4_choices_for(rdna3_d))
        self.assertIn("int8", catalog.fsr4_choices_for(rdna3_d))
        self.assertEqual(catalog.fsr4_choices_for(rdna3_apu)[0:2], ("auto", "int8_lite"))
        self.assertIn("int8_rdna2", catalog.fsr4_choices_for(rdna2))

    def test_anisotropy_choices_are_runtime_only(self) -> None:
        item = catalog.item("env.LARP_ANISO_MIN")
        self.assertEqual(item.default, "off")
        self.assertEqual([c.value for c in item.choices], ["off", "2", "4", "8", "16"])
        self.assertFalse(catalog.affects_warm_identity(item.key))

    def test_all_catalog_i18n_keys_exist_in_en_and_hu(self) -> None:
        t = Translator(language="en")
        for lang in ("en", "hu"):
            known = t.keys(lang)
            for k in catalog.i18n_keys():
                self.assertIn(k, known, f"{lang} missing {k}")


class SettingsDraftTest(unittest.TestCase):
    def test_display_edit_replaces_a_quick_profile(self) -> None:
        with temp_home() as home:
            paths = Paths.from_env(home_env(home), home=home)
            cfg = FakeConfig(paths.launcher_json)
            cfg.set("active_preset", "4k-hdr")
            draft = catalog.SettingsDraft(paths=paths, config=cfg, ini_writable=False)
            draft.set("env.LARP_RESOLUTION", "5120x1440")
            self.assertTrue(draft.save().env_written)
            self.assertEqual(cfg.get("active_preset"), "custom")
            self.assertEqual(draft.saved("env.LARP_RESOLUTION"), "5120x1440")
            self.assertTrue(any(i.item_id == "env.LARP_RESOLUTION" for i in draft.portwatch_issues("3440x1440")))

    def test_draft_edit_save_discard_and_portwatch(self) -> None:
        with temp_home() as home:
            paths = Paths.from_env(home_env(home), home=home)
            cfg = FakeConfig(paths.launcher_json)
            draft = catalog.SettingsDraft(paths=paths, config=cfg, ini_writable=False)
            draft.set("env.LARP_FSR4", "int8")
            draft.set("env.LARP_FSR4_PROVIDER", "driver")
            draft.set("ini.upscaler_mode", "quality")
            self.assertEqual(draft.count, 3)
            res = draft.save()
            self.assertTrue(res.env_written)
            self.assertEqual(draft.count, 0)
            self.assertEqual(draft.saved("env.LARP_FSR4"), "int8")
            self.assertEqual(draft.saved("env.LARP_FSR4_PROVIDER"), "driver")
            self.assertEqual(draft.portwatch_issues("4k-hdr"), ())

            # Discard clears pending without saving
            draft.set("env.LARP_MIP_BIAS", "auto")
            self.assertTrue(draft.dirty)
            draft.discard()
            self.assertFalse(draft.dirty)

            # Search works in both EN and HU
            hits = catalog.search("FSR")
            self.assertTrue(any(it.id == "env.LARP_FSR4" for it in hits))

    def test_portwatch_stream_thin_off_is_persisted_and_rt_fast_trace_top_accepted(self) -> None:
        with temp_home() as home:
            paths = Paths.from_env(home_env(home), home=home)
            cfg = FakeConfig(paths.launcher_json)
            draft = catalog.SettingsDraft(paths=paths, config=cfg, ini_writable=False)
            errors = draft.apply(catalog.PORTWATCH_RULES)
            self.assertEqual(errors, [])
            self.assertEqual(draft.value("env.LARP_STREAM_THIN"), "off")
            draft.set("env.LARP_RT_FAST_TRACE", "top")
            res = draft.save()
            self.assertTrue(res.env_written)
            from radeonvi_launcher.core import linuxenv

            managed = linuxenv.LinuxEnvDocument.load(paths.linux_env).managed()
            self.assertEqual(managed.get("LARP_STREAM_THIN"), "off")
            self.assertEqual(managed.get("LARP_RT_FAST_TRACE"), "top")
            # Effective INI reflects linux.env overrides so Recommendations don't re-trigger
            eff_ini = draft.effective_ini()
            self.assertEqual(eff_ini["upscaler"], "fsr")
            self.assertEqual(eff_ini["upscaler_mode"], "quality")
            self.assertEqual(eff_ini["frame_generation"], "off")
