"""Viewport-driven timeline image cache and optional audio envelope."""

from time import monotonic

from PySide6.QtCore import QObject, QTimer
from PySide6.QtGui import QImage, QTransform

from ...diagnostics import LOG
from ...manual_media import decode_frame, waveform_envelope
from .tasks import MediaTask


class TimelineMedia(QObject):
    def __init__(self, timeline, parent) -> None:
        super().__init__(parent)
        self.source = None
        self.canvas = timeline.canvas
        self.thumbs = MediaTask(self)
        self.wave = MediaTask(self)
        self.cache = {}
        self.requested = ()
        self.wave_done = False
        self.timer = QTimer(self, singleShot=True, interval=180)
        self.timer.timeout.connect(self._request)
        self.thumbs.idle.connect(self._schedule)
        self.wave.idle.connect(self._schedule)
        timeline.viewport_changed.connect(self._schedule)
        self.canvas.tracks_changed.connect(self._schedule)

    @property
    def busy(self) -> bool:
        return self.thumbs.busy or self.wave.busy

    def set_source(self, source) -> None:
        self.thumbs.cancel()
        self.wave.cancel()
        self.source = source
        self.cache.clear()
        self.requested = ()
        self.wave_done = False
        self.canvas.images = {}
        self.canvas.peaks = ()
        self.canvas.wave_status = ""
        self._schedule()

    def _schedule(self) -> None:
        self.timer.start()

    def _request(self) -> None:
        source = self.source
        if not source:
            return
        canvas = self.canvas
        if canvas.thumbnails and canvas.span_ms:
            # Quantize the origin to the sample spacing so small scrolls reuse cached frames.
            spacing = max(1, canvas.span_ms // 8)
            first = canvas.origin_ms // spacing * spacing
            positions = tuple(ms for ms in range(first, first + 9 * spacing, spacing) if ms < source.duration_ms)
            if positions != self.requested:
                if self.thumbs.busy:
                    self.thumbs.cancel()
                else:
                    self.requested = positions
                    remaining = tuple(ms for ms in positions if ms not in self.cache)
                    self._show_thumbs({})
                    if remaining:
                        self.thumbs.start("Timeline thumbnails",
                                          lambda manager: self._decode(source, remaining, manager),
                                          self._show_thumbs, lambda _message: None)
        else:
            self.thumbs.cancel()
            self.requested = ()
        if not canvas.waveform:
            self.wave.cancel()
        elif not self.wave_done and not self.wave.busy:
            canvas.wave_status = "Reading audio…" if source.audio else "No audio track"
            canvas.update()
            if source.audio:
                self.wave.start("Timeline waveform", lambda manager: waveform_envelope(source, manager),
                                self._show_wave, self._wave_failed)

    @staticmethod
    def _decode(source, positions, manager):
        images = {}
        deadline = monotonic() + 5
        for ms in positions:
            if monotonic() > deadline and images:
                break
            try:
                decoded = decode_frame(source, ms * 1000, 0, manager, width=128)
            except ValueError as error:
                LOG.debug("Skipped a timeline thumbnail: %s", error)
                continue
            if decoded is None:
                continue
            rgb = decoded.rgb
            height, width = rgb.shape[:2]
            image = QImage(rgb.data, width, height, rgb.strides[0], QImage.Format.Format_RGB888).copy()
            if source.rotation:
                image = image.transformed(QTransform().rotate(-source.rotation))
            images[ms] = image
        return images

    def _show_thumbs(self, images):
        self.cache.update(images)
        while len(self.cache) > 72:
            del self.cache[next(iter(self.cache))]
        self.canvas.images = {ms: self.cache[ms] for ms in self.requested if ms in self.cache}
        self.canvas.update()

    def _show_wave(self, values):
        self.wave_done = True
        self.canvas.peaks = values
        self.canvas.update()

    def _wave_failed(self, _message):
        self.wave_done = True
        self.canvas.wave_status = "Waveform unavailable"
        self.canvas.update()
