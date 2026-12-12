# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
#
# Adapted from freaky-larp (https://gitlab.com/freaky-larp-group/freaky-larp
# @ 1d40a7e, linux/launcher/updater.py), GPL-3.0: release discovery,
# checksum-verified download next to the AppImage and atomic replacement.
# See THIRD_PARTY_NOTICES.md.
"""Launcher self-update (spec section 11).

Flow for :meth:`Updater.apply`:

1. refuse unless running from an AppImage (``$APPIMAGE``) and nothing is
   busy (game, bench, engine build/install);
2. read ``SHA256SUMS`` from the release;
3. download to ``<dir($APPIMAGE)>/.RadeonVI-Launcher.part``;
4. verify SHA-256, ``chmod 755``;
5. run ``<part> --version`` and require the release version in its output;
6. move the old file to ``<name>.previous`` (exactly one copy is kept);
7. ``os.replace`` the part file onto ``$APPIMAGE``.

:meth:`Updater.restore_previous` swaps ``.previous`` back. Config, saves,
engines and caches live in XDG paths, outside the AppImage, so an update
never touches them.

Honest limitation: a same-origin ``SHA256SUMS`` protects against
corruption and truncated downloads, not against a compromised GitHub
account. Signature checks (minisign) are a Phase 4 follow-up.

No Qt imports.
"""

from __future__ import annotations

import contextlib
import os
import stat
import subprocess
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from radeonvi_launcher import LAUNCHER_REPO, __version__, hostenv
from radeonvi_launcher.core import download as dl
from radeonvi_launcher.core.github import (
    GitHubClient,
    GitHubError,
    Version,
    is_newer,
    parse_sha256sums,
    select_releases,
)
from radeonvi_launcher.core.types import (
    CancelToken,
    Emit,
    ProcessState,
    ReleaseInfo,
    TaskEvent,
    UpdateChannel,
    null_emit,
)
from radeonvi_launcher.paths import Paths

APPIMAGE_ASSET = "RadeonVI-Launcher-x86_64.AppImage"
ZSYNC_ASSET = APPIMAGE_ASSET + ".zsync"
SUMS_ASSET = "SHA256SUMS"
PART_NAME = ".RadeonVI-Launcher.part"
PREVIOUS_SUFFIX = ".previous"
#: Embedded by appimagetool ``-u`` for AppImageUpdate / Gear Lever delta updates.
UPDATE_INFORMATION = (
    "gh-releases-zsync|Andbal23|RadeonVI-Launcher|latest|RadeonVI-Launcher-x86_64.AppImage.zsync"
)
#: Upper bound for the downloaded AppImage (budget is 70 MB; leave headroom).
MAX_APPIMAGE_BYTES = 256 * 1024 * 1024
VERSION_TIMEOUT = 30.0

STAGES = ("checking", "downloading", "verifying", "applying", "restart")


def stage_key(name: str) -> str:
    return f"updater.stage.{name}"


# ====================================================== busy registry
class _Activities:
    """Process-wide set of long tasks that block self-update (bench, build...)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts: dict[str, int] = {}

    def begin(self, name: str) -> None:
        with self._lock:
            self._counts[name] = self._counts.get(name, 0) + 1

    def end(self, name: str) -> None:
        with self._lock:
            n = self._counts.get(name, 0) - 1
            if n > 0:
                self._counts[name] = n
            else:
                self._counts.pop(name, None)

    def active(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._counts))

    def clear(self) -> None:
        with self._lock:
            self._counts.clear()


ACTIVITIES = _Activities()


@contextlib.contextmanager
def activity(name: str) -> Iterator[None]:
    """Mark a long task (``"bench"``, ``"engine.build"``...) as running.

    While any activity is active, :meth:`Updater.can_self_update` refuses.
    """
    ACTIVITIES.begin(name)
    try:
        yield
    finally:
        ACTIVITIES.end(name)


def busy_activities() -> tuple[str, ...]:
    return ACTIVITIES.active()


# ============================================================ errors
class UpdateError(RuntimeError):
    """Refused or failed update; ``key`` is an ``updater.reason.*`` i18n key."""

    def __init__(self, message: str, *, key: str) -> None:
        super().__init__(message)
        self.key = key


def release_has_assets(rel: ReleaseInfo) -> bool:
    return rel.asset(APPIMAGE_ASSET) is not None and rel.asset(SUMS_ASSET) is not None


VersionProbe = Callable[[Path], str]


def probe_version(path: Path, *, timeout: float = VERSION_TIMEOUT) -> str:
    """Run ``<path> --version`` with a sanitized env; returns stdout+stderr.

    Tries the normal FUSE mount first and falls back to
    ``APPIMAGE_EXTRACT_AND_RUN=1`` (hosts without FUSE).
    """
    output = ""
    for extra in ({}, {"APPIMAGE_EXTRACT_AND_RUN": "1"}):
        try:
            proc = subprocess.run(
                [os.fspath(path), "--version"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=timeout,
                env=hostenv.child_env(extra),
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            output = str(exc)
            continue
        output = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode == 0:
            return output
    raise UpdateError(f"new AppImage did not start: {output.strip()[:300]}", key="updater.reason.version_mismatch")


class Updater:
    """:class:`~radeonvi_launcher.core.services.UpdaterService` implementation."""

    def __init__(
        self,
        paths: Paths,
        config: Any = None,
        *,
        env: Mapping[str, str] | None = None,
        client: GitHubClient | None = None,
        current_version: str = __version__,
        opener: dl.Opener = dl.open_url,
        version_probe: VersionProbe | None = None,
        game_running: Callable[[], bool] | None = None,
        integrator: Any = None,
    ) -> None:
        self.paths = paths
        self.config = config
        self._env = env
        self.client = client or GitHubClient(LAUNCHER_REPO, cache_dir=paths.github_cache_dir)
        self.current_version = current_version
        self.opener = opener
        self.version_probe = version_probe or probe_version
        self._game_running = game_running
        #: object with ``repoint(path)`` (core.integrate), or a callable returning one
        self._integrator = integrator
        self.last_check: float | None = None
        self.last_error: GitHubError | None = None

    # --------------------------------------------------------- environment
    @property
    def env(self) -> Mapping[str, str]:
        return os.environ if self._env is None else self._env

    def appimage_path(self) -> Path | None:
        """Resolved ``$APPIMAGE`` (symlinks followed), or None when not an AppImage run."""
        value = self.env.get("APPIMAGE", "")
        if not value or not os.path.isabs(value):
            return None
        real = Path(os.path.realpath(value))
        return real if real.is_file() else None

    def previous_path(self) -> Path | None:
        target = self.appimage_path()
        return target.with_name(target.name + PREVIOUS_SUFFIX) if target else None

    def has_previous(self) -> bool:
        prev = self.previous_path()
        return bool(prev and prev.is_file())

    def busy_reason(self) -> str:
        """``""`` when idle, else what blocks updates (``game``, ``bench``, ...)."""
        if self._game_running is not None:
            with contextlib.suppress(Exception):
                if self._game_running():
                    return "game"
        active = busy_activities()
        return active[0] if active else ""

    def can_self_update(self) -> tuple[bool, str]:
        target = self.appimage_path()
        if target is None:
            return False, "updater.reason.not_appimage"
        if self.busy_reason():
            return False, "updater.reason.busy"
        if not os.access(target.parent, os.W_OK | os.X_OK):
            return False, "updater.reason.read_only"
        return True, ""

    # ------------------------------------------------------------ config
    def _cfg(self, key: str, default: Any = None) -> Any:
        if self.config is None:
            return default
        try:
            value = self.config.get(key, default)
        except Exception:
            return default
        return default if value is None else value

    def channel(self) -> UpdateChannel:
        try:
            return UpdateChannel(str(self._cfg("update.channel", "stable")))
        except ValueError:
            return UpdateChannel.STABLE

    def _record_check(self) -> None:
        self.last_check = time.time()
        if self.config is None:
            return
        with contextlib.suppress(Exception):
            self.config.set("update.last_check", int(self.last_check))
            self.config.save()

    # ------------------------------------------------------------- check
    def available(self, *, channel: UpdateChannel | None = None, force: bool = False) -> list[ReleaseInfo]:
        """Installable releases on the channel, newest first (no version filter)."""
        releases = self.client.releases(force=force)
        self.last_error = self.client.last_error
        return select_releases(releases, channel=channel or self.channel(), require_assets=release_has_assets)

    def check(
        self, *, channel: UpdateChannel | None = None, force: bool = False
    ) -> ReleaseInfo | None:
        """Newest release newer than the running version, or None.

        Versions listed in ``update.skipped`` are ignored unless ``force``.
        Network errors without a cache raise :class:`GitHubError`.
        """
        candidates = self.available(channel=channel, force=force)
        self._record_check()
        skipped = set() if force else {str(s).lstrip("vV") for s in self._cfg("update.skipped", []) or []}
        for rel in candidates:
            if rel.version in skipped:
                continue
            if is_newer(self.current_version, rel.tag):
                return rel
            break  # newest usable release is not newer: up to date
        return None

    # ------------------------------------------------------------- apply
    def _expected_sha(self, release: ReleaseInfo, cancel: CancelToken) -> str:
        sums_asset = release.asset(SUMS_ASSET)
        if sums_asset is None:
            raise UpdateError(f"{release.tag} has no {SUMS_ASSET}", key="updater.reason.missing_asset")
        cancel.raise_if_cancelled()
        try:
            text = dl.fetch_bytes(sums_asset.url, max_bytes=64 * 1024, opener=self.opener).decode(
                "utf-8", errors="replace"
            )
        except dl.DownloadError as exc:
            raise UpdateError(str(exc), key="updater.reason.download") from exc
        sha = parse_sha256sums(text).get(APPIMAGE_ASSET)
        if not sha:
            raise UpdateError(f"{SUMS_ASSET} lists no {APPIMAGE_ASSET}", key="updater.reason.checksum")
        app_asset = release.asset(APPIMAGE_ASSET)
        if app_asset and app_asset.digest:
            with contextlib.suppress(ValueError):
                if dl.normalize_sha256(app_asset.digest) != sha:
                    raise UpdateError(
                        "SHA256SUMS and the GitHub asset digest disagree", key="updater.reason.checksum"
                    )
        return sha

    def _download_verified(
        self,
        release: ReleaseInfo,
        part: Path,
        emit: Emit,
        cancel: CancelToken,
    ) -> None:
        asset = release.asset(APPIMAGE_ASSET)
        if asset is None:
            raise UpdateError(f"{release.tag} has no {APPIMAGE_ASSET}", key="updater.reason.missing_asset")
        sha = self._expected_sha(release, cancel)
        emit(TaskEvent.of_stage(stage_key("downloading"), task="updater"))
        try:
            # Hash is verified separately so the stage text can say "Verifying".
            dl.download(
                asset.url,
                part,
                part=part.with_name(part.name + ".tmp"),
                size=asset.size or None,
                emit=emit,
                cancel=cancel,
                task="updater",
                opener=self.opener,
                max_bytes=MAX_APPIMAGE_BYTES,
                paths=self.paths,
            )
        except dl.DownloadError as exc:
            raise UpdateError(str(exc), key="updater.reason.download") from exc
        emit(TaskEvent.of_stage(stage_key("verifying"), task="updater"))
        try:
            dl.verify_sha256(part, sha)
        except dl.ChecksumMismatch as exc:
            raise UpdateError(str(exc), key="updater.reason.checksum") from exc
        os.chmod(part, 0o755)
        cancel.raise_if_cancelled()
        output = self.version_probe(part)
        want = Version.parse(release.tag)
        if want is None or not any(Version.parse(tok) == want for tok in output.split()):
            raise UpdateError(
                f"new AppImage reports {output.strip()[:120]!r}, expected {release.version}",
                key="updater.reason.version_mismatch",
            )

    def apply(
        self,
        release: ReleaseInfo,
        *,
        emit: Emit = null_emit,
        cancel: CancelToken | None = None,
        install_dir: os.PathLike[str] | str | None = None,
    ) -> Path:
        """Download, verify and install ``release``; returns the AppImage path.

        With ``install_dir`` (e.g. ``~/Applications`` when the current
        directory is read-only) the new AppImage is written there instead,
        the old file is left alone and the desktop entry is re-pointed.
        """
        cancel = cancel or CancelToken()
        current = self.appimage_path()
        if current is None:
            raise UpdateError("not running from an AppImage", key="updater.reason.not_appimage")
        if self.busy_reason():
            raise UpdateError(f"busy: {self.busy_reason()}", key="updater.reason.busy")
        emit(TaskEvent.of_stage(stage_key("checking"), task="updater"))
        if install_dir is not None:
            return self._apply_elsewhere(release, Path(install_dir), emit, cancel)

        ok, reason = self.can_self_update()
        if not ok:
            raise UpdateError(reason, key=reason)
        target = current
        part = target.with_name(PART_NAME)
        previous = target.with_name(target.name + PREVIOUS_SUFFIX)
        try:
            self._download_verified(release, part, emit, cancel)
            emit(TaskEvent.of_stage(stage_key("applying"), task="updater"))
            if self.busy_reason():  # the game may have started meanwhile
                raise UpdateError("busy", key="updater.reason.busy")
            os.replace(target, previous)
            try:
                os.replace(part, target)
            except OSError:
                os.replace(previous, target)
                raise
        except BaseException:
            with contextlib.suppress(OSError):
                part.unlink()
            raise
        emit(TaskEvent.of_stage(stage_key("restart"), task="updater"))
        emit(TaskEvent.of_done(task="updater", data={"path": str(target), "tag": release.tag}))
        return target

    def _apply_elsewhere(self, release: ReleaseInfo, directory: Path, emit: Emit, cancel: CancelToken) -> Path:
        self.paths.assert_writable(directory)
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / APPIMAGE_ASSET
        current = self.appimage_path()
        if current is not None and target == current:
            raise UpdateError("install_dir is the current location", key="updater.reason.read_only")
        part = directory / PART_NAME
        try:
            self._download_verified(release, part, emit, cancel)
            emit(TaskEvent.of_stage(stage_key("applying"), task="updater"))
            if target.exists():
                os.replace(target, target.with_name(target.name + PREVIOUS_SUFFIX))
            os.replace(part, target)
        except BaseException:
            with contextlib.suppress(OSError):
                part.unlink()
            raise
        integrator = self._integrator() if callable(self._integrator) else self._integrator
        if integrator is not None:
            with contextlib.suppress(Exception):
                integrator.repoint(target)
        emit(TaskEvent.of_stage(stage_key("restart"), task="updater"))
        emit(TaskEvent.of_done(task="updater", data={"path": str(target), "tag": release.tag}))
        return target

    # ----------------------------------------------------------- restore
    def restore_previous(self) -> bool:
        """Swap ``<AppImage>.previous`` with the current file. False if nothing to restore."""
        target = self.appimage_path()
        if target is None or self.busy_reason():
            return False
        previous = target.with_name(target.name + PREVIOUS_SUFFIX)
        if not previous.is_file():
            return False
        swap = target.with_name(f".{target.name}.swap")
        os.replace(target, swap)
        try:
            os.replace(previous, target)
        except OSError:
            os.replace(swap, target)
            raise
        os.replace(swap, previous)
        with contextlib.suppress(OSError):
            mode = target.stat().st_mode
            os.chmod(target, mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return True

    # ----------------------------------------------------------- restart
    def restart_argv(self, args: Sequence[str] = ()) -> list[str]:
        target = self.appimage_path()
        if target is None:
            raise UpdateError("not running from an AppImage", key="updater.reason.not_appimage")
        return [os.fspath(target), *args]

    def restart(self, args: Sequence[str] = ()) -> None:  # pragma: no cover - replaces the process
        """``exec`` the (new) AppImage with a sanitized env. Does not return."""
        argv = self.restart_argv(args)
        os.execve(argv[0], argv, hostenv.child_env())


def create_service(services: Any) -> Updater:
    def game_running() -> bool:
        launcher = getattr(services, "launcher", None)
        if launcher is None:
            return False
        return launcher.state() in (ProcessState.STARTING, ProcessState.RUNNING, ProcessState.STOPPING)

    return Updater(
        services.paths,
        services.config,
        game_running=game_running,
        # Extra services are built after the core ones: look the integrator up lazily.
        integrator=lambda: services.get("integrate"),
    )


__all__ = [
    "APPIMAGE_ASSET",
    "PART_NAME",
    "PREVIOUS_SUFFIX",
    "STAGES",
    "SUMS_ASSET",
    "UPDATE_INFORMATION",
    "ZSYNC_ASSET",
    "UpdateError",
    "Updater",
    "activity",
    "busy_activities",
    "create_service",
    "probe_version",
    "release_has_assets",
    "stage_key",
]
