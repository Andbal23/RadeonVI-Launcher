# SPDX-License-Identifier: GPL-3.0-or-later
"""core.integrate: desktop entry quoting/escaping, integrate/unintegrate, install_to_applications."""

from __future__ import annotations

import os
import stat
import unittest

from radeonvi_launcher.core import integrate
from radeonvi_launcher.paths import Paths
from tests.unit.fixtures import home_env, temp_home


class IntegrateTest(unittest.TestCase):
    def test_quoting_and_desktop_roundtrip(self) -> None:
        self.assertEqual(integrate.quote_exec_arg("/opt/My App/run%U"), '"/opt/My App/run%%U"')
        self.assertEqual(integrate.unescape_value(integrate.escape_value("a\\b\nc")), "a\\b\nc")
        text = integrate.render_desktop_entry("/home/user/Applications/RadeonVI Launcher.AppImage")
        parsed = integrate.parse_desktop_entry(text)
        self.assertEqual(parsed["Desktop Entry"]["StartupWMClass"], "radeonvi-launcher")
        self.assertIn("Desktop Action Play", parsed)
        self.assertIn("Desktop Action Report", parsed)
        self.assertEqual(parsed["Desktop Entry"][integrate.MARKER_KEY], "true")

    def test_integrate_repoint_and_unintegrate(self) -> None:
        with temp_home() as home:
            app1 = home / "Downloads" / "RadeonVI-Launcher-x86_64.AppImage"
            app1.parent.mkdir(parents=True)
            app1.write_bytes(b"#!/bin/sh\n")
            app1.chmod(0o755)
            paths = Paths.from_env(home_env(home), home=home)
            integ = integrate.Integrator(paths, env={"APPIMAGE": str(app1), "HOME": str(home)})
            desktop_path = integ.integrate()
            self.assertEqual(desktop_path, integ.desktop_path)
            self.assertTrue(integ.desktop_path.is_file())
            self.assertTrue(integ.status().integrated)
            self.assertTrue(any(p.is_file() for p in integ.icon_targets().values()))

            installed = integ.install_to_applications()
            self.assertEqual(installed.parent, home / "Applications")
            self.assertTrue(os.access(installed, os.X_OK))
            self.assertEqual(integ.status().exec_path, installed)

            removed = integ.unintegrate()
            self.assertTrue(removed)
            self.assertFalse(integ.desktop_path.exists())
