from pathlib import Path

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QStyle, QStyleOptionSlider

from autoclip_studio.config import SettingsStore
from autoclip_studio.database import Database
from autoclip_studio.gui import MainWindow
from autoclip_studio.manual_project import EditingSettings, MediaSource, SelectionState
from autoclip_studio.ui.local_preview import LocalVideoPreview
from autoclip_studio.ui.manual_clipping.timeline import ManualTimeline

from tests.test_project_workspace import app


def add_range(state: SelectionState, start: int, end: int) -> str:
    state.start_ms, state.end_ms = start, end
    assert state.commit()
    return state.active_id


def test_range_validation_order_history_and_edited_id() -> None:
    state = SelectionState()
    state.reset_source(MediaSource(Path("game.mp4"), 3_800_000))
    for start, end in ((-1, 5), (7, 5), (5, 5), (0, 3_800_001)):
        state.start_ms, state.end_ms = start, end
        assert not state.commit()
    first = add_range(state, 120_000, 140_000)
    second = add_range(state, 5000, 8000)
    assert (first, second) == tuple(item.id for item in state.project.clips)
    assert state.project.total_ms == 23_000
    state.rename(second, "  Intro  ")
    state.edit_range(state.clip(second))
    state.end_ms = 9000
    assert state.commit()
    assert state.clip(second).name == "Intro"
    assert state.clip(second).duration_ms == 4000
    state.move(second, -1)
    assert state.project.clips[0].id == second
    state.remove(second)
    assert state.active_id is None
    state.undo()
    assert state.project.clips[0].id == second
    state.redo()
    assert state.clip(second) is None
    state.clear_clips()
    assert state.project.total_ms == 0
    state.undo()
    assert state.project.clips[0].id == first
    state.reset_source(None)
    assert not state.undo_stack and not state.project.clips


def test_presets_and_combined_overlap_estimate() -> None:
    state = SelectionState()
    state.reset_source(MediaSource(Path("game.mp4"), 30_000))
    add_range(state, 0, 3000)
    add_range(state, 5000, 6000)
    add_range(state, 8000, 11_000)
    project = state.project
    assert project.estimated_combined_ms() == 7000
    settings = project.editing
    settings.transitions.kind = "Crossfade"
    settings.transitions.duration_ms = 2000
    assert project.estimated_combined_ms() == 6000
    settings.transitions.apply_to_all = False
    assert project.estimated_combined_ms() is None
    settings.export.mode = "individual"
    assert project.estimated_combined_ms() is None
    settings.select_preset("Gaming Comedy")
    assert settings.subtitles.enabled and settings.subtitles.style == "Gaming Comedy"
    settings.select_preset("Custom")
    assert settings.subtitles.enabled
    assert EditingSettings().export.aspect_ratio == "Original"
    assert EditingSettings().audio.preserve_original


def test_timeline_shift_click_anchor_and_scrolled_mapping(app, tmp_path) -> None:
    state = SelectionState()
    duration = 3 * 60 * 60 * 1000
    state.reset_source(MediaSource(tmp_path / "long.ts", duration, container="mpegts"))
    timeline = ManualTimeline(state)
    timeline.set_duration(duration)
    timeline.resize(840, 260)
    timeline.show()
    canvas = timeline.canvas
    canvas.seekable = True
    canvas.seek_requested.connect(timeline.set_position)

    def marks(start, end):
        state.start_ms, state.end_ms = start, end

    canvas.marks_changed.connect(marks)

    def click(x, *, shift=False, y=None):
        point = QPoint(x, canvas.RULER + 12 if y is None else y)
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.ShiftModifier if shift else Qt.KeyboardModifier.NoModifier, point)

    try:
        app.processEvents()
        timeline.set_position(270_000)
        click(420, shift=True)
        assert (state.start_ms, state.end_ms) == (270_000, canvas._ms(420))
        click(300, y=10)
        anchor = canvas._ms(300)
        assert canvas.playhead_ms == canvas.selection_anchor_ms == anchor
        click(480, shift=True)
        assert (state.start_ms, state.end_ms) == (anchor, canvas._ms(480))
        click(220, shift=True)
        assert (state.start_ms, state.end_ms) == (canvas._ms(220), anchor)
        click(300, shift=True)
        assert (state.start_ms, state.end_ms) == (canvas._ms(220), anchor)

        for y in (10, canvas.RULER + 12):
            QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=QPoint(250, y))
            QTest.mouseMove(canvas, QPoint(410, y))
            QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=QPoint(410, y))
            assert (state.start_ms, state.end_ms) == (canvas._ms(220), anchor)
        assert canvas.playhead_ms == canvas._ms(410)  # Ruler drag still scrubs.

        for _ in range(10):
            timeline.zoom_in.click()
        timeline.scroll.setValue(timeline.scroll.maximum())
        assert canvas.origin_ms + canvas.span_ms == duration
        step_ms = duration - 5600
        canvas.inspected_frame_ms = step_ms
        click(round(canvas._x(step_ms)))
        assert canvas.selection_anchor_ms == step_ms
        timeline.resize(620, 300)
        canvas.set_track_visibility(True, True)
        app.processEvents()
        click(canvas.width() - 1, shift=True)
        assert (state.start_ms, state.end_ms) == (step_ms, duration)
        assert canvas.playhead_ms == duration
        click(canvas.GUTTER, shift=True)
        assert (state.start_ms, state.end_ms) == (canvas.origin_ms, step_ms)
        timeline.set_duration(duration)
        assert canvas.selection_anchor_ms is None
    finally:
        timeline.close()


def test_scrollbar_tracks_zoom_and_preserves_selection(app, tmp_path):
    state = SelectionState()
    duration = 3 * 60 * 60 * 1000
    state.reset_source(MediaSource(tmp_path / "recording.mp4", duration))
    timeline = ManualTimeline(state)
    timeline.set_duration(duration)
    timeline.resize(1000, 240)
    timeline.show()
    try:
        canvas, scroll = timeline.canvas, timeline.scroll
        assert scroll.isHidden()
        timeline.set_position(1000)
        state.start_ms, state.end_ms = 500, 2500
        canvas.selection_anchor_ms = 500
        timeline.zoom_in.click()
        assert not scroll.isHidden()
        assert scroll.maximum() == scroll.pageStep() == duration // 2
        app.processEvents()
        option = QStyleOptionSlider()
        scroll.initStyleOption(option)
        thumb = scroll.style().subControlRect(QStyle.ComplexControl.CC_ScrollBar, option,
                                              QStyle.SubControl.SC_ScrollBarSlider, scroll)
        assert not thumb.isEmpty()
        right = QPoint(scroll.width() - 2, thumb.center().y())
        QTest.mousePress(scroll, Qt.MouseButton.LeftButton, pos=thumb.center())
        QTest.mouseMove(scroll, right)
        QTest.mouseRelease(scroll, Qt.MouseButton.LeftButton, pos=right)
        assert canvas.origin_ms == duration // 2
        assert canvas._ms(canvas.width() - 1) == duration
        timeline.zoom_in.click()
        assert scroll.maximum() == 3 * duration // 4
        assert scroll.pageStep() == duration // 4
        assert canvas.origin_ms == 5 * duration // 8
        timeline.resize(640, 210)
        app.processEvents()
        assert canvas.origin_ms == 5 * duration // 8
        event = QWheelEvent(QPointF(200, 70), QPointF(200, 70), QPoint(), QPoint(0, -120),
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.ShiftModifier,
                            Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(canvas, event)
        assert event.isAccepted() and canvas.origin_ms > 5 * duration // 8
        scroll.setValue(0)
        assert canvas.origin_ms == 0
        assert (canvas.playhead_ms, canvas.selection_anchor_ms, state.start_ms, state.end_ms) == (1000, 500, 500, 2500)
        assert not state.undo_stack
        timeline.fit.click()
        assert scroll.isHidden() and canvas.origin_ms == 0 and canvas.span_ms == duration

        duration *= 1000
        state.reset_source(MediaSource(tmp_path / "long-clock.mp4", duration))
        timeline.set_duration(duration)
        timeline.zoom_in.click()
        assert scroll.maximum() == scroll.pageStep() == 1_000_000_000
        scroll.setValue(scroll.maximum())
        assert canvas._ms(canvas.width() - 1) == duration
    finally:
        timeline.close()


def test_project_switching_preserves_both_workflows(app, monkeypatch, tmp_path) -> None:
    settings = SettingsStore(tmp_path / "settings.json")
    monkeypatch.setattr(settings, "api_key", lambda *_: "")
    monkeypatch.setattr("autoclip_studio.gui.SettingsStore", lambda: settings)
    monkeypatch.setattr("autoclip_studio.gui.Database", lambda: Database(tmp_path / "queue.db"))
    monkeypatch.setattr(LocalVideoPreview, "set_file", lambda *_: None)
    window = MainWindow()
    window.show()
    try:
        tabs = window.project_tabs
        assert [tabs.tabText(index) for index in range(tabs.count())] == ["AI Auto Clipping", "Manual Clipping"]
        assert tabs.currentIndex() == 0 and window.manual_clipping is None
        window.set_source_tab(1)
        window.local_source_input.setText("local source")
        window.srt_input.setText("local captions")
        window.clip_count.setValue(7)
        tabs.setCurrentIndex(1)
        workspace = window.manual_clipping
        monkeypatch.setattr(workspace, "confirm_discard", lambda: True)
        assert workspace.preview.player is None
        assert not workspace.proceed.isEnabled()
        assert not workspace.mark_in.isEnabled()

        # A fixture supplies source timing without loading media or running the AI pipeline.
        source = MediaSource(tmp_path / "fixture.mp4", 120_000, 1280, 720, 25)
        monkeypatch.setattr(workspace.timeline_media, "set_source", lambda _source: None)
        monkeypatch.setattr(workspace.preview, "seek", lambda _position: None)
        workspace._loaded(source)
        monkeypatch.setattr(type(workspace.preview), "seekable", property(lambda _preview: True))
        workspace.refresh()
        canvas = workspace.timeline.canvas
        app.processEvents()
        left = QPoint(round(canvas._x(15_000)), canvas.RULER + 12)
        right = QPoint(round(canvas._x(37_000)), canvas.RULER + 12)
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=left)
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, right)
        assert workspace.state.valid and workspace.add_clip.isEnabled()
        workspace.add_clip.click()
        clip_id = workspace.state.active_id
        assert workspace.proceed.isEnabled()
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=QPoint(round(canvas._x(47_000)), left.y()))
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier,
                         QPoint(round(canvas._x(63_000)), left.y()))
        workspace.add_clip.click()
        assert len(workspace.state.project.clips) == 2
        workspace.undo.click()
        assert len(workspace.state.project.clips) == 1
        workspace.redo.click()
        assert len(workspace.state.project.clips) == 2
        workspace.undo.click()
        workspace._activate_clip(clip_id)
        workspace.timeline.zoom_in.click()
        assert canvas.span_ms == 60_000 and workspace.timeline.scroll.maximum() > 0
        workspace.timeline.scroll.setValue(workspace.timeline.scroll.maximum())
        assert canvas.origin_ms == 60_000
        workspace.timeline.fit.click()
        assert canvas.origin_ms == 0 and canvas.span_ms == source.duration_ms
        workspace.clips.name.setFocus()
        workspace.clips.name.selectAll()
        QTest.keyClicks(workspace.clips.name, "Intro")
        QTest.keyClick(workspace.clips.name, Qt.Key.Key_Return)
        assert workspace.state.project.clips[0].name == "Intro"
        assert workspace.state.start_ms is None and workspace.state.end_ms is None
        workspace.clips.list.setFocus()
        QTest.keyClick(workspace.clips.list, Qt.Key.Key_Delete)
        assert not workspace.proceed.isEnabled()
        workspace.undo.click()
        assert workspace.state.project.clips[0].id == clip_id
        workspace.proceed.click()
        assert workspace.currentWidget() is workspace.editing
        assert "fixture.mp4" in workspace.editing.summary.text()
        generate = next(button for button in workspace.editing.findChildren(QPushButton)
                        if button.text() == "Generate Edited Video")
        assert not generate.isEnabled()
        workspace.editing.folder.setText(str(tmp_path))
        assert generate.isEnabled()
        workspace.editing.back_requested.emit()
        assert workspace.currentWidget() is workspace.selection

        for _ in range(12):
            tabs.setCurrentIndex(0)
            assert window.source_stack.currentIndex() == 1
            assert window.local_source_input.text() == "local source"
            assert window.srt_input.text() == "local captions"
            assert window.clip_count.value() == 7
            tabs.setCurrentIndex(1)
            assert window.manual_clipping is workspace and workspace.preview.player is None
            assert workspace.state.project.clips[0].id == clip_id
        workspace.proceed.click()
        assert workspace.editing.folder.text() == str(tmp_path)
        workspace.editing.back_requested.emit()
        for theme in ("light", "dark"):
            window.set_appearance(theme)
            for width, height in ((760, 560), (1400, 850)):
                window.resize(width, height)
                app.processEvents()
                assert workspace.clips.x() < workspace.preview.x()
                assert workspace.upper_splitter.width() == workspace.timeline.width()
                assert workspace.timeline.canvas.width() == workspace.timeline.width()
                assert workspace.timeline.canvas.height() >= workspace.timeline.canvas.minimumHeight()
                assert workspace.scroll.widget().width() == workspace.scroll.viewport().width()
                assert workspace.proceed.isVisible()
        top, bottom = workspace.workspace_splitter.sizes()
        workspace.workspace_splitter.setSizes([top - 40, bottom + 40])
        app.processEvents()
        assert workspace.workspace_splitter.sizes()[1] > bottom
        left_width, right_width = workspace.upper_splitter.sizes()
        workspace.upper_splitter.setSizes([left_width + 60, right_width - 60])
        app.processEvents()
        assert workspace.upper_splitter.sizes()[0] > left_width
        assert not window.database.projects()
        filename = "A very long recording " * 12 + ".mp4"
        toolbar = workspace.source_info.parentWidget().parentWidget()
        workspace.source_info.setText("Short.mp4")
        app.processEvents()
        original_height = toolbar.height()
        workspace.source_info.setText(filename)
        app.processEvents()
        assert toolbar.height() == original_height
        assert workspace.source_info.text().endswith("…")
        assert workspace.source_info.toolTip() == filename
        window.resize(760, 560)
        app.processEvents()
        compact_text = workspace.source_info.text()
        window.resize(1100, 750)
        app.processEvents()
        assert workspace.source_info.text() != compact_text
        assert workspace.source_info.toolTip() == filename
    finally:
        window.close()
        app.processEvents()
