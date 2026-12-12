# SPDX-License-Identifier: GPL-3.0-or-later
"""core.engine: release bundles, manifest verification, source mode, toolchain, rollback."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from radeonvi_launcher.core import engine
from radeonvi_launcher.core.github import GitHubClient
from radeonvi_launcher.core.services import FakeConfig, fake_runner
from radeonvi_launcher.core.types import CommandResult, EngineMode
from radeonvi_launcher.paths import Paths
from tests.unit.dist_support import ENGINE_FILES, asset_json, make_bundle, sums_text, write_listing
from tests.unit.fixtures import home_env, temp_home


class EngineHelpersTest(unittest.TestCase):
    def test_manifest_and_dxil_status(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for rel, body in ENGINE_FILES.items():
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(body)
            man_data = {
                "schema": 1,
                "tag": "v0.1.0",
                "commit": "abcdef1234567",
                "built_at": "2026-12-12T10:00:00Z",
                "requires": {"mesa_min": "25.0", "vkd3d_min": "2.14"},
                "files": {k: __import__("hashlib").sha256(v).hexdigest() for k, v in ENGINE_FILES.items()},
            }
            (root / "ENGINE_MANIFEST.json").write_text(json.dumps(man_data), encoding="utf-8")
            man = engine.read_manifest(root)
            assert man is not None
            self.assertEqual(man.tag, "v0.1.0")
            self.assertEqual(engine.verify_files(root, man), [])
            # Corrupt one file -> verification fails
            (root / "vodka.exe").write_bytes(b"corrupt")
            self.assertIn("mismatch: vodka.exe", engine.verify_files(root, man))

            info = engine.EngineInfo(mode=EngineMode.RELEASE, root=root, exe=root / "vodka.exe")
            ds = engine.dxil_status(info)
            self.assertEqual(ds.count, 1)
            self.assertEqual(ds.count_2m, 1)

    def test_source_checkout_freshness_and_toolchain(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "scripts").mkdir()
            (root / "crates").mkdir()
            (root / "Cargo.toml").write_text("[workspace]\n", encoding="utf-8")
            (root / "scripts/build-linux.sh").write_text("#!/bin/bash\n", encoding="utf-8")
            (root / "scripts/run-linux.sh").write_text("#!/bin/bash\n", encoding="utf-8")
            self.assertTrue(engine.is_source_checkout(root))
            src_file = root / "crates/lib.rs"
            src_file.write_text("fn main() {}\n", encoding="utf-8")
            exe = root / "vodka.exe"
            exe.write_bytes(b"MZ")
            import time
            t_old = time.time() - 100
            t_new = time.time() + 100
            for p in (src_file, root / "Cargo.toml", root / "scripts/build-linux.sh", root / "scripts/run-linux.sh"):
                os.utime(p, (t_old, t_old))
            os.utime(exe, (t_new, t_new))
            self.assertTrue(engine.source_fresh(root, exe))

            runner = fake_runner({
                "git": CommandResult(("git",), 0, "git version 2.47"),
                "cargo": CommandResult(("cargo",), 0, "cargo 1.84"),
                "rustup": CommandResult(("rustup",), 0, "x86_64-pc-windows-msvc\n"),
                "dxc": CommandResult(("dxc",), 127, "", "not found"),
            })
            rep = engine.toolchain_report(root, paths=Paths.from_env({"HOME": str(root)}, home=root), env={"PATH": "/usr/bin"}, run=runner)
            self.assertTrue(any(t.ok for t in rep))


class EngineManagerTest(unittest.TestCase):
    def test_install_release_and_rollback(self) -> None:
        with temp_home() as home:
            paths = Paths.from_env(home_env(home), home=home)
            dist = home / "dist"
            api_root = home / "api"
            b1 = make_bundle(dist, "v0.1.0")
            b2 = make_bundle(dist, "v0.2.0")
            s1 = dist / "SHA256SUMS"
            s1.write_text(sums_text([b1, b2]), encoding="utf-8")
            api = write_listing(
                api_root,
                "Andbal23/RadeonVI",
                [
                    {"tag_name": "v0.2.0", "name": "v0.2.0", "draft": False, "prerelease": False,
                     "published_at": "2026-12-12T12:00:00Z", "assets": [asset_json(b2), asset_json(s1)]},
                    {"tag_name": "v0.1.0", "name": "v0.1.0", "draft": False, "prerelease": False,
                     "published_at": "2026-12-11T12:00:00Z", "assets": [asset_json(b1), asset_json(s1)]},
                ],
            )
            cfg = FakeConfig(paths.launcher_json)
            gh = GitHubClient("Andbal23/RadeonVI", cache_dir=paths.github_cache_dir, api_root=api)
            mgr = engine.EngineManager(paths, config=cfg, client=gh)
            rels = mgr.releases()
            self.assertEqual([r.tag for r in rels], ["v0.2.0", "v0.1.0"])

            i1 = mgr.install("v0.1.0")
            self.assertEqual(i1.mode, EngineMode.RELEASE)
            self.assertEqual(i1.tag, "v0.1.0")
            self.assertTrue(i1.integrity_ok)

            i2 = mgr.install("v0.2.0")
            self.assertEqual(i2.tag, "v0.2.0")
            self.assertEqual(mgr.installed_tags(), ["v0.2.0", "v0.1.0"])

            rolled = mgr.rollback()
            self.assertEqual(rolled.tag, "v0.1.0")
