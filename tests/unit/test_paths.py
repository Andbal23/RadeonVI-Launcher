import os
import unittest
from datetime import datetime, timezone
from pathlib import Path

from radeonvi_launcher.paths import (
    ENGINE_SLUG,
    TITLE_ID,
    Paths,
    ProtectedPathError,
    is_within,
    resource_dir,
    utc_stamp,
)
from tests.unit.fixtures import home_env, temp_home

HOME = Path("/home/user")


class DefaultsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.p = Paths.from_env({"HOME": str(HOME)})

    def test_xdg_defaults(self) -> None:
        self.assertEqual(self.p.config_home, HOME / ".config")
        self.assertEqual(self.p.data_home, HOME / ".local/share")
        self.assertEqual(self.p.cache_home, HOME / ".cache")
        self.assertEqual(self.p.state_home, HOME / ".local/state")

    def test_launcher_locations(self) -> None:
        p = self.p
        self.assertEqual(p.launcher_json, HOME / ".config/radeonvi-launcher/launcher.json")
        self.assertEqual(p.mangohud_conf, HOME / ".config/radeonvi-launcher/mangohud.conf")
        self.assertEqual(p.engines_dir, HOME / ".local/share/radeonvi-launcher/engines")
        self.assertEqual(p.engine_dir("v0.6.3"), p.engines_dir / "v0.6.3")
        self.assertEqual(p.source_checkout_dir, HOME / ".local/share/radeonvi-launcher/src/RadeonVI")
        self.assertEqual(p.vkd3d_dir("2.14.1"), HOME / ".local/share/radeonvi-launcher/vkd3d-proton/2.14.1")
        self.assertEqual(p.runtime_dir, HOME / ".local/share/radeonvi-launcher/runtime")
        self.assertEqual(p.save_backups_dir, HOME / ".local/share/radeonvi-launcher/save-backups")
        self.assertEqual(p.downloads_dir, HOME / ".cache/radeonvi-launcher/downloads")
        self.assertEqual(p.github_cache_dir, HOME / ".cache/radeonvi-launcher/github")
        self.assertEqual(p.launcher_log, HOME / ".local/state/radeonvi-launcher/logs/launcher.log")
        self.assertEqual(p.latest_play_log.name, "latest-play.log")
        self.assertEqual(p.last_session_json, HOME / ".local/state/radeonvi-launcher/last_session.json")

    def test_engine_locations_match_run_linux_sh(self) -> None:
        p = self.p
        self.assertEqual(p.linux_env, HOME / ".config" / ENGINE_SLUG / "linux.env")
        self.assertEqual(p.linux_env_backup.name, "linux.env.bak")
        self.assertEqual(p.engine_data_root, HOME / ".local/share/vodka-linux-amd/data")
        self.assertEqual(p.engine_cache_root, HOME / ".cache/vodka-linux-amd")
        self.assertEqual(p.engine_compat_data, HOME / ".local/share/vodka-linux-amd/proton_compat")
        self.assertEqual(p.engine_prefix, HOME / ".local/share/vodka-linux-amd/proton_compat/pfx")
        self.assertEqual(p.saves_dir, p.engine_data_root / TITLE_ID)
        self.assertEqual(p.settings_ini, p.saves_dir / "settings.ini")
        self.assertEqual(p.milestones_json, HOME / ".local/state/vodka-linux-amd/milestones.json")

    def test_timestamped_logs(self) -> None:
        when = datetime(2026, 12, 12, 10, 15, 0, tzinfo=timezone.utc)
        self.assertEqual(self.p.play_log(when).name, "play-20261212T101500Z.log")
        self.assertEqual(self.p.build_log(when).name, "build-20261212T101500Z.log")
        self.assertEqual(self.p.bench_log(when).name, "bench-20261212T101500Z.log")


class OverridesTest(unittest.TestCase):
    def test_absolute_xdg_overrides(self) -> None:
        env = {
            "HOME": "/home/user",
            "XDG_CONFIG_HOME": "/cfg",
            "XDG_DATA_HOME": "/data",
            "XDG_CACHE_HOME": "/cache",
            "XDG_STATE_HOME": "/state",
        }
        p = Paths.from_env(env)
        self.assertEqual(p.config_dir, Path("/cfg/radeonvi-launcher"))
        self.assertEqual(p.linux_env, Path("/cfg/vodka-linux-amd/linux.env"))
        self.assertEqual(p.data_dir, Path("/data/radeonvi-launcher"))
        self.assertEqual(p.engine_data_root, Path("/data/vodka-linux-amd/data"))
        self.assertEqual(p.engine_cache_root, Path("/cache/vodka-linux-amd"))
        self.assertEqual(p.state_dir, Path("/state/radeonvi-launcher"))

    def test_relative_xdg_values_are_ignored(self) -> None:
        p = Paths.from_env({"HOME": "/home/user", "XDG_CONFIG_HOME": "relative/cfg", "XDG_DATA_HOME": ""})
        self.assertEqual(p.config_home, Path("/home/user/.config"))
        self.assertEqual(p.data_home, Path("/home/user/.local/share"))

    def test_engine_env_overrides(self) -> None:
        env = {
            "HOME": "/home/user",
            "LARP_DATA_LINUX": "/games/data",
            "LARP_CACHE_LINUX": "/fast/cache",
            "STEAM_COMPAT_DATA_PATH": "/compat",
        }
        p = Paths.from_env(env)
        self.assertEqual(p.saves_dir, Path("/games/data") / TITLE_ID)
        self.assertEqual(p.engine_cache_root, Path("/fast/cache"))
        self.assertEqual(p.engine_prefix, Path("/compat/pfx"))
        p2 = Paths.from_env({**env, "WINEPREFIX": "/pfx"})
        self.assertEqual(p2.engine_prefix, Path("/pfx"))

    def test_explicit_home_wins(self) -> None:
        p = Paths.from_env({"HOME": "/elsewhere"}, home="/home/user")
        self.assertEqual(p.home, Path("/home/user"))
        with self.assertRaises(ValueError):
            Paths.from_env({}, home="relative")

    def test_tag_and_version_components_are_validated(self) -> None:
        p = Paths.from_env({"HOME": "/home/user"})
        for bad in ("", ".", "..", "../x", "a/b", "x\x00"):
            with self.assertRaises(ValueError):
                p.engine_dir(bad)
            with self.assertRaises(ValueError):
                p.vkd3d_dir(bad)


class ProtectionTest(unittest.TestCase):
    def test_saves_are_protected(self) -> None:
        with temp_home() as home:
            p = Paths.from_env(home_env(home))
            save_file = p.saves_dir / "saves" / "slot0.sav"
            self.assertTrue(p.is_protected(save_file))
            self.assertTrue(p.is_protected(p.saves_dir))
            self.assertFalse(p.is_protected(p.save_backups_dir / "backup.zip"))
            self.assertFalse(p.is_protected(p.engine_data_root / "other"))
            with self.assertRaises(ProtectedPathError):
                p.assert_writable(save_file)
            with self.assertRaises(ProtectedPathError):
                p.assert_writable(p.saves_dir / "x" / ".." / "y")
            p.assert_writable(p.save_backups_dir / "backup.zip")

    def test_symlink_into_saves_is_protected(self) -> None:
        with temp_home() as home:
            p = Paths.from_env(home_env(home))
            p.saves_dir.mkdir(parents=True)
            link = home / "innocent"
            link.symlink_to(p.saves_dir)
            self.assertTrue(p.is_protected(link / "file.sav"))
            with self.assertRaises(ProtectedPathError):
                p.assert_writable(link / "file.sav")

    def test_allow_list_is_exact_files_only(self) -> None:
        p = Paths.from_env({"HOME": "/home/user"})
        p.assert_writable(p.settings_ini, allow=(p.settings_ini,))
        with self.assertRaises(ProtectedPathError):
            p.assert_writable(p.saves_dir / "saves" / "slot0.sav", allow=(p.settings_ini,))
        with self.assertRaises(ProtectedPathError):
            p.assert_writable(p.saves_dir, allow=(p.saves_dir,))

    def test_ensure_creates_only_launcher_dirs(self) -> None:
        with temp_home() as home:
            p = Paths.from_env(home_env(home))
            p.ensure()
            for d in p.launcher_dirs():
                self.assertTrue(d.is_dir(), d)
                self.assertIn("radeonvi-launcher", d.parts)
            self.assertFalse(p.engine_data_root.exists())
            self.assertFalse(p.engine_config_dir.exists())
            self.assertFalse(p.saves_dir.exists())


class HelpersTest(unittest.TestCase):
    def test_is_within(self) -> None:
        self.assertTrue(is_within("/a/b/c", "/a/b"))
        self.assertTrue(is_within("/a/b", "/a/b"))
        self.assertFalse(is_within("/a/bc", "/a/b"))
        self.assertFalse(is_within("/a/b/../c", "/a/b"))

    def test_utc_stamp_naive_is_utc(self) -> None:
        self.assertEqual(utc_stamp(datetime(2026, 1, 2, 3, 4, 5)), "20260102T030405Z")
        self.assertRegex(utc_stamp(), r"^\d{8}T\d{6}Z$")

    def test_resource_dir_points_into_package(self) -> None:
        i18n = resource_dir("i18n")
        self.assertTrue((i18n / "en" / "shell.json").is_file())
        self.assertTrue((i18n / "hu" / "shell.json").is_file())

    def test_default_env_is_os_environ(self) -> None:
        p = Paths.from_env()
        self.assertTrue(p.home.is_absolute())
        self.assertEqual(p.home, Path(os.environ.get("HOME") or os.path.expanduser("~")))


if __name__ == "__main__":
    unittest.main()
