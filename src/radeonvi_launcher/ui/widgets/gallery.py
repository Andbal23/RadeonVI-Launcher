# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""``--widget-gallery``: every Ember widget in one scrollable debug window.

Debug tool for designers and page owners; its demo strings are English
only on purpose (not part of the translated UI).
"""

from __future__ import annotations

import math
import random

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QMainWindow,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from radeonvi_launcher.core.types import CheckStatus
from radeonvi_launcher.ui import icons, theme
from radeonvi_launcher.ui.widgets.backdrop import Backdrop
from radeonvi_launcher.ui.widgets.banner import Banner, BannerArea
from radeonvi_launcher.ui.widgets.base import button, label
from radeonvi_launcher.ui.widgets.card import Card, PageHeader
from radeonvi_launcher.ui.widgets.chart import LineChart, RefLine, Series
from radeonvi_launcher.ui.widgets.chips import Chip, ChipRow, KeyTag
from radeonvi_launcher.ui.widgets.combo import Combo
from radeonvi_launcher.ui.widgets.dialog import CommandPreview, Dialog
from radeonvi_launcher.ui.widgets.logview import LogView
from radeonvi_launcher.ui.widgets.models import BannerQueue, BannerSpec, PlayVisual, low_fps
from radeonvi_launcher.ui.widgets.pill import Dot, Pill
from radeonvi_launcher.ui.widgets.playbutton import PlayButton
from radeonvi_launcher.ui.widgets.progress import ProgressBar, ProgressField, ProgressLine, Spinner
from radeonvi_launcher.ui.widgets.ring import EmblemRing, ProgressRing
from radeonvi_launcher.ui.widgets.rows import Row, RowsCard
from radeonvi_launcher.ui.widgets.searchbox import SearchBox
from radeonvi_launcher.ui.widgets.segmented import Segmented
from radeonvi_launcher.ui.widgets.slider import SliderField
from radeonvi_launcher.ui.widgets.toast import ToastHost
from radeonvi_launcher.ui.widgets.toggle import Toggle
from radeonvi_launcher.ui.widgets.unsavedbar import UnsavedBar

SAMPLE_LOG = (
    "[radeonvi] launcher 0.1.0 starting run-linux.sh --4k --hdr --log play.log",
    "info: proton: GE-Proton11-17 (files/bin/wine)",
    "info: vkd3d-proton 2.14.1 from VKD3D_DLL_DIR",
    "fixme:d3d12: unhandled feature level 0xc200",
    "warn: shader cache cold, compiling 4113 pipelines",
    "perf: avg 72.4 fps, 1% low 58.1 fps, frametime 13.8 ms",
    "err: host device: no D3D12 device 0x80004002",
    "info: present mode FIFO, HDR10 PQ, paper white 200 nits",
)


def fps_series(n: int = 1800, seed: int = 7) -> tuple[list[float], list[float], list[float]]:
    """Deterministic synthetic benchmark: (t seconds, fps, frametime ms)."""
    rnd = random.Random(seed)
    t, fps, ft = [], [], []
    for i in range(n):
        x = i / 30.0
        base = 74 + 6 * math.sin(x / 9) - 4 * math.sin(x / 2.3)
        if rnd.random() < 0.01:
            base -= 25 * rnd.random()
        v = max(20.0, base + rnd.gauss(0, 1.8))
        t.append(x)
        fps.append(v)
        ft.append(1000.0 / v)
    return t, fps, ft


class WidgetGallery(QMainWindow):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("RadeonVI Ember: widget gallery")
        self.setWindowIcon(icons.app_icon())
        self.resize(1280, 900)
        area = QScrollArea(self)
        area.setWidgetResizable(True)
        root = QWidget()
        root.setObjectName("AppRoot")
        area.setWidget(root)
        self.setCentralWidget(area)
        v = QVBoxLayout(root)
        v.setContentsMargins(32, 28, 32, 32)
        v.setSpacing(20)
        v.addWidget(PageHeader("Widget gallery", "Every RadeonVI Ember widget with its states. Colours come "
                               "only from ui/theme.py tokens.", eyebrow="Design system"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(18)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        v.addLayout(grid)
        cards = [
            self._typography(), self._buttons(),
            self._pills(), self._controls(),
            self._rows(), self._feedback(),
            self._play(), self._progress(),
        ]
        for i, c in enumerate(cards):
            grid.addWidget(c, i // 2, i % 2)
        v.addWidget(self._chart())
        bottom = QHBoxLayout()
        bottom.setSpacing(18)
        bottom.addWidget(self._log(), 1)
        bottom.addWidget(self._backdrop(), 1)
        v.addLayout(bottom)
        v.addStretch(1)
        self.toasts = ToastHost(root)

    # ------------------------------------------------------------ cards
    def _typography(self) -> Card:
        c = Card("Typography", eyebrow="Archivo · JetBrains Mono", icon="file-text")
        title = label("RadeonVI", "display", parent=c)
        title.setStyleSheet('font-family: "Archivo Expanded"; font-size: 40px; font-weight: 800;')
        c.add(title)
        for role, text in (("title", "Page title 24/700"), ("section", "Section title 15/650"),
                           ("eyebrowAccent", "Eyebrow accent"), ("eyebrow", "Eyebrow 11/700"),
                           ("body", "Body 13.5 — Árvíztűrő tükörfúrógép"),
                           ("desc", "Description 12.5 in fg.secondary for one-line tradeoffs."),
                           ("caption", "Caption 11.5 in fg.muted"),
                           ("mono", "Mono 12 · LARP_HEAP_DIRECT=1 · 0x80004002")):
            c.add(label(text, role, parent=c))
        return c

    def _buttons(self) -> Card:
        c = Card("Buttons", eyebrow="34 px · radius 6", icon="square")
        r1 = QHBoxLayout()
        for text, variant, ic in (("Primary", "primary", "download"), ("Secondary", "secondary", "refresh-cw"),
                                  ("Ghost", "ghost", "folder-open"), ("Destructive", "destructive", "trash-2")):
            r1.addWidget(button(text, variant, icon=ic, parent=c))
        r1.addStretch(1)
        c.body.addLayout(r1)
        r2 = QHBoxLayout()
        r2.addWidget(button("Primary", "primary", parent=c))
        r2.addWidget(button("Secondary", "secondary", parent=c))
        dis = button("Disabled", "primary", parent=c)
        dis.setEnabled(False)
        r2.addWidget(dis)
        dis2 = button("Disabled", "secondary", icon="x", parent=c)
        dis2.setEnabled(False)
        r2.addWidget(dis2)
        r2.addWidget(button("Link button", "link", icon="arrow-up-right", parent=c))
        r2.addStretch(1)
        c.body.addLayout(r2)
        c.add(label("Command preview (root actions)", "eyebrow", parent=c))
        c.add(CommandPreview("pkexec modprobe ntsync && echo ntsync | pkexec tee /etc/modules-load.d/ntsync.conf", c))
        return c

    def _pills(self) -> Card:
        c = Card("Pills, chips and tags", eyebrow="status at 14 % alpha", icon="badge-check")
        r = QHBoxLayout()
        r.setSpacing(6)
        for st, text in ((CheckStatus.READY, "Ready"), (CheckStatus.NEEDS_ACTION, "Needs action"),
                         (CheckStatus.CHECKING, "Checking"), (CheckStatus.OPTIONAL, "Optional"),
                         (CheckStatus.UNSUPPORTED, "Unsupported"), (CheckStatus.ERROR, "Error")):
            p = Pill(text, st.value, c)
            r.addWidget(p)
        r.addStretch(1)
        c.body.addLayout(r)
        r2 = QHBoxLayout()
        r2.setSpacing(6)
        for text, tone in (("Recommended for your GPU", "info"), ("Re-warms shaders", "warn"),
                           ("Restart game", "muted"), ("Experimental", "warn"), ("RT", "accent")):
            r2.addWidget(Chip(text, tone, c))
        r2.addWidget(KeyTag("LARP_HDR", c))
        r2.addStretch(1)
        c.body.addLayout(r2)
        c.add(ChipRow(["4K", "HDR10", "FSR Quality", "60 FPS", "Gamescope"], "plain", c))
        r3 = QHBoxLayout()
        r3.setSpacing(14)
        for st in ("ok", "warn", "err", "info", "muted"):
            r3.addWidget(Dot(st, 8, c, halo=True))
            r3.addWidget(label(st, "caption", parent=c))
        r3.addStretch(1)
        c.body.addLayout(r3)
        return c

    def _controls(self) -> Card:
        c = Card("Controls", eyebrow="toggle · segmented · combo · slider", icon="sliders-horizontal")
        seg = Segmented([("graphics", "Graphics"), ("display", "Display & HDR"), ("perf", "Performance"),
                         ("adv", "Advanced")], c)
        c.add(seg)
        r = QHBoxLayout()
        r.setSpacing(14)
        r.addWidget(Toggle(True, c))
        r.addWidget(Toggle(False, c))
        t3 = Toggle(True, c)
        t3.setEnabled(False)
        r.addWidget(t3)
        combo = Combo([("fsr", "FSR 3.1", "AMD upscaler, best on RDNA"), ("xess", "XeSS",
                       "Intel upscaler, DP4a path"), ("off", "Off", "Native resolution")], c)
        r.addWidget(combo)
        r.addStretch(1)
        c.body.addLayout(r)
        c.add(SliderField(80, 500, 200, c, step=10, fmt=lambda v: f"{v} nits"))
        c.add(SearchBox("Search settings (Ctrl+F)", c))
        bad = QLineEdit("LARP_CARD_BUDGET_MB=lots", c)
        bad.setProperty("invalid", True)
        c.add(bad)
        return c

    def _rows(self) -> Card:
        c = Card("Rows", eyebrow="settings + readiness", icon="list-checks", padding=(16, 16))
        rc = RowsCard("Performance", c)
        rc.add_row(Row("ReBAR-fed heap", "Feeds upload heaps from VRAM. Faster on ReBAR systems.",
                       Toggle(True), chips=[("Experimental", "warn")], key="LARP_HEAP_DIRECT"))
        rc.add_row(Row("Texture sharpness", "Mip bias for distant textures.",
                       Combo([("auto-soft", "Auto (soft)"), ("auto", "Auto"), ("off", "Off")]),
                       chips=[("Recommended for your GPU", "info")]))
        c.add(rc)
        rd = RowsCard("Required", c)
        r1 = Row("vkd3d-proton", "Stock GE-Proton ships Wine's builtin d3d12, which cannot create a "
                 "D3D12 device (0x80004002).", button("Download 2.14.1", "primary", icon="download"),
                 leading=Pill("Needs action", "needs_action"), value="GE-Proton11-17 · Wine builtin DLL",
                 expandable=True)
        r1.details.addWidget(label("Why this matters: the engine needs vkd3d-proton's d3d12core. "
                                   "The launcher installs a pinned build and sets VKD3D_DLL_DIR.",
                                   "desc", wrap=True))
        rd.add_row(r1)
        rd.add_row(Row("Proton", "GE-Proton found in Steam compatibility tools.", None,
                       leading=Pill("Ready", "ready"), value="GE-Proton11-17 · ~/.steam/root/compatibilitytools.d"))
        c.add(rd)
        return c

    def _feedback(self) -> Card:
        c = Card("Banners, toasts, dialogs", eyebrow="one banner at a time", icon="bell")
        for lvl, title, text in (("err", "The last session ended unexpectedly", "Exit code 3. Create a report."),
                                 ("warn", "2 required items need attention", "The game cannot start yet."),
                                 ("info", "Launcher 0.1.1 is available", "Your settings are kept."),
                                 ("ok", "All checks passed", "")):
            c.add(Banner(BannerSpec(lvl, "info", lvl, title, text, "Action" if lvl != "ok" else "", "x"), c))
        q = BannerQueue()
        q.push(BannerSpec("e", "engine_update", "info", "Engine v0.3.0 is available", "", "View", "x"))
        q.push(BannerSpec("c", "crash", "err", "Crash wins the slot (priority 1)", "", "Report", "x"))
        q.push(BannerSpec("r", "recommendations", "info", "Recommended settings", "", "Review", "x"))
        c.add(label("BannerArea (priority queue + N more)", "eyebrow", parent=c))
        c.add(BannerArea(q, c))
        r = QHBoxLayout()
        b1 = button("Show toast", "secondary", icon="bell", parent=c)
        b1.clicked.connect(lambda: self.toasts.show("Saves backed up to save-backups/2026-12-12.zip", "ok",
                                                    action_text="Open"))
        b2 = button("Confirm dialog", "secondary", icon="shield-check", parent=c)
        b2.clicked.connect(lambda: Dialog("Load the ntsync module?", "Runs as root through pkexec. "
                                          "The module is also listed for the next boot.", self,
                                          icon="shield-check", level="warn",
                                          command="pkexec modprobe ntsync",
                                          buttons=(("secondary", "Cancel"), ("primary", "Run with pkexec"))).exec())
        r.addWidget(b1)
        r.addWidget(b2)
        r.addStretch(1)
        c.body.addLayout(r)
        ub = UnsavedBar(c)
        ub.set_count(3)
        c.add(ub)
        return c

    def _play(self) -> Card:
        c = Card("PLAY button", eyebrow="morph 260 ms OutCubic", icon="play")
        g = QGridLayout()
        g.setSpacing(4)
        states = ((PlayVisual.PLAY, True), (PlayVisual.FIX_AND_PLAY, True), (PlayVisual.STARTING, False),
                  (PlayVisual.STOP, True), (PlayVisual.STOPPING, False), (PlayVisual.PLAY, False))
        for i, (vis, en) in enumerate(states):
            b = PlayButton(c)
            b.set_visual(vis, enabled=en)
            g.addWidget(b, i // 2, i % 2, Qt.AlignmentFlag.AlignLeft)
        c.body.addLayout(g)
        live = PlayButton(c)
        live.activated.connect(lambda v: live.set_visual(
            PlayVisual.STOP if v is PlayVisual.PLAY else PlayVisual.PLAY))
        r = QHBoxLayout()
        r.addWidget(label("Click to morph:", "caption", parent=c))
        r.addWidget(live)
        r.addStretch(1)
        c.body.addLayout(r)
        return c

    def _progress(self) -> Card:
        c = Card("Progress", eyebrow="indeterminate sweep 1.3 s", icon="loader-circle")
        line = ProgressLine(c)
        line.set_progress(None, True)
        c.add(line)
        line2 = ProgressLine(c)
        line2.set_progress(0.62, True)
        c.add(line2)
        pf = ProgressField(c)
        pf.set_fraction(0.47)
        c.add(pf)
        pb = ProgressBar(c)
        pb.set_fraction(None)
        c.add(pb)
        r = QHBoxLayout()
        r.setSpacing(18)
        ring = ProgressRing(76, c)
        ring.set_value(10, 13, "ready")
        r.addWidget(ring)
        ring2 = ProgressRing(76, c)
        ring2.set_value(13, 13, "ready")
        r.addWidget(ring2)
        r.addWidget(EmblemRing(84, c))
        r.addWidget(Spinner(20, c))
        r.addWidget(Spinner(20, c, color="brand.red"))
        r.addStretch(1)
        c.body.addLayout(r)
        return c

    def _chart(self) -> Card:
        c = Card("Chart", eyebrow="PortWatch run · FPS over time", icon="chart-line")
        t, fps, ft = fps_series()
        chart = LineChart(c, y_label="FPS")
        chart.setMinimumHeight(240)
        chart.set_series([Series("FPS", t, fps, "brand.red")])
        low = low_fps(ft, 1.0)
        chart.set_reference_lines([RefLine(60, "60 FPS target", "info"), RefLine(low, f"1% low {low:.1f}", "warn")])
        chart.set_formatters(x_fmt=lambda v: f"{v:g}s", y_fmt=lambda v: f"{v:g}")
        c.add(chart)
        return c

    def _log(self) -> Card:
        c = Card("Log view", eyebrow="coloured · gutter · 20k cap", icon="terminal")
        lv = LogView(c)
        lv.setMinimumHeight(200)
        lv.append_lines(SAMPLE_LOG)
        c.add(lv)
        return c

    def _backdrop(self) -> Card:
        c = Card("Backdrop", eyebrow="fallback art · hero scrims", icon="image")
        bd = Backdrop(c)
        bd.setMinimumHeight(200)
        bd.set_mode("hero", animate=False)
        c.add(bd)
        return c


def tokens_swatch_text() -> str:
    """Debug helper: ``name value`` lines for every token."""
    return "\n".join(f"{k:18s} {v}" for k, v in theme.TOKENS.items())


__all__ = ["SAMPLE_LOG", "WidgetGallery", "fps_series", "tokens_swatch_text"]
