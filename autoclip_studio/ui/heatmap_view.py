"""Project replay inspection using timestamped YouTube activity."""
from __future__ import annotations

from bisect import bisect_right

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QToolTip, QVBoxLayout, QWidget

from ..heatmap import HeatmapPoint, HighlightRegion, format_clock, parse_heatmap, summarize_heatmap
from .icons import lucide_icon
from .motion import BusySpinner
from .theme import SPACING, theme_manager
from .vector_text import VectorLabel, draw_vector_text


class _HeatmapGraph(QWidget):
    peak_selected = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(88)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Audience replay graph")
        self.setAccessibleDescription("Use Left and Right to inspect replay peaks. Selection is informational.")
        self._points: list[HeatmapPoint] = []
        self._starts: list[float] = []
        self._regions: list[HighlightRegion] = []
        self._hover_idx = -1
        self._selected = -1
        self._duration = 0.0
        self._placeholder = "Load a video to view replay activity"

    def set_placeholder(self, text: str) -> None:
        self._placeholder = text
        self.update()

    def set_data(self, points: list[HeatmapPoint], regions: list[HighlightRegion], duration: float = 0.0) -> None:
        self._points = points
        self._starts = [point.start_time for point in points]
        self._regions = sorted(regions[:5], key=lambda region: region.peak_time)
        self._duration = max(duration, max((point.end_time for point in points), default=0.0), 1.0)
        self._hover_idx = self._selected = -1
        self.setToolTip("")
        self.peak_selected.emit(None)
        self.update()

    @property
    def has_data(self) -> bool:
        return bool(self._points)

    def _plot(self) -> QRectF:
        return QRectF(self.rect()).adjusted(28, 10, -28, -24)

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip and self.toolTip():
            anchor = event.pos()
            if self._hover_idx >= 0:
                anchor = self._position(self._points[self._hover_idx].midpoint, 0).toPoint()
            QToolTip.showText(self.mapToGlobal(QPoint(anchor.x() + 8, anchor.y() + 8)), self.toolTip(), self, self.rect())
            return True
        return super().event(event)

    def _position(self, time: float, intensity: float) -> QPointF:
        rect = self._plot()
        return QPointF(rect.left() + time / self._duration * rect.width(),
                       rect.bottom() - intensity * rect.height())

    def _select(self, index: int) -> None:
        self._selected = index
        item = self._regions[index] if index >= 0 else None
        self.peak_selected.emit(item)
        self.update()

    def mouseMoveEvent(self, event) -> None:
        plot = self._plot()
        if not self._points or not plot.adjusted(0, -6, 0, 0).contains(event.position()):
            index = -1
        else:
            time = (event.position().x() - plot.left()) / plot.width() * self._duration
            index = bisect_right(self._starts, time) - 1
            if index >= 0 and time > self._points[index].end_time:
                index = -1
        if index != self._hover_idx:
            self._hover_idx = index
            if index >= 0:
                point = self._points[index]
                self.setToolTip(f"{format_clock(point.start_time)}–{format_clock(point.end_time)}"
                                f"\nRelative replay intensity: {point.value:.0%}")
            else:
                self.setToolTip("")
            self.update()

    def leaveEvent(self, event) -> None:
        self._hover_idx = -1
        self.setToolTip("")
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            for index, peak in enumerate(self._regions):
                center = self._position(peak.peak_time, peak.peak_intensity)
                if (center - event.position()).manhattanLength() <= 16:
                    self._select(index)
                    event.accept()
                    return
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:
        keys = Qt.Key
        key = event.key()
        if self._regions and key in (keys.Key_Left, keys.Key_Right, keys.Key_Home, keys.Key_End, keys.Key_Escape):
            last = len(self._regions) - 1
            index = {
                keys.Key_Left: max(0, self._selected - 1) if self._selected >= 0 else last,
                keys.Key_Right: min(last, self._selected + 1),
                keys.Key_Home: 0, keys.Key_End: last, keys.Key_Escape: -1,
            }[key]
            self._select(index)
            event.accept()
            return
        super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.update()

    def paintEvent(self, _event) -> None:
        tokens = theme_manager().tokens
        accent = QColor(tokens["brand_primary"])
        text = QColor(tokens["text_secondary"])
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bounds = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        painter.setPen(QPen(QColor(tokens["focus_ring"] if self.hasFocus() else tokens["border_subtle"]), 1.5 if self.hasFocus() else 1.0))
        painter.setBrush(QColor(tokens["bg_surface"] if self._points else tokens["bg_alt_row"]))
        painter.drawRoundedRect(bounds, 6, 6)
        rect = self._plot()
        if not self._points:
            grid_pen = QPen(QColor(tokens["border_subtle"]), 1, Qt.PenStyle.DashLine)
            painter.setPen(grid_pen)
            for frac in (0.2, 0.5, 0.8):
                y = bounds.top() + bounds.height() * frac
                painter.drawLine(QPointF(bounds.left() + 18, y), QPointF(bounds.right() - 18, y))
            if self._placeholder:
                font = painter.font()
                font.setPixelSize(13)
                painter.setFont(font)
                fm = painter.fontMetrics()
                text_w = fm.horizontalAdvance(self._placeholder) + 28
                pill = QRectF(0, 0, min(bounds.width() - 24, text_w), 28)
                pill.moveCenter(bounds.center())
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(tokens["bg_elevated"]))
                painter.drawRoundedRect(pill, 6, 6)
                draw_vector_text(painter, pill, Qt.AlignmentFlag.AlignCenter, self._placeholder, color=text)
            return
        painter.setPen(QColor(tokens["border_subtle"]))
        for level in (0, .5, 1):
            painter.drawLine(self._position(0, level), self._position(self._duration, level))
        coords = [self._position(point.midpoint, point.value) for point in self._points]
        if coords:
            line = QPainterPath(coords[0])
            for i, (point, coordinate) in enumerate(zip(self._points, coords)):
                follows = i > 0 and point.start_time <= self._points[i - 1].end_time + .01
                continues = i + 1 < len(coords) and self._points[i + 1].start_time <= point.end_time + .01
                if follows:
                    line.lineTo(coordinate)
                else:
                    line.moveTo(self._position(point.start_time, point.value))
                    line.lineTo(coordinate)
                if not continues:
                    line.lineTo(self._position(point.end_time, point.value))
            painter.setPen(QPen(accent, 2))
            painter.drawPath(line)
        for index, region in enumerate(self._regions):
            center = self._position(region.peak_time, region.peak_intensity)
            if index == self._selected:
                painter.setPen(QPen(accent, 1, Qt.PenStyle.DashLine))
                painter.drawLine(center, QPointF(center.x(), rect.bottom()))
            painter.setPen(QPen(accent, 2))
            painter.setBrush(accent if index == self._selected else QColor(tokens["bg_surface"]))
            radius = 5.5 if index == self._selected else 4.0
            painter.drawEllipse(center, radius, radius)
        if 0 <= self._hover_idx < len(coords):
            center = coords[self._hover_idx]
            painter.setPen(QPen(text, 1, Qt.PenStyle.DotLine))
            painter.drawLine(QPointF(center.x(), rect.top()), QPointF(center.x(), rect.bottom()))
        painter.setPen(text)
        font = painter.font()
        font.setPixelSize(12)
        painter.setFont(font)
        for fraction in (0., .25, .5, .75, 1.) if rect.width() >= 420 else (0., .5, 1.):
            x = self._position(self._duration * fraction, 0).x()
            draw_vector_text(
                painter,
                QRectF(x - 32, rect.bottom() + 4, 64, 18),
                Qt.AlignmentFlag.AlignCenter,
                format_clock(self._duration * fraction),
                color=text,
            )


class AudienceHeatmapWidget(QFrame):
    def __init__(self) -> None:
        super().__init__(objectName="projectReplay")
        self._empty_visible = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(SPACING["sm"])

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(SPACING["sm"])
        self._icon_label = QLabel()
        self._icon_label.setFixedSize(15, 15)
        self.title_label = VectorLabel("Audience Replay", objectName="projectSubheading")
        self.loading_spinner = BusySpinner()
        self.loading_spinner.hide()
        self.peaks_label = VectorLabel(wordWrap=False, objectName="helperText")
        self.peaks_label.setMinimumWidth(0)
        self.selection_label = VectorLabel(objectName="helperText", wordWrap=False)
        self.selection_label.setMinimumWidth(0)
        header.addWidget(self._icon_label, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.title_label, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.loading_spinner, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.peaks_label, 1, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.selection_label, 1, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
        layout.addLayout(header)

        self.graph = _HeatmapGraph()
        self.graph.peak_selected.connect(self._show_selection)
        layout.addWidget(self.graph)

        theme_manager().theme_changed.connect(self.apply_theme)
        self.apply_theme()
        self.show_placeholder("Load a YouTube video to inspect replay peaks.")

    def show_loading(self, message: str = "Fetching audience replay data…") -> None:
        self._empty_visible = True
        self.title_label.show()
        self._icon_label.show()
        self.loading_spinner.show()
        self.graph.set_data([], [])
        self.graph.set_placeholder(message)
        self.graph.hide()
        self.peaks_label.setText(message)
        self.peaks_label.show()
        self.selection_label.hide()
        self.show()

    def show_placeholder(self, message: str = "Load a YouTube video to inspect replay peaks.") -> None:
        self._empty_visible = True
        self.loading_spinner.hide()
        self.title_label.show()
        self._icon_label.show()
        self.graph.set_data([], [])
        self.graph.set_placeholder(message)
        self.graph.hide()
        self.peaks_label.setText(message)
        self.peaks_label.show()
        self.selection_label.hide()
        self.show()

    def clear(self) -> None:
        self.loading_spinner.hide()
        self.graph.set_data([], [])
        self.hide()

    def show_state(self, message: str) -> None:
        self._empty_visible = False
        self.loading_spinner.hide()
        self.title_label.show()
        self._icon_label.show()
        if self.graph.has_data:
            self.graph.set_data([], [])
        self.graph.hide()
        self.peaks_label.setText(message)
        self.peaks_label.show()
        self.selection_label.hide()
        self.show()

    def apply_theme(self, _resolved: str = "") -> None:
        t = theme_manager().tokens
        self._icon_label.setPixmap(
            lucide_icon("chart-no-axes-column", t["text_secondary"], 15).pixmap(
                QSize(15, 15), self._icon_label.devicePixelRatioF()
            )
        )
        self.graph.update()

    def _show_selection(self, region: HighlightRegion | None) -> None:
        if region is None:
            message = "Click a peak or use ←/→ to inspect"
        else:
            message = f"Peak {format_clock(region.peak_time)} · {region.peak_intensity:.0%} intensity"
        self.selection_label.setText(message)

    def set_heatmap(self, raw_heatmap: object, *, duration: float | None = None,
                    min_duration: float = 25.0, max_duration: float = 60.0) -> bool:
        points = parse_heatmap(raw_heatmap, duration=duration)
        summary = summarize_heatmap(points, min_duration=min_duration, max_duration=max_duration,
                                    video_duration=duration)
        if not summary.available:
            return False
        self._empty_visible = False
        self.loading_spinner.hide()
        self.title_label.show()
        self._icon_label.show()
        self.graph.set_placeholder("")
        self.graph.set_data(list(summary.points), list(summary.regions), float(duration or 0.0))
        self.graph.show()
        self.peaks_label.hide()
        self.selection_label.setVisible(bool(summary.regions))
        self.show()
        return True
