# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""First-run setup wizard (spec 4.2): stepped flow reusing Readiness rows."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QStackedWidget, QVBoxLayout, QWidget

from radeonvi_launcher import i18n
from radeonvi_launcher.core.services import Services
from radeonvi_launcher.core.types import CheckResult, CheckStatus, FixPlan
from radeonvi_launcher.i18n import tr
from radeonvi_launcher.ui.widgets.base import button, clear_layout, label
from radeonvi_launcher.ui.widgets.card import Card, PageHeader
from radeonvi_launcher.ui.widgets.combo import Combo
from radeonvi_launcher.ui.widgets.dialog import CommandPreview, confirm
from radeonvi_launcher.ui.widgets.pill import CHECK_STATUS_KEYS, Pill
from radeonvi_launcher.ui.widgets.rows import Row, RowsCard
from radeonvi_launcher.ui.widgets.segmented import Segmented

_STEPS: tuple[str, ...] = (
    "welcome",
    "game",
    "engine",
    "proton",
    "runtimes",
    "system",
    "recommended",
    "done",
)


class WizardPage(QWidget):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Page")
        self.services = services
        self.shell: Any = None
        self._step = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(18)

        self.header = PageHeader("", "", self)
        root.addWidget(self.header)

        self.stepper = Segmented([(s, s) for s in _STEPS], self, expand=True)
        self.stepper.currentIdChanged.connect(self._jump_to)
        root.addWidget(self.stepper)

        self.stack = QStackedWidget(self)
        root.addWidget(self.stack, 1)

        self._build_steps()

        nav = QHBoxLayout()
        self.btn_back = button("", "secondary", icon="arrow-left", parent=self)
        self.btn_skip = button("", "ghost", parent=self)
        self.btn_next = button("", "primary", icon="arrow-right", parent=self)
        nav.addWidget(self.btn_back)
        nav.addStretch(1)
        nav.addWidget(self.btn_skip)
        nav.addWidget(self.btn_next)
        root.addLayout(nav)

        self.btn_back.clicked.connect(lambda: self.set_step(self._step - 1))
        self.btn_skip.clicked.connect(lambda: self.set_step(self._step + 1))
        self.btn_next.clicked.connect(self._on_next)

        self.set_step(0)
        self.retranslate()

    # ------------------------------------------------------------ shell
    def bind_shell(self, shell: Any) -> None:
        self.shell = shell

    def on_shown(self) -> None:
        self._refresh_check_rows()

    def _toast(self, text: str, level: str = "info") -> None:
        if self.shell is not None:
            self.shell.toast(text, level)

    def _jump_to(self, step_id: str) -> None:
        if step_id in _STEPS:
            self.set_step(_STEPS.index(step_id))

    def set_step(self, index: int) -> None:
        self._step = max(0, min(len(_STEPS) - 1, index))
        self.stack.setCurrentIndex(self._step)
        self.stepper.set_current_id(_STEPS[self._step], animate=False)
        self.btn_back.setEnabled(self._step > 0)
        is_last = self._step == len(_STEPS) - 1
        self.btn_skip.setVisible(not is_last)
        self.btn_next.setText(tr("setup.wizard.finish") if is_last else tr("setup.wizard.next"))
        self._refresh_check_rows()

    def _on_next(self) -> None:
        if self._step < len(_STEPS) - 1:
            self.set_step(self._step + 1)
        elif self.shell is not None:
            self.shell.navigate("play")

    # ------------------------------------------------------------ build
    def _build_steps(self) -> None:
        self._check_cards: dict[str, tuple[RowsCard, tuple[str, ...]]] = {}

        # 0: welcome & language
        w0 = Card("", self, icon="wand-sparkles")
        self.welcome_body = label("", "body", wrap=True, parent=w0)
        w0.add(self.welcome_body)
        self.lang_combo = Combo([
            ("auto", tr("settings.choice.lang.auto")),
            ("en", "English"),
            ("hu", "Magyar"),
        ], w0)
        self.lang_combo.set_value(str(self.services.config.get("language", "auto") or "auto"))
        self.lang_combo.currentIndexChanged.connect(self._on_lang_changed)
        self.lang_row = Row(tr("settings.app.language.title"), tr("settings.app.language.desc"), self.lang_combo, w0)
        w0.add(self.lang_row)
        self.stack.addWidget(w0)

        # 1..5: readiness-backed steps
        step_checks: list[tuple[str, tuple[str, ...]]] = [
            ("game", ("game_dir",)),
            ("engine", ("engine", "dxil")),
            ("proton", ("proton", "vkd3d")),
            ("runtimes", ("runtime_dlls",)),
            ("system", ("ntsync", "gamemode", "cpu_governor")),
        ]
        self._system_note = None
        for sid, ids in step_checks:
            wrap = QWidget(self)
            lay = QVBoxLayout(wrap)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(12)
            if sid == "system":
                self._system_note = label("", "desc", wrap=True, parent=wrap)
                lay.addWidget(self._system_note)
            if sid == "game":
                btn_pick = button(tr("setup.action.pick_folder"), "secondary", icon="folder-open", parent=wrap)
                btn_pick.clicked.connect(self._pick_game_dir)
                lay.addWidget(btn_pick, 0, Qt.AlignmentFlag.AlignLeft)
            elif sid == "engine":
                erow = QHBoxLayout()
                self.btn_eng_dl = button("", "primary", icon="download", parent=wrap)
                self.btn_eng_src = button("", "secondary", icon="folder-open", parent=wrap)
                self.btn_eng_dl.clicked.connect(lambda: self._apply_fix("engine_download"))
                self.btn_eng_src.clicked.connect(lambda: self.shell.navigate("engine") if self.shell else None)
                erow.addWidget(self.btn_eng_dl)
                erow.addWidget(self.btn_eng_src)
                erow.addStretch(1)
                lay.addLayout(erow)
            card = RowsCard("", wrap)
            lay.addWidget(card)
            lay.addStretch(1)
            self._check_cards[sid] = (card, ids)
            self.stack.addWidget(wrap)

        # 6: recommended settings preview
        w6 = Card("", self, icon="sparkles")
        self.rec_list = QVBoxLayout()
        self.rec_list.setSpacing(6)
        w6.body.addLayout(self.rec_list)
        self.btn_open_settings = button("", "secondary", icon="sliders-horizontal", parent=w6)
        self.btn_open_settings.clicked.connect(lambda: self.shell.navigate("settings") if self.shell else None)
        w6.body.addWidget(self.btn_open_settings, 0, Qt.AlignmentFlag.AlignLeft)
        self.stack.addWidget(w6)
        self._rec_card = w6

        # 7: done
        w7 = Card("", self, icon="circle-check")
        self.done_body = label("", "body", wrap=True, parent=w7)
        w7.add(self.done_body)
        drow = QHBoxLayout()
        self.btn_add_steam = button("", "secondary", icon="gamepad-2", parent=w7)
        self.btn_add_menu = button("", "secondary", icon="app-window", parent=w7)
        self.btn_add_steam.clicked.connect(self._add_steam)
        self.btn_add_menu.clicked.connect(self._add_menu)
        drow.addWidget(self.btn_add_steam)
        drow.addWidget(self.btn_add_menu)
        drow.addStretch(1)
        w7.body.addLayout(drow)
        self.stack.addWidget(w7)
        self._done_card = w7

    def _on_lang_changed(self) -> None:
        code = str(self.lang_combo.value() or "auto")
        if self.shell is not None:
            self.shell.set_language(code)
        else:
            i18n.set_language(code)
            self.services.config.set("language", code)
            self.services.config.save()

    def _pick_game_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, tr("setup.check.game_dir.title"))
        if not chosen:
            return
        self.services.config.set("paths.game_dir", chosen)
        self.services.config.save()
        self._refresh_check_rows()

    def _apply_fix(self, fix_id: str) -> None:
        try:
            plan = self.services.readiness.plan(fix_id, ctx=self.services.check_context())
        except Exception as exc:  # noqa: BLE001
            self._toast(str(exc), "err")
            return
        confirmed = True
        if plan.needs_root:
            confirmed = confirm(
                self,
                tr("setup.action.show_command"),
                tr("setup.root.notice"),
                command=plan.command_preview,
                icon="shield-alert",
            )
            if not confirmed:
                return

        def _cb(_p: FixPlan) -> bool:
            return confirmed

        try:
            self.services.readiness.apply_fix(fix_id, ctx=self.services.check_context(confirm=_cb))
            self._refresh_check_rows()
        except Exception as exc:  # noqa: BLE001
            self._toast(str(exc), "err")

    def _add_steam(self) -> None:
        steam = self.services.get("steam")
        if steam is not None:
            try:
                steam.add()
                self._toast(tr("setup.steam_shortcut.detail.ok"), "ok")
            except Exception as exc:  # noqa: BLE001
                self._toast(str(exc), "err")

    def _add_menu(self) -> None:
        integ = self.services.get("integrate")
        if integ is not None:
            try:
                integ.integrate()
                self._toast(tr("engine.integrate.added"), "ok")
            except Exception as exc:  # noqa: BLE001
                self._toast(str(exc), "err")

    def _refresh_check_rows(self) -> None:
        try:
            results = dict(self.services.readiness.results())
        except Exception:  # noqa: BLE001
            results = {}
        checks = {c.id: c for c in self.services.readiness.checks()}
        for sid, (card, ids) in self._check_cards.items():
            # Rebuild rows inside card cleanly
            lay = card.layout()
            if lay is not None:
                while lay.count():
                    it = lay.takeAt(0)
                    if it.widget() is not None:
                        it.widget().deleteLater()
            card._rows.clear()  # noqa: SLF001
            for cid in ids:
                chk = checks.get(cid)
                if chk is None:
                    continue
                res: CheckResult | None = results.get(cid)
                pill = Pill(tr("common.status.checking"), "checking", card)
                if res is not None:
                    pill.set_check_status(res.status, tr(CHECK_STATUS_KEYS.get(res.status, "common.status.optional")))
                ctrl = QWidget(card)
                cl = QHBoxLayout(ctrl)
                cl.setContentsMargins(0, 0, 0, 0)
                cl.setSpacing(6)
                if res is not None:
                    for fid in res.fix_ids:
                        b = button(tr(self.services.readiness.fix(fid).title_key), "secondary", parent=card)
                        b.clicked.connect(lambda _=False, f=fid: self._apply_fix(f))
                        cl.addWidget(b)
                row = Row(
                    tr(chk.title_key),
                    res.render_detail(tr) if res is not None else "",
                    ctrl,
                    card,
                    leading=pill,
                    value=res.value if res is not None else "",
                    expandable=bool(res is not None and res.fix_ids),
                )
                if res is not None:
                    for fid in res.fix_ids:
                        try:
                            plan = self.services.readiness.plan(fid, ctx=self.services.check_context())
                            if plan.needs_root and plan.command_preview:
                                row.details.addWidget(CommandPreview(plan.command_preview, row.details_frame))
                        except Exception:  # noqa: BLE001
                            pass
                card.add_row(row)

        # Populate recommended settings step
        clear_layout(self.rec_list)
        rec_svc = self.services.get("recommendations")
        recs = ()
        if rec_svc is not None:
            try:
                recs = rec_svc.recommend(settings={}, env=self.services.config.engine_env())
            except Exception:  # noqa: BLE001
                recs = ()
        if not recs:
            self.rec_list.addWidget(label(tr("setup.rec.dialog.empty"), "desc", wrap=True, parent=self._rec_card))
        else:
            for r in recs[:6]:
                self.rec_list.addWidget(label(f"• {tr(r.title_key)} → {r.value or tr('setup.rec.value.auto')}",
                                              "desc", wrap=True, parent=self._rec_card))

    def retranslate(self) -> None:
        self.header.set_texts(tr("setup.wizard.title"))
        self.stepper.set_labels([tr(f"setup.wizard.step.{s}") for s in _STEPS])
        self.welcome_body.setText(tr("setup.wizard.welcome.body"))
        self.lang_row.set_texts(tr("settings.app.language.title"), tr("settings.app.language.desc"))
        if self._system_note is not None:
            self._system_note.setText(tr("setup.wizard.system.body"))
        self.btn_eng_dl.setText(tr("setup.wizard.engine.download"))
        self.btn_eng_src.setText(tr("setup.wizard.engine.source"))
        self._rec_card.set_title(tr("setup.wizard.step.recommended"))
        self.btn_open_settings.setText(tr("setup.action.open_recommendations"))
        self._done_card.set_title(tr("setup.wizard.step.done"))
        self.done_body.setText(tr("setup.wizard.done.body"))
        self.btn_add_steam.setText(tr("setup.wizard.done.add_steam"))
        self.btn_add_menu.setText(tr("setup.wizard.done.add_menu"))
        self.btn_back.setText(tr("setup.wizard.back"))
        self.btn_skip.setText(tr("setup.wizard.skip"))
        is_last = self._step == len(_STEPS) - 1
        self.btn_next.setText(tr("setup.wizard.finish") if is_last else tr("setup.wizard.next"))


def create_page(services: Services, parent: QWidget | None = None) -> QWidget:
    return WizardPage(services, parent)


__all__ = ["WizardPage", "create_page"]
