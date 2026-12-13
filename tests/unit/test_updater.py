# SPDX-License-Identifier: GPL-3.0-or-later
# Partly adapted from freaky-larp's test_updater.py
# (https://gitlab.com/freaky-larp-group/freaky-larp @ 1d40a7e), GPL-3.0.
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from radeonvi_launcher.core import updater as upd
from radeonvi_launcher.core.github import GitHubClient, GitHubError
from radeonvi_launcher.core.services import FakeConfig, FakeLauncher, Services, UpdaterService
from radeonvi_launcher.core.types import ProcessState, TaskKind, UpdateChannel
from radeonvi_launcher.paths import Paths
from tests.unit.dist_support import asset_json, fake_appimage, sha256, write_listing

APP = upd.APPIMAGE_ASSET


class UpdaterTestBase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.paths = Paths.from_env({}, home=self.root / "home")
        self.appdir = self.root / "Apps"
        self.appdir.mkdir()
        self.current = fake_appimage(self.appdir / APP, "0.1.0")
        self.assets = self.root / "assets"
        self.assets.mkdir()
        upd.ACTIVITIES.clear()
        self.addCleanup(upd.ACTIVITIES.clear)

    def publish(self, releases: list[tuple[str, bool, str]], *, bad_sum: bool = False, drop: str = "") -> str:
        """releases: (tag, prerelease, version printed by the new AppImage)."""
        listing = []
        for tag, pre, prints in releases:
            d = self.assets / tag
            d.mkdir(exist_ok=True)
            app = fake_appimage(d / APP, prints)
            sums = d / "SHA256SUMS"
            digest = "0" * 64 if bad_sum else sha256(app.read_bytes())
            sums.write_text(f"{digest}  {APP}\n")
            assets = [asset_json(app), asset_json(sums)]
            assets = [a for a in assets if a["name"] != drop]
            listing.append({"tag_name": tag, "prerelease": pre, "assets": assets, "body": "- notes"})
        return write_listing(self.root / "api", "Andbal23/RadeonVI-Launcher", listing)

    def make(self, api_root: str, *, env=None, config=None, version="0.1.0", **kw) -> upd.Updater:
        client = GitHubClient(
            "Andbal23/RadeonVI-Launcher", cache_dir=self.paths.github_cache_dir, api_root=api_root, min_interval=0
        )
        return upd.Updater(
            self.paths,
            config if config is not None else FakeConfig(self.paths.launcher_json),
            env={"APPIMAGE": str(self.current)} if env is None else env,
            client=client,
            current_version=version,
            **kw,
        )


class CheckTest(UpdaterTestBase):
    def test_protocol(self) -> None:
        u = self.make(self.publish([]))
        self.assertIsInstance(u, UpdaterService)

    def test_channels_and_version_compare(self) -> None:
        root = self.publish([("v0.2.0", False, "0.2.0"), ("v0.3.0-beta.1", True, "0.3.0-beta.1"), ("v0.1.0", False, "0.1.0")])
        cfg = FakeConfig(self.paths.launcher_json)
        u = self.make(root, config=cfg)
        rel = u.check()
        assert rel is not None
        self.assertEqual(rel.tag, "v0.2.0")
        self.assertIsNotNone(cfg.get("update.last_check"))
        self.assertGreaterEqual(cfg.saves, 1)
        beta = u.check(channel=UpdateChannel.BETA)
        assert beta is not None
        self.assertEqual(beta.tag, "v0.3.0-beta.1")
        cfg.set("update.channel", "beta")
        self.assertEqual(u.channel(), UpdateChannel.BETA)
        self.assertEqual(u.check().tag, "v0.3.0-beta.1")  # type: ignore[union-attr]
        self.assertIsNone(self.make(root, version="0.2.0").check())
        self.assertIsNone(self.make(root, version="0.9.0").check())

    def test_skipped_versions(self) -> None:
        root = self.publish([("v0.2.0", False, "0.2.0")])
        cfg = FakeConfig(self.paths.launcher_json, data={"update": {"skipped": ["v0.2.0"]}})
        u = self.make(root, config=cfg)
        self.assertIsNone(u.check())
        self.assertEqual(u.check(force=True).tag, "v0.2.0")  # type: ignore[union-attr]

    def test_release_without_sums_is_ignored(self) -> None:
        root = self.publish([("v0.2.0", False, "0.2.0")], drop="SHA256SUMS")
        self.assertIsNone(self.make(root).check())

    def test_network_error_without_cache_raises(self) -> None:
        u = self.make((self.root / "nowhere").as_uri())
        with self.assertRaises(GitHubError):
            u.check()


class CanUpdateTest(UpdaterTestBase):
    def test_reasons(self) -> None:
        root = self.publish([])
        self.assertEqual(self.make(root, env={}).can_self_update(), (False, "updater.reason.not_appimage"))
        self.assertEqual(
            self.make(root, env={"APPIMAGE": "relative/x"}).can_self_update()[1], "updater.reason.not_appimage"
        )
        self.assertEqual(
            self.make(root, env={"APPIMAGE": str(self.root / "gone.AppImage")}).can_self_update()[1],
            "updater.reason.not_appimage",
        )
        self.assertEqual(self.make(root).can_self_update(), (True, ""))
        running = self.make(root, game_running=lambda: True)
        self.assertEqual(running.can_self_update(), (False, "updater.reason.busy"))
        with upd.activity("bench"):
            self.assertEqual(self.make(root).can_self_update(), (False, "updater.reason.busy"))
            self.assertEqual(upd.busy_activities(), ("bench",))
        self.assertEqual(upd.busy_activities(), ())

    def test_read_only_dir(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root ignores directory permissions")
        os.chmod(self.appdir, 0o555)
        self.addCleanup(os.chmod, self.appdir, 0o755)
        self.assertEqual(self.make(self.publish([])).can_self_update(), (False, "updater.reason.read_only"))

    def test_create_service_tracks_launcher_state(self) -> None:
        launcher = FakeLauncher(self.paths)
        services = Services.fake(self.paths, launcher=launcher)
        u = upd.create_service(services)
        self.assertEqual(u.busy_reason(), "")
        launcher.start(launcher.build_spec())
        self.assertEqual(launcher.state(), ProcessState.STARTING)
        self.assertEqual(u.busy_reason(), "game")


class ApplyTest(UpdaterTestBase):
    def test_apply_replaces_and_keeps_previous(self) -> None:
        root = self.publish([("v0.2.0", False, "0.2.0")])
        u = self.make(root)
        rel = u.check()
        assert rel is not None
        events = []
        path = u.apply(rel, emit=events.append)
        self.assertEqual(path, self.current)
        self.assertIn(b"0.2.0", self.current.read_bytes())
        self.assertEqual(self.current.stat().st_mode & 0o777, 0o755)
        previous = self.appdir / (APP + ".previous")
        self.assertIn(b"0.1.0", previous.read_bytes())
        stages = [e.stage for e in events if e.kind is TaskKind.STAGE]
        self.assertEqual(stages, [upd.stage_key(s) for s in upd.STAGES])
        self.assertEqual(events[-1].kind, TaskKind.DONE)
        self.assertEqual(sorted(p.name for p in self.appdir.iterdir()), [APP, APP + ".previous"])
        # a second update keeps exactly one .previous
        root = self.publish([("v0.3.0", False, "0.3.0")])
        u2 = self.make(root, version="0.2.0")
        u2.apply(u2.check())  # type: ignore[arg-type]
        self.assertIn(b"0.2.0", previous.read_bytes())
        self.assertEqual(len(list(self.appdir.iterdir())), 2)
        # restore swaps back
        self.assertTrue(u2.restore_previous())
        self.assertIn(b"0.2.0", self.current.read_bytes())
        self.assertIn(b"0.3.0", previous.read_bytes())
        self.assertTrue(os.access(self.current, os.X_OK))

    def test_apply_through_symlink(self) -> None:
        link = self.root / "link.AppImage"
        link.symlink_to(self.current)
        root = self.publish([("v0.2.0", False, "0.2.0")])
        u = self.make(root, env={"APPIMAGE": str(link)})
        u.apply(u.check())  # type: ignore[arg-type]
        self.assertTrue(link.is_symlink())
        self.assertIn(b"0.2.0", self.current.read_bytes())

    def assert_untouched(self) -> None:
        self.assertIn(b"0.1.0", self.current.read_bytes())
        self.assertEqual([p.name for p in self.appdir.iterdir()], [APP])

    def test_checksum_mismatch_leaves_original(self) -> None:
        root = self.publish([("v0.2.0", False, "0.2.0")], bad_sum=True)
        u = self.make(root)
        with self.assertRaises(upd.UpdateError) as cm:
            u.apply(u.check())  # type: ignore[arg-type]
        self.assertEqual(cm.exception.key, "updater.reason.checksum")
        self.assert_untouched()

    def test_github_digest_disagreement(self) -> None:
        root = self.publish([("v0.2.0", False, "0.2.0")])
        u = self.make(root)
        rel = u.check()
        assert rel is not None
        from dataclasses import replace

        bad = replace(rel, assets=tuple(replace(a, digest="sha256:" + "1" * 64) if a.name == APP else a for a in rel.assets))
        with self.assertRaises(upd.UpdateError) as cm:
            u.apply(bad)
        self.assertEqual(cm.exception.key, "updater.reason.checksum")
        self.assert_untouched()

    def test_wrong_version_or_broken_binary(self) -> None:
        root = self.publish([("v0.2.0", False, "0.1.5")])
        u = self.make(root)
        with self.assertRaises(upd.UpdateError) as cm:
            u.apply(u.check())  # type: ignore[arg-type]
        self.assertEqual(cm.exception.key, "updater.reason.version_mismatch")
        self.assert_untouched()

        def broken(path: Path) -> str:
            raise upd.UpdateError("did not start", key="updater.reason.version_mismatch")

        u2 = self.make(self.publish([("v0.2.0", False, "0.2.0")]), version_probe=broken)
        with self.assertRaises(upd.UpdateError):
            u2.apply(u2.check())  # type: ignore[arg-type]
        self.assert_untouched()

    def test_refusals(self) -> None:
        root = self.publish([("v0.2.0", False, "0.2.0")])
        rel = self.make(root).check()
        assert rel is not None
        with self.assertRaises(upd.UpdateError) as cm:
            self.make(root, env={}).apply(rel)
        self.assertEqual(cm.exception.key, "updater.reason.not_appimage")
        with self.assertRaises(upd.UpdateError) as cm:
            self.make(root, game_running=lambda: True).apply(rel)
        self.assertEqual(cm.exception.key, "updater.reason.busy")
        with upd.activity("engine.build"), self.assertRaises(upd.UpdateError):
            self.make(root).apply(rel)
        self.assert_untouched()

    def test_failed_replace_restores_original(self) -> None:
        root = self.publish([("v0.2.0", False, "0.2.0")])
        u = self.make(root)
        rel = u.check()
        real_replace = os.replace
        calls = []

        def flaky(src, dst):
            calls.append((str(src), str(dst)))
            if str(src).endswith(upd.PART_NAME):
                raise OSError("disk full")
            return real_replace(src, dst)

        with patch.object(upd.os, "replace", flaky), self.assertRaises(OSError):
            u.apply(rel)  # type: ignore[arg-type]
        self.assert_untouched()

    def test_install_dir_and_repoint(self) -> None:
        root = self.publish([("v0.2.0", False, "0.2.0")])

        class Integ:
            def __init__(self) -> None:
                self.paths: list[Path] = []

            def repoint(self, p: Path) -> None:
                self.paths.append(p)

        integ = Integ()
        u = self.make(root, integrator=lambda: integ)
        dest = self.root / "home" / "Applications"
        path = u.apply(u.check(), install_dir=dest)  # type: ignore[arg-type]
        self.assertEqual(path, dest / APP)
        self.assertIn(b"0.2.0", path.read_bytes())
        self.assertEqual(integ.paths, [path])
        self.assert_untouched()

    def test_restore_without_previous(self) -> None:
        u = self.make(self.publish([]))
        self.assertFalse(u.has_previous())
        self.assertFalse(u.restore_previous())
        self.assertFalse(self.make(self.publish([]), env={}).restore_previous())

    def test_probe_version_real_subprocess(self) -> None:
        out = upd.probe_version(fake_appimage(self.root / "v.AppImage", "9.9.9"))
        self.assertIn("9.9.9", out)
        with self.assertRaises(upd.UpdateError):
            upd.probe_version(fake_appimage(self.root / "bad.AppImage", "1", exit_code=3))

    def test_restart_argv(self) -> None:
        u = self.make(self.publish([]))
        self.assertEqual(u.restart_argv(["--x"]), [str(self.current), "--x"])
        with self.assertRaises(upd.UpdateError):
            self.make(self.publish([]), env={}).restart_argv()

    def test_update_information(self) -> None:
        self.assertEqual(
            upd.UPDATE_INFORMATION,
            "gh-releases-zsync|Andbal23|RadeonVI-Launcher|latest|RadeonVI-Launcher-x86_64.AppImage.zsync",
        )


if __name__ == "__main__":
    unittest.main()
