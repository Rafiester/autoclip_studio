"""Run a native source smoke with local media fixtures and app-only screenshots."""
from argparse import ArgumentParser
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import json

import psutil
from PySide6.QtCore import QPoint, QRect, QTimer, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QFileDialog, QMessageBox
from PySide6.QtMultimedia import QMediaPlayer
from autoclip_studio import gui
from autoclip_studio.config import SettingsStore
from autoclip_studio.database import Database
from autoclip_studio.process import ProcessManager, find_media_tool
import main

def run_native_smoke(artifacts: Path) -> None:
    artifacts.mkdir(parents=True, exist_ok=True)
    finished = False
    def wait(predicate, timeout=12):
        end = monotonic() + timeout
        while not predicate() and monotonic() < end:
            QApplication.processEvents()
            sleep(0.015)
        assert predicate()

    with TemporaryDirectory(prefix="autoclip-phase1-") as tmp:
        root = Path(tmp)
        settings = SettingsStore(root / "settings.json")
        settings.api_key = lambda *_: ""
        gui.SettingsStore = lambda: settings
        gui.Database = lambda: Database(root / "workspace.db")
        sources = [root / ("Landscape recording with a deliberately long filename for checking source toolbar elision " + "and project buttons.mp4"), root / "Portrait test fixture.mp4"]
        for source, size in zip(sources, ("640x360", "360x640")):
            ProcessManager().run([find_media_tool("ffmpeg"), "-y", "-v", "error", "-f", "lavfi",
                                  "-i", f"testsrc2=size={size}:rate=24:duration=8", "-f", "lavfi",
                                  "-i", "sine=frequency=440:duration=8", "-c:v", "libx264",
                                  "-pix_fmt", "yuv420p", "-c:a", "aac", source])
        long_source = root / "Long source fixture.mp4"
        ProcessManager().run([find_media_tool("ffmpeg"), "-y", "-v", "error", "-f", "lavfi",
                              "-i", "color=black:size=64x64:rate=1:duration=10810",
                              "-c:v", "libx264", "-pix_fmt", "yuv420p", long_source])
        original = gui.run
        def run(**kwargs):
            attach = kwargs["on_window_ready"]
            def ready(window):
                attach(window)
                def capture(name, include_video=False):
                    QApplication.processEvents()
                    QTest.qWait(180)
                    frame = window.grab()
                    if include_video:
                        # A widget grab omits the native QVideoWidget surface.
                        preview = window.manual_clipping.preview.video
                        video_frame = preview.videoSink().videoFrame().toImage()
                        assert not video_frame.isNull()
                        area = QRect(preview.mapTo(window, QPoint()), preview.size())
                        viewport = window.manual_clipping.scroll.viewport()
                        bounds = QRect(viewport.mapTo(window, QPoint()), viewport.size())
                        size = video_frame.size().scaled(area.size(), Qt.AspectRatioMode.KeepAspectRatio)
                        target = QRect(QPoint(), size)
                        target.moveCenter(area.center())
                        painter = QPainter(frame)
                        painter.setClipRect(area.intersected(bounds))
                        painter.fillRect(area, QColor("black"))
                        painter.drawImage(target, video_frame)
                        painter.end()
                    assert not frame.isNull() and frame.save(str(artifacts / f"{name}.png"))
                    print(f"Captured {name}: {frame.width()}×{frame.height()}", flush=True)
                def check():
                    nonlocal finished
                    try:
                        window.showNormal()
                        window.move(5, 30)
                        window.resize(1440, 740)
                        print("Native platform", QApplication.platformName(), "DPR", window.devicePixelRatioF(), flush=True)
                        assert window.project_tabs.currentIndex() == 0
                        window.project_tabs.setCurrentIndex(1)
                        ws = window.manual_clipping
                        window._show_job_completed_popup = lambda *_args: None
                        assert ws.preview.player is None
                        window.set_appearance("dark")
                        capture("dark-empty")
                        bad = root / "Unreadable fixture.mp4"
                        bad.write_bytes(b"invalid local media")
                        ws.open_video(str(bad))
                        wait(lambda: "Could not open video" in ws.source_info.text())
                        ws.open_video(str(sources[1]))
                        wait(lambda: ws.preview.seekable)
                        assert ws.state.project.source.height > ws.state.project.source.width
                        ws.preview.mute.setChecked(True)
                        ws.preview.toggle()
                        wait(lambda: ws.preview.position > 300)
                        ws.preview.fullscreen.click()
                        wait(lambda: ws.preview.fullscreen_window is not None and ws.preview.fullscreen_window.isFullScreen())
                        wait(ws.preview.fullscreen_window.isActiveWindow)
                        QTest.qWait(200)
                        QTest.keyClick(ws.preview.fullscreen_window, Qt.Key.Key_Escape)
                        wait(lambda: ws.preview.fullscreen_window is None)
                        ws.preview.pause()
                        for rate in (0.25, 0.5, 1, 1.25, 1.5, 2):
                            ws.preview.speed.setCurrentIndex(ws.preview.speed.findData(rate))
                            assert abs(ws.preview.player.playbackRate() - rate) < 0.01
                        ws.preview.speed.setCurrentIndex(ws.preview.speed.findData(1))
                        ws.open_video(str(sources[0]))
                        wait(lambda: ws.preview.seekable and ws.state.project.source.path == sources[0])
                        assert ws.state.project.source.width > ws.state.project.source.height
                        ws.preview.seek(0)
                        ws.preview.step(1)
                        wait(lambda: ws.preview.frame is not None and not ws.preview.frame_task.busy)
                        first_step = ws.preview.frame.pts_us
                        assert first_step == 41_667
                        ws.preview.step(-1)
                        wait(lambda: ws.preview.frame is not None and ws.preview.frame.pts_us == 0)
                        ws.preview.seek(0)
                        waveform = next(w for w in ws.timeline.findChildren(QCheckBox) if w.text() == "Waveform")
                        waveform.setChecked(True)
                        try:
                            wait(lambda: ws.timeline.canvas.peaks and ws.timeline.canvas.images, timeout=30)
                        except AssertionError as error:
                            media = ws.timeline_media
                            raise AssertionError(
                                f"Timeline media did not settle: waveform={len(media.canvas.peaks)}, "
                                f"images={len(media.canvas.images)}, cached={len(media.cache)}, "
                                f"positions={media.requested}, busy={media.busy}, status={media.canvas.wave_status}"
                            ) from error
                        assert 0.02 < max(ws.timeline.canvas.peaks) < 1
                        canvas = ws.timeline.canvas
                        def timeline_click(ms, *, shift=False):
                            x = round(canvas._x(ms))
                            QTest.mouseClick(canvas, Qt.MouseButton.LeftButton,
                                             Qt.KeyboardModifier.ShiftModifier if shift else Qt.KeyboardModifier.NoModifier,
                                             QPoint(x, canvas.RULER + 10))
                            return canvas._ms(x)

                        for start, end in ((3600, 6700), (500, 2600)):
                            anchor = timeline_click(start)
                            endpoint = timeline_click(end, shift=True)
                            assert (ws.state.start_ms, ws.state.end_ms) == (anchor, endpoint)
                            assert ws.add_clip.isEnabled()
                            ws.add_clip.click()
                        ws.preview.seek(1000)
                        wait(lambda: abs(ws.preview.position - 1000) < 40)
                        ws.mark_in.click()
                        ws.preview.seek(2000)
                        wait(lambda: abs(ws.preview.position - 2000) < 40)
                        ws.mark_out.click()
                        assert ws.state.valid
                        ws.clear_selection.click()
                        assert not ws.state.valid
                        ws._preview_clip()
                        wait(lambda: ws.preview.position >= 500)
                        window.project_tabs.setCurrentIndex(0)
                        wait(lambda: ws.preview.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState)
                        original_player = ws.preview.player
                        process = psutil.Process()
                        rss = process.memory_info().rss
                        thread_count = process.num_threads()
                        for _ in range(20):
                            window.project_tabs.setCurrentIndex(1)
                            window.project_tabs.setCurrentIndex(0)
                        window.project_tabs.setCurrentIndex(1)
                        assert ws.preview.player is original_player and len(ws.state.project.clips) == 2
                        QApplication.processEvents()
                        growth = process.memory_info().rss - rss
                        print(f"20 switches: RSS change {growth / 1024**2:+.2f} MiB, threads {thread_count} to {process.num_threads()}",
                              flush=True)
                        assert growth < 24 * 1024**2
                        ws.preview.seek(2100)
                        ws.preview.play_forward()
                        wait(lambda: ws.preview.position > 2200)
                        ws.preview.pause()
                        assert ws.preview.video.videoSink().videoFrame().isValid()
                        capture("dark-selection", include_video=True)
                        window.showMaximized()
                        QTest.qWait(200)
                        timeline_click(2700)
                        timeline_click(3400, shift=True)
                        capture("dark-maximized", include_video=True)
                        upper, timeline = ws.workspace_splitter.sizes()
                        print(f"Maximized timeline allocation: {timeline / (upper + timeline):.0%}", flush=True)
                        assert ws.workspace_splitter.width() == ws.scroll.viewport().width()
                        assert ws.scroll.verticalScrollBar().maximum() <= ws.proceed.height()
                        assert ws.timeline.width() == ws.upper_splitter.width()
                        ws.clear_selection.click()
                        window.showNormal()
                        if not ws.proceed.isVisible():
                            raise AssertionError("Proceed is outside visible workspace")
                        ws.proceed.click()
                        assert ws.currentWidget() is ws.editing
                        window.set_appearance("light")
                        ws.editing.encoding.setCurrentIndex(ws.editing.encoding.findData("CPU"))
                        ws.editing.folder.setText(str(root / "exports"))
                        ws.editing.output_mode.setCurrentIndex(ws.editing.output_mode.findData("both"))
                        ws.editing.refresh_summary()
                        capture("light-editing")
                        ws.editing.generate.click()
                        wait(lambda: window.database.clip_count() == 3 and not window.worker_thread)
                        row, = window.database.projects()
                        assert row["status"] == "completed" and row["progress"] == 100
                        job_options = json.loads(row["options"])
                        assert job_options["resolution"] == "640x360" and job_options["aspect_ratio"] == "16:9"
                        assert all(c["score"] == -1 and Path(c["path"]).exists() for c in window.database.clips())
                        assert window.stack.currentIndex() == window.PAGE_QUEUE
                        capture("light-queue")
                        window.show_page(window.PAGE_CLIPS)
                        capture("light-generated")
                        window.show_page(window.PAGE_PROJECT)
                        ws.editing.back_requested.emit()
                        capture("light-selection", include_video=True)
                        window.resize(760, 560)
                        capture("light-narrow", include_video=True)
                        assert window.width() == 760 and window.height() == 560
                        assert ws.workspace_splitter.width() == ws.scroll.viewport().width()
                        for row in (ws.proceed.parentWidget(), ws.clips.clear.parentWidget(), ws.preview.play.parentWidget()):
                            for index in range(row.flow.count()):
                                control = row.flow.itemAt(index).widget()
                                if not control.isHidden():
                                    assert row.rect().contains(control.geometry()), control.accessibleName() or control.text()
                        ws.scroll.verticalScrollBar().setValue(ws.scroll.verticalScrollBar().maximum())
                        capture("light-narrow-timeline")
                        source = ws.state.project.source
                        clips = ws.state.project.clips
                        ask = QMessageBox.question
                        try:
                            QMessageBox.question = lambda *args: QMessageBox.StandardButton.Discard
                            ws.open_video(str(bad))
                            wait(lambda: ws.preview.seekable and "Could not open video" in ws.source_info.text())
                        finally:
                            QMessageBox.question = ask
                        assert ws.state.project.source == source and ws.state.project.clips == clips
                        for route in (window.PAGE_QUEUE, window.PAGE_CLIPS):
                            window.show_page(route)
                            assert window.stack.currentIndex() == route
                        dialog = window.open_settings(modal=False)
                        wait(dialog.isVisible)
                        dialog.close()
                        window.show_page(window.PAGE_PROJECT)
                        saved = root / "Smoke project.autoclip.json"
                        ws.project_path = saved
                        assert ws._save()
                        ws._new_project()
                        relocated = root / "Relocated source.mp4"
                        sources[0].rename(relocated)
                        open_dialog = QFileDialog.getOpenFileName
                        choices = iter((saved, relocated))
                        try:
                            QFileDialog.getOpenFileName = lambda *_, **__: (str(next(choices)), "")
                            ws._open_project()
                            wait(lambda: ws.preview.seekable and ws.state.project.source.path == relocated)
                            assert ws.state.project.clips == clips
                        finally:
                            QFileDialog.getOpenFileName = open_dialog
                        ws.confirm_discard = lambda: True
                        start = monotonic()
                        ws.open_video(str(long_source))
                        wait(lambda: ws.preview.seekable and ws.state.project.source.path == long_source)
                        print(f"Long source (3:00:10, {long_source.stat().st_size:,} bytes) "
                              f"playback ready in {monotonic() - start:.3f}s", flush=True)
                        assert ws.state.project.source.duration_ms > 10_800_000
                        window.showMaximized()
                        for _ in range(7):
                            ws.timeline.zoom_in.click()
                        ws.timeline.scroll.setValue(ws.timeline.scroll.maximum())
                        assert ws.timeline.canvas.origin_ms + ws.timeline.canvas.span_ms == ws.state.project.source.duration_ms
                        assert ws.timeline.scroll.isVisible()
                        assert ws.preview.position < 100
                        ws.preview.seek(10_799_000)
                        wait(lambda: ws.preview.position >= 10_798_000)
                        ws.preview.play_forward()
                        wait(lambda: ws.preview.video.videoSink().videoFrame().isValid())
                        ws.preview.pause()
                        ws.scroll.verticalScrollBar().setValue(ws.scroll.verticalScrollBar().maximum())
                        capture("light-zoomed-long-timeline", include_video=True)
                        finished = True
                        print("Native lifecycle and media checks passed", flush=True)
                    except Exception:
                        import traceback
                        traceback.print_exc()
                    finally:
                        if window.manual_clipping is not None:
                            window.manual_clipping.confirm_discard = lambda: True
                        window.close()
                QTimer.singleShot(700, check)
            kwargs["on_window_ready"] = ready
            return original(**kwargs)
        gui.run = run
        result = main.main()
        if not finished and not result:
            raise SystemExit("The smoke could not claim the desktop session or complete its checks.")
        raise SystemExit(result)


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--artifacts", type=Path, default=Path("docs/manual-clipping/screenshots/phase-1"))
    run_native_smoke(parser.parse_args().artifacts)
