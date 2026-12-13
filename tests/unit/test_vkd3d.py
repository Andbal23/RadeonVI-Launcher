# SPDX-License-Identifier: GPL-3.0-or-later
"""core.vkd3d: DLL byte markers, version scan, overrides, and pinned install."""

from __future__ import annotations

import hashlib
import io
import tarfile
import tempfile
import unittest
from pathlib import Path

from radeonvi_launcher.core import vkd3d
from radeonvi_launcher.core.runtimes import Fetcher
from radeonvi_launcher.core.types import ProtonInstall, ProtonKind, Vkd3dSource
from radeonvi_launcher.paths import Paths
from tests.unit.fixtures import home_env, temp_home


def _fake_vkd3d_dll(version: str = "2.14.1-12-gabcdef0") -> bytes:
    return b"MZ" + b"\x00" * 0x50 + f"vkd3d-proton v{version}\x00".encode("ascii")


def _fake_wine_builtin() -> bytes:
    buf = bytearray(256)
    buf[vkd3d.MARKER_OFFSET : vkd3d.MARKER_OFFSET + len(vkd3d.WINE_BUILTIN_MARKER)] = vkd3d.WINE_BUILTIN_MARKER
    return bytes(buf)


class DllInspectionTest(unittest.TestCase):
    def test_wine_builtin_and_version_scan(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            builtin = root / "builtin.dll"
            builtin.write_bytes(_fake_wine_builtin())
            self.assertTrue(vkd3d.is_wine_builtin(builtin))
            self.assertFalse(vkd3d.is_vkd3d_proton(builtin))

            real = root / "d3d12core.dll"
            real.write_bytes(_fake_vkd3d_dll("3.2-1-g1234abc"))
            self.assertFalse(vkd3d.is_wine_builtin(real))
            self.assertTrue(vkd3d.is_vkd3d_proton(real))
            self.assertEqual(vkd3d.scan_version(real), "3.2-1-g1234abc")

            engine_ver = root / "engine.dll"
            engine_ver.write_bytes(b"MZ" + b"\x00vkd3d\x003.2.0\x00")
            self.assertEqual(vkd3d.scan_version(engine_ver), "3.2.0")

    def test_version_compare_and_overrides(self) -> None:
        self.assertEqual(vkd3d.version_tuple("2.14.1-12-gabc"), (2, 14, 1))
        self.assertTrue(vkd3d.version_at_least("3.2", "2.14.1"))
        self.assertFalse(vkd3d.version_at_least("2.13", "2.14"))
        self.assertIsNone(vkd3d.version_at_least("", "2.14"))

        self.assertTrue(vkd3d.override_is_native("d3d12=n;d3d12core=n", "d3d12"))
        self.assertTrue(vkd3d.override_is_native("d3d12,d3d12core=n,b", "d3d12core"))
        self.assertFalse(vkd3d.override_is_native("d3d12=b;d3d12core=n", "d3d12"))
        self.assertTrue(vkd3d.overrides_ok({}))
        self.assertFalse(vkd3d.overrides_ok({"WINEDLLOVERRIDES": "amdxc64=d"}))
        self.assertTrue(vkd3d.overrides_ok({"WINEDLLOVERRIDES": "d3d12=n;d3d12core=n;amdxc64=d"}))

    def test_detect_priority_and_engine_sync(self) -> None:
        with temp_home() as home:
            paths = Paths.from_env(home_env(home), home=home)
            # Proton builtin + newer run-linux.sh that syncs prefix
            proton_dir = home / "proton"
            vk_dir = proton_dir / "files/lib/wine/vkd3d-proton/x86_64-windows"
            vk_dir.mkdir(parents=True)
            (vk_dir / "d3d12.dll").write_bytes(_fake_vkd3d_dll("3.2"))
            (vk_dir / "d3d12core.dll").write_bytes(_fake_vkd3d_dll("3.2"))
            p = ProtonInstall("GE-Proton11-17", proton_dir, proton_dir, ProtonKind.GE, (11, 17))

            engine_root = home / "engine"
            (engine_root / "scripts").mkdir(parents=True)
            run_sh = engine_root / "scripts/run-linux.sh"
            run_sh.write_text("#!/bin/bash\n# --print-env d3d12core=n vkd3d-proton\n", encoding="utf-8")
            self.assertTrue(vkd3d.engine_syncs_prefix(run_sh))

            info = vkd3d.detect(paths=paths, env={}, proton=p, engine_root=engine_root)
            self.assertEqual(info.source, Vkd3dSource.PROTON_BUILTIN)
            self.assertEqual(info.info.version, "3.2")

            # Custom VKD3D_DLL_DIR wins over Proton builtin
            custom = home / "custom-vkd3d"
            (custom / "d3d12").mkdir(parents=True)
            (custom / "d3d12core").mkdir(parents=True)
            (custom / "d3d12/d3d12.dll").write_bytes(_fake_vkd3d_dll("3.3"))
            (custom / "d3d12core/d3d12core.dll").write_bytes(_fake_vkd3d_dll("3.3"))
            info2 = vkd3d.detect(paths=paths, env={"VKD3D_DLL_DIR": str(custom)}, proton=p, engine_root=engine_root)
            self.assertEqual(info2.source, Vkd3dSource.CUSTOM)
            self.assertEqual(info2.info.version, "3.3")


class InstallPinnedTest(unittest.TestCase):
    def test_install_pinned_verifies_hashes_and_lays_out_dirs(self) -> None:
        with temp_home() as home:
            paths = Paths.from_env(home_env(home), home=home)
            d12 = _fake_vkd3d_dll("9.9")
            d12c = _fake_vkd3d_dll("9.9")
            tar_buf = io.BytesIO()
            with tarfile.open(fileobj=tar_buf, mode="w") as tar:
                for name, body in (("vkd3d-proton-9.9/x64/d3d12.dll", d12), ("vkd3d-proton-9.9/x64/d3d12core.dll", d12c)):
                    ti = tarfile.TarInfo(name)
                    ti.size = len(body)
                    tar.addfile(ti, io.BytesIO(body))
            try:
                from compression import zstd  # Python 3.14+
            except ImportError:
                import subprocess
                zst_bytes = subprocess.run(
                    ["zstd", "-q", "-c"], input=tar_buf.getvalue(), capture_output=True, check=True
                ).stdout
            else:
                zst_bytes = zstd.compress(tar_buf.getvalue())
            archive = home / "vkd3d-proton-9.9.tar.zst"
            archive.write_bytes(zst_bytes)
            rel = vkd3d.PinnedRelease(
                version="9.9",
                url=archive.as_uri(),
                sha256=hashlib.sha256(zst_bytes).hexdigest(),
                size=len(zst_bytes),
                top="vkd3d-proton-9.9",
                dll_sha256={
                    "d3d12.dll": hashlib.sha256(d12).hexdigest(),
                    "d3d12core.dll": hashlib.sha256(d12c).hexdigest(),
                },
            )
            installed = vkd3d.install_pinned(paths, fetcher=Fetcher(), release=rel)
            self.assertTrue((installed / "d3d12/d3d12.dll").is_file())
            self.assertTrue((installed / "d3d12core/d3d12core.dll").is_file())
            self.assertEqual(vkd3d.installed_versions(paths)[0][0], "9.9")
