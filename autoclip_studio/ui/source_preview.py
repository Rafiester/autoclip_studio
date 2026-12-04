from __future__ import annotations

from collections.abc import Callable
from math import gcd
import re

from PySide6.QtCore import QAbstractAnimation, QRectF, QSize, Qt, Signal, Slot, QVariantAnimation
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from ..process import ProcessManager
from ..worker import FunctionThread
from .icons import lucide_icon
from .motion import MOTION, prefers_reduced_motion
from .theme import SPACING, theme_manager


def duration_text(duration: int) -> tuple[str, str]:
    minutes, seconds = divmod(duration, 60)
    hours, minutes = divmod(minutes, 60)
    clock = f"{hours:02d}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"
    words = f"{hours}h {minutes}m {seconds}s" if hours else f"{minutes}m {seconds}s" if minutes else f"{seconds}s"
    return clock, words


class SourceThumbnail(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(144, 81)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.image = QImage()
        self.fade = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=MOTION.standard_ms)
        self.fade.valueChanged.connect(self.update)
        theme_manager().theme_changed.connect(self.update)

    def display(self, image: QImage | None) -> None:
        self.fade.stop()
        self.image = image if image is not None else QImage()
        self.setAccessibleName("Video thumbnail")
        if not self.image.isNull() and self.isVisible() and not prefers_reduced_motion():
            self.fade.start()
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        bounds = QRectF(self.rect())
        clip = QPainterPath()
        clip.addRoundedRect(bounds, 8, 8)
        painter.setClipPath(clip)
        t = theme_manager().tokens
        painter.fillRect(bounds, QColor(t["bg_elevated"]))
        if not self.image.isNull():
            size = self.image.size().scaled(QSize(self.width(), self.height()), Qt.AspectRatioMode.KeepAspectRatio)
            target = QRectF((self.width() - size.width()) / 2, (self.height() - size.height()) / 2,
                            size.width(), size.height())
            painter.save()
            if self.fade.state() == QAbstractAnimation.State.Running:
                painter.setOpacity(float(self.fade.currentValue()))
            painter.drawImage(target, self.image)
            painter.restore()


def source_aspect(width: int, height: int) -> str:
    if width <= 0 or height <= 0:
        return ""
    divisor = gcd(width, height)
    return f"{width // divisor}:{height // divisor}"


def aspect_from_resolution(resolution: str) -> str:
    match = re.fullmatch(r"(\d+)\s*[x×]\s*(\d+)", resolution)
    return source_aspect(*map(int, match.groups())) if match else ""


class SourcePreviewCard(QFrame):
    """Compact source presentation with shared latest-request handling."""

    presentation_changing = Signal()
    state_changed = Signal(str)
    metadata_changed = Signal(object)
    partial_ready = Signal(object)
    idle = Signal()

    def __init__(self) -> None:
        super().__init__(objectName="projectSourceDetails")
        self.setStyleSheet("QFrame#projectSourceDetails { background: transparent; }")
        self.thread: FunctionThread | None = None
        self.manager: ProcessManager | None = None
        self._running_key = None
        self._pending = False
        self.state = "empty"
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, SPACING["xs"], 0, SPACING["xs"])
        layout.setSpacing(SPACING["ms"])
        self.glyph = QLabel()
        self.glyph.setFixedSize(18, 18)
        layout.addWidget(self.glyph, alignment=Qt.AlignmentFlag.AlignVCenter)
        self.thumbnail = SourceThumbnail()
        layout.addWidget(self.thumbnail, alignment=Qt.AlignmentFlag.AlignVCenter)
        body = QVBoxLayout()
        body.setSpacing(SPACING["xs"])
        self.status = self._label("videoPreviewStatus")
        self.status.setAccessibleName("Source preview status")
        theme_manager().theme_changed.connect(self._apply_theme)
        body.addWidget(self.status)
        self.title = self._label("videoPreviewTitle")
        self.title.setWordWrap(False)
        self._full_title = ""
        self.channel = self._label("videoPreviewChannel")
        self.stats = self._label("videoPreviewDetail")
        self.additional = self._label("videoPreviewDetail")
        self.details = (self.title, self.channel, self.stats, self.additional)
        for label in self.details:
            body.addWidget(label)
        layout.addLayout(body, 1)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide_title()

    def _elide_title(self) -> None:
        self.title.setText(self.title.fontMetrics().elidedText(
            self._full_title, Qt.TextElideMode.ElideRight, self.title.width(),
        ))

    @staticmethod
    def _label(name: str) -> QLabel:
        label = QLabel(objectName=name, textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        return label

    def present(self, state: str, status: str, *, title: str = "", channel: str = "",
                stats: str = "", additional: str = "", image: QImage | None = None) -> None:
        self.presentation_changing.emit()
        self.state = state
        if state == "empty":
            status = "Add a video to get started."
        self.status.setText(status)
        self.status.setToolTip(status)
        self.status.setVisible(state != "ready")
        self.glyph.setVisible(state != "ready")
        self.thumbnail.display(image)
        self.thumbnail.setVisible(not self.thumbnail.image.isNull())
        self._full_title = title
        for label, value in zip(self.details, (title, channel, stats, additional)):
            label.setText(value)
            label.setAccessibleName(value)
            label.setToolTip(value)
            label.setVisible(bool(value))
        self._apply_theme()
        self._elide_title()
        self.state_changed.emit(state)

    def _apply_theme(self, _resolved: str = "") -> None:
        tokens = theme_manager().tokens
        key = "semantic_danger_fg" if self.state in {"invalid", "failed"} else "text_secondary"
        self.status.setStyleSheet(f"color: {tokens[key]};")
        icon = "alert-circle" if self.state in {"invalid", "failed"} else "film"
        self.glyph.setPixmap(lucide_icon(icon, tokens[key], 18).pixmap(QSize(18, 18), self.glyph.devicePixelRatioF()))

    @property
    def busy(self) -> bool:
        return self.thread is not None

    def cancel(self) -> None:
        self._pending = False
        if self.manager:
            self.manager.cancel()

    def request(self, key, load: Callable[[ProcessManager], object], operation: str) -> None:
        if self.thread is not None:
            self._pending = True
            return
        manager = ProcessManager()
        self.manager = manager
        self._running_key = key
        self.thread = FunctionThread(lambda: load(manager), self, operation=operation)
        self.partial_ready.connect(self._on_partial)
        self.thread.succeeded.connect(self._ready)
        self.thread.failed.connect(self._failed)
        self.thread.finished.connect(self._finished)
        self.thread.start()

    @Slot(object)
    def _on_partial(self, _payload: object) -> None:
        return None

    def result_is_current(self, key) -> bool:
        return self.manager is not None and not self.manager.is_cancelled() and self._running_key == key

    @Slot()
    def _finished(self) -> None:
        try:
            self.partial_ready.disconnect(self._on_partial)
        except (RuntimeError, TypeError):
            pass
        self.thread.deleteLater()
        self.thread = None
        self.manager = None
        self._running_key = None
        if self._pending:
            self._pending = False
            self._fetch()
        else:
            self.idle.emit()
