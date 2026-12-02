"""Comprehensive unit, mocked API integration, functional UI, storage protection, and security tests for Phase 2 Facebook Publishing."""
from __future__ import annotations

import json
import os
import time as time_mod
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

import keyring
import keyring.backends.fail
import pytest
import requests

from autoclip_studio.database import Database
from autoclip_studio.facebook_api import (
    CredentialStorageError,
    FACEBOOK_GRAPH_API_VERSION,
    FacebookApiError,
    FacebookCredentialStore,
    FacebookReelsClient,
    MediaValidationResult,
    normalize_permalink_url,
    redact_secrets,
    validate_facebook_url,
    validate_reel_media,
)
from autoclip_studio.publishing import (
    AccountIdentity,
    CaptionData,
    ClipReference,
    FacebookPublishingService,
    ProposedSchedule,
    PublishingDraft,
    PublishingMode,
    PublishingStatus,
    distribute_schedule,
)
from autoclip_studio.storage import StorageService


class MemoryCredentialStore(FacebookCredentialStore):
    """In-memory secure credential store double for isolated unit/integration tests."""

    def __init__(self) -> None:
        super().__init__(service_name="AutoClip Studio Test")
        self.tokens: dict[str, str] = {}

    def save_token(self, page_id: str, token: str) -> None:
        if not str(token or "").strip():
            raise ValueError("Enter a Facebook Page Access Token.")
        self.tokens[str(page_id).strip()] = str(token).strip()

    def get_token(self, page_id: str) -> str:
        return self.tokens.get(str(page_id).strip(), "")

    def delete_token(self, page_id: str) -> None:
        self.tokens.pop(str(page_id).strip(), None)


class FakeResponse:
    def __init__(self, status_code: int = 200, payload: dict[str, Any] | None = None, headers: dict[str, str] | None = None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.text = text or (json.dumps(payload) if payload is not None else "")

    def json(self) -> Any:
        if self._payload is None:
            raise ValueError("No JSON")
        return self._payload


class FakeSession:
    """Deterministic HTTP transport recording every request and returning scripted responses."""

    def __init__(self, handler) -> None:
        self.handler = handler
        self.calls: list[dict[str, Any]] = []

    def request(self, method: str, url: str, **kwargs) -> FakeResponse:
        self.calls.append({"method": method, "url": url, **kwargs})
        return self.handler(method, url, kwargs)

    def post(self, url: str, **kwargs) -> FakeResponse:
        body = kwargs.get("data")
        if hasattr(body, "__iter__") and not isinstance(body, (dict, bytes, str)):
            chunks = b"".join(body)
            kwargs = {**kwargs, "uploaded_bytes": len(chunks)}
        self.calls.append({"method": "POST", "url": url, **kwargs})
        return self.handler("POST", url, kwargs)


def _valid_probe(_path: Path) -> dict:
    return {
        "format": {"duration": "34.5"},
        "streams": [
            {"codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920, "avg_frame_rate": "30/1"},
            {"codec_type": "audio", "codec_name": "aac"},
        ],
    }


def _make_clip_file(tmp_path: Path, name: str = "01-test-clip.mp4", size: int = 4096) -> Path:
    path = tmp_path / name
    path.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x01" * max(0, size - 12))
    return path


def _wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time_mod.monotonic() + timeout
    while time_mod.monotonic() < deadline:
        if predicate():
            return True
        time_mod.sleep(0.02)
    return predicate()


# ---------------------------------------------------------------------------
# 1. Unit & Security Tests: Redaction, Host Allowlist, Keyring Fail-Safe, Media Validation
# ---------------------------------------------------------------------------


def test_credential_redaction_and_host_allowlist():
    secret = "EAABsbCS1iHgBO1234567890SUPERSECRETTOKEN"
    raw = f"GET https://graph.facebook.com/v27.0/me?access_token={secret} Authorization: Bearer {secret} OAuth {secret}"
    redacted = redact_secrets(raw, (secret,))
    assert secret not in redacted
    assert "[REDACTED]" in redacted

    assert validate_facebook_url(f"https://graph.facebook.com/{FACEBOOK_GRAPH_API_VERSION}/12345/video_reels")
    assert validate_facebook_url(f"https://rupload.facebook.com/video-upload/{FACEBOOK_GRAPH_API_VERSION}/999")

    for bad_url in (
        "http://graph.facebook.com/v27.0/me",
        "https://evil.example.com/video-upload/123",
        "https://rupload.facebook.com.evil.com/video-upload/123",
        "https://user:pass@rupload.facebook.com/video-upload/123",
    ):
        with pytest.raises(FacebookApiError, match="unexpected upload destination|invalid upload destination"):
            validate_facebook_url(bad_url)

    assert normalize_permalink_url("/reel/123456/") == "https://www.facebook.com/reel/123456/"
    assert normalize_permalink_url("https://www.facebook.com/reel/123456/") == "https://www.facebook.com/reel/123456/"
    assert normalize_permalink_url("https://evil.example.com/reel/123") == ""


def test_credential_store_fails_safely_without_secure_keyring(monkeypatch):
    monkeypatch.setattr(keyring, "get_keyring", lambda: keyring.backends.fail.Keyring())
    store = FacebookCredentialStore()
    with pytest.raises(CredentialStorageError, match="never|not be saved in plain text"):
        store.save_token("123456789", "EAAB_SECRET_TOKEN")


def test_media_validation_enforces_facebook_reels_specs(tmp_path):
    missing = validate_reel_media(tmp_path / "missing.mp4", probe_fn=_valid_probe)
    assert not missing.valid and "no longer available" in missing.errors[0]

    good_file = _make_clip_file(tmp_path, "valid.mp4")
    res_ok = validate_reel_media(good_file, probe_fn=_valid_probe)
    assert res_ok.valid and res_ok.width == 1080 and res_ok.height == 1920

    # Horizontal 16:9 rejected
    res_horiz = validate_reel_media(
        good_file,
        probe_fn=lambda _p: {
            "format": {"duration": "25.0"},
            "streams": [{"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080}],
        },
    )
    assert not res_horiz.valid and any("vertical" in e.lower() for e in res_horiz.errors)

    # Too short (<3s) and too long (>90s) rejected
    res_short = validate_reel_media(
        good_file,
        probe_fn=lambda _p: {
            "format": {"duration": "2.1"},
            "streams": [{"codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920}],
        },
    )
    assert not res_short.valid and any("too short" in e.lower() for e in res_short.errors)

    res_long = validate_reel_media(
        good_file,
        probe_fn=lambda _p: {
            "format": {"duration": "95.0"},
            "streams": [{"codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920}],
        },
    )
    assert not res_long.valid and any("too long" in e.lower() for e in res_long.errors)

    # Below 540x960 minimum rejected
    res_small = validate_reel_media(
        good_file,
        probe_fn=lambda _p: {
            "format": {"duration": "20.0"},
            "streams": [{"codec_type": "video", "codec_name": "h264", "width": 360, "height": 640}],
        },
    )
    assert not res_small.valid and any("540×960" in e for e in res_small.errors)

    # Incompatible video codec rejected
    res_codec = validate_reel_media(
        good_file,
        probe_fn=lambda _p: {
            "format": {"duration": "20.0"},
            "streams": [{"codec_type": "video", "codec_name": "vp9", "width": 1080, "height": 1920}],
        },
    )
    assert not res_codec.valid and any("vp9" in e.lower() for e in res_codec.errors)


# ---------------------------------------------------------------------------
# 2. Mocked API Integration Tests: Auth, Publish Now, Schedule, Retry, Reconciliation, Restart
# ---------------------------------------------------------------------------


def test_account_connection_verification_and_no_plaintext_token_storage(tmp_path):
    secret_token = "EAAB_REAL_PAGE_SECRET_9999999"

    def handler(method, url, kwargs):
        if url.endswith("/123456789"):
            return FakeResponse(200, {"id": "123456789", "name": "Studio Official", "tasks": ["CREATE_CONTENT", "MODERATE"]})
        if url.endswith("/me/permissions"):
            return FakeResponse(200, {"data": [
                {"permission": "pages_manage_posts", "status": "granted"},
                {"permission": "pages_read_engagement", "status": "granted"},
                {"permission": "pages_show_list", "status": "granted"},
            ]})
        if url.endswith("/me/accounts"):
            return FakeResponse(200, {"data": [
                {"id": "123456789", "name": "Studio Official", "tasks": ["CREATE_CONTENT"]},
            ]})
        return FakeResponse(404, {"error": {"message": "Not found"}})

    creds = MemoryCredentialStore()
    client = FacebookReelsClient(session=FakeSession(handler))
    store_path = tmp_path / "autoclip.publishing.json"
    service = FacebookPublishingService(store_path, client=client, credentials=creds)

    ver = service.connect_account_credentials("123456789", secret_token)
    assert ver.primary_page.id == "123456789"
    assert ver.primary_page.name == "Studio Official"
    assert ver.primary_page.can_publish
    assert creds.get_token("123456789") == secret_token

    # Verify secret NEVER appears in persisted JSON!
    persisted = store_path.read_text(encoding="utf-8")
    assert secret_token not in persisted
    assert "Studio Official" in persisted

    # Test connection works
    assert "Verified Studio Official" in service.test_connection()

    # Disconnect removes token from secure store
    service.disconnect_account()
    assert creds.get_token("123456789") == ""
    assert not service.connection.pages


def test_publish_now_end_to_end_streaming_and_reconciliation(tmp_path):
    clip_path = _make_clip_file(tmp_path, "01-reel.mp4", size=600_000)
    token = "EAAB_PUBLISH_SECRET_12345"
    status_calls = 0

    def handler(method, url, kwargs):
        nonlocal status_calls
        if url.endswith("/123456789"):
            return FakeResponse(200, {"id": "123456789", "name": "Creator Page", "tasks": ["CREATE_CONTENT"]})
        if url.endswith("/me/permissions") or url.endswith("/me/accounts"):
            return FakeResponse(200, {"data": []})
        if url.endswith("/123456789/video_reels") and kwargs.get("data", {}).get("upload_phase") == "start":
            return FakeResponse(200, {
                "video_id": "vid_98765",
                "upload_url": f"https://rupload.facebook.com/video-upload/{FACEBOOK_GRAPH_API_VERSION}/vid_98765",
            })
        if "rupload.facebook.com" in url:
            assert kwargs["headers"]["Authorization"] == f"OAuth {token}"
            assert kwargs["uploaded_bytes"] == 600_000
            return FakeResponse(200, {"success": True})
        if url.endswith("/123456789/video_reels") and kwargs.get("data", {}).get("upload_phase") == "finish":
            assert kwargs["data"]["video_id"] == "vid_98765"
            assert kwargs["data"]["video_state"] == "PUBLISHED"
            assert "My caption" in kwargs["data"]["description"]
            assert "#reels" in kwargs["data"]["description"]
            return FakeResponse(200, {"success": True})
        if url.endswith("/vid_98765"):
            status_calls += 1
            if status_calls == 1:
                return FakeResponse(200, {
                    "status": {
                        "video_status": "processing",
                        "uploading_phase": {"status": "complete"},
                        "processing_phase": {"status": "in_progress"},
                        "publishing_phase": {"status": "not_started"},
                    }
                })
            return FakeResponse(200, {
                "status": {
                    "video_status": "ready",
                    "uploading_phase": {"status": "complete"},
                    "processing_phase": {"status": "complete"},
                    "publishing_phase": {"status": "complete", "publish_status": "published"},
                },
                "permalink_url": "/reel/vid_98765/",
                "post_id": "123456789_vid_98765",
            })
        raise AssertionError(f"Unexpected request: {method} {url}")

    creds = MemoryCredentialStore()
    session = FakeSession(handler)
    client = FacebookReelsClient(session=session)
    rows = {"clip-1": {"id": "clip-1", "title": "Reel One", "path": str(clip_path)}}
    store_path = tmp_path / "publishing.json"
    service = FacebookPublishingService(
        store_path,
        resolve_clip=rows.get,
        client=client,
        credentials=creds,
        media_validator=lambda p: validate_reel_media(p, probe_fn=_valid_probe),
        poll_interval_seconds=0.01,
    )
    try:
        service.connect_account_credentials("123456789", token)
        page = service.connection.pages[0]
        draft = PublishingDraft(ClipReference("clip-1", "Reel One"), CaptionData("My caption", "#reels"), page)
        msg = service.submit([draft], PublishingMode.NOW)
        assert "Queued 1 Reel" in msg

        assert _wait_until(lambda: service.records()[0].job.status == PublishingStatus.PUBLISHED)
        rec = service.records()[0]
        assert rec.remote_video_id == "vid_98765"
        assert rec.remote_post_id == "123456789_vid_98765"
        assert rec.public_url == "https://www.facebook.com/reel/vid_98765/"
        assert rec.job.progress == 100
        assert not service.protected_clip_ids()  # Released once published!

        # Duplicate protection: published record cannot be retried!
        with pytest.raises(ValueError, match="already published"):
            service.retry_record(rec.id)

        # Token must NEVER appear in JSON
        assert token not in store_path.read_text(encoding="utf-8")
    finally:
        service.shutdown()


def test_remote_scheduling_validation_asia_jakarta_and_confirmation(tmp_path):
    clip_path = _make_clip_file(tmp_path, "02-sched.mp4")
    token = "EAAB_SCHED_TOKEN_888"
    captured_finish: dict[str, Any] = {}

    def handler(method, url, kwargs):
        if url.endswith("/123456789"):
            return FakeResponse(200, {"id": "123456789", "name": "Jakarta Page", "tasks": ["CREATE_CONTENT"]})
        if url.endswith("/me/permissions") or url.endswith("/me/accounts"):
            return FakeResponse(200, {"data": []})
        if url.endswith("/video_reels") and kwargs.get("data", {}).get("upload_phase") == "start":
            return FakeResponse(200, {"video_id": "vid_sched_1", "upload_url": f"https://rupload.facebook.com/video-upload/{FACEBOOK_GRAPH_API_VERSION}/vid_sched_1"})
        if "rupload.facebook.com" in url:
            return FakeResponse(200, {"success": True})
        if url.endswith("/video_reels") and kwargs.get("data", {}).get("upload_phase") == "finish":
            captured_finish.update(kwargs["data"])
            return FakeResponse(200, {"success": True})
        if url.endswith("/vid_sched_1"):
            return FakeResponse(200, {
                "status": {
                    "video_status": "ready",
                    "uploading_phase": {"status": "complete"},
                    "processing_phase": {"status": "complete"},
                    "publishing_phase": {"status": "complete", "publish_status": "scheduled"},
                },
                "post_id": "123456789_sched_1",
            })
        raise AssertionError(f"Unexpected: {url}")

    creds = MemoryCredentialStore()
    client = FacebookReelsClient(session=FakeSession(handler))
    rows = {"clip-s": {"id": "clip-s", "title": "Scheduled Clip", "path": str(clip_path)}}
    store_path = tmp_path / "publishing.json"
    service = FacebookPublishingService(
        store_path,
        resolve_clip=rows.get,
        client=client,
        credentials=creds,
        media_validator=lambda p: validate_reel_media(p, probe_fn=_valid_probe),
        poll_interval_seconds=0.01,
    )
    try:
        service.connect_account_credentials("123456789", token)
        page = service.connection.pages[0]

        # Reject < 10 minutes lead time
        too_soon_dt = datetime.now(timezone.utc) + timedelta(minutes=3)
        too_soon = ProposedSchedule(too_soon_dt.date(), time(too_soon_dt.hour, too_soon_dt.minute), "UTC")
        errs_soon = service.validate([PublishingDraft(ClipReference("clip-s", "Scheduled Clip"), account=page, schedule=too_soon)], PublishingMode.SCHEDULE)
        assert any("10 minutes" in e for e in errs_soon)

        # Reject > 29 days horizon
        too_far_dt = datetime.now(timezone.utc) + timedelta(days=35)
        too_far = ProposedSchedule(too_far_dt.date(), time(12, 0), "Asia/Jakarta")
        errs_far = service.validate([PublishingDraft(ClipReference("clip-s", "Scheduled Clip"), account=page, schedule=too_far)], PublishingMode.SCHEDULE)
        assert any("29 days" in e for e in errs_far)

        # Valid Asia/Jakarta schedule 2 days ahead
        valid_day = (datetime.now(timezone.utc) + timedelta(days=2)).date()
        jakarta_slot = ProposedSchedule(valid_day, time(19, 30), "Asia/Jakarta")
        expected_ts = int(jakarta_slot.instant().timestamp())
        draft = PublishingDraft(ClipReference("clip-s", "Scheduled Clip"), CaptionData("Scheduled reel"), page, jakarta_slot)
        service.submit([draft], PublishingMode.SCHEDULE)

        assert _wait_until(lambda: service.records()[0].job.status == PublishingStatus.SCHEDULED and service.records()[0].remote_scheduled)
        assert captured_finish["video_state"] == "SCHEDULED"
        assert int(captured_finish["scheduled_publish_time"]) == expected_ts

        # Persists confirmed remote schedule across restart!
        reopened = FacebookPublishingService(store_path, resolve_clip=rows.get, client=client, credentials=creds)
        rec = reopened.records()[0]
        assert rec.job.status == PublishingStatus.SCHEDULED
        assert rec.remote_scheduled is True
        assert not reopened.protected_clip_ids()  # Confirmed remote schedule releases local file lock!
    finally:
        service.shutdown()


def test_ambiguous_finalization_becomes_status_unknown_and_reconciles_without_duplicate_post(tmp_path):
    clip_path = _make_clip_file(tmp_path, "03-ambig.mp4")
    token = "EAAB_AMBIG_TOKEN_777"
    finish_calls = 0

    def handler(method, url, kwargs):
        nonlocal finish_calls
        if url.endswith("/123456789"):
            return FakeResponse(200, {"id": "123456789", "name": "Test Page", "tasks": ["CREATE_CONTENT"]})
        if url.endswith("/me/permissions") or url.endswith("/me/accounts"):
            return FakeResponse(200, {"data": []})
        if url.endswith("/video_reels") and kwargs.get("data", {}).get("upload_phase") == "start":
            return FakeResponse(200, {"video_id": "vid_ambig", "upload_url": f"https://rupload.facebook.com/video-upload/{FACEBOOK_GRAPH_API_VERSION}/vid_ambig"})
        if "rupload.facebook.com" in url:
            return FakeResponse(200, {"success": True})
        if url.endswith("/video_reels") and kwargs.get("data", {}).get("upload_phase") == "finish":
            finish_calls += 1
            raise requests.Timeout("Simulated timeout right after finish request")
        if url.endswith("/vid_ambig"):
            return FakeResponse(200, {
                "status": {
                    "video_status": "ready",
                    "uploading_phase": {"status": "complete"},
                    "processing_phase": {"status": "complete"},
                    "publishing_phase": {"status": "complete", "publish_status": "published"},
                },
                "permalink_url": "/reel/vid_ambig/",
                "post_id": "123456789_vid_ambig",
            })
        raise AssertionError(f"Unexpected: {url}")

    creds = MemoryCredentialStore()
    client = FacebookReelsClient(session=FakeSession(handler))
    rows = {"clip-a": {"id": "clip-a", "title": "Ambiguous Reel", "path": str(clip_path)}}
    service = FacebookPublishingService(
        tmp_path / "publishing.json",
        resolve_clip=rows.get,
        client=client,
        credentials=creds,
        media_validator=lambda p: validate_reel_media(p, probe_fn=_valid_probe),
        poll_interval_seconds=0.01,
    )
    try:
        service.connect_account_credentials("123456789", token)
        page = service.connection.pages[0]
        service.submit([PublishingDraft(ClipReference("clip-a", "Ambiguous Reel"), account=page)], PublishingMode.NOW)

        assert _wait_until(lambda: service.records()[0].job.status == PublishingStatus.UNKNOWN)
        rec = service.records()[0]
        assert rec.remote_video_id == "vid_ambig"
        assert rec.job.status == PublishingStatus.UNKNOWN  # Never falsely marked Published!
        assert "clip-a" in service.protected_clip_ids()

        # Reconcile or Retry checks remote status FIRST and discovers it already published — NEVER calls finish a 2nd time!
        service.retry_record(rec.id)
        assert _wait_until(lambda: service.records()[0].job.status == PublishingStatus.PUBLISHED)
        assert finish_calls == 1
        assert service.records()[0].public_url == "https://www.facebook.com/reel/vid_ambig/"
    finally:
        service.shutdown()


def test_rate_limit_batch_partial_failure_and_restart_recovery(tmp_path):
    c1 = _make_clip_file(tmp_path, "01-batch.mp4")
    c2 = _make_clip_file(tmp_path, "02-batch.mp4")
    token = "EAAB_BATCH_TOKEN_555"
    start_count = 0

    def handler(method, url, kwargs):
        nonlocal start_count
        if url.endswith("/123456789"):
            return FakeResponse(200, {"id": "123456789", "name": "Batch Page", "tasks": ["CREATE_CONTENT"]})
        if url.endswith("/me/permissions") or url.endswith("/me/accounts"):
            return FakeResponse(200, {"data": []})
        if url.endswith("/video_reels") and kwargs.get("data", {}).get("upload_phase") == "start":
            start_count += 1
            if start_count == 2:
                return FakeResponse(429, {"error": {"code": 613, "message": "Calls to this api have exceeded the rate limit."}}, headers={"Retry-After": "120"})
            return FakeResponse(200, {"video_id": f"vid_b_{start_count}", "upload_url": f"https://rupload.facebook.com/video-upload/{FACEBOOK_GRAPH_API_VERSION}/vid_b_{start_count}"})
        if "rupload.facebook.com" in url:
            return FakeResponse(200, {"success": True})
        if url.endswith("/video_reels") and kwargs.get("data", {}).get("upload_phase") == "finish":
            return FakeResponse(200, {"success": True})
        if "/vid_b_" in url:
            vid = url.rsplit("/", 1)[-1]
            return FakeResponse(200, {
                "status": {"video_status": "ready", "uploading_phase": {"status": "complete"}, "processing_phase": {"status": "complete"}, "publishing_phase": {"status": "complete", "publish_status": "published"}},
                "permalink_url": f"/reel/{vid}/",
            })
        raise AssertionError(f"Unexpected: {url}")

    creds = MemoryCredentialStore()
    client = FacebookReelsClient(session=FakeSession(handler))
    rows = {
        "b1": {"id": "b1", "title": "Batch 1", "path": str(c1)},
        "b2": {"id": "b2", "title": "Batch 2", "path": str(c2)},
    }
    store_path = tmp_path / "publishing.json"
    service = FacebookPublishingService(
        store_path,
        resolve_clip=rows.get,
        client=client,
        credentials=creds,
        media_validator=lambda p: validate_reel_media(p, probe_fn=_valid_probe),
        poll_interval_seconds=0.01,
    )
    try:
        service.connect_account_credentials("123456789", token)
        page = service.connection.pages[0]
        service.submit([
            PublishingDraft(ClipReference("b1", "Batch 1"), CaptionData("Cap 1"), page),
            PublishingDraft(ClipReference("b2", "Batch 2"), CaptionData("Cap 2"), page),
        ], PublishingMode.NOW)

        assert _wait_until(lambda: all(r.job.status in {PublishingStatus.PUBLISHED, PublishingStatus.FAILED} for r in service.records()))
        by_clip = {r.draft.clip.id: r for r in service.records()}
        assert by_clip["b1"].job.status == PublishingStatus.PUBLISHED
        assert by_clip["b2"].job.status == PublishingStatus.FAILED
        assert by_clip["b2"].job.error is not None and by_clip["b2"].job.error.rate_limited and by_clip["b2"].job.error.retryable
        assert service.protected_clip_ids() == frozenset({"b2"})

        # Retry only b2 — b1 stays published without being re-uploaded
        service.retry_record(by_clip["b2"].id)
        assert _wait_until(lambda: {r.draft.clip.id: r.job.status for r in service.records()} == {"b1": PublishingStatus.PUBLISHED, "b2": PublishingStatus.PUBLISHED})
        assert start_count == 3  # 1 (b1 ok) + 1 (b2 429) + 1 (b2 retry ok)
    finally:
        service.shutdown()


def test_restart_recovery_and_mock_records_never_imported(tmp_path):
    store_path = tmp_path / "publishing.json"
    # Simulate an interrupted upload with remote_video_id AND an illegal demonstration record injected into JSON
    store_path.write_text(json.dumps({
        "version": 2,
        "records": [
            {
                "id": "demo-fake",
                "demonstration": True,
                "draft": {"clip": {"id": "demo-1", "title": "Fake"}, "caption": {"text": "", "hashtags": ""}, "account": None, "schedule": None},
                "job": {"status": "Published"},
            },
            {
                "id": "fb-interrupted",
                "remote_video_id": "vid_999",
                "draft": {"clip": {"id": "c-int", "title": "Interrupted"}, "caption": {"text": "Hi", "hashtags": ""}, "account": {"id": "123456789", "name": "Page"}, "schedule": None},
                "job": {"status": "Uploading", "progress": 42},
            },
        ],
    }), encoding="utf-8")

    service = FacebookPublishingService(store_path, credentials=MemoryCredentialStore())
    recs = service.records()
    assert len(recs) == 1
    assert recs[0].id == "fb-interrupted"
    assert recs[0].job.status == PublishingStatus.UNKNOWN
    assert "c-int" in service.protected_clip_ids()


# ---------------------------------------------------------------------------
# 3. Storage & Cache Protection Integration Tests
# ---------------------------------------------------------------------------


def test_invalid_token_missing_permission_and_scheduling_rejection(tmp_path):
    clip_path = _make_clip_file(tmp_path, "04-err.mp4")

    # 1. Expired/invalid token (code 190)
    client_190 = FacebookReelsClient(session=FakeSession(
        lambda m, u, k: FakeResponse(401, {"error": {"code": 190, "message": "Error validating access token: Session has expired."}})
    ))
    with pytest.raises(FacebookApiError) as exc190:
        client_190.verify_page_connection("123456789", "EAAB_EXPIRED_12345")
    assert exc190.value.auth_error
    assert "Reconnect" in exc190.value.user_message
    assert "EAAB_EXPIRED_12345" not in exc190.value.technical_detail

    # 2. Missing permission (code 200)
    client_200 = FacebookReelsClient(session=FakeSession(
        lambda m, u, k: FakeResponse(403, {"error": {"code": 200, "message": "(#200) Requires pages_manage_posts permission."}})
    ))
    with pytest.raises(FacebookApiError) as exc200:
        client_200.start_upload_session("123456789", "EAAB_NOPERM_12345")
    assert exc200.value.auth_error
    assert "permission is missing" in exc200.value.user_message.lower()

    # 3. Scheduling unsupported rejection
    client_sched = FacebookReelsClient(session=FakeSession(
        lambda m, u, k: FakeResponse(400, {"error": {"code": 100, "message": "scheduled_publish_time is unsupported for this account."}})
    ))
    with pytest.raises(FacebookApiError) as exc_sched:
        client_sched.finish_upload("123456789", "EAAB_SCHED_12345", "vid_1", video_state="SCHEDULED", scheduled_publish_time=1900000000)
    assert exc_sched.value.scheduling_unsupported
    assert "Scheduling is unavailable" in exc_sched.value.user_message

    # 4. Resuming interrupted upload uses bytes_transferred offset
    resumed_offsets: list[str] = []

    def resume_handler(m, u, k):
        if "rupload.facebook.com" in u:
            resumed_offsets.append(k["headers"]["offset"])
            return FakeResponse(200, {"success": True})
        if u.endswith("/123456789"):
            return FakeResponse(200, {"id": "123456789", "name": "Resume Page", "tasks": ["CREATE_CONTENT"]})
        if u.endswith("/me/permissions") or u.endswith("/me/accounts"):
            return FakeResponse(200, {"data": []})
        if u.endswith("/vid_resume") and not resumed_offsets:
            return FakeResponse(200, {"status": {"video_status": "uploading", "uploading_phase": {"status": "in_progress", "bytes_transferred": 1024}}})
        if u.endswith("/video_reels") and k.get("data", {}).get("upload_phase") == "finish":
            return FakeResponse(200, {"success": True})
        if u.endswith("/vid_resume"):
            return FakeResponse(200, {
                "status": {"video_status": "ready", "uploading_phase": {"status": "complete"}, "processing_phase": {"status": "complete"}, "publishing_phase": {"status": "complete", "publish_status": "published"}},
                "permalink_url": "/reel/vid_resume/",
            })
        raise AssertionError(f"Unexpected: {u}")

    store_path = tmp_path / "resume.json"
    store_path.write_text(json.dumps({
        "version": 2,
        "accounts": [{"id": "123456789", "name": "Resume Page", "tasks": ["CREATE_CONTENT"]}],
        "records": [{
            "id": "fb-res-1",
            "mode": PublishingMode.NOW.value,
            "local_media_path": str(clip_path),
            "remote_video_id": "vid_resume",
            "draft": {"clip": {"id": "c-res", "title": "Resume Clip"}, "caption": {"text": "Hi", "hashtags": ""}, "account": {"id": "123456789", "name": "Resume Page"}, "schedule": None},
            "job": {"status": "Failed", "error": {"message": "Interrupted", "retryable": True}},
        }],
    }), encoding="utf-8")
    creds = MemoryCredentialStore()
    creds.save_token("123456789", "EAAB_RESUME_TOK")
    svc = FacebookPublishingService(
        store_path,
        resolve_clip=lambda _cid: {"id": "c-res", "title": "Resume Clip", "path": str(clip_path)},
        client=FacebookReelsClient(session=FakeSession(resume_handler)),
        credentials=creds,
        media_validator=lambda p: validate_reel_media(p, probe_fn=_valid_probe),
        poll_interval_seconds=0.01,
    )
    try:
        svc.retry_record("fb-res-1")
        assert _wait_until(lambda: svc.records()[0].job.status == PublishingStatus.PUBLISHED)
        assert resumed_offsets == ["1024"]
    finally:
        svc.shutdown()


def test_storage_service_protects_pending_publishing_clips_and_releases_published(tmp_path):
    db = Database(tmp_path / "app.db")
    out_dir = tmp_path / "outputs"
    proj_dir = out_dir / "Demo Project"
    proj_dir.mkdir(parents=True)
    clip_draft = _make_clip_file(proj_dir, "01-draft-clip.mp4")
    clip_done = _make_clip_file(proj_dir, "02-published-clip.mp4")

    pid = db.create_project(str(tmp_path / "src.mp4"), {"output_dir": str(out_dir)})
    db.update_project(pid, status="completed")
    cid_draft = db.add_clip(pid, str(clip_draft), "Draft Clip", "", "reason", 90, 20.0)
    cid_done = db.add_clip(pid, str(clip_done), "Done Clip", "", "reason", 85, 20.0)
    (proj_dir / "project.json").write_text(json.dumps({
        "project_id": pid,
        "clips": [{"path": str(clip_draft)}, {"path": str(clip_done)}],
    }), encoding="utf-8")

    service = FacebookPublishingService(
        tmp_path / "publishing.json",
        resolve_clip=db.get_clip,
        credentials=MemoryCredentialStore(),
    )
    service.submit([PublishingDraft(ClipReference(cid_draft, "Draft Clip"), CaptionData("Still drafting"))], PublishingMode.DRAFT)

    storage = StorageService(db, data=tmp_path, cache=tmp_path / "cache", output=out_dir)
    snap = storage.scan(output=str(out_dir), publishing_protected_ids=service.protected_clip_ids())
    assert snap.publishing_protected_clips == 1
    assert cid_draft not in snap.generated
    assert cid_done in snap.generated

    # Removing the draft releases protection without deleting the local video
    draft_rec_id = service.records()[0].id
    service.remove(draft_rec_id)
    assert clip_draft.is_file()
    snap2 = storage.scan(output=str(out_dir), publishing_protected_ids=service.protected_clip_ids())
    assert snap2.publishing_protected_clips == 0
    assert cid_draft in snap2.generated


# ---------------------------------------------------------------------------
# 4. Functional UI Tests (Offscreen Qt)
# ---------------------------------------------------------------------------


def test_publishing_studio_ui_with_production_facebook_service(tmp_path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from autoclip_studio.ui.publishing_workspace import PublishingStudio
    from autoclip_studio.ui.theme import theme_manager

    app = QApplication.instance() or QApplication([])
    clip_path = _make_clip_file(tmp_path, "01-ui.mp4")
    rows = {"c1": {"id": "c1", "title": "UI Reel", "path": str(clip_path), "description": "Initial caption"}}
    monkeypatch.setattr("autoclip_studio.ui.publishing_create.probe_clip_metrics", lambda _p: (1080, 1920, 4096))

    creds = MemoryCredentialStore()

    def handler(method, url, kwargs):
        if url.endswith("/123456789"):
            return FakeResponse(200, {"id": "123456789", "name": "UI Test Page", "tasks": ["CREATE_CONTENT"]})
        return FakeResponse(200, {"data": []})

    service = FacebookPublishingService(
        tmp_path / "publishing.json",
        resolve_clip=rows.get,
        client=FacebookReelsClient(session=FakeSession(handler)),
        credentials=creds,
        media_validator=lambda p: validate_reel_media(p, probe_fn=_valid_probe),
    )
    studio = PublishingStudio(service, lambda: list(rows.values()), rows.get)
    try:
        assert not service.preview_only
        assert "Not connected" in studio.platform_status.text()
        service.connect_account_credentials("123456789", "EAAB_UI_TEST_TOKEN")
        app.processEvents()
        assert "UI Test Page" in studio.platform_status.text()

        studio.handoff(list(rows.values()))
        studio.open_facebook()
        app.processEvents()
        assert studio.create.selected == {"c1"}
        assert studio.create.caption.toPlainText() == "Initial caption"

        # Save real local draft (no network upload triggered!)
        service.submit(studio.create.proposals(PublishingMode.DRAFT), PublishingMode.DRAFT)
        studio.show_tab(2)
        app.processEvents()
        assert studio.manage.items.count() == 1
        assert studio.manage.metrics[PublishingStatus.DRAFT][0].text() == "1"

        # Verify Light & Dark theme switching and narrow/wide layouts
        for mode in ("dark", "light"):
            theme_manager().apply(mode)
            for size in ((1280, 820), (760, 620)):
                studio.resize(*size)
                app.processEvents()
    finally:
        service.shutdown()
        studio.close()
        app.processEvents()
