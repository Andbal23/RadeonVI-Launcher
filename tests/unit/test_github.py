# SPDX-License-Identifier: GPL-3.0-or-later
import json
import tempfile
import unittest
from pathlib import Path

from radeonvi_launcher.core.github import (
    GitHubClient,
    GitHubError,
    HttpResponse,
    RateLimited,
    Version,
    compare_versions,
    is_newer,
    notes_bullets,
    parse_release,
    parse_releases,
    parse_sha256sums,
    select_releases,
)
from radeonvi_launcher.core.types import UpdateChannel
from tests.unit.dist_support import FakeTransport, write_listing
from tests.unit.fixtures import fixture

APP = "RadeonVI-Launcher-x86_64.AppImage"
LISTING = fixture("releases", "launcher_releases.json").read_bytes()


class VersionTest(unittest.TestCase):
    def test_parse(self) -> None:
        v = Version.parse("v1.2.3-beta.2+abc")
        assert v is not None
        self.assertEqual(v.release, (1, 2, 3))
        self.assertEqual(v.pre, ("beta", "2"))
        self.assertEqual(v.build, "abc")
        self.assertTrue(v.is_prerelease)
        self.assertEqual(str(v), "1.2.3-beta.2")
        for bad in ("", "abc1234", "v", "1..2", "nightly", None, "1.2.3 beta"):
            self.assertIsNone(Version.parse(bad), bad)

    def test_ordering(self) -> None:
        order = ["0.1.0-alpha", "0.1.0-alpha.1", "0.1.0-alpha.beta", "0.1.0-beta", "0.1.0-beta.2",
                 "0.1.0-beta.11", "0.1.0-rc.1", "0.1.0", "0.1.1", "0.2.0", "1.0.0"]
        parsed = [Version.parse(v) for v in order]
        self.assertEqual(sorted(parsed, key=lambda x: x), parsed)  # type: ignore[arg-type,return-value]
        self.assertEqual(Version.parse("1.5"), Version.parse("1.5.0"))
        self.assertEqual(Version.parse("v1.5.0+build7"), Version.parse("1.5.0"))

    def test_is_newer(self) -> None:
        self.assertTrue(is_newer("0.1.0", "v0.1.1"))
        self.assertTrue(is_newer("0.1.1-beta.1", "0.1.1"))
        self.assertTrue(is_newer("0.0.0+unknown", "0.1.0"))
        self.assertFalse(is_newer("0.1.1", "0.1.1-beta.1"))
        self.assertFalse(is_newer("0.2.0", "0.1.9"))
        self.assertFalse(is_newer("1.5", "1.5.0"))
        self.assertFalse(is_newer("a9dfd49f", "1.5.2"))  # git hash never updates
        self.assertFalse(is_newer("0.1.0", "nightly"))
        self.assertIsNone(compare_versions("x", "1.0"))
        self.assertEqual(compare_versions("1.0.1", "1.0.0"), 1)


class Sha256SumsTest(unittest.TestCase):
    def test_parse_fixture(self) -> None:
        sums = parse_sha256sums(fixture("releases", "SHA256SUMS").read_text())
        self.assertEqual(sums[APP], "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855")
        self.assertEqual(sums[APP + ".zsync"][:8], "5891b5b5")  # lower-cased, '*' stripped
        self.assertEqual(sums["notes.md"], "0" * 64)  # BSD style, basename only
        self.assertEqual(len(sums), 3)

    def test_garbage(self) -> None:
        self.assertEqual(parse_sha256sums(""), {})
        self.assertEqual(parse_sha256sums("deadbeef  file\n" + "z" * 64 + "  f"), {})


class ReleaseParsingTest(unittest.TestCase):
    def test_parse_fixture(self) -> None:
        rels = parse_releases(LISTING)
        self.assertEqual(len(rels), 6)
        r = rels[2]
        self.assertEqual(r.tag, "v0.2.0")
        self.assertEqual(r.version, "0.2.0")
        self.assertIsNotNone(r.asset(APP))
        self.assertIsNone(r.asset("nope"))
        self.assertTrue(rels[0].draft)
        self.assertTrue(rels[1].prerelease)

    def test_malformed(self) -> None:
        self.assertIsNone(parse_release({"name": "no tag"}))
        self.assertIsNone(parse_release("x"))
        rel = parse_release({"tag_name": "v1", "assets": [{"name": 1}, "x", {"name": "a", "browser_download_url": "u", "size": -5}]})
        assert rel is not None
        self.assertEqual(len(rel.assets), 1)
        self.assertEqual(rel.assets[0].size, 0)
        with self.assertRaises(GitHubError):
            parse_releases(b"{not json")
        with self.assertRaises(GitHubError):
            parse_releases(b'{"message": "Not Found"}')

    def test_select_channels(self) -> None:
        rels = parse_releases(LISTING)
        need = (APP, "SHA256SUMS")
        stable = select_releases(rels, channel=UpdateChannel.STABLE, require_assets=need)
        self.assertEqual([r.tag for r in stable], ["v0.2.0", "v0.1.0"])
        beta = select_releases(rels, channel="beta", require_assets=need)
        self.assertEqual([r.tag for r in beta], ["v0.2.1-beta.1", "v0.2.0", "v0.1.0"])
        anyassets = select_releases(rels, channel="stable")
        self.assertIn("v0.1.9", [r.tag for r in anyassets])
        self.assertNotIn("nightly-abc1234", [r.tag for r in anyassets])
        dup = select_releases(list(rels) + list(rels), channel="stable", require_assets=need)
        self.assertEqual(len(dup), 2)
        pred = select_releases(rels, require_assets=lambda r: r.tag == "v0.1.0")
        self.assertEqual([r.tag for r in pred], ["v0.1.0"])

    def test_notes_bullets(self) -> None:
        body = parse_releases(LISTING)[2].body
        self.assertEqual(
            notes_bullets(body),
            ["Faster startup", "Bold fix with link", "Third", "Fourth", "Fifth"],
        )
        self.assertEqual(notes_bullets(body, limit=2), ["Faster startup", "Bold fix with link"])
        self.assertEqual(notes_bullets(""), [])


class ClientTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.now = 1_000_000.0

    def client(self, transport: FakeTransport, **kw) -> GitHubClient:
        return GitHubClient(
            "Andbal23/RadeonVI-Launcher",
            cache_dir=self.dir / "cache",
            transport=transport,
            clock=lambda: self.now,
            **kw,
        )

    def test_headers_cache_and_etag(self) -> None:
        t = FakeTransport(
            HttpResponse(200, {"ETag": 'W/"abc"'}, LISTING),
            HttpResponse(304, {}, b""),
        )
        c = self.client(t, min_interval=60)
        self.assertEqual(len(c.releases()), 6)
        url, headers = t.calls[0]
        self.assertEqual(url, "https://api.github.com/repos/Andbal23/RadeonVI-Launcher/releases?per_page=50")
        self.assertTrue(headers["User-Agent"].startswith("RadeonVI-Launcher/"))
        self.assertEqual(headers["Accept"], "application/vnd.github+json")
        self.assertNotIn("If-None-Match", headers)
        self.assertEqual(c.last_source, "network")
        # within min_interval: no request at all
        self.now += 10
        self.assertEqual(len(c.releases()), 6)
        self.assertEqual(c.last_source, "cache")
        self.assertEqual(len(t.calls), 1)
        # forced: conditional request answered with 304
        self.assertEqual(len(c.releases(force=True)), 6)
        self.assertEqual(t.calls[1][1]["If-None-Match"], 'W/"abc"')
        self.assertEqual(c.last_source, "not_modified")
        cached = json.loads(c.cache_file.read_text())  # type: ignore[union-attr]
        self.assertEqual(cached["fetched_at"], self.now)

    def test_stale_cache_on_errors(self) -> None:
        t = FakeTransport(
            HttpResponse(200, {"ETag": '"e1"'}, LISTING),
            GitHubError("down"),
            HttpResponse(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1234"}, b"{}"),
            HttpResponse(500, {}, b""),
        )
        c = self.client(t, min_interval=0)
        c.releases()
        for _ in range(3):
            self.now += 1
            self.assertEqual(len(c.releases()), 6)
            self.assertTrue(c.stale)
            self.assertEqual(c.last_source, "stale_cache")
        self.assertIsInstance(c.last_error, GitHubError)

    def test_errors_without_cache(self) -> None:
        with self.assertRaises(RateLimited) as cm:
            self.client(FakeTransport(HttpResponse(429, {}, b""))).releases()
        self.assertEqual(cm.exception.key, "updater.error.rate_limited")
        with self.assertRaises(GitHubError) as cm2:
            self.client(FakeTransport(HttpResponse(404, {}, b""))).releases()
        self.assertEqual(cm2.exception.key, "updater.error.not_found")
        with self.assertRaises(GitHubError):
            self.client(FakeTransport(HttpResponse(200, {}, b"<html>"))).releases()
        self.assertFalse((self.dir / "cache").exists() and any((self.dir / "cache").iterdir()))

    def test_offline(self) -> None:
        c = self.client(FakeTransport(), offline=True)
        with self.assertRaises(GitHubError) as cm:
            c.releases()
        self.assertEqual(cm.exception.key, "updater.error.offline")
        online = self.client(FakeTransport(HttpResponse(200, {}, LISTING)))
        online.releases()
        self.assertEqual(len(c.releases()), 6)
        self.assertTrue(c.stale)

    def test_corrupt_cache_is_ignored(self) -> None:
        c = self.client(FakeTransport(HttpResponse(200, {}, LISTING)))
        c.cache_file.parent.mkdir(parents=True)  # type: ignore[union-attr]
        c.cache_file.write_text("{broken")  # type: ignore[union-attr]
        self.assertEqual(len(c.releases()), 6)
        c.clear_cache()
        self.assertFalse(c.cache_file.exists())  # type: ignore[union-attr]

    def test_file_url_transport(self) -> None:
        root = write_listing(self.dir / "api", "Andbal23/RadeonVI-Launcher", json.loads(LISTING))
        c = GitHubClient("Andbal23/RadeonVI-Launcher", cache_dir=self.dir / "c2", api_root=root)
        self.assertEqual(len(c.releases()), 6)
        self.assertEqual(c.last_source, "network")

    def test_bad_repo_name(self) -> None:
        with self.assertRaises(ValueError):
            GitHubClient("../etc/passwd")


if __name__ == "__main__":
    unittest.main()
