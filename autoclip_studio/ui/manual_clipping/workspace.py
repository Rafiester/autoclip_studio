"""Manual Clipping selection workspace and its internal Editing Setup step."""

from pathlib import Path

from PySide6.QtCore import QEvent, QTimer, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractSpinBox, QApplication, QBoxLayout, QComboBox, QFileDialog, QFrame, QLineEdit, QMessageBox,
    QPlainTextEdit, QScrollArea, QStackedWidget, QTextEdit, QVBoxLayout, QWidget,
)

from ...manual_project import MediaSource, SelectionState, timestamp
from ..components import make_button, sync_button_icon
from ..style import FlowLayout
from ..theme import SPACING, SectionCard, theme_manager
from ..vector_text import VectorLabel
from .clips import SelectedClips
from .editing import EditingSetup
from .preview import ManualPreview
from .timeline import ManualTimeline


class ManualClippingWorkspace(QStackedWidget):
    def __init__(self) -> None:
        super().__init__()
        self.state = SelectionState()
        self._loading = False
        self._replacement_error = ""
        self._source_position = 0
        self.selection = QWidget()
        root = QVBoxLayout(self.selection)
        root.setContentsMargins(0, SPACING["ms"], 0, 0)
        root.setSpacing(SPACING["sm"])

        self.preview = ManualPreview()
        self.timeline = ManualTimeline(self.state)
        self.clips = SelectedClips()
        self.scroll = QScrollArea()
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidgetResizable(True)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, SPACING["xs"], 0)
        content_layout.setSpacing(SPACING["sm"])
        content_layout.addWidget(self._source_toolbar())
        board = QWidget()
        self.board = QBoxLayout(QBoxLayout.Direction.TopToBottom, board)
        self.board.setContentsMargins(0, 0, 0, 0)
        self.board.setSpacing(SPACING["sm"])
        left = QWidget()
        media = QVBoxLayout(left)
        media.setContentsMargins(0, 0, 0, 0)
        media.setSpacing(SPACING["sm"])
        media.addWidget(self.preview, 1)
        media.addWidget(self.timeline)
        self.board.addWidget(left, 2)
        self.board.addWidget(self.clips, 1)
        content_layout.addWidget(board, 1)
        self.scroll.setWidget(content)
        root.addWidget(self.scroll, 1)
        root.addWidget(self._actions())
        self.addWidget(self.selection)
        self.editing = EditingSetup(self.state.project)
        self.addWidget(self.editing)
        self.editing.back_requested.connect(lambda: self.setCurrentWidget(self.selection))

        self.preview.browse_requested.connect(self._browse)
        self.preview.file_dropped.connect(self.open_video)
        self.preview.source_ready.connect(self._loaded)
        self.preview.source_failed.connect(self._failed)
        self.preview.position_changed.connect(self.timeline.set_position)
        self.preview.availability_changed.connect(self.refresh)
        self.timeline.canvas.seek_requested.connect(self.preview.seek)
        self.timeline.canvas.marks_changed.connect(self._draw_marks)
        self.timeline.canvas.clip_activated.connect(self._activate_clip)
        self.clips.activated.connect(self._activate_clip)
        self.clips.edit_requested.connect(self._edit_clip)
        self.clips.preview_requested.connect(self._preview_clip)
        self.clips.remove_requested.connect(self._remove_clip)
        self.clips.clear_requested.connect(self._clear_clips)
        self.clips.move_requested.connect(self._move_clip)
        self.clips.renamed.connect(self._rename_clip)
        QApplication.instance().installEventFilter(self)
        theme_manager().theme_changed.connect(self._theme)
        self.refresh()

    def _source_toolbar(self) -> QWidget:
        toolbar = SectionCard(vector_text=True)
        self.source_layout = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        self.source_layout.setSpacing(SPACING["sm"])
        self.source_info = VectorLabel("No source video", objectName="muted", wordWrap=True)
        self.source_info.setTextFormat(Qt.TextFormat.PlainText)
        self.source_layout.addWidget(self.source_info, 1)
        actions = QWidget()
        row = self._flow(actions, on_card=True)
        self.source_button = self._button(row, "Open Video", self._browse, icon_name="folder-open")
        for label in ("Open Project", "Save Project"):
            self._button(row, label, None, tooltip="Manual project files are planned for a later phase.")
        self.source_layout.addWidget(actions, 1)
        toolbar.body_layout().addLayout(self.source_layout)
        return toolbar

    def _actions(self) -> QWidget:
        card = SectionCard(vector_text=True)
        self.selection_summary = VectorLabel(objectName="muted", wordWrap=True)
        card.body_layout().addWidget(self.selection_summary)
        actions = QWidget()
        row = self._flow(actions, on_card=True)
        self.mark_in = self._button(row, "Mark In", lambda: self._mark("start_ms"), tooltip="Mark the current position (I)")
        self.mark_out = self._button(row, "Mark Out", lambda: self._mark("end_ms"), tooltip="Mark the current position (O)")
        self.add_clip = self._button(row, "Add Selection", self._commit, tooltip="Set a valid start and end (Enter)")
        self.clear_selection = self._button(row, "Clear Selection", self._clear_marks)
        self.undo = self._button(row, "Undo", lambda: self._history(self.state.undo))
        self.redo = self._button(row, "Redo", lambda: self._history(self.state.redo))
        self.proceed = self._button(row, "Proceed to Editing", self._proceed, variant="primary")
        card.body_layout().addWidget(actions)
        return card

    @staticmethod
    def _button(row, title, callback, **options):
        button = make_button(title, **options)
        if callback is None:
            button.setEnabled(False)
        else:
            button.clicked.connect(callback)
        row.addWidget(button)
        return button

    @staticmethod
    def _flow(widget, *, on_card: bool = False) -> FlowLayout:
        if on_card:
            widget.setObjectName("manualActions")
            widget.setStyleSheet("QWidget#manualActions { background: transparent; }")
        layout = FlowLayout(widget, spacing=SPACING["xs"])
        layout.setContentsMargins(0, 0, 0, 0)
        return layout

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "board"):
            direction = QBoxLayout.Direction.LeftToRight if self.width() >= 1050 else QBoxLayout.Direction.TopToBottom
            if self.board.direction() != direction:
                self.board.setDirection(direction)
                self.source_layout.setDirection(direction)

    def _theme(self, _resolved: str) -> None:
        sync_button_icon(self.source_button, "folder-open")

    def hideEvent(self, event) -> None:
        self.preview.deactivate()
        super().hideEvent(event)

    def release_media(self) -> None:
        self._loading = False
        self._replacement_error = ""
        self.preview.release()

    def _browse(self) -> None:
        source = self.state.project.source
        path, _ = QFileDialog.getOpenFileName(self, "Open local video", str(source.path.parent) if source else "",
                                               "Video files (*.mp4 *.mkv *.mov *.webm *.avi *.m4v);;All files (*)")
        if path:
            self.open_video(path)

    def open_video(self, filename: str) -> None:
        if self._loading:
            return
        path = Path(filename)
        source = self.state.project.source
        if source and source.path == path:
            return
        if self.state.project.clips or self.state.start_ms is not None or self.state.end_ms is not None:
            answer = QMessageBox.question(self, "Replace source video?",
                                          "Replacing the source clears its selections and selection history.",
                                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                          QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._loading = True
        self._source_position = self.preview.position
        self.source_info.setText(f"Opening {path.name}…")
        self.refresh()
        self.preview.load(path)

    def _set_source(self, source: MediaSource | None) -> None:
        self.state.reset_source(source)
        self.timeline.set_duration(source.duration_ms if source else 0)
        self.refresh()

    def _loaded(self, source: MediaSource) -> None:
        self._loading = False
        resolution = f"{source.width} × {source.height}" if source.width and source.height else "Unknown resolution"
        fps = f"{source.nominal_fps:.3g} fps" if source.nominal_fps else "Unknown FPS"
        size = f"{source.size_bytes / 1024 ** 2:,.1f}\u00a0MB" if source.size_bytes else "Unknown file size"
        details = f"{source.path.name}  ·  {timestamp(source.duration_ms)}  ·  {resolution}  ·  {fps}  ·  {size}"
        self.source_info.setToolTip(str(source.path))
        if self._replacement_error:
            message, self._replacement_error = self._replacement_error, ""
            self.source_info.setText(f"Could not replace video. {message}\n{details}")
            self.preview.seek(self._source_position)
            self.refresh()
        else:
            self.source_info.setText(details)
            self._set_source(source)

    def _failed(self, message: str) -> None:
        previous = self.state.project.source
        if self._loading and previous and not self._replacement_error:
            self._replacement_error = message
            self.source_info.setText("Could not replace video. Reopening the previous source…")
            QTimer.singleShot(0, self, self._restore_source)
            return
        self._replacement_error = ""
        self._loading = False
        self.source_info.setToolTip("")
        self.source_info.setText(f"Could not open video. {message}")
        self._set_source(None)
        self.setCurrentWidget(self.selection)

    def _restore_source(self) -> None:
        source = self.state.project.source
        if self._loading and self._replacement_error and source:
            self.preview.load(source.path)

    def _activate_clip(self, clip_id: str) -> None:
        self.state.active_id = clip_id or None
        self.refresh()

    def _preview_clip(self) -> None:
        clip = self.state.clip(self.state.active_id)
        if clip:
            self.preview.preview_range(clip.start_ms, clip.end_ms)

    def _edit_clip(self) -> None:
        clip = self.state.clip(self.state.active_id)
        if clip:
            self.state.edit_range(clip)
            self.preview.pause()
            self.preview.seek(clip.start_ms)
            self.refresh()

    def _remove_clip(self) -> None:
        if self.state.active_id:
            self.state.remove(self.state.active_id)
            self.preview.pause()
            self.refresh()

    def _clear_clips(self) -> None:
        self.state.clear_clips()
        self.preview.pause()
        self.refresh()

    def _move_clip(self, offset: int) -> None:
        if self.state.active_id:
            self.state.move(self.state.active_id, offset)
            self.refresh()

    def _rename_clip(self, clip_id: str, name: str) -> None:
        self.state.rename(clip_id, name)
        clip = self.state.clip(clip_id)
        if clip:
            self.clips.name.setText(clip.name)
        self.refresh()

    def _draw_marks(self, start_ms: int, end_ms: int) -> None:
        self.preview.pause()
        self.state.start_ms, self.state.end_ms = start_ms, end_ms
        self.refresh()

    def _mark(self, field: str) -> None:
        if self.preview.seekable:
            setattr(self.state, field, self.preview.position)
            self.refresh()

    def _clear_marks(self) -> None:
        self.state.clear_marks()
        self.refresh()

    def _commit(self) -> None:
        if self.state.commit():
            self.refresh()

    def _history(self, action) -> None:
        action()
        self.preview.pause()
        self.refresh()

    def _proceed(self) -> None:
        if self.proceed.isEnabled():
            self.preview.deactivate()
            self.editing.refresh_summary()
            self.setCurrentWidget(self.editing)

    def refresh(self) -> None:
        state = self.state
        clips = state.project.clips
        seekable = self.preview.seekable and not self._loading
        self.source_button.setText("Replace Video" if state.project.source else "Open Video")
        for button in (self.source_button, self.preview.empty.browse_btn):
            button.setEnabled(not self._loading)
        self.timeline.canvas.seekable = seekable
        self.timeline.canvas.update()
        self.clips.refresh(clips, state.active_id, state.project.total_ms, seekable)
        self.mark_in.setEnabled(seekable)
        self.mark_out.setEnabled(seekable)
        self.add_clip.setEnabled(seekable and state.valid)
        self.add_clip.setText("Update Range" if state.editing_id else "Add Selection")
        self.clear_selection.setEnabled(state.start_ms is not None or state.end_ms is not None)
        self.undo.setEnabled(bool(state.undo_stack) and not self._loading)
        self.redo.setEnabled(bool(state.redo_stack) and not self._loading)
        self.proceed.setEnabled(bool(clips) and not self._loading)
        self.proceed.setToolTip("" if clips else "Add at least one valid selection first.")
        if state.valid:
            range_status = f"Selection {timestamp(state.end_ms - state.start_ms)}"
        elif state.start_ms is not None and state.end_ms is not None:
            range_status = "Mark Out must be after Mark In"
        elif state.start_ms is not None:
            range_status = "Set Mark Out to complete the selection"
        elif state.end_ms is not None:
            range_status = "Set Mark In to complete the selection"
        elif seekable:
            range_status = "Drag a range or mark its start and end"
        elif state.project.source:
            range_status = "This source does not support seeking"
        else:
            range_status = "Open a video to start selecting"
        self.selection_summary.setText(f"{range_status}  ·  {len(clips)} committed  ·  {timestamp(state.project.total_ms)} selected")

    def eventFilter(self, watched, event) -> bool:
        if event.type() != QEvent.Type.KeyPress or not self.isVisible() or self.currentWidget() is not self.selection:
            return False
        focus = QApplication.focusWidget()
        if focus is None or not self.selection.isAncestorOf(focus) or QApplication.activeModalWidget():
            return False
        editor = focus
        while editor is not self.selection:
            if isinstance(editor, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox, QComboBox)):
                return False
            editor = editor.parentWidget()
        if (isinstance(focus, QAbstractButton)
                and event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter)):
            return False
        if event.matches(QKeySequence.StandardKey.Undo):
            action = self.undo
        elif event.matches(QKeySequence.StandardKey.Redo):
            action = self.redo
        elif event.modifiers() in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier):
            action = {
                Qt.Key.Key_Space: self.preview.play,
                Qt.Key.Key_I: self.mark_in,
                Qt.Key.Key_O: self.mark_out,
                Qt.Key.Key_Return: self.add_clip,
                Qt.Key.Key_Enter: self.add_clip,
                Qt.Key.Key_Delete: self.clips.remove,
            }.get(event.key())
            if self.preview.source:
                if event.key() == Qt.Key.Key_K:
                    self.preview.pause()
                    return True
                if event.key() == Qt.Key.Key_L:
                    self.preview.play_forward()
                    return True
        else:
            return False
        if action and action.isEnabled():
            if not event.isAutoRepeat():
                action.click()
            return True
        return False
