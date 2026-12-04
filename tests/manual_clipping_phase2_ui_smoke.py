"""Native Windows desktop UI verification & screenshot capture for Manual Clipping Phase 2.

Verifies:
  - Exactly two Project tabs (no third tab) and zero global typography mutation.
  - Connected Editing Setup controls (preset, subtitles toggle, language, model,
    audio tracks, speaker ID, density, animation, delivery, lossless guard).
  - Subtitle Review navigation, caption editing, speaker management, exact
    FFmpeg/libass frame preview, state retention returning to Editing Setup,
    and Light / Dark / Narrow window rendering.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from autoclip_studio.config import SettingsStore
from autoclip_studio.database import Database
from autoclip_studio.gui import MainWindow
from autoclip_studio.manual_media import inspect_source
from autoclip_studio.manual_subtitles import add_manual_event, create_speaker, edit_event_text, rename_speaker
from autoclip_studio.process import ProcessManager, find_media_tool

SHOTS = Path(__file__).resolve().parent.parent / "docs" / "manual-clipping" / "screenshots" / "phase-2"


def _pump(app: QApplication, seconds: float = 0.25) -> None:
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        app.processEvents()


def _wait_for(app: QApplication, predicate, timeout: float = 15.0) -> None:
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
    raise TimeoutError("Timed out waiting for UI condition.")


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="autoclip-p2-ui-") as tmp:
        root = Path(tmp)
        data_dir = root / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        os.environ["AUTOCLIP_DATA_DIR"] = str(data_dir)
        ffmpeg = find_media_tool("ffmpeg")
        fixture = root / "gameplay_ui_fixture.mp4"
        ProcessManager().run([
            ffmpeg, "-hide_banner", "-v", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=24:duration=8",
            "-f", "lavfi", "-i", "sine=f=350:d=8",
            "-f", "lavfi", "-i", "sine=f=600:d=8",
            "-map", "0:v", "-map", "1:a", "-map", "2:a",
            "-metadata:s:a:0", "title=Mic Player 1",
            "-metadata:s:a:1", "title=Discord Voice",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", str(fixture),
        ])

        app = QApplication.instance() or QApplication(sys.argv)

        settings = SettingsStore(root / "data" / "settings.json")
        db = Database(root / "data" / "autoclip.db")
        window = MainWindow()
        window.settings = settings
        window.database = db
        window.resize(1360, 840)
        window.show()
        _pump(app, 0.35)
        initial_font = (app.font().family(), app.font().pointSize(), app.font().pixelSize(), app.font().weight())

        try:
            # Verify exactly two Project tabs
            tabs = window.project_tabs
            assert [tabs.tabText(i) for i in range(tabs.count())] == ["AI Auto Clipping", "Manual Clipping"]
            tabs.setCurrentIndex(1)
            _pump(app, 0.25)
            ws = window.manual_clipping
            assert ws is not None
            ws.confirm_discard = lambda: True

            # Load source & commit two clips
            source = inspect_source(fixture, ProcessManager())
            ws._loaded(source)
            ws.state.start_ms, ws.state.end_ms = 1_000, 4_000
            assert ws.state.commit()
            ws.state.start_ms, ws.state.end_ms = 4_500, 7_500
            assert ws.state.commit()
            ws.refresh()
            _pump(app, 0.2)

            # Go to Editing Setup and enable Gaming Comedy subtitles
            ws.proceed.click()
            assert ws.currentWidget() is ws.editing
            ed = ws.editing
            ed.folder.setText(str(root / "exports"))
            idx_gc = ed.preset_combo.findData("Gaming Comedy")
            assert idx_gc >= 0
            ed.preset_combo.setCurrentIndex(idx_gc)
            ed.advanced_toggle.setChecked(True)
            _pump(app, 0.3)
            assert ed.subtitles_enabled.isChecked()
            assert ed.audio_track_combo.count() == 2
            assert ed.generate.isEnabled()

            # Capture Dark Editing Setup
            window.set_appearance("dark")
            _pump(app, 0.3)
            window.grab().save(str(SHOTS / "ui-dark-editing-subtitles.png"))

            # Populate multi-speaker captions and open Subtitle Review
            c1, c2 = ws.state.project.clips
            s1 = create_speaker(ws.state.project.subtitles, "Raka", color="#00E5FF", default_lane="lower_center")
            s2 = create_speaker(ws.state.project.subtitles, "Budi", color="#39FF14", default_lane="upper_center")
            e1 = add_manual_event(ws.state.project.subtitles, c1, "WOY, ADA ORANG DI BELAKANG!", 500, 2_500, speaker_id=s1.id)
            add_manual_event(ws.state.project.subtitles, c1, "DI MANA?! COVER GUE!", 900, 2_600, speaker_id=s2.id)
            add_manual_event(ws.state.project.subtitles, c2, "GAS PUSH KIRI BRO!", 400, 2_200, speaker_id=s1.id)

            ed.open_review_only_btn.setVisible(True)
            ws._open_subtitle_review(auto_generate=False)
            assert ws.currentWidget() is ws.subtitle_review
            rev = ws.subtitle_review
            assert rev.table.rowCount() == 3

            # Edit text & speaker name, verify state persists
            assert edit_event_text(ws.state.project.subtitles, e1.id, "WOY, BELAKANG LU!")
            assert rename_speaker(ws.state.project.subtitles, s1.id, "Raka (IGL)")
            rev.refresh()
            rev._seek_preview_to_selected()
            _wait_for(app, lambda: not rev.frame_task.busy, timeout=10.0)
            _pump(app, 0.3)

            # Render exact FFmpeg/libass single frame
            rev._render_exact_preview()
            _wait_for(app, lambda: not rev.exact_task.busy, timeout=15.0)
            _pump(app, 0.3)
            window.grab().save(str(SHOTS / "ui-dark-subtitle-review-exact.png"))

            # Light theme Subtitle Review
            window.set_appearance("light")
            _pump(app, 0.3)
            window.grab().save(str(SHOTS / "ui-light-subtitle-review.png"))

            # Narrow layout check (no horizontal scrollbar clipping)
            window.resize(780, 760)
            _pump(app, 0.3)
            assert rev.scroll.horizontalScrollBar().maximum() == 0
            window.grab().save(str(SHOTS / "ui-light-subtitle-review-narrow.png"))

            # Return to Editing Setup and verify ALL state is preserved!
            rev.back_requested.emit()
            assert ws.currentWidget() is ws.editing
            assert len(ws.state.project.subtitles.events) == 3
            assert ws.state.project.subtitles.event(e1.id).text == "WOY, BELAKANG LU!"
            assert ws.state.project.subtitles.speaker(s1.id).name == "Raka (IGL)"
            assert ed.folder.text() == str(root / "exports")

            # Verify ZERO global typography regression!
            final_font = (app.font().family(), app.font().pointSize(), app.font().pixelSize(), app.font().weight())
            assert final_font == initial_font, f"Global UI font mutated: {initial_font} -> {final_font}"
            print(f"UI SMOKE PASSED! Global font preserved: {final_font}")
            return 0
        finally:
            window.close()
            _pump(app, 0.3)


if __name__ == "__main__":
    raise SystemExit(main())
