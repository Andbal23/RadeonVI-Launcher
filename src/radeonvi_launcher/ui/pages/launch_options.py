# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Gamescope & Overlays page (spec 4.4)."""

from __future__ import annotations

import shutil
from typing import Any

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QSpinBox, QVBoxLayout, QWidget

from radeonvi_launcher.core import gamescope as gs
from radeonvi_launcher.core import linuxenv
from radeonvi_launcher.core.services import Services
from radeonvi_launcher.i18n import tr
from radeonvi_launcher.ui.widgets.base import button, label, no_wheel
from radeonvi_launcher.ui.widgets.card import Card, PageHeader
from radeonvi_launcher.ui.widgets.combo import Combo
from radeonvi_launcher.ui.widgets.dialog import CommandPreview
from radeonvi_launcher.ui.widgets.rows import Row, RowsCard
from radeonvi_launcher.ui.widgets.slider import SliderField
from radeonvi_launcher.ui.widgets.toggle import Toggle


class LaunchOptionsPage(QWidget):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Page")
        self.services = services
        self.shell: Any = None
        self._suppress = False
        self._caps = gs.probe(self.services.run)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(16)

        self.header = PageHeader("", "", self)
        root.addWidget(self.header)

        # Gamescope rows
        self.gs_card = RowsCard("", self)
        self.gs_enabled = Toggle(False, self.gs_card)
        self.gs_out_w, self.gs_out_h = self._spin(0, 16384), self._spin(0, 16384)
        self.gs_game_w, self.gs_game_h = self._spin(0, 16384), self._spin(0, 16384)
        self.gs_refresh = self._spin(0, 1000)
        self.gs_mode = Combo([], self.gs_card)
        self.gs_vrr = Toggle(False, self.gs_card)
        self.gs_hdr = Toggle(False, self.gs_card)
        self.gs_filter = Combo([], self.gs_card)
        self.gs_scaler = Combo([], self.gs_card)
        self.gs_sharpness = SliderField(0, 20, 5, self.gs_card)
        self.gs_limit = self._spin(0, 1000)
        self.gs_wayland = Toggle(False, self.gs_card)
        self.gs_grab = Toggle(False, self.gs_card)
        self.gs_rt = Toggle(False, self.gs_card)
        self.gs_mangoapp = Toggle(False, self.gs_card)
        self.gs_extra = QLineEdit(self.gs_card)
        self.gs_extra.setFixedWidth(220)

        out_pair = self._pair(self.gs_out_w, self.gs_out_h)
        game_pair = self._pair(self.gs_game_w, self.gs_game_h)

        self._rows = {
            "enabled": self.gs_card.add_row(Row("", "", self.gs_enabled, self.gs_card)),
            "output": self.gs_card.add_row(Row("", "", out_pair, self.gs_card)),
            "game": self.gs_card.add_row(Row("", "", game_pair, self.gs_card)),
            "refresh": self.gs_card.add_row(Row("", "", self.gs_refresh, self.gs_card)),
            "mode": self.gs_card.add_row(Row("", "", self.gs_mode, self.gs_card)),
            "vrr": self.gs_card.add_row(Row("", "", self.gs_vrr, self.gs_card)),
            "hdr": self.gs_card.add_row(Row("", "", self.gs_hdr, self.gs_card)),
            "filter": self.gs_card.add_row(Row("", "", self.gs_filter, self.gs_card)),
            "scaler": self.gs_card.add_row(Row("", "", self.gs_scaler, self.gs_card)),
            "sharpness": self.gs_card.add_row(Row("", "", self.gs_sharpness, self.gs_card)),
            "framerate_limit": self.gs_card.add_row(Row("", "", self.gs_limit, self.gs_card)),
            "expose_wayland": self.gs_card.add_row(Row("", "", self.gs_wayland, self.gs_card)),
            "force_grab_cursor": self.gs_card.add_row(Row("", "", self.gs_grab, self.gs_card)),
            "rt": self.gs_card.add_row(Row("", "", self.gs_rt, self.gs_card)),
            "mangoapp": self.gs_card.add_row(Row("", "", self.gs_mangoapp, self.gs_card)),
            "extra_args": self.gs_card.add_row(Row("", "", self.gs_extra, self.gs_card)),
        }
        root.addWidget(self.gs_card)

        # Live command preview
        self.preview_card = Card("", self, icon="terminal")
        self.preview = CommandPreview("", self.preview_card)
        self.preview_issues = label("", "caption", wrap=True, parent=self.preview_card)
        self.preview_card.add(self.preview)
        self.preview_card.add(self.preview_issues)
        root.addWidget(self.preview_card)

        # MangoHud + GameMode
        self.mh_card = RowsCard("", self)
        self.mh_enabled = Toggle(False, self.mh_card)
        self.mh_preset = Combo([], self.mh_card)
        self.btn_mh_edit = button("", "secondary", icon="file-edit", parent=self.mh_card)
        self.mh_rows = {
            "enabled": self.mh_card.add_row(Row("", "", self.mh_enabled, self.mh_card)),
            "preset": self.mh_card.add_row(Row("", "", self.mh_preset, self.mh_card)),
            "edit": self.mh_card.add_row(Row("", "", self.btn_mh_edit, self.mh_card)),
        }
        root.addWidget(self.mh_card)

        self.gm_card = RowsCard("", self)
        self.gm_toggle = Toggle(True, self.gm_card)
        self.gm_row = self.gm_card.add_row(Row("", "", self.gm_toggle, self.gm_card))
        root.addWidget(self.gm_card)
        root.addStretch(1)

        self._wire()
        self.retranslate()
        self._load_state()

    def _spin(self, lo: int, hi: int) -> QSpinBox:
        s = QSpinBox(self.gs_card)
        no_wheel(s)
        s.setRange(lo, hi)
        s.setSpecialValueText("—")
        return s

    def _pair(self, a: QSpinBox, b: QSpinBox) -> QWidget:
        w = QWidget(self.gs_card)
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        h.addWidget(a)
        h.addWidget(label("×", "caption", parent=w))
        h.addWidget(b)
        return w

    def _wire(self) -> None:
        for t in (self.gs_enabled, self.gs_vrr, self.gs_hdr, self.gs_wayland, self.gs_grab, self.gs_rt, self.gs_mangoapp):
            t.toggled.connect(self._save_and_preview)
        for s in (self.gs_out_w, self.gs_out_h, self.gs_game_w, self.gs_game_h, self.gs_refresh, self.gs_limit):
            s.valueChanged.connect(self._save_and_preview)
        for c in (self.gs_mode, self.gs_filter, self.gs_scaler):
            c.currentIndexChanged.connect(self._save_and_preview)
        self.gs_sharpness.valueChanged.connect(self._save_and_preview)
        self.gs_extra.textEdited.connect(self._save_and_preview)
        self.mh_enabled.toggled.connect(self._save_and_preview)
        self.mh_preset.currentIndexChanged.connect(self._save_and_preview)
        self.btn_mh_edit.clicked.connect(self._edit_mangohud)
        self.gm_toggle.toggled.connect(self._save_gamemode)

    def bind_shell(self, shell: Any) -> None:
        self.shell = shell

    def on_shown(self) -> None:
        self._load_state()

    def _load_state(self) -> None:
        self._suppress = True
        try:
            opts = gs.GamescopeOptions.from_config(self.services.config.get("gamescope", {}))
            self.gs_enabled.setChecked(opts.enabled)
            self.gs_out_w.setValue(opts.output_width)
            self.gs_out_h.setValue(opts.output_height)
            self.gs_game_w.setValue(opts.game_width)
            self.gs_game_h.setValue(opts.game_height)
            self.gs_refresh.setValue(opts.refresh)
            self.gs_mode.set_value(opts.mode)
            self.gs_vrr.setChecked(opts.vrr)
            self.gs_hdr.setChecked(opts.hdr)
            self.gs_filter.set_value(opts.filter)
            self.gs_scaler.set_value(opts.scaler)
            self.gs_sharpness.set_value(5 if opts.sharpness is None else opts.sharpness)
            self.gs_limit.setValue(opts.framerate_limit)
            self.gs_wayland.setChecked(opts.expose_wayland)
            self.gs_grab.setChecked(opts.force_grab_cursor)
            self.gs_rt.setChecked(opts.rt)
            self.gs_mangoapp.setChecked(opts.mangoapp)
            self.gs_extra.setText(opts.extra_args)

            mh = self.services.config.get("mangohud", {}) or {}
            self.mh_enabled.setChecked(bool(mh.get("enabled", False)))
            self.mh_preset.set_value(str(mh.get("preset", "portwatch") or "portwatch"))

            env = self.services.config.engine_env()
            self.gm_toggle.setChecked(env.get("LARP_GAMEMODE", "1") != "0")
            self.gs_enabled.setEnabled(self._caps.available)
            if not self._caps.available:
                self._rows["enabled"].set_value(tr("launch.gamescope.missing"))
            elif self._caps.version:
                self._rows["enabled"].set_value(tr("launch.gamescope.version", version=self._caps.version))
            self._update_preview(opts, mh)
        finally:
            self._suppress = False

    def _current_options(self) -> gs.GamescopeOptions:
        return gs.GamescopeOptions(
            enabled=self.gs_enabled.isChecked(),
            output_width=self.gs_out_w.value(),
            output_height=self.gs_out_h.value(),
            game_width=self.gs_game_w.value(),
            game_height=self.gs_game_h.value(),
            refresh=self.gs_refresh.value(),
            mode=str(self.gs_mode.value() or "fullscreen"),
            vrr=self.gs_vrr.isChecked(),
            hdr=self.gs_hdr.isChecked(),
            filter=str(self.gs_filter.value() or ""),
            scaler=str(self.gs_scaler.value() or "auto"),
            sharpness=self.gs_sharpness.value() if self.gs_filter.value() in ("fsr", "nis") else None,
            framerate_limit=self.gs_limit.value(),
            expose_wayland=self.gs_wayland.isChecked(),
            force_grab_cursor=self.gs_grab.isChecked(),
            rt=self.gs_rt.isChecked(),
            mangoapp=self.gs_mangoapp.isChecked(),
            extra_args=self.gs_extra.text(),
        )

    def _save_and_preview(self, *_args: Any) -> None:
        if self._suppress:
            return
        opts = self._current_options()
        mh = {
            "enabled": self.mh_enabled.isChecked(),
            "preset": str(self.mh_preset.value() or "portwatch"),
            "custom_config": bool((self.services.config.get("mangohud", {}) or {}).get("custom_config", False)),
        }
        self.services.config.set("gamescope", opts.to_config())
        self.services.config.set("mangohud", mh)
        self.services.config.save()
        if mh["enabled"] and not mh["custom_config"]:
            gs.write_mangohud_conf(self.services.paths, mh["preset"], log_dir=self.services.paths.logs_dir)
        if self.shell is not None:
            self.shell.bus.configChanged.emit("gamescope")
        self._update_preview(opts, mh)

    def _save_gamemode(self, checked: bool) -> None:
        if self._suppress:
            return
        doc = linuxenv.LinuxEnvDocument.load(self.services.paths.linux_env)
        doc.update_managed({"LARP_GAMEMODE": "1" if checked else "0"})
        linuxenv.save(doc, self.services.paths.linux_env, backup_path=self.services.paths.linux_env_backup)
        if self.shell is not None:
            self.shell.bus.configChanged.emit("LARP_GAMEMODE")

    def _update_preview(self, opts: gs.GamescopeOptions, mh: dict[str, Any]) -> None:
        caps = self._caps if self._caps.available else gs.GamescopeCaps.assume_modern()
        plan = gs.hud_plan(opts, mh, config_path=self.services.paths.mangohud_conf, caps=caps)
        preset = str(self.services.config.get("preset", "4k-hdr") or "4k-hdr")
        inner = ["bash", "scripts/run-linux.sh", f"--{preset.split('-')[0]}" if "-" in preset else "--4k"]
        if plan.run_linux_hud:
            inner.append("--hud")
        if opts.enabled:
            cmd = gs.build(gs.with_hud(opts, plan), caps)
            argv = [*cmd.argv, *inner]
            issues = list(cmd.issues)
        else:
            argv = inner
            issues = list(gs.validate(opts))
        self.preview.set_command(gs.preview(argv, home=self.services.paths.home))
        self.preview_issues.setText(" ".join(tr(i) for i in issues))
        self.preview_issues.setVisible(bool(issues))

    def _edit_mangohud(self) -> None:
        conf = self.services.paths.mangohud_conf
        if not conf.is_file():
            gs.write_mangohud_conf(self.services.paths, str(self.mh_preset.value() or "portwatch"))
        self.services.config.set("mangohud.custom_config", True)
        self.services.config.save()
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(conf)))

    def retranslate(self) -> None:
        self.header.set_texts(tr("launch.title"), tr("launch.subtitle"))
        if self.gs_card.header is not None:
            self.gs_card.header.setText(tr("launch.gamescope.section"))
        self._rows["enabled"].set_texts(tr("launch.gamescope.enabled.title"), tr("launch.gamescope.enabled.desc"))
        self._rows["output"].set_texts(tr("launch.gamescope.output.title"), tr("launch.gamescope.output.desc"))
        self._rows["game"].set_texts(tr("launch.gamescope.game.title"), tr("launch.gamescope.game.desc"))
        self._rows["refresh"].set_texts(tr("launch.gamescope.refresh.title"), tr("launch.gamescope.refresh.desc"))
        self._rows["mode"].set_texts(tr("launch.gamescope.mode.title"))
        self._rows["vrr"].set_texts(tr("launch.gamescope.vrr.title"), tr("launch.gamescope.vrr.desc"))
        self._rows["hdr"].set_texts(tr("launch.gamescope.hdr.title"), tr("launch.gamescope.hdr.desc"))
        self._rows["filter"].set_texts(tr("launch.gamescope.filter.title"), tr("launch.gamescope.filter.desc"))
        self._rows["scaler"].set_texts(tr("launch.gamescope.scaler.title"), tr("launch.gamescope.scaler.desc"))
        self._rows["sharpness"].set_texts(tr("launch.gamescope.sharpness.title"), tr("launch.gamescope.sharpness.desc"))
        self._rows["framerate_limit"].set_texts(tr("launch.gamescope.framerate_limit.title"), tr("launch.gamescope.framerate_limit.desc"))
        self._rows["expose_wayland"].set_texts(tr("launch.gamescope.expose_wayland.title"), tr("launch.gamescope.expose_wayland.desc"))
        self._rows["force_grab_cursor"].set_texts(tr("launch.gamescope.force_grab_cursor.title"), tr("launch.gamescope.force_grab_cursor.desc"))
        self._rows["rt"].set_texts(tr("launch.gamescope.rt.title"), tr("launch.gamescope.rt.desc"))
        self._rows["mangoapp"].set_texts(tr("launch.gamescope.mangoapp.title"), tr("launch.gamescope.mangoapp.desc"))
        self._rows["extra_args"].set_texts(tr("launch.gamescope.extra_args.title"), tr("launch.gamescope.extra_args.desc"))

        self.gs_mode.set_items([(m, tr(f"launch.gamescope.mode.{m}")) for m in gs.MODES])
        self.gs_filter.set_items([("", tr("launch.gamescope.filter.default")), *((f, tr(f"launch.gamescope.filter.{f}")) for f in gs.FILTERS)])
        self.gs_scaler.set_items([(s, tr(f"launch.gamescope.scaler.{s}")) for s in gs.SCALERS])
        self.preview_card.set_title(tr("launch.preview.title"))

        if self.mh_card.header is not None:
            self.mh_card.header.setText(tr("launch.mangohud.section"))
        self.mh_rows["enabled"].set_texts(tr("launch.mangohud.enabled.title"), tr("launch.mangohud.enabled.desc"))
        self.mh_rows["preset"].set_texts(tr("launch.mangohud.preset.title"))
        self.mh_rows["edit"].set_texts(tr("launch.mangohud.edit"))
        self.btn_mh_edit.setText(tr("launch.mangohud.edit"))
        self.mh_preset.set_items([(p, tr(f"launch.mangohud.preset.{p}")) for p in gs.MANGOHUD_PRESETS])

        if self.gm_card.header is not None:
            self.gm_card.header.setText(tr("launch.gamemode.section"))
        self.gm_row.set_texts(tr("settings.env.LARP_GAMEMODE.title"), tr("settings.env.LARP_GAMEMODE.desc"))


def create_page(services: Services, parent: QWidget | None = None) -> QWidget:
    return LaunchOptionsPage(services, parent)


__all__ = ["LaunchOptionsPage", "create_page"]
