# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Shader Caches page: disk usage breakdown and safe pipeline pruning (spec 4.6)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from radeonvi_launcher.core import caches as caches_mod
from radeonvi_launcher.core.services import Services
from radeonvi_launcher.i18n import tr
from radeonvi_launcher.ui.widgets.base import button, clear_layout, label
from radeonvi_launcher.ui.widgets.card import Card, PageHeader
from radeonvi_launcher.ui.widgets.dialog import confirm
from radeonvi_launcher.ui.widgets.pill import Pill
from radeonvi_launcher.ui.widgets.rows import Row, RowsCard
from radeonvi_launcher.ui.workers import TaskRunner


def _cache_service(services: Services) -> caches_mod.CacheService:
    svc = services.get("caches")
    return svc if svc is not None else caches_mod.create_service(services)


class CachesPage(QWidget):
    """Shader cache sizes, active/companion pipeline folders, and safe prune/clear."""

    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Page")
        self.services = services
        self._caches = _cache_service(services)
        self._shell: Any = None
        self._local_runner: TaskRunner | None = None
        self._report: caches_mod.CacheReport | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(16)

        self._header = PageHeader(tr("caches.title"), tr("caches.subtitle"), self)
        root.addWidget(self._header)

        # Summary + primary actions
        self._summary_card = Card("", self, padding=(14, 18), spacing=10)
        slay = QHBoxLayout()
        slay.setSpacing(12)

        tbox = QVBoxLayout()
        tbox.setSpacing(4)
        self._total_lbl = label(tr("caches.ui.scanning"), "section", parent=self._summary_card)
        tbox.addWidget(self._total_lbl)
        self._active_lbl = label("", "mono", wrap=True, parent=self._summary_card)
        tbox.addWidget(self._active_lbl)
        slay.addLayout(tbox, 1)

        self._open_root_btn = button(tr("caches.ui.open_root"), "secondary", parent=self._summary_card)
        self._open_root_btn.clicked.connect(self._open_root)
        slay.addWidget(self._open_root_btn)

        self._prune_btn = button(tr("caches.ui.prune"), "primary", parent=self._summary_card)
        self._prune_btn.setEnabled(False)
        self._prune_btn.clicked.connect(self._prune_candidates)
        slay.addWidget(self._prune_btn)

        self._refresh_btn = button(tr("caches.ui.refresh"), "secondary", parent=self._summary_card)
        self._refresh_btn.clicked.connect(lambda: self.refresh(sync=False))
        slay.addWidget(self._refresh_btn)
        self._summary_card.body.addLayout(slay)
        root.addWidget(self._summary_card)

        self._areas_host = QVBoxLayout()
        self._areas_host.setSpacing(0)
        root.addLayout(self._areas_host)

        self._pipelines_host = QVBoxLayout()
        self._pipelines_host.setSpacing(0)
        root.addLayout(self._pipelines_host)

        root.addStretch(1)
        self.refresh(sync=True)

    def bind_shell(self, shell: Any) -> None:
        self._shell = shell

    def _runner(self) -> TaskRunner:
        if self._shell is not None and hasattr(self._shell, "runner"):
            return self._shell.runner
        if self._local_runner is None:
            self._local_runner = TaskRunner(self)
        return self._local_runner

    def _toast(self, text: str, level: str = "info") -> None:
        if self._shell is not None:
            self._shell.toast(text, level)

    def _open_path(self, path: Path) -> None:
        if path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        elif path.parent.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))

    def _open_root(self) -> None:
        if self._report is not None:
            self._open_path(self._report.root)
        else:
            self._open_path(self.services.paths.engine_cache_root)

    def refresh(self, *, sync: bool = False) -> None:
        if sync:
            self._apply_report(self._caches.scan())
            return
        self._refresh_btn.setEnabled(False)

        def job(_emit: Any, _cancel: Any) -> caches_mod.CacheReport:
            return self._caches.scan()

        def done(report: caches_mod.CacheReport) -> None:
            self._refresh_btn.setEnabled(True)
            self._apply_report(report)

        def failed(exc: BaseException) -> None:
            self._refresh_btn.setEnabled(True)
            self._toast(str(exc), "err")

        self._runner().submit(job, name="caches_scan", on_done=done, on_error=failed)

    def _apply_report(self, report: caches_mod.CacheReport) -> None:
        self._report = report
        self._total_lbl.setText(
            tr(
                "caches.ui.total",
                total=caches_mod.format_bytes(report.total),
                reclaimable=caches_mod.format_bytes(report.reclaimable),
            )
        )
        if report.active_key:
            src_key = "caches.reason.active_log" if report.active_source == "log" else "caches.reason.active_newest"
            self._active_lbl.setText(
                tr("caches.ui.active_key", key=f"blobs-{report.active_key}", source=tr(src_key))
            )
        else:
            self._active_lbl.setText(tr("caches.ui.no_active_key"))

        self._prune_btn.setEnabled(bool(report.candidates))
        if report.candidates:
            self._prune_btn.setText(
                tr("caches.ui.prune_amount", amount=caches_mod.format_bytes(report.reclaimable))
            )
        else:
            self._prune_btn.setText(tr("caches.ui.prune"))

        clear_layout(self._areas_host)
        areas_card = RowsCard(tr("caches.ui.areas"), self)
        for area in report.areas:
            right = QWidget()
            rlay = QHBoxLayout(right)
            rlay.setContentsMargins(0, 0, 0, 0)
            rlay.setSpacing(8)
            size_txt = caches_mod.format_bytes(area.size) if area.exists else tr("caches.ui.not_created")
            rlay.addWidget(label(size_txt, "mono", parent=right))

            open_b = button(tr("caches.ui.open"), "secondary", parent=right)
            open_b.setEnabled(area.exists)
            open_b.clicked.connect(lambda _=False, p=area.path: self._open_path(p))
            rlay.addWidget(open_b)

            if area.clearable:
                clr_b = button(tr("caches.ui.clear"), "destructive", parent=right)
                clr_b.setEnabled(area.exists and area.size > 0)
                clr_b.clicked.connect(lambda _=False, a=area: self._clear_area(a))
                rlay.addWidget(clr_b)

            desc = f"{area.path}  ({tr('caches.ui.file_count', count=area.files)})" if area.exists else str(area.path)
            areas_card.add_row(Row(tr(area.title_key), desc, right, parent=areas_card))
        self._areas_host.addWidget(areas_card)

        clear_layout(self._pipelines_host)
        pipe_card = RowsCard(tr("caches.ui.pipelines"), self)
        if not report.folders:
            pipe_card.add_row(Row(tr("caches.ui.no_pipelines"), "", None, parent=pipe_card))
        else:
            for folder in report.folders:
                right = QWidget()
                rlay = QHBoxLayout(right)
                rlay.setContentsMargins(0, 0, 0, 0)
                rlay.setSpacing(8)
                rlay.addWidget(label(f"{caches_mod.format_bytes(folder.size)} · {folder.files}", "mono", parent=right))
                if folder.active:
                    rlay.addWidget(Pill(tr("caches.ui.badge_active"), "ok", right))
                elif folder.protected:
                    rlay.addWidget(Pill(tr("caches.ui.badge_protected"), "info", right))
                else:
                    rlay.addWidget(Pill(tr("caches.ui.badge_prunable"), "warn", right))
                desc = tr(folder.reason) if folder.reason else str(folder.path)
                pipe_card.add_row(Row(folder.name, desc, right, parent=pipe_card))
        self._pipelines_host.addWidget(pipe_card)

    def _prune_candidates(self) -> None:
        report = self._report
        if report is None or not report.candidates:
            return
        names = ", ".join(f.name for f in report.candidates)
        if not confirm(
            self,
            tr("caches.ui.prune_confirm_title"),
            tr(
                "caches.ui.prune_confirm_body",
                count=len(report.candidates),
                amount=caches_mod.format_bytes(report.reclaimable),
                folders=names,
            ),
            confirm_text=tr("caches.ui.prune"),
            destructive=True,
        ):
            return
        try:
            reclaimed = self._caches.prune(report.candidates)
        except caches_mod.GameRunningError:
            self._toast(tr("caches.error.game_running"), "err")
            return
        except Exception as exc:  # noqa: BLE001
            self._toast(str(exc), "err")
            return
        self._toast(tr("caches.ui.pruned", amount=caches_mod.format_bytes(reclaimed)), "ok")
        self.refresh(sync=True)

    def _clear_area(self, area: caches_mod.CacheArea) -> None:
        if not confirm(
            self,
            tr("caches.ui.clear_confirm_title", area=tr(area.title_key)),
            tr(
                "caches.ui.clear_confirm_body",
                area=tr(area.title_key),
                path=str(area.path),
                amount=caches_mod.format_bytes(area.size),
            ),
            confirm_text=tr("caches.ui.clear"),
            destructive=True,
        ):
            return
        try:
            reclaimed = self._caches.clear(area.id)
        except caches_mod.GameRunningError:
            self._toast(tr("caches.error.game_running"), "err")
            return
        except Exception as exc:  # noqa: BLE001
            self._toast(str(exc), "err")
            return
        self._toast(tr("caches.ui.cleared", amount=caches_mod.format_bytes(reclaimed)), "ok")
        self.refresh(sync=True)

    def on_shown(self) -> None:
        self.refresh(sync=False)

    def retranslate(self) -> None:
        self._header.set_texts(tr("caches.title"), tr("caches.subtitle"))
        self._open_root_btn.setText(tr("caches.ui.open_root"))
        self._refresh_btn.setText(tr("caches.ui.refresh"))
        if self._report is not None:
            self._apply_report(self._report)


def create_page(services: Services, parent: QWidget | None = None) -> CachesPage:
    return CachesPage(services, parent)
