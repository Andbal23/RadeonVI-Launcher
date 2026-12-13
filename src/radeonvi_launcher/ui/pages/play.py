# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Launch profile, system checks, saved games and recent session details."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from radeonvi_launcher.core.catalog import INI_ITEMS, SettingsDraft
from radeonvi_launcher.core.launch import WIDE_SIZES
from radeonvi_launcher.core.services import Services
from radeonvi_launcher.core.types import EngineInfo, EngineMode, ProcessState
from radeonvi_launcher.i18n import tr
from radeonvi_launcher.ui import theme
from radeonvi_launcher.ui.widgets.base import button, label
from radeonvi_launcher.ui.widgets.card import Card, Divider
from radeonvi_launcher.ui.widgets.combo import Combo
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
    SHELL_SCROLL = True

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

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(22)
        top = QHBoxLayout()
        self.title = label("RadeonVI", "title", parent=self)
        top.addWidget(self.title)
        top.addStretch()
        self.btn_recheck = button("", "ghost", icon="refresh-cw", parent=self)
        self.btn_recheck.clicked.connect(lambda: self.shell and self.shell.recheck())
        top.addWidget(self.btn_recheck)
        root.addLayout(top)

        columns = QHBoxLayout()
        columns.setSpacing(20)
        left, right = QVBoxLayout(), QVBoxLayout()
        for col in (left, right):
            col.setSpacing(16)
        columns.addLayout(left, 3)
        columns.addLayout(right, 2)
        root.addLayout(columns)
        inner = self

        self.presets = Card("", self, icon="monitor")
        self.profile = Combo(parent=self.presets)
        self.presets.add(self.profile)
        self.output = label("", "display", parent=self.presets)
        self.presets.add(self.output)
        self.graphics = label("", "desc", wrap=True, parent=self.presets)
        self.presets.add(self.graphics)
        self.presets.add(Divider(self.presets))
        edits = QHBoxLayout()
        self.btn_display = button("", "secondary", icon="monitor", parent=self.presets)
        self.btn_graphics = button("", "secondary", icon="sliders-horizontal", parent=self.presets)
        self.btn_display.clicked.connect(lambda: self._edit("display"))
        self.btn_graphics.clicked.connect(lambda: self._edit("graphics"))
        edits.addWidget(self.btn_display)
        edits.addWidget(self.btn_graphics)
        self.presets.body.addLayout(edits)
        left.addWidget(self.presets)

        self.system = Card("", self, icon="shield-check")
        line = QHBoxLayout()
        self.dot = Dot("info", 8, self.system)
        self.sentence = label("", "body", wrap=True, parent=self.system)
        line.addWidget(self.dot)
        line.addWidget(self.sentence, 1)
        self.system.body.addLayout(line)
        self.issues = label("", "desc", wrap=True, parent=self.system)
        self.system.add(self.issues)
        self.btn_setup = button("", "secondary", icon="wrench", parent=self.system)
        self.btn_setup.clicked.connect(lambda: self._navigate("setup"))
        self.system.add(self.btn_setup)
        left.addWidget(self.system)
        left.addStretch()

        self.tools = Card("", self)
        self.btn_steam = button("", "ghost", icon="gamepad-2", parent=self.tools)
        self.btn_saves = button("", "ghost", icon="folder-open", parent=self.tools)
        self.btn_backup = button("", "ghost", icon="archive", parent=self.tools)
        self.btn_bench = button("", "ghost", icon="gauge", parent=self.tools)
        for b in (self.btn_saves, self.btn_backup, self.btn_bench, self.btn_steam):
            b.setStyleSheet("text-align: left; padding-left: 12px;")
            self.tools.add(b)
        right.addWidget(self.tools)

        # Last session
        self.last = Card("", inner, icon="history")
        self.last_empty = label("", "desc", wrap=True, parent=self.last)
        self.last.add(self.last_empty)
        self.notice_text = label("", "caption", wrap=True, parent=self.last)
        self.last.add(self.notice_text)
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
        last_actions = QVBoxLayout()
        last_actions.setSpacing(8)
        self.btn_log = button("", "secondary", icon="scroll-text", parent=self.last)
        self.btn_report = button("", "secondary", icon="bug", parent=self.last)
        last_actions.addWidget(self.btn_log)
        last_actions.addWidget(self.btn_report)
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

        right.addStretch(1)

        # ----------------------------------------------------------- wire
        self.btn_steam.clicked.connect(self._add_to_steam)
        self.btn_saves.clicked.connect(self._open_saves)
        self.btn_backup.clicked.connect(self._backup_saves)
        self.btn_bench.clicked.connect(lambda: self._navigate("labs"))
        self.btn_log.clicked.connect(self._open_log)
        self.btn_report.clicked.connect(lambda: self._navigate("console"))
        self.news_all.clicked.connect(self._open_notes)
        self.profile.activated.connect(lambda _: self._preset_changed(self.profile.value()))

        self.retranslate()
        self.reload_session()

    # ------------------------------------------------------------ shell
    def bind_shell(self, shell: Any) -> None:
        self.shell = shell
        shell.bus.readinessChanged.connect(self.set_readiness)
        shell.bus.processStateChanged.connect(self.set_process_state)
        shell.bus.engineChanged.connect(self.set_engine)
        shell.bus.configChanged.connect(lambda _k: self._refresh_profile())
        self.set_readiness(shell.readiness_summary())

    def on_shown(self) -> None:
        self.reload_session()
        self._refresh_profile()

    def _edit(self, tab: str) -> None:
        if self.shell and self.shell.navigate("settings"):
            self.shell.page_widget("settings").tabs.set_current_id(tab, animate=False)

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

        failed = self._summary.required_failing + self._summary.recommended_failing
        titles = {c.id: tr(c.title_key) for c in self.services.readiness.checks()}
        self.issues.setText("\n".join(titles.get(cid, cid) for cid in failed[:4]))
        self.issues.setVisible(bool(failed))
        self.system.set_accent("err" if self._summary.blocking else None)
        self.profile.setEnabled(not running)

    def _refresh_profile(self) -> None:
        cfg = self.services.config.snapshot()
        env = self.services.config.engine_env()
        preset = str(cfg.get("active_preset") or DEFAULT_PRESET)
        self.profile.set_value(preset)
        size = {"4k-hdr": "3840x2160", "4k-sdr": "3840x2160", "1440p-hdr": "2560x1440"}.get(preset)
        if not size:
            size = preset if preset in WIDE_SIZES else env.get("LARP_RESOLUTION")
        self.output.setText(size.replace("x", " × ") if size else tr("settings.default.auto"))
        draft = SettingsDraft(paths=self.services.paths, config=self.services.config, engine_env=env)
        scaler = draft.effective("ini.upscaler")
        mode = draft.effective("ini.upscaler_mode")
        cap = draft.effective("ini.frame_rate")
        fg = draft.effective("ini.frame_generation")
        items = [tr("play.graphics") + " · " + tr("settings.preset." + draft.preset())]
        items.extend(launch_chips(cfg, env, tr)[1:])
        if size in WIDE_SIZES:
            items.insert(0, "32:9" if size in ("3840x1080", "5120x1440") else "Ultrawide")
        if scaler and scaler != "off":
            scales = INI_ITEMS["upscaler_mode"].env_values
            items.append(f"{scaler.upper()} {mode.title()}".strip())
            if scaler == "fsr" and mode in scales and size and size.lower().count("x") == 1:
                parts = size.lower().split("x")
                if all(n.isdecimal() and len(n) <= 5 for n in parts):
                    scale = float(scales[mode])
                    dims = [min(int(n * scale / 16 + 0.5), n // 16) * 16 for n in map(int, parts)]
                    items.append(f"{dims[0]} × {dims[1]}")
            sharp = draft.effective("ini.upscaler_sharpening")
            if sharp is not None:
                items.append(tr("play.sharpening", value=sharp))
        af = draft.effective("env.LARP_ANISO_MIN")
        if af and af != "off":
            items.append(f"AF {af}×")
        if cap:
            items.append(f"{cap} FPS")
        if fg and fg != "off":
            items.append(f"FG {fg}")
        self.graphics.setText("   ·   ".join(items))
        self.graphics.setVisible(bool(items))

    def _preset_changed(self, preset: str) -> None:
        if self.shell is not None:
            self.shell._cfg_set("active_preset", preset)
        else:
            self.services.config.set("active_preset", preset)
        self._refresh_profile()

    # ---------------------------------------------------------- session
    def reload_session(self) -> None:
        try:
            path = self.services.paths.last_session_json
        except AttributeError:
            path = None
        self._session = load_last_session(path) if path is not None else None
        self._render_session()
        self.notice_text.setVisible(self._session is None)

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
        dur = s.get("duration_secs", s.get("duration_s"))
        if not isinstance(dur, (int, float)) and started is not None and ended is not None:
            dur = ended - started
        code = s.get("exit_code")
        crashed = bool(s.get("crashed", isinstance(code, int) and code != 0 and not s.get("stopped_by_user")))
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
        self.news.setVisible(bool(bullets or url))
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
        self.btn_display.setText(tr("play.output"))
        self.btn_graphics.setText(tr("play.graphics"))
        self.btn_recheck.setText(tr("play.refresh"))
        self.btn_setup.setText(tr("play.review"))
        self.system.set_title(tr("play.setup"))
        self.tools.set_title(tr("play.tools"))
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
        self.presets.set_title(tr("play.profile"))
        self.profile.set_items([
            (pid, tr(f"play.preset.{pid}")) for pid in PRESET_IDS if pid not in WIDE_SIZES
        ] + [(size, f"{size}   ·   " + ("32:9" if size in ("3840x1080", "5120x1440") else "Ultrawide"))
             for size in WIDE_SIZES])
        steam_added = bool(self._cfg("steam.appid"))
        self.btn_steam.setVisible(not steam_added)
        self._update_sentence()
        self._refresh_profile()
        self._set_notes(self._notes, self._notes_url)
        self._render_session()


def create_page(services: Services, parent: QWidget | None = None) -> QWidget:
    return PlayPage(services, parent)


__all__ = ["PlayPage", "create_page", "load_last_session", "relative_time"]
