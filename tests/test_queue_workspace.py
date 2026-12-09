import json
import os
import time
from dataclasses import asdict
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from autoclip_studio.config import SettingsStore
from autoclip_studio.database import Database
from autoclip_studio.gui import MainWindow
from autoclip_studio.models import ProjectOptions
from autoclip_studio.ui.log_view import LogView
from autoclip_studio.ui.queue_workspace import (
    compute_pipeline_stages,
    estimate_eta_text,
    format_elapsed,
    project_display_name,
    project_source_info,
)


@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def test_pipeline_stepper_adapts_to_local_srt_disabled_steps_and_waiting():
    local_opts = {
        "source": r"C:\videos\demo.mp4",
        "srt_path": r"C:\videos\demo.srt",
        "face_tracking": False,
        "captions": False,
    }
    stages = compute_pipeline_stages(local_opts, "processing", 42, "Selecting highlights")
    by_key = {s["key"]: s for s in stages}
    assert "download" not in by_key and "transcription" not in by_key
    assert by_key["analysis"]["state"] == "running"
    assert by_key["rendering"]["state"] == "pending"
    assert by_key["complete"]["state"] == "pending"

    yt_opts = {
        "source": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "face_tracking": True,
        "captions": True,
    }
    waiting = compute_pipeline_stages(yt_opts, "processing", 25, "Waiting: gaming mode active")
    assert {s["key"]: s for s in waiting}["transcription"]["state"] == "waiting"

    failed = compute_pipeline_stages(yt_opts, "analysis_failed", 40, "Quota exceeded")
    assert {s["key"]: s for s in failed}["analysis"]["state"] == "failed"

    done = compute_pipeline_stages(yt_opts, "completed", 100, "Done")
    assert all(s["state"] == "completed" for s in done)


def test_eta_only_estimates_when_measurable_progress_exists():
    now = time.monotonic()
    assert estimate_eta_text(now, 0) == "—"
    assert estimate_eta_text(now - 10.0, 2) == "—"
    assert estimate_eta_text(now - 1.0, 50) == "—"
    assert estimate_eta_text(now - 20.0, 50) == format_elapsed(20)


def test_database_queue_ordering_and_history_removal_preserves_media(tmp_path):
    db = Database(tmp_path / "queue.db")
    media_file = tmp_path / "source.mp4"
    clip_file = tmp_path / "clip.mp4"
    media_file.write_bytes(b"video")
    clip_file.write_bytes(b"clip")

    opts1 = asdict(ProjectOptions(str(media_file), project_name="First Job"))
    opts2 = asdict(ProjectOptions(str(media_file), project_name="Second Job"))
    opts3 = asdict(ProjectOptions(str(media_file), project_name="Third Job"))
    p1 = db.create_project(str(media_file), opts1)
    p2 = db.create_project(str(media_file), opts2)
    p3 = db.create_project(str(media_file), opts3)

    assert db.next_queued_project()["id"] == p1
    assert db.reorder_queued_project(p2, -1)
    assert db.next_queued_project()["id"] == p2
    assert db.reorder_queued_project(p3, -1)

    reloaded = Database(tmp_path / "queue.db")
    queued_ids = [
        r["id"]
        for r in sorted((r for r in reloaded.projects() if r["status"] == "queued"), key=lambda r: r["queue_order"])
    ]
    assert queued_ids == [p2, p3, p1]

    reloaded.add_clip(p1, str(clip_file), "Highlight 1", "Hook", "Desc", 9.0, 25.0)
    assert reloaded.delete_project_history(p1)
    assert all(r["id"] != p1 for r in reloaded.projects())
    assert media_file.exists() and clip_file.exists()


def _setup_window(monkeypatch, tmp_path, *, projects_seed=None):
    db = Database(tmp_path / "test.db")
    settings = SettingsStore(tmp_path / "settings.json")
    monkeypatch.setattr(settings, "api_key", lambda *_args: "")
    monkeypatch.setattr(settings, "set_api_key", lambda *_args: None)
    monkeypatch.setattr("autoclip_studio.gui.Database", lambda: db)
    monkeypatch.setattr("autoclip_studio.gui.LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr("autoclip_studio.gui.SettingsStore", lambda: settings)
    if projects_seed:
        projects_seed(db)
    window = MainWindow()
    window.show()
    window.show_page(window.PAGE_QUEUE)
    return window, db, settings


def test_compact_queue_and_job_activity(app, monkeypatch, tmp_path):
    from types import SimpleNamespace

    from autoclip_studio.download_state import DownloadState
    from autoclip_studio.media import DownloadProgress
    from autoclip_studio.transcription import SpeechProgress
    from autoclip_studio.ui.queue_workspace import CollapsibleLogsPanel

    window, db, _settings = _setup_window(monkeypatch, tmp_path)
    assert window.active_processing.content.isHidden()
    assert window.active_processing.idle_hint.isVisible()
    assert window.queue_panel.scroll.height() < 100
    assert not window.logs_panel.drawer.isVisible()

    options = ProjectOptions("https://www.youtube.com/watch?v=abc123def45", project_name="YouTube Podcast")
    active, done, failed, queued = [db.create_project(options.source, asdict(options)) for _ in range(4)]
    db.update_project(active, status="processing", progress=3, stage="Downloading source")
    db.update_project(done, status="completed", progress=100)
    db.add_clip(done, str(tmp_path / "clip.mp4"), "Generated clip", "", "", 0, 20)
    db.update_project(failed, status="auth_required", progress=5, stage="Authentication Required",
                      error="Sign in required\nComplete browser diagnostics",
                      download_state=DownloadState(auth_instructions="Verify your browser session.").to_dict())
    window.refresh_all()
    assert window.queue_panel._cards[queued]._status_pill.text() == "Queued"
    assert window.queue_panel._cards[done].primary_action_btn.text() == "View Clips"
    assert window.queue_panel._cards[failed].primary_action_btn.text() == "Retry"
    assert not window.queue_panel._cards[failed].findChildren(QLabel, "queueRecoveryBanner")

    window._handle_queue_action("view_activity", failed)
    app.processEvents()
    assert window.logs_panel.drawer.isVisible()
    assert "Complete browser diagnostics" in window.logs_panel.technical.toPlainText()
    assert "Verify your browser session." in window.logs_panel.technical.toPlainText()
    assert window.active_processing.content.isHidden()

    window._active_project_id = active
    window.worker = SimpleNamespace(options=options)
    window.active_processing.begin_job(db.get_project(active))
    window.queue_panel.select_project(active)
    window.show_download(True)
    window.on_download_progress(DownloadProgress(400, 1000, False, 200, 3, "video", False))
    assert window.download_view.snapshot.eta_seconds == 3
    assert window.active_processing.pause_button.isVisible()
    assert window.download_view.isVisible()
    assert not window.active_processing.stage_progress.isVisible()
    window.queue_panel.select_project(failed)
    assert window.download_view.isVisible()
    assert "Complete browser diagnostics" in window.logs_panel.technical.toPlainText()
    window.queue_panel.select_project(active)
    active_row = window.queue_panel._cards[active]
    assert active_row.download_active
    window.on_download_log("Transfer message belonging only to the active job")
    window.on_progress(12, "Transcribing audio")
    assert window.active_processing.stepper._last_stages[1]["state"] == "running"
    window.on_speech_progress(SpeechProgress(
        "Transcribing audio", "Whisper", "small", "cpu", "int8", 8,
        processed=30, duration=60, reliable_percentage=True,
    ))
    assert window.speech_progress.percent.text() == "50.0%"
    assert window.speech_progress.engine.isHidden()
    window.on_progress(40, "Analyzing highlights")
    assert "Transcription diagnostics" in window.live_logs.log_text()
    assert "Whisper" in window.live_logs.log_text()
    assert window.active_processing.stepper._last_stages[2]["state"] == "running"
    assert window.queue_panel._cards[active]._progress_lbl.text() == "40%"
    assert window.active_processing.stage_progress.bar.value() == 400
    window.on_progress(54, "Rendering clip 1/3")
    assert window.active_processing.stepper._last_stages[3]["state"] == "running"
    assert window.active_processing.stage_progress.title_label.text() == "Rendering clip 1/3"
    window.active_processing.update_progress(54, "Rendering failed", status="failed")
    assert window.active_processing.stepper._last_stages[3]["state"] == "failed"
    assert "40.0%" in window.logs_panel.transfer_label.text()
    window.on_completed(active, 0)
    window.worker = None
    window._active_project_id = None
    window.queue_panel.select_project(done)
    assert "belonging only" not in window.live_logs.log_text()
    window.active_processing.finish_job()
    assert window.active_processing.content.isHidden()
    assert window.queue_panel._cards[done]._progress_lbl.text() == "100%"
    stored = CollapsibleLogsPanel(lambda: None, tmp_path / "logs" / "jobs")
    stored.set_project(db.get_project(active))
    assert "belonging only" in stored.live_logs.log_text()
    assert "40.0%" in stored.transfer_label.text()

    window._handle_queue_action("view_clips", done)
    assert window.stack.currentIndex() == window.PAGE_CLIPS
    assert window.clips_library._project_filter_id == done
    window.show_page(window.PAGE_QUEUE)
    started = []
    monkeypatch.setattr(window, "_start_worker", lambda pid, opts, **kw: started.append((pid, kw)))
    window.queue_panel._cards[failed].primary_action_btn.click()
    assert started == [(failed, {"explicit_retry": True})]
    height_before = window.queue_panel._cards[done].height()
    window.queue_panel.select_project(done)
    app.processEvents()
    assert window.queue_panel._cards[done].height() == height_before
    window.resize(760, 560)
    app.processEvents()
    assert window.queue_panel.scroll.horizontalScrollBar().maximum() == 0
    assert window.stack.currentWidget().minimumSizeHint().width() <= window.stack.currentWidget().width()
    window.close()


def test_queuing_pause_resume_and_sequential_dispatch(app, monkeypatch, tmp_path):
    media_file = tmp_path / "video.mp4"
    media_file.write_bytes(b"video")

    window, db, _settings = _setup_window(monkeypatch, tmp_path)
    started = []
    monkeypatch.setattr(window, "_start_worker", lambda pid, opts, **kw: started.append((pid, opts.project_name)))

    # Simulate an active worker while user submits a new project from Project page
    window.worker_thread = object()
    window.show_page(window.PAGE_PROJECT)
    window.source_stack.setCurrentIndex(1)
    window.local_source_input.setText(str(media_file))
    window.generate()

    assert started == []
    queued = db.next_queued_project()
    assert queued is not None
    assert json.loads(queued["options"])["project_name"] == "video"

    # Pause blocks dispatch, Resume triggers next queued project once worker clears
    window.worker_thread = None
    window.toggle_queue_paused(True)
    assert not window.dispatch_next_queued_job()
    assert started == []

    window.toggle_queue_paused(False)
    assert len(started) == 1
    assert started[0] == (queued["id"], "video")

    # Contextual queue actions: cancel queued + remove from history without deleting media
    q2 = db.create_project(str(media_file), asdict(ProjectOptions(str(media_file), project_name="Cancelable Job")))
    window.refresh_all()
    window._handle_queue_action("cancel_queued", q2)
    cancelled_row = next(p for p in db.projects() if p["id"] == q2)
    assert cancelled_row["status"] == "cancelled"

    window._handle_queue_action("remove_history", q2)
    assert all(p["id"] != q2 for p in db.projects())
    assert media_file.exists()
    window.close()
