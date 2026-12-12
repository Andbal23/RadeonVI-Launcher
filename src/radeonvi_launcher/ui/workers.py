# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Run blocking core calls on a ``QThreadPool`` and bridge their
:class:`TaskEvent` stream to Qt signals on the GUI thread.

A task function receives ``(emit, cancel, *args, **kwargs)``::

    def job(emit, cancel, tag):
        return services.engine.install(tag, emit=emit, cancel=cancel)

    handle = runner.submit(job, "v0.2.0", name="engine.install",
                           on_event=dock.on_event, on_done=..., on_error=...)
    handle.cancel()

Callbacks always run on the GUI thread (queued signal delivery). The
runner exposes ``busyChanged(bool)`` and ``activeChanged(int)`` so the
shell can show the dock progress line.
"""

from __future__ import annotations

import traceback
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal

from radeonvi_launcher.core.types import CancelToken, TaskCancelled, TaskEvent, TaskKind


class _Bridge(QObject):
    event = Signal(object)
    done = Signal(object)
    error = Signal(object)


class TaskHandle(QObject):
    """Returned by :meth:`TaskRunner.submit`."""

    def __init__(self, name: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.name = name
        self.cancel_token = CancelToken()
        self.finished = False
        self.result: Any = None
        self.error: BaseException | None = None
        self.last_fraction: float | None = None
        self.last_stage = ""

    def cancel(self) -> None:
        self.cancel_token.cancel()

    @property
    def cancelled(self) -> bool:
        return self.cancel_token.cancelled


class _Job(QRunnable):
    def __init__(self, fn: Callable[..., Any], bridge: _Bridge, token: CancelToken,
                 args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._fn, self._bridge, self._token = fn, bridge, token
        self._args, self._kwargs = args, kwargs

    def run(self) -> None:
        bridge = self._bridge

        def emit(ev: TaskEvent) -> None:
            bridge.event.emit(ev)

        try:
            result = self._fn(emit, self._token, *self._args, **self._kwargs)
        except TaskCancelled as exc:
            bridge.error.emit(exc)
        except BaseException as exc:  # noqa: BLE001 - reported to the GUI
            exc.__rvl_traceback__ = traceback.format_exc()  # type: ignore[attr-defined]
            bridge.error.emit(exc)
        else:
            bridge.done.emit(result)


class TaskRunner(QObject):
    busyChanged = Signal(bool)
    activeChanged = Signal(int)
    taskEvent = Signal(str, object)  # (task name, TaskEvent) for global listeners

    def __init__(self, parent: QObject | None = None, *, pool: QThreadPool | None = None) -> None:
        super().__init__(parent)
        self._pool = pool or QThreadPool.globalInstance()
        self._active: list[TaskHandle] = []
        self._bridges: dict[int, _Bridge] = {}

    def active(self) -> list[TaskHandle]:
        return list(self._active)

    def is_busy(self) -> bool:
        return bool(self._active)

    def submit(
        self,
        fn: Callable[..., Any],
        *args: Any,
        name: str = "task",
        on_event: Callable[[TaskEvent], None] | None = None,
        on_done: Callable[[Any], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
        **kwargs: Any,
    ) -> TaskHandle:
        handle = TaskHandle(name, self)
        bridge = _Bridge()  # lives in the GUI thread -> queued delivery
        self._bridges[id(handle)] = bridge

        def _event(ev: TaskEvent) -> None:
            if ev.kind is TaskKind.PROGRESS:
                handle.last_fraction = ev.fraction
            elif ev.kind is TaskKind.STAGE:
                handle.last_stage = ev.stage
            self.taskEvent.emit(name, ev)
            if on_event is not None:
                on_event(ev)

        def _finish() -> None:
            handle.finished = True
            if handle in self._active:
                self._active.remove(handle)
            self._bridges.pop(id(handle), None)
            self.activeChanged.emit(len(self._active))
            if not self._active:
                self.busyChanged.emit(False)

        def _done(result: Any) -> None:
            handle.result = result
            _finish()
            if on_done is not None:
                on_done(result)

        def _error(exc: BaseException) -> None:
            handle.error = exc
            _finish()
            if on_error is not None:
                on_error(exc)

        queued = Qt.ConnectionType.QueuedConnection  # always deliver on the GUI thread
        bridge.event.connect(_event, queued)
        bridge.done.connect(_done, queued)
        bridge.error.connect(_error, queued)
        was_idle = not self._active
        self._active.append(handle)
        self.activeChanged.emit(len(self._active))
        if was_idle:
            self.busyChanged.emit(True)
        self._pool.start(_Job(fn, bridge, handle.cancel_token, args, kwargs))
        return handle

    def cancel_all(self) -> None:
        for h in self._active:
            h.cancel()

    def wait(self, msecs: int = 5000) -> bool:
        """Block until the pool is idle, then deliver queued signals (tests)."""
        from PySide6.QtCore import QCoreApplication  # noqa: PLC0415

        ok = self._pool.waitForDone(msecs)
        for _ in range(5):
            QCoreApplication.processEvents()
        return ok


__all__ = ["TaskHandle", "TaskRunner"]
