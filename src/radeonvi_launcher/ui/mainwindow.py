# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""The shell: rail, banner slot, page stack, launch dock, status bar, toasts.

Layout (spec 3.5)::

    +-- rail 224 --+------------------ stage -------------------+
    |              | banner slot (1 visible + "N more")         |
    |              | page (scrollable, crossfade + 8 px rise)   |
    |              | launch dock 84 px (3 px progress line)     |
    +--------------+--------------------------------------------+
    | status bar 28 px (mono)                                   |
    +-----------------------------------------------------------+

The backdrop paints behind the whole stage ("hero" scrims on Play, dimmed
elsewhere). The shell owns the PLAY state machine: it polls
``services.launcher`` (2 s visible / 10 s hidden), runs safe fixes for
FIX & PLAY, and pauses the backdrop while the game runs.

Page hooks (all optional, see ``ui/pages/__init__.py``): ``retranslate()``,
``on_shown()``, ``on_hidden()``, ``can_leave()``, ``bind_shell(shell)``, and
the class/instance attribute ``SHELL_SCROLL = False`` to opt out of the
shell's scroll area + page padding (e.g. full-height log views).
"""

from __future__ import annotations

import base64
import logging
import traceback
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import (
    QByteArray,
    QEasingCurve,
    QEvent,
    QObject,
    QPropertyAnimation,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QCloseEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from radeonvi_launcher import APP_NAME, __version__, i18n
from radeonvi_launcher.core.services import Services
from radeonvi_launcher.core.types import (
    CheckResult,
    EngineMode,
    ProcessState,
    TaskEvent,
    TaskKind,
    UpdateChannel,
)
from radeonvi_launcher.i18n import tr
from radeonvi_launcher.ui import icons, theme
from radeonvi_launcher.ui.pages import DEFAULT_PAGE, GROUPS, PAGES, PageSpec, page as page_spec
from radeonvi_launcher.ui.widgets.backdrop import Backdrop
from radeonvi_launcher.ui.widgets.banner import BannerArea
from radeonvi_launcher.ui.widgets.base import button, label, motion
from radeonvi_launcher.ui.widgets.dock import LaunchDock
from radeonvi_launcher.ui.widgets.models import (
    BannerQueue,
    BannerSpec,
    PlayDecision,
    PlayVisual,
    ReadinessSummary,
    decide_play,
    launch_chips,
    readiness_sentence,
    status_segments,
    summarize_readiness,
)
from radeonvi_launcher.ui.widgets.rail import Rail
from radeonvi_launcher.ui.widgets.statusbar import StatusBar
from radeonvi_launcher.ui.widgets.toast import ToastHost
from radeonvi_launcher.ui.workers import TaskRunner

log = logging.getLogger(__name__)

_RUNNING = (ProcessState.STARTING, ProcessState.RUNNING, ProcessState.STOPPING)


class ShellBus(QObject):
    """Signals pages may connect to (via ``bind_shell(shell)``)."""

    readinessChanged = Signal(object)  # ReadinessSummary
    processStateChanged = Signal(object)  # ProcessState
    configChanged = Signal(str)  # dotted key that changed ("" = many)
    engineChanged = Signal(object)  # EngineInfo
    pageChanged = Signal(str)


class StubPage(QWidget):
    """Placeholder for pages whose module is not in this build yet."""

    def __init__(self, spec: PageSpec, error: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Page")
        self.spec = spec
        self.error = error
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        lay.addStretch(1)
        ic = QLabel(self)
        ic.setPixmap(icons.pixmap(spec.icon, "fg.muted" if not error else "err", 40, stroke_width=1.5))
        ic.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        lay.addWidget(ic)
        self.title = label("", "title", parent=self)
        self.title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        lay.addWidget(self.title)
        self.body = label("", "desc", wrap=True, parent=self)
        self.body.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        lay.addWidget(self.body)
        self.detail = label(error, "mono", wrap=True, selectable=True, parent=self)
        self.detail.setVisible(bool(error))
        self.detail.setMaximumWidth(720)
        lay.addWidget(self.detail, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addStretch(2)
        self.retranslate()

    def retranslate(self) -> None:
        self.title.setText(tr(self.spec.title_key))
        self.body.setText(tr("shell.page_error.body") if self.error else tr("shell.stub.body"))


class MainWindow(QMainWindow):
    """Main launcher window. ``services`` may be fakes (Phase 1 / tests)."""

    def __init__(self, services: Services, parent: QWidget | None = None, *,
                 start_page: str | None = None, runner: TaskRunner | None = None,
                 autostart: bool = True) -> None:
        super().__init__(parent)
        self.services = services
        self.bus = ShellBus(self)
        self.runner = runner or TaskRunner(self)
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(icons.app_icon())
        s = theme.SIZES
        self.setMinimumSize(int(s["window.minW"]), int(s["window.minH"]))
        self.resize(int(s["window.w"]), int(s["window.h"]))

        self._pages: dict[str, QWidget] = {}  # page id -> page widget
        self._containers: dict[str, QWidget] = {}  # page id -> stack entry
        self._current = ""
        self._state = ProcessState.IDLE
        self._results: dict[str, CheckResult] = {}
        self._summary = ReadinessSummary()
        self._decision = PlayDecision(PlayVisual.PLAY)
        self._engine_update = None
        self._launcher_update = None
        self._fixing = False
        self._last_exit_reported: int | None = None
        self._unsubscribe_lang: Callable[[], None] | None = None

        self._build()
        self._wire()
        self._restore_ui_state(start_page)
        if autostart:
            QTimer.singleShot(0, self.refresh_all)

    # ================================================================ build
    def _build(self) -> None:
        root = QWidget(self)
        root.setObjectName("AppRoot")
        self.setCentralWidget(root)
        v = QVBoxLayout(root)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        h = QHBoxLayout()
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        v.addLayout(h, 1)

        self.rail = Rail(PAGES, GROUPS, root)
        h.addWidget(self.rail)

        self.stage = QWidget(root)
        self.stage.setObjectName("Stage")
        h.addWidget(self.stage, 1)
        cache = None
        try:
            cache = self.services.paths.backdrop_cache_dir
        except AttributeError:
            pass
        self.backdrop = Backdrop(self.stage, cache_dir=cache)
        self.backdrop.lower()
        sv = QVBoxLayout(self.stage)
        sv.setContentsMargins(0, 0, 0, 0)
        sv.setSpacing(0)

        pad_x = int(theme.SIZES["page.padX"])
        self.banners = BannerArea(BannerQueue(self._dismissed(), self._persist_dismiss), self.stage)
        banner_wrap = QWidget(self.stage)
        bw = QVBoxLayout(banner_wrap)
        bw.setContentsMargins(pad_x, 16, pad_x, 0)
        bw.addWidget(self.banners)
        self.banner_wrap = banner_wrap
        sv.addWidget(banner_wrap)

        self.stack = QStackedWidget(self.stage)
        sv.addWidget(self.stack, 1)

        self.dock = LaunchDock(self.stage)
        sv.addWidget(self.dock)

        self.statusbar = StatusBar(root)
        v.addWidget(self.statusbar)

        self.toasts = ToastHost(self.stage, bottom_margin=int(theme.SIZES["dock.h"]))
        self._fade_overlay = QLabel(self.stage)
        self._fade_overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._fade_overlay.hide()
        self._fade_effect = QGraphicsOpacityEffect(self._fade_overlay)
        self._fade_overlay.setGraphicsEffect(self._fade_effect)
        self._fade_anim = QPropertyAnimation(self._fade_effect, b"opacity", self)
        self._fade_anim.finished.connect(self._fade_overlay.hide)
        self._rise_anim: QPropertyAnimation | None = None

        self.stage.installEventFilter(self)

    def _wire(self) -> None:
        self.rail.pageRequested.connect(self.navigate)
        self.rail.languageRequested.connect(self.set_language)
        self.dock.readinessClicked.connect(lambda: self.navigate("setup"))
        self.dock.play_button.activated.connect(self._on_play)
        self.banners.actionTriggered.connect(self._on_banner_action)
        self.runner.busyChanged.connect(self._on_busy)
        self.runner.taskEvent.connect(self._on_task_event)
        self.bus.configChanged.connect(lambda _k: self._update_dock())
        for spec in PAGES:
            if spec.shortcut:
                sc = QShortcut(QKeySequence(spec.shortcut), self)
                sc.activated.connect(lambda p=spec.id: self.navigate(p))
        QShortcut(QKeySequence("Ctrl+R"), self).activated.connect(self.recheck)
        self._poll = QTimer(self)
        self._poll.timeout.connect(self.poll_process)
        self._set_poll_interval()
        self._unsubscribe_lang = i18n.on_language_changed(lambda _l: QTimer.singleShot(0, self.retranslate))
        motion().set_reduce(bool(self._cfg("ui.reduce_motion", False)))
        self.backdrop.set_art_enabled(bool(self._cfg("ui.backdrop", True)))
        self.backdrop.set_game_dir(self._cfg("paths.game_dir"))

    # ============================================================= config
    def _cfg(self, key: str, default: Any = None) -> Any:
        try:
            return self.services.config.get(key, default)
        except Exception:  # noqa: BLE001 - a broken config must not kill the shell
            return default

    def _cfg_set(self, key: str, value: Any, *, save: bool = True) -> None:
        try:
            self.services.config.set(key, value)
            if save:
                self.services.config.save()
        except Exception as exc:  # noqa: BLE001
            log.warning("config write failed for %s: %s", key, exc)
        self.bus.configChanged.emit(key)

    def _dismissed(self) -> list[str]:
        val = self._cfg("dismissed_banners", [])
        return [str(v) for v in val] if isinstance(val, list) else []

    def _persist_dismiss(self, banner_id: str) -> None:
        ids = self._dismissed()
        if banner_id not in ids:
            ids.append(banner_id)
            self._cfg_set("dismissed_banners", ids)

    def _restore_ui_state(self, start_page: str | None) -> None:
        geo = self._cfg("ui.geometry")
        if isinstance(geo, str) and geo:
            try:
                self.restoreGeometry(QByteArray(base64.b64decode(geo)))
            except (ValueError, TypeError):
                pass
        lang = self._cfg("language", "en")
        self.rail.set_language(str(lang or "auto"))
        page = start_page or self._cfg("ui.last_page") or DEFAULT_PAGE
        if page not in {p.id for p in PAGES}:
            page = DEFAULT_PAGE
        self.navigate(str(page), animate=False)
        self.rail.set_versions(__version__)
        self._update_dock()

    def save_ui_state(self) -> None:
        geo = base64.b64encode(bytes(self.saveGeometry().data())).decode("ascii")
        self._cfg_set("ui.geometry", geo, save=False)
        self._cfg_set("ui.last_page", self._current, save=True)

    # ============================================================= pages
    def page_widget(self, page_id: str) -> QWidget | None:
        return self._pages.get(page_id)

    def current_page(self) -> str:
        return self._current

    def _create_page(self, spec: PageSpec) -> QWidget:
        try:
            widget = spec.create(self.services, None)
        except ModuleNotFoundError as exc:
            if exc.name and exc.name.endswith(spec.module.rsplit(".", 1)[-1]):
                widget = StubPage(spec)
            else:
                log.exception("page %s failed", spec.id)
                widget = StubPage(spec, error="".join(traceback.format_exception_only(exc)).strip())
        except Exception as exc:  # noqa: BLE001 - one broken page must not kill the shell
            log.exception("page %s failed", spec.id)
            widget = StubPage(spec, error="".join(traceback.format_exception_only(exc)).strip())
        if not widget.objectName():
            widget.setObjectName("Page")
        binder = getattr(widget, "bind_shell", None)
        if callable(binder):
            try:
                binder(self)
            except Exception:  # noqa: BLE001
                log.exception("bind_shell failed for %s", spec.id)
        return widget

    def _wrap(self, spec: PageSpec, widget: QWidget) -> QWidget:
        scroll = getattr(widget, "SHELL_SCROLL", spec.id != "play")
        pad_x, pad_top = int(theme.SIZES["page.padX"]), int(theme.SIZES["page.padTop"])
        if not scroll:
            return widget
        area = QScrollArea(self.stack)
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setObjectName("Page")
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(pad_x, pad_top, pad_x, pad_top)
        lay.addWidget(widget)
        area.setWidget(inner)
        area.viewport().setAutoFillBackground(False)
        return area

    def navigate(self, page_id: str, *, animate: bool = True) -> bool:
        try:
            spec = page_spec(page_id)
        except KeyError:
            return False
        if page_id == self._current:
            return True
        old = self._pages.get(self._current)
        if old is not None:
            can_leave = getattr(old, "can_leave", None)
            if callable(can_leave) and not can_leave():
                return False
        old_container = self.stack.currentWidget()
        snapshot = old_container.grab() if (animate and old_container is not None and self.isVisible()) else None
        if page_id not in self._pages:
            w = self._create_page(spec)
            self._pages[page_id] = w
            c = self._wrap(spec, w)
            self._containers[page_id] = c
            self.stack.addWidget(c)
        if old is not None:
            hook = getattr(old, "on_hidden", None)
            if callable(hook):
                hook()
        self.stack.setCurrentWidget(self._containers[page_id])
        self._current = page_id
        self.rail.set_active(page_id if spec.group != "hidden" else "setup")
        self.backdrop.set_mode("hero" if page_id == "play" and self.backdrop.has_key_art() else "dim", animate=animate)
        new = self._pages[page_id]
        hook = getattr(new, "on_shown", None)
        if callable(hook):
            hook()
        if snapshot is not None and motion().ms("page.ms"):
            self._crossfade(snapshot)
        self.bus.pageChanged.emit(page_id)
        return True

    def _crossfade(self, snapshot: Any) -> None:
        dur = motion().ms("page.ms")
        geo = self.stack.geometry()
        self._fade_overlay.setPixmap(snapshot)
        self._fade_overlay.setGeometry(geo)
        self._fade_overlay.show()
        self._fade_overlay.raise_()
        self._fade_anim.stop()
        self._fade_anim.setDuration(dur)
        self._fade_anim.setStartValue(1.0)
        self._fade_anim.setEndValue(0.0)
        self._fade_anim.start()
        # 8 px rise of the incoming page
        rise = int(theme.MOTION["page.risePx"])
        target = self.stack.currentWidget()
        anim = QPropertyAnimation(target, b"pos", self)
        anim.setDuration(dur)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        end = target.pos()
        anim.setStartValue(end + type(end)(0, rise))
        anim.setEndValue(end)
        anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
        self._rise_anim = anim
        self.dock.raise_()

    # ============================================================ events
    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if obj is self.stage and event.type() == QEvent.Type.Resize:
            self.backdrop.setGeometry(self.stage.rect())
        return False

    def changeEvent(self, e: QEvent) -> None:  # noqa: N802
        if e.type() == QEvent.Type.WindowStateChange:
            minimized = bool(self.windowState() & Qt.WindowState.WindowMinimized)
            self.backdrop.set_paused("minimized", minimized)
            self._set_poll_interval()
        elif e.type() == QEvent.Type.ActivationChange:
            self.backdrop.set_paused("unfocused", not self.isActiveWindow())
            self._set_poll_interval()
        super().changeEvent(e)

    def showEvent(self, e: Any) -> None:  # noqa: N802
        super().showEvent(e)
        self.backdrop.setGeometry(self.stage.rect())
        self._set_poll_interval()

    def hideEvent(self, e: Any) -> None:  # noqa: N802
        super().hideEvent(e)
        self._set_poll_interval()

    def closeEvent(self, e: QCloseEvent) -> None:  # noqa: N802
        self.save_ui_state()
        self._poll.stop()
        if self._unsubscribe_lang is not None:
            self._unsubscribe_lang()
            self._unsubscribe_lang = None
        super().closeEvent(e)

    # ========================================================= language
    def set_language(self, code: str) -> None:
        eff = i18n.set_language(code)
        self._cfg_set("language", code)
        self.rail.set_language(code)
        self.retranslate()
        self.toasts.show(tr("shell.toast.language", name=i18n.LANGUAGE_NAMES.get(eff, eff)), "info")

    def retranslate(self) -> None:
        self.setWindowTitle(tr("shell.window.title"))
        self.rail.retranslate()
        self.dock.play_button.retranslate()
        for w in self._pages.values():
            hook = getattr(w, "retranslate", None)
            if callable(hook):
                hook()
        self._update_banners()
        self._update_dock()

    # ======================================================= refreshing
    def refresh_all(self) -> None:
        """Kick off background refreshes (readiness, hardware, updates)."""
        self.recheck(quiet=True)
        self.refresh_status()
        if self._cfg("update.auto_check", True):
            self.check_updates()
        self.poll_process()

    def recheck(self, quiet: bool = False) -> None:
        services = self.services

        def job(emit: Any, cancel: Any) -> Any:
            ctx = services.check_context(cancel=cancel)
            return services.readiness.run(ctx=ctx, emit=emit)

        if not quiet:
            self.toasts.show(tr("shell.toast.recheck"), "info", timeout_ms=1800)
        self.runner.submit(job, name="readiness", on_done=self.set_readiness_results,
                           on_error=lambda exc: log.warning("readiness failed: %s", exc))

    def set_readiness_results(self, results: Any) -> None:
        self._results = dict(results or {})
        try:
            checks = self.services.readiness.checks()
        except Exception:  # noqa: BLE001
            checks = ()
        self._summary = summarize_readiness(self._results, checks)
        self.rail.set_badge(
            "setup",
            str(self._summary.attention) if self._summary.attention else None,
            "err" if self._summary.required_failing else "warn",
        )
        self._update_banners()
        self._update_dock()
        self.bus.readinessChanged.emit(self._summary)

    def readiness_summary(self) -> ReadinessSummary:
        return self._summary

    def refresh_status(self) -> None:
        services = self.services

        def job(emit: Any, cancel: Any) -> Any:
            hw = services.hardware.probe()
            proton = services.proton.selected()
            engine = services.engine.info()
            return hw, proton, engine

        def done(res: Any) -> None:
            hw, proton, engine = res
            left, right = status_segments(hw, proton, engine, __version__)
            self.statusbar.set_segments(left, right)
            eng = engine.tag or (engine.commit[:7] if engine.commit else "")
            self.rail.set_versions(__version__, eng if engine.mode is not EngineMode.NONE else "")
            self.bus.engineChanged.emit(engine)

        self.runner.submit(job, name="status", on_done=done,
                           on_error=lambda exc: log.warning("status refresh failed: %s", exc))

    def check_updates(self) -> None:
        services = self.services
        chan = UpdateChannel.BETA if self._cfg("update.channel") == "beta" else UpdateChannel.STABLE

        def job(emit: Any, cancel: Any) -> Any:
            launcher = services.updater.check(channel=chan)
            engine_rel = None
            info = services.engine.info()
            if info.mode is EngineMode.RELEASE and info.tag:
                rels = [r for r in services.engine.releases() if not r.draft and not r.prerelease]
                if rels and rels[0].tag != info.tag:
                    engine_rel = rels[0]
            return launcher, engine_rel

        def done(res: Any) -> None:
            self._launcher_update, self._engine_update = res
            self.rail.set_badge("engine", "" if (self._launcher_update or self._engine_update) else None, "info")
            self._update_banners()
            self._update_dock()

        self.runner.submit(job, name="updates", on_done=done,
                           on_error=lambda exc: log.info("update check failed: %s", exc))

    # ========================================================= banners
    def _update_banners(self) -> None:
        q = self.banners.queue
        for kind in ("crash", "readiness", "launcher_update", "engine_update"):
            q.clear_kind(kind)
        code = self._last_exit_reported
        if code not in (None, 0):
            q.push(BannerSpec(f"crash:{code}", "crash", "err", tr("shell.banner.crash.title"),
                              tr("shell.banner.crash.text", code=code), tr("shell.banner.crash.action"), "report"))
        n = len(self._summary.required_failing)
        if n:
            q.push(BannerSpec(f"readiness:{','.join(self._summary.required_failing)}", "readiness", "warn",
                              tr("shell.banner.readiness.title", count=n), tr("shell.banner.readiness.text"),
                              tr("shell.banner.readiness.action"), "open:setup", dismissible=True))
        if self._launcher_update is not None:
            v = self._launcher_update.version
            q.push(BannerSpec(f"launcher_update:{v}", "launcher_update", "info",
                              tr("shell.banner.launcher_update.title", version=v),
                              tr("shell.banner.launcher_update.text"),
                              tr("shell.banner.launcher_update.action"), "update:launcher"))
        if self._engine_update is not None:
            v = self._engine_update.version
            q.push(BannerSpec(f"engine_update:{v}", "engine_update", "info",
                              tr("shell.banner.engine_update.title", version=v),
                              tr("shell.banner.engine_update.text"),
                              tr("shell.banner.engine_update.action"), "open:engine"))
        self.banners.refresh()

    def push_banner(self, spec: BannerSpec) -> None:
        """Pages/services may add banners (e.g. recommendations)."""
        self.banners.push(spec)

    def _on_banner_action(self, _banner_id: str, action: str) -> None:
        if action.startswith("open:"):
            self.navigate(action.split(":", 1)[1])
        elif action == "update:launcher":
            self.open_updater()
        elif action == "report":
            self.navigate("console")

    def open_updater(self) -> None:
        from radeonvi_launcher.ui.updater_dialog import UpdaterDialog  # noqa: PLC0415

        dlg = UpdaterDialog(self.services, self._launcher_update, self, runner=self.runner,
                            game_running=self._state in _RUNNING)
        dlg.exec()

    # ============================================================ toasts
    def toast(self, text: str, level: str = "info", **kw: Any) -> None:
        self.toasts.show(text, level, **kw)

    # ============================================================== PLAY
    def _is_safe_fix(self, fix_id: str) -> bool:
        try:
            return bool(self.services.readiness.fix(fix_id).safe)
        except Exception:  # noqa: BLE001
            return False

    def _update_dock(self) -> None:
        checks: tuple[Any, ...] = ()
        try:
            checks = self.services.readiness.checks()
        except Exception:  # noqa: BLE001
            pass
        busy = self._fixing
        self._decision = decide_play(self._state, self._results, checks,
                                     is_safe_fix=self._is_safe_fix, busy=busy)
        d = self._decision
        tip = tr(d.tooltip_key, **dict(d.tooltip_args)) if d.tooltip_key else ""
        self.dock.play_button.set_visual(d.visual, enabled=d.enabled, tooltip=tip)
        key, args = readiness_sentence(self._summary, engine_update=self._engine_update is not None,
                                       running=self._state in _RUNNING)
        level = "ok" if self._state in _RUNNING else self._summary.level()
        link = (tr("play.dock.link_count", ready=self._summary.ready, total=self._summary.total)
                if self._summary.known else tr("play.dock.link"))
        self.dock.set_readiness(level, tr(key, **args), link)
        try:
            env = self.services.config.engine_env()
        except Exception:  # noqa: BLE001
            env = {}
        cfg = {}
        try:
            cfg = self.services.config.snapshot()
        except Exception:  # noqa: BLE001
            pass
        self.dock.set_chips(launch_chips(cfg, env, tr))

    def play_decision(self) -> PlayDecision:
        return self._decision

    def process_state(self) -> ProcessState:
        return self._state

    def _on_busy(self, busy: bool) -> None:
        self.dock.set_progress(None, busy)

    def _on_task_event(self, _name: str, ev: TaskEvent) -> None:
        if ev.kind is TaskKind.PROGRESS and self.runner.is_busy():
            self.dock.set_progress(ev.fraction, True)

    def _on_play(self, visual: PlayVisual) -> None:
        if visual is PlayVisual.PLAY and self._decision.enabled:
            self.start_game()
        elif visual is PlayVisual.FIX_AND_PLAY:
            self.fix_and_play(self._decision.fix_ids)
        elif visual is PlayVisual.STOP:
            self.stop_game()

    def fix_and_play(self, fix_ids: tuple[str, ...]) -> None:
        services = self.services
        self._fixing = True
        self._update_dock()

        def job(emit: Any, cancel: Any) -> Any:
            ctx = services.check_context(cancel=cancel)
            for fid in fix_ids:
                cancel.raise_if_cancelled()
                services.readiness.apply_fix(fid, ctx=ctx, emit=emit)
            return services.readiness.run(ctx=services.check_context(cancel=cancel), emit=emit)

        def done(results: Any) -> None:
            self._fixing = False
            self.toast(tr("play.toast.fixes_done", count=len(fix_ids)), "ok")
            self.set_readiness_results(results)
            if self._decision.visual is PlayVisual.PLAY and self._decision.enabled:
                self.start_game()

        def failed(exc: BaseException) -> None:
            self._fixing = False
            self._update_dock()
            self.toast(tr("play.toast.fix_failed", error=str(exc) or type(exc).__name__), "err",
                       action_text=tr("shell.banner.readiness.action"), on_action=lambda: self.navigate("setup"))

        self.runner.submit(job, name="fix_and_play", on_done=done, on_error=failed)

    def start_game(self) -> None:
        if self._state is not ProcessState.IDLE:
            return
        services = self.services
        preset = self._cfg("active_preset") or None
        self._set_state(ProcessState.STARTING)
        self.toast(tr("play.toast.starting"), "info", timeout_ms=2500)

        def job(emit: Any, cancel: Any) -> Any:
            spec = services.launcher.build_spec(preset=preset)
            return services.launcher.start(spec, emit=emit)

        def failed(exc: BaseException) -> None:
            self._set_state(services.launcher.state())
            self.toast(tr("play.toast.start_failed", error=str(exc) or type(exc).__name__), "err",
                       timeout_ms=8000)

        self.runner.submit(job, name="launch", on_done=lambda _r: self.poll_process(), on_error=failed)

    def stop_game(self) -> None:
        services = self.services
        self._set_state(ProcessState.STOPPING)

        def job(emit: Any, cancel: Any) -> Any:
            services.launcher.stop(emit=emit)

        self.runner.submit(job, name="stop", on_done=lambda _r: self.poll_process(),
                           on_error=lambda exc: self.toast(
                               tr("play.toast.stop_failed", error=str(exc)), "err"))

    def poll_process(self) -> None:
        try:
            state = self.services.launcher.poll()
        except Exception as exc:  # noqa: BLE001
            log.warning("poll failed: %s", exc)
            return
        self._set_state(state)

    def _set_state(self, state: ProcessState) -> None:
        prev = self._state
        if state is prev:
            self._update_dock()
            return
        self._state = state
        running = state in _RUNNING
        self.backdrop.set_paused("game", running)
        if state is ProcessState.RUNNING and prev is not ProcessState.RUNNING:
            game = None
            try:
                game = self.services.launcher.running()
            except Exception:  # noqa: BLE001
                pass
            if game is not None and game.external:
                self.toast(tr("play.toast.external"), "info")
            elif self._cfg("ui.minimize_on_play", True) and self.isVisible():
                self.showMinimized()
        if state is ProcessState.IDLE and prev in _RUNNING:
            code = None
            try:
                code = self.services.launcher.exit_code()
            except Exception:  # noqa: BLE001
                pass
            if code not in (None, 0):
                self._last_exit_reported = code
                self.toast(tr("play.toast.exited", code=code), "warn")
            else:
                self.toast(tr("play.toast.stopped"), "ok")
            self._update_banners()
        self._set_poll_interval()
        self._update_dock()
        self.bus.processStateChanged.emit(state)

    def _set_poll_interval(self) -> None:
        if not hasattr(self, "_poll"):
            return
        hidden = (not self.isVisible()) or bool(self.windowState() & Qt.WindowState.WindowMinimized)
        ms = int(theme.MOTION["poll.hidden.ms" if hidden else "poll.visible.ms"])
        if self._poll.interval() != ms or not self._poll.isActive():
            self._poll.start(ms)

    def poll_interval(self) -> int:
        return self._poll.interval()


__all__ = ["MainWindow", "ShellBus", "StubPage"]
