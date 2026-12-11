"""Wrapping controls whose minimum height follows their width inside splitters."""

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QWidget

from ..style import FlowLayout
from ..theme import SPACING


class ManualControlRow(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.flow = FlowLayout(self, spacing=SPACING["xs"])
        self.flow.setContentsMargins(0, 0, 0, 0)

    def event(self, event) -> bool:
        handled = super().event(event)
        if event.type() in (QEvent.Type.Resize, QEvent.Type.LayoutRequest):
            height = self.flow.heightForWidth(self.width())
            if height != self.minimumHeight():
                self.setMinimumHeight(height)
        return handled
