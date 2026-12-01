from __future__ import annotations

from datetime import date

from PySide6.QtCore import Qt, QTimer, Slot
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QPushButton

from ..diagnostics import redact
from ..media import is_youtube_url, youtube_id, youtube_source_error
from ..process import ProcessManager
from ..youtube_metadata import YouTubeMetadata, YouTubeMetadataError, fetch_youtube_metadata
from .source_preview import SourcePreviewCard, aspect_from_resolution, duration_text


def _load_preview(video_id: str, manager: ProcessManager) -> tuple[YouTubeMetadata | None, QImage, str]:
    try:
        metadata, thumbnail = fetch_youtube_metadata(video_id, manager)
    except YouTubeMetadataError as error:
        if error.category in {"unavailable", "private", "auth_required"}:
            return None, QImage(), redact(str(error))
        raise
    manager.check_cancelled()
    return metadata, QImage.fromData(thumbnail), ""


class YouTubePreview(SourcePreviewCard):
    def __init__(self) -> None:
        super().__init__()
        self.video_id: str | None = None
        self.result: YouTubeMetadata | None = None
        self.metadata_unavailable = False
        self.debounce = QTimer(self, interval=700, singleShot=True, timerType=Qt.TimerType.PreciseTimer)
        self.debounce.timeout.connect(self._fetch)
        self.retry = QPushButton("Retry metadata", objectName="videoPreviewRetry")
        self.retry.clicked.connect(self._fetch)
        self.present("empty", "Paste a YouTube video link.")

    def cancel(self) -> None:
        self.debounce.stop()
        super().cancel()

    @Slot(str)
    def set_source(self, value: str) -> None:
        url = value.strip()
        valid_host = is_youtube_url(url)
        video_id = youtube_id(url) if valid_host else None
        if video_id and video_id == self.video_id:
            return
        self.cancel()
        self.video_id = video_id
        self.result = None
        self.metadata_unavailable = False
        if video_id:
            self.present("validating", "Checking video link…")
            self.debounce.start()
        elif valid_host and not youtube_source_error(url):
            self.present("unavailable", "Preview unavailable for this livestream link.")
        elif url:
            self.present("invalid", youtube_source_error(url) if valid_host else "Enter a complete YouTube video link.")
        else:
            self.present("empty", "Paste a YouTube video link.")
        self.metadata_changed.emit(None)

    @Slot()
    def _fetch(self) -> None:
        video_id = self.video_id
        if not video_id or self.result is not None:
            return
        if self.state == "fetching" and self.result_is_current(video_id):
            return
        self.debounce.stop()
        self.metadata_unavailable = False
        self.present("fetching", "Fetching video metadata…")
        self.request(video_id, lambda manager: _load_preview(video_id, manager), "Video detection")

    @Slot(object)
    def _ready(self, preview: tuple[YouTubeMetadata | None, QImage, str]) -> None:
        metadata, image, message = preview
        if not self.result_is_current(self.video_id) or (metadata and metadata.video_id != self.video_id):
            return
        if metadata is None:
            self.metadata_unavailable = True
            self.present("unavailable", message or "Video metadata unavailable.")
            self.metadata_changed.emit(None)
            return
        self.result = metadata
        clock, words = duration_text(metadata.duration) if metadata.duration is not None else ("", "")
        upload = date.fromisoformat(metadata.upload_date).strftime("%d %b %Y") if metadata.upload_date else ""
        views = f"{metadata.view_count:,} views" if metadata.view_count is not None else ""
        self.present(
            "ready", "Video detected", title=metadata.title, channel=metadata.channel,
            stats="  ·  ".join(filter(None, (f"{clock} ({words})" if words else "",
                            f"Up to {metadata.resolution}" if metadata.resolution else "",
                            aspect_from_resolution(metadata.resolution)))),
            additional="  ·  ".join(filter(None, (views, upload))), image=image, clock=clock,
        )
        self.metadata_changed.emit(metadata)

    @Slot(str)
    def _failed(self, message: str) -> None:
        if self.result_is_current(self.video_id):
            self.metadata_unavailable = True
            self.present("failed", message)
            self.metadata_changed.emit(None)
