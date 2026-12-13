import unittest

from radeonvi_launcher import hostenv
from radeonvi_launcher.hostenv import child_env, diff_env, is_frozen

APPDIR = "/tmp/.mount_RadeonXYZ"
MEIPASS = APPDIR + "/usr/bin/radeonvi-launcher/_internal"


def frozen_base(**extra: str) -> dict[str, str]:
    env = {
        "HOME": "/home/user",
        "USER": "tester",
        "PATH": f"{APPDIR}/usr/bin:/usr/local/bin:/usr/bin",
        "LD_LIBRARY_PATH": f"{MEIPASS}:{APPDIR}/usr/lib",
        "LD_LIBRARY_PATH_ORIG": "/opt/host/lib",
        "LD_PRELOAD": "/usr/lib/steam/gameoverlayrenderer.so",
        "PYTHONHOME": MEIPASS,
        "PYTHONPATH": MEIPASS,
        "PYTHONNOUSERSITE": "1",
        "QT_PLUGIN_PATH": MEIPASS + "/PySide6/Qt/plugins",
        "QT_QPA_PLATFORM": "wayland",
        "QML2_IMPORT_PATH": MEIPASS + "/qml",
        "_PYI_APPLICATION_HOME_DIR": MEIPASS,
        "_MEIPASS2": MEIPASS,
        "APPDIR": APPDIR,
        "APPIMAGE": "/home/user/Applications/RadeonVI-Launcher-x86_64.AppImage",
        "ARGV0": "RadeonVI-Launcher-x86_64.AppImage",
        "OWD": "/home/user",
        "RVL_APPDIR": APPDIR,
        "XDG_DATA_DIRS": f"{APPDIR}/usr/share:/usr/local/share:/usr/share",
        "WAYLAND_DISPLAY": "wayland-0",
        "XDG_RUNTIME_DIR": "/run/user/1000",
    }
    env.update(extra)
    return env


class ChildEnvFrozenTest(unittest.TestCase):
    def setUp(self) -> None:
        hostenv.forget_launcher_env()

    def tearDown(self) -> None:
        hostenv.forget_launcher_env()

    def test_restores_ld_library_path_from_orig(self) -> None:
        env = child_env(base=frozen_base())
        self.assertEqual(env["LD_LIBRARY_PATH"], "/opt/host/lib")
        self.assertNotIn("LD_LIBRARY_PATH_ORIG", env)

    def test_unsets_ld_library_path_without_orig_when_frozen(self) -> None:
        base = frozen_base()
        del base["LD_LIBRARY_PATH_ORIG"]
        env = child_env(base=base)
        self.assertNotIn("LD_LIBRARY_PATH", env)

    def test_restart_from_older_appimage_drops_only_previous_launcher_libraries(self) -> None:
        old = "/tmp/.mount_radeonOld/usr/bin/radeonvi-launcher/_internal"
        other = "/opt/another/usr/bin/other/_internal"
        base = frozen_base(LD_LIBRARY_PATH_ORIG=f"{old}:/opt/host/lib:{other}:{old}/")
        self.assertEqual(child_env(base=base)["LD_LIBRARY_PATH"], f"/opt/host/lib:{other}")
        self.assertNotIn("LD_LIBRARY_PATH", child_env(base=frozen_base(LD_LIBRARY_PATH_ORIG=old)))

    def test_empty_orig_unsets(self) -> None:
        env = child_env(base=frozen_base(LD_LIBRARY_PATH_ORIG=""))
        self.assertNotIn("LD_LIBRARY_PATH", env)

    def test_drops_python_qt_pyinstaller_and_appimage_keys(self) -> None:
        env = child_env(base=frozen_base())
        for key in (
            "PYTHONHOME",
            "PYTHONPATH",
            "PYTHONNOUSERSITE",
            "QT_PLUGIN_PATH",
            "QT_QPA_PLATFORM",
            "QML2_IMPORT_PATH",
            "_PYI_APPLICATION_HOME_DIR",
            "_MEIPASS2",
            "APPDIR",
            "APPIMAGE",
            "ARGV0",
            "OWD",
            "RVL_APPDIR",
        ):
            self.assertNotIn(key, env, key)

    def test_keeps_ld_preload_and_session_keys(self) -> None:
        env = child_env(base=frozen_base())
        self.assertEqual(env["LD_PRELOAD"], "/usr/lib/steam/gameoverlayrenderer.so")
        self.assertEqual(env["WAYLAND_DISPLAY"], "wayland-0")
        self.assertEqual(env["HOME"], "/home/user")
        self.assertEqual(env["XDG_RUNTIME_DIR"], "/run/user/1000")

    def test_strips_bundle_entries_from_path_lists(self) -> None:
        env = child_env(base=frozen_base())
        self.assertEqual(env["PATH"], "/usr/local/bin:/usr/bin")
        self.assertEqual(env["XDG_DATA_DIRS"], "/usr/local/share:/usr/share")

    def test_path_list_with_only_bundle_entries_is_removed(self) -> None:
        env = child_env(base=frozen_base(XDG_DATA_DIRS=f"{APPDIR}/usr/share"))
        self.assertNotIn("XDG_DATA_DIRS", env)

    def test_similar_prefix_is_not_stripped(self) -> None:
        env = child_env(base=frozen_base(PATH=f"{APPDIR}-other/bin:/usr/bin"))
        self.assertEqual(env["PATH"], f"{APPDIR}-other/bin:/usr/bin")

    def test_launcher_set_ssl_keys_are_dropped(self) -> None:
        base = frozen_base(SSL_CERT_FILE="/etc/ssl/certs/ca-certificates.crt")
        self.assertIn("SSL_CERT_FILE", child_env(base=base))
        hostenv.note_launcher_env("SSL_CERT_FILE")
        self.assertNotIn("SSL_CERT_FILE", child_env(base=base))

    def test_base_is_not_mutated(self) -> None:
        base = frozen_base()
        snapshot = dict(base)
        child_env({"GAME_DIR": "/games/x"}, base=base)
        self.assertEqual(base, snapshot)


class ChildEnvSourceModeTest(unittest.TestCase):
    def test_source_mode_keeps_user_ld_library_path(self) -> None:
        base = {"HOME": "/home/user", "PATH": "/usr/bin", "LD_LIBRARY_PATH": "/opt/lib"}
        env = child_env(base=base, frozen=False)
        self.assertEqual(env["LD_LIBRARY_PATH"], "/opt/lib")
        self.assertEqual(env["PATH"], "/usr/bin")

    def test_source_mode_still_drops_qt_keys(self) -> None:
        env = child_env(base={"QT_SCALE_FACTOR": "2", "PATH": "/usr/bin"}, frozen=False)
        self.assertNotIn("QT_SCALE_FACTOR", env)

    def test_is_frozen_detection(self) -> None:
        self.assertTrue(is_frozen({"APPIMAGE": "/x.AppImage"}))
        self.assertTrue(is_frozen({"RVL_APPDIR": "/tmp/.mount_x"}))
        self.assertFalse(is_frozen({}))


class LayeringTest(unittest.TestCase):
    def test_overlay_then_overrides_win(self) -> None:
        env = child_env(
            {"GAME_DIR": "/games/a", "VKD3D_DLL_DIR": "/v/2.14", "LARP_HDR": "1"},
            {"LARP_HDR": "0", "EXTRA": "x"},
            base={"PATH": "/usr/bin", "LARP_HDR": "base"},
            frozen=False,
        )
        self.assertEqual(env["GAME_DIR"], "/games/a")
        self.assertEqual(env["VKD3D_DLL_DIR"], "/v/2.14")
        self.assertEqual(env["LARP_HDR"], "0")
        self.assertEqual(env["EXTRA"], "x")

    def test_none_unsets(self) -> None:
        env = child_env(None, {"DXVK_HUD": None}, base={"DXVK_HUD": "fps"}, frozen=False)
        self.assertNotIn("DXVK_HUD", env)

    def test_overlay_may_set_dropped_family_explicitly(self) -> None:
        # Layers are applied after sanitizing, so a deliberate override sticks.
        env = child_env(None, {"QT_QPA_PLATFORM": "xcb"}, base={"QT_QPA_PLATFORM": "wayland"}, frozen=False)
        self.assertEqual(env["QT_QPA_PLATFORM"], "xcb")

    def test_invalid_keys_and_values_rejected(self) -> None:
        for bad in ("1ABC", "A-B", "A=B", "", "A B"):
            with self.assertRaises(ValueError, msg=bad):
                child_env({bad: "x"}, base={}, frozen=False)
        with self.assertRaises(ValueError):
            child_env({"OK": "a\x00b"}, base={}, frozen=False)

    def test_values_are_stringified(self) -> None:
        env = child_env({"LARP_CARD_BUDGET_MB": 12000}, base={}, frozen=False)  # type: ignore[dict-item]
        self.assertEqual(env["LARP_CARD_BUDGET_MB"], "12000")


class DiffEnvTest(unittest.TestCase):
    def test_diff(self) -> None:
        d = diff_env({"A": "1", "B": "2", "C": "3"}, {"A": "1", "B": "20", "D": "4"})
        self.assertEqual(d.added, (("D", "4"),))
        self.assertEqual(d.changed, (("B", "2", "20"),))
        self.assertEqual(d.removed, ("C",))
        self.assertFalse(d.empty)
        self.assertTrue(diff_env({"A": "1"}, {"A": "1"}).empty)


if __name__ == "__main__":
    unittest.main()
