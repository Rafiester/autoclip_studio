"""Local publishing contracts and the Phase 1 demonstration service."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from PySide6.QtCore import QDate, QDateTime, QIODevice, QLockFile, QSaveFile, QTime, QTimeZone


@dataclass(frozen=True)
class PlatformCapabilities:
    id: str
    name: str
    workflows: tuple[str, ...]


FACEBOOK = PlatformCapabilities("facebook", "Facebook", ("Reels", "Scheduling", "Batch publishing"))


@dataclass(frozen=True)
class AccountIdentity:
    id: str
    name: str
    demonstration: bool = True


@dataclass(frozen=True)
class ConnectionState:
    pages: tuple[AccountIdentity, ...] = ()
    demonstration: bool = True


@dataclass(frozen=True)
class ClipReference:
    id: str
    title: str

    @classmethod
    def from_row(cls, row: dict) -> ClipReference:
        return cls(str(row["id"]), str(row["title"]))


@dataclass(frozen=True)
class CaptionData:
    text: str = ""
    hashtags: str = ""


class PublishingMode(StrEnum):
    NOW = "Publish Now"
    SCHEDULE = "Schedule for Later"
    DRAFT = "Save as Draft"


class PublishingStatus(StrEnum):
    DRAFT = "Draft"
    READY = "Ready"
    WAITING = "Waiting"
    UPLOADING = "Uploading"
    PROCESSING = "Processing"
    SCHEDULED = "Scheduled"
    PUBLISHING = "Publishing"
    PUBLISHED = "Published"
    FAILED = "Failed"
    CANCELLED = "Cancelled"
    UNKNOWN = "Status Unknown"


@dataclass(frozen=True)
class PublishingError:
    message: str
    retryable: bool = False


@dataclass(frozen=True)
class PublishingJobState:
    status: PublishingStatus
    progress: int | None = None
    message: str = ""
    error: PublishingError | None = None
    remote_status: str = ""


@dataclass(frozen=True)
class ProposedSchedule:
    day: date
    at: time
    timezone_id: str

    def instant(self) -> datetime:
        zone = QTimeZone(self.timezone_id.encode())
        local = QDateTime(
            QDate(self.day.year, self.day.month, self.day.day),
            QTime(self.at.hour, self.at.minute), zone, QDateTime.TransitionResolution.Reject,
        )
        if not zone.isValid() or not local.isValid():
            raise ValueError("Choose a valid, unambiguous local time in this timezone.")
        return datetime.fromtimestamp(local.toSecsSinceEpoch(), timezone.utc)

    def label(self) -> str:
        return f"{self.day:%d %b %Y}, {self.at:%H:%M} ({self.timezone_id})"

    def calendar_day(self, timezone_id: str) -> date:
        return QDateTime.fromSecsSinceEpoch(
            int(self.instant().timestamp()), QTimeZone(timezone_id.encode())
        ).date().toPython()


@dataclass(frozen=True)
class PublishingDraft:
    clip: ClipReference
    caption: CaptionData = field(default_factory=CaptionData)
    account: AccountIdentity | None = None
    schedule: ProposedSchedule | None = None


@dataclass(frozen=True)
class PublicationRecord:
    id: str
    draft: PublishingDraft
    job: PublishingJobState
    demonstration: bool = False
    published_at: str = ""
    public_url: str = ""


class PublishingService(Protocol):
    capabilities: PlatformCapabilities
    connection: ConnectionState
    preview_only: bool

    def connect_account(self) -> None: ...
    def test_connection(self) -> str: ...
    def disconnect_account(self) -> None: ...
    def records(self) -> list[PublicationRecord]: ...
    def validate(self, drafts: list[PublishingDraft], mode: PublishingMode) -> list[str]: ...
    def submit(self, drafts: list[PublishingDraft], mode: PublishingMode) -> str: ...
    def remove(self, record_id: str) -> None: ...
    def retry_preview(self, record: PublicationRecord) -> PublishingJobState: ...
    def protected_clip_ids(self) -> frozenset[str]: ...


def system_timezone_id() -> str:
    return bytes(QTimeZone.systemTimeZoneId()).decode() or "UTC"


def distribute_schedule(
    drafts: list[PublishingDraft], start: date, times: list[time], timezone_id: str,
) -> list[PublishingDraft]:
    if not times:
        raise ValueError("Choose at least one posting time.")
    times = sorted(times)
    return [
        PublishingDraft(draft.clip, draft.caption, draft.account, ProposedSchedule(
            start + timedelta(days=index // len(times)), times[index % len(times)], timezone_id,
        ))
        for index, draft in enumerate(drafts)
    ]


class MockPublishingService:
    """Stores explicitly saved local plans and supplies separately labelled sample history."""

    capabilities = FACEBOOK
    preview_only = True
    demo_pages = (
        AccountIdentity("demo-studio", "Studio Reels (Demo)"),
        AccountIdentity("demo-highlights", "Weekend Highlights (Demo)"),
    )

    def __init__(self, path: Path) -> None:
        self.path = path
        self.connection = ConnectionState()
        self._demo = self._sample_records()

    def connect_account(self) -> None:
        self.connection = ConnectionState(self.demo_pages)

    def test_connection(self) -> str:
        return ("Demo account is available for preview." if self.connection.pages
                else "Connect a demo account to test the preview state.")

    def disconnect_account(self) -> None:
        self.connection = ConnectionState()

    def _sample_records(self) -> tuple[PublicationRecord, ...]:
        today = date.today()
        page = self.demo_pages[0]
        sample_schedule = ProposedSchedule(today + timedelta(days=2), time(18), system_timezone_id())
        return (
            PublicationRecord("demo-scheduled", PublishingDraft(
                ClipReference("demo-scheduled", "Behind the scenes"), account=page, schedule=sample_schedule,
            ), PublishingJobState(PublishingStatus.SCHEDULED, message="Example of a scheduled Reel."), True),
            PublicationRecord("demo-published", PublishingDraft(
                ClipReference("demo-published", "Weekend recap"), account=page,
            ), PublishingJobState(PublishingStatus.PUBLISHED, message="Example of a completed job."),
                True, (today - timedelta(days=2)).strftime("%d %b %Y")),
            PublicationRecord("demo-failed", PublishingDraft(
                ClipReference("demo-failed", "Highlights preview"), account=page,
            ), PublishingJobState(PublishingStatus.FAILED, 65, "Example of an interrupted upload.",
                                  PublishingError("The demonstration upload was interrupted.", True),
                                  "Demo: upload interrupted"), True),
        )

    def _local_records(self) -> dict[str, PublicationRecord]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as error:
            raise ValueError("Could not read local publishing records.") from error
        try:
            if payload["version"] != 1:
                raise ValueError("Unsupported publishing data version.")
            records = {}
            for row in payload["records"]:
                draft = row["draft"]
                plan = draft["schedule"]
                record = PublicationRecord(
                    row["id"], PublishingDraft(
                        ClipReference(**draft["clip"]), CaptionData(**draft["caption"]),
                        AccountIdentity(**draft["account"]) if draft["account"] else None,
                        ProposedSchedule(date.fromisoformat(plan["day"]), time.fromisoformat(plan["at"]),
                                         plan["timezone_id"]) if plan else None,
                    ), PublishingJobState(PublishingStatus(row["job"]["status"])),
                )
                if record.job.status == PublishingStatus.SCHEDULED:
                    if not record.draft.schedule or not record.draft.account:
                        raise ValueError("Incomplete saved schedule.")
                    record.draft.schedule.instant()
                records[record.id] = record
            return records
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("Local publishing records could not be read. The file was kept intact.") from error

    def records(self) -> list[PublicationRecord]:
        return [*self._local_records().values(), *self._demo]

    def validate(self, drafts: list[PublishingDraft], mode: PublishingMode) -> list[str]:
        return self._validate(drafts, mode, self._local_records().values() if mode == PublishingMode.SCHEDULE else ())

    def _validate(self, drafts, mode, existing) -> list[str]:
        if not drafts:
            return ["Select at least one clip."]
        ready_pages = {page.id for page in self.connection.pages}
        replacing = {draft.clip.id for draft in drafts}
        if len(replacing) != len(drafts):
            return ["Each clip can appear once in a publishing review."]
        occupied = {
            (rec.draft.account.id, rec.draft.schedule.instant())
            for rec in existing if rec.job.status == PublishingStatus.SCHEDULED
            and rec.draft.clip.id not in replacing and rec.draft.account and rec.draft.schedule
        }
        now = datetime.now(timezone.utc)
        errors = []
        for draft in drafts:
            if mode == PublishingMode.DRAFT:
                continue
            if draft.account is None or draft.account.id not in ready_pages:
                errors.append("Connect a demo account and select a destination Page.")
                continue
            if mode != PublishingMode.SCHEDULE:
                continue
            if draft.schedule is None:
                errors.append(f"{draft.clip.title}: choose a date and time.")
                continue
            try:
                instant = draft.schedule.instant()
            except ValueError as error:
                errors.append(f"{draft.clip.title}: {error}")
                continue
            slot = draft.account.id, instant
            if instant <= now:
                errors.append(f"{draft.clip.title}: choose a time in the future.")
            if slot in occupied:
                errors.append(f"{draft.clip.title}: this Page already has a clip at that time.")
            occupied.add(slot)
        return list(dict.fromkeys(errors))

    def _write(self, records: dict[str, PublicationRecord]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        file = QSaveFile(str(self.path))
        payload = json.dumps({"version": 1, "records": [asdict(row) for row in records.values()]},
                             default=str, ensure_ascii=False, indent=2).encode()
        if not file.open(QIODevice.OpenModeFlag.WriteOnly) or file.write(payload) != len(payload) or not file.commit():
            raise OSError("Could not save local publishing records.")

    def submit(self, drafts: list[PublishingDraft], mode: PublishingMode) -> str:
        if mode == PublishingMode.NOW:
            if errors := self.validate(drafts, mode):
                raise ValueError("\n".join(errors))
            return "Publishing preview complete. No videos were uploaded or published."
        lock = QLockFile(str(self.path) + ".lock")
        if not lock.tryLock(250):
            raise OSError("Local publishing records are busy. Try again.")
        try:
            records = self._local_records()
            if errors := self._validate(drafts, mode, records.values()):
                raise ValueError("\n".join(errors))
            status = PublishingStatus.DRAFT if mode == PublishingMode.DRAFT else PublishingStatus.SCHEDULED
            for draft in drafts:
                records[draft.clip.id] = PublicationRecord(draft.clip.id, draft, PublishingJobState(status))
            self._write(records)
        finally:
            lock.unlock()
        return ("Drafts saved locally." if mode == PublishingMode.DRAFT
                else "Schedule saved on this device for preview.")

    def remove(self, record_id: str) -> None:
        lock = QLockFile(str(self.path) + ".lock")
        if not lock.tryLock(250):
            raise OSError("Local publishing records are busy. Try again.")
        try:
            records = self._local_records()
            if records.pop(record_id, None) is not None:
                self._write(records)
        finally:
            lock.unlock()

    def retry_preview(self, record: PublicationRecord) -> PublishingJobState:
        if not record.demonstration or not record.job.error or not record.job.error.retryable:
            raise ValueError("Retry preview is unavailable for this record.")
        return PublishingJobState(PublishingStatus.READY, 0, "Retry preview prepared.",
                                  remote_status="Demo: waiting for a future publishing service")

    def protected_clip_ids(self) -> frozenset[str]:
        """Future services report queued or in-flight library IDs that require storage protection."""
        return frozenset()
