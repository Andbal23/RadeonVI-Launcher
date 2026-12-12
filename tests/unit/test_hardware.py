import tempfile
import unittest
from pathlib import Path

from radeonvi_launcher.core import hardware as hw
from radeonvi_launcher.core.services import fake_runner
from radeonvi_launcher.core.types import CommandResult, GpuInfo, HardwareInfo
from tests.unit.fixtures import fixture
from tests.unit.fixtures.sysfs import (
    GIB,
    MIB,
    add_cpufreq,
    add_file,
    add_gpu,
    add_ntsync,
    add_proc,
    rdna2_world,
)


def vk(name: str) -> str:
    return fixture("vulkaninfo", name).read_text(encoding="utf-8")


class ArchTableTest(unittest.TestCase):
    def test_discrete_ranges(self) -> None:
        cases = {
            0x731F: "RDNA1",
            0x73BF: "RDNA2",  # RX 6800 XT
            0x73DF: "RDNA2",  # RX 6700 XT
            0x743F: "RDNA2",  # RX 6500 XT (Navi 24)
            0x744C: "RDNA3",  # RX 7900 XTX
            0x7480: "RDNA3",
            0x7550: "RDNA4",  # RX 9070 XT
            0x7590: "RDNA4",
            0x6FDF: "unknown",  # Polaris
        }
        for dev, arch in cases.items():
            with self.subTest(dev=hex(dev)):
                self.assertEqual(hw.gpu_arch(0x1002, dev), arch)

    def test_apus_and_other_vendors(self) -> None:
        self.assertEqual(hw.gpu_arch(0x1002, 0x163F), "RDNA2")  # Steam Deck
        self.assertEqual(hw.gpu_arch(0x1002, 0x15BF), "RDNA3")
        self.assertEqual(hw.gpu_arch(0x1002, 0x1638), "unknown")  # Vega APU
        self.assertTrue(hw.is_amd_apu(0x1002, 0x164E))
        self.assertFalse(hw.is_amd_apu(0x1002, 0x73BF))
        self.assertEqual(hw.gpu_arch(0x10DE, 0x2684), "unknown")


class VulkaninfoParseTest(unittest.TestCase):
    def test_summary_rdna2(self) -> None:
        devs = hw.parse_vulkaninfo_summary(vk("summary_rdna2.txt"))
        self.assertEqual(len(devs), 2)
        gpu, cpu = devs
        self.assertEqual((gpu.vendor_id, gpu.device_id), (0x1002, 0x73BF))
        self.assertTrue(gpu.is_radv)
        self.assertFalse(gpu.is_cpu)
        self.assertEqual(gpu.mesa_version, "26.0.1")
        self.assertEqual(gpu.api_version, "1.4.335")
        self.assertTrue(cpu.is_cpu)
        self.assertFalse(cpu.is_radv)

    def test_summary_variants(self) -> None:
        devs = hw.parse_vulkaninfo_summary(vk("summary_igpu_dgpu.txt"))
        self.assertEqual([d.device_type.rsplit("_", 2)[-2] for d in devs], ["DISCRETE", "INTEGRATED"])
        self.assertEqual(devs[0].mesa_version, "25.2.3")
        amdvlk = hw.parse_vulkaninfo_summary(vk("summary_amdvlk.txt"))[0]
        self.assertFalse(amdvlk.is_radv)
        self.assertEqual(amdvlk.mesa_version, "")
        self.assertEqual(hw.parse_vulkaninfo_summary(""), ())
        self.assertEqual(hw.parse_vulkaninfo_summary("garbage\nno devices"), ())

    def test_mesa_version_from(self) -> None:
        self.assertEqual(hw.mesa_version_from("Mesa 26.0.1-arch1.1 (LLVM 20)"), "26.0.1")
        self.assertEqual(hw.mesa_version_from("Mesa 25.3.0-devel (git-abc)"), "25.3.0")
        self.assertEqual(hw.mesa_version_from("Mesa 24.1"), "24.1")
        self.assertEqual(hw.mesa_version_from("2024.Q4.1"), "")

    def test_rebar_from_memory_properties(self) -> None:
        self.assertEqual(dict(hw.parse_vulkaninfo_rebar(vk("full_rebar_on.txt"))), {0: True})
        self.assertEqual(dict(hw.parse_vulkaninfo_rebar(vk("full_rebar_off.txt"))), {0: False})
        self.assertEqual(dict(hw.parse_vulkaninfo_rebar("")), {})


class RebarStateTest(unittest.TestCase):
    def test_rules(self) -> None:
        self.assertTrue(hw.rebar_state(16 * GIB, 16 * GIB, None))
        self.assertTrue(hw.rebar_state(16 * GIB, None, 16 * GIB))
        self.assertTrue(hw.rebar_state(24 * GIB, None, 8 * GIB))  # >= 2 GiB counts
        self.assertFalse(hw.rebar_state(16 * GIB, 256 * MIB, None))
        self.assertFalse(hw.rebar_state(16 * GIB, None, 256 * MIB))
        self.assertIsNone(hw.rebar_state(16 * GIB, None, None))
        self.assertIsNone(hw.rebar_state(16 * GIB, 1 * GIB, None))


class ProbeGpusTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.sysfs = self.base / "sys"
        self.root = self.base / "root"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_rdna2_rebar_on(self) -> None:
        rdna2_world(self.sysfs, self.root, rebar=True)
        gpus = hw.probe_gpus(self.sysfs)
        self.assertEqual(len(gpus), 1)  # connectors (card1-DP-1) skipped
        g = gpus[0]
        self.assertEqual(g.arch, "RDNA2")
        self.assertEqual(g.driver, "amdgpu")
        self.assertEqual(g.pci_slot, "0000:03:00.0")
        self.assertEqual(g.vram_bytes, 16 * GIB)
        self.assertEqual(g.bar0_bytes, 16 * GIB)
        self.assertTrue(g.rebar)
        self.assertTrue(g.discrete)
        self.assertEqual(g.render_node, "/dev/dri/renderD128")

    def test_rdna2_rebar_off(self) -> None:
        rdna2_world(self.sysfs, self.root, rebar=False)
        self.assertFalse(hw.probe_gpus(self.sysfs)[0].rebar)

    def test_rebar_unknown_without_sysfs_files(self) -> None:
        add_gpu(self.sysfs, 0, device=0x7550, vram=16 * GIB)
        self.assertIsNone(hw.probe_gpus(self.sysfs)[0].rebar)

    def test_igpu_plus_dgpu_primary_is_discrete(self) -> None:
        add_gpu(self.sysfs, 0, device=0x164E, slot="0000:10:00.0", vram=512 * MIB, render=129)
        add_gpu(self.sysfs, 1, device=0x744C, slot="0000:03:00.0", vram=24 * GIB, visible=24 * GIB)
        gpus = hw.probe_gpus(self.sysfs)
        self.assertEqual([g.discrete for g in gpus], [False, True])
        idx = hw.primary_gpu_index(gpus)
        self.assertEqual(gpus[idx].device_id, 0x744C)
        self.assertEqual(gpus[idx].arch, "RDNA3")

    def test_amd_preferred_over_nvidia(self) -> None:
        add_gpu(self.sysfs, 0, vendor=0x10DE, device=0x2684, driver="nvidia", vram=None, slot="0000:01:00.0")
        add_gpu(self.sysfs, 1, device=0x7550, vram=16 * GIB, slot="0000:03:00.0")
        gpus = hw.probe_gpus(self.sysfs)
        self.assertTrue(gpus[hw.primary_gpu_index(gpus)].is_amd)
        self.assertIsNone(gpus[0].rebar)  # only judged for AMD

    def test_no_drm(self) -> None:
        self.assertEqual(hw.probe_gpus(self.sysfs), ())
        self.assertIsNone(hw.primary_gpu_index(()))


class ProbeTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.sysfs = self.base / "sys"
        self.root = self.base / "root"
        rdna2_world(self.sysfs, self.root)
        add_ntsync(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_full_probe(self) -> None:
        info = hw.probe(
            sysfs=self.sysfs,
            root=self.root,
            env={"XDG_SESSION_TYPE": "Wayland", "XDG_CURRENT_DESKTOP": "KDE"},
            vulkaninfo_text=vk("summary_rdna2.txt"),
        )
        g = info.gpu
        assert g is not None
        self.assertEqual(g.name, "AMD Radeon RX 6800 XT")
        self.assertEqual(info.mesa_version, "26.0.1")
        self.assertEqual(info.vulkan_driver, "radv")
        self.assertEqual(info.cpu_model, "AMD Ryzen 7 5700X 8-Core Processor")
        self.assertEqual(info.cpu_threads, 16)
        self.assertEqual(info.governor, "powersave")
        self.assertEqual(info.epp, "balance_performance")
        self.assertEqual(info.scaling_driver, "amd-pstate-epp")
        self.assertEqual(info.ram_bytes, 32 * GIB)
        self.assertEqual(info.kernel_version, (6, 18, 2))
        self.assertEqual(info.session_type, "wayland")
        self.assertEqual(info.desktop, "KDE")
        self.assertTrue(info.ntsync_present)
        self.assertTrue(info.ntsync_rw)
        self.assertEqual(hw.summary_line(info), "AMD Radeon RX 6800 XT · 16 GB · ReBAR on · Mesa 26.0.1")

    def test_runs_vulkaninfo_through_runner(self) -> None:
        run = fake_runner({"vulkaninfo": CommandResult(("vulkaninfo",), 0, vk("summary_rdna2.txt"))})
        info = hw.probe(sysfs=self.sysfs, root=self.root, env={}, run=run)
        self.assertEqual(info.mesa_version, "26.0.1")
        self.assertEqual(run.calls, [("vulkaninfo", "--summary")])  # type: ignore[attr-defined]

    def test_pci_ids_fallback_name(self) -> None:
        add_file(
            self.root,
            "/usr/share/hwdata/pci.ids",
            "# comment\n1002  Advanced Micro Devices, Inc. [AMD/ATI]\n"
            "\t73bf  Navi 21 [Radeon RX 6800/6800 XT / 6900 XT]\n\t\t1002 0e3a  sub\n"
            "10de  NVIDIA Corporation\n",
        )
        info = hw.probe(sysfs=self.sysfs, root=self.root, env={}, vulkaninfo_text="")
        assert info.gpu is not None
        self.assertEqual(info.gpu.name, "Radeon RX 6800/6800 XT / 6900 XT")
        self.assertEqual(info.mesa_version, "")

    def test_missing_everything_is_safe(self) -> None:
        empty = self.base / "empty"
        info = hw.probe(sysfs=empty, root=empty, env={}, vulkaninfo_text="")
        self.assertIsNone(info.gpu)
        self.assertEqual(info.kernel, "")
        self.assertEqual(info.cpu_threads, 0)
        self.assertFalse(info.ntsync_present)
        self.assertEqual(hw.summary_line(info), "")

    def test_ntsync_without_access(self) -> None:
        import os

        if os.geteuid() == 0:
            self.skipTest("root ignores file modes")
        add_ntsync(self.root, rw=False)
        self.assertEqual(hw.ntsync_state(self.root), (True, False))


class ServiceTest(unittest.TestCase):
    def test_cache_and_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            rdna2_world(base / "sys", base / "root")
            run = fake_runner({"vulkaninfo": CommandResult(("vulkaninfo",), 0, vk("summary_rdna2.txt"))})
            svc = hw.HardwareProbe(run=run, sysfs=base / "sys", root=base / "root", env={})
            a = svc.probe()
            b = svc.probe()
            self.assertIs(a, b)
            self.assertEqual(len(run.calls), 1)  # type: ignore[attr-defined]
            svc.probe(refresh=True)
            self.assertEqual(len(run.calls), 2)  # type: ignore[attr-defined]

    def test_vulkan_rebar_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            add_gpu(base / "sys", 0, device=0x7550)
            add_cpufreq(base / "sys")
            add_proc(base / "root")
            run = fake_runner({"vulkaninfo": CommandResult(("vulkaninfo",), 0, vk("full_rebar_off.txt"))})
            svc = hw.HardwareProbe(run=run, sysfs=base / "sys", root=base / "root", env={})
            self.assertFalse(svc.vulkan_rebar())

    def test_create_service(self) -> None:
        from radeonvi_launcher.core.services import Services

        svc = hw.create_service(Services.fake())
        self.assertIsInstance(svc, hw.HardwareProbe)


class HelpersTest(unittest.TestCase):
    def test_signature_changes_with_inputs(self) -> None:
        base = HardwareInfo(gpus=(GpuInfo("0", 0x1002, 0x73BF, vram_bytes=16 * GIB),), kernel="6.18.2-arch1")
        same = HardwareInfo(gpus=(GpuInfo("1", 0x1002, 0x73BF, vram_bytes=16 * GIB),), kernel="6.18.9")
        other_kernel = HardwareInfo(gpus=base.gpus, kernel="7.0.1")
        other_vram = HardwareInfo(gpus=(GpuInfo("0", 0x1002, 0x73BF, vram_bytes=8 * GIB),), kernel="6.18.2")
        sig = hw.hardware_signature(base)
        self.assertEqual(len(sig), 40)
        self.assertEqual(sig, hw.hardware_signature(same))
        self.assertNotEqual(sig, hw.hardware_signature(other_kernel))
        self.assertNotEqual(sig, hw.hardware_signature(other_vram))

    def test_format_bytes(self) -> None:
        self.assertEqual(hw.format_bytes(17163091968), "16 GB")
        self.assertEqual(hw.format_bytes(12 * GIB), "12 GB")
        self.assertEqual(hw.format_bytes(int(1.5 * GIB)), "1.5 GB")
        self.assertEqual(hw.format_bytes(256 * MIB), "256 MB")
        self.assertEqual(hw.format_bytes(None), "?")


class DetectAndTiersTest(unittest.TestCase):
    def test_parse_detect_line_and_tiers(self) -> None:
        real = (
            "tier=t1 gen=rdna2 gc=10.3.0 apu=0 pci=0000:07:00.0 did=73bf "
            "vram_mb=16368 rebar=1 ram_mb=32004 mesa=26.3.2 os=linux "
            "flatpak=0 gamescope=0 fsr4=off provider=none card_budget_mb=14732 res=3840x2160"
        )
        det_real = hw.parse_detect_line(real)
        assert det_real is not None
        self.assertEqual(det_real.tier, "t1")
        self.assertEqual(det_real.arch, "rdna2")
        self.assertEqual(det_real.gc, "10.3.0")
        self.assertTrue(det_real.discrete)
        self.assertEqual(det_real.pci, "0000:07:00.0")
        self.assertEqual(det_real.did, "73bf")
        self.assertEqual(det_real.vram_mib, 16368)
        self.assertTrue(det_real.rebar)
        self.assertEqual(det_real.ram_mib, 32004)
        self.assertEqual(det_real.mesa, "26.3.2")
        self.assertEqual(det_real.os_id, "linux")
        self.assertFalse(det_real.flatpak)
        self.assertFalse(det_real.gamescope)
        self.assertEqual(det_real.fsr4, "off")
        self.assertEqual(det_real.provider, "none")
        self.assertEqual(det_real.card_budget_mib, 14732)
        self.assertEqual(det_real.res, "3840x2160")

        line = "Tier: t1 rdna2 gc=10.3.0 dGPU vram=16368 rebar=1 ram=32100 mesa=26.3.1 os=cachyos"
        det = hw.parse_detect_line(line)
        assert det is not None
        self.assertEqual(det.tier, "t1")
        self.assertEqual(det.arch, "rdna2")
        self.assertEqual(det.gc, "10.3.0")
        self.assertTrue(det.discrete)
        self.assertEqual(det.vram_mib, 16368)
        self.assertTrue(det.rebar)
        self.assertEqual(det.ram_mib, 32100)
        self.assertEqual(det.mesa, "26.3.1")
        self.assertEqual(det.os_id, "cachyos")

        runner = fake_runner({"bash": CommandResult(("bash",), 0, line + "\n")})
        det2 = hw.run_detect(runner, "/fake/run-linux.sh")
        self.assertEqual(det2, det)

        apu_hw = HardwareInfo(gpus=(GpuInfo("0:0:0", 0x1002, 0x15BF, arch="RDNA3", discrete=False),), ram_bytes=16 * GIB)
        self.assertEqual(hw.hardware_tier(apu_hw), "t3")
        t1_hw = HardwareInfo(gpus=(GpuInfo("0:3:0", 0x1002, 0x73BF, arch="RDNA2", discrete=True, vram_bytes=16 * GIB),), ram_bytes=32 * GIB)
        self.assertEqual(hw.hardware_tier(t1_hw), "t1")

    def test_detect_os_steamos_and_bazzite(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "etc").mkdir()
            (root / "etc/os-release").write_text('ID=steamos\nID_LIKE=arch\n', encoding="utf-8")
            self.assertEqual(hw.detect_os(root), ("steamos", True, False))
            (root / "etc/os-release").write_text('ID=bazzite\nID_LIKE=fedora\n', encoding="utf-8")
            self.assertEqual(hw.detect_os(root), ("bazzite", False, True))


if __name__ == "__main__":
    unittest.main()
