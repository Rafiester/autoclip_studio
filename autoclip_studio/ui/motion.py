"""Safe, localized native Qt motion tokens and non-layout-breaking animation helpers."""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QRectF, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractScrollArea, QPushButton, QScrollArea, QWidget


@dataclass(frozen=True, slots=True)
class MotionTokens:
    fast_ms: int = 110
    standard_ms: int = 140
    expand_ms: int = 170
    easing_out: QEasingCurve.Type = QEasingCurve.Type.OutCubic
    easing_in: QEasingCurve.Type = QEasingCurve.Type.InCubic


MOTION = MotionTokens()

_COLLAPSIBLE_ANIM_ATTR = "_autoclip_collapsible_anim"


def prefers_reduced_motion() -> bool:
    """Return True when the user or environment requests reduced UI motion."""
    if os.environ.get("QT_REDUCE_MOTION", "").strip().lower() in {"1", "true", "yes"}:
        return True
    app = QGuiApplication.instance()
    if app is not None:
        if app.platformName().lower() == "offscreen":
            return True
        hints = app.styleHints()
        use_anims = getattr(hints, "useAnimations", None)
        if callable(use_anims):
            try:
                if not use_anims():
                    return True
            except Exception:
                pass
    if sys.platform == "win32":
        try:
            import ctypes
            enabled = ctypes.c_int(1)
            # SPI_GETCLIENTAREAANIMATION = 0x1042
            if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
                if enabled.value == 0:
                    return True
        except Exception:
            pass
    return False


def _find_scroll_area(widget: QWidget) -> QScrollArea | None:
    cur = widget.parentWidget()
    while cur is not None:
        if isinstance(cur, QScrollArea):
            return cur
        if isinstance(cur, QAbstractScrollArea):
            return None
        cur = cur.parentWidget()
    return None


def _measure_content_height(body: QWidget, content: QWidget | None) -> int:
    target = content if content is not None else body
    parent = body.parentWidget()
    avail_w = 0
    if parent is not None and parent.contentsRect().width() > 0:
        avail_w = parent.contentsRect().width()
    elif body.width() > 0:
        avail_w = body.width()
    layout = target.layout()
    if layout is not None:
        layout.activate()
        if avail_w > 0 and layout.hasHeightForWidth():
            h = layout.totalHeightForWidth(avail_w)
            if h > 0:
                return h
    if avail_w > 0 and target.hasHeightForWidth():
        h = target.heightForWidth(avail_w)
        if h > 0:
            return h
    return max(target.sizeHint().height(), target.minimumSizeHint().height(), 1)


def animate_collapsible(
    body: QWidget,
    expand: bool,
    *,
    content: QWidget | None = None,
    duration_ms: int = MOTION.expand_ms,
) -> None:
    """Smoothly expand or collapse a section body using height-only QPropertyAnimation and scroll stabilization."""
    existing = getattr(body, _COLLAPSIBLE_ANIM_ATTR, None)
    if isinstance(existing, QPropertyAnimation):
        existing.stop()
        existing.deleteLater()
        setattr(body, _COLLAPSIBLE_ANIM_ATTR, None)

    scroll = _find_scroll_area(body)
    saved_scroll = scroll.verticalScrollBar().value() if scroll is not None else None

    if prefers_reduced_motion():
        body.setMaximumHeight(16777215 if expand else 0)
        body.setVisible(expand)
        if scroll is not None and saved_scroll is not None:
            vbar = scroll.verticalScrollBar()
            vbar.setValue(min(saved_scroll, vbar.maximum()))
        return

    if expand:
        start_h = body.height() if body.isVisible() and body.height() > 0 else 0
        # Pin maximumHeight BEFORE showing so Qt never paints or scrolls an unclipped intermediate frame.
        body.setMaximumHeight(start_h)
        body.setVisible(True)
        target_h = _measure_content_height(body, content)
        end_h = max(target_h, start_h + 1)
    else:
        start_h = max(body.height(), 0)
        if not body.isVisible() or start_h == 0:
            body.setVisible(False)
            body.setMaximumHeight(16777215)
            return
        end_h = 0

    anim = QPropertyAnimation(body, b"maximumHeight", body)
    anim.setDuration(duration_ms)
    anim.setStartValue(start_h)
    anim.setEndValue(end_h)
    anim.setEasingCurve(MOTION.easing_out if expand else MOTION.easing_in)

    def _keep_scroll(_value: object) -> None:
        if expand and scroll is not None and saved_scroll is not None:
            vbar = scroll.verticalScrollBar()
            if not vbar.isSliderDown() and vbar.value() != saved_scroll and saved_scroll <= vbar.maximum():
                vbar.setValue(saved_scroll)

    def _done() -> None:
        if expand:
            body.setMaximumHeight(16777215)
            if scroll is not None and saved_scroll is not None:
                vbar = scroll.verticalScrollBar()
                if not vbar.isSliderDown() and saved_scroll <= vbar.maximum():
                    vbar.setValue(saved_scroll)
        else:
            body.setVisible(False)
            body.setMaximumHeight(16777215)
        if getattr(body, _COLLAPSIBLE_ANIM_ATTR, None) is anim:
            setattr(body, _COLLAPSIBLE_ANIM_ATTR, None)
        anim.deleteLater()

    anim.valueChanged.connect(_keep_scroll)
    anim.finished.connect(_done)
    setattr(body, _COLLAPSIBLE_ANIM_ATTR, anim)
    anim.start()


class AnimatedChevronToggle(QPushButton):
    """Collapsible section header button with smooth 0°→90° chevron rotation."""

    def __init__(self, text: str = "", parent: QWidget | None = None, *, chevron_color: str = "") -> None:
        super().__init__(text, parent)
        self.setObjectName("collapsibleHeader")
        self.setCheckable(True)
        self.setChecked(False)
        from .theme import theme_manager
        self._chevron_color = chevron_color or theme_manager().tokens["text_secondary"]
        self._angle = 0.0  # 0 = pointing right, 90 = pointing down
        self._rot_anim = QVariantAnimation(self)
        self._rot_anim.setDuration(MOTION.expand_ms)
        self._rot_anim.setEasingCurve(MOTION.easing_out)
        self._rot_anim.valueChanged.connect(self._on_angle_step)
        self.toggled.connect(self._on_toggled)

    def set_chevron_color(self, color_hex: str) -> None:
        self._chevron_color = color_hex
        self.update()

    def _on_angle_step(self, value: object) -> None:
        self._angle = float(value) if value is not None else 0.0
        self.update()

    def _on_toggled(self, checked: bool) -> None:
        target = 90.0 if checked else 0.0
        if prefers_reduced_motion():
            self._angle = target
            self.update()
            return
        self._rot_anim.stop()
        self._rot_anim.setStartValue(self._angle)
        self._rot_anim.setEndValue(target)
        self._rot_anim.start()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        cx = 20.0
        cy = self.height() / 2.0
        painter.translate(cx, cy)
        painter.rotate(self._angle)
        pen = QPen(QColor(self._chevron_color), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        p = QPainterPath()
        p.moveTo(-2.5, -4.5)
        p.lineTo(2.5, 0.0)
        p.lineTo(-2.5, 4.5)
        painter.drawPath(p)
        painter.end()


class AnimatedHoverButton(QPushButton):
    """Standard QSS-styled QPushButton with a subtle 130 ms hover border/tint transition."""

    def __init__(self, text: str = "", parent: QWidget | None = None, *, objectName: str = "", accent_color: str = "", radius: int = 6) -> None:
        super().__init__(text, parent)
        if objectName:
            self.setObjectName(objectName)
        from .theme import theme_manager
        self._accent_color = accent_color or theme_manager().tokens["brand_primary"]
        self._radius = radius
        self._hover_t = 0.0
        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.setDuration(MOTION.fast_ms)
        self._hover_anim.setEasingCurve(MOTION.easing_out)
        self._hover_anim.valueChanged.connect(self._on_hover_step)

    def _on_hover_step(self, value: object) -> None:
        self._hover_t = float(value) if value is not None else 0.0
        self.update()

    def set_accent_color(self, color_hex: str) -> None:
        self._accent_color = color_hex

    def enterEvent(self, event) -> None:
        if not prefers_reduced_motion() and self.isEnabled():
            self._hover_anim.stop()
            self._hover_anim.setStartValue(self._hover_t)
            self._hover_anim.setEndValue(1.0)
            self._hover_anim.start()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if not prefers_reduced_motion():
            self._hover_anim.stop()
            self._hover_anim.setStartValue(self._hover_t)
            self._hover_anim.setEndValue(0.0)
            self._hover_anim.start()
        else:
            self._hover_t = 0.0
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._hover_t > 0.01 and self.isEnabled():
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            c = QColor(self._accent_color)
            c.setAlphaF(0.18 * self._hover_t)
            painter.setPen(QPen(c, 1.2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(1.0, 1.0, max(1.0, self.width() - 2.0), max(1.0, self.height() - 2.0)), self._radius, self._radius)
            painter.end()


class AnimatedProfileCard(QPushButton):
    """Profile card QPushButton preserving exact QSS geometry with 150 ms hover/selection border transition."""

    def __init__(self, parent: QWidget | None = None, *, accent_color: str = "") -> None:
        super().__init__(parent)
        self.setObjectName("transcriptionProfileCard")
        self.setCheckable(True)
        from .theme import theme_manager
        self._accent_color = accent_color or theme_manager().tokens["brand_primary"]
        self._sel_t = 0.0
        self._sel_anim = QVariantAnimation(self)
        self._sel_anim.setDuration(MOTION.standard_ms)
        self._sel_anim.setEasingCurve(MOTION.easing_out)
        self._sel_anim.valueChanged.connect(self._on_sel_step)
        self.toggled.connect(self._on_toggled)

    def set_accent_color(self, color_hex: str) -> None:
        self._accent_color = color_hex

    def _on_sel_step(self, value: object) -> None:
        self._sel_t = float(value) if value is not None else 0.0
        self.update()

    def _on_toggled(self, checked: bool) -> None:
        if prefers_reduced_motion():
            self._sel_t = 1.0 if checked else 0.0
            self.update()
            return
        self._sel_anim.stop()
        self._sel_anim.setStartValue(self._sel_t)
        self._sel_anim.setEndValue(1.0 if checked else 0.0)
        self._sel_anim.start()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if 0.01 < self._sel_t < 0.99:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            c = QColor(self._accent_color)
            c.setAlphaF(0.65 * self._sel_t)
            painter.setPen(QPen(c, 2.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(1.0, 1.0, max(1.0, self.width() - 2.0), max(1.0, self.height() - 2.0)), 8.0, 8.0)
            painter.end()


class BusySpinner(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(16, 16)
        self._angle = 0
        self._timer = QTimer(self, interval=40)
        self._timer.timeout.connect(self._advance)

    def _advance(self) -> None:
        self._angle = (self._angle - 18) % 360
        self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not prefers_reduced_motion():
            self._timer.start()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event) -> None:
        from .theme import theme_manager

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(theme_manager().tokens["brand_primary"]), 2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawArc(QRectF(self.rect()).adjusted(2, 2, -2, -2), self._angle * 16, 265 * 16)
        painter.end()
