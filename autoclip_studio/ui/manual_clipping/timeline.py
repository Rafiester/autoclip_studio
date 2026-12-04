"""Single-source timeline rendering and millisecond navigation."""

from math import ceil, floor, log10

from PySide6.QtCore import QLineF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QApplication, QCheckBox, QScrollBar, QSizePolicy, QVBoxLayout, QWidget

from ...manual_project import SelectionState, timestamp
from ..components import make_button
from ..style import FlowLayout
from ..theme import SPACING, create_ui_font, theme_manager, TYPOGRAPHY
from ..vector_text import draw_vector_text


class TimelineCanvas(QWidget):
    seek_requested = Signal(int)
    marks_changed = Signal(int, int)
    clip_activated = Signal(str)
    zoom_requested = Signal(int)
    edit_requested = Signal(str)
    tracks_changed = Signal()

    RULER = 30
    TRACK = 30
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
        self._anchor: tuple[float, int] | None = None
        self._handle = ""
        self._dragging = False
        self.setAccessibleName("Source timeline")
        self.setAccessibleDescription("Click the ruler to seek or drag on the source track to mark a selection.")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.set_track_visibility(True, False)
        theme_manager().theme_changed.connect(self.update)

    def set_track_visibility(self, thumbnails: bool, waveform: bool) -> None:
        self.thumbnails, self.waveform = thumbnails, waveform
        self.setFixedHeight(self.RULER + self.TRACK * (1 + thumbnails + waveform) + 1)
        self.update()
        self.tracks_changed.emit()

    def _time_width(self) -> int:
        return max(1, self.width() - self.GUTTER - SPACING["sm"])

    def _x(self, position_ms: int) -> float:
        return self.GUTTER + (position_ms - self.origin_ms) * self._time_width() / max(1, self.span_ms)

    def _ms(self, x: float) -> int:
        offset = max(0, min(1, (x - self.GUTTER) / self._time_width()))
        return self.origin_ms + round(offset * self.span_ms)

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
        border = "brand_accent" if self.hasFocus() else "border_strong"
        p.setPen(QColor(t[border]))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        p.setPen(QColor(t["border_strong"]))
        rows = [("Source", "")]
        if self.thumbnails:
            rows.append(("Thumbnails", ""))
        if self.waveform:
            rows.append(("Waveform", self.wave_status if not self.peaks else ""))
        for row, (name, note) in enumerate(rows):
            y = self.RULER + row * self.TRACK
            p.fillRect(QRectF(1, y, self.width() - 2, self.TRACK), QColor(t["bg_elevated"]))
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
                              t["brand_accent"] if active else t["semantic_info"],
                              handles=active and self.state.editing_id is None)
        start, end = self.state.start_ms, self.state.end_ms
        if start is not None or end is not None:
            lo = start if start is not None else end
            hi = end if end is not None else start
            self._paint_range(p, min(lo, hi), max(lo, hi), "Selection",
                              t["brand_tint"], t["brand_accent"], handles=True)
        x = self._x(self.playhead_ms)
        p.setPen(QColor(t["brand_accent"]))
        p.drawLine(QLineF(x, 0, x, self.height()))
        p.fillRect(QRectF(x - 3, 0, 7, 5), QColor(t["brand_accent"]))

    def _paint_media(self, p: QPainter, tokens: dict[str, str]) -> None:
        y = self.RULER + self.TRACK
        if self.thumbnails:
            for ms, image in self.images.items():
                x = self._x(ms)
                if self.GUTTER - 100 <= x < self.width():
                    width = image.width() * (self.TRACK - 4) / image.height()
                    p.drawImage(QRectF(x, y + 2, width, self.TRACK - 4), image)
            y += self.TRACK
        if self.waveform and self.peaks:
            p.setPen(QColor(tokens["semantic_info"]))
            start = self.GUTTER
            middle = y + self.TRACK / 2
            duration = self.state.project.source.duration_ms
            for x in range(start, start + self._time_width()):
                index = min(len(self.peaks) - 1, self._ms(x) * len(self.peaks) // duration)
                amplitude = self.peaks[index] * (self.TRACK / 2 - 2)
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
                     background: str, foreground: str, *, handles: bool) -> None:
        if end < self.origin_ms or start > self.origin_ms + self.span_ms:
            return
        x1, x2 = self._x(start), self._x(end)
        y = self.RULER + (9 if handles else 3)
        rect = QRectF(x1, y, max(2, x2 - x1), 19 if handles else 24)
        p.fillRect(rect, QColor(background))
        p.setPen(QColor(foreground))
        p.drawRect(rect)
        if handles:
            for x in (x1, x2):
                p.fillRect(QRectF(x - 2, y, 5, rect.height()), QColor(foreground))
        visible_x = max(x1, self.GUTTER)
        if x2 - visible_x > (68 if handles else 17):
            self._label(p, visible_x + 6, y, x2 - visible_x - 8, label, foreground)

    def mousePressEvent(self, event) -> None:
        x, y = event.position().x(), event.position().y()
        if (event.button() != Qt.MouseButton.LeftButton or not self.seekable
                or x < self.GUTTER or y >= self.RULER + self.TRACK):
            return
        ms = self._ms(x)
        if y < self.RULER:
            self._scrubbing = True
            self.seek_requested.emit(ms)
            return
        self._anchor = (x, self._selection_ms(x))
        self._dragging = False
        self._handle = ""
        active = self.state.clip(self.state.active_id)
        if self.state.valid:
            bounds = self.state.start_ms, self.state.end_ms
        elif active:
            bounds = active.start_ms, active.end_ms
        else:
            return
        for name, mark in zip(("start", "end"), bounds):
            if abs(x - self._x(mark)) <= 5:
                self._handle = name
                if not self.state.valid:
                    self.edit_requested.emit(active.id)
                break

    def mouseMoveEvent(self, event) -> None:
        if self._scrubbing:
            self.seek_requested.emit(self._ms(event.position().x()))
            return
        if self._anchor is None:
            return
        x = event.position().x()
        anchor_x, anchor_ms = self._anchor
        if not self._dragging and abs(x - anchor_x) < QApplication.startDragDistance():
            return
        self._dragging = True
        ms = self._selection_ms(x)
        if self._handle == "start":
            start, end = min(ms, self.state.end_ms - 1), self.state.end_ms
        elif self._handle == "end":
            start, end = self.state.start_ms, max(ms, self.state.start_ms + 1)
        else:
            start, end = sorted((anchor_ms, ms))
        self.marks_changed.emit(start, end)

    def mouseReleaseEvent(self, event) -> None:
        if self._scrubbing:
            self._scrubbing = False
            self.seek_requested.emit(self._ms(event.position().x()))
            return
        if self._anchor is None or event.button() != Qt.MouseButton.LeftButton:
            return
        self.mouseMoveEvent(event)
        if not self._dragging:
            ms = self._ms(event.position().x())
            clips = reversed(self.state.project.clips)
            clip = next((item for item in clips if item.start_ms <= ms < item.end_ms), None)
            if clip:
                self.clip_activated.emit(clip.id)
            self.seek_requested.emit(ms)
        self._anchor = None

    def wheelEvent(self, event) -> None:
        if self.seekable and event.modifiers() & Qt.KeyboardModifier.ControlModifier and event.angleDelta().y():
            self.zoom_requested.emit(1 if event.angleDelta().y() > 0 else -1)
            event.accept()
        else:
            event.ignore()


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
        toolbar = QWidget()
        controls = FlowLayout(toolbar, spacing=SPACING["xs"])
        controls.setContentsMargins(0, 0, 0, 0)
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
        for widget in (self.zoom_out, self.zoom_in, self.fit, thumbnails, waveform):
            controls.addWidget(widget)
        layout.addWidget(toolbar)
        layout.addWidget(self.canvas)
        self.scroll = QScrollBar(Qt.Orientation.Horizontal)
        self.scroll.setAccessibleName("Pan zoomed timeline")
        self.scroll.valueChanged.connect(self._pan)
        layout.addWidget(self.scroll)
        self.set_duration(0)

    def set_duration(self, duration_ms: int) -> None:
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
        self.scroll.setRange(0, min(limit, 2_000_000_000))
        self.scroll.setPageStep(max(1, min(self.canvas.span_ms, 2_000_000_000)))
        self.scroll.setValue(round(self.scroll.maximum() * origin / limit) if limit else 0)
        self._pan(self.scroll.value())

    def _pan(self, value: int) -> None:
        self.canvas.origin_ms = round(value * (self._duration - self.canvas.span_ms) / max(1, self.scroll.maximum()))
        self.viewport_changed.emit()
        self.canvas.update()
