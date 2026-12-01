from __future__ import annotations

from collections.abc import Callable
from math import gcd
import re

from PySide6.QtCore import QAbstractAnimation, QRect, QRectF, QSize, Qt, Signal, Slot, QVariantAnimation
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from ..process import ProcessManager
from ..worker import FunctionThread
from .icons import lucide_icon
from .motion import MOTION, prefers_reduced_motion
from .theme import theme_manager


def duration_text(duration: int) -> tuple[str, str]:
    minutes, seconds = divmod(duration, 60)
    hours, minutes = divmod(minutes, 60)
    clock = f"{hours:02d}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"
    words = f"{hours}h {minutes}m {seconds}s" if hours else f"{minutes}m {seconds}s" if minutes else f"{seconds}s"
    return clock, words


class SourceThumbnail(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(168, 95)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.image = QImage()
        self.clock = ""
        self.loading = False
        self.fade = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=MOTION.standard_ms)
        self.fade.valueChanged.connect(self.update)
        theme_manager().theme_changed.connect(self.update)

    def display(self, image: QImage | None, clock: str = "", *, loading: bool = False) -> None:
        self.fade.stop()
        self.image = image if image is not None else QImage()
        self.clock = clock
        self.loading = loading
        self.setAccessibleName("Loading video thumbnail" if loading else
                               "Thumbnail unavailable" if self.image.isNull() else "Video thumbnail")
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
        elif not self.loading:
            icon = lucide_icon("film", t["text_secondary"], 24)
            target = QRect(0, 0, 24, 24)
            target.moveCenter(self.rect().center())
            icon.paint(painter, target)
        if self.clock:
            import sys
            font = QFont("Menlo" if sys.platform == "darwin" else "Consolas")
            font.setPixelSize(13)
            font.setBold(True)
            painter.setFont(font)
            width = painter.fontMetrics().horizontalAdvance(self.clock) + 12
            badge = QRectF(self.width() - width - 7, self.height() - 27, width, 20)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(10, 11, 17, 224))
            painter.drawRoundedRect(badge, 4, 4)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, self.clock)


def source_aspect(width: int, height: int) -> str:
    if width <= 0 or height <= 0:
        return ""
    divisor = gcd(width, height)
    return f"{width // divisor}:{height // divisor}"


def aspect_from_resolution(resolution: str) -> str:
    match = re.fullmatch(r"(\d+)\s*[x×]\s*(\d+)", resolution)
    return source_aspect(*map(int, match.groups())) if match else ""


class SourcePreviewCard(QFrame):
    """Fixed-height presentation and latest-request handling shared by source previews."""

    state_changed = Signal(str)
    metadata_changed = Signal(object)
    idle = Signal()

    def __init__(self) -> None:
        super().__init__(objectName="videoPreview")
        self.thread: FunctionThread | None = None
        self.manager: ProcessManager | None = None
        self._running_key = None
        self._pending = False
        self.state = "empty"
        self.setFixedHeight(146)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 9, 10, 9)
        layout.setSpacing(12)
        self.thumbnail = SourceThumbnail()
        layout.addWidget(self.thumbnail, 0, Qt.AlignmentFlag.AlignVCenter)
        body = QVBoxLayout()
        body.setSpacing(2)
        self.status = self._label("videoPreviewStatus")
        self.status.setAccessibleName("Source preview status")
        self.status.setMaximumHeight(65)
        theme_manager().theme_changed.connect(self._color_status)
        body.addWidget(self.status)
        self.skeleton = QWidget(objectName="videoPreviewSkeleton")
        bars = QVBoxLayout(self.skeleton)
        bars.setContentsMargins(0, 6, 0, 0)
        bars.setSpacing(9)
        for width, height in ((168, 11), (108, 8), (138, 8)):
            bar = QFrame(objectName="videoPreviewBar")
            bar.setFixedHeight(height)
            bar.setMaximumWidth(width)
            bars.addWidget(bar)
        body.addWidget(self.skeleton)
        self.title = self._label("videoPreviewTitle")
        self.title.setMaximumHeight(42)
        self.channel = self._label("videoPreviewChannel")
        self.stats = self._label("videoPreviewDetail")
        self.additional = self._label("videoPreviewDetail")
        self.details = (self.title, self.channel, self.stats, self.additional)
        for label in self.details:
            body.addWidget(label)
        body.addStretch()
        layout.addLayout(body, 1)

    @staticmethod
    def _label(name: str) -> QLabel:
        label = QLabel(objectName=name, textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        return label

    def present(self, state: str, status: str, *, title: str = "", channel: str = "",
                stats: str = "", additional: str = "", image: QImage | None = None, clock: str = "") -> None:
        self.state = state
        self.status.setText(status)
        self.status.setToolTip(status)
        self._color_status()
        self.skeleton.setVisible(state == "fetching")
        self.thumbnail.display(image, clock, loading=state == "fetching")
        for label, value in zip(self.details, (title, channel, stats, additional)):
            label.setText(value)
            label.setToolTip(value)
            label.setVisible(bool(value))
        self.state_changed.emit(state)

    def _color_status(self, _resolved: str = "") -> None:
        key = {
            "ready": "semantic_success",
            "invalid": "semantic_danger_fg",
            "failed": "semantic_danger_fg",
        }.get(self.state, "text_secondary")
        self.status.setStyleSheet(f"color: {theme_manager().tokens[key]};")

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
        self.thread.succeeded.connect(self._ready)
        self.thread.failed.connect(self._failed)
        self.thread.finished.connect(self._finished)
        self.thread.start()

    def result_is_current(self, key) -> bool:
        return self.manager is not None and not self.manager.is_cancelled() and self._running_key == key

    @Slot()
    def _finished(self) -> None:
        self.thread.deleteLater()
        self.thread = None
        self.manager = None
        self._running_key = None
        if self._pending:
            self._pending = False
            self._fetch()
        else:
            self.idle.emit()
