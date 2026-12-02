from dataclasses import replace
from datetime import date, time, timedelta
from pathlib import Path

import pytest

from autoclip_studio.publishing import (
    CaptionData, ClipReference, MockPublishingService, ProposedSchedule, PublishingDraft, PublishingMode,
    PublishingStatus, distribute_schedule,
)


def test_mock_service_persists_local_records_without_creating_publications(tmp_path):
    path = tmp_path / "publishing.json"
    service = MockPublishingService(path)
    service.connect_account()
    clip = ClipReference("library-clip", "First clip")
    draft = PublishingDraft(clip, CaptionData("First caption", "#example"), service.connection.pages[0])

    assert "No videos were uploaded" in service.submit([draft], PublishingMode.NOW)
    assert not path.exists()
    service.submit([draft], PublishingMode.DRAFT)
    service.submit([replace(draft, caption=CaptionData("Revised caption"))], PublishingMode.DRAFT)

    reopened = MockPublishingService(path)
    saved = [record for record in reopened.records() if not record.demonstration]
    assert len(saved) == 1
    assert saved[0].draft.caption.text == "Revised caption"
    assert saved[0].draft.clip == clip
    assert saved[0].job.status == PublishingStatus.DRAFT
    assert not reopened.connection.pages
    assert not reopened.protected_clip_ids()
    assert all(not record.public_url for record in reopened.records())
    reopened.remove(saved[0].id)
    assert all(record.demonstration for record in reopened.records())


def test_batch_schedule_validates_timezone_and_rejects_conflicts_atomically(tmp_path):
    path = tmp_path / "publishing.json"
    service = MockPublishingService(path)
    service.connect_account()
    page = service.connection.pages[0]
    start = date.today() + timedelta(days=2)
    drafts = [PublishingDraft(ClipReference(str(i), f"Clip {i}"), account=page) for i in range(10)]
    plans = distribute_schedule(drafts, start, [time(18), time(12)], "UTC")

    assert [plan.schedule.day for plan in plans] == [start + timedelta(days=i // 2) for i in range(10)]
    assert [plan.schedule.at.hour for plan in plans] == [12, 18] * 5
    colliding = replace(plans[1], schedule=plans[0].schedule)
    with pytest.raises(ValueError, match="already has a clip"):
        service.submit([plans[0], colliding], PublishingMode.SCHEDULE)
    assert not path.exists()

    service.submit(plans, PublishingMode.SCHEDULE)
    other = replace(plans[0], clip=ClipReference("another", "Another clip"))
    with pytest.raises(ValueError, match="already has a clip"):
        service.submit([other], PublishingMode.SCHEDULE)
    assert len([record for record in service.records() if not record.demonstration]) == 10

    with pytest.raises(ValueError, match="unambiguous"):
        ProposedSchedule(date(2027, 11, 7), time(1, 30), "America/New_York").instant()


def test_saved_records_remain_intact_when_data_is_unreadable(tmp_path):
    path = tmp_path / "publishing.json"
    path.write_text('{"version": 99}', encoding="utf-8")
    service = MockPublishingService(path)
    draft = PublishingDraft(ClipReference("clip", "Clip"))
    with pytest.raises(ValueError, match="kept intact"):
        service.submit([draft], PublishingMode.DRAFT)
    assert path.read_text(encoding="utf-8") == '{"version": 99}'


def test_handoff_preserves_independent_edits_and_rejects_missing_exports(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    from autoclip_studio.ui.publishing_workspace import PublishingStudio

    app = QApplication.instance() or QApplication([])
    first, second, missing = [str(tmp_path / (name + ".mp4")) for name in ("first", "second", "missing")]
    for path in (first, second):
        Path(path).touch()
    rows = {name: {"id": name, "title": name.capitalize(), "path": path, "description": name}
            for name, path in (("first", first), ("second", second), ("missing", missing))}
    monkeypatch.setattr("autoclip_studio.ui.publishing_create.probe_clip_metrics", lambda _path: (360, 640, 1024))
    service = MockPublishingService(tmp_path / "publishing.json")
    studio = PublishingStudio(service, lambda: list(rows.values()), rows.get)
    studio.handoff(list(rows.values()))
    assert studio.routes.currentWidget() is studio.landing
    assert studio.create.selected == {"first", "second"}
    assert "Missing" in studio.landing_notice.text()
    studio.open_facebook()
    studio.create.caption.setPlainText("An independent edit")
    studio.create.listing.setCurrentRow(1)
    studio.create.caption.setPlainText("Second caption")
    studio.show_tab(1)
    studio.show_landing()
    studio.handoff([rows["first"]])
    studio.open_facebook()
    assert studio.create.selected == {"first"}
    assert list(studio.create.drafts) == ["first", "second"]
    assert studio.create.caption.toPlainText() == "An independent edit"
    assert studio.create.drafts["second"].caption.text == "Second caption"
    studio.create.remove_active()
    assert Path(first).is_file()
    studio.close()
    app.processEvents()
