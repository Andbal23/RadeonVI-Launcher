# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Runtime DLLs for ``VODKA_RUNTIME_DIR`` (``fsr/``, ``xess/``, ``SDL3.dll``).

The manifest is ported from RadeonVI ``scripts/get-runtimes.ps1`` (same
author, GPL-3.0): vendor URLs and SHA-256 pins for the components the Linux
launch uses. Files are always downloaded from their publishers and verified;
they are never bundled with the launcher.

This module also holds the small download/extract helpers the readiness
fixes share (:class:`Fetcher`, :func:`safe_extract_tar`,
:func:`decompress_zstd`). ``file://`` URLs work, which the unit tests use.

No Qt imports.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import ssl
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from radeonvi_launcher import __version__, hostenv
from radeonvi_launcher.core.types import CancelToken, Emit, TaskEvent, null_emit

USER_AGENT = f"RadeonVI-Launcher/{__version__}"
CHUNK = 1 << 16

#: Host CA bundles (spec 9), first existing wins.
CA_BUNDLES: tuple[str, ...] = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/ca-bundle.pem",
    "/etc/ssl/cert.pem",
)


class DownloadError(RuntimeError):
    """A download failed or did not verify."""


class VerificationError(DownloadError):
    """Checksum mismatch; the target file was not touched."""


# ================================================================ fetching
def ssl_context() -> ssl.SSLContext:
    """TLS context using the host CA bundle (works inside the AppImage)."""
    for path in CA_BUNDLES:
        if os.path.isfile(path):
            try:
                return ssl.create_default_context(cafile=path)
            except (OSError, ssl.SSLError):
                continue
    return ssl.create_default_context()


def sha256_file(path: os.PathLike[str] | str) -> str:
    return _hash_file(path, "sha256")


def _hash_file(path: os.PathLike[str] | str, algo: str) -> str:
    h = hashlib.new(algo)
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Fetcher:
    """Minimal HTTPS/file downloader with ``.part`` files and checksum checks.

    Only ``https://`` and ``file://`` URLs are accepted. The readiness fixes
    take a fetcher so tests can inject ``file://`` fixtures or fakes.
    """

    def __init__(
        self,
        *,
        user_agent: str = USER_AGENT,
        timeout: float = 30.0,
        context: ssl.SSLContext | None = None,
        token: str | None = None,
    ) -> None:
        self.user_agent = user_agent
        self.timeout = timeout
        self._context = context
        self._token = token

    # ------------------------------------------------------------ helpers
    def _open(self, url: str, accept: str = "*/*") -> Any:
        scheme = urllib.parse.urlsplit(url).scheme.lower()
        if scheme not in ("https", "file"):
            raise DownloadError(f"refusing non-HTTPS URL: {url}")
        headers = {"User-Agent": self.user_agent, "Accept": accept}
        if self._token and "api.github.com" in url:
            headers["Authorization"] = f"Bearer {self._token}"
        req = urllib.request.Request(url, headers=headers)
        if scheme == "file":
            return urllib.request.urlopen(req, timeout=self.timeout)  # noqa: S310
        if self._context is None:
            self._context = ssl_context()
        return urllib.request.urlopen(req, timeout=self.timeout, context=self._context)  # noqa: S310

    def get_json(self, url: str) -> Any:
        try:
            with self._open(url, "application/vnd.github+json, application/json") as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise DownloadError(f"{url}: {exc}") from exc

    def get_text(self, url: str, limit: int = 1 << 20) -> str:
        try:
            with self._open(url) as resp:
                return resp.read(limit).decode("utf-8", errors="replace")
        except (urllib.error.URLError, OSError) as exc:
            raise DownloadError(f"{url}: {exc}") from exc

    def download(
        self,
        url: str,
        dest: os.PathLike[str] | str,
        *,
        sha256: str | None = None,
        sha512: str | None = None,
        size: int | None = None,
        emit: Emit = null_emit,
        cancel: CancelToken | None = None,
        task: str = "",
    ) -> Path:
        """Stream ``url`` to ``dest`` via ``dest.part``; verify, then rename.

        On any failure the ``.part`` file is removed and ``dest`` untouched.
        """
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        h256 = hashlib.sha256()
        h512 = hashlib.sha512() if sha512 else None
        done = 0
        try:
            with self._open(url) as resp, open(part, "wb") as out:
                total = size
                length = resp.headers.get("Content-Length") if hasattr(resp, "headers") else None
                if length and str(length).isdigit():
                    total = int(length)
                emit(TaskEvent.of_progress(0.0 if total else None, done_bytes=0, total_bytes=total, task=task))
                while True:
                    if cancel is not None:
                        cancel.raise_if_cancelled()
                    chunk = resp.read(CHUNK)
                    if not chunk:
                        break
                    out.write(chunk)
                    h256.update(chunk)
                    if h512 is not None:
                        h512.update(chunk)
                    done += len(chunk)
                    emit(
                        TaskEvent.of_progress(
                            done / total if total else None,
                            done_bytes=done,
                            total_bytes=total,
                            task=task,
                        )
                    )
            if sha256 and h256.hexdigest().lower() != sha256.lower():
                raise VerificationError(
                    f"{dest.name}: SHA-256 is {h256.hexdigest()}, expected {sha256.lower()}"
                )
            if sha512 and h512 is not None and h512.hexdigest().lower() != sha512.lower():
                raise VerificationError(f"{dest.name}: SHA-512 mismatch")
            os.replace(part, dest)
        except BaseException as exc:
            try:
                part.unlink()
            except OSError:
                pass
            if isinstance(exc, (urllib.error.URLError, OSError)) and not isinstance(exc, DownloadError):
                raise DownloadError(f"{url}: {exc}") from exc
            raise
        return dest


# ================================================================ extract
def _inside(base: Path, target: Path) -> bool:
    base_r = os.path.realpath(base)
    tgt_r = os.path.realpath(target)
    return os.path.commonpath([base_r, tgt_r]) == base_r


def safe_extract_tar(archive: os.PathLike[str] | str, dest: os.PathLike[str] | str, mode: str = "r:*") -> None:
    """Extract a tarball refusing absolute paths, ``..``, devices and escaping links."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, mode) as tar:
        members = tar.getmembers()
        for m in members:
            name = m.name
            if name.startswith("/") or ".." in Path(name).parts:
                raise DownloadError(f"unsafe path in archive: {name}")
            if m.isdev() or m.isfifo():
                raise DownloadError(f"device entry in archive: {name}")
            if m.issym():
                link_target = (dest / name).parent / m.linkname
                if m.linkname.startswith("/") or not _inside(dest, link_target):
                    raise DownloadError(f"link escapes archive: {name} -> {m.linkname}")
            if m.islnk():
                if m.linkname.startswith("/") or not _inside(dest, dest / m.linkname):
                    raise DownloadError(f"hard link escapes archive: {name}")
        if hasattr(tarfile, "data_filter"):
            tar.extractall(dest, members=members, filter="data")  # type: ignore[call-arg]
        else:  # pragma: no cover - Python < 3.10.12
            tar.extractall(dest, members=members)  # noqa: S202 (members validated above)


def decompress_zstd(src: os.PathLike[str] | str, dst: os.PathLike[str] | str) -> None:
    """``.zst`` -> plain file. Uses Python 3.14 ``compression.zstd``, the
    ``zstandard`` module or the host ``zstd`` binary, in that order."""
    src, dst = Path(src), Path(dst)
    try:
        from compression import zstd as _zstd  # type: ignore[import-not-found]

        with _zstd.open(src, "rb") as fin, open(dst, "wb") as fout:
            shutil.copyfileobj(fin, fout, CHUNK)
        return
    except ImportError:
        pass
    try:
        import zstandard  # type: ignore[import-not-found]

        with open(src, "rb") as fin, open(dst, "wb") as fout:
            zstandard.ZstdDecompressor().copy_stream(fin, fout)
        return
    except ImportError:
        pass
    binary = shutil.which("zstd", path=hostenv.child_env().get("PATH"))
    if not binary:
        raise DownloadError("cannot decompress .zst: install 'zstd' (package zstd)")
    with open(dst, "wb") as fout:
        proc = subprocess.run(
            [binary, "-d", "-c", "-q", str(src)],
            stdout=fout,
            stderr=subprocess.PIPE,
            env=hostenv.child_env(),
            check=False,
        )
    if proc.returncode != 0:
        raise DownloadError(f"zstd failed: {proc.stderr.decode(errors='replace').strip()}")


def install_file(src: Path, target: Path) -> None:
    """Copy ``src`` over ``target`` atomically (temp file + rename, never through a symlink)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        shutil.copyfile(src, tmp)
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink()


# ================================================================ manifest
@dataclass(frozen=True)
class RuntimeFile:
    name: str  # path inside the component folder
    sha256: str
    source: str = ""  # path inside the archive / relative to base; defaults to name

    @property
    def src(self) -> str:
        return self.source or self.name


@dataclass(frozen=True)
class RuntimeComponent:
    id: str
    label: str
    folder: str  # "" = runtime dir itself
    files: tuple[RuntimeFile, ...]
    archive: str = ""
    archive_sha256: str = ""
    base: str = ""
    required: bool = True
    marker: str = ""  # what run-linux.sh looks for: a folder name or a file

    def __post_init__(self) -> None:
        object.__setattr__(self, "files", tuple(self.files))

    @property
    def urls(self) -> tuple[str, ...]:
        if self.archive:
            return (self.archive,)
        return tuple(f"{self.base}/{f.src}" for f in self.files)


_FSR_BASE = (
    "https://github.com/GPUOpen-LibrariesAndSDKs/FidelityFX-SDK/raw/"
    "7539ae8b6568ad29ed78a753404351daf3b5cca7/Kits/FidelityFX"
)

#: Components ``scripts/run-linux.sh`` passes to the game (``LARP_FSR_PATH``,
#: ``LARP_XESS_PATH``, ``LARP_SDL_PATH``). DLSS/Streamline are NVIDIA-only.
MANIFEST: tuple[RuntimeComponent, ...] = (
    RuntimeComponent(
        id="fsr",
        label="AMD FidelityFX SDK 2.4.0",
        folder="fsr",
        base=_FSR_BASE,
        marker="fsr",
        files=(
            RuntimeFile(
                "amd_fidelityfx_loader_dx12.dll",
                "e2191d3c0828be45eb8affd4e3ec0378f2293adc345b772a7170edcf3b021ecb",
                "signedbin/amd_fidelityfx_loader_dx12.dll",
            ),
            RuntimeFile(
                "amd_fidelityfx_upscaler_dx12.dll",
                "aad4fccccb29084a655f9a4f9f613bd22c8c03fb4a0f8840148cc6543b4ccace",
                "signedbin/amd_fidelityfx_upscaler_dx12.dll",
            ),
            RuntimeFile(
                "amd_fidelityfx_framegeneration_dx12.dll",
                "e6843252f58b0341a0d80f6a20bc0d840643ee95bc48c22cac08745344577bb6",
                "signedbin/amd_fidelityfx_framegeneration_dx12.dll",
            ),
            RuntimeFile(
                "LICENSE.md",
                "32357259b965d6a8001e9e508ba60eda6034027c5923a7d226ffbaff813c2bfb",
                "docs/license.md",
            ),
        ),
    ),
    RuntimeComponent(
        id="xess",
        label="Intel XeSS SDK 3.0.2",
        folder="xess",
        archive="https://github.com/intel/xess/releases/download/v3.0.2/XeSS_SDK_3.0.2.zip",
        archive_sha256="88b8a373f30e33f3558a77a93e634f11b8132fc3047ea1a8edeead32b8471990",
        marker="xess",
        files=(
            RuntimeFile(
                "libxess.dll",
                "251659dd84a3e84de67c886a4186e01f3eca49b00641906fe38bb6b807e5d5b7",
                "bin/libxess.dll",
            ),
            RuntimeFile(
                "libxess_fg.dll",
                "ec5e0c65e075570c6ede72618bb666d0be0c2e10b2ea9762c0fe8cb8e375ab27",
                "bin/libxess_fg.dll",
            ),
            RuntimeFile(
                "libxell.dll",
                "d2030dcd694fda8f2ec7e044b13e6db8f0b56d4ba9113a5efad334e3f3ded8c7",
                "bin/libxell.dll",
            ),
            RuntimeFile(
                "LICENSE.txt",
                "784be42c39a4a4d03cf85d88e15e59d75828fca773ce45b8dbfffbd7eaf208df",
                "LICENSE.txt",
            ),
        ),
    ),
    RuntimeComponent(
        id="sdl3",
        label="SDL3 3.4.20",
        folder="",
        archive=(
            "https://github.com/libsdl-org/SDL/releases/download/release-3.4.20/"
            "SDL3-3.4.20-win32-x64.zip"
        ),
        archive_sha256="368bed8b24e44ad9ea372990814f2343fcfb9e468abb7f8f4a3bc146c7304752",
        marker="SDL3.dll",
        files=(
            RuntimeFile(
                "SDL3.dll",
                "66844f10251cc1c10619ed5d8e4e3224f564900ee6d69ba87d63de782addae40",
            ),
            RuntimeFile(
                "sdl3-license.txt",
                "1c040b8271b37e5076359f8fd54240e371114112924d2df81ef87c7d6a1dfdfd",
                "LICENSE.txt",
            ),
        ),
    ),
)

COMPONENTS: Mapping[str, RuntimeComponent] = {c.id: c for c in MANIFEST}


@dataclass(frozen=True)
class RuntimeStatus:
    """Verification result for one runtime dir."""

    dir: Path | None
    layout_ok: bool  # fsr/, xess/, SDL3.dll exist (what run-linux.sh needs)
    missing: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # component -> files
    mismatched: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    @property
    def verified(self) -> bool:
        return self.layout_ok and not self.missing and not self.mismatched

    @property
    def problem_components(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys([*self.missing, *self.mismatched]))


def layout_ok(runtime_dir: Path | None) -> bool:
    """True if ``runtime_dir`` has the ``fsr/``, ``xess/`` and ``SDL3.dll`` run-linux.sh uses."""
    if runtime_dir is None:
        return False
    return (
        (runtime_dir / "fsr").is_dir()
        and (runtime_dir / "xess").is_dir()
        and (runtime_dir / "SDL3.dll").is_file()
    )


def verify(
    runtime_dir: Path | None,
    components: Iterable[RuntimeComponent] = MANIFEST,
    *,
    check_hashes: bool = True,
    hash_cache: dict[tuple[str, float, int], str] | None = None,
) -> RuntimeStatus:
    """Check every manifest file exists (and matches its SHA-256)."""
    if runtime_dir is None:
        return RuntimeStatus(None, False, {c.id: tuple(f.name for f in c.files) for c in components})
    missing: dict[str, tuple[str, ...]] = {}
    bad: dict[str, tuple[str, ...]] = {}
    for comp in components:
        folder = runtime_dir / comp.folder if comp.folder else runtime_dir
        miss: list[str] = []
        mism: list[str] = []
        for f in comp.files:
            path = folder / f.name
            if not path.is_file():
                miss.append(f.name)
                continue
            if not check_hashes:
                continue
            try:
                st = path.stat()
                key = (str(path), st.st_mtime, st.st_size)
                digest = hash_cache.get(key) if hash_cache is not None else None
                if digest is None:
                    digest = sha256_file(path)
                    if hash_cache is not None:
                        hash_cache[key] = digest
            except OSError:
                miss.append(f.name)
                continue
            if digest.lower() != f.sha256.lower():
                mism.append(f.name)
        if miss:
            missing[comp.id] = tuple(miss)
        if mism:
            bad[comp.id] = tuple(mism)
    return RuntimeStatus(runtime_dir, layout_ok(runtime_dir), missing, bad)


def downloads_for(components: Iterable[RuntimeComponent] = MANIFEST) -> tuple[str, ...]:
    out: list[str] = []
    for c in components:
        out.extend(c.urls)
    return tuple(out)


def install(
    runtime_dir: Path,
    *,
    fetcher: Fetcher,
    stage_root: Path,
    components: Sequence[RuntimeComponent] | None = None,
    emit: Emit = null_emit,
    cancel: CancelToken | None = None,
) -> RuntimeStatus:
    """Download, verify and place the runtime files under ``runtime_dir``.

    Files already present with the right hash are skipped. Everything is
    staged under ``stage_root`` and verified before anything is copied.
    """
    comps = list(components) if components is not None else list(MANIFEST)
    stage_root.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="runtime-", dir=stage_root))
    try:
        for comp in comps:
            if cancel is not None:
                cancel.raise_if_cancelled()
            status = verify(runtime_dir, [comp])
            need = set(status.missing.get(comp.id, ())) | set(status.mismatched.get(comp.id, ()))
            if not need:
                emit(TaskEvent.of_line(f"{comp.label}: already verified", stream="launcher", task="runtime"))
                continue
            emit(TaskEvent.of_stage("setup.stage.downloading", text=comp.label, task="runtime"))
            staged: dict[str, Path] = {}
            if comp.archive:
                archive = fetcher.download(
                    comp.archive,
                    stage / f"{comp.id}.archive",
                    sha256=comp.archive_sha256,
                    emit=emit,
                    cancel=cancel,
                    task="runtime",
                )
                with zipfile.ZipFile(archive) as zf:
                    names = set(zf.namelist())
                    for f in comp.files:
                        if f.name not in need:
                            continue
                        if f.src not in names:
                            raise DownloadError(f"{comp.label}: archive has no {f.src}")
                        out = stage / comp.id / f.name
                        out.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(f.src) as fin, open(out, "wb") as fout:
                            shutil.copyfileobj(fin, fout, CHUNK)
                        staged[f.name] = out
            else:
                for f in comp.files:
                    if f.name not in need:
                        continue
                    staged[f.name] = fetcher.download(
                        f"{comp.base}/{f.src}",
                        stage / comp.id / f.name,
                        sha256=f.sha256,
                        emit=emit,
                        cancel=cancel,
                        task="runtime",
                    )
            emit(TaskEvent.of_stage("setup.stage.verifying", text=comp.label, task="runtime"))
            for f in comp.files:
                if f.name in staged and sha256_file(staged[f.name]).lower() != f.sha256.lower():
                    raise VerificationError(f"{comp.label}: {f.name} failed SHA-256 verification")
            folder = runtime_dir / comp.folder if comp.folder else runtime_dir
            for name, src in staged.items():
                install_file(src, folder / name)
        result = verify(runtime_dir, comps)
        emit(TaskEvent.of_done(task="runtime", data={"dir": str(runtime_dir), "verified": result.verified}))
        return result
    finally:
        shutil.rmtree(stage, ignore_errors=True)


__all__ = [
    "CA_BUNDLES",
    "COMPONENTS",
    "MANIFEST",
    "USER_AGENT",
    "DownloadError",
    "Fetcher",
    "RuntimeComponent",
    "RuntimeFile",
    "RuntimeStatus",
    "VerificationError",
    "decompress_zstd",
    "downloads_for",
    "install",
    "install_file",
    "layout_ok",
    "safe_extract_tar",
    "sha256_file",
    "ssl_context",
    "verify",
]
