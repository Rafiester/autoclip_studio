from __future__ import annotations

import json
from threading import Event
from time import monotonic

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QBoxLayout, QPushButton

from autoclip_studio.config import SettingsStore
from autoclip_studio.database import Database
from autoclip_studio.gui import MainWindow
from autoclip_studio.ui.heatmap_view import AudienceHeatmapWidget
from autoclip_studio.ui.local_preview import LocalVideoMetadata, LocalVideoPreview
from autoclip_studio.ui.youtube_preview import YouTubePreview
from autoclip_studio.youtube_metadata import YouTubeMetadata, YouTubeMetadataError


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def wait_for(predicate):
    deadline = monotonic() + 4
    while not predicate() and monotonic() < deadline:
        QTest.qWait(20)
    assert predicate()


def test_layout_choices_and_submission_snapshot(app, monkeypatch, tmp_path):
    database = Database(tmp_path / "queue.db")
    settings = SettingsStore(tmp_path / "settings.json")
    monkeypatch.setattr(settings, "api_key", lambda *_: "")
    monkeypatch.setattr("autoclip_studio.gui.SettingsStore", lambda: settings)
    monkeypatch.setattr("autoclip_studio.gui.Database", lambda: database)
    monkeypatch.setattr(LocalVideoPreview, "set_file", lambda *_: None)
    window = MainWindow()
    window.queue_paused = True
    window.show()
    window.show_page(window.PAGE_PROJECT)
    try:
        for width, direction in ((760, QBoxLayout.Direction.TopToBottom), (1300, QBoxLayout.Direction.LeftToRight)):
            window.resize(width, 700)
            wait_for(lambda: window.project_settings_pair.columns.direction() == direction)
            assert window.project_scroll.horizontalScrollBar().maximum() == 0
            QTest.qWait(45)
            footer_position = window.project_footer.pos()
            window.project_scroll.verticalScrollBar().setValue(window.project_scroll.verticalScrollBar().maximum())
            app.processEvents()
            assert window.project_footer.pos() == footer_position and window.generate_button.isVisible()
            assert window.project_footer.y() - window.project_scroll.geometry().bottom() >= 20
            settings = window.project_settings_pair.columns.itemAt(0).widget()
            assert window.clip_count.mapTo(settings, QPoint()).y() < 88
            chips = [button for button in settings.findChildren(QPushButton)
                     if button.accessibleName() in {"3 clips", "4 clips", "6 clips", "10 clips"}]
            assert len(chips) == 4 and {button.width() for button in chips} == {40}
            assert window.project_config_shortcut.parentWidget() is window.project_footer
            assert window.project_config_shortcut.text() == "Settings"
            cards = [button for button, *_ in window.project_formats.cards.values()]
            assert len({button.height() for button in cards}) == 1
            assert max(button.width() for button in cards) - min(button.width() for button in cards) <= 1

        # Advanced Options must be completely removed from Project; cache preference lives in Storage & Cache
        assert not hasattr(window, "project_advanced_toggle")
        assert window.storage_view.reuse_cache_check.isChecked()
        window.storage_view.reuse_cache_check.setChecked(False)
        assert not window.settings.cache_enabled()

        window.project_modes.cards["hybrid"][0].click()
        assert window.hybrid_weight_spin.isVisible()
        window.hybrid_weight_spin.setValue(73)
        window.project_modes.cards["smart"][0].click()
        assert not window.hybrid_weight_spin.isVisible()
        window.set_source_tab(1)
        source = tmp_path / "source.mp4"
        source.touch()
        dummy_preview = window.project_composition.grab().toImage()
        window.local_source_input.setText(str(source))
        assert window.project_composition.grab().toImage() == dummy_preview
        composition_height = window.project_composition.height()
        for resolution, (button, *_) in window.project_formats.cards.items():
            button.click()
            expected_res = tuple(map(int, resolution.split("x")))
            assert window.project_composition.resolution == expected_res
            assert window.project_composition.height() == composition_height
            frame = window.project_composition.frame_rect_for(window.project_composition.rect().toRectF())
            assert abs((frame.width() / frame.height()) - (expected_res[0] / expected_res[1])) < 0.02
        window.project_formats.cards["1080x1350"][0].click()

        # Framing & Captions controls remain visible in place (disabled when inactive) with stable geometry
        window.reframe_combo.setCurrentIndex(window.reframe_combo.findData("off"))
        assert window.reframe_style_combo.isVisible() and not window.reframe_style_combo.isEnabled()
        window.reframe_combo.setCurrentIndex(window.reframe_combo.findData("auto"))
        assert window.reframe_style_combo.isEnabled()
        window.reframe_style_combo.setCurrentIndex(window.reframe_style_combo.findData("stable"))

        window.template_combo.setCurrentText("Clean")
        checkbox_y_before = window.captions.mapTo(window.project_creative_pair, QPoint()).y()
        pair_h_before = window.project_creative_pair.height()
        window.captions.setChecked(False)
        app.processEvents()
        assert window.template_combo.isVisible() and not window.template_combo.isEnabled()
        assert window.template_combo.currentText() == "Clean"
        assert not window.project_composition.captions_enabled
        assert window.captions.mapTo(window.project_creative_pair, QPoint()).y() == checkbox_y_before
        assert window.project_creative_pair.height() == pair_h_before
        window.captions.setChecked(True)
        app.processEvents()
        assert window.template_combo.isEnabled() and window.template_combo.currentText() == "Clean"
        assert window.project_composition.template == "Clean"
        assert (window.clip_count.minimum(), window.clip_count.maximum()) == (1, 10)
        window.clip_count.setValue(7)
        window.min_duration.setValue(65)
        assert not window.generate_button.isEnabled()
        window.min_duration.setValue(12)
        window.max_duration.setValue(24)
        srt = tmp_path / "source.srt"
        srt.write_text("1\n00:00:00,500 --> 00:00:12,500\nComplete sample sentence.\n", encoding="utf-8")
        window.import_srt_check.setChecked(True)
        assert not window.generate_button.isEnabled()
        window.srt_input.setText(str(srt))
        window.srt_offset.setValue(.25)
        assert window.generate_button.isEnabled()
        window.generate_button.click()
        [row] = database.projects()
        saved = json.loads(row["options"])
        assert (saved["clip_count"], saved["min_duration"], saved["max_duration"]) == (7, 12, 24)
        assert (saved["aspect_ratio"], saved["resolution"]) == ("4:5", "1080x1350")
        assert saved["whisper_model"] == "large-v2" and saved["whisper_device"] == "auto"
        assert (saved["highlight_mode"], saved["ai_weight"]) == ("smart", .73)
        assert (saved["reframe_mode"], saved["reframe_style"], saved["caption_template"]) == ("auto", "stable", "Clean")
        assert saved["srt_path"] == str(srt.resolve()) and saved["srt_offset_seconds"] == .25
        assert saved["captions"] and saved["face_tracking"] and not saved["cache_enabled"]
        window.generate()
        assert len(database.projects()) == 1
        window.clip_count.setValue(8)
        window.generate()
        assert len(database.projects()) == 2
    finally:
        window.close()
        app.processEvents()


def test_latest_local_preview_owns_the_worker_and_thumbnail(app, monkeypatch, tmp_path):
    files = [tmp_path / f"{name}.mp4" for name in ("first", "middle", "last")]
    for path in files:
        path.touch()
    release = Event()
    calls = []

    def read(path, manager):
        calls.append((path, manager))
        if path == files[0]:
            release.wait(4)
        return LocalVideoMetadata(path, path.name, 20, 640, 360, 30, 1), QImage()

    monkeypatch.setattr("autoclip_studio.ui.local_preview._load_local_preview", read)
    preview = LocalVideoPreview()
    preview.show()
    try:
        preview.set_file(str(files[0]))
        wait_for(lambda: bool(calls))
        original = preview.thread
        preview.set_file(str(files[1]))
        preview.set_file(str(files[2]))
        assert preview.thread is original and calls[0][1].is_cancelled()
        assert preview.state == "fetching" and preview.result is None
        release.set()
        wait_for(lambda: not preview.busy)
        assert [path for path, _ in calls] == [files[0], files[2]]
        assert preview.result.path == files[2] and preview.state == "ready"
        assert preview.thumbnail.image.isNull()
        assert "16:9" in preview.stats.text()
        preview.clear()
        assert preview.result is None and preview.state == "empty"
    finally:
        release.set()
        preview.cancel()
        wait_for(lambda: not preview.busy)
        preview.close()


def test_replay_hover_uses_real_intervals_and_peak_selection(app):
    view = AudienceHeatmapWidget()
    view.resize(600, 220)
    points = [
        {"start_time": 0, "end_time": 10, "value": .1},
        {"start_time": 35, "end_time": 60, "value": 1.0},
        {"start_time": 80, "end_time": 100, "value": .25},
    ]
    assert view.set_heatmap(points, duration=100, min_duration=10, max_duration=35)
    view.show()
    app.processEvents()
    graph = view.graph

    def hover_at(seconds):
        point = graph._position(seconds, .5).toPoint()
        event = QMouseEvent(
            QEvent.Type.MouseMove, QPointF(point), QPointF(graph.mapToGlobal(point)),
            Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(graph, event)

    hover_at(47)
    assert "00:35–01:00" in graph.toolTip() and "100%" in graph.toolTip()
    hover_at(20)
    assert not graph.toolTip()
    QTest.keyClick(graph, Qt.Key.Key_Right)
    assert "Selected peak" in view.selection_label.text()
    assert "100%" in view.selection_label.text()
    peak = graph._regions[0]
    QTest.keyClick(graph, Qt.Key.Key_Escape)
    QTest.mouseClick(graph, Qt.MouseButton.LeftButton, pos=graph._position(peak.peak_time, peak.peak_intensity).toPoint())
    assert "Selected peak" in view.selection_label.text()
    view.show_state("Replay data unavailable.")
    assert graph.isHidden() and not graph.has_data
    view.close()


def test_retry_can_be_requested_before_the_failed_preview_worker_finishes(app, monkeypatch):
    key = "jNQXAC9IVRw"
    attempts = []

    def fetch(video_id, _manager):
        attempts.append(video_id)
        if len(attempts) == 1:
            raise YouTubeMetadataError("Temporary preview failure")
        return YouTubeMetadata(key, "Recovered preview", "", None, "", None, None), b""

    monkeypatch.setattr("autoclip_studio.ui.youtube_preview.fetch_youtube_metadata", fetch)
    preview = YouTubePreview()
    preview.state_changed.connect(lambda state: preview._fetch() if state == "failed" else None)
    preview.set_source(f"https://youtu.be/{key}")
    preview._fetch()
    try:
        wait_for(lambda: preview.state == "ready" and not preview.busy)
        assert attempts == [key, key]
        assert preview.result.title == "Recovered preview"
    finally:
        preview.cancel()
        wait_for(lambda: not preview.busy)
        preview.close()


def test_async_replay_preserves_the_visible_clip_settings_offset(app, monkeypatch, tmp_path):
    monkeypatch.setattr("autoclip_studio.gui.SettingsStore", lambda: SettingsStore(tmp_path / "settings.json"))
    monkeypatch.setattr("autoclip_studio.gui.Database", lambda: Database(tmp_path / "queue.db"))
    window = MainWindow()
    window.resize(760, 680)
    window.show()
    window.show_page(window.PAGE_PROJECT)
    try:
        key = "jNQXAC9IVRw"
        window.source_input.setText(f"https://youtu.be/{key}")
        window.youtube_preview.debounce.stop()
        QTest.qWait(30)
        scroll, anchor = window.project_scroll, window.project_settings_pair
        scroll.verticalScrollBar().setValue(anchor.mapTo(scroll.widget(), QPoint()).y() + 50)
        QTest.qWait(20)
        before = anchor.mapTo(scroll.viewport(), QPoint()).y()
        metadata = YouTubeMetadata(
            key, "Title", "Creator", 90, "1920 × 1080", None, None,
            heatmap=({"start_time": 0, "end_time": 85, "value": 1},),
        )
        image = QImage(96, 54, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.black)
        monkeypatch.setattr("autoclip_studio.ui.youtube_preview._load_preview",
                            lambda *_: (metadata, image, ""))
        window.youtube_load.click()
        wait_for(lambda: window.heatmap_widget.graph.isVisible())
        QTest.qWait(130)
        assert abs(anchor.mapTo(scroll.viewport(), QPoint()).y() - before) <= 2
        window.set_source_tab(1)
        window.min_duration.setValue(15)
        assert window.heatmap_widget.isHidden()
    finally:
        window.close()
        app.processEvents()


def test_narrow_clips_and_templates_offer_both_native_panes(app, monkeypatch, tmp_path):
    monkeypatch.setattr("autoclip_studio.gui.SettingsStore", lambda: SettingsStore(tmp_path / "settings.json"))
    monkeypatch.setattr("autoclip_studio.gui.Database", lambda: Database(tmp_path / "queue.db"))
    window = MainWindow()
    window.resize(760, 680)
    window.show()
    try:
        for page, panes in ((window.PAGE_CLIPS, window.clip_panes),
                            (window.PAGE_TEMPLATES, window.caption_library.panes)):
            window.show_page(page)
            app.processEvents()
            left, right = panes.panes
            assert panes.selector.isVisible()
            assert left.isVisible() and not right.isVisible()
            panes.group.button(1).click()
            app.processEvents()
            assert right.isVisible() and not left.isVisible()
            assert right.width() <= panes.width()
            window.resize(1340, 820)
            app.processEvents()
            assert not panes.selector.isVisible()
            assert left.isVisible() and right.isVisible()
            window.resize(760, 680)
    finally:
        window.close()
        app.processEvents()
