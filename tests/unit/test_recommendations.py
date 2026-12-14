# SPDX-License-Identifier: GPL-3.0-or-later
"""core.recommendations: hardware tiers (RDNA2/3/4, APU, SteamOS/Bazzite) and declines."""

from __future__ import annotations

import unittest

from radeonvi_launcher.core import recommendations as rec
from radeonvi_launcher.core.hardware import GIB, DetectInfo
from radeonvi_launcher.core.services import FakeConfig, FakeHardware, Services
from radeonvi_launcher.core.types import GpuInfo, HardwareInfo


def _hw(*, device_id: int = 0x73BF, arch: str = "RDNA2", discrete: bool = True,
        vram_gb: int = 16, rebar: bool = True, ram_gb: int = 32,
        mesa: str = "26.3.0", governor: str = "schedutil", session: str = "wayland") -> HardwareInfo:
    return HardwareInfo(
        gpus=(GpuInfo("0000:03:00.0", 0x1002, device_id, "AMD GPU", arch, "amdgpu", discrete, vram_gb * GIB, None, rebar),),
        primary_index=0,
        governor=governor,
        ram_bytes=ram_gb * GIB,
        kernel="6.14.0-1",
        mesa_version=mesa,
        vulkan_driver="radv",
        session_type=session,
    )


class RecommendationsTest(unittest.TestCase):
    def test_rdna2_16gb_recommendations(self) -> None:
        hw = _hw(device_id=0x73BF, arch="RDNA2", vram_gb=16, mesa="26.3.1")
        recs = {r.id: r for r in rec.recommend(hw, only_changes=False, is_steamos=False, is_bazzite=False)}
        self.assertEqual(recs["sharpening_default"].value, "0.4")
        self.assertEqual(recs["mip_bias_auto_soft"].value, "auto-soft")
        self.assertEqual(recs["dof_off"].value, "off")
        self.assertEqual(recs["heat_haze_off"].value, "off")
        self.assertEqual(recs["motion_blur_off"].value, "off")
        self.assertEqual(recs["rt_copy_srv"].value, "1")
        self.assertEqual(recs["barrier_pfp_sync"].value, "1")
        self.assertEqual(recs["fsr4_off"].value, "off")
        self.assertEqual(recs["texture_full"].value, "full")

    def test_rdna4_and_rdna3_recommendations(self) -> None:
        r4 = {r.id: r for r in rec.recommend(_hw(device_id=0x7550, arch="RDNA4"), is_steamos=False, is_bazzite=False)}
        self.assertEqual(r4["fsr4_fp8"].value, "fp8")
        self.assertEqual(r4["rt_fast_trace_tlas"].value, "top")

        r3 = {r.id: r for r in rec.recommend(_hw(device_id=0x744C, arch="RDNA3", discrete=True), is_steamos=False, is_bazzite=False)}
        self.assertEqual(r3["fsr4_int8"].value, "int8")

    def test_apu_steamos_and_bazzite_tiers(self) -> None:
        apu = _hw(device_id=0x15BF, arch="RDNA3", discrete=False, vram_gb=4, ram_gb=16, rebar=False)
        recs = {r.id: r for r in rec.recommend(apu, is_steamos=True, is_bazzite=False)}
        self.assertEqual(recs["resolution_apu"].value, "1280x800")
        self.assertEqual(recs["stream_thin_apu"].value, "on")
        self.assertEqual(recs["gamemode_off"].value, "0")
        self.assertEqual(recs["fsr4_off"].value, "off")

        baz = {r.id: r for r in rec.recommend(_hw(session=""), only_changes=False, is_steamos=False, is_bazzite=True)}
        self.assertEqual(baz["hdr"].reason_key, "setup.rec.reason.hdr_bazzite")

        det = DetectInfo(tier="t3", arch="rdna3.5", discrete=False)
        recs_det = {r.id: r for r in rec.recommend(_hw(vram_gb=16, discrete=True), detect=det, is_steamos=False, is_bazzite=False)}
        self.assertIn("resolution_apu", recs_det)

    def test_declined_memory_per_signature(self) -> None:
        hw = _hw()
        svc = Services.fake(config=FakeConfig(), hardware=FakeHardware(hw))
        rsvc = rec.RecommendationService(svc)
        before = rsvc.recommend(settings={}, env={})
        self.assertTrue(any(r.id == "fps_cap" for r in before))
        rsvc.decline(["fps_cap"])
        after = rsvc.recommend(settings={}, env={})
        self.assertFalse(any(r.id == "fps_cap" for r in after))
        rsvc.clear_declined()
        self.assertTrue(any(r.id == "fps_cap" for r in rsvc.recommend(settings={}, env={})))

    def test_all_recommendation_i18n_keys_resolve_and_no_stale_strings(self) -> None:
        from radeonvi_launcher.i18n import Translator

        t = Translator(language="en")
        for hw in (
            _hw(device_id=0x73BF, arch="RDNA2", vram_gb=16, mesa="26.3.1"),
            _hw(device_id=0x744C, arch="RDNA3", discrete=True, vram_gb=8, governor="powersave"),
            _hw(device_id=0x7550, arch="RDNA4", vram_gb=16),
            _hw(device_id=0x15BF, arch="RDNA3", discrete=False, vram_gb=4, ram_gb=16, rebar=False),
        ):
            for r in rec.recommend(hw, only_changes=False, streaming_pressure=True, last_lab_fps=72.0):
                for lang in ("en", "hu"):
                    known = t.keys(lang)
                    self.assertIn(r.title_key, known, f"{lang} missing {r.title_key}")
                    if r.reason_key:
                        self.assertIn(r.reason_key, known, f"{lang} missing {r.reason_key}")
                if r.id == "sharpening_default":
                    for lang in ("en", "hu"):
                        self.assertNotIn("0.2", t.lookup(r.title_key, lang))
                        self.assertNotIn("0,2", t.lookup(r.title_key, lang))
                if r.id == "mip_bias_auto_soft":
                    self.assertEqual(r.reason_key, "setup.rec.reason.mip_bias_auto_soft")
                if r.id in ("dof_off", "heat_haze_off", "motion_blur_off"):
                    self.assertEqual(r.reason_key, f"setup.rec.reason.{r.id}")
