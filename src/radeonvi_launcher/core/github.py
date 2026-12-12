# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
#
# Version parsing and release filtering follow freaky-larp's updater.py
# (https://gitlab.com/freaky-larp-group/freaky-larp @ 1d40a7e), GPL-3.0.
# See THIRD_PARTY_NOTICES.md.
"""GitHub Releases API client with an ETag cache (spec sections 10 and 11).

* ``GET https://api.github.com/repos/<owner>/<repo>/releases`` with
  ``If-None-Match``; a ``304`` reuses the cached body and does not count
  against the anonymous rate limit (60 requests/hour).
* Responses are cached under ``$XDG_CACHE_HOME/radeonvi-launcher/github/``.
  Requests within ``min_interval`` seconds reuse the cache without touching
  the network. When the network fails or the rate limit is hit, the last
  cached listing is returned (``client.stale`` is then True).
* :class:`Version` implements numeric semver precedence (``0.1.1-beta.2`` <
  ``0.1.1``); unparsable tags are ignored for update decisions.

The transport is injectable so tests run against canned responses or
``file://`` fixtures. No Qt imports.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import time
import urllib.error
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import total_ordering
from pathlib import Path
from typing import Any

from radeonvi_launcher import __version__
from radeonvi_launcher.core import download as dl
from radeonvi_launcher.core.types import ReleaseAsset, ReleaseInfo, UpdateChannel

API_ROOT = "https://api.github.com"
API_VERSION = "2022-11-28"
USER_AGENT = f"RadeonVI-Launcher/{__version__}"
#: Reuse a cached listing for this long before asking GitHub again.
DEFAULT_MIN_INTERVAL = 300.0
CACHE_SCHEMA = 1


# ============================================================ versions
_VERSION_RE = re.compile(
    r"^[vV]?(?P<core>\d+(?:\.\d+)*)"
    r"(?:-(?P<pre>[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*))?"
    r"(?:\+(?P<build>[0-9A-Za-z.-]+))?$"
)


@total_ordering
@dataclass(frozen=True)
class Version:
    """Parsed ``[v]X.Y.Z[-pre][+build]``; compare with semver precedence.

    Trailing ``.0`` components are insignificant (``1.5 == 1.5.0``); build
    metadata is ignored for ordering.
    """

    release: tuple[int, ...]
    pre: tuple[str, ...] = ()
    build: str = ""

    @classmethod
    def parse(cls, text: str | None) -> Version | None:
        if not isinstance(text, str):
            return None
        m = _VERSION_RE.match(text.strip())
        if not m:
            return None
        release = tuple(int(p) for p in m.group("core").split("."))
        pre = tuple(re.split(r"[.-]", m.group("pre"))) if m.group("pre") else ()
        return cls(release, pre, m.group("build") or "")

    @property
    def is_prerelease(self) -> bool:
        return bool(self.pre)

    def _key(self) -> tuple[Any, ...]:
        rel = list(self.release)
        while len(rel) > 1 and rel[-1] == 0:
            rel.pop()
        pre_key = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in self.pre)
        # A release ranks above any of its prereleases.
        return (tuple(rel), 0 if self.pre else 1, pre_key)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    def __lt__(self, other: Version) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._key() < other._key()

    def __str__(self) -> str:
        text = ".".join(str(p) for p in self.release)
        if self.pre:
            text += "-" + ".".join(self.pre)
        return text


def parse_version(text: str | None) -> Version | None:
    return Version.parse(text)


def compare_versions(a: str, b: str) -> int | None:
    """-1/0/1, or None when either side does not parse."""
    va, vb = Version.parse(a), Version.parse(b)
    if va is None or vb is None:
        return None
    return (va > vb) - (va < vb)


def is_newer(current: str, candidate: str) -> bool:
    """True only when both parse and ``candidate`` > ``current``.

    A development version such as ``0.0.0+unknown`` parses and is older than
    every release; a git hash does not parse and never triggers an update.
    """
    result = compare_versions(candidate, current)
    return result is not None and result > 0


# ======================================================= SHA256SUMS
_SUMS_GNU = re.compile(r"^(?P<hex>[0-9a-fA-F]{64})\s+[ *]?(?P<name>.+?)\s*$")
_SUMS_BSD = re.compile(r"^SHA256\s*\((?P<name>.+)\)\s*=\s*(?P<hex>[0-9a-fA-F]{64})\s*$")


def parse_sha256sums(text: str) -> dict[str, str]:
    """``{file name: lower-case hex}`` from GNU (``hex  name``/``hex *name``) or BSD lines.

    Names are reduced to their basename; malformed lines are skipped.
    """
    sums: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = _SUMS_GNU.match(line) or _SUMS_BSD.match(line)
        if not m:
            continue
        name = m.group("name").strip().lstrip("*")
        name = name.replace("\\", "/").rsplit("/", 1)[-1]
        if name:
            sums[name] = m.group("hex").lower()
    return sums


# ========================================================= releases
def parse_release(obj: Any) -> ReleaseInfo | None:
    """One API release object -> :class:`ReleaseInfo` (None if malformed)."""
    if not isinstance(obj, Mapping):
        return None
    tag = obj.get("tag_name")
    if not isinstance(tag, str) or not tag.strip():
        return None
    assets: list[ReleaseAsset] = []
    for a in obj.get("assets") or ():
        if not isinstance(a, Mapping):
            continue
        name, url = a.get("name"), a.get("browser_download_url")
        if not isinstance(name, str) or not isinstance(url, str):
            continue
        size = a.get("size")
        assets.append(
            ReleaseAsset(
                name=name,
                url=url,
                size=size if isinstance(size, int) and size >= 0 else 0,
                content_type=str(a.get("content_type") or ""),
                digest=str(a.get("digest") or ""),
            )
        )
    return ReleaseInfo(
        tag=tag.strip(),
        name=str(obj.get("name") or ""),
        prerelease=bool(obj.get("prerelease")),
        draft=bool(obj.get("draft")),
        published_at=str(obj.get("published_at") or ""),
        html_url=str(obj.get("html_url") or ""),
        body=str(obj.get("body") or ""),
        assets=tuple(assets),
    )


def parse_releases(data: bytes | str | Any) -> tuple[ReleaseInfo, ...]:
    """Parse the ``/releases`` JSON array (bytes, text or already-decoded)."""
    if isinstance(data, (bytes, bytearray)):
        data = data.decode("utf-8", errors="replace")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except json.JSONDecodeError as exc:
            raise GitHubError(f"invalid release JSON: {exc}", key="updater.error.bad_response") from exc
    if not isinstance(data, list):
        raise GitHubError("release listing is not a JSON array", key="updater.error.bad_response")
    out = [r for r in (parse_release(o) for o in data) if r is not None]
    return tuple(out)


def select_releases(
    releases: Iterable[ReleaseInfo],
    *,
    channel: UpdateChannel | str = UpdateChannel.STABLE,
    require_assets: Sequence[str] | Callable[[ReleaseInfo], bool] = (),
) -> list[ReleaseInfo]:
    """Usable releases, newest first: no drafts, prereleases only on Beta,
    parsable tags only, deduplicated by tag, carrying ``require_assets``.
    """
    beta = UpdateChannel(channel) is UpdateChannel.BETA
    seen: set[str] = set()
    found: list[tuple[Version, ReleaseInfo]] = []
    for rel in releases:
        if rel.draft or (rel.prerelease and not beta) or rel.tag in seen:
            continue
        ver = Version.parse(rel.tag)
        if ver is None:
            continue
        if callable(require_assets):
            if not require_assets(rel):
                continue
        elif any(rel.asset(name) is None for name in require_assets):
            continue
        seen.add(rel.tag)
        found.append((ver, rel))
    found.sort(key=lambda item: item[0], reverse=True)
    return [rel for _, rel in found]


_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(?P<text>.+?)\s*$")


def notes_bullets(body: str, limit: int = 5) -> list[str]:
    """First ``limit`` bullet points of markdown release notes (for "What's new")."""
    out: list[str] = []
    for line in (body or "").splitlines():
        m = _BULLET.match(line)
        if not m:
            continue
        text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", m.group("text"))  # [x](url) -> x
        text = text.replace("**", "").replace("__", "").strip()
        if text:
            out.append(text)
        if len(out) >= limit:
            break
    return out


# =========================================================== client
class GitHubError(RuntimeError):
    """API failure; ``key`` is an i18n key (``updater.error.*``)."""

    def __init__(self, message: str, *, key: str = "updater.error.network", reset_at: float | None = None) -> None:
        super().__init__(message)
        self.key = key
        self.reset_at = reset_at


class RateLimited(GitHubError):
    def __init__(self, reset_at: float | None) -> None:
        super().__init__("GitHub API rate limit exceeded", key="updater.error.rate_limited", reset_at=reset_at)


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""

    def header(self, name: str) -> str:
        low = name.lower()
        for k, v in self.headers.items():
            if k.lower() == low:
                return v
        return ""


Transport = Callable[[str, Mapping[str, str], float], HttpResponse]


def urllib_transport(url: str, headers: Mapping[str, str], timeout: float) -> HttpResponse:
    """Default transport (HTTPS via the host CA bundle); HTTP errors become statuses."""
    try:
        with dl.open_url(url, headers=headers, timeout=timeout) as resp:
            body = resp.read(dl.SMALL_LIMIT + 1)
            status = getattr(resp, "status", None) or 200
            hdrs = dict(resp.headers.items()) if getattr(resp, "headers", None) else {}
    except urllib.error.HTTPError as exc:
        hdrs = dict(exc.headers.items()) if exc.headers else {}
        try:
            body = exc.read() or b""
        except Exception:
            body = b""
        return HttpResponse(exc.code, hdrs, body)
    except dl.DownloadError as exc:
        raise GitHubError(str(exc), key="updater.error.network") from exc
    if len(body) > dl.SMALL_LIMIT:
        raise GitHubError("release listing too large", key="updater.error.bad_response")
    return HttpResponse(int(status), hdrs, body)


class GitHubClient:
    """Releases for one repository, cached with ETags.

    ``api_root`` may be a ``file://`` directory in tests: the listing is
    then read from ``<api_root>/repos/<owner>/<repo>/releases``.
    """

    def __init__(
        self,
        repo: str,
        *,
        cache_dir: os.PathLike[str] | str | None = None,
        transport: Transport | None = None,
        api_root: str = API_ROOT,
        timeout: float = 15.0,
        min_interval: float = DEFAULT_MIN_INTERVAL,
        offline: bool = False,
        clock: Callable[[], float] = time.time,
        per_page: int = 50,
    ) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            raise ValueError(f"invalid repository name: {repo!r}")
        self.repo = repo
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self.transport = transport or urllib_transport
        self.api_root = api_root.rstrip("/")
        self.timeout = timeout
        self.min_interval = min_interval
        self.offline = offline
        self.clock = clock
        self.per_page = per_page
        #: True when the last :meth:`releases` result came from an outdated cache.
        self.stale = False
        #: ``network`` | ``not_modified`` | ``cache`` | ``stale_cache``
        self.last_source = ""
        #: Last error that was answered from the cache (for a UI hint).
        self.last_error: GitHubError | None = None
        self.last_fetch: float | None = None

    # ------------------------------------------------------------ cache
    @property
    def releases_url(self) -> str:
        url = f"{self.api_root}/repos/{self.repo}/releases"
        if self.api_root.startswith("file:"):
            return url
        return f"{url}?per_page={self.per_page}"

    @property
    def cache_file(self) -> Path | None:
        if self.cache_dir is None:
            return None
        return self.cache_dir / (self.repo.replace("/", "__") + ".releases.json")

    def _load_cache(self) -> dict[str, Any] | None:
        path = self.cache_file
        if path is None:
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("schema") != CACHE_SCHEMA:
            return None
        if data.get("url") != self.releases_url or not isinstance(data.get("body"), str):
            return None
        return data

    def _store_cache(self, etag: str, body: str, fetched_at: float) -> None:
        path = self.cache_file
        if path is None:
            return
        payload = {
            "schema": CACHE_SCHEMA,
            "url": self.releases_url,
            "etag": etag,
            "fetched_at": fetched_at,
            "body": body,
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".gh-", suffix=".tmp", dir=path.parent)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
            os.replace(tmp, path)
        except OSError:
            with contextlib.suppress(OSError, UnboundLocalError):
                os.unlink(tmp)

    def clear_cache(self) -> None:
        path = self.cache_file
        if path is not None:
            with contextlib.suppress(OSError):
                path.unlink()

    # ---------------------------------------------------------- request
    def _headers(self, etag: str) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": USER_AGENT,
        }
        if etag:
            headers["If-None-Match"] = etag
        return headers

    def _from_cache(self, cached: dict[str, Any], source: str, error: GitHubError | None) -> tuple[ReleaseInfo, ...]:
        self.last_source = source
        self.stale = source == "stale_cache"
        self.last_error = error
        self.last_fetch = float(cached.get("fetched_at") or 0) or None
        return parse_releases(cached["body"])

    def releases(self, *, force: bool = False) -> tuple[ReleaseInfo, ...]:
        """All releases as the API lists them (drafts/prereleases included).

        ``force`` skips the ``min_interval`` shortcut but still sends the
        ETag. Raises :class:`GitHubError` only when there is no cache to
        fall back to.
        """
        cached = self._load_cache()
        now = self.clock()
        if self.offline:
            if cached is not None:
                return self._from_cache(cached, "stale_cache", None)
            raise GitHubError("offline and no cached release list", key="updater.error.offline")
        if (
            cached is not None
            and not force
            and 0 <= now - float(cached.get("fetched_at") or 0) < self.min_interval
        ):
            return self._from_cache(cached, "cache", None)

        etag = str(cached.get("etag") or "") if cached else ""
        try:
            resp = self.transport(self.releases_url, self._headers(etag), self.timeout)
        except GitHubError as exc:
            if cached is not None:
                return self._from_cache(cached, "stale_cache", exc)
            raise

        if resp.status == 304 and cached is not None:
            self._store_cache(etag, cached["body"], now)
            cached["fetched_at"] = now
            return self._from_cache(cached, "not_modified", None)
        if resp.status in (403, 429) and (
            resp.header("X-RateLimit-Remaining") == "0" or resp.status == 429
        ):
            reset = resp.header("X-RateLimit-Reset")
            err: GitHubError = RateLimited(float(reset) if reset.isdigit() else None)
            if cached is not None:
                return self._from_cache(cached, "stale_cache", err)
            raise err
        if resp.status == 404:
            err = GitHubError(f"repository {self.repo} not found", key="updater.error.not_found")
            if cached is not None:
                return self._from_cache(cached, "stale_cache", err)
            raise err
        if not 200 <= resp.status < 300:
            err = GitHubError(f"GitHub API returned HTTP {resp.status}", key="updater.error.http")
            if cached is not None:
                return self._from_cache(cached, "stale_cache", err)
            raise err

        text = resp.body.decode("utf-8", errors="replace")
        releases = parse_releases(text)  # validate before caching
        self._store_cache(resp.header("ETag"), text, now)
        self.last_source = "network"
        self.stale = False
        self.last_error = None
        self.last_fetch = now
        return releases


__all__ = [
    "API_ROOT",
    "USER_AGENT",
    "GitHubClient",
    "GitHubError",
    "HttpResponse",
    "RateLimited",
    "Version",
    "compare_versions",
    "is_newer",
    "notes_bullets",
    "parse_release",
    "parse_releases",
    "parse_sha256sums",
    "parse_version",
    "select_releases",
    "urllib_transport",
]
