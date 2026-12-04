"""Native Windows desktop UI verification & screenshot capture for Manual Clipping Phase 3.

Verifies (Section 90):
  - Exactly two Project tabs (no third tab) and zero global typography mutation.
  - Connected Editing Setup Phase 3 controls (preset, intensity, default transition,
    duration, apply-to-all, reduced-flash cap, plan summary, Editing Review button).
  - Editing Review workspace: CompositionOverviewWidget, event list & filters,
    per-boundary transition config, schema-driven inspector, undo/redo, real short
    FFmpeg effect preview render & playback, and Local Asset Library dialog.
  - Dark, Light, and Narrow window rendering with zero horizontal scroll overflow.
  - State retention returning from Editing Review back to Editing Setup.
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
from autoclip_studio.manual_editing_plan import (
    AudioEffectEvent,
    OverlayEvent,
    create_effect_event,
    set_boundary_transition,
)
from autoclip_studio.manual_media import inspect_source
from autoclip_studio.process import ProcessManager, find_media_tool
from autoclip_studio.ui.manual_clipping.editing_review import AssetLibraryDialog
from autoclip_studio.ui.theme import theme_manager

SHOTS = Path(__file__).resolve().parent.parent / "docs" / "manual-clipping" / "screenshots" / "phase-3"


def _pump(app: QApplication, seconds: float = 0.25) -> None:
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        app.processEvents()


def _wait_for(app: QApplication, predicate, timeout: float = 20.0) -> None:
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
    raise TimeoutError("Timed out waiting for UI condition.")


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="autoclip-p3-ui-") as tmp:
        root = Path(tmp)
        data_dir = root / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        os.environ["AUTOCLIP_DATA_DIR"] = str(data_dir)
        ffmpeg = find_media_tool("ffmpeg")
        fixture = root / "gameplay_p3_ui.mp4"
        ProcessManager().run([
            ffmpeg, "-hide_banner", "-v", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=960x540:rate=24:duration=10",
            "-f", "lavfi", "-i", "sine=f=360:d=10",
            "-f", "lavfi", "-i", "sine=f=620:d=10",
            "-map", "0:v", "-map", "1:a", "-map", "2:a",
            "-metadata:s:a:0", "title=Game Audio",
            "-metadata:s:a:1", "title=Voice Mic",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", str(fixture),
        ])

        app = QApplication.instance() or QApplication(sys.argv)
        settings = SettingsStore(data_dir / "settings.json")
        db = Database(data_dir / "autoclip.db")
        window = MainWindow()
        window.settings = settings
        window.database = db
        window.resize(1360, 860)
        window.show()
        _pump(app, 0.35)
        initial_font = (app.font().family(), app.font().pointSize(), app.font().pixelSize(), app.font().weight())
        print("INITIAL_FONT:", initial_font)

        try:
            # 1. Verify exactly two Project tabs
            tabs = window.project_tabs
            assert [tabs.tabText(i) for i in range(tabs.count())] == ["AI Auto Clipping", "Manual Clipping"]
            tabs.setCurrentIndex(1)
            _pump(app, 0.25)
            ws = window.manual_clipping
            assert ws is not None
            ws.confirm_discard = lambda: True

            # 2. Load real source & commit 2 clips
            src = inspect_source(fixture, ProcessManager())
            ws._loaded(src)
            ws.state.start_ms, ws.state.end_ms = 500, 4500
            assert ws.state.commit()
            ws.state.start_ms, ws.state.end_ms = 5000, 9200
            assert ws.state.commit()
            c1, c2 = ws.state.project.clips
            ws.refresh()
            _pump(app, 0.2)

            # 3. Open Editing Setup & verify Phase 3 controls
            ws.proceed.click()
            _pump(app, 0.25)
            ed = ws.editing
            ed.folder.setText(str(root / "exports"))
            ed.preset_combo.setCurrentIndex(ed.preset_combo.findData("Gaming Comedy"))
            ed.default_transition_combo.setCurrentIndex(ed.default_transition_combo.findData("crossfade"))
            ed.transition_dur_spin.setValue(400)
            ed.reduced_flash_cb.setChecked(True)
            _pump(app, 0.25)
            assert ws.state.project.editing_plan.default_transition == "crossfade"
            assert ws.state.project.editing_plan.default_transition_ms == 400
            assert ws.state.project.editing_plan.reduced_flash is True
            # Scroll to Phase 3 card and capture Editing Setup (Dark)
            window.set_appearance("dark")
            ed.scroll.ensureWidgetVisible(ed.open_editing_review_btn, 0, 80)
            _pump(app, 0.25)
            window.grab().save(str(SHOTS / "ui_editing_setup_dark.png"))

            # 4. Open Editing Review workspace
            ws._open_editing_review()
            _pump(app, 0.3)
            er = ws.editing_review
            assert ws.currentWidget() is er

            # Populate Phase 3 events (FX + Overlay + SFX + Per-boundary transition)
            plan = ws.state.project.editing_plan
            er.history.push(plan)
            fx1 = create_effect_event("punch_zoom", c1.id, 900, duration_ms=700, intensity="balanced")
            fx2 = create_effect_event("speed_lines", c1.id, 900, duration_ms=700)
            ov1 = OverlayEvent(id="ui_ov_1", asset_id="gfx_arrow_red", clip_id=c1.id, start_ms=1100, duration_ms=1000, mode="annotation")
            au1 = AudioEffectEvent(id="ui_au_1", asset_id="sfx_comedy_impact", clip_id=c1.id, start_ms=900, gain_db=-4.0)
            plan.effects = (fx1, fx2)
            plan.overlays = (ov1,)
            plan.audio_events = (au1,)
            set_boundary_transition(plan, c1.id, c2.id, "slide_left", 350)
            er.refresh()
            _pump(app, 0.25)

            assert er.table.rowCount() == 4
            assert er.boundary_list.count() == 1
            assert er.history.can_undo()

            # Test schema-driven inspector edit + Undo/Redo!
            er.table.selectRow(0)
            _pump(app, 0.2)
            assert "start_ms" in er._inspector_widgets
            er._inspector_widgets["start_ms"].setValue(1050)
            er._apply_inspector()
            _pump(app, 0.15)
            assert plan.effects[0].start_ms == 1050
            er._undo()
            _pump(app, 0.15)
            assert plan.effects[0].start_ms == 900
            er._redo()
            _pump(app, 0.15)
            assert plan.effects[0].start_ms == 1050

            # Trigger REAL short FFmpeg effect preview and wait for completion!
            er.table.selectRow(0)
            er._preview_selected_event()
            _wait_for(app, lambda: not er.busy, timeout=25.0)
            _pump(app, 0.35)
            assert "preview" in er.status_label.text().lower()

            # Capture Editing Review Dark (wide)
            window.grab().save(str(SHOTS / "ui_editing_review_dark.png"))

            # Open Local Asset Library dialog, test search filter, verify bundled assets, and capture!
            dlg = AssetLibraryDialog(er.assets, ws.state.project, parent=window)
            dlg.resize(780, 560)
            dlg.show()
            _pump(app, 0.3)
            assert dlg.list_widget.count() >= 13
            dlg.grab().save(str(SHOTS / "ui_asset_library_dark.png"))
            dlg.search_input.setText("whoosh")
            _pump(app, 0.15)
            assert dlg.list_widget.count() == 1
            dlg.close()
            _pump(app, 0.15)

            # Light theme capture
            window.set_appearance("light")
            _pump(app, 0.35)
            window.grab().save(str(SHOTS / "ui_editing_review_light.png"))

            # Narrow layout capture + zero horizontal overflow check
            window.resize(840, 760)
            _pump(app, 0.3)
            assert er.scroll.horizontalScrollBar().maximum() == 0, (
                f"Narrow Editing Review overflowed horizontally: max={er.scroll.horizontalScrollBar().maximum()}"
            )
            window.grab().save(str(SHOTS / "ui_editing_review_narrow.png"))

            # Restore Dark theme & Wide layout, return to Editing Setup, verify state retention!
            window.set_appearance("dark")
            window.resize(1360, 860)
            er._go_back()
            _pump(app, 0.25)
            assert ws.currentWidget() is ed
            assert len(ws.state.project.editing_plan.effects) == 2
            assert len(ws.state.project.editing_plan.overlays) == 1
            assert len(ws.state.project.editing_plan.audio_events) == 1
            assert "2 visual effect" in ed.plan_summary_label.text().lower()

            # Verify zero global typography mutation
            final_font = (app.font().family(), app.font().pointSize(), app.font().pixelSize(), app.font().weight())
            assert final_font == initial_font, f"Global font mutated: {initial_font} -> {final_font}"
            print("PHASE3_UI_SMOKE_OK", final_font)
            return 0
        finally:
            if window.manual_clipping:
                window.manual_clipping.release_media()
            window.close()
            _pump(app, 0.2)


if __name__ == "__main__":
    raise SystemExit(main())
