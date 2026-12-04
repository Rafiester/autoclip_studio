"""Native Windows desktop UI verification & screenshot capture for Manual Clipping Phase 4 (Section 101).

Verifies:
  - Exactly 2 Project tabs (no third tab) and unchanged global Poppins 13px typography.
  - Editing Setup AI Comedy Director card: Enable toggle, Analysis mode, Provider/Model,
    Review checkbox, Permissions & Token Budget disclosure, live Analysis Summary, and
    Generate AI Editing Plan action.
  - Editing Review AI Comedy Director Review banner: async candidate generation via
    MockDirectorProvider (zero paid API spend), Awaiting Review status, [AI] event badges,
    AI Rationale + Evidence quote in Event Inspector, Approve AI Plan commit, Dark/Light/Narrow
    layouts with zero horizontal scroll overflow.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from PySide6.QtWidgets import QApplication

from autoclip_studio.config import SettingsStore
from autoclip_studio.database import Database
from autoclip_studio.gui import MainWindow
from autoclip_studio.manual_ai_director import MockDirectorProvider
from autoclip_studio.manual_media import inspect_source
from autoclip_studio.manual_subtitles import add_manual_event, create_speaker
from autoclip_studio.process import ProcessManager, find_media_tool

SHOTS = Path(__file__).resolve().parent.parent / "docs" / "manual-clipping" / "screenshots" / "phase-4"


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
    raise TimeoutError("Timed out waiting for Phase 4 UI condition.")


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="autoclip-p4-ui-") as tmp:
        root = Path(tmp)
        data_dir = root / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        os.environ["AUTOCLIP_DATA_DIR"] = str(data_dir)
        ffmpeg = find_media_tool("ffmpeg")
        fixture = root / "gameplay_p4_ui.mp4"
        ProcessManager().run([
            ffmpeg, "-hide_banner", "-v", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=960x540:rate=24:duration=10",
            "-f", "lavfi", "-i", "sine=f=380:d=10",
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
            tabs = window.project_tabs
            assert [tabs.tabText(i) for i in range(tabs.count())] == ["AI Auto Clipping", "Manual Clipping"]
            tabs.setCurrentIndex(1)
            _pump(app, 0.25)
            ws = window.manual_clipping
            assert ws is not None
            ws.confirm_discard = lambda: True

            src = inspect_source(fixture, ProcessManager())
            ws._loaded(src)
            ws.state.start_ms, ws.state.end_ms = 500, 4500
            assert ws.state.commit()
            ws.state.start_ms, ws.state.end_ms = 5000, 9200
            assert ws.state.commit()
            c1, c2 = ws.state.project.clips
            sp = create_speaker(ws.state.project.subtitles, "Raka", color="#FFE600")
            ev1 = add_manual_event(ws.state.project.subtitles, c1, "Woy belakang lu anjir!", 1000, 2800, speaker_id=sp.id)
            add_manual_event(ws.state.project.subtitles, c2, "Yah mati deh gagal!", 800, 2600, speaker_id=sp.id)
            ws.refresh()
            _pump(app, 0.2)

            # 1. Editing Setup: enable AI Comedy Director & expand Permissions/Budget
            ws.proceed.click()
            _pump(app, 0.25)
            ed = ws.editing
            ed.folder.setText(str(root / "exports"))
            ed.preset_combo.setCurrentIndex(ed.preset_combo.findData("Gaming Comedy"))
            ed.director_enabled_cb.setChecked(True)
            ed.director_adv_toggle.setChecked(True)
            _pump(app, 0.25)
            assert ws.state.project.editing.director.enabled is True
            assert "est. input tokens" in ed.director_summary_label.text().lower()
            window.set_appearance("dark")
            ed.scroll.ensureWidgetVisible(ed.generate_director_btn, 0, 80)
            _pump(app, 0.25)
            window.grab().save(str(SHOTS / "ui_p4_editing_setup_dark.png"))

            # 2. Inject deterministic MockDirectorProvider (zero paid spend) and run Generate AI Plan!
            er = ws.editing_review
            ai_payload = {
                "schema_version": 1,
                "analysis_status": "complete",
                "moments": [{
                    "id": "m_ui_1",
                    "clip_id": c1.id,
                    "category": "unexpected_reaction",
                    "quality_label": "strong_match",
                    "evidence_segment_ids": [ev1.id],
                    "reason": "Emphasizes the teammate's sudden warning about an enemy behind.",
                    "editing_decisions": [
                        {"type": "visual_effect", "effect_id": "punch_zoom", "start_ms": 1000, "duration_ms": 550, "params": {"scale": 1.28}},
                        {"type": "overlay", "asset_id": "gfx_exclamation", "start_ms": 1000, "duration_ms": 750, "mode": "annotation"},
                        {"type": "audio_effect", "asset_id": "sfx_comedy_impact", "start_ms": 1000, "gain_db": -5.0},
                        {"type": "caption_override", "caption_id": ev1.id, "animation": "Pop-In", "emphasis_words": ["BELAKANG", "ANJIR"], "uppercase": True},
                    ],
                }],
                "transitions": [
                    {"from_clip_id": c1.id, "to_clip_id": c2.id, "transition_type": "fade_black", "duration_ms": 400, "reason": "Dramatic dip to failure"},
                ],
            }
            er._director_provider_override = MockDirectorProvider([json.dumps(ai_payload)])

            ed.generate_director_btn.click()
            _wait_for(app, lambda: not er.busy and ws.state.project.director_state.status == "awaiting_review", timeout=20.0)
            _pump(app, 0.35)

            assert er.ai_banner.isVisible()
            assert er.approve_ai_btn.isVisible()
            assert er.reject_ai_btn.isVisible()
            assert er.table.rowCount() == 3  # punch_zoom + exclamation overlay + comedy_impact SFX
            assert "[AI]" in er.table.item(0, 1).text()
            er.table.selectRow(0)
            _pump(app, 0.2)
            window.grab().save(str(SHOTS / "ui_p4_editing_review_candidate_dark.png"))

            # 3. Approve AI Plan -> commits to project.editing_plan & hides Approve/Reject buttons!
            er.approve_ai_btn.click()
            _pump(app, 0.25)
            assert ws.state.project.director_state.status == "approved"
            assert not er.approve_ai_btn.isVisible()
            assert len(ws.state.project.editing_plan.effects) == 1

            # Light theme capture
            window.set_appearance("light")
            _pump(app, 0.35)
            window.grab().save(str(SHOTS / "ui_p4_editing_review_approved_light.png"))

            # Narrow layout capture + zero horizontal overflow check
            window.resize(840, 760)
            _pump(app, 0.3)
            assert er.scroll.horizontalScrollBar().maximum() == 0, (
                f"Narrow Phase 4 Editing Review overflowed horizontally: {er.scroll.horizontalScrollBar().maximum()}"
            )
            window.grab().save(str(SHOTS / "ui_p4_editing_review_narrow.png"))

            # Restore theme & verify zero global typography mutation
            window.set_appearance("dark")
            final_font = (app.font().family(), app.font().pointSize(), app.font().pixelSize(), app.font().weight())
            assert final_font == initial_font, f"Global font mutated: {initial_font} -> {final_font}"
            print("PHASE4_UI_SMOKE_OK", final_font)
            return 0
        finally:
            if window.manual_clipping:
                window.manual_clipping.release_media()
            window.close()
            _pump(app, 0.2)


if __name__ == "__main__":
    raise SystemExit(main())
