# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Service interfaces, the :class:`Services` container and test fakes.

Phase 0 contract (frozen; change requests go through the lead).

* Interfaces are ``typing.Protocol`` classes; implementations live in the
  owning agent's module and expose ``create_service(services) -> impl``
  (see :data:`SERVICE_FACTORIES`). Owners may add methods to their concrete
  class, but the GUI and CLI only rely on what is declared here.
* Services are constructed in :data:`SERVICE_FACTORIES` order, so a factory
  may use services built before it (``services.config`` is always first).
* Extra, page-specific services (labs, caches, saves, steam, diagnostics,
  logs, recommendations, integrate) are registered by name in
  :attr:`Services.extra` from :data:`EXTRA_FACTORIES` and fetched with
  :meth:`Services.get`.
* ``Fake*`` classes are deterministic in-memory implementations for unit
  and offscreen GUI tests (``Services.fake()``).

All blocking methods are called from worker threads (``ui/workers.py``) or
the CLI, never from the Qt GUI thread. No Qt imports.
"""

from __future__ import annotations

import copy
import importlib
import importlib.util
import os
import subprocess
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from radeonvi_launcher import hostenv
from radeonvi_launcher.core.types import (
    CancelToken,
    Check,
    CheckContext,
    CheckResult,
    CheckStatus,
    CommandResult,
    CommandRunner,
    Emit,
    EngineInfo,
    EngineMode,
    Fix,
    FixPlan,
    HardwareInfo,
    LaunchSpec,
    ProcessState,
    ProtonInstall,
    ReleaseInfo,
    RunningGame,
    TaskEvent,
    UpdateChannel,
    null_emit,
)
from radeonvi_launcher.paths import Paths


class ServiceUnavailable(RuntimeError):
    """A service implementation module is missing or failed to build."""


# ====================================================== command runner
def subprocess_runner(
    argv: Sequence[str],
    *,
    timeout: float = 5.0,
    env: Mapping[str, str] | None = None,
) -> CommandResult:
    """Run a short host command with a sanitized env; never raises for exit codes.

    ``env`` is layered on top of :func:`hostenv.child_env`. A missing binary
    returns code 127; a timeout returns ``timed_out=True`` and code -1.
    """
    args = tuple(str(a) for a in argv)
    try:
        proc = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            env=hostenv.child_env(env),
            check=False,
        )
    except FileNotFoundError as exc:
        return CommandResult(args, 127, "", str(exc))
    except PermissionError as exc:
        return CommandResult(args, 126, "", str(exc))
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else exc.stdout or ""
        err = exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else exc.stderr or ""
        return CommandResult(args, -1, out, err, timed_out=True)
    return CommandResult(args, proc.returncode, proc.stdout, proc.stderr)


# ========================================================== interfaces
@runtime_checkable
class ConfigService(Protocol):
    """launcher.json (owner C, ``core/config.py``) plus the effective engine env.

    Keys are dotted paths into the launcher.json tree, e.g.
    ``"paths.game_dir"``, ``"ui.reduce_motion"``, ``"update.channel"``.
    """

    @property
    def path(self) -> Path: ...

    def get(self, key: str, default: Any = None) -> Any: ...

    def set(self, key: str, value: Any) -> None: ...

    def snapshot(self) -> Mapping[str, Any]:
        """Deep copy of the whole config tree."""
        ...

    def save(self) -> None:
        """Atomic write (tmp + fsync + rename)."""
        ...

    def reload(self) -> None: ...

    def engine_env(self) -> Mapping[str, str]:
        """Effective engine env: parsed linux.env (managed + overrides)."""
        ...


@runtime_checkable
class HardwareService(Protocol):
    """Owner A, ``core/hardware.py``."""

    def probe(self, refresh: bool = False) -> HardwareInfo: ...


@runtime_checkable
class ProtonService(Protocol):
    """Owner A, ``core/proton.py``. Ranked best first."""

    def discover(self, refresh: bool = False) -> tuple[ProtonInstall, ...]: ...

    def selected(self) -> ProtonInstall | None:
        """The configured Proton, or the best discovered one."""
        ...


@runtime_checkable
class ReadinessService(Protocol):
    """Owner A, ``core/readiness.py``."""

    def checks(self) -> tuple[Check, ...]:
        """All registered checks in display order."""
        ...

    def fix(self, fix_id: str) -> Fix: ...

    def run(
        self,
        ids: Iterable[str] | None = None,
        *,
        ctx: CheckContext | None = None,
        emit: Emit = null_emit,
    ) -> Mapping[str, CheckResult]:
        """Run checks (all when ``ids`` is None); exceptions become ERROR results."""
        ...

    def results(self) -> Mapping[str, CheckResult]:
        """Last known results (empty before the first run)."""
        ...

    def plan(self, fix_id: str, *, ctx: CheckContext | None = None) -> FixPlan: ...

    def apply_fix(
        self,
        fix_id: str,
        *,
        ctx: CheckContext | None = None,
        emit: Emit = null_emit,
    ) -> None:
        """Apply one fix; root plans require ``ctx.confirm``. Raises on failure."""
        ...


@runtime_checkable
class EngineService(Protocol):
    """Owner B, ``core/engine.py``."""

    def info(self, refresh: bool = False) -> EngineInfo: ...

    def releases(self, refresh: bool = False) -> tuple[ReleaseInfo, ...]: ...

    def install(
        self, tag: str, *, emit: Emit = null_emit, cancel: CancelToken | None = None
    ) -> EngineInfo: ...

    def build(
        self,
        source_dir: Path | None = None,
        *,
        emit: Emit = null_emit,
        cancel: CancelToken | None = None,
    ) -> EngineInfo: ...

    def rollback(self) -> EngineInfo: ...


@runtime_checkable
class LauncherService(Protocol):
    """Game process lifecycle. Owner E, ``core/launch.py`` + ``core/process.py``."""

    def state(self) -> ProcessState: ...

    def running(self) -> RunningGame | None: ...

    def build_spec(
        self,
        *,
        preset: str | None = None,
        overrides: Mapping[str, str | None] | None = None,
        extra_args: Sequence[str] = (),
    ) -> LaunchSpec: ...

    def start(self, spec: LaunchSpec, *, emit: Emit = null_emit) -> RunningGame: ...

    def stop(self, *, emit: Emit = null_emit) -> None:
        """SIGTERM tree -> ``wineserver -k`` -> SIGKILL after 5 s."""
        ...

    def poll(self) -> ProcessState:
        """Refresh state (child exit, external game detection) and return it."""
        ...

    def exit_code(self) -> int | None:
        """Exit code of the last finished game started by us, else None."""
        ...


@runtime_checkable
class UpdaterService(Protocol):
    """Launcher self-update. Owner B, ``core/updater.py``."""

    def can_self_update(self) -> tuple[bool, str]:
        """(allowed, reason i18n key when not allowed)."""
        ...

    def check(
        self, *, channel: UpdateChannel | None = None, force: bool = False
    ) -> ReleaseInfo | None:
        """Newer release on the channel, or None."""
        ...

    def apply(
        self,
        release: ReleaseInfo,
        *,
        emit: Emit = null_emit,
        cancel: CancelToken | None = None,
    ) -> Path:
        """Download, verify, replace ``$APPIMAGE``; returns the new path."""
        ...

    def restore_previous(self) -> bool: ...


# ======================================================== registration
#: Core services, built in this order: ``module:callable(services) -> impl``.
SERVICE_FACTORIES: Mapping[str, str] = {
    "config": "radeonvi_launcher.core.config:create_service",
    "hardware": "radeonvi_launcher.core.hardware:create_service",
    "proton": "radeonvi_launcher.core.proton:create_service",
    "readiness": "radeonvi_launcher.core.readiness:create_service",
    "engine": "radeonvi_launcher.core.engine:create_service",
    "launcher": "radeonvi_launcher.core.process:create_service",
    "updater": "radeonvi_launcher.core.updater:create_service",
}

#: Optional services stored in ``Services.extra`` (fetched with ``get(name)``).
EXTRA_FACTORIES: Mapping[str, str] = {
    "recommendations": "radeonvi_launcher.core.recommendations:create_service",
    "logs": "radeonvi_launcher.core.logtail:create_service",
    "labs": "radeonvi_launcher.core.labs:create_service",
    "caches": "radeonvi_launcher.core.caches:create_service",
    "saves": "radeonvi_launcher.core.saves:create_service",
    "steam": "radeonvi_launcher.core.steam:create_service",
    "diagnostics": "radeonvi_launcher.core.diagnostics:create_service",
    "integrate": "radeonvi_launcher.core.integrate:create_service",
}


def _load_factory(spec: str) -> Callable[[Services], Any]:
    module_name, _, attr = spec.partition(":")
    module = importlib.import_module(module_name)
    factory = getattr(module, attr, None)
    if not callable(factory):
        raise ServiceUnavailable(f"{spec} is not callable")
    return factory


def _module_exists(spec: str) -> bool:
    module_name = spec.partition(":")[0]
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ImportError, ValueError):
        return False


@dataclass
class Services:
    """Container handed to pages, the CLI and workers.

    Core fields are ``None`` only while :meth:`create` is building them.
    """

    paths: Paths
    config: ConfigService = None  # type: ignore[assignment]
    hardware: HardwareService = None  # type: ignore[assignment]
    proton: ProtonService = None  # type: ignore[assignment]
    readiness: ReadinessService = None  # type: ignore[assignment]
    engine: EngineService = None  # type: ignore[assignment]
    launcher: LauncherService = None  # type: ignore[assignment]
    updater: UpdaterService = None  # type: ignore[assignment]
    run: CommandRunner = subprocess_runner
    extra: dict[str, Any] = field(default_factory=dict)
    #: names of services that were replaced by fakes (``allow_fakes=True``)
    faked: set[str] = field(default_factory=set)

    # -------------------------------------------------------------- access
    def get(self, name: str, default: Any = None) -> Any:
        """Core service by field name, or an ``extra`` service by name."""
        if name in SERVICE_FACTORIES:
            return getattr(self, name)
        return self.extra.get(name, default)

    def check_context(
        self,
        *,
        confirm: Callable[[FixPlan], bool] | None = None,
        cancel: CancelToken | None = None,
        root: Path = Path("/"),
        sysfs: Path = Path("/sys"),
        offline: bool = False,
    ) -> CheckContext:
        """Fresh :class:`CheckContext` from the current config/env/hardware."""
        env: dict[str, str] = dict(os.environ)
        env.update(self.config.engine_env())
        running = self.launcher.state() in (
            ProcessState.STARTING,
            ProcessState.RUNNING,
            ProcessState.STOPPING,
        )
        return CheckContext(
            paths=self.paths,
            config=self.config.snapshot(),
            env=env,
            root=root,
            sysfs=sysfs,
            hardware=self.hardware.probe(),
            run=self.run,
            confirm=confirm,
            cancel=cancel or CancelToken(),
            game_running=running,
            offline=offline,
        )

    # ------------------------------------------------------------ building
    @classmethod
    def create(
        cls,
        paths: Paths | None = None,
        *,
        allow_fakes: bool = False,
        include_extra: bool = True,
    ) -> Services:
        """Build the real services.

        With ``allow_fakes`` a missing implementation module is replaced by its
        fake (recorded in :attr:`faked`); used by the Phase 1 stub shell and
        ``--widget-gallery``. Otherwise a missing module raises
        :class:`ServiceUnavailable`.
        """
        services = cls(paths=paths or Paths.from_env())
        fakes = _fake_parts(services.paths)
        for name, spec in SERVICE_FACTORIES.items():
            if not _module_exists(spec):
                if not allow_fakes:
                    raise ServiceUnavailable(f"service {name!r}: module for {spec} not found")
                setattr(services, name, fakes[name])
                services.faked.add(name)
                continue
            setattr(services, name, _load_factory(spec)(services))
        if include_extra:
            for name, spec in EXTRA_FACTORIES.items():
                if _module_exists(spec):
                    try:
                        factory = _load_factory(spec)
                    except ServiceUnavailable:
                        continue
                    services.extra[name] = factory(services)
        return services

    @classmethod
    def fake(cls, paths: Paths | None = None, **overrides: Any) -> Services:
        """All-fake container for tests; ``overrides`` replace fields by name."""
        paths = paths or Paths.from_env({}, home="/nonexistent-home")
        services = cls(paths=paths, run=fake_runner(), **_fake_parts(paths))
        services.faked.update(SERVICE_FACTORIES)
        for name, value in overrides.items():
            if name in SERVICE_FACTORIES or name in ("run", "paths"):
                setattr(services, name, value)
            else:
                services.extra[name] = value
        return services


def _fake_parts(paths: Paths) -> dict[str, Any]:
    return {
        "config": FakeConfig(paths.launcher_json),
        "hardware": FakeHardware(),
        "proton": FakeProton(),
        "readiness": FakeReadiness(),
        "engine": FakeEngine(),
        "launcher": FakeLauncher(paths),
        "updater": FakeUpdater(),
    }


# =============================================================== fakes
def fake_runner(
    responses: Mapping[str, CommandResult] | None = None,
) -> CommandRunner:
    """Runner returning canned results keyed by ``argv[0]`` basename (default: 127)."""
    table = dict(responses or {})
    calls: list[tuple[str, ...]] = []

    def run(
        argv: Sequence[str],
        *,
        timeout: float = 5.0,
        env: Mapping[str, str] | None = None,
    ) -> CommandResult:
        args = tuple(str(a) for a in argv)
        calls.append(args)
        key = os.path.basename(args[0]) if args else ""
        result = table.get(key)
        if result is None:
            return CommandResult(args, 127, "", f"{key}: not found (fake)")
        return replace(result, argv=args)

    run.calls = calls  # type: ignore[attr-defined]
    return run


class FakeConfig:
    """Dict-backed :class:`ConfigService`; ``save()`` only counts calls."""

    def __init__(
        self,
        path: Path | None = None,
        data: Mapping[str, Any] | None = None,
        engine_env: Mapping[str, str] | None = None,
    ) -> None:
        self._path = path or Path("/nonexistent-home/.config/radeonvi-launcher/launcher.json")
        self.data: dict[str, Any] = copy.deepcopy(dict(data or {"schema_version": 1}))
        self.env: dict[str, str] = dict(engine_env or {})
        self.saves = 0

    @property
    def path(self) -> Path:
        return self._path

    def get(self, key: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in key.split("."):
            if not isinstance(node, Mapping) or part not in node:
                return default
            node = node[part]
        return copy.deepcopy(node)

    def set(self, key: str, value: Any) -> None:
        parts = key.split(".")
        node = self.data
        for part in parts[:-1]:
            child = node.get(part)
            if not isinstance(child, dict):
                child = {}
                node[part] = child
            node = child
        node[parts[-1]] = copy.deepcopy(value)

    def snapshot(self) -> Mapping[str, Any]:
        return copy.deepcopy(self.data)

    def save(self) -> None:
        self.saves += 1

    def reload(self) -> None:
        pass

    def engine_env(self) -> Mapping[str, str]:
        return dict(self.env)


class FakeHardware:
    def __init__(self, info: HardwareInfo | None = None) -> None:
        self.info = info or HardwareInfo()
        self.probes = 0

    def probe(self, refresh: bool = False) -> HardwareInfo:
        self.probes += 1
        return self.info


class FakeProton:
    def __init__(self, installs: Sequence[ProtonInstall] = (), selected_index: int | None = 0) -> None:
        self.installs = tuple(installs)
        self.selected_index = selected_index

    def discover(self, refresh: bool = False) -> tuple[ProtonInstall, ...]:
        return self.installs

    def selected(self) -> ProtonInstall | None:
        if self.selected_index is None or not self.installs:
            return None
        return self.installs[self.selected_index]


class FakeReadiness:
    """Returns canned results; ``apply_fix`` marks the fixed checks READY."""

    def __init__(
        self,
        checks: Sequence[Check] = (),
        results: Mapping[str, CheckResult] | None = None,
        fixes: Mapping[str, Fix] | None = None,
    ) -> None:
        self._checks = tuple(checks)
        self._canned = dict(results or {})
        self._results: dict[str, CheckResult] = {}
        self._fixes = dict(fixes or {})
        self.applied: list[str] = []

    def checks(self) -> tuple[Check, ...]:
        return self._checks

    def fix(self, fix_id: str) -> Fix:
        try:
            return self._fixes[fix_id]
        except KeyError:
            raise KeyError(f"unknown fix id: {fix_id}") from None

    def run(
        self,
        ids: Iterable[str] | None = None,
        *,
        ctx: CheckContext | None = None,
        emit: Emit = null_emit,
    ) -> Mapping[str, CheckResult]:
        wanted = list(ids) if ids is not None else list(self._canned)
        for cid in wanted:
            if cid in self._canned:
                self._results[cid] = self._canned[cid]
        return dict(self._results)

    def results(self) -> Mapping[str, CheckResult]:
        return dict(self._results)

    def plan(self, fix_id: str, *, ctx: CheckContext | None = None) -> FixPlan:
        if fix_id in self._fixes and ctx is not None:
            return self._fixes[fix_id].plan(ctx)
        return FixPlan(needs_root=False, summary=fix_id)

    def apply_fix(
        self,
        fix_id: str,
        *,
        ctx: CheckContext | None = None,
        emit: Emit = null_emit,
    ) -> None:
        plan = self.plan(fix_id, ctx=ctx)
        if plan.needs_root and (ctx is None or ctx.confirm is None or not ctx.confirm(plan)):
            raise PermissionError(f"root fix {fix_id} not confirmed")
        self.applied.append(fix_id)
        for cid, res in list(self._canned.items()):
            if fix_id in res.fix_ids:
                self._canned[cid] = CheckResult(CheckStatus.READY, value=res.value)
                if cid in self._results:
                    self._results[cid] = self._canned[cid]
        emit(TaskEvent.of_done(task=fix_id))


class FakeEngine:
    def __init__(
        self,
        info: EngineInfo | None = None,
        releases: Sequence[ReleaseInfo] = (),
    ) -> None:
        self._info = info or EngineInfo(mode=EngineMode.NONE)
        self._releases = tuple(releases)
        self.history: list[EngineInfo] = []

    def info(self, refresh: bool = False) -> EngineInfo:
        return self._info

    def releases(self, refresh: bool = False) -> tuple[ReleaseInfo, ...]:
        return self._releases

    def install(
        self, tag: str, *, emit: Emit = null_emit, cancel: CancelToken | None = None
    ) -> EngineInfo:
        self.history.append(self._info)
        self._info = EngineInfo(mode=EngineMode.RELEASE, tag=tag, integrity_ok=True)
        emit(TaskEvent.of_done(task="engine.install"))
        return self._info

    def build(
        self,
        source_dir: Path | None = None,
        *,
        emit: Emit = null_emit,
        cancel: CancelToken | None = None,
    ) -> EngineInfo:
        self.history.append(self._info)
        self._info = EngineInfo(mode=EngineMode.SOURCE, root=source_dir, fresh=True)
        emit(TaskEvent.of_done(task="engine.build"))
        return self._info

    def rollback(self) -> EngineInfo:
        if self.history:
            self._info = self.history.pop()
        return self._info


class FakeLauncher:
    """In-memory PLAY state machine.

    ``start`` -> STARTING; tests drive it with :meth:`simulate_running`,
    :meth:`simulate_exit` and :meth:`simulate_external`. ``stop`` ->
    STOPPING until ``simulate_exit``.
    """

    def __init__(self, paths: Paths | None = None) -> None:
        self._paths = paths or Paths.from_env({}, home="/nonexistent-home")
        self._state = ProcessState.IDLE
        self._running: RunningGame | None = None
        self._exit: int | None = None
        self.started: list[LaunchSpec] = []
        self.stop_calls = 0

    def state(self) -> ProcessState:
        return self._state

    def running(self) -> RunningGame | None:
        return self._running

    def build_spec(
        self,
        *,
        preset: str | None = None,
        overrides: Mapping[str, str | None] | None = None,
        extra_args: Sequence[str] = (),
    ) -> LaunchSpec:
        log = self._paths.logs_dir / "play-fake.log"
        argv = ["bash", "scripts/run-linux.sh", "--log", str(log), *extra_args]
        overlay = {k: v for k, v in (overrides or {}).items() if v is not None}
        return LaunchSpec(
            argv=tuple(argv),
            env=overlay,
            cwd=self._paths.home,
            log_path=log,
            env_overlay=overlay,
            preset=preset or "",
        )

    def start(self, spec: LaunchSpec, *, emit: Emit = null_emit) -> RunningGame:
        if self._state is not ProcessState.IDLE:
            raise RuntimeError(f"cannot start while {self._state.value}")
        self.started.append(spec)
        self._exit = None
        self._state = ProcessState.STARTING
        self._running = RunningGame(pid=4242, starttime=1, started_at=time.time(), log_path=spec.log_path)
        emit(TaskEvent.of_stage("play.state.starting"))
        return self._running

    def stop(self, *, emit: Emit = null_emit) -> None:
        self.stop_calls += 1
        if self._state in (ProcessState.STARTING, ProcessState.RUNNING):
            self._state = ProcessState.STOPPING
            emit(TaskEvent.of_stage("play.state.stopping"))

    def poll(self) -> ProcessState:
        return self._state

    def exit_code(self) -> int | None:
        return self._exit

    # ----------------------------------------------------- test drivers
    def simulate_running(self) -> None:
        self._state = ProcessState.RUNNING

    def simulate_exit(self, code: int = 0) -> None:
        self._state = ProcessState.IDLE
        self._exit = code
        self._running = None

    def simulate_external(self, pid: int = 5151) -> None:
        self._running = RunningGame(pid=pid, starttime=1, external=True, started_at=time.time())
        self._state = ProcessState.RUNNING


class FakeUpdater:
    def __init__(
        self,
        latest: ReleaseInfo | None = None,
        can_update: tuple[bool, str] = (False, "updater.reason.not_appimage"),
    ) -> None:
        self.latest = latest
        self._can = can_update
        self.applied: list[str] = []
        self.restored = 0

    def can_self_update(self) -> tuple[bool, str]:
        return self._can

    def check(
        self, *, channel: UpdateChannel | None = None, force: bool = False
    ) -> ReleaseInfo | None:
        if self.latest is None:
            return None
        if self.latest.prerelease and channel is not UpdateChannel.BETA:
            return None
        return self.latest

    def apply(
        self,
        release: ReleaseInfo,
        *,
        emit: Emit = null_emit,
        cancel: CancelToken | None = None,
    ) -> Path:
        ok, reason = self._can
        if not ok:
            raise RuntimeError(reason)
        for stage in ("checking", "downloading", "verifying", "applying"):
            emit(TaskEvent.of_stage(f"updater.stage.{stage}"))
        self.applied.append(release.tag)
        emit(TaskEvent.of_done(task="updater"))
        return Path("/nonexistent/RadeonVI-Launcher-x86_64.AppImage")

    def restore_previous(self) -> bool:
        self.restored += 1
        return True


__all__ = [
    "EXTRA_FACTORIES",
    "SERVICE_FACTORIES",
    "ConfigService",
    "EngineService",
    "FakeConfig",
    "FakeEngine",
    "FakeHardware",
    "FakeLauncher",
    "FakeProton",
    "FakeReadiness",
    "FakeUpdater",
    "HardwareService",
    "LauncherService",
    "ProtonService",
    "ReadinessService",
    "ServiceUnavailable",
    "Services",
    "UpdaterService",
    "fake_runner",
    "subprocess_runner",
]
