"""Shared motion tokens and lightweight native Qt animation helpers."""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QParallelAnimationGroup,
    QPoint,
    QPropertyAnimation,
    Qt,
)
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QComboBox, QDialog, QGraphicsOpacityEffect, QWidget


@dataclass(frozen=True, slots=True)
class MotionTokens:
    fast_ms: int = 100
    standard_ms: int = 150
    expand_ms: int = 200
    easing_out: QEasingCurve.Type = QEasingCurve.Type.OutCubic
    easing_in: QEasingCurve.Type = QEasingCurve.Type.InCubic


MOTION = MotionTokens()

_COLLAPSIBLE_ANIM_ATTR = "_autoclip_collapsible_anim"
_DROPDOWN_ANIM_ATTR = "_autoclip_dropdown_anim"
_MODAL_ANIM_ATTR = "_autoclip_modal_anim"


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


def animate_collapsible(
    body: QWidget,
    expand: bool,
    *,
    duration_ms: int = MOTION.expand_ms,
    on_finished: Callable[[], None] | None = None,
) -> None:
    """Smoothly expand or collapse a section body using height + subtle opacity, interrupting cleanly."""
    existing = getattr(body, _COLLAPSIBLE_ANIM_ATTR, None)
    if isinstance(existing, QParallelAnimationGroup):
        existing.stop()
        existing.deleteLater()
        setattr(body, _COLLAPSIBLE_ANIM_ATTR, None)

    if prefers_reduced_motion():
        body.setMaximumHeight(16777215 if expand else 0)
        body.setVisible(expand)
        effect = body.graphicsEffect()
        if isinstance(effect, QGraphicsOpacityEffect):
            effect.setOpacity(1.0)
        if on_finished is not None:
            on_finished()
        return

    effect = body.graphicsEffect()
    if not isinstance(effect, QGraphicsOpacityEffect):
        effect = QGraphicsOpacityEffect(body)
        body.setGraphicsEffect(effect)

    if expand:
        body.setVisible(True)
        body.setMaximumHeight(16777215)
        layout = body.layout()
        if layout is not None:
            layout.activate()
        target_h = max(body.sizeHint().height(), body.minimumSizeHint().height(), 1)
        start_h = body.height() if body.isVisible() and 0 < body.height() < target_h else 0
        start_op = effect.opacity() if start_h > 0 else 0.0
        end_h = target_h
        end_op = 1.0
    else:
        start_h = max(body.height(), body.sizeHint().height(), 0)
        start_op = effect.opacity() if body.isVisible() else 1.0
        end_h = 0
        end_op = 0.0

    group = QParallelAnimationGroup(body)

    h_anim = QPropertyAnimation(body, b"maximumHeight", group)
    h_anim.setDuration(duration_ms)
    h_anim.setStartValue(start_h)
    h_anim.setEndValue(end_h)
    h_anim.setEasingCurve(MOTION.easing_out if expand else MOTION.easing_in)

    op_anim = QPropertyAnimation(effect, b"opacity", group)
    op_anim.setDuration(duration_ms)
    op_anim.setStartValue(start_op)
    op_anim.setEndValue(end_op)
    op_anim.setEasingCurve(MOTION.easing_out if expand else MOTION.easing_in)

    group.addAnimation(h_anim)
    group.addAnimation(op_anim)

    def _done() -> None:
        if expand:
            body.setMaximumHeight(16777215)
            effect.setOpacity(1.0)
        else:
            body.setVisible(False)
            body.setMaximumHeight(16777215)
            effect.setOpacity(1.0)
        if getattr(body, _COLLAPSIBLE_ANIM_ATTR, None) is group:
            setattr(body, _COLLAPSIBLE_ANIM_ATTR, None)
        group.deleteLater()
        if on_finished is not None:
            on_finished()

    group.finished.connect(_done)
    setattr(body, _COLLAPSIBLE_ANIM_ATTR, group)
    group.start()


class _DropdownPopupAnimator(QObject):
    """Subtle fade + 4px slide-in when a QComboBox popup opens, without interfering with native popup handling."""

    def __init__(self, combo: QComboBox) -> None:
        super().__init__(combo)
        self._combo = combo
        self._anim: QParallelAnimationGroup | None = None
        view = combo.view()
        if view is not None and view.window() is not None:
            view.window().installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Show:
            popup = watched if isinstance(watched, QWidget) else None
            if popup is not None and not prefers_reduced_motion():
                if self._anim is not None:
                    self._anim.stop()
                    self._anim.deleteLater()
                    self._anim = None
                end_pos = popup.pos()
                start_pos = QPoint(end_pos.x(), end_pos.y() - 5)
                group = QParallelAnimationGroup(self)

                op_anim = QPropertyAnimation(popup, b"windowOpacity", group)
                op_anim.setDuration(MOTION.standard_ms)
                op_anim.setStartValue(0.0)
                op_anim.setEndValue(1.0)
                op_anim.setEasingCurve(MOTION.easing_out)

                pos_anim = QPropertyAnimation(popup, b"pos", group)
                pos_anim.setDuration(MOTION.standard_ms)
                pos_anim.setStartValue(start_pos)
                pos_anim.setEndValue(end_pos)
                pos_anim.setEasingCurve(MOTION.easing_out)

                group.addAnimation(op_anim)
                group.addAnimation(pos_anim)
                self._anim = group
                group.start()
        elif event.type() == QEvent.Type.Hide:
            popup = watched if isinstance(watched, QWidget) else None
            if self._anim is not None:
                self._anim.stop()
                self._anim.deleteLater()
                self._anim = None
            if popup is not None:
                popup.setWindowOpacity(1.0)
        return super().eventFilter(watched, event)


def attach_dropdown_animation(combo: QComboBox) -> None:
    """Attach subtle popup entrance animation to a QComboBox idempotently."""
    if getattr(combo, _DROPDOWN_ANIM_ATTR, None) is not None:
        return
    animator = _DropdownPopupAnimator(combo)
    setattr(combo, _DROPDOWN_ANIM_ATTR, animator)


def animate_modal_open(dialog: QDialog, *, duration_ms: int = MOTION.standard_ms) -> None:
    """Subtle fade-in when a modal dialog opens."""
    existing = getattr(dialog, _MODAL_ANIM_ATTR, None)
    if isinstance(existing, QPropertyAnimation):
        existing.stop()
        existing.deleteLater()
        setattr(dialog, _MODAL_ANIM_ATTR, None)

    if prefers_reduced_motion():
        dialog.setWindowOpacity(1.0)
        return

    anim = QPropertyAnimation(dialog, b"windowOpacity", dialog)
    anim.setDuration(duration_ms)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(MOTION.easing_out)

    def _cleanup() -> None:
        dialog.setWindowOpacity(1.0)
        if getattr(dialog, _MODAL_ANIM_ATTR, None) is anim:
            setattr(dialog, _MODAL_ANIM_ATTR, None)
        anim.deleteLater()

    anim.finished.connect(_cleanup)
    setattr(dialog, _MODAL_ANIM_ATTR, anim)
    anim.start()
