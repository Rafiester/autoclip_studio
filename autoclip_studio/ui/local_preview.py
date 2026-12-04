from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal, Slot
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QImage
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QPushButton, QWidget,
)

from ..media import probe
from ..process import ProcessManager
from ..thumbnails import extract_frame_at
try:
    from cv2 import error as OpenCVError
except ImportError:
    class OpenCVError(Exception):
        pass

from .source_preview import SourcePreviewCard, duration_text, source_aspect
from .theme import SPACING


LOCAL_VIDEO_EXTENSIONS = {".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v"}


@dataclass(frozen=True, slots=True)
class LocalVideoMetadata:
    path: Path
    filename: str
    duration: float
    width: int
    height: int
    fps: float
    file_size: int


def _parse_fps(rate: str) -> float:
    if not rate or "/" not in rate:
        try:
            return float(rate)
        except (TypeError, ValueError):
            return 0.0
    num, den = rate.split("/", 1)
    try:
        d = float(den)
        return float(num) / d if d > 0 else 0.0
    except (TypeError, ValueError):
        return 0.0


def _load_local_preview(video_path: Path, manager: ProcessManager) -> tuple[LocalVideoMetadata, QImage]:
    info = probe(video_path, manager)
    streams = info.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise RuntimeError("The selected file has no video stream.")
    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    for side in video.get("side_data_list", []):
        if abs(int(side.get("rotation", 0))) % 180 == 90:
            width, height = height, width
            break
    duration = _parse_fps(str(info.get("format", {}).get("duration") or video.get("duration") or "0"))
    duration = duration if isfinite(duration) and duration > 0 else 0.0
    fps = _parse_fps(str(video.get("avg_frame_rate") or "0"))
    file_size = int(video_path.stat().st_size)
    meta = LocalVideoMetadata(
        path=video_path.resolve(),
        filename=video_path.name,
        duration=duration,
        width=width,
        height=height,
        fps=fps,
        file_size=file_size,
    )
    thumb_ts = min(max(0.0, duration * 0.2), 2.0) if duration > 0 else 0.0
    manager.check_cancelled()
    try:
        image = extract_frame_at(video_path, thumb_ts)
        if not image.isNull():
            if image.width() > 720 or image.height() > 540:
                image = image.scaled(QSize(720, 540), Qt.AspectRatioMode.KeepAspectRatio,
                                     Qt.TransformationMode.SmoothTransformation)
    except (RuntimeError, OSError, ValueError, OpenCVError):
        image = QImage()
    manager.check_cancelled()
    return meta, image


def _format_size(num_bytes: int) -> str:
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.0f} KB"
    if num_bytes < 1024 ** 3:
        return f"{num_bytes / (1024 * 1024):.1f} MB"
    return f"{num_bytes / (1024 ** 3):.2f} GB"


class LocalVideoDropZone(QFrame):
    """Compact drag-and-drop and click-to-browse zone for local video selection."""

    file_dropped = Signal(str)
    browse_requested = Signal()

    def __init__(self, parent: QWidget | None = None, *, extensions: set[str] | None = None) -> None:
        super().__init__(parent)
        self.extensions = LOCAL_VIDEO_EXTENSIONS if extensions is None else extensions
        self.setAcceptDrops(True)
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(SPACING["sm"])
        self.browse_btn = QPushButton("Browse Video…")
        self.browse_btn.clicked.connect(self.browse_requested.emit)
        self.row.addWidget(self.browse_btn)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in self.extensions:
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        for url in event.mimeData().urls():
            if url.isLocalFile():
                path = Path(url.toLocalFile())
                if path.is_file() and path.suffix.lower() in self.extensions:
                    self.file_dropped.emit(str(path))
                    event.acceptProposedAction()
                    return
        event.ignore()


class LocalVideoPreview(SourcePreviewCard):
    def __init__(self) -> None:
        super().__init__()
        self.video_path: Path | None = None
        self.result: LocalVideoMetadata | None = None
        self.present("empty", "Choose a local video.")

    def set_file(self, path_str: str) -> None:
        cleaned = path_str.strip()
        if not cleaned:
            self.clear()
            return
        path = Path(cleaned)
        try:
            target = path.resolve() if path.is_file() else None
        except OSError:
            target = None
        if target is not None and target == self.video_path and self.state in {"fetching", "ready"}:
            return
        self.cancel()
        self.video_path = target
        self.result = None
        if not target:
            self.present("invalid", "Selected video file was not found.")
        else:
            self._fetch()
        self.metadata_changed.emit(None)

    def _fetch(self) -> None:
        target = self.video_path
        if target is not None:
            self.present("fetching", "Reading video details…")
            self.request(target, lambda manager: _load_local_preview(target, manager), "Local video probe")

    def clear(self) -> None:
        self.cancel()
        self.video_path = None
        self.result = None
        self.present("empty", "Choose a local video.")
        self.metadata_changed.emit(None)

    @Slot(object)
    def _ready(self, preview: tuple[LocalVideoMetadata, QImage]) -> None:
        meta, image = preview
        if self.video_path != meta.path or not self.result_is_current(meta.path):
            return
        self.result = meta
        clock, words = duration_text(int(round(meta.duration))) if meta.duration > 0 else ("", "")
        stats = "  ·  ".join(filter(None, (
            f"{clock} ({words})" if words else "",
            f"{meta.width} × {meta.height}" if meta.width and meta.height else "",
            source_aspect(meta.width, meta.height),
            f"{meta.fps:.2f} fps" if isfinite(meta.fps) and meta.fps > 0 else "",
        )))
        self.present("ready", "Local video ready", title=meta.filename, stats=stats,
                     additional=f"File size: {_format_size(meta.file_size)}", image=image)
        self.metadata_changed.emit(meta)

    @Slot(str)
    def _failed(self, message: str) -> None:
        if self.result_is_current(self.video_path):
            self.present("failed", message)
            self.metadata_changed.emit(None)
