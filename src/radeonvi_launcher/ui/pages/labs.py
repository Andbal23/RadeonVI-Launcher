# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""PortWatch Labs: benchmarks, frame-time chart, evidence check & export (spec 4.7)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from radeonvi_launcher import PORTWATCH_LAB_URL
from radeonvi_launcher.core import labs as labs_mod
from radeonvi_launcher.core.services import Services
from radeonvi_launcher.core.types import CancelToken
from radeonvi_launcher.i18n import tr
from radeonvi_launcher.ui.widgets.base import button, label
from radeonvi_launcher.ui.widgets.card import Card, PageHeader
from radeonvi_launcher.ui.widgets.chart import LineChart, RefLine, Series
from radeonvi_launcher.ui.widgets.combo import Combo
from radeonvi_launcher.ui.widgets.pill import Pill
from radeonvi_launcher.ui.widgets.toggle import Toggle
from radeonvi_launcher.ui.workers import TaskRunner


def _labs_service(services: Services) -> labs_mod.LabsService:
    svc = services.get("labs")
    return svc if svc is not None else labs_mod.create_service(services)


def _fmt_ts(ts: float | None) -> str:
    if ts is None:
        return "—"
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return "—"


class LabsPage(QWidget):
    """Benchmark runner, run history, frame-time chart, and PortWatch evidence export."""

    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Page")
        self.services = services
        self._labs = _labs_service(services)
        self._shell: Any = None
        self._local_runner: TaskRunner | None = None
        self._bench_cancel: CancelToken | None = None
        self._runs: list[dict[str, Any]] = []
        self._selected_run: dict[str, Any] | None = None
        self._metric_cards: list[tuple[QLabel, QLabel]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(16)

        self._header = PageHeader(tr("labs.title"), tr("labs.subtitle", url=PORTWATCH_LAB_URL), self)
        self._open_lab_btn = button(tr("labs.ui.open_lab"), "secondary", parent=self)
        self._open_lab_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(PORTWATCH_LAB_URL)))
        self._header.actions.addWidget(self._open_lab_btn)
        root.addWidget(self._header)

        # Benchmark card
        self._bench_card = Card("", self, padding=(14, 18), spacing=10)

        brow1 = QHBoxLayout()
        brow1.setSpacing(12)
        self._preset_lbl = label(tr("labs.ui.preset"), "caption", parent=self._bench_card)
        brow1.addWidget(self._preset_lbl)

        self._preset = Combo(
            [(p.id, tr(p.title_key)) for p in self._labs.presets()],
            self._bench_card,
        )
        self._preset.set_value(labs_mod.DEFAULT_LAB_PRESET)
        self._preset.currentIndexChanged.connect(self._on_preset_changed)
        brow1.addWidget(self._preset, 1)

        self._fps_lbl = label(tr("labs.ui.fps_cap"), "caption", parent=self._bench_card)
        brow1.addWidget(self._fps_lbl)
        self._fps_cap = QSpinBox(self._bench_card)
        self._fps_cap.setRange(1, 1000)
        self._fps_cap.setValue(labs_mod.DEFAULT_FPS_CAP)
        brow1.addWidget(self._fps_cap)
        self._bench_card.body.addLayout(brow1)

        brow2 = QHBoxLayout()
        brow2.setSpacing(14)
        self._shots_lbl = label(tr("labs.ui.capture_shots"), "caption", parent=self._bench_card)
        self._shots = Toggle(True, self._bench_card)
        brow2.addWidget(self._shots_lbl)
        brow2.addWidget(self._shots)

        self._ev_lbl = label(tr("labs.ui.portwatch_evidence"), "caption", parent=self._bench_card)
        self._evidence = Toggle(True, self._bench_card)
        self._evidence.toggled.connect(self._update_estimate)
        brow2.addWidget(self._ev_lbl)
        brow2.addWidget(self._evidence)

        self._rec_lbl = label(tr("labs.ui.record"), "caption", parent=self._bench_card)
        self._record = Toggle(True, self._bench_card)
        brow2.addWidget(self._rec_lbl)
        brow2.addWidget(self._record)

        brow2.addStretch(1)
        self._estimate_lbl = label("", "mono", parent=self._bench_card)
        brow2.addWidget(self._estimate_lbl)
        self._bench_card.body.addLayout(brow2)

        brow3 = QHBoxLayout()
        brow3.setSpacing(8)
        self._start_btn = button(tr("labs.ui.start_bench"), "primary", parent=self._bench_card)
        self._start_btn.clicked.connect(self._start_bench)
        brow3.addWidget(self._start_btn)

        self._ab_btn = button(tr("labs.ui.ab_fsr"), "secondary", parent=self._bench_card)
        self._ab_btn.clicked.connect(self._start_ab_fsr)
        brow3.addWidget(self._ab_btn)

        self._abort_btn = button(tr("labs.ui.abort_bench"), "destructive", parent=self._bench_card)
        self._abort_btn.setEnabled(False)
        self._abort_btn.clicked.connect(self._abort_bench)
        brow3.addWidget(self._abort_btn)

        self._bench_status = label("", "caption", wrap=True, parent=self._bench_card)
        brow3.addWidget(self._bench_status, 1)

        self._refresh_btn = button(tr("labs.ui.refresh"), "secondary", parent=self._bench_card)
        self._refresh_btn.clicked.connect(self.refresh)
        brow3.addWidget(self._refresh_btn)
        self._bench_card.body.addLayout(brow3)
        root.addWidget(self._bench_card)

        # Master / detail history
        split = QSplitter(Qt.Orientation.Horizontal, self)
        left_wrap = QWidget(split)
        lbox = QVBoxLayout(left_wrap)
        lbox.setContentsMargins(0, 0, 8, 0)
        lbox.setSpacing(8)
        self._runs_heading = label(tr("labs.ui.history"), "caption", parent=left_wrap)
        lbox.addWidget(self._runs_heading)
        self._run_list = QListWidget(left_wrap)
        self._run_list.setMinimumWidth(260)
        self._run_list.currentRowChanged.connect(self._on_run_selected)
        lbox.addWidget(self._run_list, 1)
        self._milestones_lbl = label("", "caption", wrap=True, parent=left_wrap)
        lbox.addWidget(self._milestones_lbl)

        self._detail_card = Card("", split, padding=(16, 18), spacing=12)

        dtop = QHBoxLayout()
        dtop.setSpacing(10)
        self._detail_title = label(tr("labs.ui.select_run"), "section", parent=self._detail_card)
        dtop.addWidget(self._detail_title, 1)
        self._pw_pill = Pill(tr("labs.ui.pw_unknown"), "muted", self._detail_card)
        dtop.addWidget(self._pw_pill)
        self._detail_card.body.addLayout(dtop)

        self._detail_meta = label("", "mono", wrap=True, parent=self._detail_card)
        self._detail_card.body.addWidget(self._detail_meta)

        metrics_row = QHBoxLayout()
        metrics_row.setSpacing(10)
        for key in ("labs.ui.metric_avg", "labs.ui.metric_p1", "labs.ui.metric_p01", "labs.ui.metric_frames"):
            box = Card("", self._detail_card, padding=(8, 12), spacing=2)
            cap = label(tr(key), "caption", parent=box)
            val = label("—", "mono", parent=box)
            box.add(cap)
            box.add(val)
            metrics_row.addWidget(box, 1)
            self._metric_cards.append((cap, val))
        self._detail_card.body.addLayout(metrics_row)

        self._chart = LineChart(self._detail_card, y_label="FPS", x_label="s", y_min=0.0)
        self._chart.setMinimumHeight(200)
        self._chart.set_empty_text(tr("labs.ui.no_frames"))
        self._detail_card.add(self._chart)

        self._issues_lbl = label("", "caption", wrap=True, parent=self._detail_card)
        self._detail_card.add(self._issues_lbl)

        self._shots_row = QHBoxLayout()
        self._shots_row.setSpacing(8)
        self._detail_card.body.addLayout(self._shots_row)

        act_row = QHBoxLayout()
        act_row.setSpacing(8)
        self._export_btn = button(tr("labs.ui.export_zip"), "primary", parent=self._detail_card)
        self._export_btn.clicked.connect(self._export_zip)
        act_row.addWidget(self._export_btn)

        self._copy_md_btn = button(tr("labs.ui.copy_md"), "secondary", parent=self._detail_card)
        self._copy_md_btn.clicked.connect(self._copy_markdown)
        act_row.addWidget(self._copy_md_btn)

        self._upload_btn = button(tr("labs.ui.upload"), "secondary", parent=self._detail_card)
        self._upload_btn.clicked.connect(self._upload_run)
        act_row.addWidget(self._upload_btn)
        act_row.addStretch(1)
        self._detail_card.body.addLayout(act_row)

        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        root.addWidget(split, 1)

        self._on_preset_changed()
        self.refresh()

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

    def _on_preset_changed(self) -> None:
        pid = str(self._preset.value() or labs_mod.DEFAULT_LAB_PRESET)
        preset = labs_mod.LAB_PRESETS.get(pid)
        pw_ok = bool(preset and preset.portwatch)
        self._evidence.setEnabled(pw_ok)
        if not pw_ok:
            self._evidence.setChecked(False)
        self._update_estimate()

    def _update_estimate(self) -> None:
        pid = str(self._preset.value() or labs_mod.DEFAULT_LAB_PRESET)
        measured, total = labs_mod.estimate_duration_secs(
            pid,
            portwatch_evidence=self._evidence.isEnabled() and self._evidence.isChecked(),
        )
        self._estimate_lbl.setText(tr("labs.ui.estimate", measured=measured, total=total))

    def _set_bench_busy(self, busy: bool) -> None:
        self._start_btn.setEnabled(not busy)
        self._ab_btn.setEnabled(not busy)
        self._abort_btn.setEnabled(busy)

    def _start_bench(self) -> None:
        pid = str(self._preset.value() or labs_mod.DEFAULT_LAB_PRESET)
        ev = self._evidence.isEnabled() and self._evidence.isChecked()
        shots = self._shots.isChecked()
        rec = self._record.isChecked()
        cap = int(self._fps_cap.value())
        try:
            spec = self._labs.build_bench(
                pid,
                record=rec,
                capture_screenshots=shots,
                portwatch_evidence=ev,
                fps_cap=cap,
            )
        except Exception as exc:  # noqa: BLE001
            msg = exc.message() if hasattr(exc, "message") else str(exc)
            self._bench_status.setText(msg)
            self._toast(msg, "err")
            return

        if pid == "portwatch-rt":
            env = dict(spec.env)
            env.pop("RADEONVI_UPSCALER_SCALE", None)
            ov = dict(spec.env_overlay)
            ov.pop("RADEONVI_UPSCALER_SCALE", None)
            spec = replace(spec, env=env, env_overlay=ov)

        cancel = CancelToken()
        self._bench_cancel = cancel
        self._set_bench_busy(True)
        self._bench_status.setText(tr("labs.bench.stage.starting"))

        def job(emit: Any, _c: Any) -> int:
            return self._labs.run_bench(spec, emit=emit, cancel=cancel)

        def done(code: int) -> None:
            self._bench_cancel = None
            self._set_bench_busy(False)
            self.refresh()
            if code == 0 and not cancel.cancelled:
                self._bench_status.setText(tr("labs.ui.bench_done"))
                self._toast(tr("labs.ui.bench_done"), "ok")
            elif cancel.cancelled:
                self._bench_status.setText(tr("labs.bench.cancelled"))
            else:
                self._bench_status.setText(tr("labs.bench.failed"))
                self._toast(tr("labs.bench.failed"), "err")

        def failed(exc: BaseException) -> None:
            self._bench_cancel = None
            self._set_bench_busy(False)
            msg = exc.message() if hasattr(exc, "message") else str(exc)
            self._bench_status.setText(msg)
            self._toast(msg, "err")

        self._runner().submit(job, name="labs_bench", on_done=done, on_error=failed)

    def _start_ab_fsr(self) -> None:
        """Run baseline FSR 3.1 (LARP_FSR4=off) vs FSR 4 (LARP_FSR4=auto) back-to-back."""
        pid = str(self._preset.value() or labs_mod.DEFAULT_LAB_PRESET)
        cap = int(self._fps_cap.value())
        try:
            spec_off = self._labs.build_bench(pid, record=True, capture_screenshots=False, portwatch_evidence=False, fps_cap=cap)
            spec_on = self._labs.build_bench(pid, record=True, capture_screenshots=False, portwatch_evidence=False, fps_cap=cap)
        except Exception as exc:  # noqa: BLE001
            msg = exc.message() if hasattr(exc, "message") else str(exc)
            self._bench_status.setText(msg)
            self._toast(msg, "err")
            return

        env_off = dict(spec_off.env)
        env_off["LARP_FSR4"] = "off"
        env_on = dict(spec_on.env)
        env_on["LARP_FSR4"] = "auto"
        ov_off = dict(spec_off.env_overlay)
        ov_on = dict(spec_on.env_overlay)
        if pid == "portwatch-rt":
            env_off.pop("RADEONVI_UPSCALER_SCALE", None)
            env_on.pop("RADEONVI_UPSCALER_SCALE", None)
            ov_off.pop("RADEONVI_UPSCALER_SCALE", None)
            ov_on.pop("RADEONVI_UPSCALER_SCALE", None)
        spec_off = replace(spec_off, env=env_off, env_overlay=ov_off)
        spec_on = replace(spec_on, env=env_on, env_overlay=ov_on)

        if pid == "portwatch-rt":
            env = dict(spec.env)
            env.pop("RADEONVI_UPSCALER_SCALE", None)
            ov = dict(spec.env_overlay)
            ov.pop("RADEONVI_UPSCALER_SCALE", None)
            spec = replace(spec, env=env, env_overlay=ov)

        cancel = CancelToken()
        self._bench_cancel = cancel
        self._set_bench_busy(True)
        self._bench_status.setText(tr("labs.ui.ab_running"))

        def job(emit: Any, _c: Any) -> tuple[int, int]:
            c1 = self._labs.run_bench(spec_off, emit=emit, cancel=cancel)
            if c1 != 0 or cancel.cancelled:
                return c1, -1
            c2 = self._labs.run_bench(spec_on, emit=emit, cancel=cancel)
            return c1, c2

        def done(res: tuple[int, int]) -> None:
            self._bench_cancel = None
            self._set_bench_busy(False)
            self.refresh()
            c1, c2 = res
            if c1 == 0 and c2 == 0 and not cancel.cancelled:
                self._bench_status.setText(tr("labs.ui.ab_done"))
                self._toast(tr("labs.ui.ab_done"), "ok")
            elif cancel.cancelled:
                self._bench_status.setText(tr("labs.bench.cancelled"))
            else:
                self._bench_status.setText(tr("labs.bench.failed"))

        def failed(exc: BaseException) -> None:
            self._bench_cancel = None
            self._set_bench_busy(False)
            msg = exc.message() if hasattr(exc, "message") else str(exc)
            self._bench_status.setText(msg)
            self._toast(msg, "err")

        self._runner().submit(job, name="labs_ab_fsr", on_done=done, on_error=failed)

    def _abort_bench(self) -> None:
        if self._bench_cancel is not None:
            self._bench_cancel.cancel()
        self._labs.abort()

    def refresh(self) -> None:
        self._runs = self._labs.runs()
        self._run_list.clear()
        for r in self._runs:
            s = labs_mod.summarize(r)
            fps = f"{s.avg_fps:.1f} FPS" if s.avg_fps is not None else "—"
            p1 = f"1% {s.p1_low_fps:.1f}" if s.p1_low_fps is not None else ""
            stamp = _fmt_ts(s.started_at)
            label_txt = f"{stamp}  ·  {s.preset}\n{fps}  {p1}".strip()
            self._run_list.addItem(QListWidgetItem(label_txt))
        if self._runs:
            self._run_list.setCurrentRow(0)
        else:
            self._show_run(None)

        ms = self._labs.milestones()
        if ms:
            self._milestones_lbl.setText(tr("labs.ui.milestones", count=len(ms)))
        else:
            self._milestones_lbl.setText(tr("labs.ui.no_runs"))

    def _on_run_selected(self, row: int) -> None:
        if 0 <= row < len(self._runs):
            self._show_run(self._runs[row])
        else:
            self._show_run(None)

    def _clear_shots(self) -> None:
        while self._shots_row.count():
            it = self._shots_row.takeAt(0)
            if it and it.widget():
                it.widget().deleteLater()

    def _show_run(self, run: dict[str, Any] | None) -> None:
        self._selected_run = run
        self._clear_shots()
        has = run is not None
        self._export_btn.setEnabled(has)
        self._copy_md_btn.setEnabled(has)
        self._upload_btn.setEnabled(has)

        if run is None:
            self._detail_title.setText(tr("labs.ui.select_run"))
            self._detail_meta.setText("")
            self._pw_pill.set(tr("labs.ui.pw_unknown"), "muted")
            for _c, val in self._metric_cards:
                val.setText("—")
            self._chart.clear()
            self._issues_lbl.setText("")
            return

        s = labs_mod.summarize(run)
        self._detail_title.setText(f"{s.id or s.preset} ({_fmt_ts(s.started_at)})")
        rt = labs_mod.rt_mode(run) or "?"
        self._detail_meta.setText(
            f"{s.resolution or '?'}  ·  {s.display or '?'}  ·  {s.upscaler or '?'}  ·  FG: {s.frame_gen or 'Off'}  ·  RT: {rt}"
        )

        frames = self._labs.frames(run)
        check = self._labs.check(run)
        stats = check.stats or {}
        avg_v = stats.get("avg", s.avg_fps)
        p1_v = stats.get("p1", s.p1_low_fps)
        p01_v = stats.get("p01", s.p01_low_fps)
        fcnt = stats.get("frames")

        self._metric_cards[0][1].setText(f"{avg_v:.1f}" if isinstance(avg_v, (int, float)) else "—")
        self._metric_cards[1][1].setText(f"{p1_v:.1f}" if isinstance(p1_v, (int, float)) else "—")
        self._metric_cards[2][1].setText(f"{p01_v:.1f}" if isinstance(p01_v, (int, float)) else "—")
        self._metric_cards[3][1].setText(str(fcnt) if fcnt is not None else "—")

        if check.full_weight:
            self._pw_pill.set(tr("labs.ui.pw_full"), "ok")
        elif check.ok:
            self._pw_pill.set(tr("labs.ui.pw_valid"), "warn")
        else:
            self._pw_pill.set(tr("labs.ui.pw_invalid"), "err")

        if check.issues:
            self._issues_lbl.setText("\n".join(f"• {tr(i.key, **dict(i.args))}" for i in check.issues))
        else:
            self._issues_lbl.setText(tr("labs.ui.pw_clean"))

        if frames is not None and frames.times_ms:
            xs: list[float] = []
            ys: list[float] = []
            t = 0.0
            for ms in frames.times_ms:
                t += ms / 1000.0
                if ms > 0:
                    xs.append(t)
                    ys.append(1000.0 / ms)
            self._chart.set_series([Series("FPS", xs, ys, color="brand.red", fill=True)])
            refs: list[RefLine] = []
            if isinstance(avg_v, (int, float)):
                refs.append(RefLine(float(avg_v), f"Avg {avg_v:.1f}", color="status.ok"))
            if isinstance(p1_v, (int, float)):
                refs.append(RefLine(float(p1_v), f"1% {p1_v:.1f}", color="status.warn"))
            self._chart.set_reference_lines(refs)
        else:
            self._chart.clear()

        att = run.get("attachments") or {}
        for p in list(att.get("screenshots") or [])[:4]:
            path = Path(str(p))
            if path.is_file():
                pm = QPixmap(str(path))
                if not pm.isNull():
                    lbl = QLabel(self._detail_card)
                    lbl.setPixmap(pm.scaled(160, 90, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
                    lbl.setToolTip(path.name)
                    self._shots_row.addWidget(lbl)
        self._shots_row.addStretch(1)

    def _export_zip(self) -> None:
        if self._selected_run is None:
            return
        try:
            res = self._labs.export(self._selected_run)
        except Exception as exc:  # noqa: BLE001
            self._toast(str(exc), "err")
            return
        self._toast(tr("labs.ui.exported", path=str(res.path)), "ok")

    def _copy_markdown(self) -> None:
        if self._selected_run is None:
            return
        md = self._labs.markdown(self._selected_run)
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(md)
        self._toast(tr("labs.ui.copied_md"), "info")

    def _upload_run(self) -> None:
        if self._selected_run is None:
            return
        run = self._selected_run

        def job(_emit: Any, _cancel: Any) -> int:
            return self._labs.upload(run)

        def done(status: int) -> None:
            self._toast(tr("labs.ui.uploaded", status=status), "ok")

        def failed(exc: BaseException) -> None:
            msg = exc.message() if hasattr(exc, "message") else str(exc)
            self._toast(msg, "err")

        self._runner().submit(job, name="labs_upload", on_done=done, on_error=failed)

    def on_shown(self) -> None:
        self.refresh()

    def retranslate(self) -> None:
        self._preset.set_items([(p.id, tr(p.title_key)) for p in self._labs.presets()])
        self._header.set_texts(tr("labs.title"), tr("labs.subtitle", url=PORTWATCH_LAB_URL))
        self._open_lab_btn.setText(tr("labs.ui.open_lab"))
        self._preset_lbl.setText(tr("labs.ui.preset"))
        self._fps_lbl.setText(tr("labs.ui.fps_cap"))
        self._shots_lbl.setText(tr("labs.ui.capture_shots"))
        self._ev_lbl.setText(tr("labs.ui.portwatch_evidence"))
        self._rec_lbl.setText(tr("labs.ui.record"))
        self._start_btn.setText(tr("labs.ui.start_bench"))
        self._ab_btn.setText(tr("labs.ui.ab_fsr"))
        self._abort_btn.setText(tr("labs.ui.abort_bench"))
        self._refresh_btn.setText(tr("labs.ui.refresh"))
        self._runs_heading.setText(tr("labs.ui.history"))
        self._export_btn.setText(tr("labs.ui.export_zip"))
        self._copy_md_btn.setText(tr("labs.ui.copy_md"))
        self._upload_btn.setText(tr("labs.ui.upload"))
        keys = ("labs.ui.metric_avg", "labs.ui.metric_p1", "labs.ui.metric_p01", "labs.ui.metric_frames")
        for idx, k in enumerate(keys):
            self._metric_cards[idx][0].setText(tr(k))
        self._chart.set_empty_text(tr("labs.ui.no_frames"))
        self._update_estimate()
        self._show_run(self._selected_run)


def create_page(services: Services, parent: QWidget | None = None) -> LabsPage:
    return LabsPage(services, parent)
