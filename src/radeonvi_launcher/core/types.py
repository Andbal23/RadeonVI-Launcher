# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Frozen shared types (Phase 0 contract; changes go through the lead).

All dataclasses are ``frozen=True``. Sequence fields are normalized to
tuples and mapping fields to read-only ``MappingProxyType`` in
``__post_init__`` so values can be shared across threads safely.

Use :func:`to_jsonable` for ``--json`` output and diagnostics.

No Qt imports.
"""

from __future__ import annotations

import dataclasses
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

if TYPE_CHECKING:
    from radeonvi_launcher.paths import Paths

_EMPTY: Mapping[str, Any] = MappingProxyType({})


def _freeze(obj: Any, **fields: str) -> None:
    """Normalize dataclass fields in place: ``"tuple"`` or ``"map"``."""
    for name, kind in fields.items():
        value = getattr(obj, name)
        if kind == "tuple" and not isinstance(value, tuple):
            object.__setattr__(obj, name, tuple(value or ()))
        elif kind == "map" and not isinstance(value, MappingProxyType):
            object.__setattr__(obj, name, MappingProxyType(dict(value or {})))


def to_jsonable(obj: Any) -> Any:
    """Convert dataclasses/enums/paths/mappings/tuples to plain JSON types."""
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_jsonable(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, Mapping):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [to_jsonable(v) for v in obj]
    return obj


# =============================================================== enums
class CheckStatus(str, Enum):
    """Readiness pill states (spec 4.2)."""

    READY = "ready"
    NEEDS_ACTION = "needs_action"
    CHECKING = "checking"
    OPTIONAL = "optional"  # optional item not set up; never blocks PLAY
    UNSUPPORTED = "unsupported"  # e.g. non-AMD GPU
    ERROR = "error"  # the check itself crashed; detail holds the reason


class CheckGroup(str, Enum):
    REQUIRED = "required"
    RECOMMENDED = "recommended"
    OPTIONAL = "optional"


class TaskKind(str, Enum):
    LINE = "line"
    PROGRESS = "progress"
    STAGE = "stage"
    DONE = "done"
    ERROR = "error"


class ProcessState(str, Enum):
    """PLAY button / game process state machine."""

    IDLE = "idle"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"


class EngineMode(str, Enum):
    RELEASE = "release"  # installed bundle under engines/<tag>/
    SOURCE = "source"  # a git checkout built with scripts/build-linux.sh
    NONE = "none"


class ProtonKind(str, Enum):
    """Ranking order is GE > CACHYOS > EXPERIMENTAL > VALVE > OTHER (spec 6)."""

    GE = "ge"
    CACHYOS = "cachyos"
    EXPERIMENTAL = "experimental"
    VALVE = "valve"
    OTHER = "other"


class Vkd3dSource(str, Enum):
    """Where the d3d12/d3d12core DLLs used by the game come from."""

    CUSTOM = "custom"  # VKD3D_DLL_DIR set by the user in linux.env
    LAUNCHER = "launcher"  # launcher-managed vkd3d-proton/<ver>/
    PROTON_BUILTIN = "proton_builtin"  # vkd3d-proton shipped inside Proton
    WINE_BUILTIN = "wine_builtin"  # Wine's own d3d12 ("Wine builtin DLL" at 0x40): broken
    MISSING = "missing"


class UpdateChannel(str, Enum):
    STABLE = "stable"
    BETA = "beta"


# ============================================================ commands
@dataclass(frozen=True)
class CommandResult:
    """Outcome of an injected command runner call (vulkaninfo, getent, ...)."""

    argv: tuple[str, ...]
    returncode: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False

    def __post_init__(self) -> None:
        _freeze(self, argv="tuple")

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out


class CommandRunner(Protocol):
    """``runner(argv, timeout=5.0, env=None) -> CommandResult``.

    Real runner: :func:`radeonvi_launcher.core.services.subprocess_runner`
    (sanitized env via hostenv). Tests inject canned results.
    """

    def __call__(
        self,
        argv: Sequence[str],
        *,
        timeout: float = 5.0,
        env: Mapping[str, str] | None = None,
    ) -> CommandResult: ...


class CancelToken:
    """Cooperative cancellation for long tasks (downloads, builds, fixes)."""

    __slots__ = ("_event",)

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise TaskCancelled()

    def wait(self, timeout: float) -> bool:
        """Sleep up to ``timeout`` seconds; returns True if cancelled meanwhile."""
        return self._event.wait(timeout)


class TaskCancelled(Exception):
    """Raised inside a task when its :class:`CancelToken` was cancelled."""


# ========================================================== task events
@dataclass(frozen=True)
class TaskEvent:
    """Progress stream from core tasks to the UI/CLI (``emit(event)``).

    * ``line``: one log line in ``text`` (``stream`` = stdout/stderr/launcher)
    * ``progress``: ``fraction`` 0..1 (None = indeterminate), optional bytes
    * ``stage``: ``stage`` is an i18n key (e.g. ``updater.stage.verifying``)
    * ``done``: task finished; ``data`` may carry a result
    * ``error``: task failed; ``text`` is a human message, ``data`` details
    """

    kind: TaskKind
    text: str = ""
    stream: str = ""
    fraction: float | None = None
    done_bytes: int | None = None
    total_bytes: int | None = None
    stage: str = ""
    task: str = ""
    data: Mapping[str, Any] = field(default=_EMPTY, compare=False, hash=False)
    ts: float = field(default_factory=time.time, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.kind, TaskKind):
            object.__setattr__(self, "kind", TaskKind(self.kind))
        _freeze(self, data="map")

    @classmethod
    def of_line(cls, text: str, *, stream: str = "stdout", task: str = "") -> TaskEvent:
        return cls(TaskKind.LINE, text=text, stream=stream, task=task)

    @classmethod
    def of_progress(
        cls,
        fraction: float | None,
        *,
        done_bytes: int | None = None,
        total_bytes: int | None = None,
        task: str = "",
    ) -> TaskEvent:
        if fraction is not None:
            fraction = min(1.0, max(0.0, float(fraction)))
        return cls(
            TaskKind.PROGRESS,
            fraction=fraction,
            done_bytes=done_bytes,
            total_bytes=total_bytes,
            task=task,
        )

    @classmethod
    def of_stage(cls, stage_key: str, *, text: str = "", task: str = "") -> TaskEvent:
        return cls(TaskKind.STAGE, stage=stage_key, text=text, task=task)

    @classmethod
    def of_done(
        cls, *, text: str = "", data: Mapping[str, Any] | None = None, task: str = ""
    ) -> TaskEvent:
        return cls(TaskKind.DONE, text=text, data=data or {}, task=task)

    @classmethod
    def of_error(
        cls, text: str, *, data: Mapping[str, Any] | None = None, task: str = ""
    ) -> TaskEvent:
        return cls(TaskKind.ERROR, text=text, data=data or {}, task=task)


Emit = Callable[[TaskEvent], None]


def null_emit(_event: TaskEvent) -> None:
    """Emit sink that drops everything."""


# ================================================================ checks
@dataclass(frozen=True)
class CheckResult:
    """Result of :meth:`Check.run`.

    ``detail`` is either an i18n key (no whitespace, contains a dot, e.g.
    ``setup.vkd3d.detail.wine_builtin``) rendered with ``detail_args``, or
    literal text. ``value`` is the detected value shown in mono (already
    privacy-safe for screenshots: shorten ``$HOME`` to ``~``). ``fix_ids``
    lists :class:`Fix` ids offered for this result, best first.
    """

    status: CheckStatus
    detail: str = ""
    value: str = ""
    fix_ids: tuple[str, ...] = ()
    detail_args: Mapping[str, Any] = field(default=_EMPTY, compare=False, hash=False)
    data: Mapping[str, Any] = field(default=_EMPTY, compare=False, hash=False)

    def __post_init__(self) -> None:
        if not isinstance(self.status, CheckStatus):
            object.__setattr__(self, "status", CheckStatus(self.status))
        _freeze(self, fix_ids="tuple", detail_args="map", data="map")

    @property
    def detail_is_key(self) -> bool:
        d = self.detail
        return bool(d) and "." in d and not any(ch.isspace() for ch in d)

    def render_detail(self, tr: Callable[..., str] | None = None) -> str:
        """Human text for ``detail`` in the current UI language."""
        if not self.detail_is_key:
            return self.detail
        if tr is None:
            from radeonvi_launcher.i18n import tr as _tr

            tr = _tr
        return tr(self.detail, **dict(self.detail_args))

    @property
    def ok(self) -> bool:
        """True when the item does not need attention."""
        return self.status in (CheckStatus.READY, CheckStatus.OPTIONAL)


@dataclass(frozen=True)
class CheckContext:
    """Everything a check or fix may look at. Build with ``Services.check_context()``.

    ``root``/``sysfs``/``home`` redirect filesystem probes to fixture trees.
    ``config`` is a read-only snapshot of launcher.json; ``env`` is the
    effective engine env (process env + linux.env). ``confirm`` must return
    True before any fix with ``needs_root`` runs a command; without it root
    fixes refuse.
    """

    paths: Paths
    config: Mapping[str, Any] = field(default=_EMPTY, compare=False, hash=False)
    env: Mapping[str, str] = field(default=_EMPTY, compare=False, hash=False)
    root: Path = Path("/")
    sysfs: Path = Path("/sys")
    hardware: HardwareInfo | None = None
    run: CommandRunner | None = field(default=None, compare=False, hash=False)
    confirm: Callable[[FixPlan], bool] | None = field(default=None, compare=False, hash=False)
    cancel: CancelToken = field(default_factory=CancelToken, compare=False, hash=False)
    game_running: bool = False
    offline: bool = False

    def __post_init__(self) -> None:
        _freeze(self, config="map", env="map")

    def host_path(self, path: str | Path) -> Path:
        """Map an absolute host path into ``root`` (identity when root is ``/``)."""
        p = Path(path)
        if self.root == Path("/") or not p.is_absolute():
            return p
        return self.root / p.relative_to("/")


class Check(ABC):
    """One readiness row. Subclasses set the class attributes and :meth:`run`.

    ``run`` must not raise for expected conditions (return NEEDS_ACTION etc.);
    the registry converts unexpected exceptions into ``CheckStatus.ERROR``.
    Checks must be fast (< 5 s, subprocesses with timeouts) and side-effect
    free.
    """

    id: ClassVar[str]
    group: ClassVar[CheckGroup]
    title_key: ClassVar[str]  # e.g. "setup.check.vkd3d.title"
    why_key: ClassVar[str] = ""  # "Why this matters" text
    order: ClassVar[int] = 100  # display order inside its group
    depends_on: ClassVar[tuple[str, ...]] = ()  # check ids that must be READY first

    @abstractmethod
    def run(self, ctx: CheckContext) -> CheckResult: ...


@dataclass(frozen=True)
class FixPlan:
    """What a fix will do, shown before it runs.

    ``command_preview`` is the exact shell-quoted command(s) for root fixes
    (shown in the confirm dialog); ``argv`` the command actually executed via
    ``pkexec``. ``downloads`` lists URLs fetched.
    """

    needs_root: bool
    command_preview: str = ""
    argv: tuple[str, ...] = ()
    summary: str = ""  # i18n key or literal text
    downloads: tuple[str, ...] = ()
    destructive: bool = False
    relogin_required: bool = False
    restart_required: bool = False

    def __post_init__(self) -> None:
        _freeze(self, argv="tuple", downloads="tuple")


class Fix(ABC):
    """An action that resolves a check.

    ``safe`` fixes (no root, not destructive) run from "Fix all safe items",
    FIX & PLAY and ``--fix safe``. ``apply`` reports through ``emit``, honours
    ``ctx.cancel``, raises on failure, and for ``needs_root`` plans calls
    ``ctx.confirm(plan)`` and aborts unless it returns True. Root commands
    only ever go through ``pkexec``.
    """

    id: ClassVar[str]
    title_key: ClassVar[str]
    safe: ClassVar[bool] = False

    @abstractmethod
    def plan(self, ctx: CheckContext) -> FixPlan: ...

    @abstractmethod
    def apply(self, ctx: CheckContext, emit: Emit) -> None: ...


# ================================================================ launch
@dataclass(frozen=True)
class LaunchSpec:
    """Fully resolved game launch, shared by the GUI and ``--play``.

    ``env`` is the complete child env (already passed through
    ``hostenv.child_env``); ``env_overlay`` holds only the launcher-set keys
    for display/``--dry-run``. ``log_path`` is passed as ``--log``.
    """

    argv: tuple[str, ...]
    env: Mapping[str, str]
    cwd: Path
    log_path: Path
    wineprefix: Path | None = None
    env_overlay: Mapping[str, str] = field(default=_EMPTY, compare=False, hash=False)
    preset: str = ""
    gamescope: bool = False

    def __post_init__(self) -> None:
        _freeze(self, argv="tuple", env="map", env_overlay="map")


@dataclass(frozen=True)
class RunningGame:
    """A game process tree the launcher started or detected."""

    pid: int
    starttime: int  # /proc/<pid>/stat field 22, guards against PID reuse
    external: bool = False
    started_at: float = 0.0  # epoch seconds
    log_path: Path | None = None
    wineprefix: Path | None = None


# ============================================================== releases
@dataclass(frozen=True)
class ReleaseAsset:
    name: str
    url: str  # browser_download_url
    size: int = 0
    content_type: str = ""
    digest: str = ""  # "sha256:<hex>" when the API provides it


@dataclass(frozen=True)
class ReleaseInfo:
    """One GitHub release (launcher or engine)."""

    tag: str
    name: str = ""
    prerelease: bool = False
    draft: bool = False
    published_at: str = ""  # ISO 8601
    html_url: str = ""
    body: str = ""  # markdown release notes
    assets: tuple[ReleaseAsset, ...] = ()

    def __post_init__(self) -> None:
        _freeze(self, assets="tuple")

    @property
    def version(self) -> str:
        """Tag without a leading ``v``."""
        return self.tag[1:] if self.tag[:1] in ("v", "V") else self.tag

    def asset(self, name: str) -> ReleaseAsset | None:
        for a in self.assets:
            if a.name == name:
                return a
        return None


# ============================================================== hardware
AMD_VENDOR_ID = 0x1002


@dataclass(frozen=True)
class GpuInfo:
    pci_slot: str  # "0000:03:00.0"
    vendor_id: int
    device_id: int
    name: str = ""
    arch: str = "unknown"  # "RDNA2" | "RDNA3" | "RDNA4" | "unknown"
    driver: str = ""  # kernel driver, e.g. "amdgpu"
    discrete: bool = True
    vram_bytes: int | None = None
    bar0_bytes: int | None = None
    rebar: bool | None = None  # None = could not determine
    render_node: str = ""  # "/dev/dri/renderD128"

    @property
    def pci_id(self) -> str:
        return f"{self.vendor_id:04x}:{self.device_id:04x}"

    @property
    def is_amd(self) -> bool:
        return self.vendor_id == AMD_VENDOR_ID


@dataclass(frozen=True)
class HardwareInfo:
    """Host snapshot for the status bar, readiness and recommendations."""

    gpus: tuple[GpuInfo, ...] = ()
    primary_index: int | None = None  # index into gpus of the GPU the game uses
    cpu_model: str = ""
    cpu_threads: int = 0
    governor: str = ""
    epp: str = ""  # energy_performance_preference
    scaling_driver: str = ""
    ram_bytes: int = 0
    kernel: str = ""  # uname release, e.g. "7.3.7-zen1-1-zen"
    mesa_version: str = ""  # "26.0.1"
    vulkan_driver: str = ""  # "radv" / "amdvlk" / ...
    vulkan_api: str = ""
    session_type: str = ""  # XDG_SESSION_TYPE
    desktop: str = ""  # XDG_CURRENT_DESKTOP
    ntsync_present: bool = False
    ntsync_rw: bool = False

    def __post_init__(self) -> None:
        _freeze(self, gpus="tuple")

    @property
    def gpu(self) -> GpuInfo | None:
        if self.primary_index is not None and 0 <= self.primary_index < len(self.gpus):
            return self.gpus[self.primary_index]
        return self.gpus[0] if self.gpus else None

    @property
    def kernel_version(self) -> tuple[int, ...]:
        nums: list[int] = []
        for part in self.kernel.split("-", 1)[0].split("."):
            if not part.isdigit():
                break
            nums.append(int(part))
        return tuple(nums)


# ======================================================= proton / vkd3d
@dataclass(frozen=True)
class ProtonInstall:
    name: str  # directory name as shown ("GE-Proton11-17")
    path: Path  # as found (may be a symlink, e.g. "Proton-GE Latest")
    realpath: Path  # resolved; dedupe key
    kind: ProtonKind = ProtonKind.OTHER
    version: tuple[int, ...] = ()  # parsed, e.g. (11, 17); empty if unknown
    source: str = "steam"  # steam | flatpak | snap | system | launcher | custom
    readable: bool = True  # False for unreadable Flatpak sandbox paths
    notes: tuple[str, ...] = ()  # i18n keys of warnings

    def __post_init__(self) -> None:
        _freeze(self, version="tuple", notes="tuple")

    @property
    def wine(self) -> Path:
        return self.path / "files" / "bin" / "wine"

    @property
    def wineserver(self) -> Path:
        return self.path / "files" / "bin" / "wineserver"


@dataclass(frozen=True)
class Vkd3dInfo:
    source: Vkd3dSource
    dir: Path | None = None  # VKD3D_DLL_DIR layout root (d3d12/, d3d12core/)
    version: str = ""  # "2.14.1" or "2.14.1-12-gabcdef0"; "" if unknown

    @property
    def usable(self) -> bool:
        return self.source in (Vkd3dSource.CUSTOM, Vkd3dSource.LAUNCHER, Vkd3dSource.PROTON_BUILTIN)


# ================================================================ engine
@dataclass(frozen=True)
class EngineInfo:
    mode: EngineMode
    root: Path | None = None  # dir containing scripts/run-linux.sh
    exe: Path | None = None  # resolved vodka.exe
    tag: str = ""
    commit: str = ""
    built_at: str = ""  # ISO 8601
    integrity_ok: bool | None = None  # release: manifest hashes; None = not checked
    fresh: bool | None = None  # source: exe newer than sources
    requires: Mapping[str, str] = field(default=_EMPTY, compare=False, hash=False)

    def __post_init__(self) -> None:
        _freeze(self, requires="map")

    @property
    def run_script(self) -> Path | None:
        return self.root / "scripts" / "run-linux.sh" if self.root else None


__all__ = [
    "AMD_VENDOR_ID",
    "CancelToken",
    "Check",
    "CheckContext",
    "CheckGroup",
    "CheckResult",
    "CheckStatus",
    "CommandResult",
    "CommandRunner",
    "Emit",
    "EngineInfo",
    "EngineMode",
    "Fix",
    "FixPlan",
    "GpuInfo",
    "HardwareInfo",
    "LaunchSpec",
    "ProcessState",
    "ProtonInstall",
    "ProtonKind",
    "ReleaseAsset",
    "ReleaseInfo",
    "RunningGame",
    "TaskCancelled",
    "TaskEvent",
    "TaskKind",
    "UpdateChannel",
    "Vkd3dInfo",
    "Vkd3dSource",
    "null_emit",
    "to_jsonable",
]
