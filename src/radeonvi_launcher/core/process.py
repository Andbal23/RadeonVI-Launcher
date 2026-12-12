# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
#
# process_stat / process_tree / signal_process_tree are adapted from the
# freaky-larp launcher (https://gitlab.com/freaky-larp-group/freaky-larp
# @ 1d40a7e, linux/launcher/larp_launcher.py), GPL-3.0. See THIRD_PARTY_NOTICES.md.
"""Game process lifecycle: spawn, PID-reuse-safe tree stop, external detection.

Implements :class:`~radeonvi_launcher.core.services.LauncherService`
(``Services.launcher``; registered as ``core.process:create_service``).

* **Start** (spec 9): ``Popen(spec.argv, start_new_session=True,
  env=spec.env)``. The wrapper's own output (run-linux.sh header, gamescope)
  is streamed to ``emit`` and the launcher log; the game log is the file
  passed with ``--log``. ``logs/latest-play.log`` points at it and only the
  newest 20 play logs are kept.
* **Stop**: SIGTERM to the whole tree (enumerated from ``/proc``, guarded by
  each process' start time), ``wineserver -k`` with the same ``WINEPREFIX``,
  then SIGKILL whatever is left after 5 s.
* **External detection**: a ``vodka.exe`` / ``game_scarlett_master.exe``
  process of this user whose ``WINEPREFIX`` matches ours. The GUI calls
  :meth:`ProcessService.poll` every 2 s while visible, 10 s while hidden.
* ``last_session.json`` records start/end, duration, exit status and the
  average in-world FPS read from the play log.

No Qt imports.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from radeonvi_launcher import hostenv
from radeonvi_launcher.core import logtail
from radeonvi_launcher.core.types import (
    Emit,
    LaunchSpec,
    ProcessState,
    RunningGame,
    TaskEvent,
    null_emit,
)
from radeonvi_launcher.paths import Paths

if TYPE_CHECKING:
    from radeonvi_launcher.core.services import Services

log = logging.getLogger("radeonvi_launcher.process")

PROC = Path("/proc")
#: Windows executables that mean "the game is running".
GAME_PROCESS_NAMES: frozenset[str] = frozenset({"vodka.exe", "game_scarlett_master.exe"})
STOP_GRACE_SECS = 5.0
WINESERVER_TIMEOUT = 5.0
#: STARTING -> RUNNING at the latest after this long (if the log stays empty).
STARTING_MAX_SECS = 20.0


# ======================================================================= /proc
def _stat_fields(pid: int, proc_root: Path = PROC) -> list[str] | None:
    try:
        stat = (proc_root / str(pid) / "stat").read_text()
    except (OSError, ValueError):
        return None
    close = stat.rfind(")")
    if close < 0:
        return None
    fields = stat[close + 2 :].split()
    if not fields or fields[0] in ("Z", "X"):
        return None
    return fields


def process_stat(pid: int, proc_root: Path = PROC) -> tuple[int, int] | None:
    """(parent PID, start time) of a live process; None when gone or a zombie."""
    fields = _stat_fields(pid, proc_root)
    if fields is None:
        return None
    try:
        return int(fields[1]), int(fields[19])
    except (IndexError, ValueError):
        return None


def _scan(proc_root: Path = PROC) -> dict[int, tuple[int, int, int]]:
    """pid -> (ppid, starttime, session id) for every live process."""
    out: dict[int, tuple[int, int, int]] = {}
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return out
    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        fields = _stat_fields(pid, proc_root)
        if fields is None:
            continue
        try:
            out[pid] = (int(fields[1]), int(fields[19]), int(fields[3]))
        except (IndexError, ValueError):
            continue
    return out


def process_tree(root: int, proc_root: Path = PROC, *, include_session: bool = True) -> list[tuple[int, int]]:
    """``[(pid, starttime), ...]`` of ``root`` and all descendants (root first).

    With ``include_session`` processes of the root's session (``setsid``
    from ``start_new_session``) are included even if they were re-parented,
    as daemonized helpers are.
    """
    table = _scan(proc_root)
    if root not in table:
        return []
    children: dict[int, list[int]] = {}
    for pid, (ppid, _start, _sid) in table.items():
        children.setdefault(ppid, []).append(pid)
    tree: list[tuple[int, int]] = []
    seen: set[int] = set()
    pending = [root]
    while pending:
        pid = pending.pop()
        if pid in seen or pid not in table:
            continue
        seen.add(pid)
        tree.append((pid, table[pid][1]))
        pending.extend(children.get(pid, []))
    if include_session:
        for pid, (_ppid, start, sid) in sorted(table.items()):
            if sid == root and pid not in seen:
                seen.add(pid)
                tree.append((pid, start))
    return tree


def signal_process_tree(tree: Sequence[tuple[int, int]], sig: int, proc_root: Path = PROC) -> int:
    """Signal every live member whose start time still matches; returns count."""
    sent = 0
    for pid, start in reversed(list(tree)):
        stat = process_stat(pid, proc_root)
        if stat is None or stat[1] != start:
            continue
        try:
            os.kill(pid, sig)
            sent += 1
        except (ProcessLookupError, PermissionError):
            pass
    return sent


def alive_members(tree: Iterable[tuple[int, int]], proc_root: Path = PROC) -> list[tuple[int, int]]:
    out = []
    for pid, start in tree:
        stat = process_stat(pid, proc_root)
        if stat is not None and stat[1] == start:
            out.append((pid, start))
    return out


def read_environ(pid: int, proc_root: Path = PROC) -> dict[str, str]:
    try:
        raw = (proc_root / str(pid) / "environ").read_bytes()
    except OSError:
        return {}
    env: dict[str, str] = {}
    for item in raw.split(b"\0"):
        key, sep, value = item.partition(b"=")
        if sep and key:
            env[key.decode(errors="replace")] = value.decode(errors="replace")
    return env


def read_cmdline(pid: int, proc_root: Path = PROC) -> list[str]:
    try:
        raw = (proc_root / str(pid) / "cmdline").read_bytes()
    except OSError:
        return []
    return [a.decode(errors="replace") for a in raw.split(b"\0") if a]


def _exe_name(arg: str) -> str:
    return arg.replace("\\", "/").rsplit("/", 1)[-1].lower()


def is_game_cmdline(args: Sequence[str]) -> bool:
    """True when argv[0] or argv[1] is a game executable (Wine rewrites argv[0])."""
    return any(_exe_name(a) in GAME_PROCESS_NAMES for a in list(args)[:2])


@dataclass(frozen=True)
class GameProcess:
    pid: int
    starttime: int
    name: str
    wineprefix: str = ""
    wineserver: str = ""


def _same_path(a: str | os.PathLike[str], b: str | os.PathLike[str]) -> bool:
    return os.path.realpath(os.fspath(a)).rstrip("/") == os.path.realpath(os.fspath(b)).rstrip("/")


def find_game_processes(
    *,
    wineprefix: os.PathLike[str] | str | None = None,
    proc_root: Path = PROC,
    uid: int | None = None,
    exclude: Iterable[int] = (),
) -> list[GameProcess]:
    """This user's game processes, optionally only those in ``wineprefix``."""
    uid = os.getuid() if uid is None else uid
    skip = set(exclude)
    found: list[GameProcess] = []
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return found
    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid in skip:
            continue
        try:
            if entry.stat().st_uid != uid:
                continue
        except OSError:
            continue
        args = read_cmdline(pid, proc_root)
        if not args or not is_game_cmdline(args):
            continue
        env = read_environ(pid, proc_root)
        prefix = env.get("WINEPREFIX", "")
        if wineprefix is not None and not (prefix and _same_path(prefix, wineprefix)):
            continue
        stat = process_stat(pid, proc_root)
        if stat is None:
            continue
        name = next((_exe_name(a) for a in args[:2] if _exe_name(a) in GAME_PROCESS_NAMES), "")
        found.append(GameProcess(pid, stat[1], name, prefix, env.get("WINESERVER", "")))
    found.sort(key=lambda g: g.pid)
    return found


# =================================================================== helpers
def spawn_detached(argv: Sequence[str], *, env: Mapping[str, str | None] | None = None, cwd: str | None = None) -> bool:
    """Fire-and-forget child (xdg-open, file manager) with a sanitized env."""
    try:
        subprocess.Popen(
            [str(a) for a in argv],
            env=hostenv.child_env(env),
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return False
    return True


def xdg_open(target: os.PathLike[str] | str) -> bool:
    """Open a folder, file or URL with the desktop default handler."""
    return spawn_detached(["xdg-open", os.fspath(target)])


def write_json_atomic(path: Path, data: Any, paths: Paths | None = None) -> None:
    if paths is not None:
        paths.assert_writable(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def read_last_session(paths: Paths) -> dict[str, Any] | None:
    try:
        data = json.loads(paths.last_session_json.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# =================================================================== service
class ProcessService:
    """Real :class:`LauncherService`. Thread-safe; ``stop`` blocks up to ~5 s."""

    def __init__(
        self,
        services: Services | None,
        *,
        paths: Paths | None = None,
        proc_root: Path = PROC,
        clock: Callable[[], float] = time.time,
        capture_output: bool = True,
        stop_grace: float = STOP_GRACE_SECS,
    ) -> None:
        self._services = services
        self.paths = paths or (services.paths if services is not None else Paths.from_env())
        self.proc_root = proc_root
        self.clock = clock
        #: True: pipe the wrapper's stdout/stderr into ``emit`` + the launcher
        #: log (GUI). False: inherit the terminal (``--play`` from a shell/Steam).
        self.capture_output = capture_output
        self.stop_grace = stop_grace
        self._lock = threading.RLock()
        self._state = ProcessState.IDLE
        self._proc: subprocess.Popen[bytes] | None = None
        self._running: RunningGame | None = None
        self._spec: LaunchSpec | None = None
        self._emit: Emit = null_emit
        self._exit: int | None = None
        self._stopped_by_user = False
        self._reader: threading.Thread | None = None
        self._expected_prefix: Path | None = None

    # ---------------------------------------------------------- protocol
    def state(self) -> ProcessState:
        return self._state

    def running(self) -> RunningGame | None:
        return self._running

    def exit_code(self) -> int | None:
        return self._exit

    def build_spec(
        self,
        *,
        preset: str | None = None,
        overrides: Mapping[str, str | None] | None = None,
        extra_args: Sequence[str] = (),
    ) -> LaunchSpec:
        from radeonvi_launcher.core.launch import LaunchOptions, build_spec

        if self._services is None:
            raise RuntimeError("ProcessService.build_spec needs a Services container")
        return build_spec(
            self._services,
            LaunchOptions(preset=preset, overrides=dict(overrides or {}), extra_args=tuple(extra_args)),
        )

    def start(self, spec: LaunchSpec, *, emit: Emit = null_emit) -> RunningGame:
        with self._lock:
            self._refresh_locked()
            if self._state is not ProcessState.IDLE:
                raise RuntimeError(f"cannot start while {self._state.value}")
            self.paths.assert_writable(spec.log_path)
            spec.log_path.parent.mkdir(parents=True, exist_ok=True)
            self._emit = emit
            self._exit = None
            self._stopped_by_user = False
            self._spec = spec
            self._expected_prefix = spec.wineprefix
            emit(TaskEvent.of_stage("play.state.starting", task="play"))
            log.info("starting game: %s", " ".join(spec.argv))
            pipe = subprocess.PIPE if self.capture_output else None
            try:
                proc = subprocess.Popen(
                    list(spec.argv),
                    cwd=str(spec.cwd),
                    env=dict(spec.env),
                    stdin=subprocess.DEVNULL,
                    stdout=pipe,
                    stderr=subprocess.STDOUT if self.capture_output else None,
                    start_new_session=True,
                )
            except OSError as exc:
                emit(TaskEvent.of_error(str(exc), task="play"))
                raise
            self._proc = proc
            started = self.clock()
            stat = process_stat(proc.pid, self.proc_root)
            self._running = RunningGame(
                pid=proc.pid,
                starttime=stat[1] if stat else 0,
                external=False,
                started_at=started,
                log_path=spec.log_path,
                wineprefix=spec.wineprefix,
            )
            self._state = ProcessState.STARTING
            logtail.point_latest(self.paths, spec.log_path)
            logtail.prune_logs(self.paths, logtail.LogSource.GAME, protect=[spec.log_path])
            self._write_session(
                {
                    "started_at": started,
                    "ended_at": None,
                    "duration_secs": None,
                    "exit_code": None,
                    "stopped_by_user": False,
                    "crashed": False,
                    "running": True,
                    "external": False,
                    "preset": spec.preset,
                    "gamescope": spec.gamescope,
                    "log_path": str(spec.log_path),
                    "avg_fps": None,
                }
            )
            if self.capture_output and proc.stdout is not None:
                self._reader = threading.Thread(
                    target=self._pump, args=(proc, emit), name="rvl-game-output", daemon=True
                )
                self._reader.start()
            return self._running

    def poll(self) -> ProcessState:
        with self._lock:
            self._refresh_locked()
            return self._state

    def wait(self, timeout: float | None = None) -> int | None:
        """Block until our game exits (CLI ``--play``); returns its exit code."""
        proc = self._proc
        if proc is None:
            return self._exit
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None
        if self._reader is not None:
            self._reader.join(timeout=2.0)
        self.poll()
        return self._exit

    def stop(self, *, emit: Emit = null_emit) -> None:
        with self._lock:
            self._refresh_locked()
            game = self._running
            if game is None or self._state is ProcessState.IDLE:
                return
            self._state = ProcessState.STOPPING
            self._stopped_by_user = True
            proc = self._proc
        emit(TaskEvent.of_stage("play.state.stopping", task="play"))
        log.info("stopping game tree at pid %s", game.pid)

        tree = process_tree(game.pid, self.proc_root)
        # Guard against PID reuse: only trust the tree if the root still matches.
        if tree and game.starttime and tree[0][1] != game.starttime:
            tree = []
        env_info = read_environ(game.pid, self.proc_root)
        signal_process_tree(tree, signal.SIGTERM, self.proc_root)

        self._wineserver_kill(game, env_info, emit)

        deadline = time.monotonic() + self.stop_grace
        while time.monotonic() < deadline:
            if not alive_members(tree, self.proc_root) and (proc is None or proc.poll() is not None):
                break
            time.sleep(0.1)
        left = alive_members(tree, self.proc_root)
        if left:
            log.warning("SIGKILL to %d remaining process(es)", len(left))
            signal_process_tree(left, signal.SIGKILL, self.proc_root)
        if proc is not None:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
        with self._lock:
            if game.external:
                self._finish_external()
            self._refresh_locked()
            if self._state is ProcessState.STOPPING and (proc is None or proc.poll() is not None):
                self._finish_locked(proc.returncode if proc is not None else None)

    # ---------------------------------------------------------- internals
    def _expected_wineprefix(self) -> Path | None:
        if self._expected_prefix is not None:
            return self._expected_prefix
        if self._services is not None:
            try:
                from radeonvi_launcher.core.launch import resolve_wineprefix

                return resolve_wineprefix(self._services)
            except Exception:  # noqa: BLE001
                return self.paths.engine_prefix
        return self.paths.engine_prefix

    def _wineserver_kill(self, game: RunningGame, env_info: Mapping[str, str], emit: Emit) -> None:
        prefix = game.wineprefix or self._expected_wineprefix()
        if prefix is None:
            return
        wineserver = env_info.get("WINESERVER", "")
        if not wineserver and self._services is not None:
            try:
                sel = self._services.proton.selected()
                if sel is not None:
                    wineserver = str(sel.wineserver)
            except Exception:  # noqa: BLE001
                wineserver = ""
        if not wineserver or not os.access(wineserver, os.X_OK):
            return
        try:
            subprocess.run(
                [wineserver, "-k"],
                env=hostenv.child_env({"WINEPREFIX": str(prefix)}),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=WINESERVER_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            log.warning("wineserver -k failed: %s", exc)

    def _pump(self, proc: subprocess.Popen[bytes], emit: Emit) -> None:
        flt = logtail.LogFilter()
        stream = proc.stdout
        assert stream is not None
        try:
            while True:
                chunk = stream.read1(65536) if hasattr(stream, "read1") else stream.read(65536)
                if not chunk:
                    break
                for line in flt.feed(chunk):
                    self._emit_line(emit, line)
            for line in flt.flush():
                self._emit_line(emit, line)
        except (OSError, ValueError):
            pass
        finally:
            try:
                stream.close()
            except OSError:
                pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            return
        self.poll()

    @staticmethod
    def _emit_line(emit: Emit, line: str) -> None:
        log.info("[game] %s", line)
        try:
            emit(TaskEvent.of_line(line, stream="launcher", task="play"))
        except Exception:  # noqa: BLE001 - a UI sink must not kill the pump
            pass

    def _refresh_locked(self) -> None:
        proc = self._proc
        if proc is not None:
            code = proc.poll()
            if code is not None:
                self._finish_locked(code)
                return
            if self._state is ProcessState.STARTING and self._looks_started():
                self._state = ProcessState.RUNNING
                self._emit(TaskEvent.of_stage("play.state.running", task="play"))
            return
        # Not our child: watch for an externally started game.
        if self._running is not None and self._running.external:
            stat = process_stat(self._running.pid, self.proc_root)
            if stat is None or stat[1] != self._running.starttime:
                self._finish_external()
            return
        if self._state is ProcessState.IDLE:
            found = find_game_processes(wineprefix=self._expected_wineprefix(), proc_root=self.proc_root)
            if found:
                g = found[0]
                self._running = RunningGame(
                    pid=g.pid,
                    starttime=g.starttime,
                    external=True,
                    started_at=self.clock(),
                    wineprefix=Path(g.wineprefix) if g.wineprefix else None,
                )
                self._state = ProcessState.RUNNING

    def _looks_started(self) -> bool:
        game = self._running
        if game is None:
            return False
        if self.clock() - game.started_at >= STARTING_MAX_SECS:
            return True
        try:
            if game.log_path is not None and game.log_path.stat().st_size > 0:
                return True
        except OSError:
            pass
        return False

    def _finish_external(self) -> None:
        self._running = None
        self._state = ProcessState.IDLE

    def _finish_locked(self, code: int | None) -> None:
        game = self._running
        spec = self._spec
        self._proc = None
        self._running = None
        self._state = ProcessState.IDLE
        self._exit = code
        ended = self.clock()
        stopped = self._stopped_by_user
        crashed = bool(code) and not stopped
        perf = None
        if spec is not None:
            perf = logtail.perf_summary(logtail.tail_lines(spec.log_path, 4000))
        session = {
            "started_at": game.started_at if game else None,
            "ended_at": ended,
            "duration_secs": round(ended - game.started_at, 1) if game else None,
            "exit_code": code,
            "stopped_by_user": stopped,
            "crashed": crashed,
            "running": False,
            "external": False,
            "preset": spec.preset if spec else "",
            "gamescope": spec.gamescope if spec else False,
            "log_path": str(spec.log_path) if spec else "",
            "avg_fps": perf["avg_fps"] if perf else None,
        }
        self._write_session(session)
        log.info("game exited with code %s (stopped_by_user=%s)", code, stopped)
        try:
            self._emit(TaskEvent.of_done(task="play", data=session))
        except Exception:  # noqa: BLE001
            pass

    def _write_session(self, data: Mapping[str, Any]) -> None:
        try:
            write_json_atomic(self.paths.last_session_json, dict(data), self.paths)
        except OSError as exc:
            log.warning("could not write last_session.json: %s", exc)

    def last_session(self) -> dict[str, Any] | None:
        return read_last_session(self.paths)


def create_service(services: Services) -> ProcessService:
    return ProcessService(services)


__all__ = [
    "GAME_PROCESS_NAMES",
    "PROC",
    "STOP_GRACE_SECS",
    "GameProcess",
    "ProcessService",
    "alive_members",
    "create_service",
    "find_game_processes",
    "is_game_cmdline",
    "process_stat",
    "process_tree",
    "read_cmdline",
    "read_environ",
    "read_last_session",
    "signal_process_tree",
    "spawn_detached",
    "write_json_atomic",
    "xdg_open",
]
