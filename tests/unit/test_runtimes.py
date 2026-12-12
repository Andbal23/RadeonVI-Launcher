# SPDX-License-Identifier: GPL-3.0-or-later
"""core.runtimes: runtime DLL layout verification and archive install."""

from __future__ import annotations

import hashlib
import io
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

from radeonvi_launcher.core import runtimes
from radeonvi_launcher.core.runtimes import Fetcher, RuntimeComponent, RuntimeFile, VerificationError


class RuntimeVerifyAndInstallTest(unittest.TestCase):
    def test_verify_and_install_zip_and_tar_components(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src_dir = root / "dist"
            src_dir.mkdir()

            f1 = b"fsr-dll-bytes"
            f2 = b"sdl3-dll-bytes"

            zip_path = src_dir / "fsr.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("sdk/bin/amd_fidelityfx_dx12.dll", f1)

            sdl_zip = src_dir / "sdl.zip"
            with zipfile.ZipFile(sdl_zip, "w") as zf:
                zf.writestr("SDL3/lib/x64/SDL3.dll", f2)

            comps = (
                RuntimeComponent(
                    id="fsr",
                    label="FSR",
                    folder="fsr",
                    archive=zip_path.as_uri(),
                    archive_sha256=hashlib.sha256(zip_path.read_bytes()).hexdigest(),
                    marker="fsr",
                    files=(
                        RuntimeFile(
                            "amd_fidelityfx_dx12.dll",
                            hashlib.sha256(f1).hexdigest(),
                            "sdk/bin/amd_fidelityfx_dx12.dll",
                        ),
                    ),
                ),
                RuntimeComponent(
                    id="sdl3",
                    label="SDL3",
                    folder="",
                    archive=sdl_zip.as_uri(),
                    archive_sha256=hashlib.sha256(sdl_zip.read_bytes()).hexdigest(),
                    marker="SDL3.dll",
                    files=(
                        RuntimeFile(
                            "SDL3.dll",
                            hashlib.sha256(f2).hexdigest(),
                            "SDL3/lib/x64/SDL3.dll",
                        ),
                    ),
                ),
            )

            rt_dir = root / "runtime"
            (rt_dir / "xess").mkdir(parents=True)
            status0 = runtimes.verify(rt_dir, comps)
            self.assertFalse(status0.verified)
            self.assertEqual(len(status0.missing), 2)

            status1 = runtimes.install(rt_dir, fetcher=Fetcher(), stage_root=root / "stage", components=comps)
            self.assertTrue(status1.verified)
            self.assertTrue((rt_dir / "fsr/amd_fidelityfx_dx12.dll").is_file())
            self.assertTrue((rt_dir / "SDL3.dll").is_file())

            # Tampering is detected
            (rt_dir / "SDL3.dll").write_bytes(b"corrupt")
            status2 = runtimes.verify(rt_dir, comps)
            self.assertFalse(status2.verified)
            self.assertIn("SDL3.dll", status2.mismatched["sdl3"])

    def test_archive_sha_mismatch_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            z = root / "bad.zip"
            with zipfile.ZipFile(z, "w") as zf:
                zf.writestr("a.dll", b"abc")
            comp = RuntimeComponent(
                id="bad",
                label="Bad",
                folder="",
                archive=z.as_uri(),
                archive_sha256="0" * 64,
                marker="a.dll",
                files=(RuntimeFile("a.dll", hashlib.sha256(b"abc").hexdigest()),),
            )
            with self.assertRaises(VerificationError):
                runtimes.install(root / "rt", fetcher=Fetcher(), stage_root=root / "stage", components=(comp,))
