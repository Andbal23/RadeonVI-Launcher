# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Launcher self-update dialog (spec 4.5). UI only; the work is done by
``services.updater`` (owner B) on a worker thread.

340 px card: spinning emblem ring, ``vA -> vB`` pill, stage text
(Checking GitHub Releases -> Downloading -> Verifying SHA-256 -> Applying
-> Restart), 6 px progress bar with percent.
"""

from __future__ import annotations

import os
import sys
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QVBoxLayout, QWidget

from radeonvi_launcher import __version__, hostenv
from radeonvi_launcher.core.services import Services
from radeonvi_launcher.core.types import ReleaseInfo, TaskEvent, TaskKind
from radeonvi_launcher.i18n import tr
from radeonvi_launcher.ui import theme
from radeonvi_launcher.ui.widgets.base import button, label
from radeonvi_launcher.ui.widgets.dialog import SHADOW, Dialog
from radeonvi_launcher.ui.widgets.pill import Pill
from radeonvi_launcher.ui.widgets.progress import ProgressField
from radeonvi_launcher.ui.widgets.ring import EmblemRing
from radeonvi_launcher.ui.workers import TaskRunner

#: updater stage i18n keys emitted by core/updater.py -> our display keys
STAGE_KEYS = {
    "updater.stage.checking": "shell.updater.stage.checking",
    "updater.stage.downloading": "shell.updater.stage.downloading",
    "updater.stage.verifying": "shell.updater.stage.verifying",
    "updater.stage.applying": "shell.updater.stage.applying",
}


def stage_text(stage_key: str) -> str:
    """Display text for an updater stage key (ours first, then B's catalog)."""
    if stage_key in STAGE_KEYS:
        return tr(STAGE_KEYS[stage_key])
    return tr(stage_key)


class UpdaterDialog(Dialog):
    def __init__(self, services: Services, release: ReleaseInfo | None, parent: QWidget | None = None,
                 *, runner: TaskRunner | None = None, game_running: bool = False) -> None:
        super().__init__(tr("shell.updater.title"), "", parent, buttons=(), width=int(theme.SIZES["updater.card.w"]))
        self.services = services
        self.release = release
        self.runner = runner or TaskRunner(self)
        self.new_path: Any = None
        self.handle: Any = None
        # replace the generic header with the updater layout
        self.title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.body.setVisible(False)
        lay = self.content
        lay.setSpacing(12)
        self.emblem = EmblemRing(84, self.card)
        er = QHBoxLayout()
        er.addStretch(1)
        er.addWidget(self.emblem)
        er.addStretch(1)
        lay.insertLayout(0, er)
        if release is not None:
            self.pill = Pill(f"v{__version__}  →  v{release.version}", "accent", self.card, icon="arrow-right")
        else:
            self.pill = Pill(f"v{__version__} · Up to date", "ok", self.card, icon="check-circle")
        pr = QHBoxLayout()
        pr.addStretch(1)
        pr.addWidget(self.pill)
        pr.addStretch(1)
        lay.addLayout(pr)
        self.subtitle = label(tr("shell.updater.subtitle"), "caption", wrap=True, parent=self.card)
        self.subtitle.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        lay.addWidget(self.subtitle)
        self.stage = label("", "body", wrap=True, parent=self.card)
        self.stage.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.stage.setStyleSheet("font-weight: 600;")
        lay.addWidget(self.stage)
        self.progress = ProgressField(self.card)
        lay.addWidget(self.progress)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.later = button(tr("shell.updater.later"), "ghost", parent=self.card)
        self.start = button(tr("shell.updater.start"), "primary", icon="download", parent=self.card)
        self.restart = button(tr("shell.updater.restart"), "primary", icon="rotate-ccw", parent=self.card)
        self.restart.setVisible(False)
        row.addStretch(1)
        row.addWidget(self.later)
        row.addWidget(self.start)
        row.addWidget(self.restart)
        row.addStretch(1)
        lay.addLayout(row)
        self.later.clicked.connect(self.reject)
        self.start.clicked.connect(self.begin)
        self.restart.clicked.connect(self._restart)
        self.emblem.set_spinning(False, "busy")
        self.progress.set_fraction(0.0)

        allowed, reason = (False, "")
        try:
            allowed, reason = services.updater.can_self_update()
        except Exception as exc:  # noqa: BLE001
            reason = str(exc)
        if game_running:
            allowed, reason = False, tr("play.ready.running")
        if release is None and allowed:
            self.start.setEnabled(False)
            self.progress.setVisible(False)
            self.stage.setText(f"RadeonVI Launcher v{__version__} is up to date.")
            self.stage.setStyleSheet(f"font-weight: 600; color: {theme.color('ok')};")
        elif not allowed:
            self.start.setEnabled(False)
            self.stage.setText(tr("shell.updater.not_allowed", reason=tr(reason) if reason else "—"))
            self.stage.setStyleSheet(f"font-weight: 600; color: {theme.color('warn')};")

    # ----------------------------------------------------------- flow
    def begin(self) -> None:
        if self.release is None:
            return
        self.start.setEnabled(False)
        self.later.setEnabled(False)
        self.emblem.set_spinning(True, "busy")
        self.stage.setText(stage_text("updater.stage.checking"))
        self.progress.set_fraction(None)
        rel = self.release
        updater = self.services.updater

        def job(emit: Any, cancel: Any) -> Any:
            return updater.apply(rel, emit=emit, cancel=cancel)

        self.handle = self.runner.submit(job, name="updater", on_event=self.on_event,
                                         on_done=self._done, on_error=self._failed)

    def on_event(self, ev: TaskEvent) -> None:
        if ev.kind is TaskKind.STAGE:
            self.stage.setText(stage_text(ev.stage))
            if ev.stage.endswith("downloading"):
                self.progress.set_fraction(0.0)
            elif ev.stage.endswith(("verifying", "applying")):
                self.progress.set_fraction(None)
        elif ev.kind is TaskKind.PROGRESS:
            self.progress.set_fraction(ev.fraction)

    def _done(self, path: Any) -> None:
        self.new_path = path
        self.emblem.set_spinning(False, "ok")
        self.progress.set_fraction(1.0)
        self.stage.setText(tr("shell.updater.stage.restart"))
        self.start.setVisible(False)
        self.later.setEnabled(True)
        self.restart.setVisible(True)

    def _failed(self, exc: BaseException) -> None:
        self.emblem.set_spinning(False, "err")
        self.stage.setText(tr("shell.updater.stage.failed", error=str(exc) or type(exc).__name__))
        self.stage.setStyleSheet(f"font-weight: 600; color: {theme.color('err')};")
        self.later.setEnabled(True)
        self.start.setEnabled(True)

    def _restart(self) -> None:
        target = os.fspath(self.new_path) if self.new_path else os.environ.get("APPIMAGE")
        if not target:
            self.accept()
            return
        try:
            # Otherwise PyInstaller saves this mount as LD_LIBRARY_PATH_ORIG
            # and host tools in the next session load the old bundle's libraries.
            os.execve(target, [target, *sys.argv[1:]], hostenv.child_env())
        except OSError as exc:
            self._failed(exc)
            self.start.setEnabled(False)

    def reject(self) -> None:
        if self.handle is not None and not self.handle.finished:
            return  # never interrupt a running replace
        super().reject()


__all__ = ["STAGE_KEYS", "UpdaterDialog", "stage_text"]
