# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Play (home) page, spec 4.1.

Bottom-left hero over the backdrop (eyebrow, title, readiness sentence,
chips, quick actions) and a 360 px right column with the Last session,
What's new and Quick launch cards. PLAY itself lives in the shell's dock.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from radeonvi_launcher.core.services import Services
from radeonvi_launcher.core.types import EngineInfo, EngineMode, ProcessState
from radeonvi_launcher.i18n import tr
from radeonvi_launcher.ui import icons, theme
from radeonvi_launcher.ui.widgets.base import button, display_font, label
from radeonvi_launcher.ui.widgets.card import Card
from radeonvi_launcher.ui.widgets.chips import ChipRow
from radeonvi_launcher.ui.widgets.models import (
    DEFAULT_PRESET,
    PRESETS,
    ReadinessSummary,
    format_duration,
    launch_chips,
    readiness_sentence,
    release_bullets,
)
from radeonvi_launcher.ui.widgets.pill import Dot
from radeonvi_launcher.ui.widgets.segmented import Segmented

PRESET_IDS: tuple[str, ...] = tuple(PRESETS)


def load_last_session(path: Path) -> dict[str, Any] | None:
    """Read ``last_session.json`` (written by the runtime, owner E) defensively.

    Recognised keys: ``started_at`` (epoch or ISO 8601), ``ended_at``,
    ``duration_s``, ``exit_code``, ``avg_fps``, ``log_path``.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _epoch(v: Any) -> float | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str) and v:
        try:
            dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return None


def relative_time(epoch: float | None, now: float | None = None) -> str:
    if epoch is None:
        return tr("common.value.unknown")
    delta = max(0.0, (now or time.time()) - epoch)
    if delta < 60:
        return tr("common.time.just_now")
    if delta < 3600:
        return tr("common.time.minutes_ago", count=int(delta // 60))
    if delta < 86400:
        return tr("common.time.hours_ago", count=int(delta // 3600))
    return tr("common.time.days_ago", count=int(delta // 86400))


class _Stat(QWidget):
    """Small caption-over-value pair used in the Last session card."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.caption = label("", "eyebrow", parent=self)
        self.value = label("", "body", parent=self)
        self.value.setStyleSheet("font-weight: 600;")
        lay.addWidget(self.caption)
        lay.addWidget(self.value)

    def set(self, caption: str, value: str, tone: str = "") -> None:
        self.caption.setText(caption)
        self.value.setText(value)
        if tone:
            self.value.setStyleSheet(f"font-weight: 600; color: {theme.color(theme.status_token(tone))};")
        else:
            self.value.setStyleSheet("font-weight: 600;")


class PlayPage(QWidget):
    SHELL_SCROLL = False

    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Page")
        self.services = services
        self.shell: Any = None
        self._summary = ReadinessSummary()
        self._state = ProcessState.IDLE
        self._session: dict[str, Any] | None = None
        self._engine: EngineInfo | None = None
        self._notes: list[str] = []
        self._notes_url = ""

        pad_x, pad_top = int(theme.SIZES["page.padX"]), int(theme.SIZES["page.padTop"])
        root = QHBoxLayout(self)
        root.setContentsMargins(pad_x, pad_top, pad_x - 8, 24)
        root.setSpacing(28)

        # ------------------------------------------------------------ hero
        hero = QVBoxLayout()
        hero.setSpacing(0)
        hero.addStretch(1)
        self.eyebrow = label("", "eyebrowAccent", parent=self)
        hero.addWidget(self.eyebrow)
        hero.addSpacing(10)
        self.title = QLabel(self)
        self.title.setFont(display_font(theme.TYPE["display"].size_px, 800, theme.TYPE["display"].letter_spacing_em))
        self.title.setTextFormat(Qt.TextFormat.RichText)
        self.title.setText(
            f'<span style="color:{theme.color("fg.primary")}">Radeon</span>'
            f'<span style="color:{theme.color("brand.red")}">VI</span>'
        )
        hero.addWidget(self.title)
        hero.addSpacing(12)
        sentence = QHBoxLayout()
        sentence.setSpacing(10)
        self.dot = Dot("info", 9, self, halo=True)
        sentence.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self.sentence = label("", "body", parent=self)
        self.sentence.setStyleSheet("font-size: 16px; font-weight: 600;")
        sentence.addWidget(self.sentence)
        sentence.addStretch(1)
        hero.addLayout(sentence)
        hero.addSpacing(14)
        self.chips = ChipRow((), "plain", self)
        hero.addWidget(self.chips)
        hero.addSpacing(18)
        self.notice = QFrame(self)
        self.notice.setProperty("role", "banner")
        self.notice.setProperty("level", "info")
        self.notice.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.notice.setMaximumWidth(520)
        nl = QHBoxLayout(self.notice)
        nl.setContentsMargins(12, 8, 12, 8)
        nl.setSpacing(10)
        nic = QLabel(self.notice)
        nic.setPixmap(icons.pixmap("timer", "info", 16))
        nl.addWidget(nic, 0, Qt.AlignmentFlag.AlignTop)
        self.notice_text = label("", "desc", wrap=True, parent=self.notice)
        nl.addWidget(self.notice_text, 1)
        hero.addWidget(self.notice)
        hero.addSpacing(16)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.btn_steam = button("", "ghost", icon="gamepad-2", parent=self)
        self.btn_saves = button("", "ghost", icon="folder-open", parent=self)
        self.btn_backup = button("", "ghost", icon="archive", parent=self)
        self.btn_bench = button("", "ghost", icon="gauge", parent=self)
        for b in (self.btn_steam, self.btn_saves, self.btn_backup, self.btn_bench):
            actions.addWidget(b)
        actions.addStretch(1)
        hero.addLayout(actions)
        root.addLayout(hero, 1)

        # ---------------------------------------------------- right column
        col_w = int(theme.SIZES["rightColumn.w"])
        scroll = QScrollArea(self)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFixedWidth(col_w + 10)
        inner = QWidget()
        inner.setObjectName("Page")
        right = QVBoxLayout(inner)
        right.setContentsMargins(0, 0, 10, 0)
        right.setSpacing(14)
        scroll.setWidget(inner)
        root.addWidget(scroll)

        # Last session
        self.last = Card("", inner, icon="history")
        self.last_empty = label("", "desc", wrap=True, parent=self.last)
        self.last.add(self.last_empty)
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(10)
        self.stat_started, self.stat_duration = _Stat(self.last), _Stat(self.last)
        self.stat_exit, self.stat_fps = _Stat(self.last), _Stat(self.last)
        grid.addWidget(self.stat_started, 0, 0)
        grid.addWidget(self.stat_duration, 0, 1)
        grid.addWidget(self.stat_exit, 1, 0)
        grid.addWidget(self.stat_fps, 1, 1)
        self.last_grid = QWidget(self.last)
        self.last_grid.setLayout(grid)
        self.last.add(self.last_grid)
        last_actions = QHBoxLayout()
        last_actions.setSpacing(8)
        self.btn_log = button("", "secondary", icon="scroll-text", parent=self.last)
        self.btn_report = button("", "secondary", icon="bug", parent=self.last)
        last_actions.addWidget(self.btn_log)
        last_actions.addWidget(self.btn_report)
        last_actions.addStretch(1)
        self.last.body.addLayout(last_actions)
        right.addWidget(self.last)

        # What's new
        self.news = Card("", inner, icon="sparkles")
        self.news_list = QVBoxLayout()
        self.news_list.setSpacing(6)
        self.news.body.addLayout(self.news_list)
        self.news_all = button("", "link", icon="arrow-up-right", parent=self.news)
        self.news_all.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        nrow = QHBoxLayout()
        nrow.addWidget(self.news_all)
        nrow.addStretch(1)
        self.news.body.addLayout(nrow)
        right.addWidget(self.news)

        # Quick launch presets
        self.presets = Card("", inner, icon="monitor-play")
        self.presets_desc = label("", "caption", wrap=True, parent=self.presets)
        self.presets.add(self.presets_desc)
        self.segmented = Segmented([(pid, pid) for pid in PRESET_IDS], self.presets, expand=True)
        self.presets.add(self.segmented)
        right.addWidget(self.presets)
        right.addStretch(1)

        # ----------------------------------------------------------- wire
        self.btn_steam.clicked.connect(self._add_to_steam)
        self.btn_saves.clicked.connect(self._open_saves)
        self.btn_backup.clicked.connect(self._backup_saves)
        self.btn_bench.clicked.connect(lambda: self._navigate("labs"))
        self.btn_log.clicked.connect(self._open_log)
        self.btn_report.clicked.connect(lambda: self._navigate("console"))
        self.news_all.clicked.connect(self._open_notes)
        preset = str(self._cfg("preset", DEFAULT_PRESET) or DEFAULT_PRESET)
        self.segmented.set_current_id(preset if preset in PRESETS else DEFAULT_PRESET, animate=False)
        self.segmented.currentIdChanged.connect(self._preset_changed)

        self.retranslate()
        self.reload_session()

    # ------------------------------------------------------------ shell
    def bind_shell(self, shell: Any) -> None:
        self.shell = shell
        shell.bus.readinessChanged.connect(self.set_readiness)
        shell.bus.processStateChanged.connect(self.set_process_state)
        shell.bus.engineChanged.connect(self.set_engine)
        shell.bus.configChanged.connect(lambda _k: self._update_chips())
        self.set_readiness(shell.readiness_summary())

    def on_shown(self) -> None:
        self.reload_session()

    def _navigate(self, page_id: str) -> None:
        if self.shell is not None:
            self.shell.navigate(page_id)

    def _toast(self, text: str, level: str = "info") -> None:
        if self.shell is not None:
            self.shell.toast(text, level)

    def _cfg(self, key: str, default: Any = None) -> Any:
        try:
            return self.services.config.get(key, default)
        except Exception:  # noqa: BLE001
            return default

    # ------------------------------------------------------------ state
    def set_readiness(self, summary: ReadinessSummary) -> None:
        self._summary = summary
        self._update_sentence()

    def set_process_state(self, state: ProcessState) -> None:
        self._state = state
        self._update_sentence()

    def set_engine(self, engine: EngineInfo) -> None:
        self._engine = engine
        self._load_notes()

    def _update_sentence(self) -> None:
        running = self._state in (ProcessState.STARTING, ProcessState.RUNNING, ProcessState.STOPPING)
        engine_update = bool(getattr(self.shell, "_engine_update", None))
        key, args = readiness_sentence(self._summary, engine_update=engine_update, running=running)
        self.sentence.setText(tr(key, **args))
        self.dot.set_status("ok" if running else self._summary.level())

    def _update_chips(self) -> None:
        try:
            cfg = self.services.config.snapshot()
            env = self.services.config.engine_env()
        except Exception:  # noqa: BLE001
            cfg, env = {}, {}
        self.chips.set_items(launch_chips(cfg, env, tr))

    def _preset_changed(self, preset: str) -> None:
        if self.shell is not None:
            self.shell._cfg_set("preset", preset)
        else:
            self.services.config.set("preset", preset)
        self._update_chips()

    # ---------------------------------------------------------- session
    def reload_session(self) -> None:
        try:
            path = self.services.paths.last_session_json
        except AttributeError:
            path = None
        self._session = load_last_session(path) if path is not None else None
        self._render_session()
        self.notice.setVisible(self._session is None)

    def _render_session(self) -> None:
        s = self._session
        has = s is not None
        self.last_empty.setVisible(not has)
        self.last_grid.setVisible(has)
        self.btn_log.setVisible(has)
        self.btn_report.setVisible(has)
        self.last.set_accent(None)
        if not has:
            return
        assert s is not None
        started = _epoch(s.get("started_at"))
        ended = _epoch(s.get("ended_at"))
        dur = s.get("duration_s")
        if not isinstance(dur, (int, float)) and started is not None and ended is not None:
            dur = ended - started
        code = s.get("exit_code")
        crashed = isinstance(code, int) and not isinstance(code, bool) and code != 0
        fps = s.get("avg_fps")
        self.stat_started.set(tr("play.last.started"), relative_time(started))
        self.stat_duration.set(tr("play.last.duration"),
                               format_duration(dur if isinstance(dur, (int, float)) else None))
        if code is None:
            self.stat_exit.set(tr("play.last.exit"), "—")
        elif crashed:
            self.stat_exit.set(tr("play.last.exit"), tr("play.last.exit_crash", code=code), "err")
        else:
            self.stat_exit.set(tr("play.last.exit"), tr("play.last.exit_ok"), "ok")
        self.stat_fps.set(tr("play.last.avg_fps"),
                          f"{fps:.0f}" if isinstance(fps, (int, float)) and not isinstance(fps, bool) else "—")
        if crashed:
            self.last.set_accent("err")
            self.btn_report.setProperty("variant", "destructive")
        else:
            self.btn_report.setProperty("variant", "secondary")
        theme.repolish(self.btn_report)

    def _open_log(self) -> None:
        log = (self._session or {}).get("log_path")
        path = Path(log) if isinstance(log, str) and log else None
        if path is None:
            try:
                path = self.services.paths.latest_play_log
            except AttributeError:
                return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    # ------------------------------------------------------------- notes
    def _load_notes(self) -> None:
        engine = self._engine
        if engine is None or engine.mode is not EngineMode.RELEASE or not engine.tag:
            self._set_notes([], "")
            return
        services = self.services

        def job(emit: Any, cancel: Any) -> Any:
            for rel in services.engine.releases():
                if rel.tag == engine.tag:
                    return release_bullets(rel.body, 5), rel.html_url
            return [], ""

        if self.shell is not None:
            self.shell.runner.submit(job, name="release_notes", on_done=lambda r: self._set_notes(*r))

    def _set_notes(self, bullets: list[str], url: str) -> None:
        self._notes, self._notes_url = list(bullets), url
        from radeonvi_launcher.ui.widgets.base import clear_layout  # noqa: PLC0415

        clear_layout(self.news_list)
        if not bullets:
            self.news_list.addWidget(label(tr("play.news.none"), "desc", wrap=True, parent=self.news))
        for b in bullets:
            row = QHBoxLayout()
            row.setSpacing(8)
            dot = QLabel("•", self.news)
            dot.setStyleSheet(f"color: {theme.color('brand.red')}; font-weight: 800;")
            row.addWidget(dot, 0, Qt.AlignmentFlag.AlignTop)
            row.addWidget(label(b, "desc", wrap=True, parent=self.news), 1)
            self.news_list.addLayout(row)
        self.news_all.setVisible(bool(url))

    def _open_notes(self) -> None:
        if self._notes_url:
            QDesktopServices.openUrl(QUrl(self._notes_url))

    # ----------------------------------------------------------- actions
    def _unavailable(self, feature: str) -> None:
        self._toast(tr("shell.toast.unavailable", feature=feature), "info")

    def _add_to_steam(self) -> None:
        steam = self.services.get("steam")
        add = getattr(steam, "add", None)
        if not callable(add):
            self._unavailable(tr("play.action.add_to_steam"))
            return
        if self.shell is not None:
            self.shell.runner.submit(lambda emit, cancel: add(), name="steam.add",
                                     on_done=lambda _r: self.btn_steam.setVisible(False),
                                     on_error=lambda exc: self._toast(str(exc), "err"))

    def _open_saves(self) -> None:
        # opening the folder in the file manager is read-only for the launcher
        try:
            saves = self.services.paths.saves_dir
        except AttributeError:
            return
        if saves.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(saves)))
        else:
            self._toast(str(saves), "warn")

    def _backup_saves(self) -> None:
        saves = self.services.get("saves")
        backup = getattr(saves, "backup", None)
        if not callable(backup):
            self._unavailable(tr("play.action.backup_saves"))
            return
        if self.shell is not None:
            self.shell.runner.submit(lambda emit, cancel: backup(), name="saves.backup",
                                     on_done=lambda p: self._toast(str(p), "ok"),
                                     on_error=lambda exc: self._toast(str(exc), "err"))

    # -------------------------------------------------------- retranslate
    def retranslate(self) -> None:
        self.eyebrow.setText(tr("play.hero.eyebrow"))
        self.notice_text.setText(tr("play.hero.first_launch"))
        self.btn_steam.setText(tr("play.action.add_to_steam"))
        self.btn_saves.setText(tr("play.action.open_saves"))
        self.btn_backup.setText(tr("play.action.backup_saves"))
        self.btn_bench.setText(tr("play.action.run_benchmark"))
        self.last.set_title(tr("play.last.title"))
        self.last_empty.setText(tr("play.last.none"))
        self.btn_log.setText(tr("play.last.open_log"))
        self.btn_report.setText(tr("play.last.report"))
        self.news.set_title(tr("play.news.title"))
        self.news_all.setText(tr("play.news.all"))
        self.presets.set_title(tr("play.presets.title"))
        self.presets_desc.setText(tr("play.presets.desc"))
        self.segmented.set_labels([tr(f"play.preset.{pid}") for pid in PRESET_IDS])
        steam_added = bool(self._cfg("steam.appid"))
        self.btn_steam.setVisible(not steam_added)
        self._update_sentence()
        self._update_chips()
        self._set_notes(self._notes, self._notes_url)
        self._render_session()


def create_page(services: Services, parent: QWidget | None = None) -> QWidget:
    return PlayPage(services, parent)


__all__ = ["PlayPage", "create_page", "load_last_session", "relative_time"]
