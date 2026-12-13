# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Settings page (spec 4.3 + FSR 4 UI from quality-fsr4-plan §3)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from radeonvi_launcher import i18n
from radeonvi_launcher.core import catalog, linuxenv, logtail
from radeonvi_launcher.core.services import Services
from radeonvi_launcher.core.types import ProcessState
from radeonvi_launcher.i18n import tr
from radeonvi_launcher.ui.widgets.base import button, clear_layout, label, no_wheel
from radeonvi_launcher.ui.widgets.card import Card, PageHeader
from radeonvi_launcher.ui.widgets.combo import Combo
from radeonvi_launcher.ui.widgets.dialog import Dialog, confirm
from radeonvi_launcher.ui.widgets.rows import Row, RowsCard
from radeonvi_launcher.ui.widgets.searchbox import SearchBox
from radeonvi_launcher.ui.widgets.segmented import Segmented
from radeonvi_launcher.ui.widgets.slider import SliderField
from radeonvi_launcher.ui.widgets.toggle import Toggle
from radeonvi_launcher.ui.widgets.unsavedbar import UnsavedBar


class SettingsPage(QWidget):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Page")
        self.services = services
        self.shell: Any = None
        self._tab = catalog.Tab.GRAPHICS
        self._query = ""
        self._game_running = False
        self._suppress = False
        self._row_widgets: dict[str, tuple[Row, Any, catalog.Item]] = {}
        self._group_cards: list[tuple[str, RowsCard]] = []

        self.draft = self._new_draft()

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)

        self.header = PageHeader("", "", self)
        self.search_box = SearchBox("", self, shortcut_host=self)
        self.search_box.setFixedWidth(240)
        self.btn_recommend = button("", "secondary", icon="sparkles", parent=self)
        self.header.actions.addWidget(self.search_box)
        self.header.actions.addWidget(self.btn_recommend)
        root.addWidget(self.header)

        self.tabs = Segmented([(t.value, t.value) for t in catalog.TAB_ORDER], self, expand=True)
        root.addWidget(self.tabs)

        # Search empty state
        self.search_empty = label("", "desc", wrap=True, parent=self)
        self.search_empty.setVisible(False)
        root.addWidget(self.search_empty)

        # Tab-specific top strips (Graphics preset + PortWatch + FSR4 last-run)
        self.graphics_top = Card("", self, icon="sparkles")
        self._build_graphics_top()
        root.addWidget(self.graphics_top)

        self._rows_host = QVBoxLayout()
        self._rows_host.setSpacing(12)
        root.addLayout(self._rows_host)

        # Advanced extras (Fetch FSR4 driver DLL, Overrides editor, Effective linux.env, Reset)
        self.advanced_extras = QWidget(self)
        self._build_advanced_extras()
        root.addWidget(self.advanced_extras)

        # Launcher integration extras
        self.launcher_extras = Card("", self, icon="app-window")
        self._build_launcher_extras()
        root.addWidget(self.launcher_extras)

        root.addStretch(1)

        self.unsaved = UnsavedBar(self, shortcut_host=self)
        root.addWidget(self.unsaved)

        self.tabs.currentIdChanged.connect(self._on_tab_changed)
        self.search_box.search.connect(self._on_search)
        self.btn_recommend.clicked.connect(self.open_recommendations_dialog)
        self.unsaved.saveRequested.connect(self.save_changes)
        self.unsaved.discardRequested.connect(self.discard_changes)

        self._rebuild_rows()
        self.retranslate()

    # ------------------------------------------------------------ draft
    def _new_draft(self) -> catalog.SettingsDraft:
        hw = None
        try:
            hw = self.services.hardware.probe()
        except Exception:  # noqa: BLE001
            hw = None
        return catalog.SettingsDraft(
            paths=self.services.paths,
            config=self.services.config,
            hardware=hw,
            engine_env=self._engine_root_env(),
        )

    def _engine_root_env(self) -> dict[str, str]:
        try:
            info = self.services.engine.info()
            if info.root and (info.root / "linux.env").is_file():
                return linuxenv.LinuxEnvDocument.load(info.root / "linux.env").effective(complete=False)
        except Exception:  # noqa: BLE001
            pass
        return {}

    # ------------------------------------------------------------ shell
    def bind_shell(self, shell: Any) -> None:
        self.shell = shell
        shell.bus.processStateChanged.connect(self._on_process_state)
        self._on_process_state(shell.process_state())

    def on_shown(self) -> None:
        if not self.draft.dirty:
            self.draft.engine_env = self._engine_root_env()
            self.draft.reload()
        self._update_fsr_last_run()
        self._sync_controls()

    def can_leave(self) -> bool:
        if not self.draft.dirty:
            return True
        ok = confirm(
            self,
            tr("settings.title"),
            tr("settings.unsaved.leave"),
            confirm_text=tr("settings.unsaved.save"),
            cancel_text=tr("settings.unsaved.discard"),
            icon="triangle-alert",
        )
        if ok:
            self.save_changes()
            return not self.draft.dirty
        else:
            self.discard_changes()
        return True

    def _toast(self, text: str, level: str = "info") -> None:
        if self.shell is not None:
            self.shell.toast(text, level)

    def _on_process_state(self, state: ProcessState) -> None:
        self._game_running = state in (ProcessState.STARTING, ProcessState.RUNNING, ProcessState.STOPPING)
        self._sync_controls()

    # ------------------------------------------------------------ extra blocks
    def _build_graphics_top(self) -> None:
        row = QHBoxLayout()
        row.setSpacing(12)
        self.preset_label = label("", "body", parent=self.graphics_top)
        self.preset_seg = Segmented([(p, p) for p in (*catalog.GRAPHICS_PRESETS, catalog.CUSTOM_PRESET)],
                                    self.graphics_top)
        self.preset_seg.currentIdChanged.connect(self._on_preset_clicked)
        row.addWidget(self.preset_label)
        row.addWidget(self.preset_seg)
        row.addStretch(1)
        self.graphics_top.body.addLayout(row)

        pw_row = QHBoxLayout()
        pw_row.setSpacing(10)
        self.pw_label = label("", "desc", wrap=True, parent=self.graphics_top)
        self.btn_pw_apply = button("", "ghost", icon="flask-conical", parent=self.graphics_top)
        self.btn_pw_apply.clicked.connect(self._apply_portwatch)
        pw_row.addWidget(self.pw_label, 1)
        pw_row.addWidget(self.btn_pw_apply)
        self.graphics_top.body.addLayout(pw_row)

        self.fsr_last_label = label("", "caption", wrap=True, parent=self.graphics_top)
        self.graphics_top.add(self.fsr_last_label)

    def _build_advanced_extras(self) -> None:
        lay = QVBoxLayout(self.advanced_extras)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        # Fetch FSR 4 driver DLL card
        self.fsr4_card = Card("", self.advanced_extras, icon="download")
        self.btn_fetch_fsr4 = button("", "secondary", icon="download", parent=self.fsr4_card)
        self.btn_fetch_fsr4.clicked.connect(self._fetch_fsr4_driver)
        self.fsr4_card.body.addWidget(self.btn_fetch_fsr4, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(self.fsr4_card)

        # Overrides editor
        self.overrides_card = Card("", self.advanced_extras, icon="terminal")
        self.overrides_desc = label("", "desc", wrap=True, parent=self.overrides_card)
        self.overrides_card.add(self.overrides_desc)
        self.overrides_edit = QPlainTextEdit(self.overrides_card)
        self.overrides_edit.setProperty("role", "console")
        self.overrides_edit.setFixedHeight(110)
        self.overrides_edit.textChanged.connect(self._on_overrides_edited)
        self.overrides_card.add(self.overrides_edit)
        self.overrides_warn = label("", "caption", wrap=True, parent=self.overrides_card)
        self.overrides_card.add(self.overrides_warn)
        lay.addWidget(self.overrides_card)

        # Effective linux.env + reset
        self.effective_card = Card("", self.advanced_extras, icon="file-text")
        self.effective_desc = label("", "desc", wrap=True, parent=self.effective_card)
        self.effective_card.add(self.effective_desc)
        self.effective_view = QPlainTextEdit(self.effective_card)
        self.effective_view.setProperty("role", "console")
        self.effective_view.setReadOnly(True)
        self.effective_view.setFixedHeight(130)
        self.effective_card.add(self.effective_view)
        self.btn_reset_managed = button("", "destructive", icon="rotate-ccw", parent=self.effective_card)
        self.btn_reset_managed.clicked.connect(self._reset_managed)
        self.effective_card.body.addWidget(self.btn_reset_managed, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(self.effective_card)

    def _build_launcher_extras(self) -> None:
        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_app_menu = button("", "secondary", icon="app-window", parent=self.launcher_extras)
        self.btn_install_apps = button("", "secondary", icon="folder-input", parent=self.launcher_extras)
        self.btn_app_menu.clicked.connect(self._integrate_menu)
        self.btn_install_apps.clicked.connect(self._install_apps)
        row.addWidget(self.btn_app_menu)
        row.addWidget(self.btn_install_apps)
        row.addStretch(1)
        self.launcher_extras.body.addLayout(row)

    # ------------------------------------------------------------ rows
    def _rebuild_rows(self) -> None:
        clear_layout(self._rows_host)
        self._row_widgets.clear()
        self._group_cards.clear()

        if self._query:
            t = i18n.translator()
            matches = catalog.search(
                self._query,
                lookup=lambda key, lang: t._catalog(lang).get(key, ""),  # noqa: SLF001
            )
            self.search_empty.setVisible(not matches)
            self.search_empty.setText(tr("settings.search.empty", query=self._query))
            if matches:
                card = RowsCard("", self)
                self._group_cards.append(("", card))
                for it in matches:
                    self._add_item_row(card, it)
                self._rows_host.addWidget(card)
        else:
            self.search_empty.setVisible(False)
            items = catalog.items_for(self._tab)
            by_group: dict[str, list[catalog.Item]] = {}
            for it in items:
                by_group.setdefault(it.group, []).append(it)
            for grp in catalog.GROUPS.get(self._tab, ()):
                grp_items = by_group.get(grp)
                if not grp_items:
                    continue
                desc = tr("settings.group.untested.desc") if grp == "untested" else ""
                card = RowsCard(tr(f"settings.group.{grp}"), self, description=desc)
                self._group_cards.append((grp, card))
                for it in grp_items:
                    self._add_item_row(card, it)
                self._rows_host.addWidget(card)

        self.graphics_top.setVisible(not self._query and self._tab is catalog.Tab.GRAPHICS)
        self.advanced_extras.setVisible(not self._query and self._tab is catalog.Tab.ADVANCED)
        self.launcher_extras.setVisible(not self._query and self._tab is catalog.Tab.LAUNCHER)
        self._sync_controls()

    def _add_item_row(self, card: RowsCard, it: catalog.Item) -> None:
        ctrl = self._make_control(it)
        show_keys = bool(self.services.config.get("ui.show_keys", False))
        row = Row(
            tr(it.title_key),
            tr(it.desc_key),
            ctrl,
            card,
            key=it.tag if show_keys else "",
        )
        self._row_widgets[it.id] = (row, ctrl, it)
        card.add_row(row)

    def _make_control(self, it: catalog.Item) -> QWidget:
        if it.control is catalog.Control.TOGGLE:
            w = Toggle(False, self)
            w.toggled.connect(lambda checked, item_id=it.id: self._on_control_changed(item_id, checked))
            return w
        if it.control is catalog.Control.SLIDER:
            lo = int(it.minimum or 0)
            hi = int(it.maximum or 100)
            step = int(it.step or 1)
            w = SliderField(lo, hi, lo, self, step=step, format_value=lambda v, u=it.unit: f"{v} {u}".strip())
            w.valueChanged.connect(lambda val, item_id=it.id: self._on_control_changed(item_id, str(val)))
            return w
        if it.control is catalog.Control.NUMBER:
            w = QSpinBox(self)
            no_wheel(w)
            w.setRange(int(it.minimum or 0), int(it.maximum or 65536))
            w.setSingleStep(int(it.step or 1))
            w.setSpecialValueText(tr(it.default_label_key) if it.default_label_key else tr("settings.default.auto"))
            w.valueChanged.connect(lambda val, item_id=it.id: self._on_control_changed(item_id, None if val == 0 else str(val)))
            return w
        if it.control is catalog.Control.TEXT:
            w = QLineEdit(self)
            w.setFixedWidth(220)
            w.setPlaceholderText(tr(it.default_label_key) if it.default_label_key else "")
            w.textEdited.connect(lambda txt, item_id=it.id: self._on_control_changed(item_id, txt.strip() or None))
            return w

        # CHOICE -> Combo
        if it.id == "env.LARP_FSR4":
            allowed = catalog.fsr4_choices_for(self.draft.hardware)
            by_val = {c.value: c for c in it.visible_choices(self.draft.vendor)}
            choices = [by_val[v] for v in allowed if v in by_val]
        else:
            choices = list(it.visible_choices(self.draft.vendor))
        items = [(c.value, c.label(tr)) for c in choices]
        if it.default is None:
            dflt_lbl = tr(it.default_label_key) if it.default_label_key else tr("settings.value.default")
            items = [(None, dflt_lbl), *items]
        w = Combo(items, self)
        w.currentIndexChanged.connect(lambda _idx, cb=w, item_id=it.id: self._on_control_changed(item_id, cb.value()))
        return w

    def _on_control_changed(self, item_id: str, value: Any) -> None:
        if self._suppress:
            return
        try:
            self.draft.set(item_id, value)
        except (ValueError, PermissionError) as exc:
            self._toast(tr(str(exc)), "warn")
        self._sync_controls()

    def _sync_controls(self) -> None:
        self._suppress = True
        try:
            for item_id, (row, ctrl, it) in self._row_widgets.items():
                st = self.draft.state(item_id, game_running=self._game_running)
                row.setVisible(st.visible)
                ctrl.setEnabled(st.enabled)
                if st.reason_key:
                    ctrl.setToolTip(tr(st.reason_key))
                else:
                    ctrl.setToolTip("")
                val = self.draft.effective(item_id) if it.default is not None else self.draft.value(item_id)
                if isinstance(ctrl, Toggle):
                    on_val = it.on_value if it.on_value is not None else True
                    ctrl.setChecked(val == on_val)
                elif isinstance(ctrl, SliderField):
                    try:
                        ctrl.set_value(int(float(val or it.minimum or 0)))
                    except (TypeError, ValueError):
                        pass
                elif isinstance(ctrl, QSpinBox):
                    try:
                        ctrl.setValue(0 if val in (None, "") else int(val))
                    except (TypeError, ValueError):
                        ctrl.setValue(0)
                elif isinstance(ctrl, QLineEdit):
                    txt = "" if val is None else str(val)
                    if ctrl.text() != txt:
                        ctrl.setText(txt)
                elif isinstance(ctrl, Combo):
                    ctrl.set_value(val)

            # Graphics preset & PortWatch summary
            self.preset_seg.set_current_id(self.draft.preset(), animate=False)
            issues = self.draft.portwatch_issues(str(self.services.config.get("active_preset", "4k-hdr") or "4k-hdr"))
            if issues:
                self.pw_label.setText(tr(issues[0].message_key))
                self.btn_pw_apply.setVisible(True)
            else:
                self.pw_label.setText(tr("settings.portwatch.ok"))
                self.btn_pw_apply.setVisible(False)

            # Overrides + effective view
            ov_text = linuxenv.format_override_lines(self.draft.overrides())
            if self.overrides_edit.toPlainText() != ov_text:
                self.overrides_edit.setPlainText(ov_text)
            eff = self.draft.effective_env()
            eff_lines = [f"{k}={eff[k]}" for k in sorted(eff)]
            self.effective_view.setPlainText("\n".join(eff_lines))

            # Unsaved bar
            self.unsaved.set_count(self.draft.count)
            has_ini_pending = any(
                self.draft.route(c.item_id) is catalog.Store.INI
                for c in self.draft.changes()
                if c.item_id in catalog.BY_ID
            )
            if self._game_running and has_ini_pending:
                self.unsaved.set_blocked(tr("settings.reason.game_running"))
            else:
                self.unsaved.set_blocked("")
        finally:
            self._suppress = False

    def _update_fsr_last_run(self) -> None:
        log_path = logtail.source_path(self.services.paths, logtail.LogSource.GAME)
        st = logtail.parse_fsr_log(logtail.read_head(log_path)) if log_path is not None else None
        if st is None or not st.running_version:
            self.fsr_last_label.setText(tr("settings.fsr4.last_run_none"))
            return
        self.fsr_last_label.setText(tr("settings.fsr4.last_run", version=st.running_version))
        if st.mismatch:
            self._toast(tr("settings.fsr4.mismatch", requested=st.requested_mode or "4", running=st.running_version), "warn")

    # ------------------------------------------------------------ actions
    def _on_tab_changed(self, tab_id: str) -> None:
        self._tab = catalog.Tab(tab_id)
        self._rebuild_rows()

    def _on_search(self, query: str) -> None:
        self._query = query
        self._rebuild_rows()

    def _on_preset_clicked(self, preset_id: str) -> None:
        if self._suppress:
            return
        errors = self.draft.apply_preset(preset_id)
        if errors:
            self._toast(tr(errors[0][1]), "warn")
        self._sync_controls()

    def _apply_portwatch(self) -> None:
        self.draft.apply(catalog.PORTWATCH_RULES)
        self._sync_controls()

    def _on_overrides_edited(self) -> None:
        if self._suppress:
            return
        errors = self.draft.set_overrides_text(self.overrides_edit.toPlainText())
        if errors:
            ln, key = errors[0]
            self.overrides_warn.setText(tr(key, line=ln))
        else:
            warns = catalog.override_warnings(self.draft.overrides())
            self.overrides_warn.setText(tr(warns[0][1], key=warns[0][0]) if warns else "")
        self.unsaved.set_count(self.draft.count)

    def _reset_managed(self) -> None:
        if not confirm(self, tr("settings.reset_managed.button"), tr("settings.reset_managed.confirm"),
                       destructive=True):
            return
        self.draft.reset_managed()
        self._sync_controls()

    def _fetch_fsr4_driver(self) -> None:
        info = self.services.engine.info()
        script = info.root / "scripts" / "fsr4-provision.py" if info.root else None
        if script is None or not script.is_file():
            self._toast(tr("settings.fsr4.fetch_unavailable"), "warn")
            return
        if self.shell is not None:
            def job(_emit: Any, _cancel: Any) -> Any:
                return self.services.run([sys.executable, "-I", str(script)], timeout=60.0)

            def done(res: Any) -> None:
                if res.ok:
                    self._toast(tr("settings.fsr4.fetch_done"), "ok")
                else:
                    self._toast(res.stderr or f"exit {res.returncode}", "err")

            self.shell.runner.submit(job, name="fsr4.provision", on_done=done,
                                     on_error=lambda exc: self._toast(str(exc), "err"))

    def _integrate_menu(self) -> None:
        integ = self.services.get("integrate")
        if integ is None:
            return
        try:
            integ.integrate()
            self._toast(tr("engine.integrate.added"), "ok")
        except Exception as exc:  # noqa: BLE001
            self._toast(str(exc), "err")

    def _install_apps(self) -> None:
        integ = self.services.get("integrate")
        if integ is None:
            return
        try:
            integ.install_to_applications()
            self._toast(tr("engine.integrate.added"), "ok")
        except Exception as exc:  # noqa: BLE001
            self._toast(str(exc), "err")

    def save_changes(self) -> None:
        try:
            res = self.draft.save(game_running=self._game_running)
        except Exception as exc:  # noqa: BLE001
            self._toast(tr("settings.save.error", error=str(exc)), "err")
            return
        if "app.language" in res.saved:
            lang = str(self.services.config.get("language", "en") or "auto")
            if self.shell is not None:
                self.shell.set_language(lang)
        if res.blocked:
            _iid, reason_key = res.blocked[0]
            self._toast(tr("settings.saved.partial", count=len(res.blocked), reason=tr(reason_key)), "warn")
        else:
            self._toast(tr("settings.saved.toast"), "ok")
        if self.shell is not None:
            self.shell.bus.configChanged.emit("")
        self._sync_controls()

    def discard_changes(self) -> None:
        self.draft.discard()
        self._sync_controls()

    def open_recommendations_dialog(self) -> None:
        rec_svc = self.services.get("recommendations")
        if rec_svc is None:
            return
        recs = rec_svc.recommend(
            settings={k: str(v) for k, v in self.draft._ini_values.items()},  # noqa: SLF001
            env=self.draft.effective_env(),
            include_declined=True,
        )
        if not recs:
            self._toast(tr("setup.rec.dialog.empty"), "info")
            return
        dlg = Dialog(
            tr("setup.rec.dialog.title"),
            "",
            self,
            icon="sparkles",
            buttons=(("secondary", tr("setup.rec.dialog.decline")), ("primary", tr("setup.rec.dialog.apply"))),
            width=560,
        )
        checks: list[tuple[QCheckBox, Any]] = []
        for r in recs:
            cb = QCheckBox(f"{tr(r.title_key)}: {r.current or '—'} → {r.value or tr('setup.rec.value.auto')}", dlg)
            cb.setChecked(True)
            dlg.content.addWidget(cb)
            if r.reason_key:
                dlg.content.addWidget(label(tr(r.reason_key, **dict(r.reason_args)), "caption", wrap=True, parent=dlg))
            checks.append((cb, r))
        accepted = dlg.exec()
        if accepted == Dialog.DialogCode.Accepted:
            for cb, r in checks:
                if not cb.isChecked():
                    continue
                iid = f"{'ini' if r.target == 'settings_ini' else 'env'}.{r.key}"
                if iid in catalog.BY_ID:
                    try:
                        self.draft.set(iid, r.value or None)
                    except (ValueError, PermissionError):
                        pass
            self._sync_controls()
        elif dlg.clicked_role() == "secondary":
            rec_svc.decline([r.id for _, r in checks])

    def retranslate(self) -> None:
        self.header.set_texts(tr("settings.title"), tr("settings.subtitle"))
        self.search_box.setPlaceholderText(tr("settings.search.placeholder"))
        self.btn_recommend.setText(tr("settings.recommend.button"))
        self.tabs.set_labels([tr(f"settings.tab.{t.value}") for t in catalog.TAB_ORDER])
        self.graphics_top.set_title(tr("settings.group.preset"))
        self.preset_label.setText(tr("settings.preset.desc"))
        self.preset_seg.set_labels([tr(f"settings.preset.{p}") for p in (*catalog.GRAPHICS_PRESETS, catalog.CUSTOM_PRESET)])
        self.btn_pw_apply.setText(tr("settings.portwatch.apply"))
        self.fsr4_card.set_title(tr("settings.group.fsr4"))
        self.btn_fetch_fsr4.setText(tr("settings.fsr4.fetch_driver"))
        self.overrides_card.set_title(tr("settings.group.overrides"))
        self.overrides_desc.setText(tr("settings.overrides.desc"))
        self.effective_card.set_title(tr("settings.group.effective"))
        self.effective_desc.setText(tr("settings.effective.desc"))
        self.btn_reset_managed.setText(tr("settings.reset_managed.button"))
        self.launcher_extras.set_title(tr("settings.group.integration"))
        self.btn_app_menu.setText(tr("settings.integration.app_menu"))
        self.btn_install_apps.setText(tr("settings.integration.applications"))
        self.unsaved.retranslate()
        self._update_fsr_last_run()
        self._rebuild_rows()


def create_page(services: Services, parent: QWidget | None = None) -> QWidget:
    return SettingsPage(services, parent)


__all__ = ["SettingsPage", "create_page"]
