# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Engine install (release bundles), source mode, builds and rollback (spec section 10).

Release mode
    ``Andbal23/RadeonVI`` releases carry
    ``RadeonVI-engine-linux-x86_64-<tag>.tar.zst`` (optionally ``.tar.xz``)
    plus ``SHA256SUMS``. The tar keeps the repo-relative layout that
    ``scripts/run-linux.sh`` expects::

        vodka.exe                      run-linux.sh: $root/vodka.exe
        shader-replace/**              next to vodka.exe (shader_replace.rs folder())
        scripts/run-linux.sh, auto-bench.py, verify-log.sh
        config/mangohud.conf
        LICENSE, licenses/*, ENGINE_MANIFEST.json

    Bundles install side by side into ``engines/<tag>/``; the current tag is
    stored in launcher.json (``paths.engine.tag``), never as a symlink.

Source mode
    An existing checkout (or a ``git clone`` into
    ``$XDG_DATA_HOME/radeonvi-launcher/src/RadeonVI``) built with
    ``scripts/build-linux.sh``. ``vodka.exe`` is then
    ``target/x86_64-pc-windows-msvc/release/vodka.exe`` and the shaders are
    ``target/shader-replace``.

Config keys used (launcher.json, owner C): ``paths.engine.mode``,
``paths.engine.tag``, ``paths.engine.source_dir``,
``paths.engine.previous_tag`` and ``paths.engine.keep`` (default 2).

No Qt imports.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any

from radeonvi_launcher import ENGINE_REPO, hostenv
from radeonvi_launcher.core import download as dl
from radeonvi_launcher.core.github import (
    GitHubClient,
    GitHubError,
    Version,
    parse_sha256sums,
    select_releases,
)
from radeonvi_launcher.core.types import (
    CancelToken,
    CommandRunner,
    Emit,
    EngineInfo,
    EngineMode,
    ProcessState,
    ReleaseAsset,
    ReleaseInfo,
    TaskCancelled,
    TaskEvent,
    UpdateChannel,
    null_emit,
)
from radeonvi_launcher.core.updater import activity
from radeonvi_launcher.paths import Paths

ENGINE_ASSET_PREFIX = "RadeonVI-engine-linux-x86_64-"
ENGINE_ASSET_EXTS: tuple[str, ...] = (".tar.zst", ".tar.xz")
SUMS_ASSET = "SHA256SUMS"
MANIFEST_NAME = "ENGINE_MANIFEST.json"
MANIFEST_SCHEMA = 1
EXE_NAME = "vodka.exe"
#: run-linux.sh looks for vodka.exe in this order.
EXE_CANDIDATES: tuple[str, ...] = ("vodka.exe", "target/x86_64-pc-windows-msvc/release/vodka.exe")
#: Files a usable engine root must contain besides vodka.exe.
REQUIRED_FILES: tuple[str, ...] = ("scripts/run-linux.sh",)
BUILD_SCRIPT = "scripts/build-linux.sh"
CLONE_URL = f"https://github.com/{ENGINE_REPO}.git"
DEFAULT_KEEP = 2
REQUIRE_KEYS: tuple[str, ...] = ("mesa_min", "vkd3d_min", "proton_hint")
#: Paths (relative to a source checkout) whose changes require a rebuild.
SOURCE_TREES: tuple[str, ...] = ("crates", "apps", "shaders")
SOURCE_FILES: tuple[str, ...] = ("Cargo.lock", "Cargo.toml")
_SKIP_DIRS = frozenset({"target", ".git", "node_modules", "__pycache__", ".claude"})
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
_STAGE_PREFIX = ".staging-"
_TRASH_PREFIX = ".trash-"


# ============================================================ errors
class EngineError(RuntimeError):
    """Engine task failure; ``key`` is an ``engine.error.*`` i18n key."""

    def __init__(self, message: str, *, key: str, data: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.key = key
        self.data = dict(data or {})


# ========================================================== manifest
@dataclass(frozen=True)
class EngineManifest:
    """``ENGINE_MANIFEST.json`` written by ``scripts/package-engine.sh``."""

    tag: str
    commit: str = ""
    built_at: str = ""
    files: Mapping[str, str] = field(default_factory=dict)
    requires: Mapping[str, str] = field(default_factory=dict)
    schema: int = MANIFEST_SCHEMA

    def __post_init__(self) -> None:
        object.__setattr__(self, "files", MappingProxyType(dict(self.files)))
        object.__setattr__(self, "requires", MappingProxyType(dict(self.requires)))

    @classmethod
    def from_json(cls, data: Any) -> EngineManifest:
        if not isinstance(data, Mapping):
            raise EngineError("manifest is not an object", key="engine.error.manifest")
        schema = data.get("schema", MANIFEST_SCHEMA)
        if not isinstance(schema, int) or schema > MANIFEST_SCHEMA:
            raise EngineError(f"unsupported manifest schema {schema!r}", key="engine.error.manifest")
        tag = data.get("tag")
        if not isinstance(tag, str) or not _TAG_RE.match(tag):
            raise EngineError(f"invalid manifest tag {tag!r}", key="engine.error.manifest")
        files_raw = data.get("files")
        if not isinstance(files_raw, Mapping) or not files_raw:
            raise EngineError("manifest lists no files", key="engine.error.manifest")
        files: dict[str, str] = {}
        for rel, digest in files_raw.items():
            if not isinstance(rel, str) or not isinstance(digest, str):
                raise EngineError("manifest file entry is not a string", key="engine.error.manifest")
            norm = _safe_rel(rel)
            if norm is None or not _HEX64.match(digest.lower()):
                raise EngineError(f"invalid manifest entry {rel!r}", key="engine.error.manifest")
            files[norm] = digest.lower()
        requires_raw = data.get("requires") or {}
        if not isinstance(requires_raw, Mapping):
            raise EngineError("manifest 'requires' is not an object", key="engine.error.manifest")
        requires = {str(k): str(v) for k, v in requires_raw.items() if v not in (None, "")}
        return cls(
            tag=tag,
            commit=str(data.get("commit") or ""),
            built_at=str(data.get("built_at") or ""),
            files=files,
            requires=requires,
            schema=schema,
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "tag": self.tag,
            "commit": self.commit,
            "built_at": self.built_at,
            "requires": dict(self.requires),
            "files": dict(sorted(self.files.items())),
        }


def _safe_rel(rel: str) -> str | None:
    """Normalized relative POSIX path or None if absolute/escaping."""
    if not rel or rel.startswith("/") or "\\" in rel or "\x00" in rel:
        return None
    parts = [p for p in PurePosixPath(rel).parts if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    return "/".join(parts)


def read_manifest(root: os.PathLike[str] | str) -> EngineManifest | None:
    """Manifest of an engine root; None when absent, :class:`EngineError` when invalid."""
    path = Path(root) / MANIFEST_NAME
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise EngineError(f"cannot read {path}: {exc}", key="engine.error.manifest") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise EngineError(f"invalid JSON in {path}: {exc}", key="engine.error.manifest") from exc
    return EngineManifest.from_json(data)


def verify_files(
    root: os.PathLike[str] | str,
    manifest: EngineManifest,
    *,
    cancel: CancelToken | None = None,
) -> list[str]:
    """Problems found (``missing: <path>`` / ``mismatch: <path>``); empty when intact."""
    base = Path(root)
    problems: list[str] = []
    for rel, want in sorted(manifest.files.items()):
        path = base.joinpath(*rel.split("/"))
        if not path.is_file():
            problems.append(f"missing: {rel}")
            continue
        if dl.sha256_file(path, cancel=cancel) != want:
            problems.append(f"mismatch: {rel}")
    return problems


# ======================================================== tree helpers
def find_exe(root: os.PathLike[str] | str | None) -> Path | None:
    """``vodka.exe`` the way run-linux.sh resolves it (``$root/vodka.exe`` first)."""
    if root is None:
        return None
    base = Path(root)
    for rel in EXE_CANDIDATES:
        path = base / rel
        if path.is_file():
            return path
    return None


def shader_dir(exe: os.PathLike[str] | str | None) -> Path | None:
    """Replacement shader folder as ``shader_replace.rs::folder()`` resolves it:
    ``<exe dir>/shader-replace``, else ``<exe dir>/../../shader-replace``.
    """
    if exe is None:
        return None
    at = Path(exe).parent
    for cand in (at / "shader-replace", at.parent.parent / "shader-replace"):
        if cand.is_dir():
            return cand
    return None


@dataclass(frozen=True)
class DxilStatus:
    """Replacement shader summary for the ``dxil`` readiness check."""

    dir: Path | None
    count: int = 0  # top-level *.dxil (1M heap)
    count_2m: int = 0  # heap-2097152/*.dxil (2M AMD heap)
    #: source mode: newest shader source is newer than the oldest DXIL
    stale: bool | None = None

    @property
    def present(self) -> bool:
        return self.dir is not None and self.count > 0


def _count(directory: Path, suffix: str) -> int:
    try:
        return sum(1 for e in os.scandir(directory) if e.is_file() and e.name.endswith(suffix))
    except OSError:
        return 0


def dxil_status(info: EngineInfo) -> DxilStatus:
    folder = shader_dir(info.exe)
    if folder is None:
        return DxilStatus(None)
    count = _count(folder, ".dxil")
    count_2m = _count(folder / "heap-2097152", ".dxil")
    stale: bool | None = None
    if info.mode is EngineMode.SOURCE and info.root is not None:
        src = info.root / "shaders"
        newest_src = _newest_mtime([src]) if src.is_dir() else 0.0
        oldest = None
        for d in (folder, folder / "heap-2097152"):
            with contextlib.suppress(OSError):
                for e in os.scandir(d):
                    if e.is_file() and e.name.endswith(".dxil"):
                        m = e.stat().st_mtime
                        oldest = m if oldest is None else min(oldest, m)
        if oldest is not None and newest_src:
            stale = newest_src > oldest
    return DxilStatus(folder, count, count_2m, stale)


def is_engine_root(path: os.PathLike[str] | str | None) -> bool:
    """A directory run-linux.sh can launch from (scripts + vodka.exe)."""
    if path is None:
        return False
    base = Path(path)
    return find_exe(base) is not None and all((base / rel).is_file() for rel in REQUIRED_FILES)


def is_source_checkout(path: os.PathLike[str] | str | None) -> bool:
    """A RadeonVI git checkout that ``scripts/build-linux.sh`` can build."""
    if path is None:
        return False
    base = Path(path)
    return (
        (base / BUILD_SCRIPT).is_file()
        and (base / "scripts" / "run-linux.sh").is_file()
        and (base / "Cargo.toml").is_file()
        and (base / "crates").is_dir()
    )


def source_candidates(paths: Paths) -> list[Path]:
    """Likely checkout locations (launcher clone first, then common home folders)."""
    home = paths.home
    cands = [
        paths.source_checkout_dir,
        home / "RadeonVI",
        home / "vodka-linux-amd",
        home / "src" / "RadeonVI",
        home / "src" / "vodka-linux-amd",
        home / "Projects" / "RadeonVI",
        home / "git" / "RadeonVI",
    ]
    return [c for c in dict.fromkeys(cands) if is_source_checkout(c)]


def _newest_mtime(roots: Iterable[Path], cancel: CancelToken | None = None) -> float:
    newest = 0.0
    stack = [r for r in roots]
    while stack:
        if cancel is not None:
            cancel.raise_if_cancelled()
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if e.name not in _SKIP_DIRS:
                                stack.append(Path(e.path))
                        elif e.is_file(follow_symlinks=False):
                            newest = max(newest, e.stat(follow_symlinks=False).st_mtime)
                    except OSError:
                        continue
        except OSError:
            continue
    return newest


def newest_source_mtime(root: os.PathLike[str] | str, cancel: CancelToken | None = None) -> float:
    base = Path(root)
    newest = _newest_mtime([base / t for t in SOURCE_TREES if (base / t).is_dir()], cancel)
    for name in SOURCE_FILES:
        with contextlib.suppress(OSError):
            newest = max(newest, (base / name).stat().st_mtime)
    return newest


def source_fresh(
    root: os.PathLike[str] | str,
    exe: os.PathLike[str] | str | None,
    *,
    commit_time: float | None = None,
) -> bool | None:
    """True when ``exe`` is newer than every source file (and the last commit)."""
    if exe is None:
        return None
    try:
        exe_m = Path(exe).stat().st_mtime
    except OSError:
        return None
    newest = newest_source_mtime(root)
    if commit_time:
        newest = max(newest, commit_time)
    return exe_m >= newest


# ================================================================ git
def _git_dir(root: Path) -> Path | None:
    dot = root / ".git"
    if dot.is_dir():
        return dot
    if dot.is_file():  # worktree: "gitdir: <path>"
        with contextlib.suppress(OSError):
            text = dot.read_text(encoding="utf-8").strip()
            if text.startswith("gitdir:"):
                p = Path(text.split(":", 1)[1].strip())
                return p if p.is_absolute() else (root / p).resolve()
    return None


def git_head(root: os.PathLike[str] | str) -> str:
    """Full commit hash of HEAD by reading ``.git`` directly ("" if unknown)."""
    gdir = _git_dir(Path(root))
    if gdir is None:
        return ""
    try:
        head = (gdir / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if re.fullmatch(r"[0-9a-f]{40,64}", head):
        return head
    if not head.startswith("ref:"):
        return ""
    ref = head.split(":", 1)[1].strip()
    common = gdir
    with contextlib.suppress(OSError):
        cd = (gdir / "commondir").read_text(encoding="utf-8").strip()
        common = (gdir / cd).resolve() if cd else gdir
    for base in (gdir, common):
        with contextlib.suppress(OSError):
            value = (base / ref).read_text(encoding="utf-8").strip()
            if re.fullmatch(r"[0-9a-f]{40,64}", value):
                return value
    with contextlib.suppress(OSError):
        for line in (common / "packed-refs").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1] == ref and re.fullmatch(r"[0-9a-f]{40,64}", parts[0]):
                return parts[0]
    return ""


# ========================================================== toolchain
@dataclass(frozen=True)
class ToolStatus:
    """One build prerequisite. ``hint_key`` names an ``engine.toolchain.hint.*`` text."""

    id: str
    ok: bool
    detail: str = ""
    required: bool = True

    @property
    def title_key(self) -> str:
        return f"engine.toolchain.{self.id}"

    @property
    def hint_key(self) -> str:
        return f"engine.toolchain.hint.{self.id}"


def _short(path: os.PathLike[str] | str, home: Path) -> str:
    text = os.fspath(path)
    h = os.fspath(home).rstrip("/")
    if h and (text == h or text.startswith(h + "/")):
        return "~" + text[len(h) :]
    return text


def _which(name: str, env: Mapping[str, str], extra_dirs: Sequence[Path] = ()) -> str | None:
    search = env.get("PATH", os.defpath)
    if extra_dirs:
        search = os.pathsep.join([search, *(os.fspath(d) for d in extra_dirs)])
    return shutil.which(name, path=search)


def _msvc_sdk(root: Path, env: Mapping[str, str], paths: Paths) -> Path | None:
    cands: list[Path] = []
    if env.get("MSVC_SDK"):
        cands.append(Path(env["MSVC_SDK"]))
    cands += [root / "deps" / "msvc", root.parent / "VIctory-xmem" / "deps" / "msvc", paths.cache_home / "xwin"]
    for cand in cands:
        if (cand / "VC").is_dir() and (cand / "Windows Kits").is_dir():
            return cand
    return None


def toolchain_report(
    root: os.PathLike[str] | str,
    *,
    paths: Paths,
    env: Mapping[str, str] | None = None,
    run: CommandRunner | None = None,
) -> list[ToolStatus]:
    """What ``scripts/build-linux.sh`` needs, mirroring its own lookups."""
    base = Path(root)
    env = os.environ if env is None else env
    cargo_bin = paths.home / ".cargo" / "bin"
    extra = [cargo_bin]
    out: list[ToolStatus] = []

    git = _which("git", env)
    out.append(ToolStatus("git", bool(git), _short(git or "", paths.home), required=False))

    cargo = _which("cargo", env, extra)
    out.append(ToolStatus("cargo", bool(cargo), _short(cargo or "", paths.home)))

    target = "x86_64-pc-windows-msvc"
    rustup = _which("rustup", env, extra)
    target_ok = False
    detail = ""
    if rustup and run is not None:
        res = run([rustup, "target", "list", "--installed"], timeout=10.0)
        if res.ok and target in res.stdout.split():
            target_ok, detail = True, target
    if not target_ok and rustup:
        # rust-toolchain.toml pins the target; rustup installs it on first build.
        with contextlib.suppress(OSError):
            if target in (base / "rust-toolchain.toml").read_text(encoding="utf-8"):
                target_ok, detail = True, f"{target} (rust-toolchain.toml)"
    out.append(ToolStatus("rust_target", target_ok, detail))

    sdk = _msvc_sdk(base, env, paths)
    out.append(ToolStatus("msvc_sdk", sdk is not None, _short(sdk, paths.home) if sdk else ""))

    dxc = env.get("DXC") or ""
    if not dxc and (base / "tools" / "dxc" / "bin" / "dxc").is_file():
        dxc = os.fspath(base / "tools" / "dxc" / "bin" / "dxc")
    if not dxc:
        dxc = _which("dxc", env) or ""
    out.append(ToolStatus("dxc", bool(dxc), _short(dxc, paths.home) if dxc else ""))

    for tool, var in (
        ("lld-link", "CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_LINKER"),
        ("clang-cl", "CC_x86_64_pc_windows_msvc"),
        ("llvm-lib", "AR_x86_64_pc_windows_msvc"),
    ):
        name = env.get(var) or tool
        found = _which(name, env)
        out.append(ToolStatus(tool.replace("-", "_"), bool(found), _short(found or "", paths.home)))
    return out


def missing_tools(report: Iterable[ToolStatus]) -> list[str]:
    return [t.id for t in report if t.required and not t.ok]


# ===================================================== streaming runs
def _split_lines(buf: bytes) -> tuple[list[bytes], bytes]:
    parts = re.split(rb"\r\n|\r|\n", buf)
    return parts[:-1], parts[-1]


def run_streaming(
    argv: Sequence[str],
    *,
    cwd: os.PathLike[str] | str,
    env: Mapping[str, str],
    emit: Emit = null_emit,
    cancel: CancelToken | None = None,
    log_path: os.PathLike[str] | str | None = None,
    task: str = "",
    kill_timeout: float = 5.0,
) -> int:
    """Run a long command, streaming merged stdout/stderr lines to ``emit`` and a log.

    Cancellation sends SIGTERM to the process group, SIGKILL after
    ``kill_timeout`` seconds, then raises :class:`TaskCancelled`.
    """
    cancel = cancel or CancelToken()
    log_fh = None
    if log_path is not None:
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        log_fh = open(log_path, "a", encoding="utf-8", errors="replace")
    try:
        proc = subprocess.Popen(
            list(argv),
            cwd=os.fspath(cwd),
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except OSError as exc:
        if log_fh:
            log_fh.close()
        raise EngineError(f"cannot run {argv[0]}: {exc}", key="engine.error.spawn") from exc
    assert proc.stdout is not None
    lines: queue.Queue[bytes | None] = queue.Queue()

    def reader() -> None:
        fd = proc.stdout.fileno()  # type: ignore[union-attr]
        rest = b""
        while True:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            done, rest = _split_lines(rest + chunk)
            for ln in done:
                lines.put(ln)
        if rest:
            lines.put(rest)
        lines.put(None)

    thread = threading.Thread(target=reader, name=f"rvl-stream-{task or 'cmd'}", daemon=True)
    thread.start()

    def handle(raw: bytes) -> None:
        text = raw.decode("utf-8", errors="replace")
        if not text.strip():
            return
        if log_fh:
            log_fh.write(text + "\n")
            log_fh.flush()
        emit(TaskEvent.of_line(text, stream="build", task=task))

    try:
        eof = False
        while not eof:
            if cancel.cancelled:
                _kill_group(proc, kill_timeout)
                raise TaskCancelled()
            try:
                item = lines.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                eof = True
            else:
                handle(item)
        code = proc.wait()
    finally:
        if proc.poll() is None:
            _kill_group(proc, kill_timeout)
        thread.join(timeout=2.0)
        proc.stdout.close()
        if log_fh:
            log_fh.close()
    return code


def _kill_group(proc: subprocess.Popen[bytes], timeout: float) -> None:
    for sig, wait in ((signal.SIGTERM, timeout), (signal.SIGKILL, 5.0)):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, sig)
        try:
            proc.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


# =========================================================== manager
def engine_asset_names(tag: str) -> list[str]:
    return [f"{ENGINE_ASSET_PREFIX}{tag}{ext}" for ext in ENGINE_ASSET_EXTS]


def choose_asset(release: ReleaseInfo, *, have_zstd: bool | None = None) -> ReleaseAsset | None:
    """``.tar.zst`` when a zstd decoder exists, else ``.tar.xz``."""
    zst, xz = (release.asset(n) for n in engine_asset_names(release.tag))
    if have_zstd is None:
        have_zstd = dl.zstd_available()
    if zst is not None and have_zstd:
        return zst
    return xz if xz is not None else (zst if have_zstd else None)


def release_has_engine(release: ReleaseInfo) -> bool:
    return release.asset(SUMS_ASSET) is not None and any(
        release.asset(n) is not None for n in engine_asset_names(release.tag)
    )


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class EngineManager:
    """:class:`~radeonvi_launcher.core.services.EngineService` implementation."""

    def __init__(
        self,
        paths: Paths,
        config: Any,
        *,
        client: GitHubClient | None = None,
        run: CommandRunner | None = None,
        env: Mapping[str, str] | None = None,
        game_running: Callable[[], bool] | None = None,
        opener: dl.Opener = dl.open_url,
    ) -> None:
        self.paths = paths
        self.config = config
        self.client = client or GitHubClient(ENGINE_REPO, cache_dir=paths.github_cache_dir)
        self.run = run
        self._env = env
        self._game_running = game_running
        self.opener = opener
        self.last_error: GitHubError | None = None
        self._lock = threading.RLock()
        self._info: EngineInfo | None = None
        self._integrity: dict[tuple[str, float, int], bool] = {}

    # ------------------------------------------------------------ config
    @property
    def env(self) -> Mapping[str, str]:
        return os.environ if self._env is None else self._env

    def _cfg(self, key: str, default: Any = None) -> Any:
        try:
            value = self.config.get(key, default)
        except Exception:
            return default
        return default if value is None else value

    def _set(self, values: Mapping[str, Any]) -> None:
        for key, value in values.items():
            self.config.set(key, value)
        self.config.save()

    def keep_versions(self) -> int:
        try:
            return max(1, int(self._cfg("paths.engine.keep", DEFAULT_KEEP)))
        except (TypeError, ValueError):
            return DEFAULT_KEEP

    def _ensure_idle(self) -> None:
        if self._game_running is not None:
            running = False
            with contextlib.suppress(Exception):
                running = bool(self._game_running())
            if running:
                raise EngineError("the game is running", key="engine.error.game_running")

    # ------------------------------------------------------------ query
    def installed_tags(self) -> list[str]:
        """Installed release tags, newest first."""
        root = self.paths.engines_dir
        try:
            names = [
                e.name
                for e in os.scandir(root)
                if e.is_dir(follow_symlinks=False)
                and not e.name.startswith(".")
                and _TAG_RE.match(e.name)
            ]
        except OSError:
            return []

        parsed = [n for n in names if Version.parse(n) is not None]
        other = sorted(n for n in names if Version.parse(n) is None)
        parsed.sort(key=lambda n: Version.parse(n), reverse=True)  # type: ignore[arg-type,return-value]
        return parsed + other

    def info(self, refresh: bool = False) -> EngineInfo:
        with self._lock:
            if self._info is not None and not refresh:
                return self._info
            self._info = self._compute_info(refresh)
            return self._info

    def _compute_info(self, deep: bool) -> EngineInfo:
        mode = str(self._cfg("paths.engine.mode", "") or "")
        tag = str(self._cfg("paths.engine.tag", "") or "")
        source = str(self._cfg("paths.engine.source_dir", "") or "")
        if mode == EngineMode.RELEASE.value and tag:
            return self._release_info(tag, deep)
        if mode == EngineMode.SOURCE.value and source:
            return self._source_info(Path(source))
        if mode == EngineMode.NONE.value:
            return EngineInfo(EngineMode.NONE)
        # Not configured: newest installed bundle, else a known checkout.
        tags = self.installed_tags()
        if tags:
            return self._release_info(tags[0], deep)
        if source and is_source_checkout(source):
            return self._source_info(Path(source))
        cands = source_candidates(self.paths)
        if cands:
            return self._source_info(cands[0])
        return EngineInfo(EngineMode.NONE)

    def _release_info(self, tag: str, deep: bool) -> EngineInfo:
        try:
            root = self.paths.engine_dir(tag)
        except ValueError:
            return EngineInfo(EngineMode.RELEASE, tag=tag, integrity_ok=False)
        exe = find_exe(root)
        if exe is None:
            return EngineInfo(EngineMode.RELEASE, root=root, tag=tag, integrity_ok=False)
        try:
            manifest = read_manifest(root)
        except EngineError:
            manifest = None
        if manifest is None:
            return EngineInfo(EngineMode.RELEASE, root=root, exe=exe, tag=tag, integrity_ok=False)
        integrity = self._check_integrity(root, manifest, exe, deep)
        return EngineInfo(
            EngineMode.RELEASE,
            root=root,
            exe=exe,
            tag=manifest.tag,
            commit=manifest.commit,
            built_at=manifest.built_at,
            integrity_ok=integrity,
            requires=manifest.requires,
        )

    def _check_integrity(self, root: Path, manifest: EngineManifest, exe: Path, deep: bool) -> bool:
        try:
            st = exe.stat()
            mst = (root / MANIFEST_NAME).stat()
        except OSError:
            return False
        key = (os.fspath(root), max(st.st_mtime, mst.st_mtime), st.st_size)
        if not deep and key in self._integrity:
            return self._integrity[key]
        ok = not verify_files(root, manifest) and is_engine_root(root)
        self._integrity[key] = ok
        return ok

    def _source_info(self, root: Path) -> EngineInfo:
        exe = find_exe(root)
        commit = git_head(root)
        built_at = ""
        fresh = None
        if exe is not None:
            with contextlib.suppress(OSError):
                built_at = _iso(exe.stat().st_mtime)
            fresh = source_fresh(root, exe, commit_time=self._commit_time(root))
        return EngineInfo(
            EngineMode.SOURCE,
            root=root,
            exe=exe,
            tag=self._describe(root),
            commit=commit[:12],
            built_at=built_at,
            fresh=fresh,
        )

    def _commit_time(self, root: Path) -> float | None:
        if self.run is None:
            return None
        res = self.run(["git", "-C", os.fspath(root), "log", "-1", "--format=%ct"], timeout=3.0)
        if res.ok and res.stdout.strip().isdigit():
            return float(res.stdout.strip())
        return None

    def _describe(self, root: Path) -> str:
        if self.run is None:
            return ""
        res = self.run(["git", "-C", os.fspath(root), "describe", "--tags", "--always"], timeout=3.0)
        return res.stdout.strip() if res.ok else ""

    # --------------------------------------------------------- releases
    def releases(self, refresh: bool = False) -> tuple[ReleaseInfo, ...]:
        """Engine releases with a Linux bundle, newest first (prereleases included).

        Network problems leave ``last_error`` set and return the cached list
        (or an empty tuple).
        """
        try:
            listing = self.client.releases(force=refresh)
        except GitHubError as exc:
            self.last_error = exc
            return ()
        self.last_error = self.client.last_error
        return tuple(select_releases(listing, channel=UpdateChannel.BETA, require_assets=release_has_engine))

    def _find_release(self, tag: str) -> ReleaseInfo:
        for refresh in (False, True):
            for rel in self.releases(refresh=refresh):
                if rel.tag == tag:
                    return rel
        if self.last_error is not None:
            raise EngineError(str(self.last_error), key=self.last_error.key)
        raise EngineError(f"no engine release {tag!r}", key="engine.error.no_release")

    # ---------------------------------------------------------- install
    def install(
        self, tag: str, *, emit: Emit = null_emit, cancel: CancelToken | None = None
    ) -> EngineInfo:
        """Download, verify and install release ``tag`` (``"latest"`` = newest stable)."""
        cancel = cancel or CancelToken()
        self._ensure_idle()
        with activity("engine.install"):
            emit(TaskEvent.of_stage("engine.stage.checking", task="engine.install"))
            if tag == "latest":
                stable = [r for r in self.releases(refresh=True) if not r.prerelease]
                if not stable:
                    raise EngineError("no engine release available", key="engine.error.no_release")
                release = stable[0]
            else:
                release = self._find_release(tag)
            return self.install_release(release, emit=emit, cancel=cancel)

    def install_release(
        self, release: ReleaseInfo, *, emit: Emit = null_emit, cancel: CancelToken | None = None
    ) -> EngineInfo:
        cancel = cancel or CancelToken()
        tag = release.tag
        final = self.paths.engine_dir(tag)  # validates the tag as a path component
        asset = choose_asset(release)
        if asset is None:
            key = "engine.error.no_zstd" if any(
                release.asset(n) for n in engine_asset_names(tag)
            ) else "engine.error.missing_asset"
            raise EngineError(f"{tag}: no installable engine bundle", key=key)
        sums = release.asset(SUMS_ASSET)
        if sums is None:
            raise EngineError(f"{tag}: no {SUMS_ASSET}", key="engine.error.missing_asset")
        try:
            sums_text = dl.fetch_bytes(sums.url, max_bytes=256 * 1024, opener=self.opener).decode(
                "utf-8", errors="replace"
            )
        except dl.DownloadError as exc:
            raise EngineError(str(exc), key=exc.key) from exc
        expected = parse_sha256sums(sums_text).get(asset.name)
        if not expected:
            raise EngineError(f"{SUMS_ASSET} lists no {asset.name}", key="engine.error.checksum")
        if asset.digest:
            with contextlib.suppress(ValueError):
                if dl.normalize_sha256(asset.digest) != expected:
                    raise EngineError("SHA256SUMS and asset digest disagree", key="engine.error.checksum")

        self.paths.assert_writable(self.paths.engines_dir)
        self.paths.downloads_dir.mkdir(parents=True, exist_ok=True)
        self.paths.engines_dir.mkdir(parents=True, exist_ok=True)
        archive = self.paths.downloads_dir / asset.name
        emit(TaskEvent.of_stage("engine.stage.downloading", task="engine.install"))
        try:
            dl.download(
                asset.url,
                archive,
                sha256=expected,
                size=asset.size or None,
                emit=emit,
                cancel=cancel,
                paths=self.paths,
                task="engine.install",
                opener=self.opener,
            )
        except dl.DownloadError as exc:
            raise EngineError(str(exc), key=exc.key) from exc

        staging = self.paths.engines_dir / f"{_STAGE_PREFIX}{tag}-{uuid.uuid4().hex[:8]}"
        try:
            emit(TaskEvent.of_stage("engine.stage.extracting", task="engine.install"))
            try:
                dl.extract_tar(archive, staging, emit=emit, cancel=cancel, paths=self.paths, task="engine.install")
            except dl.DownloadError as exc:
                raise EngineError(str(exc), key=exc.key) from exc
            emit(TaskEvent.of_stage("engine.stage.verifying", task="engine.install"))
            manifest = read_manifest(staging)
            if manifest is None:
                raise EngineError(f"{asset.name} has no {MANIFEST_NAME}", key="engine.error.manifest")
            if manifest.tag != tag:
                raise EngineError(
                    f"bundle says {manifest.tag!r}, release is {tag!r}", key="engine.error.manifest"
                )
            problems = verify_files(staging, manifest, cancel=cancel)
            if problems:
                raise EngineError(
                    "bundle files do not match the manifest: " + ", ".join(problems[:5]),
                    key="engine.error.integrity",
                    data={"problems": problems},
                )
            if not is_engine_root(staging):
                raise EngineError("bundle lacks vodka.exe or scripts/run-linux.sh", key="engine.error.layout")
            for script in (staging / "scripts").glob("*.sh"):
                os.chmod(script, 0o755)
            emit(TaskEvent.of_stage("engine.stage.installing", task="engine.install"))
            trash = None
            if final.exists():
                trash = self.paths.engines_dir / f"{_TRASH_PREFIX}{tag}-{uuid.uuid4().hex[:8]}"
                os.replace(final, trash)
            os.replace(staging, final)
            if trash is not None:
                dl.remove_tree(trash, paths=self.paths)
        except BaseException:
            with contextlib.suppress(OSError):
                dl.remove_tree(staging, paths=self.paths)
            raise
        finally:
            with contextlib.suppress(OSError):
                archive.unlink()

        cur_mode = self._cfg("paths.engine.mode", "")
        cur_tag = str(self._cfg("paths.engine.tag", "") or "")
        updates: dict[str, Any] = {"paths.engine.mode": EngineMode.RELEASE.value, "paths.engine.tag": tag}
        if cur_mode == EngineMode.RELEASE.value and cur_tag and cur_tag != tag:
            updates["paths.engine.previous_tag"] = cur_tag
        self._set(updates)
        self.prune()
        info = self.info(refresh=True)
        emit(TaskEvent.of_done(task="engine.install", data={"tag": tag}))
        return info

    # ------------------------------------------------------- selection
    def use_release(self, tag: str) -> EngineInfo:
        root = self.paths.engine_dir(tag)
        if not is_engine_root(root):
            raise EngineError(f"engine {tag!r} is not installed", key="engine.error.not_installed")
        cur_tag = str(self._cfg("paths.engine.tag", "") or "")
        updates: dict[str, Any] = {"paths.engine.mode": EngineMode.RELEASE.value, "paths.engine.tag": tag}
        if cur_tag and cur_tag != tag and self._cfg("paths.engine.mode") == EngineMode.RELEASE.value:
            updates["paths.engine.previous_tag"] = cur_tag
        self._set(updates)
        return self.info(refresh=True)

    def use_source(self, source_dir: os.PathLike[str] | str) -> EngineInfo:
        root = Path(source_dir).expanduser()
        if not is_source_checkout(root):
            raise EngineError(f"{root} is not a RadeonVI checkout", key="engine.error.not_checkout")
        updates: dict[str, Any] = {
            "paths.engine.mode": EngineMode.SOURCE.value,
            "paths.engine.source_dir": os.fspath(root),
        }
        if self._cfg("paths.engine.mode") == EngineMode.RELEASE.value and self._cfg("paths.engine.tag"):
            updates["paths.engine.previous_tag"] = self._cfg("paths.engine.tag")
        self._set(updates)
        return self.info(refresh=True)

    def rollback(self) -> EngineInfo:
        """Switch back to ``paths.engine.previous_tag`` (it must still be installed)."""
        self._ensure_idle()
        previous = str(self._cfg("paths.engine.previous_tag", "") or "")
        if not previous:
            raise EngineError("no previous engine version", key="engine.error.no_previous")
        try:
            root = self.paths.engine_dir(previous)
        except ValueError as exc:
            raise EngineError(str(exc), key="engine.error.no_previous") from exc
        if not is_engine_root(root):
            raise EngineError(f"previous engine {previous!r} is gone", key="engine.error.no_previous")
        current = str(self._cfg("paths.engine.tag", "") or "")
        updates: dict[str, Any] = {"paths.engine.mode": EngineMode.RELEASE.value, "paths.engine.tag": previous}
        updates["paths.engine.previous_tag"] = current if current and current != previous else ""
        self._set(updates)
        return self.info(refresh=True)

    # ------------------------------------------------------------ prune
    def prune(self, keep: int | None = None) -> list[str]:
        """Delete old bundles, keeping the newest ``keep`` plus current and previous."""
        keep = self.keep_versions() if keep is None else max(1, keep)
        tags = self.installed_tags()
        protect = {str(self._cfg("paths.engine.tag", "") or ""), str(self._cfg("paths.engine.previous_tag", "") or "")}
        keep_set = {t for t in protect if t in tags}
        removed: list[str] = []
        for tag in tags:  # newest first
            if tag in keep_set:
                continue
            if len(keep_set) < keep:
                keep_set.add(tag)
                continue
            self.remove(tag)
            removed.append(tag)
        # Leftovers from interrupted installs.
        with contextlib.suppress(OSError):
            for e in os.scandir(self.paths.engines_dir):
                if e.name.startswith((_STAGE_PREFIX, _TRASH_PREFIX)) and e.is_dir(follow_symlinks=False):
                    dl.remove_tree(e.path, paths=self.paths)
        return removed

    def remove(self, tag: str) -> None:
        current = str(self._cfg("paths.engine.tag", "") or "")
        if tag == current and self._cfg("paths.engine.mode") == EngineMode.RELEASE.value:
            raise EngineError("cannot remove the engine in use", key="engine.error.in_use")
        root = self.paths.engine_dir(tag)
        if root.is_dir() and not root.is_symlink():
            dl.remove_tree(root, paths=self.paths)
        with self._lock:
            self._info = None

    # ------------------------------------------------------- source mode
    def toolchain(self, source_dir: os.PathLike[str] | str | None = None) -> list[ToolStatus]:
        root = Path(source_dir) if source_dir else (self.info().root or self.paths.source_checkout_dir)
        return toolchain_report(root, paths=self.paths, env=self.env, run=self.run)

    def _build_env(self) -> dict[str, str]:
        env = hostenv.child_env(base=self.env)
        cargo_bin = os.fspath(self.paths.home / ".cargo" / "bin")
        parts = env.get("PATH", "").split(os.pathsep) if env.get("PATH") else []
        if os.path.isdir(cargo_bin) and cargo_bin not in parts:
            env["PATH"] = os.pathsep.join([*parts, cargo_bin])
        return env

    def clone(
        self,
        dest: os.PathLike[str] | str | None = None,
        *,
        ref: str | None = None,
        emit: Emit = null_emit,
        cancel: CancelToken | None = None,
        url: str = CLONE_URL,
    ) -> Path:
        """``git clone --depth 1`` the engine into ``dest`` (default: launcher data dir)."""
        target = Path(dest) if dest is not None else self.paths.source_checkout_dir
        self.paths.assert_writable(target)
        if target.exists() and any(target.iterdir()):
            raise EngineError(f"{target} is not empty", key="engine.error.clone_exists")
        target.parent.mkdir(parents=True, exist_ok=True)
        argv = ["git", "clone", "--depth", "1", "--progress"]
        if ref:
            if not _TAG_RE.match(ref):
                raise EngineError(f"invalid ref {ref!r}", key="engine.error.clone")
            argv += ["--branch", ref]
        argv += ["--", url, os.fspath(target)]
        emit(TaskEvent.of_stage("engine.stage.cloning", task="engine.clone"))
        with activity("engine.clone"):
            code = run_streaming(
                argv,
                cwd=target.parent,
                env=self._build_env(),
                emit=emit,
                cancel=cancel,
                log_path=self.paths.build_log(),
                task="engine.clone",
            )
        if code != 0:
            raise EngineError(f"git clone failed ({code})", key="engine.error.clone", data={"code": code})
        return target

    def build(
        self,
        source_dir: Path | None = None,
        *,
        emit: Emit = null_emit,
        cancel: CancelToken | None = None,
    ) -> EngineInfo:
        """Run ``scripts/build-linux.sh`` in a checkout and switch to source mode.

        Without ``source_dir`` the configured checkout is used, else the
        launcher's own clone (cloned first when missing).
        """
        cancel = cancel or CancelToken()
        self._ensure_idle()
        root: Path | None = Path(source_dir) if source_dir is not None else None
        if root is None:
            configured = str(self._cfg("paths.engine.source_dir", "") or "")
            root = Path(configured) if configured else self.paths.source_checkout_dir
            if not root.exists() and root == self.paths.source_checkout_dir:
                self.clone(root, emit=emit, cancel=cancel)
        if not is_source_checkout(root):
            raise EngineError(f"{root} is not a RadeonVI checkout", key="engine.error.not_checkout")
        self.paths.assert_writable(root)
        report = self.toolchain(root)
        missing = missing_tools(report)
        if missing:
            raise EngineError(
                "missing build tools: " + ", ".join(missing),
                key="engine.error.toolchain",
                data={"missing": missing},
            )
        log = self.paths.build_log()
        emit(TaskEvent.of_stage("engine.stage.building", task="engine.build", text=os.fspath(log)))
        with activity("engine.build"):
            code = run_streaming(
                ["bash", BUILD_SCRIPT],
                cwd=root,
                env=self._build_env(),
                emit=emit,
                cancel=cancel,
                log_path=log,
                task="engine.build",
            )
        if code != 0:
            raise EngineError(
                f"build failed with exit code {code}", key="engine.error.build", data={"code": code, "log": os.fspath(log)}
            )
        if find_exe(root) is None:
            raise EngineError("build finished but vodka.exe is missing", key="engine.error.build")
        info = self.use_source(root)
        emit(TaskEvent.of_done(task="engine.build", data={"log": os.fspath(log)}))
        return info


def create_service(services: Any) -> EngineManager:
    def game_running() -> bool:
        launcher = getattr(services, "launcher", None)
        if launcher is None:
            return False
        return launcher.state() in (ProcessState.STARTING, ProcessState.RUNNING, ProcessState.STOPPING)

    return EngineManager(services.paths, services.config, run=services.run, game_running=game_running)


__all__ = [
    "BUILD_SCRIPT",
    "ENGINE_ASSET_PREFIX",
    "MANIFEST_NAME",
    "SUMS_ASSET",
    "DxilStatus",
    "EngineError",
    "EngineManager",
    "EngineManifest",
    "ToolStatus",
    "choose_asset",
    "create_service",
    "dxil_status",
    "engine_asset_names",
    "find_exe",
    "git_head",
    "is_engine_root",
    "is_source_checkout",
    "missing_tools",
    "newest_source_mtime",
    "read_manifest",
    "release_has_engine",
    "run_streaming",
    "shader_dir",
    "source_candidates",
    "source_fresh",
    "toolchain_report",
    "verify_files",
]
