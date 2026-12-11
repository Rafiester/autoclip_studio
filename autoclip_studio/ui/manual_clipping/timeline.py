"""Single-source timeline rendering and millisecond navigation."""

from math import ceil, floor, log10

from PySide6.QtCore import QLineF, QSignalBlocker, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QApplication, QCheckBox, QHBoxLayout, QScrollBar, QSizePolicy, QVBoxLayout, QWidget

from ...manual_project import SelectionState, timestamp
from ..components import make_button
from ..theme import SPACING, create_ui_font, theme_manager, TYPOGRAPHY
from ..vector_text import draw_vector_text


class TimelineCanvas(QWidget):
    seek_requested = Signal(int)
    marks_changed = Signal(int, int)
    clip_activated = Signal(str)
    zoom_requested = Signal(int)
    pan_requested = Signal(float)
    tracks_changed = Signal()

    RULER = 30
    MIN_TRACK_HEIGHT = 30
    SELECTION_GUIDANCE = "Click to seek. Shift + click to select a range."
    GUTTER = 102

    def __init__(self, state: SelectionState) -> None:
        super().__init__()
        self.state = state
        self.playhead_ms = 0
        self.origin_ms = 0
        self.span_ms = 0
        self.thumbnails = True
        self.waveform = False
        self.images = {}
        self.peaks = ()
        self.wave_status = ""
        self._scrubbing = False
        self.seekable = False
        self.inspected_frame_ms = None
        self.selection_anchor_ms: int | None = None
        self._press = None
        self._dragged = False
        self.setAccessibleName("Source timeline")
        self.setAccessibleDescription(self.SELECTION_GUIDANCE)
        self.setToolTip(self.SELECTION_GUIDANCE)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.set_track_visibility(True, False)
        theme_manager().theme_changed.connect(self.update)

    def set_track_visibility(self, thumbnails: bool, waveform: bool) -> None:
        self.thumbnails, self.waveform = thumbnails, waveform
        self.setMinimumHeight(self.RULER + self.MIN_TRACK_HEIGHT * self._track_count + 1)
        self.update()
        self.tracks_changed.emit()

    @property
    def _track_count(self) -> int:
        return 1 + self.thumbnails + self.waveform

    def _track_height(self) -> int:
        return max(self.MIN_TRACK_HEIGHT, (self.height() - self.RULER - 1) // self._track_count)

    def _time_width(self) -> int:
        return max(1, self.width() - self.GUTTER - SPACING["sm"])

    def _x(self, position_ms: int) -> float:
        return self.GUTTER + (position_ms - self.origin_ms) * self._time_width() / max(1, self.span_ms)

    def _ms(self, x: float) -> int:
        offset = max(0, min(1, (x - self.GUTTER) / self._time_width()))
        position = self.origin_ms + round(offset * self.span_ms)
        source = self.state.project.source
        return min(source.duration_ms, position) if source else 0

    def _selection_ms(self, x: float) -> int:
        frame = self.inspected_frame_ms
        position = self._ms(x)
        if frame is not None and abs(frame - position) <= 100 and abs(x - self._x(frame)) <= 6:
            return frame
        return position

    def _label(self, p: QPainter, x: float, y: int, width: float, text: str, color: str) -> None:
        draw_vector_text(p, QRectF(x, y, width, 22), Qt.AlignmentFlag.AlignVCenter, text, color=QColor(color))

    def paintEvent(self, event) -> None:
        t = theme_manager().tokens
        p = QPainter(self)
        p.setFont(create_ui_font(*TYPOGRAPHY["secondary"]))
        p.fillRect(self.rect(), QColor(t["bg_surface"]))
        border = "focus_ring" if self.hasFocus() else "border_strong"
        p.setPen(QColor(t[border]))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        p.setPen(QColor(t["border_strong"]))
        rows = [("Source", "")]
        if self.thumbnails:
            rows.append(("Thumbnails", ""))
        if self.waveform:
            rows.append(("Waveform", self.wave_status if not self.peaks else ""))
        track_height = self._track_height()
        for row, (name, note) in enumerate(rows):
            y = self.RULER + row * track_height
            p.fillRect(QRectF(1, y, self.width() - 2, track_height), QColor(t["bg_elevated"]))
            p.drawLine(0, y, self.width(), y)
            self._label(p, SPACING["sm"], y + 4, self.GUTTER - SPACING["sm"], name, t["text_primary"])
            self._label(p, self.GUTTER + SPACING["sm"], y + 4, self._time_width() - SPACING["sm"],
                        note, t["text_secondary"])
        p.drawLine(self.GUTTER, 0, self.GUTTER, self.height())
        if not self.span_ms:
            self._label(p, self.GUTTER + SPACING["sm"], 4, self._time_width(), "No video loaded", t["text_secondary"])
            return

        p.setClipRect(QRectF(self.GUTTER, 0, self._time_width() + 1, self.height()))
        self._ruler(p, t)
        self._paint_media(p, t)
        ordered = list(enumerate(self.state.project.clips, 1))
        for number, clip in sorted(ordered, key=lambda item: item[1].id == self.state.active_id):
            active = clip.id == self.state.active_id
            self._paint_range(p, clip.start_ms, clip.end_ms, str(number),
                              t["brand_tint"] if active else t["semantic_info_bg"],
                              t["brand_accent"] if active else t["semantic_info"])
        start, end = self.state.start_ms, self.state.end_ms
        if start is not None or end is not None:
            lo = start if start is not None else end
            hi = end if end is not None else start
            x1, x2 = sorted((self._x(lo), self._x(hi)))
            tint = QColor(t["brand_accent"])
            tint.setAlpha(38)
            p.fillRect(QRectF(x1, self.RULER, x2 - x1, self.height() - self.RULER), tint)
            p.setPen(QColor(t["brand_accent"]))
            for x_mark in (x1, x2):
                p.drawLine(QLineF(x_mark, self.RULER, x_mark, self.height()))
                p.fillRect(QRectF(x_mark - 2, self.RULER, 5, 8), QColor(t["brand_accent"]))
        x = self._x(self.playhead_ms)
        p.setPen(QColor(t["brand_accent"]))
        p.drawLine(QLineF(x, 0, x, self.height()))
        p.fillRect(QRectF(x - 3, 0, 7, 5), QColor(t["brand_accent"]))

    def _paint_media(self, p: QPainter, tokens: dict[str, str]) -> None:
        height = self._track_height()
        y = self.RULER + height
        if self.thumbnails:
            cell_width = self._time_width() / 8
            for ms, image in self.images.items():
                x = self._x(ms)
                if self.GUTTER - cell_width <= x < self.width():
                    scale = min((height - 4) / image.height(), cell_width / image.width())
                    width, thumb_height = image.width() * scale, image.height() * scale
                    p.drawImage(QRectF(x, y + (height - thumb_height) / 2, width, thumb_height), image)
            y += height
        if self.waveform and self.peaks:
            p.setPen(QColor(tokens["semantic_info"]))
            start = self.GUTTER
            middle = y + height / 2
            duration = self.state.project.source.duration_ms
            for x in range(start, start + self._time_width()):
                index = min(len(self.peaks) - 1, self._ms(x) * len(self.peaks) // duration)
                amplitude = self.peaks[index] * (height / 2 - 2)
                p.drawLine(QLineF(x, middle - amplitude, x, middle + amplitude))

    def _ruler(self, p: QPainter, tokens: dict[str, str]) -> None:
        wanted = max(5, 86 * self.span_ms / self._time_width())
        power = 10 ** floor(log10(wanted))
        major = next(scale * power for scale in (1, 2, 5, 10) if scale * power >= wanted)
        minor = max(1, major // 5)
        end = self.origin_ms + self.span_ms
        for ms in range(ceil(self.origin_ms / minor) * minor, end + 1, minor):
            x = self._x(ms)
            labeled = ms % major == 0
            p.setPen(QColor(tokens["text_supporting"]))
            p.drawLine(QLineF(x, self.RULER - (8 if labeled else 4), x, self.RULER))
            if labeled:
                label = timestamp(ms)
                if major >= 1000 and ms % 1000 == 0:
                    label = label[:8]
                self._label(p, x + 4, 1, 86, label, tokens["text_secondary"])

    def _paint_range(self, p: QPainter, start: int, end: int, label: str,
                     background: str, foreground: str) -> None:
        if end < self.origin_ms or start > self.origin_ms + self.span_ms:
            return
        x1, x2 = self._x(start), self._x(end)
        y = self.RULER + 3
        rect = QRectF(x1, y, max(2, x2 - x1), self._track_height() - 6)
        p.fillRect(rect, QColor(background))
        p.setPen(QColor(foreground))
        p.drawRect(rect)
        visible_x = max(x1, self.GUTTER)
        if x2 - visible_x > 17:
            self._label(p, visible_x + 6, y, x2 - visible_x - 8, label, foreground)

    def mousePressEvent(self, event) -> None:
        if (event.button() != Qt.MouseButton.LeftButton or not self.seekable
                or event.position().x() < self.GUTTER):
            return
        self._press = event.position()
        self._scrubbing = (self._press.y() < self.RULER
                            and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        self._dragged = False

    def mouseMoveEvent(self, event) -> None:
        if self._press is None:
            return
        if (event.position() - self._press).manhattanLength() >= QApplication.startDragDistance():
            self._dragged = True
        if self._dragged and self._scrubbing:
            self.seek_requested.emit(self._ms(event.position().x()))

    def mouseReleaseEvent(self, event) -> None:
        if self._press is None or event.button() != Qt.MouseButton.LeftButton:
            return
        press, self._press = self._press, None
        dragged = self._dragged or (event.position() - press).manhattanLength() >= QApplication.startDragDistance()
        scrubbing, self._scrubbing = self._scrubbing, False
        if not self.seekable:
            return
        x = event.position().x()
        if dragged:
            if scrubbing:
                self.seek_requested.emit(self._ms(x))
            return

        ms = self._selection_ms(x)
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            if self.selection_anchor_ms is None:
                duration = self.state.project.source.duration_ms
                self.selection_anchor_ms = max(0, min(duration, self.playhead_ms))
            start, end = sorted((self.selection_anchor_ms, ms))
            if start < end:
                self.marks_changed.emit(start, end)
        else:
            self.selection_anchor_ms = ms
            if self.RULER <= press.y() < self.RULER + self._track_height():
                clip = next((item for item in reversed(self.state.project.clips)
                             if item.start_ms <= ms < item.end_ms), None)
                if clip:
                    self.clip_activated.emit(clip.id)
        if ms != self.inspected_frame_ms:
            self.seek_requested.emit(ms)

    def wheelEvent(self, event) -> None:
        angle, pixel = event.angleDelta(), event.pixelDelta()
        shift = event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        if self.seekable and event.modifiers() & Qt.KeyboardModifier.ControlModifier and angle.y():
            self.zoom_requested.emit(1 if angle.y() > 0 else -1)
        elif self.state.project.source and self.span_ms < self.state.project.source.duration_ms and (
            pixel.x() or angle.x() or (shift and (pixel.y() or angle.y()))
        ):
            fraction = (pixel.x() or (pixel.y() if shift else 0)) / self._time_width()
            if not fraction:
                fraction = (angle.x() or angle.y()) / 1200
            self.pan_requested.emit(-fraction)
        else:
            event.ignore()
            return
        event.accept()


class ManualTimeline(QWidget):
    viewport_changed = Signal()

    def __init__(self, state: SelectionState) -> None:
        super().__init__()
        self.canvas = TimelineCanvas(state)
        self._duration = 0
        self._zoom = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING["xs"])
        self.fit = make_button("Fit", tooltip="Fit timeline to source duration")
        self.zoom_out = make_button("Zoom −", accessible_name="Zoom timeline out")
        self.zoom_in = make_button("Zoom +", accessible_name="Zoom timeline in")
        self.fit.clicked.connect(lambda: self._set_zoom(0))
        self.zoom_out.clicked.connect(lambda: self._set_zoom(self._zoom - 1))
        self.zoom_in.clicked.connect(lambda: self._set_zoom(self._zoom + 1))
        self.canvas.zoom_requested.connect(lambda step: self._set_zoom(self._zoom + step))
        thumbnails = QCheckBox("Thumbnails")
        waveform = QCheckBox("Waveform")
        thumbnails.setChecked(True)
        for box in (thumbnails, waveform):
            box.toggled.connect(lambda: self.canvas.set_track_visibility(thumbnails.isChecked(),
                                                                          waveform.isChecked()))
        self.display_controls = (self.zoom_out, self.zoom_in, self.fit, thumbnails, waveform)
        layout.addWidget(self.canvas, 1)
        self.scroll = QScrollBar(Qt.Orientation.Horizontal)
        self.scroll.setObjectName("manualTimelineScroll")
        self.scroll.setAccessibleName("Pan zoomed timeline")
        self.scroll.setToolTip("Pan the timeline. You can also use Shift + mouse wheel.")
        self.scroll.setMinimumHeight(14)
        self.scroll.valueChanged.connect(self._pan)
        scroll_row = QHBoxLayout()
        scroll_row.setContentsMargins(self.canvas.GUTTER, 0, SPACING["sm"], 0)
        scroll_row.addWidget(self.scroll)
        layout.addLayout(scroll_row)
        self.canvas.pan_requested.connect(self._wheel_pan)
        self.set_duration(0)

    def set_duration(self, duration_ms: int) -> None:
        self.canvas.selection_anchor_ms = None
        self.canvas.inspected_frame_ms = None
        self._duration = duration_ms
        self.canvas.origin_ms = self.canvas.playhead_ms = 0
        self._set_zoom(0)

    def set_position(self, ms: int) -> None:
        self.canvas.playhead_ms = ms
        self.canvas.update()

    def _set_zoom(self, zoom: int) -> None:
        old_span = self.canvas.span_ms
        anchor = self.canvas.playhead_ms
        fraction = (anchor - self.canvas.origin_ms) / max(1, old_span)
        if not 0 <= fraction <= 1:
            anchor = self.canvas.origin_ms + old_span // 2
            fraction = 0.5
        self._zoom = max(0, min(25, zoom))
        span = self._duration // 2 ** self._zoom
        self.canvas.span_ms = max(min(100, self._duration), span)
        limit = self._duration - self.canvas.span_ms
        origin = max(0, min(limit, anchor - round(self.canvas.span_ms * fraction)))
        self.zoom_in.setEnabled(self._zoom < 25 and self.canvas.span_ms > 100)
        self.zoom_out.setEnabled(self._zoom > 0)
        self.fit.setEnabled(self._zoom > 0)
        self.scroll.setVisible(limit > 0)
        # Scale range and page together so the thumb represents the visible duration.
        units = min(self._duration, 2_000_000_000)
        page = max(1, round(units * self.canvas.span_ms / max(1, self._duration)))
        maximum = max(1, units - page) if limit else 0
        with QSignalBlocker(self.scroll):
            self.scroll.setRange(0, maximum)
            self.scroll.setPageStep(page)
            self.scroll.setSingleStep(max(1, page // 10))
            self.scroll.setValue(round(maximum * origin / limit) if limit else 0)
        self._pan(self.scroll.value())

    def _wheel_pan(self, fraction: float) -> None:
        step = fraction * self.scroll.pageStep()
        delta = round(step) or (1 if step > 0 else -1)
        self.scroll.setValue(self.scroll.value() + delta)

    def _pan(self, value: int) -> None:
        self.canvas.origin_ms = round(value * (self._duration - self.canvas.span_ms) / max(1, self.scroll.maximum()))
        self.viewport_changed.emit()
        self.canvas.update()
