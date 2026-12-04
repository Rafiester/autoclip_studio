from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QBoxLayout, QPushButton

from autoclip_studio.config import SettingsStore
from autoclip_studio.database import Database
from autoclip_studio.gui import MainWindow
from autoclip_studio.manual_project import EditingSettings, MediaSource, SelectionState
from autoclip_studio.ui.local_preview import LocalVideoPreview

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
        workspace._loaded(source)
        workspace.timeline.canvas.seekable = True
        canvas = workspace.timeline.canvas
        app.processEvents()
        left = QPoint(round(canvas._x(15_000)), canvas.RULER + 12)
        right = QPoint(round(canvas._x(37_000)), canvas.RULER + 12)
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=left)
        QTest.mouseMove(canvas, right)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=right)
        assert workspace.state.valid
        clip_id = add_range(workspace.state, workspace.state.start_ms, workspace.state.end_ms)
        workspace.refresh()
        assert workspace.proceed.isEnabled()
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
            for width, direction in ((760, QBoxLayout.Direction.TopToBottom),
                                     (1400, QBoxLayout.Direction.LeftToRight)):
                window.resize(width, 730)
                app.processEvents()
                assert workspace.board.direction() == direction
                assert workspace.scroll.horizontalScrollBar().maximum() == 0
                assert workspace.proceed.isVisible()
        assert not window.database.projects()
    finally:
        window.close()
        app.processEvents()
