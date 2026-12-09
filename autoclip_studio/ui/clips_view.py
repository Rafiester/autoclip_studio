from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from threading import Condition
from typing import Callable

from PySide6.QtCore import QObject, QRectF, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QFont, QIcon, QImage, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QPushButton, QSlider, QVBoxLayout, QWidget,
)

from ..thumbnails import (
    ThumbnailFrameReader, ThumbnailResult, export_thumbnail,
    generate_clip_thumbnail, max_thumbnail_workers,
)
from .style import protect_from_wheel
from .vector_text import draw_vector_text


def _format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


class ClipThumbnailPreview(QWidget):
    """Vertical 9:16-friendly thumbnail preview with loading skeleton and duration badge."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(0, 0)
        self._image = QImage()
        self._duration_text = ""
        self._loading = False
        self._status = ""

    def set_thumbnail(self, image: QImage | None, duration: float = 0.0, *,
                      loading: bool = False, status: str = "") -> None:
        self._image = image if image is not None else QImage()
        self._duration_text = _format_duration(duration) if duration > 0 else ""
        self._loading = loading
        self._status = status
        self.update()

    def paintEvent(self, event) -> None:
        from .theme import DARK_TOKENS, RADIUS, theme_manager
        t = theme_manager().tokens
        dt = DARK_TOKENS
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        bounds = QRectF(self.rect())
        clip = QPainterPath()
        clip.addRoundedRect(bounds, RADIUS["lg"], RADIUS["lg"])
        painter.setClipPath(clip)
        painter.fillRect(bounds, QColor(t["bg_elevated"] if self._loading else t["bg_player"]))

        if not self._image.isNull():
            scaled = self._image.size().scaled(
                QSize(int(bounds.width()), int(bounds.height())),
                Qt.AspectRatioMode.KeepAspectRatio,
            )
            target = QRectF(
                (bounds.width() - scaled.width()) / 2.0,
                (bounds.height() - scaled.height()) / 2.0,
                scaled.width(),
                scaled.height(),
            )
            painter.drawImage(target, self._image)
        else:
            label = "Generating thumbnail…" if self._loading else (self._status or "Select a clip")
            draw_vector_text(
                painter,
                bounds.adjusted(8, 8, -8, -8),
                Qt.AlignmentFlag.AlignCenter,
                label,
                color=QColor(t["text_secondary"] if self._loading else dt["text_secondary"]),
                word_wrap=True,
            )

        if self._duration_text:
            import sys
            font = QFont("Menlo" if sys.platform == "darwin" else "Consolas")
            font.setPixelSize(12)
            font.setBold(True)
            painter.setFont(font)
            width = painter.fontMetrics().horizontalAdvance(self._duration_text) + 12
            badge = QRectF(bounds.width() - width - 8, bounds.height() - 28, width, 20)
            painter.setPen(Qt.PenStyle.NoPen)
            bg_col = QColor(dt["bg_player"])
            bg_col.setAlpha(224)
            painter.setBrush(bg_col)
            painter.drawRoundedRect(badge, 4, 4)
            painter.setPen(QColor(dt["text_primary"]))
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, self._duration_text)


class _FramePickerSignals(QObject):
    decoded = Signal(int, object)


class _FramePickerDecode(QRunnable):
    """One decoder and one replaceable pending seek for the lifetime of a picker."""

    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path
        self.signals = _FramePickerSignals()
        self._condition = Condition()
        self._pending: tuple[int, float] | None = None
        self._closed = False

    def request(self, generation: int, timestamp: float) -> None:
        with self._condition:
            if not self._closed:
                self._pending = generation, timestamp
                self._condition.notify()

    def stop(self) -> None:
        with self._condition:
            self._closed = True
            self._pending = None
            self._condition.notify()

    def run(self) -> None:
        reader = None
        try:
            while True:
                with self._condition:
                    self._condition.wait_for(lambda: self._closed or self._pending is not None)
                    if self._closed:
                        return
                    generation, timestamp = self._pending
                    self._pending = None
                try:
                    if reader is None:
                        reader = ThumbnailFrameReader(self.path)
                    image = reader.read(timestamp)
                except Exception:
                    image = None
                with self._condition:
                    if not self._closed and self._pending is None:
                        self.signals.decoded.emit(generation, image)
        finally:
            if reader is not None:
                reader.close()


class FramePickerDialog(QDialog):
    """Manual timeline frame selector for choosing a clip's thumbnail."""

    def __init__(self, clip_path: Path, duration: float, initial_ts: float | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.clip_path = clip_path
        self.duration = max(0.1, duration)
        initial = initial_ts if initial_ts is not None else self.duration * 0.5
        self.selected_timestamp = max(0.0, min(self.duration, initial))
        self.selected_frame: QImage | None = None
        self._generation = 0
        self._closed = False
        self._started = False
        self.setWindowTitle("Select Thumbnail Frame")
        self.resize(420, 600)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)
        layout.addWidget(QLabel("Scrub the clip timeline to choose a thumbnail frame", objectName="muted"))

        self.preview = ClipThumbnailPreview()
        self.preview.setMinimumSize(270, 420)
        layout.addWidget(self.preview, 1)

        slider_row = QHBoxLayout()
        self.slider = protect_from_wheel(QSlider(Qt.Orientation.Horizontal))
        self.slider.setRange(0, max(1, int(round(self.duration * 20))))
        self.slider.setValue(int(round(self.selected_timestamp * 20)))
        self.time_label = QLabel(f"{self.selected_timestamp:.2f}s / {self.duration:.2f}s", objectName="muted")
        self.slider.valueChanged.connect(self._on_slide)
        slider_row.addWidget(self.slider, 1)
        slider_row.addWidget(self.time_label)
        layout.addLayout(slider_row)

        buttons = QHBoxLayout()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        self.save_button = QPushButton("Use This Frame", objectName="primary")
        self.save_button.clicked.connect(self.accept)
        buttons.addStretch()
        buttons.addWidget(cancel)
        buttons.addWidget(self.save_button)
        layout.addLayout(buttons)

        self._worker = _FramePickerDecode(clip_path)
        self.destroyed.connect(self._worker.stop)
        self._worker.signals.decoded.connect(self._on_decoded, Qt.ConnectionType.QueuedConnection)
        self._seek_timer = QTimer(self)
        self._seek_timer.setSingleShot(True)
        self._seek_timer.setInterval(12)
        self._seek_timer.timeout.connect(self._request_preview)
        self.slider.sliderReleased.connect(self._flush_preview)
        self.preview.set_thumbnail(None, self.duration, loading=True)
        self.save_button.setEnabled(False)
        self.slider.setFocus()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._update_preview()

    def _on_slide(self, value: int) -> None:
        self.selected_timestamp = min(self.duration, value / 20.0)
        self.time_label.setText(f"{self.selected_timestamp:.2f}s / {self.duration:.2f}s")
        self._update_preview()

    def _update_preview(self) -> None:
        if self._closed:
            return
        self._generation += 1
        self.save_button.setEnabled(False)
        self.selected_frame = None
        if self.isVisible():
            self._seek_timer.start()

    def _request_preview(self) -> None:
        self._worker.request(self._generation, self.selected_timestamp)
        if not self._started:
            self._started = True
            QThreadPool.globalInstance().start(self._worker)

    def _flush_preview(self) -> None:
        if self._seek_timer.isActive():
            self._seek_timer.stop()
            self._request_preview()

    @Slot(int, object)
    def _on_decoded(self, generation: int, image: QImage | None) -> None:
        if self._closed or generation != self._generation:
            return
        self.selected_frame = image
        self.preview.set_thumbnail(image, self.duration, status="Frame unavailable" if image is None else "")
        self.save_button.setEnabled(image is not None)

    def done(self, result: int) -> None:
        if result == QDialog.DialogCode.Accepted and self.selected_frame is None:
            return
        self._closed = True
        self._seek_timer.stop()
        self._worker.stop()
        super().done(result)


class ExportThumbnailDialog(QDialog):
    """Options dialog for exporting a 1080x1920 thumbnail with optional title overlay."""

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Export Thumbnail (1080 × 1920)")
        self.resize(400, 180)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)
        title_lbl = QLabel(f"Clip: {title}", objectName="sectionTitle")
        title_lbl.setWordWrap(True)
        layout.addWidget(title_lbl)
        self.overlay_check = QCheckBox("Include clip title overlay (red brand accent & caption font)")
        self.overlay_check.setChecked(True)
        layout.addWidget(self.overlay_check)
        buttons = QHBoxLayout()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        proceed = QPushButton("Choose Save Location…", objectName="primary")
        proceed.clicked.connect(self.accept)
        buttons.addStretch()
        buttons.addWidget(cancel)
        buttons.addWidget(proceed)
        layout.addLayout(buttons)


class ThumbnailTaskRunner(QObject):
    """Bounded background thread pool for non-blocking clip thumbnail generation."""

    completed = Signal(str, object)   # clip_id, ThumbnailResult
    failed = Signal(str, str)         # clip_id, error

    def __init__(self, profile: str = "balanced", parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._executor = ThreadPoolExecutor(max_workers=max_thumbnail_workers(profile), thread_name_prefix="thumb")
        self._inflight: dict[str, Future] = {}
        self._closed = False

    def is_busy(self, clip_id: str) -> bool:
        fut = self._inflight.get(clip_id)
        return fut is not None and not fut.done()

    def busy_ids(self) -> frozenset[str]:
        return frozenset(cid for cid in tuple(self._inflight) if self.is_busy(cid))

    def submit(
        self,
        clip_id: str,
        clip_path: Path,
        *,
        title: str = "",
        timestamp: float | None = None,
        profile: str = "balanced",
        force: bool = False,
        existing_cache_key: str = "",
        selected_frame: QImage | None = None,
    ) -> bool:
        if self._closed or self.is_busy(clip_id):
            return False

        def work() -> ThumbnailResult:
            return generate_clip_thumbnail(
                clip_path,
                clip_path.parent / "thumbnails",
                title=title,
                timestamp=timestamp,
                profile=profile,
                force=force,
                existing_cache_key=existing_cache_key,
                selected_frame=selected_frame,
            )

        future = self._executor.submit(work)
        self._inflight[clip_id] = future

        def _done(done_future: Future) -> None:
            self._inflight.pop(clip_id, None)
            if self._closed:
                return
            try:
                result = done_future.result()
                self.completed.emit(clip_id, result)
            except Exception as error:
                self.failed.emit(clip_id, str(error))

        future.add_done_callback(_done)
        return True

    def shutdown(self) -> None:
        self._closed = True
        for fut in list(self._inflight.values()):
            fut.cancel()
        self._executor.shutdown(wait=False, cancel_futures=True)
