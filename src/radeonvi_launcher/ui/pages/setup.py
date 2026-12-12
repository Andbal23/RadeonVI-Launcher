# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Setup & Readiness page (spec 4.2)."""

from __future__ import annotations

import logging
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from radeonvi_launcher.core import readiness
from radeonvi_launcher.core.services import Services
from radeonvi_launcher.core.types import Check, CheckGroup, CheckResult, CheckStatus, FixPlan
from radeonvi_launcher.i18n import tr
from radeonvi_launcher.ui.widgets.base import button, clear_layout, label
from radeonvi_launcher.ui.widgets.card import Card, PageHeader
from radeonvi_launcher.ui.widgets.dialog import CommandPreview, Dialog, confirm
from radeonvi_launcher.ui.widgets.pill import CHECK_STATUS_KEYS, Pill
from radeonvi_launcher.ui.widgets.ring import ProgressRing
from radeonvi_launcher.ui.widgets.rows import Row, RowsCard

log = logging.getLogger(__name__)

_GROUPS: tuple[CheckGroup, ...] = (CheckGroup.REQUIRED, CheckGroup.RECOMMENDED, CheckGroup.OPTIONAL)


class SetupPage(QWidget):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Page")
        self.services = services
        self.shell: Any = None
        self._results: dict[str, CheckResult] = {}
        self._rows: dict[str, Row] = {}
        self._pills: dict[str, Pill] = {}
        self._action_boxes: dict[str, QHBoxLayout] = {}
        self._why_labels: dict[str, QLabel] = {}
        self._extra_boxes: dict[str, QVBoxLayout] = {}
        self._group_cards: dict[CheckGroup, RowsCard] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(18)

        self.header = PageHeader("", "", self)
        self.ring = ProgressRing(72, self)
        self.header.actions.addWidget(self.ring)
        self.btn_fix_all = button("", "primary", icon="wrench", parent=self)
        self.btn_recheck = button("", "secondary", icon="refresh-cw", parent=self)
        self.btn_wizard = button("", "ghost", icon="wand-sparkles", parent=self)
        self.header.actions.addWidget(self.btn_fix_all)
        self.header.actions.addWidget(self.btn_recheck)
        self.header.actions.addWidget(self.btn_wizard)
        root.addWidget(self.header)

        self._cards_host = QVBoxLayout()
        self._cards_host.setSpacing(14)
        root.addLayout(self._cards_host)
        root.addStretch(1)

        self.btn_fix_all.clicked.connect(self._fix_all_safe)
        self.btn_recheck.clicked.connect(self._recheck)
        self.btn_wizard.clicked.connect(lambda: self._navigate("wizard"))

        self._build_rows()
        self.retranslate()

    # ------------------------------------------------------------ shell
    def bind_shell(self, shell: Any) -> None:
        self.shell = shell
        shell.bus.readinessChanged.connect(lambda _s: self._sync_from_service())
        self._sync_from_service()

    def on_shown(self) -> None:
        self._sync_from_service()
        if not self._results:
            self._recheck()

    def _navigate(self, page_id: str) -> None:
        if self.shell is not None:
            self.shell.navigate(page_id)

    def _toast(self, text: str, level: str = "info") -> None:
        if self.shell is not None:
            self.shell.toast(text, level)

    def _checks(self) -> tuple[Check, ...]:
        try:
            return self.services.readiness.checks()
        except Exception:  # noqa: BLE001
            return ()

    def _build_rows(self) -> None:
        clear_layout(self._cards_host)
        self._rows.clear()
        self._pills.clear()
        self._action_boxes.clear()
        self._why_labels.clear()
        self._extra_boxes.clear()
        self._group_cards.clear()

        by_group: dict[CheckGroup, list[Check]] = {g: [] for g in _GROUPS}
        for chk in self._checks():
            by_group.setdefault(chk.group, []).append(chk)

        for grp in _GROUPS:
            items = by_group.get(grp) or []
            if not items:
                continue
            card = RowsCard(tr(f"setup.group.{grp.value}"), self)
            self._group_cards[grp] = card
            for chk in items:
                pill = Pill(tr("common.status.checking"), "checking", card)
                ctrl_wrap = QWidget(card)
                ctrl_lay = QHBoxLayout(ctrl_wrap)
                ctrl_lay.setContentsMargins(0, 0, 0, 0)
                ctrl_lay.setSpacing(6)
                row = Row(
                    tr(chk.title_key),
                    "",
                    ctrl_wrap,
                    card,
                    leading=pill,
                    expandable=True,
                )
                why = label(tr(chk.why_key) if chk.why_key else "", "desc", wrap=True, parent=row.details_frame)
                why.setVisible(bool(chk.why_key))
                row.details.addWidget(why)
                extra = QVBoxLayout()
                extra.setSpacing(6)
                row.details.addLayout(extra)

                self._pills[chk.id] = pill
                self._rows[chk.id] = row
                self._action_boxes[chk.id] = ctrl_lay
                self._why_labels[chk.id] = why
                self._extra_boxes[chk.id] = extra
                card.add_row(row)
            self._cards_host.addWidget(card)

    def _sync_from_service(self) -> None:
        try:
            results = dict(self.services.readiness.results())
        except Exception:  # noqa: BLE001
            results = {}
        self._results = results
        self._render_results()

    def _render_results(self) -> None:
        checks = self._checks()
        if not self._rows and checks:
            self._build_rows()
        ready = total = 0
        safe_fixes: list[str] = []
        for chk in checks:
            res = self._results.get(chk.id)
            row = self._rows.get(chk.id)
            pill = self._pills.get(chk.id)
            if row is None or pill is None:
                continue
            if res is None:
                pill.set_check_status(CheckStatus.CHECKING, tr("common.status.checking"))
                row.set_texts(tr(chk.title_key), "")
                row.set_value("")
                continue
            total += 1
            if res.ok:
                ready += 1
            pill_key = CHECK_STATUS_KEYS.get(res.status, "common.status.optional")
            pill.set_check_status(res.status, tr(pill_key))
            detail = res.render_detail(tr)
            warnings = res.data.get("warnings") or ()
            if warnings:
                warn_text = " ".join(tr(str(w)) for w in warnings)
                detail = f"{detail} {warn_text}".strip()
            row.set_texts(tr(chk.title_key), detail)
            row.set_value(res.value)
            self._populate_actions(chk, res)
            self._populate_extra(chk, res)
            if res.status is CheckStatus.NEEDS_ACTION:
                for fid in res.fix_ids:
                    if self._is_safe(fid) and fid not in safe_fixes:
                        safe_fixes.append(fid)
                        break

        self.ring.set_value(ready, total, tr("setup.status.ready") if total else "")
        self.btn_fix_all.setEnabled(bool(safe_fixes))

    def _is_safe(self, fix_id: str) -> bool:
        try:
            return bool(self.services.readiness.fix(fix_id).safe)
        except Exception:  # noqa: BLE001
            return False

    def _populate_actions(self, chk: Check, res: CheckResult) -> None:
        lay = self._action_boxes.get(chk.id)
        if lay is None:
            return
        clear_layout(lay)
        for fid in res.fix_ids:
            try:
                fix = self.services.readiness.fix(fid)
                title = tr(fix.title_key)
                safe = fix.safe
            except Exception:  # noqa: BLE001
                title = fid
                safe = False
            b = button(title, "primary" if safe else "secondary", parent=self._rows[chk.id])
            b.clicked.connect(lambda _=False, f=fid: self._apply_fix(f))
            lay.addWidget(b)
        for act in res.data.get("ui_actions") or ():
            act_s = str(act)
            b = self._ui_action_button(act_s, self._rows[chk.id])
            if b is not None:
                lay.addWidget(b)

    def _ui_action_button(self, action: str, parent: QWidget) -> QWidget | None:
        if action == "pick_game_dir":
            b = button(tr("setup.action.pick_folder"), "secondary", icon="folder-open", parent=parent)
            b.clicked.connect(self._pick_game_dir)
            return b
        if action == "pick_proton":
            b = button(tr("setup.action.pick_proton"), "secondary", icon="folder-open", parent=parent)
            b.clicked.connect(self._pick_proton)
            return b
        if action == "pick_engine_source":
            b = button(tr("engine.action.select_source"), "secondary", icon="folder-open", parent=parent)
            b.clicked.connect(lambda: self._navigate("engine"))
            return b
        if action == "add_to_steam":
            b = button(tr("setup.action.add_to_steam"), "ghost", icon="gamepad-2", parent=parent)
            b.clicked.connect(self._add_to_steam)
            return b
        if action.startswith("open_page:"):
            target = action.split(":", 1)[1]
            key = {
                "caches": "setup.action.open_caches",
                "engine": "setup.action.open_engine",
                "settings": "setup.action.open_settings",
            }.get(target, "common.action.open")
            b = button(tr(key), "ghost", icon="arrow-up-right", parent=parent)
            b.clicked.connect(lambda _=False, p=target: self._navigate(p))
            return b
        return None

    def _populate_extra(self, chk: Check, res: CheckResult) -> None:
        extra = self._extra_boxes.get(chk.id)
        if extra is None:
            return
        clear_layout(extra)
        hint_cmd = res.data.get("hint")
        if hint_cmd:
            extra.addWidget(CommandPreview(str(hint_cmd), self._rows[chk.id]))
        for fid in res.fix_ids:
            try:
                plan = self.services.readiness.plan(fid, ctx=self.services.check_context())
            except Exception:  # noqa: BLE001
                continue
            if plan.needs_root and plan.command_preview:
                extra.addWidget(label(tr("setup.root.notice"), "caption", wrap=True, parent=self._rows[chk.id]))
                extra.addWidget(CommandPreview(plan.command_preview, self._rows[chk.id]))

    # ------------------------------------------------------------ actions
    def _recheck(self) -> None:
        if self.shell is not None:
            self.shell.recheck(quiet=False)
            return
        try:
            self._results = dict(self.services.readiness.run(ctx=self.services.check_context()))
            self._render_results()
        except Exception as exc:  # noqa: BLE001
            log.warning("recheck failed: %s", exc)

    def _fix_all_safe(self) -> None:
        checks = self._checks()
        ids = [
            fid
            for chk in checks
            if chk.group in (CheckGroup.REQUIRED, CheckGroup.RECOMMENDED)
            and self._results.get(chk.id) is not None
            and self._results[chk.id].status is CheckStatus.NEEDS_ACTION
            for fid in self._results[chk.id].fix_ids
            if self._is_safe(fid)
        ]
        unique = list(dict.fromkeys(ids))
        if not unique:
            return
        if self.shell is not None:
            def job(emit: Any, cancel: Any) -> Any:
                ctx = self.services.check_context(cancel=cancel)
                for fid in unique:
                    cancel.raise_if_cancelled()
                    self.services.readiness.apply_fix(fid, ctx=ctx, emit=emit)
                return self.services.readiness.run(ctx=self.services.check_context(cancel=cancel), emit=emit)

            self.shell.runner.submit(
                job,
                name="setup.fix_all",
                on_done=lambda res: (
                    self.shell.set_readiness_results(res),
                    self._toast(tr("play.toast.fixes_done", count=len(unique)), "ok"),
                ),
                on_error=lambda exc: self._toast(str(exc), "err"),
            )
            return
        ctx = self.services.check_context()
        for fid in unique:
            self.services.readiness.apply_fix(fid, ctx=ctx)
        self._recheck()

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

        def _confirm_cb(_p: FixPlan) -> bool:
            return confirmed

        if self.shell is not None:
            def job(emit: Any, cancel: Any) -> Any:
                ctx = self.services.check_context(confirm=_confirm_cb, cancel=cancel)
                self.services.readiness.apply_fix(fix_id, ctx=ctx, emit=emit)
                return self.services.readiness.run(ctx=self.services.check_context(cancel=cancel), emit=emit)

            def done(res: Any) -> None:
                self.shell.set_readiness_results(res)
                if plan.relogin_required:
                    self._toast(tr("setup.root.relogin"), "warn")
                else:
                    self._toast(tr("common.status.ready"), "ok")

            self.shell.runner.submit(
                job,
                name=f"setup.fix.{fix_id}",
                on_done=done,
                on_error=lambda exc: self._toast(str(exc), "err"),
            )
            return
        ctx = self.services.check_context(confirm=_confirm_cb)
        self.services.readiness.apply_fix(fix_id, ctx=ctx)
        self._recheck()

    def _pick_game_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, tr("setup.check.game_dir.title"))
        if not chosen:
            return
        self.services.config.set("paths.game_dir", chosen)
        self.services.config.save()
        if self.shell is not None:
            self.shell.bus.configChanged.emit("paths.game_dir")
        self._recheck()

    def _pick_proton(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, tr("setup.check.proton.title"))
        if not chosen:
            return
        self.services.config.set("paths.proton_dir", chosen)
        self.services.config.save()
        if self.shell is not None:
            self.shell.bus.configChanged.emit("paths.proton_dir")
        self._recheck()

    def _add_to_steam(self) -> None:
        steam = self.services.get("steam")
        if steam is None:
            return
        try:
            steam.add()
            self._toast(tr("setup.steam_shortcut.detail.ok"), "ok")
        except Exception as exc:  # noqa: BLE001
            self._toast(str(exc), "err")
        self._recheck()

    # ------------------------------------------------------------ i18n
    def retranslate(self) -> None:
        self.header.set_texts(tr("setup.page.title"), tr("setup.page.subtitle"))
        self.btn_fix_all.setText(tr("setup.action.fix_all"))
        self.btn_recheck.setText(tr("setup.action.recheck"))
        self.btn_wizard.setText(tr("setup.action.wizard"))
        for grp, card in self._group_cards.items():
            if card.header is not None:
                card.header.setText(tr(f"setup.group.{grp.value}"))
        for chk in self._checks():
            why = self._why_labels.get(chk.id)
            if why is not None and chk.why_key:
                why.setText(tr(chk.why_key))
        self._render_results()


def create_page(services: Services, parent: QWidget | None = None) -> QWidget:
    return SetupPage(services, parent)


__all__ = ["SetupPage", "create_page"]
