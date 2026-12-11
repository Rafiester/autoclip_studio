"""Manual Clipping selection workspace and its internal Editing Setup step."""

from pathlib import Path

from PySide6.QtCore import QEvent, QTimer, Qt, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractSpinBox, QApplication, QBoxLayout, QComboBox, QFileDialog, QFrame, QInputDialog, QLineEdit, QMessageBox,
    QPlainTextEdit, QScrollArea, QSplitter, QStackedWidget, QTextEdit, QVBoxLayout, QWidget,
)

from ...manual_files import load_project, project_record, save_project, source_signature
from ...manual_media import VIDEO_EXTENSIONS, inspect_source
from ...manual_project import ManualProject, MediaSource, SelectionState, parse_timestamp, timestamp
from ..components import make_button, sync_button_icon
from ..theme import SPACING, SectionCard, theme_manager
from ..vector_text import VectorLabel
from .clips import SelectedClips
from .controls import ManualControlRow, SourceLine, control_group
from .editing import EditingSetup
from .editing_review import EditingReviewWorkspace
from .preview import ManualPreview
from .subtitle_review import SubtitleReviewWorkspace
from .timeline import ManualTimeline
from .tasks import MediaTask
from .timeline_media import TimelineMedia


class ManualClippingWorkspace(QStackedWidget):
    tasks_idle = Signal()
    export_requested = Signal(object)

    def __init__(self, *, settings_provider=None) -> None:
        super().__init__()
        self._settings_provider = settings_provider
        self.state = SelectionState()
        self.probe_task = MediaTask(self)
        self.probe_task.idle.connect(self.tasks_idle)
        self._loading = False
        self.project_path = None
        self._saved_record = None
        self._pending_project = None
        self._replacement_error = ""
        self._source_position = 0
        self.selection = QWidget()
        root = QVBoxLayout(self.selection)
        root.setContentsMargins(0, SPACING["ms"], 0, 0)
        root.setSpacing(SPACING["sm"])

        self.preview = ManualPreview()
        self.preview.frame_task.idle.connect(self.tasks_idle)
        self.preview.load_task.idle.connect(self.tasks_idle)
        self.timeline = ManualTimeline(self.state)
        self.timeline_media = TimelineMedia(self.timeline, self)
        self.timeline_media.thumbs.idle.connect(self.tasks_idle)
        self.timeline_media.wave.idle.connect(self.tasks_idle)
        self.clips = SelectedClips()
        self.scroll = QScrollArea()
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidgetResizable(True)
        root.addWidget(self._source_toolbar())
        self.upper_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.upper_splitter.setAccessibleName("Selected clips and video preview")
        self.upper_splitter.setChildrenCollapsible(False)
        self.upper_splitter.addWidget(self.clips)
        self.upper_splitter.addWidget(self.preview)
        self.upper_splitter.setSizes([390, 610])

        self.timeline.layout().insertWidget(0, self._actions())
        self.workspace_splitter = QSplitter(Qt.Orientation.Vertical)
        self.workspace_splitter.setAccessibleName("Preview and timeline height")
        self.workspace_splitter.setChildrenCollapsible(False)
        self.workspace_splitter.addWidget(self.upper_splitter)
        self.workspace_splitter.addWidget(self.timeline)
        self.workspace_splitter.setSizes([600, 400])
        self.scroll.setWidget(self.workspace_splitter)
        root.addWidget(self.scroll, 1)
        self.addWidget(self.selection)
        self._create_editing_setup()

        self.preview.browse_requested.connect(self._browse)
        self.preview.file_dropped.connect(self.open_video)
        self.preview.source_ready.connect(self._loaded)
        self.preview.source_failed.connect(self._failed)
        self.preview.position_changed.connect(self._playhead_changed)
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

    def _create_editing_setup(self) -> None:
        if hasattr(self, "editing"):
            self.removeWidget(self.editing)
            self.editing.deleteLater()
        if hasattr(self, "subtitle_review"):
            self.subtitle_review.cancel_all()
            self.removeWidget(self.subtitle_review)
            self.subtitle_review.deleteLater()
        if hasattr(self, "editing_review"):
            self.editing_review.cancel_all()
            self.removeWidget(self.editing_review)
            self.editing_review.deleteLater()
        default_model = "large-v2"
        if callable(self._settings_provider):
            try:
                default_model = str(self._settings_provider().data.get("whisper_model") or "large-v2")
            except Exception:
                default_model = "large-v2"
        self.editing = EditingSetup(
            self.state.project, default_whisper_model=default_model, settings_provider=self._settings_provider,
        )
        self.addWidget(self.editing)
        self.editing.back_requested.connect(lambda: self.setCurrentWidget(self.selection))
        self.editing.export_requested.connect(lambda: self.export_requested.emit(self.state.project))
        self.editing.subtitle_review_requested.connect(self._open_subtitle_review)
        self.editing.editing_review_requested.connect(self._open_editing_review)
        self.editing.director_run_requested.connect(lambda: self._open_editing_review(auto_run_director=True))
        self.editing.preview_audio_track_requested.connect(self._preview_audio_track)

        self.subtitle_review = SubtitleReviewWorkspace(self.state.project, settings_provider=self._settings_provider)
        self.subtitle_review.tasks_idle.connect(self.tasks_idle)
        self.subtitle_review.back_requested.connect(self._back_from_subtitle_review)
        self.subtitle_review.export_requested.connect(lambda: self.export_requested.emit(self.state.project))
        self.subtitle_review.play_source_range_requested.connect(self._play_review_context)
        self.addWidget(self.subtitle_review)

        self.editing_review = EditingReviewWorkspace(
            self.state.project, settings_provider=self._settings_provider,
        )
        self.editing_review.tasks_idle.connect(self.tasks_idle)
        self.editing_review.back_requested.connect(self._back_from_editing_review)
        self.editing_review.export_requested.connect(lambda: self.export_requested.emit(self.state.project))
        self.addWidget(self.editing_review)

    def _open_editing_review(self, auto_run_director: bool = False) -> None:
        self.preview.deactivate()
        self.editing_review.refresh()
        self.setCurrentWidget(self.editing_review)
        if auto_run_director:
            self.editing_review.start_ai_director()

    def _back_from_editing_review(self) -> None:
        self.editing_review.cancel_all()
        self.editing.refresh_summary()
        self.setCurrentWidget(self.editing)

    def _open_subtitle_review(self, auto_generate: bool = False) -> None:
        self.preview.deactivate()
        self.subtitle_review.refresh()
        self.setCurrentWidget(self.subtitle_review)
        if (
            auto_generate
            and not self.state.project.subtitles.events
            and self.state.project.editing.subtitles.mode != "manual"
            and self.state.project.source is not None
            and self.state.project.source.audio
        ):
            self.subtitle_review.start_transcription(confirm_overwrite=False)

    def _back_from_subtitle_review(self) -> None:
        self.preview.pause()
        self.editing.refresh_summary()
        self.setCurrentWidget(self.editing)

    def _preview_audio_track(self, combo_index: int) -> None:
        if self.preview.player and 0 <= combo_index < len(self.preview.player.audioTracks()):
            self.preview.player.setActiveAudioTrack(combo_index)
            if self.state.project.clips:
                clip = self.state.project.clips[0]
                self.preview.preview_range(clip.start_ms, min(clip.end_ms, clip.start_ms + 4000))

    def _play_review_context(self, start_ms: int, end_ms: int) -> None:
        if self.preview.seekable:
            self.preview.preview_range(start_ms, end_ms)

    def confirm_discard(self) -> bool:
        project = self.state.project
        if project.source is None or project_record(project) == self._saved_record:
            return True
        if self._saved_record is None and not project.clips:
            return True
        answer = QMessageBox.question(
            self, "Save Manual Clipping changes?", "Save this project before replacing or closing it?",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
        if answer == QMessageBox.StandardButton.Save:
            return self._save()
        return answer == QMessageBox.StandardButton.Discard

    def _save(self, *, save_as: bool = False) -> bool:
        project = self.state.project
        if project.source is None or self._loading:
            return False
        path = self.project_path
        if path is None or save_as:
            suggestion = path or project.source.path.with_suffix(".autoclip.json")
            filename, _ = QFileDialog.getSaveFileName(self, "Save Manual Clipping project", str(suggestion),
                                                      "Manual Clipping project (*.autoclip.json)")
            if not filename:
                return False
            path = Path(filename)
        try:
            save_project(path, project)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Cannot save project", str(error))
            return False
        self.project_path = path
        self._saved_record = project_record(project)
        self.save_button.setToolTip(f"Project saved to {path}")
        return True

    def _new_project(self) -> None:
        if self._loading or not self.confirm_discard():
            return
        self.release_media()
        self.project_path = self._saved_record = self._pending_project = None
        self.state.project = ManualProject()
        self._create_editing_setup()
        self._set_source(None)
        self.source_info.setText("No source video")
        self.source_metadata.setText("")

    def _open_project(self) -> None:
        if self._loading or self.probe_task.busy:
            return
        filename, _ = QFileDialog.getOpenFileName(self, "Open Manual Clipping project", "",
                                                  "Manual Clipping project (*.autoclip.json *.json)")
        if not filename or not self.confirm_discard():
            return
        path = Path(filename)
        try:
            loaded = load_project(path)
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, "Cannot open project", str(error))
            return
        source = loaded.source.path
        if not source.is_absolute():
            source = path.parent / source
        if not source.is_file():
            source_name, _ = QFileDialog.getOpenFileName(
                self, f"Locate {source.name}", str(path.parent), "Local video (*)")
            if not source_name:
                return
            source = Path(source_name)
        self._pending_project = (path, loaded)
        self._begin_import(source)

    def _inspect_loaded_project(self, source: MediaSource) -> None:
        if self._pending_project:
            _, project = self._pending_project
            if any(clip.end_ms > source.duration_ms for clip in project.clips):
                self._probe_failed("The replacement video is too short for the saved selections.")
                return
            if source_signature(project.source) != source_signature(source):
                accepted = QMessageBox.question(
                    self, "Confirm source relink",
                    "The source metadata changed. Keep the saved selections on this video?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel,
                )
                if accepted != QMessageBox.StandardButton.Yes:
                    self._probe_failed("Source relink was cancelled.")
                    return
        self.preview.load(source)

    def _source_toolbar(self) -> QWidget:
        toolbar = SectionCard(vector_text=True)
        toolbar.body_layout().setContentsMargins(*(SPACING["sm"],) * 4)
        self.source_layout = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        self.source_layout.setSpacing(SPACING["xs"])
        info = QWidget(objectName="manualSourceInfo")
        info.setStyleSheet("QWidget#manualSourceInfo { background: transparent; }")
        details = QVBoxLayout(info)
        details.setContentsMargins(0, 0, 0, 0)
        details.setSpacing(SPACING["2xs"])
        self.source_info = SourceLine("No source video", objectName="cardTitle")
        self.source_metadata = SourceLine(objectName="muted")
        details.addWidget(self.source_info)
        details.addWidget(self.source_metadata)
        self.source_layout.addWidget(info, 1)
        actions = ManualControlRow(alignment=Qt.AlignmentFlag.AlignRight)
        row = actions.flow
        self.source_button = self._button(row, "Open Video", self._browse, icon_name="folder-open")
        self.new_button = self._button(row, "New Project", self._new_project)
        self.open_button = self._button(row, "Open Project", self._open_project)
        self.save_button = self._button(row, "Save Project", self._save)
        self.save_as_button = self._button(row, "Save As", lambda: self._save(save_as=True))
        self.source_layout.addWidget(actions, 2)
        toolbar.body_layout().addLayout(self.source_layout)
        return toolbar

    def _actions(self) -> QWidget:
        actions = ManualControlRow(spacing=SPACING["sm"])
        actions.setAccessibleName("Timeline actions")
        actions.setToolTip(self.timeline.canvas.SELECTION_GUIDANCE)
        row = actions.flow
        self.mark_in = self._button(None, "Mark In", lambda: self._mark("start_ms"), tooltip="Mark the current position (I)")
        self.mark_out = self._button(None, "Mark Out", lambda: self._mark("end_ms"), tooltip="Mark the current position (O)")
        self.add_clip = self._button(None, "Add Selection", self._commit, tooltip="Set a valid start and end (Enter)")
        self.clear_selection = self._button(None, "Clear Selection", self._clear_marks)
        self.undo = self._button(None, "Undo", lambda: self._history(self.state.undo))
        self.redo = self._button(None, "Redo", lambda: self._history(self.state.redo))
        row.addWidget(control_group(self.mark_in, self.mark_out, self.add_clip, self.clear_selection))
        row.addWidget(control_group(self.undo, self.redo))
        row.addWidget(control_group(*self.timeline.display_controls[:3]))
        row.addWidget(control_group(*self.timeline.display_controls[3:], spacing=SPACING["sm"]))
        self.proceed = self._button(None, "Proceed to Editing", self._proceed, variant="primary")
        row.addWidget(self.proceed)
        row.trailing = self.proceed
        return actions

    @staticmethod
    def _button(row, title, callback, **options):
        button = make_button(title, **options)
        if callback is None:
            button.setEnabled(False)
        else:
            button.clicked.connect(callback)
        if row is not None:
            row.addWidget(button)
        return button

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "source_layout"):
            direction = QBoxLayout.Direction.LeftToRight if self.width() >= 950 else QBoxLayout.Direction.TopToBottom
            if self.source_layout.direction() != direction:
                self.source_layout.setDirection(direction)

    def _theme(self, _resolved: str) -> None:
        sync_button_icon(self.source_button, "folder-open")

    def hideEvent(self, event) -> None:
        self.preview.deactivate()
        super().hideEvent(event)

    @property
    def busy(self) -> bool:
        return (
            self.probe_task.busy or self.preview.load_task.busy or self.preview.frame_task.busy or self.timeline_media.busy
            or (hasattr(self, "subtitle_review") and self.subtitle_review.busy)
            or (hasattr(self, "editing_review") and self.editing_review.busy)
        )

    def release_media(self) -> None:
        self.probe_task.cancel()
        self.timeline_media.set_source(None)
        if hasattr(self, "subtitle_review"):
            self.subtitle_review.cancel_all()
        if hasattr(self, "editing_review"):
            self.editing_review.cancel_all()
        self._loading = False
        self._replacement_error = ""
        self.preview.release()

    def _browse(self) -> None:
        source = self.state.project.source
        formats = " ".join(f"*{extension}" for extension in sorted(VIDEO_EXTENSIONS))
        path, _ = QFileDialog.getOpenFileName(self, "Open local video", str(source.path.parent) if source else "",
                                               f"Video files ({formats});;All files (*)")
        if path:
            self.open_video(path)

    def open_video(self, filename: str) -> None:
        if self._loading or self.probe_task.busy:
            return
        path = Path(filename)
        source = self.state.project.source
        if source and source.path == path:
            return
        if not self.confirm_discard():
            return
        self._begin_import(path)

    def _begin_import(self, path: Path) -> None:
        self._loading = True
        self._source_position = self.preview.position
        self.source_info.setText(f"Opening {path.name}…")
        self.source_metadata.setText("")
        self.refresh()
        self.probe_task.start("Manual source inspection", lambda manager: inspect_source(path, manager),
                              self._inspect_loaded_project, self._probe_failed)

    def _probe_failed(self, message: str) -> None:
        self._pending_project = None
        self._loading = False
        self.source_info.setText(f"Could not open video. {message}")
        self.refresh()

    def _set_source(self, source: MediaSource | None) -> None:
        self.state.reset_source(source)
        self.timeline.set_duration(source.duration_ms if source else 0)
        self.timeline_media.set_source(source)
        self.refresh()

    def _loaded(self, source: MediaSource) -> None:
        self._loading = False
        width, height = (source.height, source.width) if source.rotation % 180 else (source.width, source.height)
        resolution = f"{width} × {height}" if source.width and source.height else "Unknown resolution"
        fps = f"{source.nominal_fps:.3g} fps" if source.nominal_fps else "Unknown FPS"
        size = f"{source.size_bytes / 1024 ** 2:,.1f}\u00a0MB" if source.size_bytes else "Unknown file size"
        details = f"{timestamp(source.duration_ms)}  ·  {resolution}  ·  {fps}  ·  {size}"
        self.source_info.setText(source.path.name)
        self.source_metadata.setText(details)
        self.source_metadata.setToolTip(
            f"{source.path}\n{source.container} · {source.codec} · SAR {source.sample_aspect or 'unknown'}"
            f" · {len(source.audio)} audio track(s)\n"
            f"Frame rates {source.nominal_rate or '?'} nominal / {source.average_rate or '?'} average"
        )
        if self._replacement_error:
            message, self._replacement_error = self._replacement_error, ""
            self.source_info.setText(f"Could not open video. {message}")
            self.source_info.setToolTip(f"{source.path}\n{message}")
            self.preview.seek(self._source_position)
            self.refresh()
        else:
            pending, self._pending_project = self._pending_project, None
            if pending:
                self.project_path, project = pending
                self._saved_record = project_record(project)
                clips = project.clips
                subtitles = project.subtitles
                editing_plan = project.editing_plan
                director_state = project.director_state
                self.state.project = project
                self._create_editing_setup()
                self._set_source(source)
                project.clips = clips
                project.subtitles = subtitles
                project.editing_plan = editing_plan
                project.director_state = director_state
                self.refresh()
            else:
                self.project_path = self._saved_record = None
                if self.state.project.source is not None:
                    old_editing = self.state.project.editing
                    self.state.project = ManualProject(editing=old_editing)
                    self._create_editing_setup()
                self._set_source(source)

    def _failed(self, message: str) -> None:
        self._pending_project = None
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
        self.refresh()
        self.setCurrentWidget(self.selection)

    def _restore_source(self) -> None:
        source = self.state.project.source
        if self._loading and self._replacement_error and source:
            self.preview.load(source)

    def _playhead_changed(self, position_ms: int) -> None:
        self.timeline.canvas.inspected_frame_ms = position_ms if self.preview.frame else None
        self.timeline.set_position(position_ms)

    def _activate_clip(self, clip_id: str) -> None:
        self.state.active_id = clip_id or None
        self.refresh()

    def _preview_clip(self) -> None:
        clip = self.state.clip(self.state.active_id)
        if clip:
            self.preview.preview_range(clip.start_ms, clip.end_ms)

    def _edit_clip(self) -> None:
        clip = self.state.clip(self.state.active_id)
        if not clip:
            return
        self.preview.pause()
        values = []
        for label, current in (("Start", clip.start_ms), ("End (exclusive)", clip.end_ms)):
            value, accepted = QInputDialog.getText(self, "Edit clip range", label, text=timestamp(current))
            if not accepted:
                return
            try:
                values.append(parse_timestamp(value))
            except ValueError as error:
                QMessageBox.warning(self, "Invalid time", str(error))
                return
        start, end = values
        if not 0 <= start < end <= self.state.project.source.duration_ms:
            QMessageBox.warning(self, "Invalid range", "Set Start before End and keep both within the source duration.")
            return
        self.state.edit_range(clip)
        self.state.start_ms, self.state.end_ms = start, end
        self._commit()

    def _remove_clip(self) -> None:
        if self.state.active_id:
            self.state.remove(self.state.active_id)
            self.preview.pause()
            self.refresh()

    def _clear_clips(self) -> None:
        if (self.state.project.clips
                and QMessageBox.question(self, "Clear selections?", "Remove all committed clips?")
                != QMessageBox.StandardButton.Yes):
            return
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
        self.timeline.canvas.selection_anchor_ms = None
        self.refresh()

    def _commit(self) -> None:
        if self.state.commit():
            self.timeline.canvas.selection_anchor_ms = None
            self.refresh()

    def _history(self, action) -> None:
        action()
        self.timeline.canvas.selection_anchor_ms = None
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
        self.new_button.setEnabled(not self._loading)
        self.open_button.setEnabled(not self._loading)
        self.save_button.setEnabled(state.project.source is not None and not self._loading)
        self.save_as_button.setEnabled(self.save_button.isEnabled())
        self.timeline.canvas.seekable = seekable
        self.timeline.canvas.update()
        self.clips.setEnabled(not self._loading)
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
        elif state.project.source and not seekable and not self._loading:
            range_status = "This source does not support seeking"
        else:
            range_status = ""
        ordered = sorted(clips, key=lambda clip: clip.start_ms)
        latest_end = 0
        for clip in ordered:
            if clip.start_ms < latest_end:
                range_status = " · ".join(filter(None, (range_status, "Overlapping ranges repeat footage")))
                break
            latest_end = max(latest_end, clip.end_ms)
        self.add_clip.setToolTip(range_status or "Set a valid start and end (Enter)")
        self.timeline.canvas.setToolTip("  ".join(filter(None, (self.timeline.canvas.SELECTION_GUIDANCE, range_status))))

    def eventFilter(self, watched, event) -> bool:
        if event.type() != QEvent.Type.KeyPress or not self.isVisible():
            return False
        page = self.currentWidget()
        focus = QApplication.focusWidget()
        if focus is None or not page.isAncestorOf(focus) or QApplication.activeModalWidget():
            return False
        editor = focus
        while editor is not page:
            if isinstance(editor, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox, QComboBox)):
                return False
            editor = editor.parentWidget()
        if (isinstance(focus, QAbstractButton)
                and event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter)):
            return False
        if event.matches(QKeySequence.StandardKey.Save):
            action = self.save_button
        elif page is not self.selection:
            return False
        elif event.key() == Qt.Key.Key_E and event.modifiers() == Qt.KeyboardModifier.ControlModifier:
            action = self.proceed
        elif event.matches(QKeySequence.StandardKey.Undo):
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
                Qt.Key.Key_Left: self.preview.frame_back,
                Qt.Key.Key_Right: self.preview.frame_next,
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
