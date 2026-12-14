# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Offscreen GUI integration tests across MainWindow, all 10 pages, and widgets."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel

from radeonvi_launcher import i18n
from radeonvi_launcher.core import catalog
from radeonvi_launcher.core.services import Services
from radeonvi_launcher.core.types import CheckResult, CheckStatus, ProcessState
from radeonvi_launcher.paths import Paths
from radeonvi_launcher.ui.app import create_app
from radeonvi_launcher.ui.mainwindow import MainWindow, StubPage
from radeonvi_launcher.ui.pages import PAGES
from radeonvi_launcher.ui.widgets.banner import BannerQueue
from radeonvi_launcher.ui.widgets.gallery import WidgetGallery
from radeonvi_launcher.ui.widgets.models import BannerSpec
from radeonvi_launcher.ui.widgets.playbutton import PlayVisual

pytestmark = pytest.mark.gui


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    inst = QApplication.instance()
    if isinstance(inst, QApplication):
        return inst
    return create_app([])


def _fake_services(tmp_path: Path) -> Services:
    paths = Paths.from_env({}, home=str(tmp_path))
    paths.state_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    paths.engine_data_root.mkdir(parents=True, exist_ok=True)
    paths.engine_cache_root.mkdir(parents=True, exist_ok=True)
    return Services.fake(paths)


def _pump(ms: int = 10) -> None:
    app = QApplication.instance()
    if app is not None:
        app.processEvents()


def test_update_restart_cleans_frozen_environment(qapp: QApplication, tmp_path: Path, monkeypatch) -> None:
    from radeonvi_launcher.ui.updater_dialog import UpdaterDialog

    target = tmp_path / "RadeonVI Launcher"
    target.touch()
    monkeypatch.setenv("APPIMAGE", str(target))
    monkeypatch.setenv("APPDIR", "/tmp/.mount_RadeonCurrent")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/.mount_RadeonCurrent/usr/bin/radeonvi-launcher/_internal")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/opt/host/lib")
    monkeypatch.setenv("_PYI_APPLICATION_HOME_DIR", "/tmp/.mount_RadeonCurrent")
    dialog = UpdaterDialog(_fake_services(tmp_path), None)
    try:
        dialog._done(target)
        with patch("os.execve") as execute, patch("os.execv") as inherited:
            dialog.restart.click()
        inherited.assert_not_called()
        execute.assert_called_once()
        path, argv, env = execute.call_args.args
        assert path == argv[0] == str(target)
        assert env["LD_LIBRARY_PATH"] == "/opt/host/lib"
        assert not {"LD_LIBRARY_PATH_ORIG", "APPDIR", "APPIMAGE", "_PYI_APPLICATION_HOME_DIR"} & env.keys()
        with patch("os.execve", side_effect=OSError("cannot restart")):
            dialog.restart.click()
        assert "cannot restart" in dialog.stage.text()
        assert dialog.restart.isEnabled()
    finally:
        dialog.close()


def test_mainwindow_navigates_all_pages_no_stubs(qapp: QApplication, tmp_path: Path) -> None:
    svc = _fake_services(tmp_path)
    win = MainWindow(svc, start_page="play")
    try:
        win.resize(1280, 800)
        win.show()
        _pump()
        for spec in PAGES:
            win.navigate(spec.id, animate=False)
            _pump()
            w = win.page_widget(spec.id)
            assert w is not None, f"page {spec.id} missing"
            assert not isinstance(w, StubPage), f"page {spec.id} loaded StubPage: {getattr(w, 'error', '')}"
            win.runner.wait(3000)
            _pump()
    finally:
        win.runner.wait(3000)
        win.close()
        _pump()


def test_wide_profile_updates_play_and_dock(qapp: QApplication, tmp_path: Path) -> None:
    svc = _fake_services(tmp_path)
    win = MainWindow(svc, start_page="play")
    try:
        page = win.page_widget("play")
        assert page.profile.set_value("5120x1440")
        page.profile.activated.emit(page.profile.currentIndex())
        _pump()
        assert svc.config.get("active_preset") == "5120x1440"
        assert page.output.text() == "5120 × 1440"
        assert "32:9" in page.graphics.text()
        assert "5120x1440" in win.dock.chips.items()
    finally:
        win.runner.wait(3000)
        win.close()
        _pump()


def test_play_state_machine_and_external_process(qapp: QApplication, tmp_path: Path) -> None:
    svc = _fake_services(tmp_path)
    # Mark all checks ready so PlayVisual becomes PLAY
    checks = svc.readiness.checks()
    ready = [CheckResult(c.id, CheckStatus.READY, "ok") for c in checks]
    win = MainWindow(svc, start_page="play")
    try:
        win.set_readiness_results(ready)
        assert win.play_decision().visual is PlayVisual.PLAY
        assert win.process_state() is ProcessState.IDLE

        win.start_game()
        win.runner.wait(3000)
        _pump()
        assert win.process_state() is ProcessState.STARTING

        svc.launcher.simulate_running()
        win.poll_process()
        _pump()
        assert win.process_state() is ProcessState.RUNNING
        assert win.play_decision().visual is PlayVisual.STOP

        win.stop_game()
        win.runner.wait(3000)
        _pump()
        assert win.process_state() is ProcessState.STOPPING

        svc.launcher.simulate_exit(0)
        win.poll_process()
        _pump()
        assert win.process_state() is ProcessState.IDLE
        assert win.play_decision().visual is PlayVisual.PLAY

        # External process detection
        svc.launcher.simulate_external(pid=9999)
        win.poll_process()
        _pump()
        assert win.process_state() is ProcessState.RUNNING
        assert win.play_decision().visual is PlayVisual.STOP
        svc.launcher.simulate_exit(0)
        win.poll_process()
    finally:
        win.runner.wait(3000)
        win.close()
        _pump()


def test_settings_unsaved_fsr4_mip_bias_and_running_block(qapp: QApplication, tmp_path: Path) -> None:
    svc = _fake_services(tmp_path)
    win = MainWindow(svc, start_page="settings")
    try:
        sp = win.page_widget("settings")
        assert sp is not None
        assert not sp.unsaved.isVisible() or sp.draft.count == 0

        # Graphics tab has env.LARP_FSR4; Performance tab has env.LARP_MIP_BIAS; Advanced tab has env.LARP_FSR4_PROVIDER
        sp.tabs.set_current_id(catalog.Tab.GRAPHICS.value, animate=False)
        _pump()
        assert "env.LARP_FSR4" in sp._row_widgets

        sp.tabs.set_current_id(catalog.Tab.PERFORMANCE.value, animate=False)
        _pump()
        assert "env.LARP_MIP_BIAS" in sp._row_widgets

        sp.tabs.set_current_id(catalog.Tab.ADVANCED.value, animate=False)
        _pump()
        assert "env.LARP_FSR4_PROVIDER" in sp._row_widgets

        # Stage an env change and an INI-routed change (with ini_writes enabled)
        sp.draft.ini_writable = True
        sp.draft.set("env.LARP_FSR4", "int8")
        sp.draft.set("ini.directional_shadow_quality", "ultra")
        sp._sync_controls()
        assert sp.draft.count >= 2

        # Simulate game running -> Store.INI is blocked while game runs and UI disables its control
        svc.launcher.simulate_running()
        win.poll_process()
        _pump()
        sp.on_shown()
        assert not sp.draft.state("ini.directional_shadow_quality", game_running=True).enabled
        res_blocked = sp.draft.save(game_running=True)
        assert any(k == "ini.directional_shadow_quality" for k, _ in res_blocked.blocked)
        assert sp.draft.count >= 1

        # Discard resets dirty count
        sp.discard_changes()
        assert sp.draft.count == 0

        # While idle, saving LARP_FSR4 & LARP_MIP_BIAS writes linux.env cleanly
        svc.launcher.simulate_exit(0)
        win.poll_process()
        _pump()
        sp.draft.set("env.LARP_FSR4", "int8")
        sp.draft.set("env.LARP_MIP_BIAS", "auto-soft")
        sp.draft.set("env.LARP_ANISO_MIN", "16")
        sp.save_changes()
        assert sp.draft.count == 0
        from radeonvi_launcher.core import linuxenv  # noqa: PLC0415

        env = linuxenv.read_effective([svc.paths.linux_env])
        assert env.get("LARP_FSR4") == "int8"
        assert env.get("LARP_MIP_BIAS") == "auto-soft"
        assert env.get("LARP_ANISO_MIN") == "16"
    finally:
        win.runner.wait(3000)
        win.close()
        _pump()


def test_banner_queue_priority_and_dismiss(qapp: QApplication) -> None:
    q = BannerQueue()
    q.push(BannerSpec("eng", "engine_update", "info", "Engine", "Update", "Open", "open:engine"))
    q.push(BannerSpec("crash:112", "crash", "err", "Crash", "Exited 112", "Report", "report", dismissible=True))
    q.push(BannerSpec("ready", "readiness", "warn", "Readiness", "Needs action", "Setup", "open:setup"))

    top = q.visible()
    assert top is not None
    assert top.kind == "crash"
    assert len(q) == 3
    assert q.hidden_count() == 2

    q.dismiss("crash:112")
    top2 = q.visible()
    assert top2 is not None
    assert top2.kind == "readiness"
    assert len(q) == 2


def test_language_switch_en_hu_and_no_elision_at_960x620(qapp: QApplication, tmp_path: Path) -> None:
    svc = _fake_services(tmp_path)
    # Seed a sample lab run + log file so Console / Labs / Caches render real rows too
    svc.paths.latest_play_log.parent.mkdir(parents=True, exist_ok=True)
    (svc.paths.logs_dir / "play-sample.log").write_text(
        "larp: FSR 4 int8 active\nno vkd3d-proton found\n",
        encoding="utf-8",
    )
    (svc.paths.engine_data_root / "lab_runs.json").write_text(
        json.dumps([{"id": "run-1", "preset": "portwatch-rt", "performance": {"avg_fps": 62.5}}]),
        encoding="utf-8",
    )

    win = MainWindow(svc, start_page="play")
    try:
        for w, h in ((1280, 800), (960, 620)):
            win.resize(w, h)
            win.show()
            for lang in ("hu", "en"):
                win.set_language(lang)
                assert i18n.current_language() == lang
                for spec in PAGES:
                    win.navigate(spec.id, animate=False)
                    _pump()
                    pw = win.page_widget(spec.id)
                    assert pw is not None
                    # Verify non-wrapping short labels aren't clipped to empty
                    for lbl in pw.findChildren(QLabel):
                        if lbl.isVisible() and lbl.text() and not lbl.wordWrap():
                            assert lbl.width() >= 1 or lbl.text() == ""
            win.runner.wait(3000)
    finally:
        win.runner.wait(3000)
        win.close()
        _pump()


def test_widget_gallery_instantiates(qapp: QApplication) -> None:
    gal = WidgetGallery()
    try:
        gal.show()
        _pump()
        assert gal.width() > 0
        assert gal.height() > 0
    finally:
        gal.close()
        _pump()


def test_console_doctor_labs_and_caches_pages(qapp: QApplication, tmp_path: Path) -> None:
    svc = _fake_services(tmp_path)
    (svc.paths.logs_dir / "play-doctor.log").write_text(
        "larp: blobs-0123456789abcdef\nno vkd3d-proton found\n",
        encoding="utf-8",
    )
    frame_csv = tmp_path / "mangohud.csv"
    lines = ["os,cpu,gpu,ram,kernel,driver,cpusched", "linux,amd,amd,16,6.1,radv,eevdf", "frametime"]
    lines.extend(["16.6"] * 350)
    frame_csv.write_text("\n".join(lines), encoding="utf-8")
    (svc.paths.engine_data_root / "lab_runs.json").write_text(
        json.dumps([
            {
                "id": "run-pw-1",
                "preset": "portwatch-rt",
                "started_at": 1700000000,
                "ended_at": 1700000360,
                "rt": "on",
                "settings_summary": {
                    "resolution": "3840x2160",
                    "display": "HDR10",
                    "upscaler": "FSR Quality",
                    "frame_gen": "Off",
                },
                "performance": {"avg_fps": 60.2, "p1_low_fps": 48.1, "p01_low_fps": 40.0},
                "attachments": {"mangohud": {"path": str(frame_csv)}, "screenshots": []},
            }
        ]),
        encoding="utf-8",
    )
    (svc.paths.engine_cache_root / "pipelines" / "blobs-0123456789abcdef").mkdir(parents=True)
    (svc.paths.engine_cache_root / "pipelines" / "blobs-fedcba9876543210").mkdir(parents=True)

    win = MainWindow(svc, start_page="console")
    try:
        win.resize(1280, 800)
        win.show()
        _pump()
        console_pg = win.page_widget("console")
        assert console_pg is not None
        assert not console_pg._doctor_card.isHidden()
        assert console_pg._top_diag is not None
        assert console_pg._top_diag.rule_id == "no_vkd3d"

        win.navigate("labs", animate=False)
        _pump()
        labs_pg = win.page_widget("labs")
        assert labs_pg is not None
        assert labs_pg._run_list.count() == 1
        assert len(labs_pg._chart.series()) == 1

        win.navigate("caches", animate=False)
        win.runner.wait(3000)
        _pump()
        caches_pg = win.page_widget("caches")
        assert caches_pg is not None
        assert caches_pg._report is not None
        assert len(caches_pg._report.folders) == 2
    finally:
        win.runner.wait(3000)
        win.close()
        _pump()



def test_saved_graphics_survive_play_and_fresh_config(qapp: QApplication, tmp_path: Path) -> None:
    from radeonvi_launcher.core.config import LauncherConfig
    from radeonvi_launcher.core.linuxenv import LinuxEnvDocument

    svc = _fake_services(tmp_path)
    svc.config = LauncherConfig(svc.paths, environ={})
    svc.config.set("active_preset", "5120x1440")
    svc.config.save()
    svc.paths.settings_ini.parent.mkdir(exist_ok=True, parents=True)
    original = "upscaler_mode = balanced\nupscaler_sharpening = 0.4\nmotion_blur = on\n"
    svc.paths.settings_ini.write_text(original)
    env = LinuxEnvDocument()
    env.set_managed({"LARP_FRAME_RATE": "60"})
    svc.paths.linux_env.parent.mkdir(exist_ok=True, parents=True)
    svc.paths.linux_env.write_text(env.text() + "export LARP_MIP_BIAS=auto-soft\n")
    win = MainWindow(svc, start_page="play")
    try:
        for name, mode, sharp in [
            ("custom", "quality", "0.7"),
            ("balanced", "balanced", "0.4"),
            ("quality", "quality", "0.4"),
            ("performance", "performance", "0.2"),
            ("custom", "quality", "0.7"),
        ]:
            win.navigate("settings", animate=False)
            page = win.page_widget("settings")
            if name == "custom" and not svc.config.get("graphics.custom"):
                for key, value in [("ini.upscaler_mode", mode), ("ini.upscaler_sharpening", sharp)]:
                    assert page._row_widgets[key][1].set_value(value)
            else:
                page.preset_seg.set_current_id(name, animate=False)
            assert page.draft.dirty
            page.unsaved.save.click()
            assert not page.draft.dirty
            svc.config.reload()
            win.navigate("play", animate=False)
            play = win.page_widget("play")
            assert play.profile.value() == "5120x1440"
            assert name.title() in play.graphics.text()
            assert f"FSR {mode.title()}" in play.graphics.text()
            assert sharp in play.graphics.text()
            fresh = LauncherConfig(svc.paths, environ={})
            draft = catalog.SettingsDraft(paths=svc.paths, config=fresh)
            assert draft.preset() == name
            assert draft.effective("ini.upscaler_mode") == mode
            assert draft.effective("ini.upscaler_sharpening") == sharp
            saved = fresh.engine_env()
            assert saved["LARP_UPSCALER_SCALE"] == catalog.item("ini.upscaler_mode").env_values[mode]
            assert saved["LARP_FRAME_RATE"] == "60"
            if name == "performance":
                assert saved["LARP_MIP_BIAS"] == "off"
            assert svc.paths.settings_ini.read_text() == original
    finally:
        win.runner.wait(3000)
        win.page_widget("settings").draft.discard()
        win.close()


def test_recommendations_respects_effective_env_and_labs_clears_scale(qapp: QApplication, tmp_path: Path) -> None:
    from radeonvi_launcher.core import labs as labs_mod, recommendations as rec_mod
    from radeonvi_launcher.core.linuxenv import LinuxEnvDocument
    from radeonvi_launcher.core.types import GpuInfo, HardwareInfo

    svc = _fake_services(tmp_path)
    svc.hardware._info = HardwareInfo(
        gpus=(GpuInfo("0:3:0", 0x1002, 0x744C, "RX 7900 XTX", "RDNA3", "amdgpu", True, 24 * 1024**3, None, True),),
        primary_index=0,
        session_type="x11",
    )
    rec_svc = rec_mod.RecommendationService(svc)
    svc.extra["recommendations"] = rec_svc
    env = LinuxEnvDocument()
    env.set_managed(
        {
            "LARP_FRAME_RATE": "60",
            "LARP_UPSCALER": "fsr",
            "LARP_UPSCALER_SCALE": "0.6667",
            "LARP_SHARPENING": "0.4",
            "LARP_MIP_BIAS": "auto-soft",
            "LARP_DEPTH_OF_FIELD": "off",
            "LARP_HEAT_HAZE": "off",
            "LARP_MOTION_BLUR": "off",
            "LARP_STREAM_THIN": "off",
            "LARP_FSR4": "int8",
            "LARP_RT_FAST_TRACE": "top",
            "LARP_HEAP_DIRECT": "1",
        }
    )
    svc.paths.linux_env.parent.mkdir(parents=True, exist_ok=True)
    svc.paths.linux_env.write_text(env.text(), encoding="utf-8")

    win = MainWindow(svc, start_page="settings")
    try:
        sp = win.page_widget("settings")
        assert sp is not None
        seen_recs: list[tuple[Any, ...]] = []
        seen_kwargs: list[dict[str, Any]] = []
        orig_recommend = rec_svc.recommend

        def capture_recommend(*args: Any, **kwargs: Any) -> tuple[Any, ...]:
            seen_kwargs.append(kwargs)
            res = orig_recommend(*args, **kwargs)
            seen_recs.append(res)
            return res

        with patch.object(rec_svc, "recommend", side_effect=capture_recommend):
            sp.open_recommendations_dialog()
        assert seen_recs == [()]
        assert seen_kwargs[0]["settings"]["upscaler_mode"] == "quality"
        assert seen_kwargs[0]["settings"]["frame_rate"] == "60"
        assert seen_kwargs[0]["settings"]["upscaler_sharpening"] == "0.4"

        win.navigate("labs", animate=False)
        _pump()
        lp = win.page_widget("labs")
        assert lp is not None
        fake_spec = labs_mod.BenchSpec(
            argv=("python3", "auto-bench.py", "--preset", "portwatch-rt"),
            env={"PATH": "/usr/bin", "RADEONVI_UPSCALER_SCALE": "0.5"},
            cwd=tmp_path,
            log_path=tmp_path / "bench.log",
            game_log_path=tmp_path / "game.log",
            report_path=tmp_path / "report.json",
            preset="portwatch-rt",
            record=True,
            env_overlay={"RADEONVI_UPSCALER_SCALE": "0.5"},
        )
        launched: list[labs_mod.BenchSpec] = []

        def fake_run_bench(spec: labs_mod.BenchSpec, **_kw: Any) -> int:
            launched.append(spec)
            return 0

        with (
            patch.object(lp._labs, "build_bench", return_value=fake_spec),
            patch.object(lp._labs, "run_bench", side_effect=fake_run_bench),
        ):
            lp._start_bench()
            win.runner.wait(3000)
            _pump()
        assert len(launched) == 1
        assert "RADEONVI_UPSCALER_SCALE" not in launched[0].env
        assert "RADEONVI_UPSCALER_SCALE" not in launched[0].env_overlay
    finally:
        win.runner.wait(3000)
        win.close()
        _pump()
