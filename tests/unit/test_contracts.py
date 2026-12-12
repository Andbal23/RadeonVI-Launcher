"""Phase 0 frozen contracts: types, services, theme tokens, page registry (no Qt)."""

import json
import sys
import unittest
from pathlib import Path

from radeonvi_launcher.core.services import (
    SERVICE_FACTORIES,
    ConfigService,
    EngineService,
    FakeLauncher,
    HardwareService,
    LauncherService,
    ProtonService,
    ReadinessService,
    Services,
    UpdaterService,
    fake_runner,
    subprocess_runner,
)
from radeonvi_launcher.core.types import (
    CancelToken,
    Check,
    CheckContext,
    CheckGroup,
    CheckResult,
    CheckStatus,
    CommandResult,
    Fix,
    FixPlan,
    GpuInfo,
    HardwareInfo,
    LaunchSpec,
    ProcessState,
    ReleaseAsset,
    ReleaseInfo,
    TaskCancelled,
    TaskEvent,
    TaskKind,
    UpdateChannel,
    to_jsonable,
)
from radeonvi_launcher.paths import Paths
from radeonvi_launcher.ui import theme
from radeonvi_launcher.ui.pages import PAGE_IDS, PAGES, page, rail_pages

PATHS = Paths.from_env({"HOME": "/home/user"})


class TypesTest(unittest.TestCase):
    def test_check_result_is_frozen_and_normalized(self) -> None:
        r = CheckResult("needs_action", "setup.vkd3d.detail", "x", ["vkd3d_download"], {"n": 1})
        self.assertIs(r.status, CheckStatus.NEEDS_ACTION)
        self.assertEqual(r.fix_ids, ("vkd3d_download",))
        self.assertFalse(r.ok)
        with self.assertRaises(Exception):
            r.status = CheckStatus.READY  # type: ignore[misc]
        with self.assertRaises(TypeError):
            r.detail_args["n"] = 2  # type: ignore[index]
        self.assertTrue(r.detail_is_key)
        self.assertFalse(CheckResult(CheckStatus.READY, "Plain text detail.").detail_is_key)
        self.assertEqual(r.render_detail(lambda key, **kw: f"{key}:{kw['n']}"), "setup.vkd3d.detail:1")

    def test_json_roundtrip(self) -> None:
        r = CheckResult(CheckStatus.READY, value="GE-Proton11-17", fix_ids=("a",))
        data = json.loads(json.dumps(to_jsonable(r)))
        self.assertEqual(data["status"], "ready")
        self.assertEqual(data["fix_ids"], ["a"])
        hw = HardwareInfo(gpus=[GpuInfo("0000:03:00.0", 0x1002, 0x7550, arch="RDNA4")], kernel="7.3.7-zen1")
        self.assertEqual(json.loads(json.dumps(to_jsonable(hw)))["gpus"][0]["arch"], "RDNA4")
        self.assertEqual(hw.gpu.pci_id, "1002:7550")
        self.assertTrue(hw.gpu.is_amd)
        self.assertEqual(hw.kernel_version, (7, 3, 7))

    def test_task_event_factories(self) -> None:
        self.assertIs(TaskEvent.of_line("x").kind, TaskKind.LINE)
        self.assertEqual(TaskEvent.of_progress(2.0).fraction, 1.0)
        self.assertIsNone(TaskEvent.of_progress(None).fraction)
        self.assertEqual(TaskEvent.of_stage("updater.stage.verifying").stage, "updater.stage.verifying")
        self.assertIs(TaskEvent.of_done().kind, TaskKind.DONE)
        self.assertIs(TaskEvent("error", text="boom").kind, TaskKind.ERROR)

    def test_launch_spec_and_release(self) -> None:
        spec = LaunchSpec(["bash", "run-linux.sh"], {"A": "1"}, Path("/"), Path("/tmp/x.log"))
        self.assertEqual(spec.argv, ("bash", "run-linux.sh"))
        rel = ReleaseInfo("v0.1.1", assets=[ReleaseAsset("SHA256SUMS", "https://example.org/s")])
        self.assertEqual(rel.version, "0.1.1")
        self.assertIsNotNone(rel.asset("SHA256SUMS"))
        self.assertIsNone(rel.asset("missing"))

    def test_cancel_token(self) -> None:
        tok = CancelToken()
        tok.raise_if_cancelled()
        tok.cancel()
        self.assertTrue(tok.cancelled)
        with self.assertRaises(TaskCancelled):
            tok.raise_if_cancelled()

    def test_check_and_fix_abcs(self) -> None:
        class Demo(Check):
            id = "demo"
            group = CheckGroup.OPTIONAL
            title_key = "setup.check.demo.title"

            def run(self, ctx: CheckContext) -> CheckResult:
                return CheckResult(CheckStatus.OPTIONAL)

        class DemoFix(Fix):
            id = "demo_fix"
            title_key = "setup.fix.demo.title"
            safe = True

            def plan(self, ctx: CheckContext) -> FixPlan:
                return FixPlan(needs_root=False)

            def apply(self, ctx, emit) -> None:
                emit(TaskEvent.of_done())

        ctx = CheckContext(paths=PATHS)
        self.assertTrue(Demo().run(ctx).ok)
        events: list[TaskEvent] = []
        DemoFix().apply(ctx, events.append)
        self.assertEqual(len(events), 1)
        self.assertEqual(CheckContext(paths=PATHS, root=Path("/fx")).host_path("/sys/x"), Path("/fx/sys/x"))


class ServicesTest(unittest.TestCase):
    def test_fakes_satisfy_protocols(self) -> None:
        s = Services.fake(PATHS)
        pairs = [
            (ConfigService, s.config),
            (HardwareService, s.hardware),
            (ProtonService, s.proton),
            (ReadinessService, s.readiness),
            (EngineService, s.engine),
            (LauncherService, s.launcher),
            (UpdaterService, s.updater),
        ]
        for proto, impl in pairs:
            self.assertIsInstance(impl, proto, proto.__name__)
        self.assertEqual(s.faked, set(SERVICE_FACTORIES))

    def test_check_context(self) -> None:
        s = Services.fake(PATHS)
        s.config.set("paths.game_dir", "/games/x")
        ctx = s.check_context()
        self.assertEqual(ctx.config["paths"]["game_dir"], "/games/x")
        self.assertFalse(ctx.game_running)
        self.assertIs(ctx.paths, PATHS)

    def test_fake_launcher_state_machine(self) -> None:
        launcher = FakeLauncher(PATHS)
        spec = launcher.build_spec(preset="4k-hdr")
        launcher.start(spec)
        self.assertIs(launcher.state(), ProcessState.STARTING)
        launcher.simulate_running()
        launcher.stop()
        self.assertIs(launcher.state(), ProcessState.STOPPING)
        launcher.simulate_exit(0)
        self.assertIs(launcher.state(), ProcessState.IDLE)
        self.assertEqual(launcher.exit_code(), 0)

    def test_fake_readiness_root_fix_needs_confirm(self) -> None:
        class RootFix(Fix):
            id = "ntsync_modprobe"
            title_key = "setup.fix.ntsync.title"

            def plan(self, ctx):
                return FixPlan(needs_root=True, command_preview="pkexec modprobe ntsync")

            def apply(self, ctx, emit):
                raise AssertionError("not reached by the fake")

        s = Services.fake(PATHS)
        from radeonvi_launcher.core.services import FakeReadiness

        s.readiness = FakeReadiness(
            results={"ntsync": CheckResult(CheckStatus.NEEDS_ACTION, fix_ids=("ntsync_modprobe",))},
            fixes={"ntsync_modprobe": RootFix()},
        )
        s.readiness.run()
        with self.assertRaises(PermissionError):
            s.readiness.apply_fix("ntsync_modprobe", ctx=s.check_context())
        s.readiness.apply_fix("ntsync_modprobe", ctx=s.check_context(confirm=lambda plan: True))
        self.assertTrue(s.readiness.results()["ntsync"].ok)

    def test_fake_updater_channel(self) -> None:
        s = Services.fake(PATHS)
        s.updater.latest = ReleaseInfo("v0.1.1-beta", prerelease=True)
        self.assertIsNone(s.updater.check(channel=UpdateChannel.STABLE))
        self.assertIsNotNone(s.updater.check(channel=UpdateChannel.BETA))

    def test_runners(self) -> None:
        run = fake_runner({"vulkaninfo": CommandResult((), 0, "deviceName = AMD")})
        self.assertTrue(run(["/usr/bin/vulkaninfo", "--summary"]).ok)
        self.assertEqual(run(["missing"]).returncode, 127)
        self.assertEqual(subprocess_runner([sys.executable, "-c", "print('hi')"]).stdout.strip(), "hi")
        self.assertEqual(subprocess_runner(["/nonexistent/binary-xyz"]).returncode, 127)
        slow = subprocess_runner([sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.2)
        self.assertTrue(slow.timed_out)

    def test_create_with_fakes(self) -> None:
        s = Services.create(PATHS, allow_fakes=True, include_extra=False)
        self.assertIsNotNone(s.config)
        self.assertIsNotNone(s.launcher)


class ThemeTest(unittest.TestCase):
    def test_all_tokens_parse(self) -> None:
        for name, value in theme.TOKENS.items():
            theme.parse_color(value)
        self.assertEqual(theme.color("brand.red"), "#ED1C24")
        self.assertEqual(theme.with_alpha("brand.red", 0.14), "rgba(237, 28, 36, 0.140)")

    def test_spec_contrast_claims(self) -> None:
        self.assertGreaterEqual(theme.contrast_ratio("fg.muted", "bg.surface"), 4.5)
        self.assertGreaterEqual(theme.contrast_ratio("fg.onAccent", "accent.fill"), 4.5)
        self.assertGreaterEqual(theme.contrast_ratio("fg.primary", "bg.canvas"), 7.0)

    def test_stylesheet_has_no_unresolved_placeholders(self) -> None:
        qss = theme.stylesheet()
        self.assertNotIn("{", qss.replace("{\n", "").replace("{ ", ""))
        self.assertIn('QPushButton[variant="primary"]', qss)
        self.assertIn("#D7141E", qss)

    def test_pills_and_statuses(self) -> None:
        bg, fg = theme.pill_colors("ready")
        self.assertEqual(fg, theme.color("ok"))
        self.assertTrue(bg.startswith("rgba("))
        for status in CheckStatus:
            self.assertIn(status.value, theme.STATUS_TOKENS)


class PagesRegistryTest(unittest.TestCase):
    def test_registry(self) -> None:
        self.assertEqual(
            PAGE_IDS,
            ("play", "settings", "launch_options", "setup", "engine", "caches", "labs", "console", "about", "wizard"),
        )
        self.assertEqual(len(set(PAGE_IDS)), len(PAGE_IDS))
        self.assertNotIn("wizard", [p.id for p in rail_pages()])
        self.assertEqual(page("labs").owner, "E")
        for p in PAGES:
            self.assertTrue(p.module.startswith("radeonvi_launcher.ui.pages."))
            self.assertTrue(p.title_key.startswith("shell.nav."))
        with self.assertRaises(KeyError):
            page("nope")

    def test_headless_imports_do_not_import_qt(self) -> None:
        import subprocess

        src = str(Path(__file__).resolve().parents[2] / "src")
        code = (
            "import sys\n"
            "import radeonvi_launcher.__main__, radeonvi_launcher.paths, radeonvi_launcher.hostenv\n"
            "import radeonvi_launcher.i18n, radeonvi_launcher.core.types, radeonvi_launcher.core.services\n"
            "import radeonvi_launcher.ui.theme, radeonvi_launcher.ui.pages\n"
            "from radeonvi_launcher.i18n import tr; tr('shell.nav.play')\n"
            "sys.exit(1 if 'PySide6' in sys.modules else 0)\n"
        )
        proc = subprocess.run([sys.executable, "-c", code], env={"PYTHONPATH": src}, check=False)
        self.assertEqual(proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()
