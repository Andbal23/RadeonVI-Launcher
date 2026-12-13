# SPDX-License-Identifier: GPL-3.0-or-later
"""core.config: launcher.json defaults, validation, migrations, atomic save, engine env."""

from __future__ import annotations

import json
import os
import stat
import unittest
from pathlib import Path

from radeonvi_launcher.core import config as cfgmod
from radeonvi_launcher.core.config import ConfigError, LauncherConfig
from radeonvi_launcher.core.services import SERVICE_FACTORIES, ConfigService, Services
from radeonvi_launcher.paths import Paths
from tests.unit.fixtures import home_env, temp_home


def make(home: Path, environ: dict[str, str] | None = None) -> LauncherConfig:
    env = environ if environ is not None else home_env(home)
    return LauncherConfig(Paths.from_env(env, home=home), environ=env)


class DefaultsTest(unittest.TestCase):
    def test_missing_file_gives_defaults(self) -> None:
        with temp_home() as home:
            cfg = make(home)
            self.assertIsInstance(cfg, ConfigService)
            self.assertEqual(cfg.get("language"), "en")
            self.assertEqual(cfg.get("ui.minimize_on_play"), True)
            self.assertEqual(cfg.get("update.channel"), "stable")
            self.assertEqual(cfg.get("engines.keep"), 2)
            self.assertEqual(cfg.get("gamescope.mode"), "fullscreen")
            self.assertEqual(cfg.get("mangohud.preset"), "portwatch")
            self.assertIsNone(cfg.get("paths.game_dir"))
            self.assertEqual(cfg.get("no.such.key", "x"), "x")
            self.assertFalse(cfg.path.exists())
            self.assertEqual(cfg.snapshot()["schema_version"], cfgmod.SCHEMA_VERSION)

    def test_old_profile_is_migrated_without_overwriting_an_explicit_profile(self) -> None:
        old = {"schema_version": 1, "preset": "4k-sdr", "language": "hu"}
        migrated, _ = cfgmod.migrate(old)
        self.assertEqual(migrated["active_preset"], "4k-sdr")
        self.assertEqual(migrated["language"], "hu")
        migrated, _ = cfgmod.migrate(dict(old, active_preset="3440x1440"))
        self.assertEqual(migrated["active_preset"], "3440x1440")

    def test_mapping_get_merges_defaults(self) -> None:
        with temp_home() as home:
            cfg = make(home)
            cfg.set("ui.reduce_motion", True)
            ui = cfg.get("ui")
            self.assertEqual(ui["reduce_motion"], True)
            self.assertEqual(ui["backdrop"], True)
            ui["backdrop"] = False  # a copy: the config is unchanged
            self.assertTrue(cfg.get("ui.backdrop"))


class SetSaveTest(unittest.TestCase):
    def test_validation(self) -> None:
        with temp_home() as home:
            cfg = make(home)
            for key, bad in (
                ("language", "de"),
                ("update.channel", "nightly"),
                ("ui.reduce_motion", "yes"),
                ("engines.keep", 0),
                ("steam.users", [1]),
                ("gamescope.filter", "bicubic"),
                ("gamescope.sharpness", 21),
                ("paths.engine.mode", "zip"),
                ("ui", {"reduce_motion": 1}),
            ):
                with self.assertRaises(ConfigError, msg=key):
                    cfg.set(key, bad)
            with self.assertRaises(ConfigError):
                cfg.set("a..b", 1)
            with self.assertRaises(ConfigError):
                cfg.set("x", object())
            self.assertFalse(cfg.dirty)

    def test_save_round_trip_is_atomic_and_private(self) -> None:
        with temp_home() as home:
            cfg = make(home)
            cfg.set("paths.game_dir", "/home/user/Games/Example")
            cfg.set("update.skipped", ["v0.1.1"])
            cfg.set("future.thing", {"a": 1})  # unknown keys are allowed
            self.assertTrue(cfg.dirty)
            cfg.save()
            self.assertFalse(cfg.dirty)
            self.assertEqual(stat.S_IMODE(cfg.path.stat().st_mode), 0o600)
            data = json.loads(cfg.path.read_text(encoding="utf-8"))
            self.assertEqual(data["schema_version"], 1)
            self.assertEqual(data["paths"], {"game_dir": "/home/user/Games/Example"})
            self.assertNotIn("ui", data)  # defaults are not written
            self.assertEqual([p.name for p in cfg.path.parent.iterdir()], ["launcher.json"])
            again = make(home)
            self.assertEqual(again.get("paths.game_dir"), "/home/user/Games/Example")
            self.assertEqual(again.get("future.thing"), {"a": 1})

    def test_unset_restores_default(self) -> None:
        with temp_home() as home:
            cfg = make(home)
            cfg.set("ui.backdrop", False)
            cfg.unset("ui.backdrop")
            self.assertTrue(cfg.get("ui.backdrop"))

    def test_helpers(self) -> None:
        with temp_home() as home:
            cfg = make(home)
            cfg.decline_recommendations("sig1")
            cfg.decline_recommendations("sig1")
            self.assertEqual(cfg.get("recommendations.declined"), ["sig1"])
            self.assertTrue(cfg.recommendations_declined("sig1"))
            cfg.dismiss_banner("update:v1")
            self.assertTrue(cfg.banner_dismissed("update:v1"))
            self.assertFalse(cfg.banner_dismissed("other"))


class LoadTest(unittest.TestCase):
    def _write(self, home: Path, text: str) -> Path:
        path = Paths.from_env(home_env(home), home=home).launcher_json
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_corrupt_file_is_moved_aside(self) -> None:
        with temp_home() as home:
            path = self._write(home, "{not json")
            cfg = make(home)
            self.assertEqual(cfg.load_error, "settings.config.error.corrupt")
            self.assertFalse(path.exists())
            aside = [p.name for p in path.parent.iterdir()]
            self.assertEqual(len(aside), 1)
            self.assertTrue(aside[0].startswith("launcher.json.corrupt-"))
            self.assertEqual(cfg.get("language"), "en")

    def test_non_object_is_corrupt(self) -> None:
        with temp_home() as home:
            self._write(home, "[1, 2]")
            self.assertEqual(make(home).load_error, "settings.config.error.corrupt")

    def test_migration_from_v0(self) -> None:
        with temp_home() as home:
            self._write(home, json.dumps({"game_dir": "/g", "engine_dir": "/src", "lang": "hu"}))
            cfg = make(home)
            self.assertEqual(cfg.loaded_version, 0)
            self.assertTrue(cfg.dirty)
            self.assertEqual(cfg.get("paths.game_dir"), "/g")
            self.assertEqual(cfg.get("paths.engine.source_dir"), "/src")
            self.assertEqual(cfg.get("paths.engine.mode"), "source")
            self.assertEqual(cfg.get("language"), "hu")
            self.assertEqual(cfg.get("schema_version"), 1)

    def test_newer_schema_is_kept(self) -> None:
        with temp_home() as home:
            path = self._write(home, json.dumps({"schema_version": 7, "brand_new": {"x": 1}, "language": "en"}))
            cfg = make(home)
            self.assertEqual(cfg.loaded_version, 7)
            cfg.set("ui.backdrop", False)
            cfg.save()
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["schema_version"], 7)
            self.assertEqual(data["brand_new"], {"x": 1})

    def test_invalid_stored_values_fall_back_to_defaults(self) -> None:
        with temp_home() as home:
            self._write(home, json.dumps({"schema_version": 1, "language": "xx", "ui": {"backdrop": "no"}}))
            cfg = make(home)
            self.assertEqual(cfg.get("language"), "en")
            self.assertTrue(cfg.get("ui.backdrop"))
            self.assertTrue(cfg.dirty)

    def test_migrate_function(self) -> None:
        data, start = cfgmod.migrate({})
        self.assertEqual((data["schema_version"], start), (1, 0))
        data, start = cfgmod.migrate({"schema_version": 1, "x": 1})
        self.assertEqual((data, start), ({"schema_version": 1, "x": 1}, 1))


class EngineEnvTest(unittest.TestCase):
    def test_sources_user_then_engine_root_env(self) -> None:
        with temp_home() as home:
            env = home_env(home)
            cfg = make(home, env)
            self.assertEqual(cfg.engine_env(), {})
            user = cfg.paths.linux_env
            user.parent.mkdir(parents=True)
            user.write_text('LARP_MIP_BIAS=off\nGAME_DIR="$HOME/Games/x"\n', encoding="utf-8")
            self.assertEqual(cfg.engine_env(), {"LARP_MIP_BIAS": "off", "GAME_DIR": f"{home}/Games/x"})
            src = home / "src" / "RadeonVI"
            src.mkdir(parents=True)
            (src / "linux.env").write_text("LARP_MIP_BIAS=auto\n", encoding="utf-8")
            cfg.set("paths.engine.mode", "source")
            cfg.set("paths.engine.source_dir", str(src))
            self.assertEqual(cfg.env_files(), (user, src / "linux.env"))
            self.assertEqual(cfg.engine_env()["LARP_MIP_BIAS"], "auto")  # engine root wins

    def test_cache_follows_file_changes(self) -> None:
        with temp_home() as home:
            cfg = make(home)
            user = cfg.paths.linux_env
            user.parent.mkdir(parents=True)
            user.write_text("A=1\n", encoding="utf-8")
            self.assertEqual(cfg.engine_env(), {"A": "1"})
            user.write_text("A=22\n", encoding="utf-8")
            self.assertEqual(cfg.engine_env(), {"A": "22"})

    def test_release_engine_root(self) -> None:
        with temp_home() as home:
            cfg = make(home)
            cfg.set("paths.engine.mode", "release")
            cfg.set("paths.engine.tag", "v2026.12.1")
            self.assertEqual(cfg.engine_root(), cfg.paths.engines_dir / "v2026.12.1")
            cfg.set("paths.engine.tag", "../evil")
            self.assertIsNone(cfg.engine_root())

    def test_effective_paths_follow_linux_env(self) -> None:
        with temp_home() as home:
            cfg = make(home)
            cfg.paths.linux_env.parent.mkdir(parents=True)
            cfg.paths.linux_env.write_text(f'LARP_DATA_LINUX="{home}/vodka-data"\n', encoding="utf-8")
            eff = cfg.effective_paths()
            self.assertEqual(eff.saves_dir, home / "vodka-data" / "7952987A")
            self.assertEqual(eff.config_dir, cfg.paths.config_dir)


class ServiceTest(unittest.TestCase):
    def test_create_service(self) -> None:
        with temp_home() as home:
            paths = Paths.from_env(home_env(home), home=home)
            self.assertEqual(SERVICE_FACTORIES["config"], "radeonvi_launcher.core.config:create_service")
            service = cfgmod.create_service(Services.fake(paths))
            self.assertIsInstance(service, LauncherConfig)
            self.assertIsInstance(service, ConfigService)
            self.assertEqual(service.path, paths.launcher_json)
            self.assertFalse(os.path.exists(paths.launcher_json))


if __name__ == "__main__":
    unittest.main()
