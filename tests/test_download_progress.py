import os
from pathlib import Path

import pytest
from PySide6.QtGui import QFontDatabase, QFontMetrics
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from autoclip_studio.database import Database
from autoclip_studio.gui import MainWindow
from autoclip_studio.media import DownloadProgress, _log_transfer
from autoclip_studio.ui.download_view import format_bytes, format_time


@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    application = QApplication.instance() or QApplication([])
    # Windows' offscreen QPA does not discover installed system fonts.
    font_id = -1
    if os.name == "nt" and application.platformName() == "offscreen" and "Consolas" not in QFontDatabase.families():
        font_path = Path(os.environ["WINDIR"]) / "Fonts" / "consola.ttf"
        font_id = QFontDatabase.addApplicationFont(str(font_path))
        assert font_id >= 0, f"Could not load the Windows transfer font: {font_path}"
    yield application
    if font_id >= 0:
        QFontDatabase.removeApplicationFont(font_id)


def test_uses_decimal_units_and_readable_eta():
    assert format_bytes(1_000, rate=True) == "1.00 KB/s"
    assert format_bytes(999_000, rate=True) == "999.00 KB/s"
    assert format_bytes(1_000_000, rate=True) == "1.00 MB/s"
    assert format_bytes(1_048_576, rate=True) == "1.05 MB/s"
    assert format_bytes(450_250_000) == "450.25 MB"
    assert format_bytes(2_350_000_000) == "2.35 GB"
    assert format_bytes(None) == "—"
    assert format_time(159.1) == "2 min 40 sec"
    assert format_time(3600) == "1 hr 0 min"
    assert format_time(None) == "—"


def test_downloader_hook_fields_and_raw_fragment_activity():
    logs, samples = [], []
    _log_transfer(
        "AUTOCLIP_TRANSFER\tdownloading\t450250000\tNA\t2350000000\t1030000.0\t160\tav01\tnone"
        "\t19.2% of ~2.19GiB at 1005.86KiB/s ETA 02:40 (frag 2/10)",
        logs.append, samples.append,
    )
    _log_transfer(
        "AUTOCLIP_TRANSFER\tfinished\tNA\t2350000000\tNA\tNA\tNA\tav01\tnone\t100% of 2.19GiB",
        logs.append, samples.append,
    )
    _log_transfer(
        'AUTOCLIP_TRANSFER\tdownloading\t1000\tNA\tnull\t"NaN"\t-1\tnone\topus\t1000B downloaded',
        logs.append, samples.append,
    )
    _log_transfer("[Merger] Merging formats", logs.append, samples.append)
    assert samples == [
        DownloadProgress(450_250_000, 2_350_000_000, True, 1_030_000, 160, "video", False),
        DownloadProgress(2_350_000_000, 2_350_000_000, False, None, None, "video", True),
        DownloadProgress(1000, None, False, None, None, "audio", False),
        DownloadProgress(None, None, False, None, None, "", False, stage="finalizing"),
    ]
    assert logs[0].endswith("(frag 2/10)")
    assert logs[-1] == "[Merger] Merging formats"
    assert all("AUTOCLIP_TRANSFER" not in line for line in logs)


def test_download_card_metrics_activity_and_cancellation(app, monkeypatch, tmp_path):
    monkeypatch.setattr("autoclip_studio.gui.Database", lambda: Database(tmp_path / "projects.db"))
    monkeypatch.setattr("autoclip_studio.config.SettingsStore.api_key", lambda *_args: "")
    window = MainWindow()
    window.resize(760, 560)
    window.show()
    window.show_page(window.PAGE_QUEUE)
    window.show_download(True)
    app.processEvents()
    view = window.download_view
    assert view.isVisible() and not window.processing_progress_row.isVisible()
    assert not view.cancel_button.icon().isNull()
    assert window.stack.currentWidget().minimumSizeHint().width() <= window.stack.currentWidget().width()
    metrics = QFontMetrics(view.percent.font())
    assert metrics.horizontalAdvance("111.1%") == metrics.horizontalAdvance("888.8%")
    window.on_download_progress(DownloadProgress(450_250_000, 2_350_000_000, False, 1_030_000, 160, "video", False))
    assert view.status.text() == "Downloading video"
    assert view.percent.text() == "19.2%"
    assert view.summary.text() == "450.25 MB of 2.35 GB"
    assert [label.text() for label in view.metric_values] == ["1.03 MB/s", "450.25 MB", "2.35 GB", "2 min 40 sec"]
    window.on_download_progress(DownloadProgress(500_000_000, 2_350_000_000, True, 1_030_000, 160, "video", False))
    window.on_download_progress(DownloadProgress(None, None, False, None, None, "", False))
    assert view.metric_values[0].text() == "1.03 MB/s"
    assert view.metric_values[3].text() == "2 min 40 sec"
    QTest.qWait(250)
    assert view.bar.value() == 213
    assert view.metric_values[2].text() == "≈ 2.35 GB"
    window.on_download_progress(DownloadProgress(2_350_000_000, 2_350_000_000, False, None, None, "video", True))
    assert view.status.text() == "Video downloaded"
    assert view.percent.text() == "100.0%"
    window.on_download_progress(DownloadProgress(1_000_000, None, False, 90_000, None, "audio", False))
    assert view.status.text() == "Downloading audio"
    assert view.percent.text() == "—"
    assert view.summary.text() == "1.00 MB downloaded"
    assert view.bar.value() == 0
    window.on_download_log("[download] transferred fragment 3/11")
    assert "fragment 3/11" in window.live_logs.log_text()
    assert "fragment" not in view.status.text()

    from types import SimpleNamespace
    window.worker = SimpleNamespace(cancel=lambda: window.pipeline.manager.cancel(background=True))
    view.cancel_button.click()
    assert window.pipeline.manager.cancel_event.is_set()
    assert not view.cancel_button.isEnabled()
    assert view.status.text() == "Cancelling download…"
    window.on_download_progress(DownloadProgress(2_000_000, None, False, None, None, "audio", False))
    assert view.status.text() == "Cancelling download…"
    window.on_failed("test-project", "Processing cancelled")
    assert not view.isVisible() and window.processing_progress_row.isVisible()

    window.worker = None
    window.pipeline.manager.reset()
    from autoclip_studio.models import ProjectOptions
    from autoclip_studio.worker import PipelineWorker

    worker = PipelineWorker(window.pipeline, "test-project", ProjectOptions(source="fixture.mp4"))
    window.worker = worker
    worker.initialization_changed.connect(window._on_model_initialization)
    worker.initialization_changed.emit("Loading Whisper model")
    assert not window.cancel_button.isEnabled()
    assert window.speech_progress.bar.maximum() == 0
    assert not window.active_job_card.busy_spinner.isHidden()
    worker.initialization_changed.emit("")
    assert window.cancel_button.isEnabled()
    assert window.active_job_card.busy_spinner.isHidden()
    window.worker = None
    window.show_speech(False)
    window.show_download(True)
    window.on_progress(12, "Generating timestamped transcript")
    assert not view.isVisible()
    assert window.speech_progress.isVisible()
    assert window.progress_text.text() == "12%"
    window.close()


def test_download_progress_edge_cases_stale_retry_streams_and_coalescing(app, monkeypatch, tmp_path):
    from types import SimpleNamespace
    from autoclip_studio import media

    monkeypatch.setattr("autoclip_studio.gui.Database", lambda: Database(tmp_path / "projects.db"))
    monkeypatch.setattr("autoclip_studio.config.SettingsStore.api_key", lambda *_args: "")
    window = MainWindow()
    window.resize(760, 560)
    window.show_page(window.PAGE_QUEUE)
    window.show_download(True)
    view = window.download_view

    try:
        # Valid zero values accepted & retained when followed by partial/malformed updates
        window.on_download_progress(DownloadProgress(0, None, False, 0.0, 0.0, "video", False))
        assert view.metrics_grid.values["rate"].text() == "0.00 KB/s"
        assert view.metrics_grid.values["downloaded"].text() == "0.00 KB"
        assert view.metrics_grid.values["eta"].text() == "0 sec"
        assert view.summary.text() == "0.00 KB downloaded"

        window.on_download_progress(DownloadProgress(5_000_000, 100_000_000, False, 2_500_000.0, 38.0, "video", False))
        # Partial updates missing speed or ETA preserve valid existing values
        window.on_download_progress(DownloadProgress(10_000_000, 100_000_000, False, None, 36.0, "video", False))
        assert view.metrics_grid.values["rate"].text() == "2.50 MB/s"
        assert view.metrics_grid.values["eta"].text() == "36 sec"
        window.on_download_progress(DownloadProgress(15_000_000, 100_000_000, False, 3_000_000.0, None, "video", False))
        assert view.metrics_grid.values["rate"].text() == "3.00 MB/s"
        assert view.metrics_grid.values["eta"].text() == "36 sec"

        # Malformed NaN / Inf / negative / bool values are ignored without wiping valid display
        window.on_download_progress(DownloadProgress(-10, -5, False, float("nan"), float("inf"), "", False))
        assert view.metrics_grid.values["rate"].text() == "3.00 MB/s"
        assert view.metrics_grid.values["downloaded"].text() == "15.00 MB"
        assert view.metrics_grid.values["eta"].text() == "36 sec"

        # Stale update indicator preserves metrics and recovers on next valid update
        view._show_stale()
        assert "waiting for progress" in view.status.text()
        assert view.metrics_grid.values["rate"].text() == "3.00 MB/s"
        window.on_download_progress(DownloadProgress(20_000_000, 100_000_000, False, 3_200_000.0, 25.0, "video", False))
        assert view.status.text() == "Downloading video"

        # Separate audio stream resets video totals cleanly
        window.on_download_progress(DownloadProgress(100_000_000, 100_000_000, False, None, 0.0, "video", True))
        assert view.percent.text() == "100.0%"
        window.on_download_progress(DownloadProgress(500_000, 5_000_000, False, 500_000.0, 9.0, "audio", False))
        assert view.status.text() == "Downloading audio"
        assert view.percent.text() == "10.0%"
        assert view.metrics_grid.values["total"].text() == "5.00 MB"

        # Finalizing/merging transition clears rate/eta & sets indeterminate
        window.on_download_progress(DownloadProgress(None, None, False, None, None, "", False, stage="finalizing"))
        assert view.bar.maximum() == 0
        assert view.percent.text() == "—"
        assert view.metrics_grid.values["rate"].text() == "—"
        assert view.metrics_grid.values["eta"].text() == "—"

        # New retry attempt resets previous attempt metrics
        window.on_download_progress(DownloadProgress(None, None, False, None, None, "", False, attempt=1, stage="preparing"))
        assert view.status.text() == "Preparing download…"
        assert view.metrics_grid.values["downloaded"].text() == "—"
        assert view.bar.maximum() == 1000 and view.bar.value() == 0

        # Producer-side coalescing inside _download_youtube merges bursts without dropping completion/stages
        monkeypatch.setattr(media, "CACHE_DIR", tmp_path / "cache")
        monkeypatch.setattr(media, "find_media_tool", lambda n: str(tmp_path / f"{n}.exe"))
        monkeypatch.setattr(media, "yt_dlp_command", lambda: ["yt-dlp"])
        monkeypatch.setattr(media, "bundled_binary", lambda _n: None)
        from autoclip_studio.process import ProcessManager

        emitted = []
        mgr = ProcessManager()

        def _fake_run(cmd, on_output=None, **_kw):
            tpl = Path(cmd[cmd.index("-o") + 1])
            tpl.parent.mkdir(parents=True, exist_ok=True)
            out = tpl.parent / "dSq0Z5XpoLc.mp4"
            out.write_bytes(b"MP4")
            receipt = Path(cmd[cmd.index("after_move:filepath") + 1])
            receipt.write_text(str(out), encoding="utf-8")
            # 12 rapid updates within milliseconds should coalesce cleanly while preserving finalization & completion
            for i in range(1, 13):
                on_output(
                    f"AUTOCLIP_TRANSFER\tdownloading\t{i * 1000}\t20000\tNA\t{1000 * i}\t{20 - i}\tav01\tnone\tfrag"
                )
            on_output("AUTOCLIP_TRANSFER\tfinished\t20000\t20000\tNA\tNA\t0\tav01\tnone\t100%")
            on_output("[Merger] Merging formats")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr(mgr, "run", _fake_run)
        media._download_youtube(
            "https://www.youtube.com/watch?v=dSq0Z5XpoLc",
            tmp_path / "out",
            "dSq0Z5XpoLc",
            mgr,
            lambda _s: None,
            progress=emitted.append,
            project_id="test-proj",
            video_id="dSq0Z5XpoLc",
        )
        assert len(emitted) < 12
        assert any(p.finished for p in emitted)
        assert emitted[-1].stage == "finalizing"
    finally:
        probe = getattr(window.speech_settings, "_probe_thread", None)
        if probe is not None:
            probe.wait(10_000)
        window.close()
        window.deleteLater()
        app.processEvents()


def test_gui_init_guard_controller_and_sequential_queue_after_cancel(app, monkeypatch, tmp_path):
    import threading
    import time
    from autoclip_studio.models import ProjectOptions

    db = Database(tmp_path / "projects.db")
    monkeypatch.setattr("autoclip_studio.gui.Database", lambda: db)
    monkeypatch.setattr("autoclip_studio.config.SettingsStore.api_key", lambda *_args: "")
    window = MainWindow()
    window.show()
    window.show_page(window.PAGE_QUEUE)
    app.processEvents()

    try:
        # Create 2 projects in DB: Job 1 will start & be cancelled; Job 2 is queued and must run AFTER Job 1 cleanup
        p1 = db.create_project("https://www.youtube.com/watch?v=dSq0Z5XpoLc", {"source": "https://www.youtube.com/watch?v=dSq0Z5XpoLc", "project_name": "Job One"})
        p2 = db.create_project("fixture2.mp4", {"source": "fixture2.mp4", "project_name": "Job Two"})
        db.update_project(p2, status="queued", stage="Queued")

        # 1. Verify UI + controller restriction during model initialization
        from autoclip_studio.worker import PipelineWorker

        worker = PipelineWorker(window.pipeline, p1, ProjectOptions(source="fixture1.mp4"))
        window.worker = worker
        window._active_project_id = p1
        worker.initialization_changed.connect(window._on_model_initialization)
        window.refresh_all()
        worker.initialization_changed.emit("Initializing transcription model...")
        app.processEvents()
        assert "Initializing transcription model" in window.speech_progress.stage.text()
        assert not window.cancel_button.isEnabled()
        assert not window.speech_progress.cancel_button.isEnabled()
        assert "after model initialization" in window.cancel_button.toolTip().lower()
        # Controller layer also rejects interactive cancel while initializing
        window.cancel_processing()
        window._handle_queue_action("cancel_active", p1)
        assert not window.pipeline.manager.cancel_event.is_set()
        # Init failure/end unlocks UI cleanly
        worker.initialization_changed.emit("")
        app.processEvents()
        assert window.cancel_button.isEnabled()
        assert window.cancel_button.toolTip() == ""
        assert window.active_job_card.busy_spinner.isHidden()
        window.worker = None
        window.show_speech(False)
        window.pipeline.manager.reset()

        # 2. Verify non-blocking cancellation, slow background cleanup, DB "cancelled" only after cleanup, & Job 2 starts after
        timeline = []
        job1_started = threading.Event()
        cleanup_allow = threading.Event()
        cleanup_done = threading.Event()
        orig_terminate = window.pipeline.manager.terminate_all

        def _mock_pipeline_run(project_id, options, progress, **kwargs):
            db.update_project(project_id, status="processing", progress=5, stage="Working")
            timeline.append(("run_start", project_id))
            if project_id == p1:
                job1_started.set()
                while not window.pipeline.manager.cancel_event.is_set():
                    time.sleep(0.01)
                window.pipeline.manager.wait_for_cancellation()
                db.update_project(project_id, status="cancelled", stage="Cancelled", error="Cancelled by user")
                timeline.append(("db_cancelled", project_id))
                from autoclip_studio.process import CancelledError
                raise CancelledError("Processing cancelled")
            db.update_project(project_id, status="completed", progress=100, stage="Completed")
            timeline.append(("run_complete", project_id))
            return []

        def _slow_terminate():
            timeline.append(("terminate_start", p1))
            cleanup_allow.wait(2.0)
            orig_terminate()
            cleanup_done.set()
            timeline.append(("terminate_end", p1))

        monkeypatch.setattr(window.pipeline, "run", _mock_pipeline_run)
        monkeypatch.setattr(window.pipeline.manager, "terminate_all", _slow_terminate)
        monkeypatch.setattr(window, "_show_job_completed_popup", lambda *_a: None)

        assert window._start_worker(p1, ProjectOptions(source="https://www.youtube.com/watch?v=dSq0Z5XpoLc"))
        deadline = time.monotonic() + 3.0
        while not job1_started.is_set() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert job1_started.is_set()

        # Cancel on GUI thread must return immediately & show Cancelling... while terminate_all is still blocked
        t0 = time.monotonic()
        window.cancel_button.click()
        assert (time.monotonic() - t0) < 0.2
        assert window.queue_status.text() == "Cancelling…"
        assert not window.cancel_button.isEnabled()
        assert not window.active_job_card.busy_spinner.isHidden()
        # Repeated click attempts are ignored
        window.cancel_processing()
        # While cleanup is running, Job 2 must NOT have started yet
        for _ in range(5):
            app.processEvents()
            time.sleep(0.01)
        assert ("run_start", p2) not in timeline

        # Release slow cleanup and let Job 1 finish & Job 2 run sequentially
        cleanup_allow.set()
        deadline = time.monotonic() + 5.0
        while (("run_complete", p2) not in timeline or window.worker_thread is not None) and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)

        assert cleanup_done.is_set()
        assert ("db_cancelled", p1) in timeline
        assert ("run_complete", p2) in timeline
        assert timeline.index(("terminate_end", p1)) < timeline.index(("db_cancelled", p1)) < timeline.index(("run_start", p2))
        assert db.get_project(p1)["status"] == "cancelled"
        assert db.get_project(p2)["status"] == "completed"
    finally:
        probe = getattr(window.speech_settings, "_probe_thread", None)
        if probe is not None:
            probe.wait(10_000)
        window.close()
        window.deleteLater()
        app.processEvents()

