"""Lightweight animated startup splash screen and native launcher splash IPC helpers."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve,
    QPointF,
    QPropertyAnimation,
    QRectF,
    Qt,
    QTimer,
    QUrl,
)
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..paths import LOG_DIR, SETTINGS_PATH, asset_path
from .motion import prefers_reduced_motion
from .theme import DARK_TOKENS, LIGHT_TOKENS, load_bundled_fonts


def _detect_initial_theme_mode() -> str:
    """Read saved appearance preference quickly without loading full SettingsStore/dependencies."""
    try:
        if SETTINGS_PATH.is_file():
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            mode = str(data.get("appearance") or "dark").lower()
            if mode in {"light", "dark"}:
                return mode
    except Exception:
        pass
    app = QApplication.instance()
    if app is not None:
        hints = app.styleHints()
        scheme = getattr(hints, "colorScheme", None)
        if callable(scheme):
            try:
                if scheme() == Qt.ColorScheme.Light:
                    return "light"
            except Exception:
                pass
    return "dark"


def notify_native_launcher_status(status: str, progress: float | None = None) -> None:
    """Write live startup milestone status for the native Windows/macOS pre-launcher splash if active."""
    status_path = os.environ.get("AUTOCLIP_SPLASH_STATUS", "").strip()
    if not status_path:
        return
    try:
        p = Path(status_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        pct_str = "" if progress is None else f"{max(0, min(100, int(round(progress * 100))))}"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(f"{pct_str}|{status.replace('|', ' ').strip()}", encoding="utf-8")
        tmp.replace(p)
    except OSError:
        pass


def signal_native_launcher_ready() -> None:
    """Signal the native Windows/macOS pre-launcher to close its splash cleanly."""
    ready_file = os.environ.get("AUTOCLIP_SPLASH_READY_FILE", "").strip()
    if ready_file:
        try:
            rf = Path(ready_file)
            rf.parent.mkdir(parents=True, exist_ok=True)
            rf.write_text("ready", encoding="utf-8")
        except OSError:
            pass
    event_name = os.environ.get("AUTOCLIP_SPLASH_EVENT", "").strip()
    if event_name and sys.platform == "win32":
        try:
            import ctypes
            EVENT_MODIFY_STATE = 0x0002
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenEventW(EVENT_MODIFY_STATE, False, event_name)
            if handle:
                try:
                    kernel32.SetEvent(handle)
                finally:
                    kernel32.CloseHandle(handle)
        except Exception:
            pass


class StartupSplashScreen(QWidget):
    """Frameless 520x320 animated splash window with real startup milestones and error fallback."""

    WIDTH = 520
    HEIGHT = 320

    def __init__(self, *, app_version: str = "1.0.0", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._font_family = load_bundled_fonts()
        self._theme_mode = _detect_initial_theme_mode()
        self._tokens = LIGHT_TOKENS if self._theme_mode == "light" else DARK_TOKENS
        self._reduced_motion = prefers_reduced_motion()

        self._status = "Initializing application…"
        self._progress: float | None = None
        self._phase = 0.0
        self._error_mode = False
        self._fade_anim: QPropertyAnimation | None = None
        self._log_path = LOG_DIR / "autoclip.log"

        self.setObjectName("startupSplashScreen")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.SplashScreen
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(self.WIDTH, self.HEIGHT)
        self._center_on_screen()

        # Load official logo pixmap once (symbol.png works cleanly across dark & light surfaces)
        self._logo_pixmap = QPixmap()
        for candidate in ("symbol.png", "AutoClipTrans.png", "autoclip.ico"):
            p = asset_path(candidate)
            if p.is_file():
                pm = QPixmap(str(p))
                if not pm.isNull():
                    self._logo_pixmap = pm
                    break

        # Layout for clean typography, version chip, and error action buttons
        root = QVBoxLayout(self)
        root.setContentsMargins(36, 30, 36, 28)
        root.setSpacing(0)

        top_bar = QHBoxLayout()
        top_bar.addStretch(1)
        self.version_label = QLabel(f"v{app_version}")
        ver_font = QFont(self._font_family)
        ver_font.setPixelSize(11)
        ver_font.setWeight(QFont.Weight.Medium)
        self.version_label.setFont(ver_font)
        self.version_label.setStyleSheet(
            f"color: {self._tokens['text_secondary']};"
            f" background: {self._tokens['bg_elevated']};"
            f" border: 1px solid {self._tokens['border_subtle']};"
            f" border-radius: 6px; padding: 2px 8px;"
        )
        top_bar.addWidget(self.version_label)
        root.addLayout(top_bar)

        # Space reserved for painted animated logo reveal (76 px)
        root.addSpacing(86)

        self.title_label = QLabel("AutoClip Studio")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_font = QFont(self._font_family)
        title_font.setPixelSize(24)
        title_font.setWeight(QFont.Weight.Bold)
        self.title_label.setFont(title_font)
        self.title_label.setStyleSheet(f"color: {self._tokens['text_primary']}; background: transparent;")
        root.addWidget(self.title_label)

        root.addSpacing(4)
        self.subtitle_label = QLabel("AI-powered video creation")
        self.subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub_font = QFont(self._font_family)
        sub_font.setPixelSize(13)
        sub_font.setWeight(QFont.Weight.Normal)
        self.subtitle_label.setFont(sub_font)
        self.subtitle_label.setStyleSheet(f"color: {self._tokens['text_secondary']}; background: transparent;")
        root.addWidget(self.subtitle_label)

        root.addStretch(1)

        self.status_label = QLabel(self._status)
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setWordWrap(True)
        status_font = QFont(self._font_family)
        status_font.setPixelSize(12)
        status_font.setWeight(QFont.Weight.Medium)
        self.status_label.setFont(status_font)
        self.status_label.setStyleSheet(f"color: {self._tokens['text_secondary']}; background: transparent;")
        root.addWidget(self.status_label)

        # Space below status for the 4px painted loading track
        root.addSpacing(18)

        # Error action buttons (hidden during normal startup)
        self._error_actions = QWidget()
        self._error_actions.setVisible(False)
        err_lay = QHBoxLayout(self._error_actions)
        err_lay.setContentsMargins(0, 8, 0, 0)
        err_lay.setSpacing(10)
        err_lay.addStretch(1)

        self.open_logs_btn = QPushButton("Open Logs")
        self.open_logs_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_logs_btn.setStyleSheet(
            f"background: {self._tokens['bg_elevated']}; color: {self._tokens['text_primary']};"
            f" border: 1px solid {self._tokens['border_strong']}; border-radius: 7px;"
            f" padding: 6px 14px; font-weight: 600;"
        )
        self.open_logs_btn.clicked.connect(self._open_logs)

        self.close_btn = QPushButton("Close")
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.setStyleSheet(
            f"background: {self._tokens['brand_primary']}; color: {self._tokens['text_on_brand']};"
            f" border: none; border-radius: 7px; padding: 6px 16px; font-weight: 600;"
        )
        self.close_btn.clicked.connect(self.close)

        err_lay.addWidget(self.open_logs_btn)
        err_lay.addWidget(self.close_btn)
        err_lay.addStretch(1)
        root.addWidget(self._error_actions)

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(16)
        self._anim_timer.timeout.connect(self._tick)
        if not self._reduced_motion:
            self._anim_timer.start()

    def _center_on_screen(self) -> None:
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self.move(
                geo.center().x() - self.WIDTH // 2,
                geo.center().y() - self.HEIGHT // 2,
            )

    def _tick(self) -> None:
        if self._error_mode:
            return
        self._phase = (self._phase + 0.025) % 1.0
        self.update()

    def set_progress(self, status: str, progress: float | None = None) -> None:
        self._status = status
        self._progress = None if progress is None else max(0.0, min(1.0, float(progress)))
        self.status_label.setText(status)
        if self._anim_timer.isActive():
            self._phase = (self._phase + 0.02) % 1.0
        self.update()

    def show_error(self, message: str, log_path: Path | None = None) -> None:
        """Stop animation and present actionable startup error controls."""
        self._error_mode = True
        self._anim_timer.stop()
        if log_path is not None:
            self._log_path = log_path
        cleaned = (message or "Unexpected startup failure.").strip()
        if len(cleaned) > 160:
            cleaned = cleaned[:157].rstrip() + "..."
        self.subtitle_label.setVisible(False)
        self.status_label.setText(f"Startup failed: {cleaned}")
        self.status_label.setStyleSheet(f"color: {self._tokens['semantic_danger_fg']}; background: transparent;")
        self._error_actions.setVisible(True)
        self.update()

    def _open_logs(self) -> None:
        target = self._log_path if self._log_path.exists() else LOG_DIR
        target.parent.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.resolve())))

    def finish_with(self, target_window: QWidget) -> None:
        """Smoothly fade out the splash (175 ms OutCubic) once main window is visible."""
        self._anim_timer.stop()
        if self._reduced_motion:
            self.close()
            target_window.raise_()
            target_window.activateWindow()
            return
        anim = QPropertyAnimation(self, b"windowOpacity", self)
        anim.setDuration(175)
        anim.setStartValue(1.0)
        anim.setEndValue(0.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        def _done() -> None:
            self.close()
            self.deleteLater()
            target_window.raise_()
            target_window.activateWindow()

        anim.finished.connect(_done)
        self._fade_anim = anim
        anim.start()

    def paintEvent(self, _event) -> None:
        t = self._tokens
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        # Frameless rounded SaaS shell
        shell_rect = QRectF(1.0, 1.0, self.WIDTH - 2.0, self.HEIGHT - 2.0)
        shell_path = QPainterPath()
        shell_path.addRoundedRect(shell_rect, 16.0, 16.0)
        painter.fillPath(shell_path, QColor(t["bg_surface"]))
        painter.setPen(QPen(QColor(t["border_strong"]), 1.0))
        painter.drawPath(shell_path)

        # Animated subtle Lottie-inspired ring around logo
        logo_cx = self.WIDTH / 2.0
        logo_cy = 82.0
        if not self._error_mode:
            ring_col = QColor(t["brand_primary"])
            ring_col.setAlpha(45 if self._reduced_motion else 65)
            painter.setPen(QPen(ring_col, 2.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(logo_cx, logo_cy), 32.0, 32.0)

            if not self._reduced_motion:
                arc_col = QColor(t["brand_accent"])
                arc_col.setAlpha(200)
                arc_pen = QPen(arc_col, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
                painter.setPen(arc_pen)
                start_deg = int(self._phase * 360 * 16)
                painter.drawArc(QRectF(logo_cx - 32.0, logo_cy - 32.0, 64.0, 64.0), -start_deg, -95 * 16)

        if not self._logo_pixmap.isNull():
            painter.save()
            target_rect = QRectF(logo_cx - 21.0, logo_cy - 21.0, 42.0, 42.0)
            clip = QPainterPath()
            clip.addRoundedRect(target_rect, 11.0, 11.0)
            painter.setClipPath(clip)
            scaled = self._logo_pixmap.scaled(
                84, 84, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation,
            )
            painter.drawPixmap(target_rect.toRect(), scaled)
            painter.restore()

        # Thin animated red loading track at bottom
        if not self._error_mode:
            track_w = self.WIDTH - 96.0
            track_x = 48.0
            track_y = self.HEIGHT - 40.0
            track_rect = QRectF(track_x, track_y, track_w, 4.0)
            track_path = QPainterPath()
            track_path.addRoundedRect(track_rect, 2.0, 2.0)
            painter.fillPath(track_path, QColor(t["bg_elevated"]))

            grad = QLinearGradient(track_x, track_y, track_x + track_w, track_y)
            grad.setColorAt(0.0, QColor(t["brand_primary"]))
            grad.setColorAt(1.0, QColor(t["brand_accent"]))
            painter.setClipPath(track_path)
            if self._progress is not None:
                fill_w = max(8.0, track_w * self._progress)
                fill_rect = QRectF(track_x, track_y, fill_w, 4.0)
            else:
                seg_w = track_w * 0.34
                travel = (track_w + seg_w) * self._phase - seg_w
                fill_rect = QRectF(track_x + travel, track_y, seg_w, 4.0)
            fill_path = QPainterPath()
            fill_path.addRoundedRect(fill_rect, 2.0, 2.0)
            painter.fillPath(fill_path, grad)
        else:
            divider_rect = QRectF(96.0, self.HEIGHT - 74.0, self.WIDTH - 192.0, 1.0)
            painter.fillRect(divider_rect, QColor(t["border_subtle"]))

        painter.end()
