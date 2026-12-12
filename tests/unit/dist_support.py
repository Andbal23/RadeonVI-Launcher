# SPDX-License-Identifier: GPL-3.0-or-later
"""Helpers for the distribution/update tests (github, download, engine, updater).

Everything is built under temp dirs and served through ``file://`` URLs or a
fake transport; nothing touches the network.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import tarfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from radeonvi_launcher.core.github import HttpResponse

ENGINE_PREFIX = "RadeonVI-engine-linux-x86_64-"

#: Minimal engine tree (contents are synthetic).
ENGINE_FILES: dict[str, bytes] = {
    "vodka.exe": b"MZ fake vodka.exe build 0123456789ab-rdna2\n",
    "shader-replace/0123456789abcdef.compute.dxil": b"DXBC" + b"\0" * 60,
    "shader-replace/0123456789abcdef.compute.views": b"views\n",
    "shader-replace/heap-2097152/0123456789abcdef.compute.dxil": b"DXBC" + b"\1" * 60,
    "scripts/run-linux.sh": b"#!/usr/bin/env bash\necho fake run\n",
    "scripts/auto-bench.py": b"print('bench')\n",
    "scripts/verify-log.sh": b"#!/usr/bin/env bash\n",
    "config/mangohud.conf": b"fps\n",
    "LICENSE": b"GPL-3.0\n",
}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def manifest_for(tag: str, files: Mapping[str, bytes], **extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "schema": 1,
        "tag": tag,
        "commit": "0123456789abcdef0123456789abcdef01234567",
        "built_at": "2026-12-12T10:00:00Z",
        "requires": {"mesa_min": "25.0", "vkd3d_min": "2.14", "proton_hint": "GE-Proton11-17"},
        "files": {name: sha256(body) for name, body in files.items()},
    }
    data.update(extra)
    return data


def write_tar(
    path: Path,
    members: Mapping[str, bytes],
    *,
    mode: str = "w:xz",
    symlinks: Mapping[str, str] | None = None,
    exec_names: tuple[str, ...] = ("scripts/run-linux.sh", "scripts/verify-log.sh"),
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, mode) as tar:
        for name, body in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(body)
            info.mode = 0o755 if name in exec_names else 0o644
            info.mtime = 1_800_000_000
            tar.addfile(info, io.BytesIO(body))
        for name, target in (symlinks or {}).items():
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            tar.addfile(info)
    return path


def make_bundle(
    directory: Path,
    tag: str,
    *,
    files: Mapping[str, bytes] | None = None,
    manifest: Mapping[str, Any] | None = None,
    ext: str = ".tar.xz",
) -> Path:
    """Engine bundle archive ``<prefix><tag><ext>`` with a manifest; returns its path."""
    files = dict(ENGINE_FILES if files is None else files)
    man = dict(manifest) if manifest is not None else manifest_for(tag, files)
    members = dict(files)
    members["ENGINE_MANIFEST.json"] = json.dumps(man).encode()
    path = directory / f"{ENGINE_PREFIX}{tag}{ext}"
    if ext == ".tar.zst":
        raw = directory / f"{ENGINE_PREFIX}{tag}.tar"
        write_tar(raw, members, mode="w")
        from compression import zstd  # type: ignore[import-not-found]  # Python 3.14+

        path.write_bytes(zstd.compress(raw.read_bytes()))
        raw.unlink()
        return path
    return write_tar(path, members, mode="w:xz" if ext == ".tar.xz" else "w:gz")


def sums_text(paths: list[Path]) -> str:
    return "".join(f"{sha256(p.read_bytes())}  {p.name}\n" for p in paths)


def asset_json(path: Path, *, name: str | None = None, digest: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": name or path.name,
        "browser_download_url": path.as_uri(),
        "size": path.stat().st_size if path.exists() else 0,
    }
    if digest:
        out["digest"] = digest
    return out


def write_listing(api_root: Path, repo: str, releases: list[dict[str, Any]]) -> str:
    """Store a ``/releases`` listing under ``api_root``; returns the file:// api root."""
    target = api_root / "repos" / repo / "releases"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(releases), encoding="utf-8")
    return api_root.as_uri()


def fake_appimage(path: Path, version: str, *, exit_code: int = 0) -> Path:
    """Executable shell script that answers ``--version`` like the launcher."""
    path.write_text(
        f'#!/bin/sh\nif [ "$1" = "--version" ]; then echo "RadeonVI Launcher {version}"; fi\nexit {exit_code}\n',
        encoding="utf-8",
    )
    os.chmod(path, 0o755)
    return path


class FakeTransport:
    """Canned GitHub API responses; records request headers."""

    def __init__(self, *responses: HttpResponse | Exception) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url: str, headers: Mapping[str, str], timeout: float) -> HttpResponse:
        self.calls.append((url, dict(headers)))
        if not self.responses:
            raise AssertionError(f"unexpected request to {url}")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item
