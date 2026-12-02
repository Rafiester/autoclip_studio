"""Publishing contracts, local schedule utilities, Phase 1 mock service, and Phase 2 Facebook Reels engine."""
from __future__ import annotations

import json
import threading
import time as time_mod
import uuid
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any, Callable, Protocol

from PySide6.QtCore import QDate, QDateTime, QIODevice, QLockFile, QObject, QSaveFile, QTime, QTimeZone, Signal

from .diagnostics import LOG
from .facebook_api import (
    CredentialStorageError,
    FACEBOOK_GRAPH_API_VERSION,
    FacebookApiError,
    FacebookCredentialStore,
    FacebookPageVerification,
    FacebookReelsClient,
    MediaValidationResult,
    REEL_SCHEDULE_MAX_HORIZON_SECONDS,
    REEL_SCHEDULE_MIN_LEAD_SECONDS,
    RemoteVideoStatus,
    redact_secrets,
    validate_reel_media,
)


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
    tasks: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()
    verified_at: str = ""


@dataclass(frozen=True)
class ConnectionState:
    pages: tuple[AccountIdentity, ...] = ()
    demonstration: bool = True
    status_message: str = ""
    diagnostics: tuple[str, ...] = ()
    error: str = ""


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

    def combined_description(self) -> str:
        parts = [part.strip() for part in (self.text, self.hashtags) if part and part.strip()]
        return "\n\n".join(parts)


class PublishingMode(StrEnum):
    NOW = "Publish Now"
    SCHEDULE = "Schedule for Later"
    DRAFT = "Save as Draft"


class PublishingStatus(StrEnum):
    DRAFT = "Draft"
    READY = "Ready"
    WAITING = "Waiting"
    UPLOADING = "Uploading"
    UPLOADED = "Uploaded"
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
    technical_detail: str = ""
    auth_required: bool = False
    rate_limited: bool = False


@dataclass(frozen=True)
class PublishingJobState:
    status: PublishingStatus
    progress: int | None = None
    message: str = ""
    error: PublishingError | None = None
    remote_status: str = ""
    bytes_uploaded: int = 0
    total_bytes: int = 0
    speed_bps: float = 0.0
    operation: str = ""
    attempts: int = 0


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
    platform: str = "facebook"
    mode: str = PublishingMode.DRAFT.value
    local_media_path: str = ""
    remote_video_id: str = ""
    remote_post_id: str = ""
    remote_scheduled: bool = False
    created_at: str = ""
    updated_at: str = ""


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


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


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
    """Phase 1 isolated development/testing service: stores local plans and supplies labelled samples."""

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
        return frozenset()


# ---------------------------------------------------------------------------
# Phase 2 Production Engine: FacebookPublishingService
# ---------------------------------------------------------------------------

_ACTIVE_QUEUE_STATES = frozenset({
    PublishingStatus.WAITING,
    PublishingStatus.UPLOADING,
    PublishingStatus.UPLOADED,
    PublishingStatus.PROCESSING,
    PublishingStatus.PUBLISHING,
})

_FORBIDDEN_RECORD_KEYS = frozenset({
    "access_token", "token", "api_key", "password", "secret", "authorization",
})


def _strip_forbidden_keys(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            str(k): _strip_forbidden_keys(v)
            for k, v in obj.items()
            if str(k).lower() not in _FORBIDDEN_RECORD_KEYS
        }
    if isinstance(obj, list):
        return [_strip_forbidden_keys(v) for v in obj]
    return obj


def _serialize_account(account: AccountIdentity | None) -> dict[str, Any] | None:
    if account is None:
        return None
    return {
        "id": account.id,
        "name": account.name,
        "demonstration": False,
        "tasks": list(account.tasks),
        "permissions": list(account.permissions),
        "verified_at": account.verified_at,
    }


def _deserialize_account(raw: Any) -> AccountIdentity | None:
    if not isinstance(raw, dict):
        return None
    if raw.get("demonstration"):
        return None
    pid = str(raw.get("id") or "").strip()
    name = str(raw.get("name") or "").strip()
    if not pid or not name:
        return None
    return AccountIdentity(
        id=pid,
        name=name,
        demonstration=False,
        tasks=tuple(str(t) for t in (raw.get("tasks") or ()) if str(t).strip()),
        permissions=tuple(str(p) for p in (raw.get("permissions") or ()) if str(p).strip()),
        verified_at=str(raw.get("verified_at") or ""),
    )


def _serialize_record(rec: PublicationRecord) -> dict[str, Any]:
    plan = rec.draft.schedule
    err = rec.job.error
    return _strip_forbidden_keys({
        "id": rec.id,
        "platform": rec.platform or "facebook",
        "mode": rec.mode or PublishingMode.DRAFT.value,
        "local_media_path": rec.local_media_path,
        "remote_video_id": rec.remote_video_id,
        "remote_post_id": rec.remote_post_id,
        "remote_scheduled": bool(rec.remote_scheduled),
        "published_at": rec.published_at,
        "public_url": rec.public_url,
        "created_at": rec.created_at,
        "updated_at": rec.updated_at,
        "draft": {
            "clip": {"id": rec.draft.clip.id, "title": rec.draft.clip.title},
            "caption": {"text": rec.draft.caption.text, "hashtags": rec.draft.caption.hashtags},
            "account": _serialize_account(rec.draft.account),
            "schedule": (
                {"day": plan.day.isoformat(), "at": plan.at.isoformat(), "timezone_id": plan.timezone_id}
                if plan else None
            ),
        },
        "job": {
            "status": str(rec.job.status),
            "progress": rec.job.progress,
            "message": redact_secrets(rec.job.message),
            "remote_status": redact_secrets(rec.job.remote_status),
            "bytes_uploaded": int(rec.job.bytes_uploaded or 0),
            "total_bytes": int(rec.job.total_bytes or 0),
            "speed_bps": float(rec.job.speed_bps or 0.0),
            "operation": redact_secrets(rec.job.operation),
            "attempts": int(rec.job.attempts or 0),
            "error": (
                {
                    "message": redact_secrets(err.message),
                    "retryable": bool(err.retryable),
                    "technical_detail": redact_secrets(err.technical_detail),
                    "auth_required": bool(err.auth_required),
                    "rate_limited": bool(err.rate_limited),
                }
                if err else None
            ),
        },
    })


def _deserialize_record(row: dict[str, Any]) -> PublicationRecord | None:
    if row.get("demonstration"):
        return None
    draft_raw = row["draft"]
    clip_raw = draft_raw["clip"]
    caption_raw = draft_raw.get("caption") or {}
    plan_raw = draft_raw.get("schedule")
    job_raw = row["job"]
    err_raw = job_raw.get("error")

    account = _deserialize_account(draft_raw.get("account"))
    schedule = (
        ProposedSchedule(
            date.fromisoformat(plan_raw["day"]),
            time.fromisoformat(plan_raw["at"]),
            str(plan_raw["timezone_id"]),
        )
        if isinstance(plan_raw, dict)
        else None
    )
    error = (
        PublishingError(
            message=str(err_raw.get("message") or ""),
            retryable=bool(err_raw.get("retryable", False)),
            technical_detail=str(err_raw.get("technical_detail") or ""),
            auth_required=bool(err_raw.get("auth_required", False)),
            rate_limited=bool(err_raw.get("rate_limited", False)),
        )
        if isinstance(err_raw, dict)
        else None
    )
    job = PublishingJobState(
        status=PublishingStatus(job_raw["status"]),
        progress=job_raw.get("progress"),
        message=str(job_raw.get("message") or ""),
        error=error,
        remote_status=str(job_raw.get("remote_status") or ""),
        bytes_uploaded=int(job_raw.get("bytes_uploaded") or 0),
        total_bytes=int(job_raw.get("total_bytes") or 0),
        speed_bps=float(job_raw.get("speed_bps") or 0.0),
        operation=str(job_raw.get("operation") or ""),
        attempts=int(job_raw.get("attempts") or 0),
    )
    return PublicationRecord(
        id=str(row["id"]),
        draft=PublishingDraft(
            clip=ClipReference(str(clip_raw["id"]), str(clip_raw["title"])),
            caption=CaptionData(str(caption_raw.get("text") or ""), str(caption_raw.get("hashtags") or "")),
            account=account,
            schedule=schedule,
        ),
        job=job,
        demonstration=False,
        published_at=str(row.get("published_at") or ""),
        public_url=str(row.get("public_url") or ""),
        platform=str(row.get("platform") or "facebook"),
        mode=str(row.get("mode") or PublishingMode.DRAFT.value),
        local_media_path=str(row.get("local_media_path") or ""),
        remote_video_id=str(row.get("remote_video_id") or ""),
        remote_post_id=str(row.get("remote_post_id") or ""),
        remote_scheduled=bool(row.get("remote_scheduled", False)),
        created_at=str(row.get("created_at") or ""),
        updated_at=str(row.get("updated_at") or ""),
    )


class FacebookPublishingService(QObject):
    """Production Phase 2 Facebook Reels publishing engine with durable queue, secure credentials, and reconciliation."""

    records_changed = Signal()
    connection_changed = Signal()
    job_updated = Signal(str)

    capabilities = FACEBOOK
    preview_only = False
    STORE_VERSION = 2

    def __init__(
        self,
        path: Path,
        *,
        resolve_clip: Callable[[str], dict | None] | None = None,
        client: FacebookReelsClient | None = None,
        credentials: FacebookCredentialStore | None = None,
        media_validator: Callable[[Path | str], MediaValidationResult] = validate_reel_media,
        poll_interval_seconds: float = 2.0,
        max_poll_attempts: int = 12,
    ) -> None:
        super().__init__()
        self.path = path
        self._resolve_clip = resolve_clip or (lambda _cid: None)
        self._client = client or FacebookReelsClient()
        self._credentials = credentials or FacebookCredentialStore()
        self._validate_media_fn = media_validator
        self._poll_interval = max(0.01, float(poll_interval_seconds))
        self._max_poll_attempts = max(1, int(max_poll_attempts))

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._cancel_events: dict[str, threading.Event] = {}
        self._active_job_id: str = ""
        self._worker_thread: threading.Thread | None = None

        self.connection = ConnectionState(demonstration=False, status_message="Not connected")
        self._records: dict[str, PublicationRecord] = {}
        self._load_state_and_recover()

    # ------------------------------------------------------------------
    # Persistence (atomic QSaveFile + QLockFile, strictly secret-free)
    # ------------------------------------------------------------------

    def _load_state_and_recover(self) -> None:
        with self._lock:
            try:
                raw_text = self.path.read_text(encoding="utf-8")
            except FileNotFoundError:
                return
            except OSError as exc:
                LOG.warning("Could not read publishing store %s: %s", self.path, exc)
                return

            try:
                payload = json.loads(raw_text)
                version = int(payload.get("version", 0))
                if version not in {1, self.STORE_VERSION}:
                    LOG.warning("Unsupported publishing store version %s; leaving file intact", version)
                    return
                raw_records = payload.get("records") or []
                loaded: dict[str, PublicationRecord] = {}
                recovered_any = False
                for row in raw_records:
                    if not isinstance(row, dict):
                        continue
                    rec = _deserialize_record(row)
                    if rec is None:
                        continue
                    # Phase 1 local schedules had no remote upload; keep them as local draft schedules.
                    if version == 1 and rec.job.status == PublishingStatus.SCHEDULED and not rec.remote_video_id:
                        rec = replace(
                            rec,
                            remote_scheduled=False,
                            job=replace(
                                rec.job,
                                status=PublishingStatus.DRAFT,
                                message="Imported local schedule draft. Review before uploading to Facebook.",
                            ),
                        )
                        recovered_any = True
                    # Restart recovery for interrupted in-flight jobs.
                    elif rec.job.status in _ACTIVE_QUEUE_STATES:
                        if rec.remote_video_id:
                            rec = replace(
                                rec,
                                updated_at=_utc_now_iso(),
                                job=replace(
                                    rec.job,
                                    status=PublishingStatus.UNKNOWN,
                                    operation="Verification required",
                                    message="Application restarted while publishing was in progress. Refresh status before retrying.",
                                    error=PublishingError(
                                        "Publication status could not be verified after restart. Refresh status to check Facebook.",
                                        retryable=True,
                                    ),
                                ),
                            )
                        else:
                            rec = replace(
                                rec,
                                updated_at=_utc_now_iso(),
                                job=replace(
                                    rec.job,
                                    status=PublishingStatus.FAILED,
                                    operation="Interrupted",
                                    message="Upload was interrupted before starting on Facebook.",
                                    error=PublishingError(
                                        "Upload interrupted before reaching Facebook. You can safely retry.",
                                        retryable=True,
                                    ),
                                ),
                            )
                        recovered_any = True
                    loaded[rec.id] = rec
                self._records = loaded

                # Restore connected Page metadata (tokens remain solely in OS credential store).
                pages: list[AccountIdentity] = []
                for raw_page in (payload.get("accounts") or ()):
                    acct = _deserialize_account(raw_page)
                    if acct is not None:
                        pages.append(acct)
                if pages:
                    self.connection = ConnectionState(
                        pages=tuple(pages),
                        demonstration=False,
                        status_message=f"Connected to {pages[0].name} ({len(pages)} {'Page' if len(pages) == 1 else 'Pages'})",
                        diagnostics=tuple(str(d) for d in (payload.get("account_diagnostics") or ())),
                    )
                if recovered_any:
                    try:
                        self._persist_locked()
                    except OSError as exc:
                        LOG.warning("Could not persist recovered publishing state: %s", exc)
            except (KeyError, TypeError, ValueError) as exc:
                LOG.warning("Corrupt publishing store %s kept intact: %s", self.path, exc)

    def _persist_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(self.path) + ".lock")
        if not lock.tryLock(500):
            raise OSError("Local publishing records are busy. Try again.")
        try:
            payload = _strip_forbidden_keys({
                "version": self.STORE_VERSION,
                "api_version": self._client.api_version,
                "accounts": [_serialize_account(p) for p in self.connection.pages if not p.demonstration],
                "account_diagnostics": list(self.connection.diagnostics),
                "records": [_serialize_record(r) for r in self._records.values() if not r.demonstration],
            })
            data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            saver = QSaveFile(str(self.path))
            if (
                not saver.open(QIODevice.OpenModeFlag.WriteOnly)
                or saver.write(data) != len(data)
                or not saver.commit()
            ):
                raise OSError("Could not save local publishing records.")
        finally:
            lock.unlock()

    def _emit_records_changed(self) -> None:
        try:
            self.records_changed.emit()
        except RuntimeError:
            pass

    def _emit_job_updated(self, record_id: str) -> None:
        try:
            self.job_updated.emit(record_id)
            self.records_changed.emit()
        except RuntimeError:
            pass

    # ------------------------------------------------------------------
    # Account Connection & Secure Credentials
    # ------------------------------------------------------------------

    def connect_account(self) -> None:
        raise ValueError("Provide a Facebook Page ID and Page Access Token to connect an account.")

    def connect_account_credentials(self, page_id: str, access_token: str) -> FacebookPageVerification:
        """Verify actual Page identity & permissions via Graph API, then store token securely in OS Keychain."""
        verification = self._client.verify_page_connection(page_id, access_token)
        # Store token only AFTER live verification succeeds; never store plaintext on failure.
        self._credentials.save_token(verification.primary_page.id, access_token)
        # If multiple Pages were discovered using the same authorized token, store reference under primary ID
        # and also under discovered Page IDs only if explicitly returned by /me/accounts.
        for page in verification.discovered_pages:
            if page.id != verification.primary_page.id:
                self._credentials.save_token(page.id, access_token)

        now_iso = _utc_now_iso()
        identities = tuple(
            AccountIdentity(
                id=p.id,
                name=p.name,
                demonstration=False,
                tasks=p.tasks,
                permissions=p.permissions,
                verified_at=now_iso,
            )
            for p in verification.discovered_pages
        )
        primary = verification.primary_page
        status_msg = f"Connected to {primary.name} (ID: {primary.id})"
        if not primary.can_publish:
            status_msg += " — publishing permission missing"

        with self._lock:
            self.connection = ConnectionState(
                pages=identities,
                demonstration=False,
                status_message=status_msg,
                diagnostics=verification.diagnostics,
                error="" if primary.can_publish else "Publishing permission is missing for this Facebook Page.",
            )
            self._persist_locked()
        try:
            self.connection_changed.emit()
        except RuntimeError:
            pass
        return verification

    def test_connection(self, page_id: str | None = None) -> str:
        """Re-verify stored Page token and actual Page identity against Graph API."""
        with self._lock:
            pages = self.connection.pages
        if not pages:
            return "Connect a Facebook Page with a Page Access Token first."
        target = next((p for p in pages if p.id == page_id), pages[0]) if page_id else pages[0]
        token = self._credentials.get_token(target.id)
        if not token:
            with self._lock:
                self.connection = replace(
                    self.connection,
                    error="Stored Facebook access token was not found. Reconnect your Facebook Page.",
                    status_message="Reconnect required",
                )
            try:
                self.connection_changed.emit()
            except RuntimeError:
                pass
            return "Reconnect your Facebook Page. No stored access token was found in secure storage."

        try:
            verification = self._client.verify_page_connection(target.id, token)
        except FacebookApiError as exc:
            with self._lock:
                self.connection = replace(
                    self.connection,
                    error=exc.user_message,
                    status_message="Connection check failed",
                )
            try:
                self.connection_changed.emit()
            except RuntimeError:
                pass
            return exc.user_message

        primary = verification.primary_page
        now_iso = _utc_now_iso()
        updated_pages = tuple(
            AccountIdentity(
                id=p.id,
                name=p.name,
                demonstration=False,
                tasks=p.tasks,
                permissions=p.permissions,
                verified_at=now_iso,
            )
            for p in verification.discovered_pages
        )
        msg = (
            f"Verified {primary.name} (ID: {primary.id}) via Graph API {self._client.api_version}."
            if primary.can_publish
            else f"Connected to {primary.name}, but publishing permission is missing."
        )
        with self._lock:
            self.connection = ConnectionState(
                pages=updated_pages,
                demonstration=False,
                status_message=msg,
                diagnostics=verification.diagnostics,
                error="" if primary.can_publish else "Publishing permission is missing.",
            )
            self._persist_locked()
        try:
            self.connection_changed.emit()
        except RuntimeError:
            pass
        return msg

    def disconnect_account(self, page_id: str | None = None) -> None:
        """Remove stored credentials from OS Keychain and clear connected Page state without deleting Facebook posts."""
        with self._lock:
            target_pages = [p for p in self.connection.pages if not page_id or p.id == page_id]
            remaining = tuple(p for p in self.connection.pages if page_id and p.id != page_id)
        for page in target_pages:
            self._credentials.delete_token(page.id)
        with self._lock:
            self.connection = ConnectionState(
                pages=remaining,
                demonstration=False,
                status_message=(
                    f"Connected to {remaining[0].name}" if remaining else "Disconnected"
                ),
                diagnostics=(),
                error="",
            )
            self._persist_locked()
        try:
            self.connection_changed.emit()
        except RuntimeError:
            pass

    # ------------------------------------------------------------------
    # Media, Validation & Records
    # ------------------------------------------------------------------

    def validate_media(self, clip_id: str) -> MediaValidationResult:
        row = self._resolve_clip(clip_id)
        if not row or not str(row.get("path") or "").strip():
            return MediaValidationResult(False, ("Selected clip is no longer available.",))
        return self._validate_media_fn(Path(str(row["path"])))

    def records(self) -> list[PublicationRecord]:
        with self._lock:
            return list(self._records.values())

    def get_record(self, record_id: str) -> PublicationRecord | None:
        with self._lock:
            return self._records.get(record_id)

    def validate(self, drafts: list[PublishingDraft], mode: PublishingMode) -> list[str]:
        if not drafts:
            return ["Select at least one clip."]
        clip_ids = [d.clip.id for d in drafts]
        if len(set(clip_ids)) != len(clip_ids):
            return ["Each clip can appear once in a publishing review."]

        with self._lock:
            ready_pages = {p.id: p for p in self.connection.pages if not p.demonstration}
            existing = list(self._records.values())

        replacing = set(clip_ids)
        occupied: set[tuple[str, datetime]] = set()
        for rec in existing:
            if (
                rec.job.status in {PublishingStatus.SCHEDULED, PublishingStatus.WAITING, PublishingStatus.UPLOADING}
                and rec.draft.clip.id not in replacing
                and rec.draft.account
                and rec.draft.schedule
            ):
                try:
                    occupied.add((rec.draft.account.id, rec.draft.schedule.instant()))
                except ValueError:
                    pass

        now = datetime.now(timezone.utc)
        min_time = now + timedelta(seconds=REEL_SCHEDULE_MIN_LEAD_SECONDS)
        max_time = now + timedelta(seconds=REEL_SCHEDULE_MAX_HORIZON_SECONDS)
        errors: list[str] = []

        for draft in drafts:
            if mode == PublishingMode.DRAFT:
                continue
            if draft.account is None or draft.account.id not in ready_pages:
                errors.append("Connect an authorized Facebook Page and select a destination Page.")
                continue
            page = ready_pages[draft.account.id]
            if page.tasks and not ({"CREATE_CONTENT", "MANAGE"} & set(page.tasks)):
                errors.append(f"{page.name}: Publishing permission (CREATE_CONTENT) is missing.")
                continue

            media_check = self.validate_media(draft.clip.id)
            if not media_check.valid:
                for msg in media_check.errors:
                    errors.append(f"{draft.clip.title}: {msg}")

            if mode == PublishingMode.SCHEDULE:
                if draft.schedule is None:
                    errors.append(f"{draft.clip.title}: choose a date and time.")
                    continue
                try:
                    instant = draft.schedule.instant()
                except ValueError as exc:
                    errors.append(f"{draft.clip.title}: {exc}")
                    continue
                if instant <= now:
                    errors.append(f"{draft.clip.title}: choose a time in the future.")
                elif instant < min_time:
                    errors.append(
                        f"{draft.clip.title}: Facebook Reels must be scheduled at least 10 minutes in advance."
                    )
                elif instant > max_time:
                    errors.append(
                        f"{draft.clip.title}: Facebook Reels can be scheduled at most 29 days in advance."
                    )
                slot = (draft.account.id, instant)
                if slot in occupied:
                    errors.append(f"{draft.clip.title}: this Page already has a clip at that time.")
                occupied.add(slot)

        return list(dict.fromkeys(errors))

    def _find_editable_record_id_locked(self, clip_id: str) -> str | None:
        """Find an existing non-terminal draft/failed record for clip_id to update without overwriting published history."""
        for rec in self._records.values():
            if rec.draft.clip.id == clip_id and rec.job.status in {
                PublishingStatus.DRAFT,
                PublishingStatus.READY,
                PublishingStatus.FAILED,
                PublishingStatus.CANCELLED,
            } and not rec.remote_video_id:
                return rec.id
            if rec.draft.clip.id == clip_id and rec.job.status == PublishingStatus.SCHEDULED and not rec.remote_scheduled:
                return rec.id
        return None

    def submit(self, drafts: list[PublishingDraft], mode: PublishingMode) -> str:
        """Save durable drafts or enqueue authorized publishing/scheduling jobs on the background queue."""
        errors = self.validate(drafts, mode)
        if errors:
            raise ValueError("\n".join(errors))

        now_iso = _utc_now_iso()
        enqueued_ids: list[str] = []

        with self._lock:
            for draft in drafts:
                row = self._resolve_clip(draft.clip.id) or {}
                media_path = str(row.get("path") or "")
                existing_id = self._find_editable_record_id_locked(draft.clip.id)
                rec_id = existing_id or f"fb-{uuid.uuid4().hex[:12]}"
                prev = self._records.get(rec_id)
                created_at = prev.created_at if (prev and prev.created_at) else now_iso

                if mode == PublishingMode.DRAFT:
                    job = PublishingJobState(
                        status=PublishingStatus.DRAFT,
                        message="Saved locally. Review and confirm when ready to upload.",
                        operation="Local draft",
                    )
                    self._records[rec_id] = PublicationRecord(
                        id=rec_id,
                        draft=draft,
                        job=job,
                        demonstration=False,
                        platform="facebook",
                        mode=mode.value,
                        local_media_path=media_path,
                        remote_scheduled=False,
                        created_at=created_at,
                        updated_at=now_iso,
                    )
                else:
                    op_label = "Queued for remote scheduling" if mode == PublishingMode.SCHEDULE else "Queued for upload"
                    job = PublishingJobState(
                        status=PublishingStatus.WAITING,
                        progress=0,
                        message=op_label,
                        operation="Waiting for upload",
                        attempts=(prev.job.attempts if prev else 0),
                    )
                    self._records[rec_id] = PublicationRecord(
                        id=rec_id,
                        draft=draft,
                        job=job,
                        demonstration=False,
                        platform="facebook",
                        mode=mode.value,
                        local_media_path=media_path,
                        remote_scheduled=False,
                        created_at=created_at,
                        updated_at=now_iso,
                    )
                    enqueued_ids.append(rec_id)
            self._persist_locked()

        self._emit_records_changed()
        if enqueued_ids:
            self._ensure_worker_running()
            count = len(enqueued_ids)
            noun = "Reel" if count == 1 else "Reels"
            if mode == PublishingMode.SCHEDULE:
                return f"Queued {count} {noun} for upload and remote Facebook scheduling."
            return f"Queued {count} {noun} for upload and publication to Facebook."
        return "Drafts saved locally."

    def remove(self, record_id: str) -> None:
        with self._lock:
            rec = self._records.get(record_id)
            if rec is None:
                return
            if rec.job.status in {PublishingStatus.UPLOADING, PublishingStatus.PUBLISHING}:
                raise ValueError("Cancel the active upload before removing this record.")
            self._records.pop(record_id, None)
            self._persist_locked()
        self._emit_records_changed()

    def retry_preview(self, record: PublicationRecord) -> PublishingJobState:
        """Compatibility shim for Phase 1 protocol: delegates to real safe retry_record."""
        updated = self.retry_record(record.id)
        return updated.job

    def retry_record(self, record_id: str) -> PublicationRecord:
        """Safely retry an eligible failed/cancelled/unknown record without duplicating published Reels."""
        with self._lock:
            rec = self._records.get(record_id)
            if rec is None:
                raise ValueError("Publishing record was not found.")
            if rec.job.status == PublishingStatus.PUBLISHED:
                raise ValueError("This Reel is already published and will not be published again.")
            if rec.job.status == PublishingStatus.SCHEDULED and rec.remote_scheduled:
                raise ValueError("This Reel is already scheduled on Facebook.")
            if rec.job.status in _ACTIVE_QUEUE_STATES:
                raise ValueError("This publishing job is already active.")
            if rec.job.status == PublishingStatus.FAILED and rec.job.error and not rec.job.error.retryable and not rec.job.error.auth_required:
                raise ValueError("This failure is not automatically retryable. Fix the issue in Create first.")

            # If a remote video ID exists, worker will reconcile BEFORE doing anything else.
            op_msg = (
                "Reconciling remote Facebook status before resuming…"
                if rec.remote_video_id
                else "Queued for retry"
            )
            updated = replace(
                rec,
                updated_at=_utc_now_iso(),
                job=replace(
                    rec.job,
                    status=PublishingStatus.WAITING,
                    message=op_msg,
                    operation="Queued for retry",
                    error=None,
                ),
            )
            self._records[record_id] = updated
            self._persist_locked()

        self._emit_job_updated(record_id)
        self._ensure_worker_running()
        return updated

    def cancel_record(self, record_id: str) -> None:
        with self._lock:
            rec = self._records.get(record_id)
            if rec is None:
                return
            if rec.job.status == PublishingStatus.WAITING:
                self._records[record_id] = replace(
                    rec,
                    updated_at=_utc_now_iso(),
                    job=replace(
                        rec.job,
                        status=PublishingStatus.CANCELLED,
                        message="Cancelled before upload started.",
                        operation="Cancelled",
                        error=PublishingError("Upload cancelled by user.", retryable=True),
                    ),
                )
                self._persist_locked()
                self._emit_job_updated(record_id)
                return
            cancel_ev = self._cancel_events.get(record_id)
            if cancel_ev is not None:
                cancel_ev.set()

    def reconcile_record(self, record_id: str, *, synchronous: bool = False) -> PublicationRecord:
        """Query Facebook Graph API for the verified remote state of a persisted video_id."""
        with self._lock:
            rec = self._records.get(record_id)
        if rec is None:
            raise ValueError("Publishing record was not found.")
        if not rec.remote_video_id:
            raise ValueError("This record has no remote Facebook video session to refresh.")
        if not rec.draft.account:
            raise ValueError("Destination Facebook Page is missing.")

        if not synchronous:
            threading.Thread(
                target=self._reconcile_bg_safe,
                args=(record_id,),
                name=f"fb-reconcile-{record_id}",
                daemon=True,
            ).start()
            return rec

        token = self._credentials.get_token(rec.draft.account.id)
        if not token:
            raise FacebookApiError(
                "Reconnect your Facebook Page. Stored access token is missing.",
                auth_error=True,
            )
        remote = self._client.get_video_status(rec.remote_video_id, token)
        return self._apply_remote_status(record_id, remote)

    def _reconcile_bg_safe(self, record_id: str) -> None:
        try:
            self.reconcile_record(record_id, synchronous=True)
        except Exception as exc:
            LOG.warning("Status reconciliation failed for %s: %s", record_id, redact_secrets(str(exc)))
            with self._lock:
                rec = self._records.get(record_id)
                if rec is not None:
                    msg = exc.user_message if isinstance(exc, FacebookApiError) else "Publication status could not be verified."
                    detail = exc.technical_detail if isinstance(exc, FacebookApiError) else redact_secrets(str(exc))
                    self._records[record_id] = replace(
                        rec,
                        updated_at=_utc_now_iso(),
                        job=replace(
                            rec.job,
                            status=PublishingStatus.UNKNOWN,
                            message=msg,
                            error=PublishingError(
                                msg,
                                retryable=True,
                                technical_detail=detail,
                                auth_required=bool(getattr(exc, "auth_error", False)),
                            ),
                        ),
                    )
                    try:
                        self._persist_locked()
                    except OSError:
                        pass
            self._emit_job_updated(record_id)

    # ------------------------------------------------------------------
    # Storage & Cache Protection
    # ------------------------------------------------------------------

    def protected_clip_ids(self) -> frozenset[str]:
        """Return clip IDs still needed locally by drafts, active uploads, unconfirmed schedules, or retryable jobs."""
        protected: set[str] = set()
        with self._lock:
            for rec in self._records.values():
                if rec.demonstration:
                    continue
                st = rec.job.status
                if st in {
                    PublishingStatus.DRAFT,
                    PublishingStatus.READY,
                    PublishingStatus.WAITING,
                    PublishingStatus.UPLOADING,
                    PublishingStatus.UPLOADED,
                    PublishingStatus.PROCESSING,
                    PublishingStatus.PUBLISHING,
                    PublishingStatus.UNKNOWN,
                }:
                    protected.add(rec.draft.clip.id)
                elif st == PublishingStatus.SCHEDULED and not rec.remote_scheduled:
                    protected.add(rec.draft.clip.id)
                elif st == PublishingStatus.FAILED and rec.job.error and rec.job.error.retryable:
                    protected.add(rec.draft.clip.id)
        return frozenset(protected)

    def has_active_uploads(self) -> bool:
        with self._lock:
            return bool(self._active_job_id) or any(
                rec.job.status in _ACTIVE_QUEUE_STATES for rec in self._records.values()
            )

    def shutdown(self, timeout_s: float = 3.0) -> None:
        self._stop_event.set()
        with self._lock:
            for ev in self._cancel_events.values():
                ev.set()
            worker = self._worker_thread
        self._wake_event.set()
        if worker is not None and worker.is_alive():
            worker.join(timeout=timeout_s)

    # ------------------------------------------------------------------
    # Sequential Background Queue Worker
    # ------------------------------------------------------------------

    def _ensure_worker_running(self) -> None:
        with self._lock:
            if self._worker_thread is not None and self._worker_thread.is_alive():
                self._wake_event.set()
                return
            self._stop_event.clear()
            self._wake_event.set()
            self._worker_thread = threading.Thread(
                target=self._worker_loop,
                name="facebook-publishing-queue",
                daemon=True,
            )
            self._worker_thread.start()

    def _next_waiting_record_id(self) -> str | None:
        with self._lock:
            for rec in self._records.values():
                if rec.job.status == PublishingStatus.WAITING:
                    return rec.id
            return None

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            rec_id = self._next_waiting_record_id()
            if rec_id is None:
                # Stop polling / worker thread cleanly when no active jobs remain.
                with self._lock:
                    self._active_job_id = ""
                return
            cancel_ev = threading.Event()
            with self._lock:
                self._active_job_id = rec_id
                self._cancel_events[rec_id] = cancel_ev
            try:
                self._process_job(rec_id, cancel_ev)
            except Exception as exc:
                LOG.exception("Unexpected publishing worker error for %s", rec_id)
                self._mark_failed(
                    rec_id,
                    "Publishing failed unexpectedly. Expand technical details for more information.",
                    technical_detail=redact_secrets(str(exc)),
                    retryable=True,
                )
            finally:
                with self._lock:
                    self._cancel_events.pop(rec_id, None)
                    if self._active_job_id == rec_id:
                        self._active_job_id = ""

    def _update_record(self, record_id: str, updater: Callable[[PublicationRecord], PublicationRecord]) -> PublicationRecord | None:
        with self._lock:
            rec = self._records.get(record_id)
            if rec is None:
                return None
            updated = updater(rec)
            self._records[record_id] = updated
            try:
                self._persist_locked()
            except OSError as exc:
                LOG.warning("Failed to persist publishing record %s: %s", record_id, exc)
        self._emit_job_updated(record_id)
        return updated

    def _mark_failed(
        self,
        record_id: str,
        user_message: str,
        *,
        technical_detail: str = "",
        retryable: bool = False,
        auth_required: bool = False,
        rate_limited: bool = False,
        status: PublishingStatus = PublishingStatus.FAILED,
    ) -> None:
        self._update_record(
            record_id,
            lambda rec: replace(
                rec,
                updated_at=_utc_now_iso(),
                job=replace(
                    rec.job,
                    status=status,
                    message=user_message,
                    operation="Attention needed" if status == PublishingStatus.FAILED else "Verification needed",
                    speed_bps=0.0,
                    error=PublishingError(
                        message=user_message,
                        retryable=retryable,
                        technical_detail=redact_secrets(technical_detail),
                        auth_required=auth_required,
                        rate_limited=rate_limited,
                    ),
                ),
            ),
        )

    def _apply_remote_status(self, record_id: str, remote: RemoteVideoStatus) -> PublicationRecord:
        """Map verified Graph API video status into durable PublicationRecord state."""
        def _apply(rec: PublicationRecord) -> PublicationRecord:
            now_iso = _utc_now_iso()
            wants_schedule = rec.mode == PublishingMode.SCHEDULE.value
            pub_state = remote.publish_status or remote.publishing_status
            proc_state = remote.processing_status
            vid_state = remote.video_status

            if remote.error_message or proc_state == "error" or remote.uploading_status == "error" or pub_state == "error":
                msg = remote.error_message or "Facebook could not process the uploaded video."
                return replace(
                    rec,
                    updated_at=now_iso,
                    remote_post_id=remote.post_id or rec.remote_post_id,
                    job=replace(
                        rec.job,
                        status=PublishingStatus.FAILED,
                        message="Facebook rejected or failed to process this video.",
                        remote_status=remote.raw_summary,
                        operation="Remote processing failed",
                        error=PublishingError(
                            message="Facebook could not process this video. Check format and retry if needed.",
                            retryable=False,
                            technical_detail=msg,
                        ),
                    ),
                )

            if pub_state == "published" or (not wants_schedule and vid_state == "ready" and (remote.permalink_url or remote.post_id)):
                return replace(
                    rec,
                    updated_at=now_iso,
                    published_at=rec.published_at or datetime.now().astimezone().strftime("%d %b %Y, %H:%M"),
                    public_url=remote.permalink_url or rec.public_url,
                    remote_post_id=remote.post_id or rec.remote_post_id,
                    remote_scheduled=False,
                    job=replace(
                        rec.job,
                        status=PublishingStatus.PUBLISHED,
                        progress=100,
                        message="Published on Facebook.",
                        remote_status=remote.raw_summary,
                        operation="Published",
                        speed_bps=0.0,
                        error=None,
                    ),
                )

            if pub_state == "scheduled" or (wants_schedule and vid_state == "ready" and proc_state in {"complete", ""}):
                return replace(
                    rec,
                    updated_at=now_iso,
                    remote_post_id=remote.post_id or rec.remote_post_id,
                    public_url=remote.permalink_url or rec.public_url,
                    remote_scheduled=True,
                    job=replace(
                        rec.job,
                        status=PublishingStatus.SCHEDULED,
                        progress=100,
                        message="Confirmed scheduled on Facebook. It will publish even if AutoClip Studio is closed.",
                        remote_status=remote.raw_summary,
                        operation="Scheduled on Facebook",
                        speed_bps=0.0,
                        error=None,
                    ),
                )

            if proc_state in {"in_progress", "not_started"} or vid_state == "processing":
                return replace(
                    rec,
                    updated_at=now_iso,
                    job=replace(
                        rec.job,
                        status=PublishingStatus.PROCESSING,
                        progress=100,
                        message="Facebook is processing your video.",
                        remote_status=remote.raw_summary,
                        operation="Remote processing",
                        speed_bps=0.0,
                        error=None,
                    ),
                )

            return replace(
                rec,
                updated_at=now_iso,
                job=replace(
                    rec.job,
                    status=PublishingStatus.UNKNOWN,
                    message="Publication status could not be verified yet. Refresh status shortly.",
                    remote_status=remote.raw_summary,
                    operation="Status unknown",
                    speed_bps=0.0,
                    error=PublishingError(
                        "Publication status could not be verified yet. Use Refresh Status to check again.",
                        retryable=True,
                    ),
                ),
            )

        updated = self._update_record(record_id, _apply)
        assert updated is not None
        return updated

    def _process_job(self, record_id: str, cancel_ev: threading.Event) -> None:
        rec = self.get_record(record_id)
        if rec is None:
            return
        if rec.job.status == PublishingStatus.PUBLISHED:
            return
        if not rec.draft.account:
            self._mark_failed(record_id, "Reconnect your Facebook Page and select a destination Page.", auth_required=True)
            return

        page_id = rec.draft.account.id
        try:
            token = self._credentials.get_token(page_id)
        except CredentialStorageError as exc:
            self._mark_failed(record_id, str(exc), auth_required=True)
            return
        if not token:
            self._mark_failed(
                record_id,
                "Reconnect your Facebook Page. Stored access token is missing.",
                auth_required=True,
            )
            return

        # Resolve current local media file & validate compatibility without re-encoding.
        clip_row = self._resolve_clip(rec.draft.clip.id)
        media_path_str = str((clip_row or {}).get("path") or rec.local_media_path or "")
        media_path = Path(media_path_str) if media_path_str else Path("")

        # Step 0: Duplicate protection — if remote_video_id already exists, reconcile FIRST!
        existing_vid = rec.remote_video_id
        upload_url = ""
        resume_offset = 0
        skip_upload = False
        skip_finish = False

        if existing_vid:
            self._update_record(
                record_id,
                lambda r: replace(
                    r,
                    updated_at=_utc_now_iso(),
                    job=replace(r.job, status=PublishingStatus.PROCESSING, operation="Checking Facebook status", message="Verifying existing upload session on Facebook…"),
                ),
            )
            try:
                remote = self._client.get_video_status(existing_vid, token)
            except FacebookApiError as exc:
                self._mark_failed(
                    record_id,
                    "Publication status could not be verified." if exc.ambiguous else exc.user_message,
                    technical_detail=exc.technical_detail,
                    retryable=True,
                    auth_required=exc.auth_error,
                    rate_limited=exc.rate_limited,
                    status=PublishingStatus.UNKNOWN if exc.ambiguous else PublishingStatus.FAILED,
                )
                return

            pub_state = remote.publish_status or remote.publishing_status
            if pub_state in {"published", "scheduled"}:
                self._apply_remote_status(record_id, remote)
                return
            if remote.uploading_status == "complete":
                skip_upload = True
                if pub_state in {"in_progress"} or remote.processing_status == "in_progress":
                    skip_finish = True
            elif remote.uploading_status == "in_progress" and remote.bytes_transferred > 0:
                resume_offset = remote.bytes_transferred
                upload_url = f"https://rupload.facebook.com/video-upload/{self._client.api_version}/{existing_vid}"
            else:
                # Fresh session required because previous session did not complete upload.
                existing_vid = ""

        if not skip_upload:
            validation = self._validate_media_fn(media_path)
            if not validation.valid:
                self._mark_failed(
                    record_id,
                    validation.errors[0] if validation.errors else "Selected video is incompatible.",
                    technical_detail="; ".join(validation.errors),
                    retryable=False,
                )
                return

        if cancel_ev.is_set() or self._stop_event.is_set():
            self._mark_failed(record_id, "Upload cancelled.", retryable=True, status=PublishingStatus.CANCELLED)
            return

        # Step 1: Start Reel upload session & persist remote_video_id immediately.
        video_id = existing_vid
        if not video_id:
            self._update_record(
                record_id,
                lambda r: replace(
                    r,
                    updated_at=_utc_now_iso(),
                    job=replace(
                        r.job,
                        status=PublishingStatus.UPLOADING,
                        progress=0,
                        operation="Starting upload session",
                        message="Starting Facebook Reels upload session…",
                        attempts=r.job.attempts + 1,
                    ),
                ),
            )
            try:
                session = self._client.start_upload_session(page_id, token)
            except FacebookApiError as exc:
                self._mark_failed(
                    record_id,
                    exc.user_message,
                    technical_detail=exc.technical_detail,
                    retryable=exc.retryable,
                    auth_required=exc.auth_error,
                    rate_limited=exc.rate_limited,
                )
                return
            video_id = session.video_id
            upload_url = session.upload_url
            self._update_record(
                record_id,
                lambda r: replace(
                    r,
                    remote_video_id=video_id,
                    local_media_path=str(media_path),
                    updated_at=_utc_now_iso(),
                    job=replace(r.job, operation="Uploading video", message="Uploading video to Facebook…"),
                ),
            )

        # Step 2: Stream local video bytes to rupload.facebook.com.
        if not skip_upload:
            total_size = media_path.stat().st_size

            def _on_progress(sent: int, total: int, speed: float) -> None:
                pct = int(round((sent / total) * 100)) if total > 0 else 0
                pct = max(0, min(100, pct))
                with self._lock:
                    cur = self._records.get(record_id)
                    if cur is not None:
                        self._records[record_id] = replace(
                            cur,
                            job=replace(
                                cur.job,
                                status=PublishingStatus.UPLOADING,
                                progress=pct,
                                bytes_uploaded=sent,
                                total_bytes=total,
                                speed_bps=speed,
                                operation="Uploading video",
                                message=f"Uploading video ({pct}%)…",
                            ),
                        )
                self._emit_job_updated(record_id)

            try:
                self._client.upload_video_file(
                    upload_url,
                    token,
                    media_path,
                    offset=resume_offset,
                    progress_cb=_on_progress,
                    cancel_event=cancel_ev,
                )
            except FacebookApiError as exc:
                if cancel_ev.is_set() or "cancelled" in exc.user_message.lower():
                    self._mark_failed(record_id, "Upload cancelled.", retryable=True, status=PublishingStatus.CANCELLED)
                else:
                    self._mark_failed(
                        record_id,
                        exc.user_message,
                        technical_detail=exc.technical_detail,
                        retryable=exc.retryable,
                        auth_required=exc.auth_error,
                        rate_limited=exc.rate_limited,
                    )
                return

            self._update_record(
                record_id,
                lambda r: replace(
                    r,
                    updated_at=_utc_now_iso(),
                    job=replace(
                        r.job,
                        status=PublishingStatus.UPLOADED,
                        progress=100,
                        bytes_uploaded=total_size,
                        total_bytes=total_size,
                        speed_bps=0.0,
                        operation="Upload complete",
                        message="Video transfer completed. Finalizing with Facebook…",
                    ),
                ),
            )

        if cancel_ev.is_set() or self._stop_event.is_set():
            self._mark_failed(record_id, "Upload cancelled before finalization.", retryable=True, status=PublishingStatus.CANCELLED)
            return

        # Step 3: Finalize upload (PUBLISHED or SCHEDULED).
        wants_schedule = rec.mode == PublishingMode.SCHEDULE.value
        video_state = "SCHEDULED" if wants_schedule else "PUBLISHED"
        sched_ts: int | None = None
        if wants_schedule:
            if rec.draft.schedule is None:
                self._mark_failed(record_id, "Scheduled date and time are missing.", retryable=False)
                return
            try:
                instant = rec.draft.schedule.instant()
            except ValueError as exc:
                self._mark_failed(record_id, str(exc), retryable=False)
                return
            now = datetime.now(timezone.utc)
            delta = (instant - now).total_seconds()
            if delta < REEL_SCHEDULE_MIN_LEAD_SECONDS or delta > REEL_SCHEDULE_MAX_HORIZON_SECONDS:
                self._mark_failed(
                    record_id,
                    "Scheduling is unavailable for this time. Choose a time between 10 minutes and 29 days ahead.",
                    retryable=False,
                )
                return
            sched_ts = int(instant.timestamp())

        if not skip_finish:
            self._update_record(
                record_id,
                lambda r: replace(
                    r,
                    updated_at=_utc_now_iso(),
                    job=replace(
                        r.job,
                        status=PublishingStatus.PUBLISHING,
                        progress=100,
                        operation="Requesting remote schedule" if wants_schedule else "Finalizing publication",
                        message="Registering remote schedule on Facebook…" if wants_schedule else "Finalizing Reel publication on Facebook…",
                    ),
                ),
            )
            try:
                self._client.finish_upload(
                    page_id,
                    token,
                    video_id,
                    description=rec.draft.caption.combined_description(),
                    video_state=video_state,
                    scheduled_publish_time=sched_ts,
                )
            except FacebookApiError as exc:
                if exc.ambiguous:
                    # NEVER mark unknown finalization as published or blindly repeat!
                    self._mark_failed(
                        record_id,
                        "Publication status could not be verified. Use Refresh Status to confirm on Facebook.",
                        technical_detail=exc.technical_detail,
                        retryable=True,
                        status=PublishingStatus.UNKNOWN,
                    )
                else:
                    self._mark_failed(
                        record_id,
                        exc.user_message,
                        technical_detail=exc.technical_detail,
                        retryable=exc.retryable,
                        auth_required=exc.auth_error,
                        rate_limited=exc.rate_limited,
                    )
                return

        # Step 4: Bounded remote processing & status reconciliation.
        for attempt in range(self._max_poll_attempts):
            if self._stop_event.is_set():
                return
            try:
                remote = self._client.get_video_status(video_id, token)
            except FacebookApiError as exc:
                self._mark_failed(
                    record_id,
                    "Publication status could not be verified. Use Refresh Status to check Facebook.",
                    technical_detail=exc.technical_detail,
                    retryable=True,
                    auth_required=exc.auth_error,
                    rate_limited=exc.rate_limited,
                    status=PublishingStatus.UNKNOWN,
                )
                return

            updated = self._apply_remote_status(record_id, remote)
            if updated.job.status in {PublishingStatus.PUBLISHED, PublishingStatus.SCHEDULED, PublishingStatus.FAILED}:
                return
            if attempt + 1 < self._max_poll_attempts:
                self._stop_event.wait(self._poll_interval)
