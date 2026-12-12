# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Console & Logs page + Sanitized Diagnostic Report dialog (spec 4.8)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from radeonvi_launcher.core import diagnostics as diag_mod
from radeonvi_launcher.core import doctor
from radeonvi_launcher.core import logtail
from radeonvi_launcher.core.services import Services
from radeonvi_launcher.i18n import tr
from radeonvi_launcher.ui import icons, theme
from radeonvi_launcher.ui.widgets.base import button, label
from radeonvi_launcher.ui.widgets.card import Card, PageHeader
from radeonvi_launcher.ui.widgets.logview import LogView
from radeonvi_launcher.ui.widgets.searchbox import SearchBox
from radeonvi_launcher.ui.widgets.segmented import Segmented
from radeonvi_launcher.ui.widgets.toggle import Toggle
from radeonvi_launcher.ui.workers import TaskRunner

_POLL_MS = 1000


def _log_service(services: Services) -> logtail.LogService:
    svc = services.get("logs")
    return svc if svc is not None else logtail.create_service(services)


def _diag_service(services: Services) -> diag_mod.DiagnosticsService:
    svc = services.get("diagnostics")
    return svc if svc is not None else diag_mod.create_service(services)


class _DiagnosticDialog(QDialog):
    """Preview scrubbed diagnostic bundle before saving ZIP or filing an issue."""

    def __init__(
        self,
        services: Services,
        runner: TaskRunner,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._services = services
        self._runner = runner
        self._diag = _diag_service(services)
        self._report: diag_mod.DiagnosticReport | None = None
        self._saved_path: Path | None = None
        self.setModal(True)
        self.setWindowTitle(tr("console.diag_dialog.title"))
        self.resize(860, 560)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        self._title = label(tr("console.diag_dialog.title"), "section", parent=self)
        root.addWidget(self._title)

        self._status = label(tr("console.diag_dialog.collecting"), "caption", wrap=True, parent=self)
        root.addWidget(self._status)

        split = QSplitter(Qt.Orientation.Horizontal, self)
        self._list = QListWidget(split)
        self._list.setMaximumWidth(250)
        self._list.currentRowChanged.connect(self._on_row)

        self._preview = QPlainTextEdit(split)
        self._preview.setReadOnly(True)
        self._preview.setProperty("role", "console")
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        root.addWidget(split, 1)

        row = QHBoxLayout()
        row.setSpacing(8)
        self._copy_btn = button(tr("console.diag_dialog.copy_summary"), "secondary", parent=self)
        self._copy_btn.setEnabled(False)
        self._copy_btn.clicked.connect(self._copy_summary)
        row.addWidget(self._copy_btn)

        self._save_btn = button(tr("console.diag_dialog.save_zip"), "primary", parent=self)
        self._save_btn.setEnabled(False)
        self._save_btn.clicked.connect(self._save_zip)
        row.addWidget(self._save_btn)

        self._issue_btn = button(tr("console.diag_dialog.open_issue"), "secondary", parent=self)
        self._issue_btn.setEnabled(False)
        self._issue_btn.clicked.connect(self._open_issue)
        row.addWidget(self._issue_btn)

        row.addStretch(1)
        close_btn = button(tr("common.action.close"), "secondary", parent=self)
        close_btn.clicked.connect(self.accept)
        row.addWidget(close_btn)
        root.addLayout(row)

        self._start_collect()

    def _start_collect(self) -> None:
        def job(emit: Any, _cancel: Any) -> diag_mod.DiagnosticReport:
            return self._diag.collect(emit=emit)

        def done(report: diag_mod.DiagnosticReport) -> None:
            self._report = report
            self._list.clear()
            sum_item = QListWidgetItem(tr("console.diag_dialog.summary_item"))
            sum_item.setData(Qt.ItemDataRole.UserRole, report.summary_md)
            self._list.addItem(sum_item)
            for item in report.items:
                li = QListWidgetItem(f"{tr(item.title_key)} ({item.name})")
                li.setData(Qt.ItemDataRole.UserRole, item.text)
                self._list.addItem(li)
            self._list.setCurrentRow(0)
            self._status.setText(tr("console.diag_dialog.ready", count=len(report.items)))
            self._copy_btn.setEnabled(True)
            self._save_btn.setEnabled(True)
            self._issue_btn.setEnabled(bool(report.issue_url))

        def failed(exc: BaseException) -> None:
            self._status.setText(tr("console.diag_dialog.error", reason=str(exc)))

        self._runner.submit(job, name="diagnostics_collect", on_done=done, on_error=failed)

    def _on_row(self, row: int) -> None:
        item = self._list.item(row)
        if item is None:
            self._preview.clear()
            return
        self._preview.setPlainText(str(item.data(Qt.ItemDataRole.UserRole) or ""))

    def _copy_summary(self) -> None:
        if self._report is None:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self._report.summary_md)
        self._status.setText(tr("console.diag_dialog.copied"))

    def _save_zip(self) -> None:
        if self._report is None:
            return
        try:
            path = self._diag.write(self._report)
        except Exception as exc:  # noqa: BLE001
            self._status.setText(tr("console.diag_dialog.error", reason=str(exc)))
            return
        self._saved_path = path
        self._status.setText(tr("console.diag_dialog.saved", path=str(path)))

    def _open_issue(self) -> None:
        if self._report is not None and self._report.issue_url:
            QDesktopServices.openUrl(QUrl(self._report.issue_url))


class ConsolePage(QWidget):
    """Live tail of Game, Launcher, Build, and Bench logs plus Log Doctor."""

    SHELL_SCROLL = False

    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Page")
        self.services = services
        self._logs = _log_service(services)
        self._shell: Any = None
        self._local_runner: TaskRunner | None = None
        self._source = logtail.LogSource.GAME
        self._tail: logtail.Tail | None = None
        self._current_path: Path | None = None
        self._top_diag: doctor.Diagnosis | None = None

        self._timer = QTimer(self)
        self._timer.setInterval(_POLL_MS)
        self._timer.timeout.connect(self._poll)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 16)
        root.setSpacing(12)

        self._header = PageHeader(tr("console.title"), tr("console.subtitle"), self)
        root.addWidget(self._header)

        # Source chips + toolbar
        bar = QHBoxLayout()
        bar.setSpacing(10)
        items = [(src.value, tr(f"console.source.{src.value}")) for src in self._logs.sources()]
        self._sources = Segmented(items, self)
        self._sources.currentIdChanged.connect(self._on_source_changed)
        bar.addWidget(self._sources)

        self._filter = SearchBox(tr("console.ui.filter_placeholder"), self)
        self._filter.setMinimumWidth(200)
        self._filter.textChanged.connect(self._on_filter_changed)
        bar.addWidget(self._filter, 1)

        self._follow_lbl = label(tr("console.ui.follow"), "caption", parent=self)
        self._follow = Toggle(True, self)
        self._follow.toggled.connect(self._on_follow)
        bar.addWidget(self._follow_lbl)
        bar.addWidget(self._follow)

        self._copy_btn = button(tr("console.ui.copy"), "secondary", parent=self)
        self._copy_btn.clicked.connect(self._copy_visible)
        bar.addWidget(self._copy_btn)

        self._clear_btn = button(tr("console.ui.clear"), "secondary", parent=self)
        self._clear_btn.clicked.connect(self._clear_view)
        bar.addWidget(self._clear_btn)

        self._open_btn = button(tr("console.ui.open_folder"), "secondary", parent=self)
        self._open_btn.clicked.connect(self._open_logs_folder)
        bar.addWidget(self._open_btn)

        self._diag_btn = button(tr("console.ui.diagnostic_report"), "primary", parent=self)
        self._diag_btn.clicked.connect(self._open_diagnostics)
        bar.addWidget(self._diag_btn)
        root.addLayout(bar)

        # Log file info line
        self._file_info = label("", "mono", parent=self)
        root.addWidget(self._file_info)

        # Doctor strip (shown when a known error pattern matches)
        self._doctor_card = Card("", self, padding=(10, 14), spacing=6)
        dlay = QHBoxLayout()
        dlay.setSpacing(10)
        self._doctor_icon = QLabel(self._doctor_card)
        dlay.addWidget(self._doctor_icon, 0, Qt.AlignmentFlag.AlignTop)

        dtext = QVBoxLayout()
        dtext.setSpacing(2)
        self._doctor_title = label("", "section", wrap=True, parent=self._doctor_card)
        dtext.addWidget(self._doctor_title)
        self._doctor_detail = label("", "caption", wrap=True, parent=self._doctor_card)
        dtext.addWidget(self._doctor_detail)
        self._doctor_sample = label("", "mono", wrap=True, parent=self._doctor_card)
        dtext.addWidget(self._doctor_sample)
        dlay.addLayout(dtext, 1)

        self._doctor_action = button("", "primary", parent=self._doctor_card)
        self._doctor_action.clicked.connect(self._on_doctor_action)
        dlay.addWidget(self._doctor_action)
        self._doctor_card.body.addLayout(dlay)
        self._doctor_card.hide()
        root.addWidget(self._doctor_card)

        # Log view
        self._view = LogView(self)
        root.addWidget(self._view, 1)

        sc = QShortcut(QKeySequence.StandardKey.Find, self)
        sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        sc.activated.connect(lambda: self._filter.setFocus())

        self._sources.set_current_id(self._source.value, animate=False)
        self._switch_source(logtail.LogSource.GAME)

    def bind_shell(self, shell: Any) -> None:
        self._shell = shell

    def _runner(self) -> TaskRunner:
        if self._shell is not None and hasattr(self._shell, "runner"):
            return self._shell.runner
        if self._local_runner is None:
            self._local_runner = TaskRunner(self)
        return self._local_runner

    def select_source(self, source: logtail.LogSource | str) -> None:
        src = logtail.LogSource(source)
        self._sources.set_current_id(src.value)
        self._switch_source(src)

    def _on_source_changed(self, key: str) -> None:
        self._switch_source(logtail.LogSource(key))

    def _switch_source(self, source: logtail.LogSource) -> None:
        self._source = source
        self._view.clear_view()
        self._current_path = None
        self._tail = None
        self._reload_tail(reset=True)

    def _reload_tail(self, *, reset: bool = False) -> None:
        path = self._logs.path(self._source)
        if path != self._current_path or reset:
            self._current_path = path
            self._view.clear_view()
            self._tail = logtail.Tail(path) if path is not None and path.is_file() else None
        if self._tail is not None:
            lines = self._tail.read_new()
            if lines:
                self._view.append_lines(lines)
        self._update_file_info(path)
        self._refresh_doctor(path)

    def _poll(self) -> None:
        path = self._logs.path(self._source)
        if path != self._current_path:
            self._reload_tail(reset=True)
            return
        if self._tail is not None:
            lines = self._tail.read_new()
            if lines:
                self._view.append_lines(lines)
                self._update_file_info(path)
                self._refresh_doctor(path)

    def _update_file_info(self, path: Path | None) -> None:
        if path is None or not path.exists():
            self._file_info.setText(tr("console.ui.no_log"))
            return
        try:
            sz = path.stat().st_size
        except OSError:
            sz = 0
        self._file_info.setText(tr("console.ui.file_info", name=path.name, size=sz, lines=self._view.line_count()))

    def _refresh_doctor(self, path: Path | None) -> None:
        diags: tuple[doctor.Diagnosis, ...] = ()
        if path is not None and path.is_file():
            try:
                diags = doctor.diagnose_file(path)
            except OSError:
                diags = ()
        if not diags and self._view.line_count() > 0:
            diags = doctor.diagnose(self._view.plain_text().splitlines())
        if not diags:
            self._top_diag = None
            self._doctor_card.hide()
            return
        top = diags[0]
        self._top_diag = top
        tok = theme.status_token("err" if top.severity == "error" else "warn")
        self._doctor_icon.setPixmap(icons.pixmap("circle-alert", tok, 20))
        self._doctor_title.setText(tr(top.title_key))
        self._doctor_detail.setText(tr(top.detail_key))
        sample_txt = top.sample
        if top.first_line:
            sample_txt = tr("console.ui.doctor_line", line=top.first_line, count=top.count, sample=top.sample)
        self._doctor_sample.setText(sample_txt)
        if top.fix_id:
            self._doctor_action.setText(tr("console.ui.doctor_fix"))
            self._doctor_action.show()
        elif top.action.startswith("open_page:") or top.action in ("report", "open_recommendations"):
            self._doctor_action.setText(tr("console.ui.doctor_open"))
            self._doctor_action.show()
        else:
            self._doctor_action.hide()
        self._doctor_card.show()

    def _on_doctor_action(self) -> None:
        top = self._top_diag
        if top is None or self._shell is None:
            return
        if top.action == "report":
            self._open_diagnostics()
        elif top.action.startswith("open_page:"):
            self._shell.navigate(top.action.split(":", 1)[1])
        elif top.action == "open_recommendations":
            self._shell.navigate("settings")
        elif top.fix_id:
            self._shell.navigate("setup")

    def _on_filter_changed(self, text: str) -> None:
        self._view.set_filter(text)

    def _on_follow(self, checked: bool) -> None:
        self._view.follow = checked

    def _copy_visible(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self._view.plain_text())
        if self._shell is not None:
            self._shell.toast(tr("console.ui.copied"), "info")

    def _clear_view(self) -> None:
        self._view.clear_view()

    def _open_logs_folder(self) -> None:
        folder = self._logs.folder
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _open_diagnostics(self) -> None:
        dlg = _DiagnosticDialog(self.services, self._runner(), self)
        dlg.exec()

    def on_shown(self) -> None:
        self._reload_tail(reset=False)
        self._timer.start()

    def on_hidden(self) -> None:
        self._timer.stop()

    def retranslate(self) -> None:
        self._header.set_texts(tr("console.title"), tr("console.subtitle"))
        cur = self._source.value
        self._sources.set_labels([tr(f"console.source.{src.value}") for src in self._logs.sources()])
        self._sources.set_current_id(cur, animate=False)
        self._filter.setPlaceholderText(tr("console.ui.filter_placeholder"))
        self._follow_lbl.setText(tr("console.ui.follow"))
        self._copy_btn.setText(tr("console.ui.copy"))
        self._clear_btn.setText(tr("console.ui.clear"))
        self._open_btn.setText(tr("console.ui.open_folder"))
        self._diag_btn.setText(tr("console.ui.diagnostic_report"))
        self._update_file_info(self._current_path)
        if self._top_diag is not None:
            self._refresh_doctor(self._current_path)


def create_page(services: Services, parent: QWidget | None = None) -> ConsolePage:
    return ConsolePage(services, parent)
