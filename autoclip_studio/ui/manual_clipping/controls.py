"""Wrapping controls whose minimum height follows their width inside splitters."""

from PySide6.QtCore import QEvent, QRect, Qt
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QWidget

from ..style import FlowLayout
from ..theme import SPACING
from ..vector_text import VectorLabel, elided_vector_text


class _AlignedFlow(FlowLayout):
    def __init__(self, parent, spacing, alignment):
        super().__init__(parent, spacing=spacing)
        self.alignment = alignment
        self.trailing = None

    def _do_layout(self, rect, *, apply_geom):
        rows = [[]]
        used = 0
        for item in self._items:
            if item.isEmpty():
                continue
            size = item.sizeHint()
            gap = self.spacing() if rows[-1] else 0
            if rows[-1] and used + gap + size.width() > rect.width():
                rows.append([])
                used = gap = 0
            rows[-1].append((item, size))
            used += gap + size.width()
        y = rect.y()
        for row in rows:
            if not row:
                continue
            height = max(size.height() for _, size in row)
            width = sum(size.width() for _, size in row) + (len(row) - 1) * self.spacing()
            spare = max(0, rect.width() - width)
            x = rect.x()
            if self.alignment == Qt.AlignmentFlag.AlignRight:
                x += spare
            elif self.alignment == Qt.AlignmentFlag.AlignHCenter:
                x += spare // 2
            if apply_geom:
                for item, size in row:
                    if item.widget() is self.trailing:
                        x += spare
                    item.setGeometry(QRect(x, y + (height - size.height()) // 2, size.width(), size.height()))
                    x += size.width() + self.spacing()
            y += height + self.spacing()
        return max(0, y - rect.y() - self.spacing())


class ManualControlRow(QWidget):
    def __init__(self, *, spacing=SPACING["xs"], alignment=Qt.AlignmentFlag.AlignLeft) -> None:
        super().__init__()
        self.flow = _AlignedFlow(self, spacing, alignment)
        self.flow.setContentsMargins(0, 0, 0, 0)

    def event(self, event) -> bool:
        handled = super().event(event)
        if event.type() in (QEvent.Type.Resize, QEvent.Type.LayoutRequest):
            height = self.flow.heightForWidth(self.width())
            if height != self.minimumHeight():
                self.setMinimumHeight(height)
        return handled


def control_group(*widgets, spacing=SPACING["xs"]) -> QWidget:
    group = QWidget(objectName="manualControlGroup")
    group.setStyleSheet("QWidget#manualControlGroup { background: transparent; }")
    layout = QHBoxLayout(group)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(spacing)
    for widget in widgets:
        layout.addWidget(widget)
    return group


class SourceLine(VectorLabel):
    def __init__(self, text="", *, objectName=""):
        super().__init__(objectName=objectName)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setText(text)

    def setText(self, text):
        self.full_text = text
        self.setAccessibleName(text)
        self.setToolTip(text)
        self._elide()

    def _elide(self):
        super().setText(elided_vector_text(self.font(), self.full_text, Qt.TextElideMode.ElideRight, self.contentsRect().width()))

    def event(self, event):
        handled = super().event(event)
        if hasattr(self, "full_text") and event.type() in (QEvent.Type.Resize, QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._elide()
        return handled
