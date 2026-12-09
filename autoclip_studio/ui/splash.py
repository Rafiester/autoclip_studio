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
    QVariantAnimation,
)
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..paths import LOG_DIR, SETTINGS_PATH, asset_path
from .motion import prefers_reduced_motion
from .theme import DARK_TOKENS, LIGHT_TOKENS, TYPOGRAPHY, create_ui_font


SPLASH_LOADING_MESSAGES: tuple[tuple[int, int, str], ...] = (
    (0, 4, "Waking Up the Beast..."),
    (5, 9, "Searching for Brain Cells..."),
    (10, 14, "Brewing Digital Coffee..."),
    (15, 19, "Gathering the Ingredients..."),
    (20, 24, "Equipping the Loadout..."),
    (25, 29, "Crafting the Weapon..."),
    (30, 34, "Feeding the Hamsters..."),
    (35, 39, "Negotiating with FFmpeg..."),
    (40, 44, "Teaching Pixels to Behave..."),
    (45, 49, "Cooking Something Suspicious..."),
    (50, 54, "Convincing the GPU to Cooperate..."),
    (55, 59, "Summoning the Timeline..."),
    (60, 64, "Unleashing Creative Chaos..."),
    (65, 69, "Entering Goblin Mode..."),
    (70, 74, "Polishing the Madness..."),
    (75, 79, "Charging the Last Brain Cell..."),
    (80, 84, "Trusting the Process..."),
    (85, 89, "Almost Too Powerful..."),
    (90, 94, "Preparing for Absolute Cinema..."),
    (95, 99, "One Last Questionable Decision..."),
    (100, 100, "Let's Cook."),
)

SPLASH_ALT_MESSAGES: tuple[str, ...] = (
    "Deploying Tactical Brain Cells...",
    "Bribing the Render Engine...",
    "Calculating Questionable Decisions...",
    "Turning Chaos Into Content...",
    "Downloading More Patience...",
    "Unpacking the Secret Sauce...",
    "Summoning Unreasonable Power...",
    "Performing Digital Witchcraft...",
    "Warming Up the Clip Factory...",
    "Making FFmpeg Behave...",
    "Letting the CPU Cook...",
    "Preparing Maximum Cinema...",
)


def splash_message_for_progress(progress: float | None) -> tuple[int, str]:
    """Return `(range_index, humorous_message)` for a normalized 0..1 startup progress value."""
    pct = 0 if progress is None else max(0, min(100, int(round(float(progress) * 100))))
    for idx, (lo, hi, message) in enumerate(SPLASH_LOADING_MESSAGES):
        if lo <= pct <= hi:
            return idx, message
    return len(SPLASH_LOADING_MESSAGES) - 1, SPLASH_LOADING_MESSAGES[-1][2]


def _detect_initial_theme_mode() -> str:
    """Read saved appearance preference quickly without loading full SettingsStore/dependencies."""
    try:
        if SETTINGS_PATH.is_file():
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            mode = str(data.get("appearance") or "light").lower()
            if mode in {"light", "dark"}:
                return mode
            if mode == "system":
                app = QApplication.instance()
                if app is not None:
                    hints = app.styleHints()
                    scheme = getattr(hints, "colorScheme", None)
                    if callable(scheme):
                        try:
                            if scheme() == Qt.ColorScheme.Dark:
                                return "dark"
                        except Exception:
                            pass
                return "light"
    except Exception:
        pass
    return "light"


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
    """Compact frameless startup splash with logo, Poppins typography, dynamic messages, and 6px rounded progress bar."""

    WIDTH = 440
    HEIGHT = 212
    _PAD_X = 24
    _PAD_Y = 24
    _LOGO_BOX = 56
    _BAR_HEIGHT = 6.0
    _CORNER_RADIUS = 16.0

    def __init__(self, *, app_version: str = "1.0.0", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._app_version = app_version
        self._theme_mode = _detect_initial_theme_mode()
        self._tokens = LIGHT_TOKENS if self._theme_mode == "light" else DARK_TOKENS
        self._reduced_motion = prefers_reduced_motion()

        self._bucket_index, self._status = splash_message_for_progress(0.0)
        self._progress: float = 0.0
        self._display_progress: float = 0.0
        self._phase = 0.0
        self._alt_index = 0
        self._error_mode = False
        self._fade_anim: QPropertyAnimation | None = None
        self._bar_anim: QVariantAnimation | None = None
        self._text_anim: QPropertyAnimation | None = None
        self._log_path = LOG_DIR / "autoclip.log"

        self.setObjectName("startupSplashScreen")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.SplashScreen
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setStyleSheet("QWidget#startupSplashScreen { background: transparent; border: none; }")
        self.setFixedSize(self.WIDTH, self.HEIGHT)
        self._center_on_screen()

        self._logo_pixmap = QPixmap()
        for candidate in ("symbol.png", "AutoClipTrans.png", "autoclip.ico"):
            p = asset_path(candidate)
            if p.is_file():
                pm = QPixmap(str(p))
                if not pm.isNull():
                    self._logo_pixmap = pm
                    break

        root = QVBoxLayout(self)
        root.setContentsMargins(self._PAD_X, self._PAD_Y, self._PAD_X, self._PAD_Y)
        root.setSpacing(0)

        # Reserved vertical slot for centered painted logo & ring (56 px)
        self._logo_slot = QWidget()
        self._logo_slot.setStyleSheet("background: transparent; border: none;")
        self._logo_slot.setFixedHeight(self._LOGO_BOX)
        root.addWidget(self._logo_slot)

        root.addSpacing(12)

        self.title_label = QLabel("AutoClip Studio")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_label.setFont(create_ui_font(pixel_size=24, weight=400))
        self.title_label.setStyleSheet(
            f"color: {self._tokens['text_primary']}; background: transparent; border: none; font-weight: 400;"
        )
        root.addWidget(self.title_label)

        root.addSpacing(20)

        progress_row = QHBoxLayout()
        progress_row.setContentsMargins(0, 0, 0, 0)
        progress_row.setSpacing(12)

        self.status_label = QLabel(self._status)
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.status_label.setFont(create_ui_font(pixel_size=13, weight=400))
        self.status_label.setMinimumWidth(self.WIDTH - (2 * self._PAD_X) - 64)
        self.status_label.setStyleSheet(
            f"color: {self._tokens['text_secondary']}; background: transparent; border: none; font-weight: 400;"
        )
        self._status_opacity = QGraphicsOpacityEffect(self.status_label)
        self._status_opacity.setOpacity(1.0)
        self.status_label.setGraphicsEffect(self._status_opacity)

        self.percent_label = QLabel("0%")
        self.percent_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        pct_font = create_ui_font(pixel_size=13, weight=500)
        self.percent_label.setFont(pct_font)
        self.percent_label.setFixedWidth(max(44, QFontMetrics(pct_font).horizontalAdvance("100%") + 6))
        self.percent_label.setStyleSheet(
            f"color: {self._tokens['text_secondary']}; background: transparent; border: none; font-weight: 500;"
        )

        progress_row.addWidget(self.status_label, 1)
        progress_row.addWidget(self.percent_label, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(progress_row)

        root.addSpacing(8)

        # Reserved slot for fully rounded 6 px progress bar
        self._bar_slot = QWidget()
        self._bar_slot.setStyleSheet("background: transparent; border: none;")
        self._bar_slot.setFixedHeight(int(self._BAR_HEIGHT))
        root.addWidget(self._bar_slot)

        # Error action buttons (only shown on startup failure)
        self._error_actions = QWidget()
        self._error_actions.setStyleSheet("background: transparent; border: none;")
        self._error_actions.setVisible(False)
        err_lay = QHBoxLayout(self._error_actions)
        err_lay.setContentsMargins(0, 12, 0, 0)
        err_lay.setSpacing(10)
        err_lay.addStretch(1)

        action_font = create_ui_font(*TYPOGRAPHY["body"])
        self.open_logs_btn = QPushButton("Open Logs")
        self.open_logs_btn.setFont(action_font)
        self.open_logs_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_logs_btn.setStyleSheet(
            f"background: {self._tokens['bg_elevated']}; color: {self._tokens['text_primary']};"
            f" border: 1px solid {self._tokens['border_strong']}; border-radius: 6px;"
            f" padding: 6px 14px;"
        )
        self.open_logs_btn.clicked.connect(self._open_logs)

        self.close_btn = QPushButton("Close")
        self.close_btn.setFont(action_font)
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.setStyleSheet(
            f"background: {self._tokens['brand_primary']}; color: {self._tokens['text_on_brand']};"
            f" border: none; border-radius: 6px; padding: 6px 16px;"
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

        self._rotate_timer = QTimer(self)
        self._rotate_timer.setInterval(2500)
        self._rotate_timer.timeout.connect(self._rotate_message)
        if not self._reduced_motion:
            self._rotate_timer.start()

    def _center_on_screen(self) -> None:
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self.move(
                geo.center().x() - self.width() // 2,
                geo.center().y() - self.height() // 2,
            )

    def _tick(self) -> None:
        if self._error_mode:
            return
        self._phase = (self._phase + 0.025) % 1.0
        self.update()

    def _transition_status_text(self, message: str) -> None:
        if message == self._status:
            return
        self._status = message
        if self._reduced_motion or not self.isVisible():
            self.status_label.setText(message)
            self._status_opacity.setOpacity(1.0)
            return
        if self._text_anim is not None:
            self._text_anim.stop()
        self.status_label.setText(message)
        anim = QPropertyAnimation(self._status_opacity, b"opacity", self)
        anim.setDuration(150)
        anim.setStartValue(0.32)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._text_anim = anim
        anim.start()

    def _rotate_message(self) -> None:
        if self._error_mode or self._progress >= 1.0:
            return
        msg = SPLASH_ALT_MESSAGES[self._alt_index % len(SPLASH_ALT_MESSAGES)]
        self._alt_index += 1
        self._transition_status_text(msg)

    def _animate_bar_to(self, target: float) -> None:
        if self._reduced_motion or not self.isVisible():
            self._display_progress = target
            self.update()
            return
        if self._bar_anim is not None:
            self._bar_anim.stop()
        anim = QVariantAnimation(self)
        anim.setDuration(150)
        anim.setStartValue(self._display_progress)
        anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.valueChanged.connect(self._on_bar_step)
        self._bar_anim = anim
        anim.start()

    def _on_bar_step(self, value: object) -> None:
        self._display_progress = float(value)
        self.update()

    def set_progress(self, status: str, progress: float | None = None) -> None:
        clamped = 0.0 if progress is None else max(0.0, min(1.0, float(progress)))
        self._progress = clamped
        pct = int(round(clamped * 100))
        self.percent_label.setText(f"{pct}%")

        bucket, mapped_msg = splash_message_for_progress(clamped)
        if bucket != self._bucket_index:
            self._bucket_index = bucket
            self._transition_status_text(mapped_msg)
            if not self._reduced_motion and pct < 100:
                self._rotate_timer.start()
        if pct >= 100:
            self._rotate_timer.stop()

        self._animate_bar_to(clamped)
        if self._anim_timer.isActive():
            self._phase = (self._phase + 0.02) % 1.0

    def show_error(self, message: str, log_path: Path | None = None) -> None:
        """Stop animation and present actionable startup error controls."""
        self._error_mode = True
        self._anim_timer.stop()
        self._rotate_timer.stop()
        if self._bar_anim is not None:
            self._bar_anim.stop()
        if self._text_anim is not None:
            self._text_anim.stop()
        self._status_opacity.setOpacity(1.0)
        if log_path is not None:
            self._log_path = log_path
        cleaned = (message or "Unexpected startup failure.").strip()
        if len(cleaned) > 160:
            cleaned = cleaned[:157].rstrip() + "..."
        self.status_label.setWordWrap(True)
        self.status_label.setText(f"Startup failed: {cleaned}")
        self.status_label.setStyleSheet(f"color: {self._tokens['semantic_danger_fg']}; background: transparent;")
        self.percent_label.setVisible(False)
        self._bar_slot.setVisible(False)
        self._error_actions.setVisible(True)
        self.setFixedHeight(252)
        self._center_on_screen()
        self.update()

    def _open_logs(self) -> None:
        target = self._log_path if self._log_path.exists() else LOG_DIR
        target.parent.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.resolve())))

    def finish_with(self, target_window: QWidget) -> None:
        """Close the splash smoothly once the main window is visible."""
        self._anim_timer.stop()
        self._rotate_timer.stop()
        if self._bar_anim is not None:
            self._bar_anim.stop()
        if self._text_anim is not None:
            self._text_anim.stop()
        if self._reduced_motion:
            self.close()
            target_window.raise_()
            target_window.activateWindow()
            return
        anim = QPropertyAnimation(self, b"windowOpacity", self)
        anim.setDuration(150)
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
        w, h = float(self.width()), float(self.height())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        # Guarantee genuinely transparent outer corners on Windows & macOS
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        # Frameless 16px rounded neutral shell with single subtle 1px border
        shell_rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
        shell_path = QPainterPath()
        shell_path.addRoundedRect(shell_rect, self._CORNER_RADIUS, self._CORNER_RADIUS)
        painter.fillPath(shell_path, QColor(t["bg_surface"]))
        painter.setPen(QPen(QColor(t["border_subtle"]), 1.0))
        painter.drawPath(shell_path)

        # Centered logo slot coordinates driven directly by the layout
        logo_geo = self._logo_slot.geometry()
        logo_cx = w / 2.0
        logo_cy = float(logo_geo.center().y()) if logo_geo.isValid() else (self._PAD_Y + self._LOGO_BOX / 2.0)

        if not self._error_mode:
            ring_col = QColor(t["brand_primary"])
            ring_col.setAlpha(45 if self._reduced_motion else 55)
            painter.setPen(QPen(ring_col, 2.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(logo_cx, logo_cy), 26.0, 26.0)

            if not self._reduced_motion:
                arc_col = QColor(t["brand_primary"])
                arc_col.setAlpha(220)
                arc_pen = QPen(arc_col, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
                painter.setPen(arc_pen)
                start_deg = int(self._phase * 360 * 16)
                painter.drawArc(QRectF(logo_cx - 26.0, logo_cy - 26.0, 52.0, 52.0), -start_deg, -95 * 16)

        if not self._logo_pixmap.isNull():
            painter.save()
            dpr = max(1.0, self.devicePixelRatioF())
            target_rect = QRectF(logo_cx - 19.0, logo_cy - 19.0, 38.0, 38.0)
            clip = QPainterPath()
            clip.addRoundedRect(target_rect, 10.0, 10.0)
            painter.setClipPath(clip)
            px = int(round(38.0 * dpr))
            scaled = self._logo_pixmap.scaled(
                px, px, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation,
            )
            scaled.setDevicePixelRatio(dpr)
            painter.drawPixmap(target_rect.toRect(), scaled)
            painter.restore()

        # Fully rounded 6px red progress track synchronized directly with _bar_slot geometry
        if not self._error_mode:
            bar_geo = self._bar_slot.geometry()
            track_x = float(bar_geo.left()) if bar_geo.isValid() else float(self._PAD_X)
            track_y = float(bar_geo.top()) if bar_geo.isValid() else (h - self._PAD_Y - self._BAR_HEIGHT)
            track_w = float(bar_geo.width()) if bar_geo.isValid() else (w - 2.0 * self._PAD_X)
            bar_r = self._BAR_HEIGHT / 2.0
            track_rect = QRectF(track_x, track_y, track_w, self._BAR_HEIGHT)
            track_path = QPainterPath()
            track_path.addRoundedRect(track_rect, bar_r, bar_r)
            painter.fillPath(track_path, QColor(t["bg_elevated"]))

            fill_frac = max(0.0, min(1.0, self._display_progress))
            if fill_frac > 0.0:
                fill_w = max(self._BAR_HEIGHT, track_w * fill_frac)
                fill_rect = QRectF(track_x, track_y, fill_w, self._BAR_HEIGHT)
                painter.setClipPath(track_path)
                fill_path = QPainterPath()
                fill_path.addRoundedRect(fill_rect, bar_r, bar_r)
                painter.fillPath(fill_path, QColor(t["brand_primary"]))

        painter.end()
