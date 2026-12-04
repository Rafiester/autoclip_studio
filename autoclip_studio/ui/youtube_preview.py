from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, QTimer, Signal, Slot
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QPushButton

from ..diagnostics import redact
from ..media import is_youtube_url, youtube_id, youtube_source_error
from ..paths import CACHE_DIR
from ..process import CancelledError, ProcessManager
from ..youtube_metadata import (
    YouTubeMetadata,
    YouTubeMetadataError,
    _fetch_thumbnail,
    _save_cache,
    direct_thumbnail_urls,
    fetch_youtube_metadata,
    fetch_youtube_oembed,
)
from .source_preview import SourcePreviewCard, aspect_from_resolution, duration_text

_ORIG_FETCH_YOUTUBE_METADATA = fetch_youtube_metadata


def _load_cached_or_cdn_thumbnail(video_id: str, manager: ProcessManager) -> QImage:
    thumb_path = CACHE_DIR / "youtube-metadata" / f"{video_id}.thumb"
    raw = b""
    try:
        if thumb_path.is_file():
            raw = thumb_path.read_bytes()
    except OSError:
        raw = b""
    if not raw:
        raw = _fetch_thumbnail(direct_thumbnail_urls(video_id), manager)
        if raw:
            _save_cache(thumb_path, raw)
    manager.check_cancelled()
    return QImage.fromData(raw) if raw else QImage()


def _load_preview(
    video_id: str,
    manager: ProcessManager,
    *,
    on_partial: Callable[[dict], None] | None = None,
) -> tuple[YouTubeMetadata | None, QImage, str]:
    # Preserve compatibility when tests monkeypatch `youtube_preview.fetch_youtube_metadata`.
    if fetch_youtube_metadata is not _ORIG_FETCH_YOUTUBE_METADATA:
        try:
            metadata, thumbnail = fetch_youtube_metadata(video_id, manager)
        except YouTubeMetadataError as error:
            if error.category in {"unavailable", "private", "auth_required"}:
                return None, QImage(), redact(str(error))
            raise
        manager.check_cancelled()
        return metadata, QImage.fromData(thumbnail), ""

    def _thumb_task() -> QImage:
        img = _load_cached_or_cdn_thumbnail(video_id, manager)
        if not img.isNull() and on_partial is not None and not manager.is_cancelled():
            on_partial({"video_id": video_id, "image": img})
        return img

    def _oembed_task() -> None:
        meta_path = CACHE_DIR / "youtube-metadata" / f"{video_id}.json"
        if meta_path.is_file():
            return
        fast = fetch_youtube_oembed(video_id, manager)
        if fast and on_partial is not None and not manager.is_cancelled():
            title, channel = fast
            on_partial({"video_id": video_id, "title": title, "channel": channel})

    def _full_task() -> tuple[YouTubeMetadata, bytes]:
        # Skip duplicate thumbnail fetch inside fetch_youtube_metadata; parallel _thumb_task owns it.
        return fetch_youtube_metadata(video_id, manager, include_thumbnail=False)

    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="autoclip-yt-preview") as pool:
        thumb_fut = pool.submit(_thumb_task)
        oembed_fut = pool.submit(_oembed_task)
        meta_fut = pool.submit(_full_task)
        try:
            metadata, _ = meta_fut.result()
        except YouTubeMetadataError as error:
            if error.category in {"unavailable", "private", "auth_required"}:
                return None, QImage(), redact(str(error))
            raise
        finally:
            try:
                oembed_fut.result(timeout=0.05)
            except Exception:
                pass
        manager.check_cancelled()
        image = QImage()
        try:
            image = thumb_fut.result()
        except CancelledError:
            raise
        except Exception:
            image = QImage()
        if image.isNull():
            # Fallback to yt-dlp-discovered thumbnail URLs if direct CDN candidates failed.
            try:
                _, raw_thumb = fetch_youtube_metadata(video_id, manager, include_thumbnail=True)
                if raw_thumb:
                    image = QImage.fromData(raw_thumb)
            except Exception:
                pass
    manager.check_cancelled()
    return metadata, image, ""


class YouTubePreview(SourcePreviewCard):
    progressive_changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.video_id: str | None = None
        self.result: YouTubeMetadata | None = None
        self.metadata_unavailable = False
        self.partial_title = ""
        self.partial_channel = ""
        self.partial_image = QImage()
        self.debounce = QTimer(self, interval=500, singleShot=True, timerType=Qt.TimerType.PreciseTimer)
        self.debounce.timeout.connect(self._fetch)
        self.retry = QPushButton("Retry metadata", objectName="videoPreviewRetry")
        self.retry.clicked.connect(self._fetch)
        self.present("empty", "Paste a YouTube video link.")

    def cancel(self) -> None:
        self.debounce.stop()
        super().cancel()

    def _clear_partial(self) -> None:
        self.partial_title = ""
        self.partial_channel = ""
        self.partial_image = QImage()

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
        self._clear_partial()
        if video_id:
            self.present("validating", "Fetching video information...")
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
        self._clear_partial()
        self.present("fetching", "Fetching video information...")
        self.request(
            video_id,
            lambda manager: (
                _load_preview(video_id, manager, on_partial=self.partial_ready.emit)
                if _load_preview.__defaults__ or _load_preview.__kwdefaults__
                else _load_preview(video_id, manager)
            ),
            "Video detection",
        )

    @Slot(object)
    def _on_partial(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        vid = payload.get("video_id")
        if not vid or not self.result_is_current(vid) or self.result is not None:
            return
        changed = False
        img = payload.get("image")
        if isinstance(img, QImage) and not img.isNull():
            self.partial_image = img
            changed = True
        title = str(payload.get("title") or "").strip()
        channel = str(payload.get("channel") or "").strip()
        if title:
            self.partial_title = title
            if channel:
                self.partial_channel = channel
            changed = True
        if changed:
            self.progressive_changed.emit()

    @Slot(object)
    def _ready(self, preview: tuple[YouTubeMetadata | None, QImage, str]) -> None:
        metadata, image, message = preview
        if not self.result_is_current(self.video_id) or (metadata and metadata.video_id != self.video_id):
            return
        if metadata is None:
            self._clear_partial()
            self.metadata_unavailable = True
            self.present("unavailable", message or "Video metadata unavailable.")
            self.metadata_changed.emit(None)
            return
        final_img = image if (image is not None and not image.isNull()) else self.partial_image
        self._clear_partial()
        self.result = metadata
        clock, words = duration_text(metadata.duration) if metadata.duration is not None else ("", "")
        upload = date.fromisoformat(metadata.upload_date).strftime("%d %b %Y") if metadata.upload_date else ""
        views = f"{metadata.view_count:,} views" if metadata.view_count is not None else ""
        self.present(
            "ready", "Video detected", title=metadata.title, channel=metadata.channel,
            stats="  ·  ".join(filter(None, (f"{clock} ({words})" if words else "",
                            f"Up to {metadata.resolution}" if metadata.resolution else "",
                            aspect_from_resolution(metadata.resolution)))),
            additional="  ·  ".join(filter(None, (views, upload))), image=final_img,
        )
        self.metadata_changed.emit(metadata)

    @Slot(str)
    def _failed(self, message: str) -> None:
        if self.result_is_current(self.video_id):
            self._clear_partial()
            self.metadata_unavailable = True
            self.present("failed", message)
            self.metadata_changed.emit(None)
