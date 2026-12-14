# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Engine & Updates page (spec 4.5)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QGridLayout, QHBoxLayout, QSpinBox, QVBoxLayout, QWidget

from radeonvi_launcher import __version__
from radeonvi_launcher.core.services import Services
from radeonvi_launcher.core.types import EngineInfo, EngineMode, ReleaseInfo, TaskEvent, TaskKind
from radeonvi_launcher.i18n import tr
from radeonvi_launcher.ui.updater_dialog import UpdaterDialog
from radeonvi_launcher.ui.widgets.base import button, clear_layout, label
from radeonvi_launcher.ui.widgets.card import Card, PageHeader
from radeonvi_launcher.ui.widgets.chips import Chip
from radeonvi_launcher.ui.widgets.combo import Combo
from radeonvi_launcher.ui.widgets.logview import LogView
from radeonvi_launcher.ui.widgets.models import release_bullets
from radeonvi_launcher.ui.widgets.pill import Pill
from radeonvi_launcher.ui.widgets.rows import Row


class EnginePage(QWidget):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Page")
        self.services = services
        self.shell: Any = None
        self._info = EngineInfo(mode=EngineMode.NONE)
        self._releases: tuple[ReleaseInfo, ...] = ()

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(18)

        self.header = PageHeader("", "", self)
        root.addWidget(self.header)

        # Engine card
        self.engine_card = Card("", self, icon="package")
        self.status_pill = Pill("", "muted", self.engine_card)
        self.engine_card.add_action(self.status_pill)

        self._meta_grid = QGridLayout()
        self._meta_grid.setHorizontalSpacing(20)
        self._meta_grid.setVerticalSpacing(6)
        self.engine_card.body.addLayout(self._meta_grid)

        act1 = QHBoxLayout()
        act1.setSpacing(8)
        self.btn_check = button("", "secondary", icon="refresh-cw", parent=self.engine_card)
        self.rel_combo = Combo((), self.engine_card)
        self.btn_install = button("", "primary", icon="download", parent=self.engine_card)
        self.btn_rollback = button("", "secondary", icon="rotate-ccw", parent=self.engine_card)
        for w in (self.btn_check, self.rel_combo, self.btn_install, self.btn_rollback):
            act1.addWidget(w)
        act1.addStretch(1)
        self.engine_card.body.addLayout(act1)

        act2 = QHBoxLayout()
        act2.setSpacing(8)
        self.btn_build = button("", "secondary", icon="hammer", parent=self.engine_card)
        self.btn_select_src = button("", "ghost", icon="folder-open", parent=self.engine_card)
        self.keep_label = label("", "caption", parent=self.engine_card)
        self.keep_spin = QSpinBox(self.engine_card)
        self.keep_spin.setRange(1, 10)
        self.keep_spin.setValue(int(self.services.config.get("paths.engine.keep", 2) or 2))
        act2.addWidget(self.btn_build)
        act2.addWidget(self.btn_select_src)
        act2.addSpacing(12)
        act2.addWidget(self.keep_label)
        act2.addWidget(self.keep_spin)
        act2.addStretch(1)
        self.engine_card.body.addLayout(act2)

        self.build_log = LogView(self.engine_card)
        self.build_log.setFixedHeight(160)
        self.build_log.setVisible(False)
        self.engine_card.add(self.build_log)
        root.addWidget(self.engine_card)

        # Release notes
        self.notes_card = Card("", self, icon="sparkles")
        self._notes_box = QVBoxLayout()
        self._notes_box.setSpacing(8)
        self.notes_card.body.addLayout(self._notes_box)
        root.addWidget(self.notes_card)

        # Launcher card
        self.launcher_card = Card("", self, icon="rocket")
        self.launcher_meta = label("", "desc", wrap=True, parent=self.launcher_card)
        self.launcher_card.add(self.launcher_meta)
        self.launcher_reason = label("", "caption", wrap=True, parent=self.launcher_card)
        self.launcher_card.add(self.launcher_reason)
        lrow = QHBoxLayout()
        lrow.setSpacing(8)
        self.btn_update_now = button("", "primary", icon="arrow-up-circle", parent=self.launcher_card)
        self.btn_restore_prev = button("", "secondary", icon="rotate-ccw", parent=self.launcher_card)
        lrow.addWidget(self.btn_update_now)
        lrow.addWidget(self.btn_restore_prev)
        lrow.addStretch(1)
        self.launcher_card.body.addLayout(lrow)
        root.addWidget(self.launcher_card)

        root.addStretch(1)

        self.btn_check.clicked.connect(self._refresh_releases)
        self.btn_install.clicked.connect(self._install_selected)
        self.btn_rollback.clicked.connect(self._rollback)
        self.btn_build.clicked.connect(self._build_source)
        self.btn_select_src.clicked.connect(self._select_source)
        self.keep_spin.valueChanged.connect(self._save_keep)
        self.btn_update_now.clicked.connect(self._open_updater)
        self.btn_restore_prev.clicked.connect(self._restore_launcher)

        self.retranslate()

    # ------------------------------------------------------------ shell
    def bind_shell(self, shell: Any) -> None:
        self.shell = shell
        shell.bus.engineChanged.connect(lambda _i: self.refresh())

    def on_shown(self) -> None:
        self.refresh()

    def _toast(self, text: str, level: str = "info") -> None:
        if self.shell is not None:
            self.shell.toast(text, level)

    def refresh(self) -> None:
        try:
            self._info = self.services.engine.info()
        except Exception:  # noqa: BLE001
            self._info = EngineInfo(mode=EngineMode.NONE)
        try:
            self._releases = self.services.engine.releases()
        except Exception:  # noqa: BLE001
            self._releases = ()
        self._render()

    def _refresh_releases(self) -> None:
        if self.shell is None:
            self._releases = self.services.engine.releases(refresh=True)
            self._render()
            return

        def job(_emit: Any, _cancel: Any) -> Any:
            return self.services.engine.info(refresh=True), self.services.engine.releases(refresh=True)

        def done(res: Any) -> None:
            self._info, self._releases = res
            self._render()

        self.shell.runner.submit(job, name="engine.refresh", on_done=done,
                                 on_error=lambda exc: self._toast(str(exc), "err"))

    def _render(self) -> None:
        info = self._info
        mode_key = f"engine.mode.{info.mode.value}"
        clear_layout(self._meta_grid)
        rows = [
            (tr("engine.label.mode"), tr(mode_key)),
            (tr("engine.label.version"), info.tag or "—"),
            (tr("engine.label.commit"), info.commit[:10] if info.commit else "—"),
            (tr("engine.label.built"), info.built_at or "—"),
            (tr("engine.label.path"), str(info.root) if info.root else "—"),
        ]
        for idx, (k, v) in enumerate(rows):
            self._meta_grid.addWidget(label(k, "caption", parent=self.engine_card), idx, 0)
            self._meta_grid.addWidget(label(v, "mono", selectable=True, parent=self.engine_card), idx, 1)
        self._meta_grid.setColumnStretch(1, 1)

        if info.mode is EngineMode.RELEASE:
            if info.integrity_ok is True:
                self.status_pill.set(tr("engine.pill.integrity_ok"), "ok")
            elif info.integrity_ok is False:
                self.status_pill.set(tr("engine.pill.integrity_bad"), "err")
            else:
                self.status_pill.set(tr("engine.pill.unknown"), "muted")
        elif info.mode is EngineMode.SOURCE:
            if info.fresh is True:
                self.status_pill.set(tr("engine.pill.fresh"), "ok")
            elif info.fresh is False:
                self.status_pill.set(tr("engine.pill.stale"), "warn")
            else:
                self.status_pill.set(tr("engine.pill.unknown"), "muted")
        else:
            self.status_pill.set(tr("engine.mode.none"), "warn")

        # Releases dropdown + notes
        # Stable and experimental (GitHub pre-release) builds are told apart in
        # the list; the newest stable one is the default choice.
        listed = [r for r in self._releases if not r.draft]
        stable_tag = next((r.tag for r in listed if not r.prerelease), None)
        items = [
            (r.tag, f"{r.tag} · {tr('engine.channel.experimental') if r.prerelease else tr('engine.channel.stable')}",
             tr("engine.channel.experimental.tip") if r.prerelease else tr("engine.channel.stable.tip"))
            for r in listed
        ]
        had_choice = self.rel_combo.value() is not None
        self.rel_combo.set_items(items)
        if not had_choice and stable_tag is not None:
            self.rel_combo.set_value(stable_tag)
        self.btn_install.setEnabled(bool(items))
        clear_layout(self._notes_box)
        if not self._releases:
            self._notes_box.addWidget(label(tr("engine.releases.none"), "desc", wrap=True, parent=self.notes_card))
        else:
            for idx, rel in enumerate(self._releases[:5]):
                badges: list[tuple[str, str]] = []
                if idx == 0:
                    badges.append((tr("engine.badge.latest"), "info"))
                if rel.tag == stable_tag:
                    badges.append((tr("engine.badge.stable"), "ok"))
                if info.tag and rel.tag == info.tag:
                    badges.append((tr("engine.badge.installed"), "ok"))
                if rel.prerelease:
                    badges.append((tr("engine.badge.prerelease"), "warn"))
                r = Row(rel.tag, rel.published_at[:10] if rel.published_at else "", None, self.notes_card,
                        chips=badges, expandable=True)
                bullets = release_bullets(rel.body, 8)
                if bullets:
                    for b in bullets:
                        r.details.addWidget(label(f"• {b}", "desc", wrap=True, parent=r.details_frame))
                else:
                    r.details.addWidget(label(tr("engine.notes.empty"), "caption", parent=r.details_frame))
                r.set_expanded(idx == 0)
                self._notes_box.addWidget(r)

        # Launcher card
        can_up, reason_key = self.services.updater.can_self_update()
        channel = str(self.services.config.get("update.channel", "stable") or "stable")
        self.launcher_meta.setText(f"v{__version__} · {tr(f'updater.channel.{channel}')}")
        self.launcher_reason.setText("" if can_up else tr(reason_key))
        self.launcher_reason.setVisible(not can_up)
        self.btn_update_now.setEnabled(can_up)

    # ------------------------------------------------------------ actions
    def _install_selected(self) -> None:
        tag = self.rel_combo.value()
        if not tag:
            return
        if self.shell is None:
            self.services.engine.install(str(tag))
            self.refresh()
            return
        self.shell.runner.submit(
            lambda emit, cancel: self.services.engine.install(str(tag), emit=emit, cancel=cancel),
            name="engine.install",
            on_done=lambda _i: (self.refresh(), self.shell.refresh_status()),
            on_error=lambda exc: self._toast(str(exc), "err"),
        )

    def _rollback(self) -> None:
        try:
            self.services.engine.rollback()
            self.refresh()
            if self.shell is not None:
                self.shell.refresh_status()
        except Exception as exc:  # noqa: BLE001
            self._toast(str(exc), "err")

    def _select_source(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, tr("engine.action.select_source"))
        if not chosen:
            return
        self.services.config.set("paths.engine.mode", "source")
        self.services.config.set("paths.engine.source_dir", chosen)
        self.services.config.save()
        self.refresh()
        if self.shell is not None:
            self.shell.refresh_status()

    def _build_source(self) -> None:
        src = self.services.config.get("paths.engine.source_dir")
        source_dir = Path(src) if src else None
        self.build_log.clear()
        self.build_log.setVisible(True)
        if self.shell is None:
            self.services.engine.build(source_dir)
            self.refresh()
            return

        def on_ev(ev: TaskEvent) -> None:
            if ev.kind is TaskKind.LINE:
                self.build_log.append_line(ev.text)

        self.shell.runner.submit(
            lambda emit, cancel: self.services.engine.build(source_dir, emit=emit, cancel=cancel),
            name="engine.build",
            on_event=on_ev,
            on_done=lambda _i: (self.refresh(), self.shell.refresh_status()),
            on_error=lambda exc: self._toast(str(exc), "err"),
        )

    def _save_keep(self, val: int) -> None:
        self.services.config.set("paths.engine.keep", int(val))
        self.services.config.save()

    def _open_updater(self) -> None:
        if self.shell is not None:
            self.shell.open_updater()
            return
        UpdaterDialog(self.services, None, self).exec()

    def _restore_launcher(self) -> None:
        try:
            ok = self.services.updater.restore_previous()
            self._toast(tr("updater.note.restart") if ok else tr("updater.reason.no_previous"), "ok" if ok else "warn")
        except Exception as exc:  # noqa: BLE001
            self._toast(str(exc), "err")

    def retranslate(self) -> None:
        self.header.set_texts(tr("engine.title"))
        self.engine_card.set_title(tr("engine.card.engine"))
        self.notes_card.set_title(tr("engine.notes.title"))
        self.launcher_card.set_title(tr("engine.card.launcher"))
        self.btn_check.setText(tr("engine.action.check_updates"))
        self.btn_install.setText(tr("engine.action.install_version"))
        self.btn_rollback.setText(tr("engine.action.rollback", tag="previous"))
        self.btn_build.setText(tr("engine.action.build"))
        self.btn_select_src.setText(tr("engine.action.select_source"))
        self.keep_label.setText(tr("engine.label.keep_versions"))
        self.btn_update_now.setText(tr("updater.action.update_now"))
        self.btn_restore_prev.setText(tr("updater.action.restore_previous"))
        self._render()


def create_page(services: Services, parent: QWidget | None = None) -> QWidget:
    return EnginePage(services, parent)


__all__ = ["EnginePage", "create_page"]
