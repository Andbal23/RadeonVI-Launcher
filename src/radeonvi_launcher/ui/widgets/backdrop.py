# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Parallax key-art backdrop with scrims and strict pause rules (spec 3.3).

* Art: the user's own game key art (``<GAME_DIR>/xbs_splash.png``, else
  ``xbs_logo_480.png``), never bundled; otherwise our original low-poly
  ridge (``assets/fallback-backdrop.svg``).
* Two layers (blurred back, sharp front) follow the cursor with damping.
  The idea follows the Backdrop widget in freaky-larp's launcher
  (https://gitlab.com/freaky-larp-group/freaky-larp @1d40a7e, GPL-3.0);
  the pause rules, idle detection, blur and scrims are new.
* Animation is capped at 30 fps and only runs while the cursor moves. It is
  paused (no timers at all) while the game or a bench runs, when the window
  is unfocused/minimized/hidden, or when "Reduce motion" is on, so the
  launcher idles at ~0 % CPU during play.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6.QtCore import QPoint, QPointF, QPropertyAnimation, QRectF, QSize, Qt, QTimer, Property
from PySide6.QtGui import QCursor, QImage, QLinearGradient, QPainter, QPixmap, QRadialGradient
from PySide6.QtWidgets import QWidget

from radeonvi_launcher.ui import icons, theme
from radeonvi_launcher.ui.widgets.base import easing, motion

KEY_ART_NAMES: tuple[str, ...] = ("xbs_splash.png", "xbs_logo_480.png")

#: pause reasons understood by :meth:`Backdrop.set_paused`
PAUSE_REASONS = ("game", "bench", "unfocused", "minimized", "reduce_motion", "hidden", "disabled")


def key_art_path(game_dir: str | Path | None) -> Path | None:
    """First existing key-art file inside ``game_dir`` (read-only lookup)."""
    if not game_dir:
        return None
    root = Path(game_dir)
    for name in KEY_ART_NAMES:
        cand = root / name
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def blur_image(img: QImage, strength: int = 3) -> QImage:
    """Cheap, good-looking blur: repeated smooth down/up scaling."""
    if img.isNull():
        return img
    w, h = img.width(), img.height()
    out = img
    for _ in range(max(1, strength)):
        small = out.scaled(max(2, w // 12), max(2, h // 12), Qt.AspectRatioMode.IgnoreAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
        out = small.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    return out


class Backdrop(QWidget):
    """Full-bleed art behind the content column.

    ``mode`` is ``"hero"`` (Play page scrims) or ``"dim"`` (other pages:
    heavily dimmed so cards stay readable). The transition between the two
    is animated with the page crossfade.
    """

    DEPTH_FRONT = 18.0
    DEPTH_BACK = 7.0
    FRAME_MS = int(1000 / int(theme.MOTION["backdrop.maxFps"]))
    IDLE_POLL_MS = 250

    def __init__(self, parent: QWidget | None = None, *, cache_dir: Path | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self._cache_dir = cache_dir
        self._source: Path | None = None
        self._art = QImage()
        self._is_key_art = False
        self._front = QPixmap()
        self._back = QPixmap()
        self._layer_size = QSize()
        self._offset = [0.0, 0.0]
        self._target = [0.0, 0.0]
        self._last_cursor = QPoint()
        self._paused: set[str] = set()
        self._dim = 0.0  # 0 = hero, 1 = fully dimmed page mode
        self._enabled_art = True
        self._dim_anim = QPropertyAnimation(self, b"dim", self)
        self._dim_anim.setEasingCurve(easing("OutCubic"))
        self._frame = QTimer(self)
        self._frame.setInterval(self.FRAME_MS)
        self._frame.timeout.connect(self._step)
        self._idle = QTimer(self)
        self._idle.setInterval(self.IDLE_POLL_MS)
        self._idle.timeout.connect(self._poll_cursor)
        motion().changed.connect(lambda r: self.set_paused("reduce_motion", r))
        if motion().reduce:
            self._paused.add("reduce_motion")
        self.set_art(None)

    # ------------------------------------------------------------ dim prop
    def _get_dim(self) -> float:
        return self._dim

    def _set_dim(self, v: float) -> None:
        self._dim = v
        self.update()

    dim = Property(float, _get_dim, _set_dim)

    def set_mode(self, mode: str, *, animate: bool = True) -> None:
        target = 0.0 if mode == "hero" else 1.0
        dur = motion().ms("page.ms") if animate else 0
        self._dim_anim.stop()
        if dur and self.isVisible():
            self._dim_anim.setDuration(dur * 2)
            self._dim_anim.setStartValue(self._dim)
            self._dim_anim.setEndValue(target)
            self._dim_anim.start()
        else:
            self._set_dim(target)

    def mode(self) -> str:
        return "hero" if self._dim < 0.5 else "dim"

    # ----------------------------------------------------------------- art
    def set_art_enabled(self, enabled: bool) -> None:
        """Settings > Launcher > "Backdrop art": off shows only the fallback glow."""
        self._enabled_art = enabled
        self.set_paused("disabled", not enabled)
        self.set_art(self._source if enabled else None)

    def set_game_dir(self, game_dir: str | Path | None) -> None:
        self.set_art(key_art_path(game_dir) if self._enabled_art else None)

    def set_art(self, path: Path | None) -> None:
        img = QImage()
        if path is not None:
            img = QImage(str(path))
        self._is_key_art = not img.isNull()
        self._source = path if self._is_key_art else None
        if img.isNull():
            img = self._fallback_image()
        self._art = img
        self._layer_size = QSize()
        self.update()

    def has_key_art(self) -> bool:
        return self._is_key_art

    def _fallback_image(self) -> QImage:
        svg = icons.asset_path("fallback-backdrop.svg")
        try:
            pm = icons.svg_pixmap(svg, 1920, 1080, dpr=1.0)
            return pm.toImage()
        except Exception:  # noqa: BLE001 - art is optional
            return QImage()

    def _blurred(self, img: QImage) -> QImage:
        key = None
        if self._cache_dir is not None and self._source is not None:
            try:
                st = self._source.stat()
                key = hashlib.sha1(f"{self._source}|{st.st_mtime_ns}|{st.st_size}".encode()).hexdigest()[:16]
                cached = self._cache_dir / f"{key}.png"
                if cached.is_file():
                    out = QImage(str(cached))
                    if not out.isNull():
                        return out
            except OSError:
                key = None
        small = img.scaled(960, 540, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                           Qt.TransformationMode.SmoothTransformation)
        out = blur_image(small, 3)
        if key is not None and self._cache_dir is not None:
            try:
                self._cache_dir.mkdir(parents=True, exist_ok=True)
                out.save(str(self._cache_dir / f"{key}.png"), "PNG")
            except OSError:
                pass
        return out

    def _ensure_layers(self) -> None:
        size = self.size()
        if self._art.isNull() or size == self._layer_size or size.isEmpty():
            return
        self._layer_size = QSize(size)
        dpr = self.devicePixelRatioF()
        margin = 1.0 + 2.4 * self.DEPTH_FRONT / max(1, min(size.width(), size.height()))
        cw, ch = int(size.width() * margin * dpr), int(size.height() * margin * dpr)
        front = self._art.scaled(cw, ch, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                 Qt.TransformationMode.SmoothTransformation)
        back = self._blurred(self._art).scaled(int(cw * 1.04), int(ch * 1.04),
                                               Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                               Qt.TransformationMode.SmoothTransformation)
        self._front = QPixmap.fromImage(front)
        self._front.setDevicePixelRatio(dpr)
        self._back = QPixmap.fromImage(back)
        self._back.setDevicePixelRatio(dpr)

    # -------------------------------------------------------------- pause
    def set_paused(self, reason: str, paused: bool) -> None:
        if paused:
            self._paused.add(reason)
        else:
            self._paused.discard(reason)
        self._sync_timers()

    def paused_reasons(self) -> frozenset[str]:
        return frozenset(self._paused)

    def is_animating(self) -> bool:
        return self._frame.isActive()

    def is_polling(self) -> bool:
        return self._idle.isActive()

    def _sync_timers(self) -> None:
        active = not self._paused and self.isVisible()
        if not active:
            self._frame.stop()
            self._idle.stop()
        elif not self._frame.isActive() and not self._idle.isActive():
            self._last_cursor = QCursor.pos()
            self._idle.start()

    def showEvent(self, e: object) -> None:  # noqa: N802
        self._paused.discard("hidden")
        self._sync_timers()

    def hideEvent(self, e: object) -> None:  # noqa: N802
        self._paused.add("hidden")
        self._sync_timers()

    def resizeEvent(self, e: object) -> None:  # noqa: N802
        self._layer_size = QSize()

    # ----------------------------------------------------------- parallax
    def _poll_cursor(self) -> None:
        pos = QCursor.pos()
        if pos != self._last_cursor:
            self._last_cursor = pos
            self._idle.stop()
            self._frame.start()

    def _compute_target(self) -> None:
        pos = self.mapFromGlobal(QCursor.pos())
        w, h = max(1, self.width()), max(1, self.height())
        self._target = [
            max(-1.0, min(1.0, (pos.x() - w / 2) / (w / 2))),
            max(-1.0, min(1.0, (pos.y() - h / 2) / (h / 2))),
        ]

    def _step(self) -> None:
        if self._paused or not self.isVisible():
            self._sync_timers()
            return
        self._compute_target()
        moved = False
        for i in range(2):
            new = self._offset[i] + (self._target[i] - self._offset[i]) * 0.12
            moved |= abs(new - self._offset[i]) > 0.001
            self._offset[i] = new
        if moved:
            self.update()
            return
        # settled: drop back to cheap cursor polling
        if QCursor.pos() == self._last_cursor:
            self._frame.stop()
            self._idle.start()
        self._last_cursor = QCursor.pos()

    # -------------------------------------------------------------- paint
    def _draw_layer(self, p: QPainter, pix: QPixmap, depth: float) -> None:
        dpr = pix.devicePixelRatio() or 1.0
        pw, ph = pix.width() / dpr, pix.height() / dpr
        x = (self.width() - pw) / 2 - self._offset[0] * depth
        y = (self.height() - ph) / 2 - self._offset[1] * depth
        p.drawPixmap(QPointF(x, y), pix)

    def paintEvent(self, _e: object) -> None:  # noqa: N802
        self._ensure_layers()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        w, h = float(self.width()), float(self.height())
        p.fillRect(self.rect(), theme.qcolor("bg.canvas"))
        d = self._dim
        if not self._back.isNull():
            self._draw_layer(p, self._back, self.DEPTH_BACK)
        if not self._front.isNull() and d < 0.999:
            p.setOpacity(1.0 - d)
            self._draw_layer(p, self._front, self.DEPTH_FRONT)
            p.setOpacity(1.0)
        if not self._enabled_art:
            p.fillRect(self.rect(), theme.qcolor("bg.canvas", 0.75))
        self._paint_scrims(p, w, h, d)

    def _paint_scrims(self, p: QPainter, w: float, h: float, d: float) -> None:
        s = theme.SIZES
        hero = 1.0 - d
        # top scrim: 120 px, 85 % -> 0
        top = QLinearGradient(0, 0, 0, s["scrim.top.h"])
        top.setColorAt(0, theme.qcolor("scrim", s["scrim.top.from"]))
        top.setColorAt(1, theme.qcolor("scrim", 0.0))
        p.fillRect(QRectF(0, 0, w, s["scrim.top.h"]), top)
        # bottom scrim: lower 45 %, 0 -> 95 %
        y0 = h * (1 - s["scrim.bottom.frac"])
        bottom = QLinearGradient(0, y0, 0, h)
        bottom.setColorAt(0, theme.qcolor("scrim", 0.0))
        bottom.setColorAt(1, theme.qcolor("scrim", s["scrim.bottom.to"]))
        p.fillRect(QRectF(0, y0, w, h - y0), bottom)
        # left scrim: 55 % width at 70 %
        lw = w * s["scrim.left.frac"]
        left = QLinearGradient(0, 0, lw, 0)
        left.setColorAt(0, theme.qcolor("scrim", s["scrim.left.alpha"] * (0.6 + 0.4 * hero)))
        left.setColorAt(1, theme.qcolor("scrim", 0.0))
        p.fillRect(QRectF(0, 0, lw, h), left)
        if d > 0.001:
            # page mode: deep dim with a faint brand glow kept at the top right
            p.fillRect(QRectF(0, 0, w, h), theme.qcolor("bg.canvas", 0.86 * d))
            glow = QRadialGradient(QPointF(w * 0.92, h * 0.02), max(w, h) * 0.55)
            glow.setColorAt(0, theme.qcolor("brand.red", 0.07 * d))
            glow.setColorAt(1, theme.qcolor("brand.red", 0.0))
            p.fillRect(QRectF(0, 0, w, h), glow)


__all__ = ["KEY_ART_NAMES", "PAUSE_REASONS", "Backdrop", "blur_image", "key_art_path"]
