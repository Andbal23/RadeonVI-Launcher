# SPDX-License-Identifier: GPL-3.0-or-later
import hashlib
import io
import os
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from radeonvi_launcher.core import download as dl
from radeonvi_launcher.core.types import CancelToken, TaskCancelled, TaskKind
from radeonvi_launcher.paths import Paths, ProtectedPathError
from tests.unit.dist_support import write_tar


class _Resp(io.BytesIO):
    def __init__(self, data: bytes, length: int | None = None) -> None:
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data) if length is None else length)}


class HashTest(unittest.TestCase):
    def test_normalize(self) -> None:
        h = "A" * 64
        self.assertEqual(dl.normalize_sha256(h), "a" * 64)
        self.assertEqual(dl.normalize_sha256("sha256:" + h), "a" * 64)
        for bad in ("", "abc", "g" * 64, "sha1:" + "a" * 40):
            with self.assertRaises(ValueError):
                dl.normalize_sha256(bad)

    def test_sha256_file(self) -> None:
        with tempfile.NamedTemporaryFile() as fh:
            fh.write(b"hello")
            fh.flush()
            self.assertEqual(dl.sha256_file(fh.name), hashlib.sha256(b"hello").hexdigest())
            dl.verify_sha256(fh.name, hashlib.sha256(b"hello").hexdigest())
            with self.assertRaises(dl.ChecksumMismatch):
                dl.verify_sha256(fh.name, "0" * 64)


class DownloadTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.src = self.dir / "src.bin"
        self.data = os.urandom(600_000)
        self.src.write_bytes(self.data)
        self.sha = hashlib.sha256(self.data).hexdigest()

    def test_file_url_success_with_progress(self) -> None:
        events = []
        dest = self.dir / "out" / "file.bin"
        got = dl.download(self.src.as_uri(), dest, sha256=self.sha, size=len(self.data), mode=0o755,
                          emit=events.append)
        self.assertEqual(got, dest)
        self.assertEqual(dest.read_bytes(), self.data)
        self.assertEqual(dest.stat().st_mode & 0o777, 0o755)
        self.assertFalse(dl.default_part_path(dest).exists())
        progress = [e for e in events if e.kind is TaskKind.PROGRESS]
        self.assertEqual(progress[0].fraction, 0.0)
        self.assertEqual(progress[-1].fraction, 1.0)
        self.assertEqual(progress[-1].done_bytes, len(self.data))

    def test_checksum_mismatch_keeps_old_file(self) -> None:
        dest = self.dir / "file.bin"
        dest.write_bytes(b"old")
        with self.assertRaises(dl.ChecksumMismatch) as cm:
            dl.download(self.src.as_uri(), dest, sha256="0" * 64)
        self.assertEqual(cm.exception.key, "engine.error.checksum")
        self.assertEqual(dest.read_bytes(), b"old")
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["file.bin", "src.bin"])

    def test_size_mismatch_and_limits(self) -> None:
        dest = self.dir / "f"
        with self.assertRaises(dl.DownloadError) as cm:
            dl.download(self.src.as_uri(), dest, size=10)
        self.assertEqual(cm.exception.key, "engine.error.size")
        with self.assertRaises(dl.DownloadError) as cm:
            dl.download(self.src.as_uri(), dest, max_bytes=1000)
        self.assertEqual(cm.exception.key, "engine.error.too_large")
        self.assertFalse(dest.exists())

    def test_cancel_removes_part(self) -> None:
        token = CancelToken()
        token.cancel()
        dest = self.dir / "f"
        with self.assertRaises(TaskCancelled):
            dl.download(self.src.as_uri(), dest, cancel=token)
        self.assertFalse(dest.exists())
        self.assertFalse(dl.default_part_path(dest).exists())

    def test_injected_opener_and_unknown_length(self) -> None:
        def opener(url, **kw):
            r = _Resp(b"abc")
            r.headers = {}
            return r

        events = []
        dl.download("https://example.org/x", self.dir / "x", opener=opener, emit=events.append)
        self.assertEqual((self.dir / "x").read_bytes(), b"abc")
        self.assertIsNone(events[0].fraction)

    def test_bad_scheme_and_missing_file(self) -> None:
        with self.assertRaises(dl.DownloadError) as cm:
            dl.download("ftp://example.org/x", self.dir / "x")
        self.assertEqual(cm.exception.key, "engine.error.bad_url")
        with self.assertRaises(dl.DownloadError):
            dl.download((self.dir / "missing").as_uri(), self.dir / "x")
        self.assertFalse((self.dir / "x").exists())

    def test_fetch_bytes(self) -> None:
        self.assertEqual(dl.fetch_bytes(self.src.as_uri(), max_bytes=len(self.data)), self.data)
        with self.assertRaises(dl.DownloadError):
            dl.fetch_bytes(self.src.as_uri(), max_bytes=100)

    def test_refuses_save_directory(self) -> None:
        paths = Paths.from_env({}, home=self.dir / "home")
        with self.assertRaises(ProtectedPathError):
            dl.download(self.src.as_uri(), paths.saves_dir / "x.bin", paths=paths)
        self.assertFalse(paths.saves_dir.exists())

    def test_user_agent(self) -> None:
        seen = {}

        def fake_urlopen(req, timeout=0, context=None):
            seen["ua"] = req.get_header("User-agent")
            seen["ctx"] = context
            return _Resp(b"")

        with patch.object(dl.urllib.request, "urlopen", fake_urlopen):
            dl.open_url("https://example.org/x")
        self.assertTrue(seen["ua"].startswith("RadeonVI-Launcher/"))
        self.assertIsNotNone(seen["ctx"])


class ExtractTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_extract_formats(self) -> None:
        members = {"a/b.txt": b"hi", "scripts/run-linux.sh": b"#!/bin/sh\n"}
        for mode, name in (("w:xz", "t.tar.xz"), ("w:gz", "t.tar.gz"), ("w", "t.tar"), ("w:bz2", "t.tbz2")):
            arc = write_tar(self.dir / name, members, mode=mode)
            dest = self.dir / ("x-" + name)
            files = dl.extract_tar(arc, dest)
            self.assertEqual(sorted(files), ["a/b.txt", "scripts/run-linux.sh"])
            self.assertEqual((dest / "a" / "b.txt").read_bytes(), b"hi")
            self.assertEqual((dest / "scripts/run-linux.sh").stat().st_mode & 0o777, 0o755)
            self.assertEqual((dest / "a/b.txt").stat().st_mode & 0o777, 0o644)

    def test_strip_components(self) -> None:
        arc = write_tar(self.dir / "v.tar.gz", {"vkd3d-proton-2.14/x64/d3d12.dll": b"d"}, mode="w:gz")
        files = dl.extract_tar(arc, self.dir / "o", strip_components=1)
        self.assertEqual(files, ["x64/d3d12.dll"])

    def test_rejects_traversal_absolute_links(self) -> None:
        cases = [
            ({"../evil": b"x"}, None),
            ({"/abs/evil": b"x"}, None),
            ({"ok": b"x"}, {"link": "../../etc/passwd"}),
        ]
        for i, (members, links) in enumerate(cases):
            arc = write_tar(self.dir / f"bad{i}.tar", members, mode="w", symlinks=links)
            with self.assertRaises(dl.UnsafeArchive, msg=str(members)):
                dl.extract_tar(arc, self.dir / f"o{i}", allow_symlinks=True)
        self.assertFalse((self.dir / "evil").exists())

    def test_symlinks_off_by_default_and_inside_allowed(self) -> None:
        arc = write_tar(self.dir / "l.tar", {"real.txt": b"x"}, mode="w", symlinks={"alias.txt": "real.txt"})
        with self.assertRaises(dl.UnsafeArchive):
            dl.extract_tar(arc, self.dir / "o1")
        files = dl.extract_tar(arc, self.dir / "o2", allow_symlinks=True)
        self.assertIn("alias.txt", files)
        self.assertTrue((self.dir / "o2" / "alias.txt").is_symlink())

    def test_rejects_devices_and_size_bombs(self) -> None:
        arc = self.dir / "dev.tar"
        with tarfile.open(arc, "w") as tar:
            info = tarfile.TarInfo("dev")
            info.type = tarfile.CHRTYPE
            tar.addfile(info)
        with self.assertRaises(dl.UnsafeArchive):
            dl.extract_tar(arc, self.dir / "o")
        big = write_tar(self.dir / "big.tar", {"a": b"x" * 2000}, mode="w")
        with self.assertRaises(dl.UnsafeArchive):
            dl.extract_tar(big, self.dir / "o3", max_bytes=1000)

    def test_unknown_type_and_protection(self) -> None:
        with self.assertRaises(dl.DownloadError):
            dl.archive_kind("x.zip")
        self.assertEqual(dl.archive_kind("A.TAR.ZST"), "zst")
        paths = Paths.from_env({}, home=self.dir / "home")
        arc = write_tar(self.dir / "p.tar", {"a": b"x"}, mode="w")
        with self.assertRaises(ProtectedPathError):
            dl.extract_tar(arc, paths.saves_dir / "x", paths=paths)

    def test_zstd_backends(self) -> None:
        if dl._zstd_binary() is None and dl.zstd_backend() != "stdlib":
            self.skipTest("no zstd available")
        raw = write_tar(self.dir / "z.tar", {"f.txt": b"zstd!"}, mode="w")
        arc = self.dir / "z.tar.zst"
        if dl._zstd_binary():
            import subprocess

            subprocess.run(["zstd", "-q", "-o", str(arc), str(raw)], check=True)
            with patch.object(dl, "zstd_backend", return_value="binary"):
                dl.extract_tar(arc, self.dir / "zb")
            self.assertEqual((self.dir / "zb" / "f.txt").read_bytes(), b"zstd!")
            bad = self.dir / "bad.tar.zst"
            bad.write_bytes(b"not zstd")
            with patch.object(dl, "zstd_backend", return_value="binary"), self.assertRaises(dl.DownloadError):
                dl.extract_tar(bad, self.dir / "zbad")
        if dl.zstd_backend() == "stdlib":
            from compression import zstd  # type: ignore[import-not-found]

            arc.write_bytes(zstd.compress(raw.read_bytes()))
            dl.extract_tar(arc, self.dir / "zs")
            self.assertEqual((self.dir / "zs" / "f.txt").read_bytes(), b"zstd!")
        with patch.object(dl, "zstd_backend", return_value=None), patch.object(dl, "_zstd_binary", return_value=None):
            with self.assertRaises(dl.DownloadError) as cm:
                dl.extract_tar(arc, self.dir / "zn")
            self.assertEqual(cm.exception.key, "engine.error.no_zstd")


if __name__ == "__main__":
    unittest.main()
