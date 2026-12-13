# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
#
# The temp-file + SHA-256 + fsync + os.replace flow follows freaky-larp's
# updater.install() (https://gitlab.com/freaky-larp-group/freaky-larp
# @ 1d40a7e, linux/launcher/updater.py), GPL-3.0. See THIRD_PARTY_NOTICES.md.
"""Streamed downloads with ``.part`` files, SHA-256 verification and safe tar extraction.

* :func:`open_url` is the single place that opens URLs: ``https`` (host CA
  bundle from :mod:`core.certs`), ``http`` and ``file`` (tests, local
  mirrors). Every request carries ``User-Agent: RadeonVI-Launcher/<ver>``.
* :func:`download` streams into ``<dest>.part`` (or a given part path),
  reports :class:`TaskEvent` progress, honours a :class:`CancelToken`,
  verifies size and SHA-256, fsyncs and atomically renames. On any failure
  the part file is removed and ``dest`` is untouched.
* :func:`extract_tar` unpacks ``.tar``/``.tar.gz``/``.tar.xz``/``.tar.bz2``/
  ``.tar.zst`` with path-traversal, link and device checks. ``.zst`` uses
  :mod:`compression.zstd` (Python 3.14+), the ``zstandard`` module, or the
  host ``zstd`` binary, in that order.

Writes refuse targets inside the game's save directory when a
:class:`Paths` is passed. No Qt imports.
"""

from __future__ import annotations

import contextlib
import hashlib
import lzma
import os
import re
import shutil
import subprocess
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path, PurePosixPath
from typing import Any

from radeonvi_launcher import __version__, hostenv
from radeonvi_launcher.core import certs
from radeonvi_launcher.core.types import CancelToken, Emit, TaskCancelled, TaskEvent, null_emit
from radeonvi_launcher.paths import Paths

USER_AGENT = f"RadeonVI-Launcher/{__version__}"
CHUNK_SIZE = 256 * 1024
#: Upper bound for :func:`fetch_bytes` (release JSON, SHA256SUMS, notes).
SMALL_LIMIT = 8 * 1024 * 1024
#: Default cap on the total unpacked size of an archive.
EXTRACT_LIMIT = 4 * 1024 * 1024 * 1024
ALLOWED_SCHEMES = frozenset({"https", "http", "file"})
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


# ============================================================== errors
class DownloadError(RuntimeError):
    """Download/extract failure. ``key`` is an i18n key for the UI."""

    def __init__(self, message: str, *, key: str = "engine.error.download", url: str = "") -> None:
        super().__init__(message)
        self.key = key
        self.url = url


class ChecksumMismatch(DownloadError):
    def __init__(self, name: str, expected: str, actual: str) -> None:
        super().__init__(
            f"SHA-256 mismatch for {name}: expected {expected}, got {actual}",
            key="engine.error.checksum",
        )
        self.expected = expected
        self.actual = actual


class UnsafeArchive(DownloadError):
    def __init__(self, message: str) -> None:
        super().__init__(message, key="engine.error.unsafe_archive")


# =========================================================== hashing
def normalize_sha256(value: str) -> str:
    """Lower-case 64-hex digest; accepts the GitHub ``sha256:<hex>`` form.

    Raises :class:`ValueError` for anything else.
    """
    text = (value or "").strip().lower()
    if text.startswith("sha256:"):
        text = text[len("sha256:") :]
    if not _HEX64.match(text):
        raise ValueError(f"not a SHA-256 digest: {value!r}")
    return text


def sha256_file(path: os.PathLike[str] | str, *, cancel: CancelToken | None = None) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            if cancel is not None:
                cancel.raise_if_cancelled()
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def verify_sha256(path: os.PathLike[str] | str, expected: str) -> None:
    want = normalize_sha256(expected)
    got = sha256_file(path)
    if got != want:
        raise ChecksumMismatch(os.path.basename(os.fspath(path)), want, got)


# ============================================================== HTTP
def _check_url(url: str) -> str:
    scheme = urllib.parse.urlsplit(url).scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise DownloadError(f"unsupported URL scheme: {url!r}", key="engine.error.bad_url", url=url)
    return scheme


def open_url(
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    timeout: float = 30.0,
) -> Any:
    """Open ``url`` and return the response object (a context manager).

    HTTP errors raise :class:`urllib.error.HTTPError` (callers that care
    about 304/403 catch it); network failures raise :class:`DownloadError`
    with key ``engine.error.network``.
    """
    scheme = _check_url(url)
    hdrs = {"User-Agent": USER_AGENT}
    hdrs.update(headers or {})
    request = urllib.request.Request(url, headers=hdrs)
    try:
        if scheme == "https":
            return urllib.request.urlopen(request, timeout=timeout, context=certs.ssl_context())
        return urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError:
        raise
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise DownloadError(f"cannot open {url}: {exc}", key="engine.error.network", url=url) from exc


Opener = Callable[..., Any]


def fetch_bytes(
    url: str,
    *,
    max_bytes: int = SMALL_LIMIT,
    headers: Mapping[str, str] | None = None,
    timeout: float = 30.0,
    opener: Opener = open_url,
) -> bytes:
    """Read a small resource fully (refuses more than ``max_bytes``)."""
    try:
        with opener(url, headers=headers, timeout=timeout) as resp:
            data = resp.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        raise DownloadError(f"HTTP {exc.code} for {url}", key="engine.error.http", url=url) from exc
    if len(data) > max_bytes:
        raise DownloadError(f"{url} is larger than {max_bytes} bytes", key="engine.error.too_large", url=url)
    return data


def _content_length(resp: Any) -> int | None:
    try:
        value = resp.headers.get("Content-Length") if getattr(resp, "headers", None) else None
    except Exception:  # pragma: no cover - exotic response objects
        value = None
    if value is None:
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def default_part_path(dest: Path) -> Path:
    return dest.with_name(f".{dest.name}.part")


def download(
    url: str,
    dest: os.PathLike[str] | str,
    *,
    sha256: str | None = None,
    size: int | None = None,
    part: os.PathLike[str] | str | None = None,
    mode: int | None = None,
    emit: Emit = null_emit,
    cancel: CancelToken | None = None,
    paths: Paths | None = None,
    task: str = "download",
    timeout: float = 60.0,
    opener: Opener = open_url,
    max_bytes: int | None = None,
) -> Path:
    """Stream ``url`` to ``dest`` through a part file; returns ``dest``.

    ``sha256`` (hex or ``sha256:<hex>``) and ``size`` are verified before
    the rename. ``mode`` is applied to the part file before the rename.
    ``emit`` receives throttled ``progress`` events (fraction None when the
    size is unknown).
    """
    dest_p = Path(dest)
    part_p = Path(part) if part is not None else default_part_path(dest_p)
    if paths is not None:
        paths.assert_writable(dest_p)
        paths.assert_writable(part_p)
    want = normalize_sha256(sha256) if sha256 else None
    cancel = cancel or CancelToken()
    part_p.parent.mkdir(parents=True, exist_ok=True)
    dest_p.parent.mkdir(parents=True, exist_ok=True)

    digest = hashlib.sha256()
    done = 0
    try:
        try:
            resp_cm = opener(url, timeout=timeout)
        except urllib.error.HTTPError as exc:
            raise DownloadError(f"HTTP {exc.code} for {url}", key="engine.error.http", url=url) from exc
        with resp_cm as resp, open(part_p, "wb") as out:
            total = size if size else _content_length(resp)
            emit(TaskEvent.of_progress(0.0 if total else None, done_bytes=0, total_bytes=total, task=task))
            last = 0.0
            while True:
                cancel.raise_if_cancelled()
                chunk = resp.read(CHUNK_SIZE)
                if not chunk:
                    break
                out.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if max_bytes is not None and done > max_bytes:
                    raise DownloadError(f"{url} exceeds {max_bytes} bytes", key="engine.error.too_large", url=url)
                if total and done > total:
                    raise DownloadError(
                        f"{url}: received more than the expected {total} bytes",
                        key="engine.error.size",
                        url=url,
                    )
                now = time.monotonic()
                if now - last >= 0.1:
                    last = now
                    emit(
                        TaskEvent.of_progress(
                            done / total if total else None,
                            done_bytes=done,
                            total_bytes=total,
                            task=task,
                        )
                    )
            out.flush()
            os.fsync(out.fileno())
        if size is not None and done != size:
            raise DownloadError(
                f"{url}: expected {size} bytes, got {done}", key="engine.error.size", url=url
            )
        if want is not None:
            got = digest.hexdigest()
            if got != want:
                raise ChecksumMismatch(dest_p.name, want, got)
        if mode is not None:
            os.chmod(part_p, mode)
        os.replace(part_p, dest_p)
    except BaseException:
        with contextlib.suppress(OSError):
            part_p.unlink()
        raise
    emit(TaskEvent.of_progress(1.0, done_bytes=done, total_bytes=done, task=task))
    return dest_p


# ===================================================== zstd / tar
def _zstd_binary() -> str | None:
    return shutil.which("zstd", path=hostenv.child_env().get("PATH", os.defpath))


def zstd_backend() -> str | None:
    """Name of the available zstd decoder: ``stdlib``, ``zstandard``, ``binary`` or None."""
    try:
        import compression.zstd  # type: ignore[import-not-found]  # noqa: F401

        return "stdlib"
    except ImportError:
        pass
    try:
        import zstandard  # type: ignore[import-not-found]  # noqa: F401

        return "zstandard"
    except ImportError:
        pass
    return "binary" if _zstd_binary() else None


def zstd_available() -> bool:
    return zstd_backend() is not None


def archive_kind(name: str) -> str:
    """``zst`` | ``xz`` | ``gz`` | ``bz2`` | ``tar``; raises for unknown suffixes."""
    low = name.lower()
    for suffixes, kind in (
        ((".tar.zst", ".tzst"), "zst"),
        ((".tar.xz", ".txz"), "xz"),
        ((".tar.gz", ".tgz"), "gz"),
        ((".tar.bz2", ".tbz2"), "bz2"),
        ((".tar",), "tar"),
    ):
        if low.endswith(suffixes):
            return kind
    raise DownloadError(f"unsupported archive type: {name}", key="engine.error.archive_type")


@contextlib.contextmanager
def _open_tar_stream(archive: Path) -> Iterator[tarfile.TarFile]:
    kind = archive_kind(archive.name)
    if kind != "zst":
        mode = "r:" if kind == "tar" else f"r:{kind}"
        with tarfile.open(archive, mode) as tar:
            yield tar
        return
    backend = zstd_backend()
    if backend == "stdlib":
        from compression import zstd  # type: ignore[import-not-found]

        with zstd.open(archive, "rb") as raw, tarfile.open(fileobj=raw, mode="r|") as tar:
            yield tar
        return
    if backend == "zstandard":
        import zstandard  # type: ignore[import-not-found]

        with open(archive, "rb") as fh:
            reader = zstandard.ZstdDecompressor().stream_reader(fh)
            with tarfile.open(fileobj=reader, mode="r|") as tar:
                yield tar
        return
    binary = _zstd_binary()
    if binary is None:
        raise DownloadError(
            "zstd is not installed; install the 'zstd' package", key="engine.error.no_zstd"
        )
    proc = subprocess.Popen(
        [binary, "-dc", "--", os.fspath(archive)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=hostenv.child_env(),
    )
    assert proc.stdout is not None
    tar_error: BaseException | None = None
    try:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
            yield tar
    except (tarfile.TarError, EOFError) as exc:
        tar_error = exc
    finally:
        proc.stdout.close()
        err = proc.stderr.read() if proc.stderr else b""
        if proc.stderr:
            proc.stderr.close()
        code = proc.wait()
    if code != 0:
        raise DownloadError(
            f"zstd failed ({code}): {err.decode(errors='replace').strip()}", key="engine.error.extract"
        )
    if tar_error is not None:
        raise DownloadError(f"corrupt archive: {tar_error}", key="engine.error.extract") from tar_error


def _archive_errors() -> tuple[type[BaseException], ...]:
    errors: list[type[BaseException]] = [tarfile.TarError, EOFError, lzma.LZMAError, zlib.error]
    with contextlib.suppress(ImportError):
        from compression.zstd import ZstdError  # type: ignore[import-not-found]

        errors.append(ZstdError)
    with contextlib.suppress(ImportError):
        import zstandard  # type: ignore[import-not-found]

        errors.append(zstandard.ZstdError)
    return tuple(errors)


def _safe_member_name(name: str, strip_components: int) -> str | None:
    """Normalized relative POSIX path, or None when fully stripped. Raises on traversal."""
    raw = name.replace("\\", "/")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise UnsafeArchive(f"absolute path in archive: {name!r}")
    parts = [p for p in PurePosixPath(raw).parts if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise UnsafeArchive(f"path traversal in archive: {name!r}")
    if "\x00" in raw:
        raise UnsafeArchive(f"NUL byte in archive member name: {name!r}")
    parts = parts[strip_components:]
    if not parts:
        return None
    return "/".join(parts)


def extract_tar(
    archive: os.PathLike[str] | str,
    dest: os.PathLike[str] | str,
    *,
    strip_components: int = 0,
    allow_symlinks: bool = False,
    max_bytes: int = EXTRACT_LIMIT,
    emit: Emit = null_emit,
    cancel: CancelToken | None = None,
    paths: Paths | None = None,
    task: str = "extract",
) -> list[str]:
    """Safely unpack ``archive`` into ``dest`` (created); returns extracted file names.

    Rejects absolute paths, ``..``, device/FIFO members, hard links and (by
    default) symlinks. Permission bits are limited to ``0o755``/``0o644``.
    ``dest`` should be a fresh staging directory; the caller renames it into
    place.
    """
    archive_p = Path(archive)
    dest_p = Path(dest)
    if paths is not None:
        paths.assert_writable(dest_p)
    dest_p.mkdir(parents=True, exist_ok=True)
    dest_real = os.path.realpath(dest_p)
    cancel = cancel or CancelToken()
    try:
        return _extract(archive_p, dest_real, strip_components, allow_symlinks, max_bytes, emit, cancel, task)
    except _archive_errors() as exc:
        raise DownloadError(f"corrupt archive {archive_p.name}: {exc}", key="engine.error.extract") from exc


def _extract(
    archive_p: Path,
    dest_real: str,
    strip_components: int,
    allow_symlinks: bool,
    max_bytes: int,
    emit: Emit,
    cancel: CancelToken,
    task: str,
) -> list[str]:
    written: list[str] = []
    total = 0
    with _open_tar_stream(archive_p) as tar:
        for member in tar:
            cancel.raise_if_cancelled()
            rel = _safe_member_name(member.name, strip_components)
            if rel is None:
                continue
            target = os.path.join(dest_real, *rel.split("/"))
            if os.path.commonpath([os.path.realpath(os.path.dirname(target)), dest_real]) != dest_real:
                raise UnsafeArchive(f"member escapes destination: {member.name!r}")
            if member.isdir():
                os.makedirs(target, mode=0o755, exist_ok=True)
                continue
            if member.issym():
                if not allow_symlinks:
                    raise UnsafeArchive(f"symlink in archive: {member.name!r}")
                link = member.linkname
                resolved = os.path.normpath(os.path.join(os.path.dirname(target), link))
                if os.path.isabs(link) or os.path.commonpath([resolved, dest_real]) != dest_real:
                    raise UnsafeArchive(f"symlink escapes destination: {member.name!r} -> {link!r}")
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(target)
                os.symlink(link, target)
                written.append(rel)
                continue
            if not member.isfile():
                raise UnsafeArchive(f"unsupported member type in archive: {member.name!r}")
            total += member.size
            if total > max_bytes:
                raise UnsafeArchive(f"archive unpacks to more than {max_bytes} bytes")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            src = tar.extractfile(member)
            if src is None:  # pragma: no cover - isfile() guarantees a stream
                raise UnsafeArchive(f"cannot read member {member.name!r}")
            with contextlib.suppress(FileNotFoundError):
                if os.path.islink(target):
                    os.unlink(target)
            with src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, CHUNK_SIZE)
            os.chmod(target, 0o755 if member.mode & 0o111 else 0o644)
            written.append(rel)
            if len(written) % 64 == 0:
                emit(TaskEvent.of_line(f"{len(written)} files", stream="launcher", task=task))
    return written


def remove_tree(path: os.PathLike[str] | str, *, paths: Paths | None = None) -> None:
    """``rm -rf`` guarded by the save-directory protection."""
    p = Path(path)
    if paths is not None:
        paths.assert_writable(p)
    if p.is_symlink() or p.is_file():
        p.unlink()
    elif p.exists():
        shutil.rmtree(p)


__all__ = [
    "CHUNK_SIZE",
    "USER_AGENT",
    "ChecksumMismatch",
    "DownloadError",
    "TaskCancelled",
    "UnsafeArchive",
    "archive_kind",
    "default_part_path",
    "download",
    "extract_tar",
    "fetch_bytes",
    "normalize_sha256",
    "open_url",
    "remove_tree",
    "sha256_file",
    "verify_sha256",
    "zstd_available",
    "zstd_backend",
]
