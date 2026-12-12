# SPDX-License-Identifier: GPL-3.0-or-later
"""core.proton: VDF library discovery, Proton classification, ranking, and GE install."""

from __future__ import annotations

import hashlib
import io
import os
import stat
import tarfile
import tempfile
import unittest
from pathlib import Path

from radeonvi_launcher.core import proton
from radeonvi_launcher.core.runtimes import Fetcher
from radeonvi_launcher.core.types import ProtonKind
from radeonvi_launcher.paths import Paths
from tests.unit.fixtures import fixture, home_env, temp_home


def _make_proton_dir(root: Path, name: str, *, executable: bool = True) -> Path:
    d = root / name
    wine = d / "files" / "bin" / "wine"
    wine.parent.mkdir(parents=True, exist_ok=True)
    wine.write_text("#!/bin/sh\n", encoding="utf-8")
    if executable:
        wine.chmod(0o755)
    else:
        wine.chmod(0o644)
    return d


class VdfTest(unittest.TestCase):
    def test_parse_libraryfolders_vdf(self) -> None:
        text = fixture("vdf", "libraryfolders.vdf").read_text(encoding="utf-8")
        data = proton.parse_vdf(text)
        self.assertIn("libraryfolders", data)
        with tempfile.TemporaryDirectory() as td:
            steam_root = Path(td)
            (steam_root / "steamapps").mkdir()
            (steam_root / "steamapps" / "libraryfolders.vdf").write_text(text, encoding="utf-8")
            libs = proton.library_folders(steam_root)
            self.assertIn(steam_root, libs)
            self.assertIn(Path("/mnt/games/SteamLibrary"), libs)


class ClassificationAndRankingTest(unittest.TestCase):
    def test_classify_kinds_and_versions(self) -> None:
        cases = [
            ("GE-Proton11-17", ProtonKind.GE, (11, 17)),
            ("Proton-CachyOS Latest", ProtonKind.CACHYOS, ()),
            ("Proton - Experimental", ProtonKind.EXPERIMENTAL, ()),
            ("Proton 10.0", ProtonKind.VALVE, (10, 0)),
            ("Custom-Wine-Build", ProtonKind.OTHER, ()),
        ]
        for name, want_kind, want_ver in cases:
            with self.subTest(name=name):
                kind, ver = proton.classify(name)
                self.assertEqual(kind, want_kind)
                if want_ver:
                    self.assertEqual(ver, want_ver)

    def test_ranking_prefers_newer_ge(self) -> None:
        with temp_home() as home:
            compat = home / ".local/share/Steam/compatibilitytools.d"
            _make_proton_dir(compat, "GE-Proton10-20")
            _make_proton_dir(compat, "GE-Proton11-17")
            _make_proton_dir(compat, "Proton-CachyOS")
            real = _make_proton_dir(compat, "GE-Proton11-18")
            # Symlink pointing to GE-Proton11-18 should dedupe by realpath
            (compat / "Proton-GE Latest").symlink_to(real)
            found = proton.discover(home)
            names = [p.name for p in found]
            self.assertEqual(found[0].realpath, real.resolve())
            self.assertIn("GE-Proton11-17", names)
            self.assertLess(names.index("GE-Proton11-17"), names.index("GE-Proton10-20"))
            self.assertLess(names.index("GE-Proton11-17"), names.index("Proton-CachyOS"))

    def test_is_too_old(self) -> None:
        p_old = proton.make_install(Path("/a/GE-Proton11-12"))
        p_ok = proton.make_install(Path("/b/GE-Proton11-17"))
        self.assertTrue(proton.is_too_old(p_old))
        self.assertFalse(proton.is_too_old(p_ok))

    def test_flatpak_and_snap_discovery_and_readability(self) -> None:
        with temp_home() as home:
            fp_compat = home / ".var/app/com.valvesoftware.Steam/data/Steam/compatibilitytools.d"
            snap_compat = home / "snap/steam/common/.local/share/Steam/compatibilitytools.d"
            _make_proton_dir(fp_compat, "GE-Proton11-16")
            _make_proton_dir(snap_compat, "GE-Proton11-15")
            _make_proton_dir(home / "bad", "NotExec", executable=False)
            found = proton.discover(home)
            sources = {p.name: p.source for p in found}
            self.assertEqual(sources.get("GE-Proton11-16"), "flatpak")
            self.assertEqual(sources.get("GE-Proton11-15"), "snap")
            self.assertNotIn("NotExec", sources)

    def test_ntsync_env_and_default_install_dir(self) -> None:
        with temp_home() as home:
            paths = Paths.from_env(home_env(home), home=home)
            # Without Steam dir -> launcher proton dir
            self.assertEqual(proton.default_install_dir(paths, root=Path("/")), paths.proton_dir)
            steam_compat = home / ".local/share/Steam/compatibilitytools.d"
            (home / ".local/share/Steam").mkdir(parents=True)
            self.assertEqual(proton.default_install_dir(paths, root=Path("/")), steam_compat)

            p_ge = proton.ProtonInstall("GE-Proton11-17", Path("/x"), Path("/x"), ProtonKind.GE, (11, 17))
            self.assertEqual(proton.ntsync_env(p_ge), {})


class InstallGeProtonTest(unittest.TestCase):
    def test_parse_sha512sum_and_install_from_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            archive = root / "GE-Proton11-17.tar.gz"
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as tar:
                body = b"#!/bin/sh\necho wine\n"
                info = tarfile.TarInfo("GE-Proton11-17/files/bin/wine")
                info.size = len(body)
                info.mode = 0o755
                tar.addfile(info, io.BytesIO(body))
            archive.write_bytes(buf.getvalue())
            digest = hashlib.sha512(archive.read_bytes()).hexdigest()
            sum_file = root / "GE-Proton11-17.sha512sum"
            sum_file.write_text(f"{digest}  GE-Proton11-17.tar.gz\n", encoding="utf-8")

            self.assertEqual(proton.parse_sha512sum(sum_file.read_text(), "GE-Proton11-17.tar.gz"), digest)

            release = {
                "tag_name": "GE-Proton11-17",
                "assets": [
                    {"name": "GE-Proton11-17.tar.gz", "browser_download_url": archive.as_uri()},
                    {"name": "GE-Proton11-17.sha512sum", "browser_download_url": sum_file.as_uri()},
                ],
            }

            class LocalFetcher(Fetcher):
                def get_json(self, url: str) -> object:
                    return release

            dest = root / "compat"
            stage = root / "stage"
            installed = proton.install_ge_proton(dest, fetcher=LocalFetcher(), stage_root=stage, release=release)
            self.assertEqual(installed.name, "GE-Proton11-17")
            self.assertTrue(os.access(installed / "files" / "bin" / "wine", os.X_OK))
