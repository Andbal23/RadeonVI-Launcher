# SPDX-License-Identifier: GPL-3.0-or-later
"""core.readiness: checks, fix policy, root confirm gate, --check/--print-env parsing."""

from __future__ import annotations

import unittest
from pathlib import Path

from radeonvi_launcher.core import readiness
from radeonvi_launcher.core.services import FakeConfig, FakeEngine, FakeHardware, FakeProton, Services, fake_runner
from radeonvi_launcher.core.types import (
    CheckContext,
    CheckGroup,
    CheckResult,
    CheckStatus,
    CommandResult,
    EngineInfo,
    EngineMode,
    FixPlan,
    GpuInfo,
    HardwareInfo,
    ProtonInstall,
    ProtonKind,
)
from radeonvi_launcher.paths import Paths
from tests.unit.fixtures import home_env, temp_home


def _ready_tree(home: Path) -> tuple[Paths, Services, CheckContext]:
    paths = Paths.from_env(home_env(home), home=home)
    game_dir = home / "Games" / "PortWatch"
    game_dir.mkdir(parents=True)
    (game_dir / readiness.GAME_EXE).write_bytes(b"MZ")
    (game_dir / readiness.GAME_CONFIG).write_text("<Game/>", encoding="utf-8")

    engine_dir = home / "engine"
    (engine_dir / "scripts").mkdir(parents=True)
    run_sh = engine_dir / "scripts" / "run-linux.sh"
    run_sh.write_text("#!/bin/bash\n# --print-env d3d12core=n vkd3d-proton\n", encoding="utf-8")
    exe = engine_dir / "vodka.exe"
    exe.write_bytes(b"MZ")
    dxil = engine_dir / "shader-replace"
    (dxil / "heap-2097152").mkdir(parents=True)
    (dxil / "a.compute.dxil").write_bytes(b"DXBC")
    (dxil / "heap-2097152" / "a.compute.dxil").write_bytes(b"DXBC")

    proton_dir = paths.proton_dir / "GE-Proton11-17"
    (proton_dir / "files" / "bin").mkdir(parents=True)
    wine = proton_dir / "files" / "bin" / "wine"
    wine.write_text("#!/bin/sh\n", encoding="utf-8")
    wine.chmod(0o755)
    vk_dir = proton_dir / "files" / "lib" / "wine" / "vkd3d-proton" / "x86_64-windows"
    vk_dir.mkdir(parents=True)
    (vk_dir / "d3d12.dll").write_bytes(b"MZ" + b"\x00" * 0x50 + b"vkd3d-proton v3.2\x00")
    (vk_dir / "d3d12core.dll").write_bytes(b"MZ" + b"\x00" * 0x50 + b"vkd3d-proton v3.2\x00")

    from radeonvi_launcher.core import runtimes as rtmod

    rt_dir = paths.runtime_dir
    for comp in rtmod.MANIFEST:
        folder = rt_dir / comp.folder if comp.folder else rt_dir
        folder.mkdir(parents=True, exist_ok=True)
        for rf in comp.files:
            (folder / rf.name).write_bytes(b"MZ")

    # Root fake binaries & /dev/ntsync & os-release
    (home / "usr" / "bin").mkdir(parents=True)
    for tool in ("gamemoderun", "gamemoded", "gamescope", "mangohud", "python3", "vulkaninfo"):
        t = home / "usr" / "bin" / tool
        t.write_text("#!/bin/sh\n", encoding="utf-8")
        t.chmod(0o755)
    (home / "usr" / "lib32").mkdir(parents=True)
    (home / "usr" / "lib32" / "libgamemodeauto.so.0").write_bytes(b"ELF")
    (home / "etc").mkdir(parents=True)
    (home / "etc" / "os-release").write_text('ID=cachyos\nID_LIKE=arch\n', encoding="utf-8")

    hw = HardwareInfo(
        gpus=(GpuInfo("0000:03:00.0", 0x1002, 0x73BF, "RX 6800 XT", "RDNA2", "amdgpu", True, 16 * 1024**3, 16 * 1024**3, True),),
        primary_index=0,
        governor="performance",
        ram_bytes=32 * 1024**3,
        kernel="6.14.0-cachyos",
        mesa_version="26.0.1",
        vulkan_driver="radv",
        session_type="wayland",
        ntsync_present=True,
        ntsync_rw=True,
    )
    runner = fake_runner({
        "vulkaninfo": CommandResult(("vulkaninfo",), 0, "GPU0:\n\tvendorID = 0x1002\n\tdeviceID = 0x73bf\n\tdriverName = radv\n\tdriverInfo = Mesa 26.0.1\n\tdeviceName = AMD Radeon RX 6800 XT\n"),
        "getent": CommandResult(("getent",), 2, "", ""),  # no gamemode group -> ok
        "gamescope": CommandResult(("gamescope",), 0, "gamescope 3.16.0\n"),
        "mangohud": CommandResult(("mangohud",), 0, "v0.8.1\n"),
        "python3": CommandResult(("python3",), 0, "Python 3.12.0\n"),
    })
    cfg = FakeConfig(
        paths.launcher_json,
        data={"schema_version": 1, "paths": {"game_dir": str(game_dir), "runtime_dir": str(rt_dir)}},
    )
    p = ProtonInstall("GE-Proton11-17", proton_dir, proton_dir, ProtonKind.GE, (11, 17))
    svc = Services.fake(
        paths,
        config=cfg,
        hardware=FakeHardware(hw),
        proton=FakeProton([p]),
        engine=FakeEngine(EngineInfo(mode=EngineMode.SOURCE, root=engine_dir, exe=exe, commit="abc1234")),
        run=runner,
    )
    return paths, svc, CheckContext(
        paths=paths,
        config=cfg.snapshot(),
        env={"PATH": str(home / "usr" / "bin"), "HOME": str(home)},
        root=Path("/"),
        sysfs=home / "sys",
        hardware=hw,
        run=runner,
    )


class ReadinessChecksTest(unittest.TestCase):
    def test_all_checks_run_and_pass_on_ready_tree(self) -> None:
        from unittest.mock import patch
        from radeonvi_launcher.core import runtimes as rtmod

        with temp_home() as home:
            paths, svc, ctx = _ready_tree(home)
            mgr = readiness.ReadinessManager(svc)
            # Without real pinned vendor DLL hashes, runtime_dlls flags hash mismatch:
            res_unverified = mgr.run(ids=["runtime_dlls"], ctx=ctx)
            self.assertEqual(res_unverified["runtime_dlls"].status, CheckStatus.NEEDS_ACTION)
            with (
                patch.object(rtmod, "verify", return_value=rtmod.RuntimeStatus(paths.runtime_dir, True)),
                patch.object(readiness, "free_bytes", return_value=50 * 1024**3),
                patch.object(readiness.hwmod, "ntsync_state", return_value=(True, True)),
            ):
                results = mgr.run(ctx=ctx)
            self.assertEqual(len(results), len(mgr.checks()))
            for cid, res in results.items():
                self.assertIn(res.status, (CheckStatus.READY, CheckStatus.OPTIONAL), f"{cid}: {res}")
            self.assertEqual(readiness.exit_code(mgr.checks(), results), 0)
            gate = readiness.play_gate(mgr, results)
            self.assertEqual(gate.state, "play")

    def test_root_fix_refuses_without_confirm_and_uses_pkexec(self) -> None:
        with temp_home() as home:
            _paths, svc, ctx = _ready_tree(home)
            mgr = readiness.ReadinessManager(svc)
            plan = mgr.plan("ntsync_load", ctx=ctx)
            self.assertTrue(plan.needs_root)
            self.assertIn("modprobe ntsync", plan.command_preview)

            with self.assertRaises(PermissionError):
                mgr.apply_fix("ntsync_load", ctx=ctx)

            seen_plans: list[FixPlan] = []
            ctx_deny = CheckContext(paths=ctx.paths, config=ctx.config, env=ctx.env, root=ctx.root,
                                    hardware=ctx.hardware, run=ctx.run,
                                    confirm=lambda p: seen_plans.append(p) or False)
            with self.assertRaises(PermissionError):
                mgr.apply_fix("ntsync_load", ctx=ctx_deny)
            self.assertEqual(len(seen_plans), 1)

    def test_parse_engine_check_and_print_env(self) -> None:
        out = "  [ok]   Proton   GE-Proton11-17\n  [warn] ntsync   not loaded\n  [FAIL] d3d12    missing\n"
        lines = readiness.parse_engine_check(out)
        self.assertEqual([(l.level, l.label) for l in lines], [("ok", "Proton"), ("warn", "ntsync"), ("fail", "d3d12")])

        env, cmd = readiness.parse_print_env("LARP_FSR4=int8\nCOMMAND=bash run-linux.sh --4k\n")
        self.assertEqual(env, {"LARP_FSR4": "int8"})
        self.assertEqual(cmd, "bash run-linux.sh --4k")

    def test_safe_fix_ids_and_play_gate_blocked(self) -> None:
        with temp_home() as home:
            paths = Paths.from_env(home_env(home), home=home)
            runner = fake_runner({
                "vulkaninfo": CommandResult(("vulkaninfo",), 0, "GPU0:\n\tvendorID = 0x1002\n\tdeviceID = 0x73bf\n\tdriverName = radv\n"),
            })
            svc = Services.fake(paths, run=runner)
            mgr = readiness.ReadinessManager(svc)
            ctx = CheckContext(paths=paths, config={}, env={"PATH": "/usr/bin"}, root=home, hardware=HardwareInfo(), run=runner)
            results = mgr.run(ids=["game_dir", "vulkan_radv"], ctx=ctx)
            self.assertEqual(results["game_dir"].status, CheckStatus.NEEDS_ACTION)
            self.assertEqual(readiness.exit_code(mgr.checks(), results), 1)
            safe = readiness.safe_fix_ids(mgr, results)
            self.assertIn("game_dir_scan", safe)
            gate = readiness.play_gate(mgr, results)
            self.assertEqual(gate.state, "fix_and_play")
            blocked_gate = readiness.play_gate(mgr, {"vulkan_radv": CheckResult(CheckStatus.NEEDS_ACTION, "not radv")})
            self.assertEqual(blocked_gate.state, "blocked")
            self.assertIn("vulkan_radv", blocked_gate.blocking)

    def test_d3dcompiler_47_check_states(self) -> None:
        from radeonvi_launcher.core import vkd3d as vkmod

        with temp_home() as home:
            paths, svc, ctx = _ready_tree(home)
            mgr = readiness.ReadinessManager(svc)
            sys32 = paths.engine_prefix / "drive_c" / "windows" / "system32"
            sys32.mkdir(parents=True, exist_ok=True)
            builtin_pe = b"MZ" + b"\x00" * (vkmod.MARKER_OFFSET - 2) + vkmod.WINE_BUILTIN_MARKER
            native_pe = b"MZ" + b"\x00" * 0x80

            # RDNA2 with Wine builtin in prefix: soft/informational OPTIONAL (LARP_RT_COPY_SRV=1 keeps RT on)
            (sys32 / "d3dcompiler_47.dll").write_bytes(builtin_pe)
            res_rdna2 = mgr.run(ids=["d3dcompiler_47"], ctx=ctx)["d3dcompiler_47"]
            self.assertEqual(res_rdna2.status, CheckStatus.OPTIONAL)

            # Non-RDNA2 with Wine builtin and no native runtime DLL: non-blocking NEEDS_ACTION
            rdna3_hw = HardwareInfo(
                gpus=(GpuInfo("0000:03:00.0", 0x1002, 0x744C, "RX 7900 XTX", "RDNA3", "amdgpu", True, 24 * 1024**3, 24 * 1024**3, True),),
                primary_index=0,
            )
            ctx_rdna3 = CheckContext(
                paths=ctx.paths,
                config=ctx.config,
                env=ctx.env,
                root=ctx.root,
                sysfs=ctx.sysfs,
                hardware=rdna3_hw,
                run=ctx.run,
            )
            res_rdna3 = mgr.run(ids=["d3dcompiler_47"], ctx=ctx_rdna3)["d3dcompiler_47"]
            self.assertEqual(res_rdna3.status, CheckStatus.NEEDS_ACTION)
            # Non-blocking: PlayGate stays "play" and exit_code stays 0
            self.assertEqual(readiness.play_gate(mgr, {"d3dcompiler_47": res_rdna3}).state, "play")
            self.assertEqual(readiness.exit_code(mgr.checks(), {"d3dcompiler_47": res_rdna3}), 0)

            # Native DLL placed in runtime/: READY with auto-sync warning while prefix holds builtin
            (paths.runtime_dir / "d3dcompiler_47.dll").write_bytes(native_pe)
            res_sync = mgr.run(ids=["d3dcompiler_47"], ctx=ctx_rdna3)["d3dcompiler_47"]
            self.assertEqual(res_sync.status, CheckStatus.READY)
            self.assertIn("setup.d3dcompiler_47.warn.prefix_synced", res_sync.data.get("warnings", ()))

            # Native DLL in prefix: READY
            (sys32 / "d3dcompiler_47.dll").write_bytes(native_pe)
            res_native = mgr.run(ids=["d3dcompiler_47"], ctx=ctx_rdna3)["d3dcompiler_47"]
            self.assertEqual(res_native.status, CheckStatus.READY)
