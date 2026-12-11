"""Selected range list and operations on its active clip."""

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QLineEdit, QListWidget, QListWidgetItem, QStackedWidget, QVBoxLayout, QWidget

from ...manual_project import ClipRange, timestamp
from ..components import CONTROL_HEIGHT, EmptyState, make_button, sync_button_icon
from ..theme import SPACING, SectionCard, theme_manager
from ..vector_text import VectorItemDelegate, VectorLabel
from .controls import ManualControlRow, control_group


class SelectedClips(SectionCard):
    activated = Signal(str)
    renamed = Signal(str, str)
    preview_requested = Signal()
    edit_requested = Signal()
    remove_requested = Signal()
    clear_requested = Signal()
    move_requested = Signal(int)

    def __init__(self) -> None:
        super().__init__("Selected Clips", vector_text=True)
        self.title_label.setObjectName("sectionHeading")
        self.setMinimumWidth(160)
        self._clips: tuple[ClipRange, ...] = ()
        self._active_id = None
        body = self.body_layout()
        body.setContentsMargins(*(SPACING["md"],) * 4)
        body.setSpacing(SPACING["sm2"])
        self.summary = VectorLabel(objectName="muted", wordWrap=True)
        body.addWidget(self.summary)
        self.list = QListWidget()
        self.list.setAccessibleName("Selected clips in output order")
        self.list.setItemDelegate(VectorItemDelegate(self.list))
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list.setMinimumHeight(56)
        self.list.currentItemChanged.connect(self._activated)
        view = QStackedWidget()
        self.empty = EmptyState("film", "No clips selected", "Select a range, then choose Add Selection.")
        empty_page = QWidget()
        empty_page.setObjectName("manualEmptyClips")
        empty_page.setStyleSheet("QWidget#manualEmptyClips { background: transparent; }")
        empty_layout = QVBoxLayout(empty_page)
        empty_layout.setContentsMargins(0, 0, 0, 0)
        empty_layout.addStretch()
        empty_layout.addWidget(self.empty)
        empty_layout.addStretch()
        view.addWidget(empty_page)
        view.addWidget(self.list)
        self.empty_page = empty_page
        self.view = view
        body.addWidget(view, 1)
        self.name = QLineEdit()
        self.name.setAccessibleName("Active clip name")
        self.name.setPlaceholderText("Clip name")
        self.name.editingFinished.connect(self._rename)
        body.addWidget(self.name)

        actions = ManualControlRow()
        actions.setObjectName("manualClipActions")
        actions.setStyleSheet("QWidget#manualClipActions { background: transparent; }")
        row = actions.flow
        self.preview = self._button("Preview", self.preview_requested.emit)
        self.edit = self._button("Edit Range", self.edit_requested.emit)
        self.remove = self._button("Remove", self.remove_requested.emit, variant="destructive")
        self.up = self._button("Move Up", lambda: self.move_requested.emit(-1))
        self.down = self._button("Move Down", lambda: self.move_requested.emit(1))
        self.clear = self._button("Clear All", self.clear_requested.emit, variant="destructive")
        row.addWidget(control_group(self.preview, self.edit, self.remove))
        row.addWidget(control_group(self.up, self.down))
        row.addWidget(self.clear)
        row.trailing = self.clear
        self._action_icons = (
            (self.preview, "play"), (self.edit, "sliders-horizontal"), (self.remove, "x"),
            (self.up, "arrow-up"), (self.down, "arrow-down"), (self.clear, "trash-2"),
        )
        self._compact_actions = None
        body.addWidget(actions)
        theme_manager().theme_changed.connect(self._sync_action_icons)
        self.refresh((), None, 0, False)

    @staticmethod
    def _button(title, callback, **options):
        button = make_button(title, accessible_name=title, tooltip=title, **options)
        button.clicked.connect(callback)
        return button

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        compact = self.width() < 350
        if compact == self._compact_actions:
            return
        self._compact_actions = compact
        for button, _icon in self._action_icons:
            icon_only = button in (self.up, self.down) or (compact and button is not self.clear)
            button.setText("" if icon_only else button.accessibleName())
            button.setMinimumWidth(CONTROL_HEIGHT if icon_only else 0)
            button.setMaximumWidth(CONTROL_HEIGHT if icon_only else 16777215)
            button.setStyleSheet("padding: 0;" if icon_only else "")
        self._sync_action_icons()

    def _sync_action_icons(self, *_args) -> None:
        for button, icon in self._action_icons:
            if not button.text():
                sync_button_icon(button, icon, "destructive" if button is self.remove else "secondary")
            else:
                button.setIcon(QIcon())

    def _activated(self, item, _previous) -> None:
        self.activated.emit(item.data(Qt.ItemDataRole.UserRole) if item else "")

    def _rename(self) -> None:
        if self._active_id:
            self.renamed.emit(self._active_id, self.name.text())

    def refresh(self, clips: tuple[ClipRange, ...], active_id: str | None, total_ms: int, seekable: bool) -> None:
        active_changed = active_id != self._active_id
        active_row = next((i for i, clip in enumerate(clips) if clip.id == active_id), -1)
        active = clips[active_row] if active_row >= 0 else None
        if clips != self._clips:
            scroll = self.list.verticalScrollBar().value()
            with QSignalBlocker(self.list):
                self.list.clear()
                for index, clip in enumerate(clips, 1):
                    details = (f"{timestamp(clip.start_ms)} – {timestamp(clip.end_ms)}"
                               f"\nDuration  {timestamp(clip.duration_ms)}")
                    item = QListWidgetItem(f"{index}. {clip.name}\n{details}")
                    item.setToolTip(f"{clip.name}\n{details}")
                    item.setData(Qt.ItemDataRole.UserRole, clip.id)
                    self.list.addItem(item)
            self.list.verticalScrollBar().setValue(scroll)
        if clips != self._clips or active_changed:
            with QSignalBlocker(self.list):
                self.list.setCurrentRow(active_row)
        self._clips, self._active_id = clips, active_id
        self.view.setCurrentWidget(self.list if clips else self.empty_page)
        plural = "clip" if len(clips) == 1 else "clips"
        self.summary.setText(f"{len(clips)} {plural}   ·   {timestamp(total_ms)} selected")
        if active_changed or not self.name.hasFocus():
            self.name.setText(active.name if active else "")
        self.name.setEnabled(active is not None)
        self.preview.setEnabled(seekable and active is not None)
        self.edit.setEnabled(seekable and active is not None)
        self.remove.setEnabled(active is not None)
        self.up.setEnabled(active_row > 0)
        self.down.setEnabled(0 <= active_row < len(clips) - 1)
        self.clear.setEnabled(bool(clips))
