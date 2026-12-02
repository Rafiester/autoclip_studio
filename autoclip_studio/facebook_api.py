"""Official Meta Graph API client, media validator, and secure credential store for Facebook Reels."""
from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urlparse

import keyring
import keyring.errors
import requests

from .config import SERVICE_NAME
from .diagnostics import LOG
from .media import probe

# Pinned Meta Graph API version verified against official Meta for Developers documentation.
FACEBOOK_GRAPH_API_VERSION = "v27.0"
FACEBOOK_GRAPH_HOST = "graph.facebook.com"
FACEBOOK_RUPLOAD_HOST = "rupload.facebook.com"
ALLOWED_FACEBOOK_HOSTS = frozenset({FACEBOOK_GRAPH_HOST, FACEBOOK_RUPLOAD_HOST})

# Official Facebook Reels Publishing API constraints.
REEL_MIN_DURATION_SECONDS = 3.0
REEL_MAX_DURATION_SECONDS = 90.0
REEL_MIN_WIDTH = 540
REEL_MIN_HEIGHT = 960
REEL_MAX_FILE_SIZE_BYTES = 1024 * 1024 * 1024  # 1 GiB single-file rupload safety cap
REEL_SUPPORTED_CONTAINERS = frozenset({".mp4", ".mov"})
REEL_SUPPORTED_VIDEO_CODECS = frozenset({"h264", "hevc", "h265"})
REEL_SUPPORTED_AUDIO_CODECS = frozenset({"aac"})

# Reels Publishing API remote scheduling constraints (10 minutes to 29 days).
REEL_SCHEDULE_MIN_LEAD_SECONDS = 10 * 60
REEL_SCHEDULE_MAX_HORIZON_SECONDS = 29 * 24 * 60 * 60
REEL_DAILY_RATE_LIMIT = 30

REQUIRED_FACEBOOK_PERMISSIONS = ("pages_manage_posts", "pages_read_engagement")
OPTIONAL_FACEBOOK_PERMISSIONS = ("pages_show_list",)
REQUIRED_PAGE_TASKS = frozenset({"CREATE_CONTENT", "MANAGE"})

_TOKEN_QUERY_RE = re.compile(r"(access_token=)([^&\s\"']+)", re.IGNORECASE)
_AUTH_HEADER_RE = re.compile(r"(Authorization\s*:\s*(?:Bearer|OAuth)\s+)([^\s\"',;]+)", re.IGNORECASE)
_BEARER_RE = re.compile(r"\b((?:Bearer|OAuth)\s+)([A-Za-z0-9._\-|=+/]{12,})", re.IGNORECASE)
_PAGE_ID_RE = re.compile(r"^[0-9]{4,32}$")

_UPLOAD_CHUNK_SIZE = 256 * 1024  # 256 KiB streamed chunks


class CredentialStorageError(RuntimeError):
    """Raised when the platform secure credential backend is unavailable or refuses access."""


class FacebookApiError(RuntimeError):
    """Sanitized Facebook Graph API error separating actionable UI text from technical diagnostics."""

    def __init__(
        self,
        user_message: str,
        *,
        technical_detail: str = "",
        code: int | None = None,
        subcode: int | None = None,
        http_status: int | None = None,
        retryable: bool = False,
        auth_error: bool = False,
        rate_limited: bool = False,
        scheduling_unsupported: bool = False,
        ambiguous: bool = False,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(user_message)
        self.user_message = user_message
        self.technical_detail = redact_secrets(technical_detail)
        self.code = code
        self.subcode = subcode
        self.http_status = http_status
        self.retryable = retryable
        self.auth_error = auth_error
        self.rate_limited = rate_limited
        self.scheduling_unsupported = scheduling_unsupported
        self.ambiguous = ambiguous
        self.retry_after_seconds = retry_after_seconds


def redact_secrets(text: str, tokens: Iterable[str] = ()) -> str:
    """Remove access tokens and authorization headers from logs, errors, and diagnostic strings."""
    cleaned = str(text or "")
    for token in tokens:
        raw = str(token or "").strip()
        if raw and len(raw) >= 6:
            cleaned = cleaned.replace(raw, "[REDACTED]")
    cleaned = _TOKEN_QUERY_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _AUTH_HEADER_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _BEARER_RE.sub(r"\1[REDACTED]", cleaned)
    return cleaned


def validate_facebook_url(url: str, *, allowed_hosts: frozenset[str] = ALLOWED_FACEBOOK_HOSTS) -> str:
    """Validate that an API or upload destination uses HTTPS and an authorized Meta host."""
    raw = str(url or "").strip()
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in allowed_hosts:
        raise FacebookApiError(
            "Facebook returned an unexpected upload destination. The request was blocked for safety.",
            technical_detail=f"Blocked non-allowlisted URL host={host!r} scheme={parsed.scheme!r}",
            retryable=False,
        )
    if parsed.username or parsed.password:
        raise FacebookApiError(
            "Facebook returned an invalid upload destination. The request was blocked for safety.",
            technical_detail="Blocked URL containing embedded userinfo.",
            retryable=False,
        )
    return raw


def normalize_permalink_url(raw_url: str) -> str:
    """Normalize a verified Facebook permalink_url returned by the API; never invent URLs."""
    text = str(raw_url or "").strip()
    if not text:
        return ""
    if text.startswith("/"):
        text = f"https://www.facebook.com{text}"
    parsed = urlparse(text)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not (host == "facebook.com" or host.endswith(".facebook.com") or host == "fb.watch"):
        return ""
    return text


def validate_page_id(page_id: str) -> str:
    """Validate that a Facebook Page ID is a clean numeric identifier."""
    cleaned = str(page_id or "").strip()
    if not _PAGE_ID_RE.fullmatch(cleaned):
        raise ValueError("Enter a valid numeric Facebook Page ID.")
    return cleaned


class FacebookCredentialStore:
    """Stores Facebook Page Access Tokens exclusively in the OS credential store (Keychain / Credential Manager)."""

    KEY_PREFIX = "facebook_page_token:"

    def __init__(self, service_name: str = SERVICE_NAME) -> None:
        self.service_name = service_name

    def _ensure_secure_backend(self) -> None:
        try:
            backend = keyring.get_keyring()
        except Exception as exc:
            raise CredentialStorageError(
                "Secure credential storage is unavailable on this device. Access tokens will not be saved in plain text."
            ) from exc
        backend_name = type(backend).__name__.lower()
        module_name = type(backend).__module__.lower()
        if any(
            bad in backend_name or bad in module_name
            for bad in ("fail", "null", "plaintext")
        ):
            raise CredentialStorageError(
                "Secure credential storage is unavailable on this device. Access tokens will not be saved in plain text."
            )

    def _account_key(self, page_id: str) -> str:
        return f"{self.KEY_PREFIX}{str(page_id).strip()}"

    def save_token(self, page_id: str, token: str) -> None:
        clean_token = str(token or "").strip()
        if not clean_token:
            raise ValueError("Enter a Facebook Page Access Token.")
        self._ensure_secure_backend()
        try:
            keyring.set_password(self.service_name, self._account_key(page_id), clean_token)
        except keyring.errors.KeyringError as exc:
            raise CredentialStorageError(
                "Could not store the Facebook access token in secure credential storage."
            ) from exc

    def get_token(self, page_id: str) -> str:
        self._ensure_secure_backend()
        try:
            return keyring.get_password(self.service_name, self._account_key(page_id)) or ""
        except keyring.errors.KeyringError as exc:
            raise CredentialStorageError(
                "Could not read the Facebook access token from secure credential storage."
            ) from exc

    def delete_token(self, page_id: str) -> None:
        try:
            self._ensure_secure_backend()
            keyring.delete_password(self.service_name, self._account_key(page_id))
        except keyring.errors.PasswordDeleteError:
            return
        except (keyring.errors.KeyringError, CredentialStorageError) as exc:
            LOG.warning("Could not delete Facebook credential for page %s: %s", page_id, redact_secrets(str(exc)))


@dataclass(frozen=True)
class MediaValidationResult:
    valid: bool
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    width: int = 0
    height: int = 0
    duration: float = 0.0
    file_size: int = 0
    video_codec: str = ""
    audio_codec: str = ""
    fps: float = 0.0


def _parse_fps(raw: Any) -> float:
    text = str(raw or "").strip()
    if not text or text in {"0/0", "0"}:
        return 0.0
    if "/" in text:
        num, _, den = text.partition("/")
        try:
            n_val = float(num)
            d_val = float(den)
            return n_val / d_val if d_val > 0 else 0.0
        except ValueError:
            return 0.0
    try:
        return float(text)
    except ValueError:
        return 0.0


def validate_reel_media(path: Path | str, *, probe_fn: Callable[[Path], dict] = probe) -> MediaValidationResult:
    """Validate local media against official Facebook Reels requirements without modifying or re-encoding it."""
    target = Path(path)
    if not str(path or "").strip() or not target.exists():
        return MediaValidationResult(False, ("Selected clip is no longer available.",))
    if not target.is_file():
        return MediaValidationResult(False, ("Selected clip path is not a readable video file.",))
    try:
        file_size = target.stat().st_size
        with target.open("rb") as handle:
            head = handle.read(16)
    except OSError:
        return MediaValidationResult(False, ("Selected clip could not be read from disk.",))
    if file_size <= 0 or not head:
        return MediaValidationResult(False, ("Selected video file is empty.",), file_size=file_size)

    errors: list[str] = []
    warnings: list[str] = []

    if target.suffix.lower() not in REEL_SUPPORTED_CONTAINERS:
        errors.append(
            f"Unsupported file format '{target.suffix or 'unknown'}'. Facebook Reels require MP4 or MOV video files."
        )
    if file_size > REEL_MAX_FILE_SIZE_BYTES:
        errors.append("Selected video exceeds the 1 GB Facebook Reels direct upload size limit.")

    try:
        info = probe_fn(target)
    except Exception:
        return MediaValidationResult(
            False,
            ("Selected video could not be inspected with FFprobe. Verify the file is a valid MP4 video.",),
            file_size=file_size,
        )

    streams = info.get("streams") if isinstance(info, dict) else None
    if not isinstance(streams, list):
        streams = []
    video_stream = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"), None)
    audio_stream = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"), None)

    if video_stream is None:
        return MediaValidationResult(False, ("Selected file contains no video stream.",), file_size=file_size)

    width = int(video_stream.get("width") or 0)
    height = int(video_stream.get("height") or 0)
    # Account for 90/270 degree rotation metadata in side_data if present
    side_data = video_stream.get("side_data_list") or []
    for entry in side_data:
        if isinstance(entry, dict) and entry.get("rotation") in {90, -90, 270, -270, "90", "-90", "270", "-270"}:
            width, height = height, width
            break

    video_codec = str(video_stream.get("codec_name") or "").strip().lower()
    audio_codec = str(audio_stream.get("codec_name") or "").strip().lower() if audio_stream else ""
    fps = _parse_fps(video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate"))

    raw_dur = (info.get("format") or {}).get("duration") if isinstance(info, dict) else None
    if raw_dur is None:
        raw_dur = video_stream.get("duration")
    try:
        duration = float(raw_dur or 0.0)
    except (TypeError, ValueError):
        duration = 0.0

    if duration < REEL_MIN_DURATION_SECONDS:
        errors.append(f"Selected video is too short ({duration:.1f}s). Facebook Reels must be between 3 and 90 seconds.")
    elif duration > REEL_MAX_DURATION_SECONDS:
        errors.append(f"Selected video is too long ({duration:.1f}s). Facebook Reels must be between 3 and 90 seconds.")

    if width <= 0 or height <= 0:
        errors.append("Selected video dimensions could not be determined.")
    else:
        if height <= width:
            errors.append(
                f"Selected video is {width}×{height} (not vertical). Facebook Reels require vertical 9:16 video."
            )
        else:
            ratio = width / height
            # Standard 9:16 is 0.5625; allow tight vertical tolerance (0.50–0.63)
            if not (0.50 <= ratio <= 0.63):
                errors.append(
                    f"Selected video aspect ratio ({width}×{height}) does not match vertical 9:16 required for Facebook Reels."
                )
        if width < REEL_MIN_WIDTH or height < REEL_MIN_HEIGHT:
            errors.append(
                f"Selected video resolution ({width}×{height}) is below the 540×960 minimum for Facebook Reels."
            )

    if video_codec and video_codec not in REEL_SUPPORTED_VIDEO_CODECS:
        errors.append(
            f"Video codec '{video_codec}' is incompatible with Facebook Reels. Export as H.264 (MP4)."
        )
    if audio_codec and audio_codec not in REEL_SUPPORTED_AUDIO_CODECS:
        errors.append(
            f"Audio codec '{audio_codec}' is incompatible with Facebook Reels. Export with AAC audio."
        )
    if fps and (fps < 23.0 or fps > 61.0):
        warnings.append(f"Frame rate ({fps:.1f} fps) is outside the recommended 24–60 fps range for Facebook Reels.")

    return MediaValidationResult(
        valid=not errors,
        errors=tuple(errors),
        warnings=tuple(warnings),
        width=width,
        height=height,
        duration=duration,
        file_size=file_size,
        video_codec=video_codec,
        audio_codec=audio_codec,
        fps=fps,
    )


@dataclass(frozen=True)
class FacebookPageInfo:
    id: str
    name: str
    tasks: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()
    missing_permissions: tuple[str, ...] = ()
    can_publish: bool = True


@dataclass(frozen=True)
class FacebookPageVerification:
    primary_page: FacebookPageInfo
    discovered_pages: tuple[FacebookPageInfo, ...] = ()
    permissions: tuple[str, ...] = ()
    missing_permissions: tuple[str, ...] = ()
    diagnostics: tuple[str, ...] = ()


@dataclass(frozen=True)
class UploadSession:
    video_id: str
    upload_url: str


@dataclass(frozen=True)
class RemoteVideoStatus:
    video_id: str
    video_status: str = ""
    uploading_status: str = ""
    bytes_transferred: int = 0
    processing_status: str = ""
    publishing_status: str = ""
    publish_status: str = ""
    permalink_url: str = ""
    post_id: str = ""
    error_message: str = ""
    raw_summary: str = ""


class _StreamingFileReader:
    """Streams a local video file in bounded chunks while emitting real transfer progress and honoring cancellation."""

    def __init__(
        self,
        path: Path,
        *,
        offset: int = 0,
        progress_cb: Callable[[int, int, float], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        self.path = path
        self.offset = max(0, int(offset))
        self.total_size = path.stat().st_size
        self.remaining = max(0, self.total_size - self.offset)
        self._progress_cb = progress_cb
        self._cancel_event = cancel_event

    def __len__(self) -> int:
        return self.remaining

    def __iter__(self):
        sent_total = self.offset
        started = time.monotonic()
        last_report = 0.0
        with self.path.open("rb") as handle:
            if self.offset:
                handle.seek(self.offset)
            while True:
                if self._cancel_event is not None and self._cancel_event.is_set():
                    raise FacebookApiError("Upload cancelled.", retryable=True)
                chunk = handle.read(_UPLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                yield chunk
                sent_total += len(chunk)
                now = time.monotonic()
                if self._progress_cb is not None and (now - last_report >= 0.15 or sent_total >= self.total_size):
                    elapsed = max(0.001, now - started)
                    speed = (sent_total - self.offset) / elapsed
                    self._progress_cb(sent_total, self.total_size, speed)
                    last_report = now


def _translate_graph_error(
    status_code: int,
    payload: dict[str, Any] | None,
    raw_text: str,
    *,
    tokens: Iterable[str] = (),
    retry_after: str | None = None,
) -> FacebookApiError:
    err = (payload or {}).get("error") if isinstance(payload, dict) else None
    if not isinstance(err, dict):
        err = {}
    code = err.get("code")
    subcode = err.get("error_subcode")
    api_msg = str(err.get("message") or raw_text or f"HTTP {status_code}").strip()
    fbtrace = str(err.get("fbtrace_id") or "").strip()
    detail = redact_secrets(
        f"HTTP {status_code} code={code} subcode={subcode} trace={fbtrace}: {api_msg}",
        tokens,
    )

    retry_after_sec: int | None = None
    if retry_after:
        try:
            retry_after_sec = max(1, int(float(retry_after)))
        except ValueError:
            retry_after_sec = None

    low = api_msg.lower()
    if code == 190 or status_code == 401 or "expired" in low or "invalid oauth access token" in low:
        return FacebookApiError(
            "Reconnect your Facebook Page. Your access token is invalid or expired.",
            technical_detail=detail, code=code, subcode=subcode, http_status=status_code,
            retryable=False, auth_error=True,
        )
    if code in {10, 200, 210, 283} or status_code == 403 or "permission" in low or "pages_manage_posts" in low:
        return FacebookApiError(
            "Publishing permission is missing for this Facebook Page. Grant pages_manage_posts and CREATE_CONTENT access.",
            technical_detail=detail, code=code, subcode=subcode, http_status=status_code,
            retryable=False, auth_error=True,
        )
    if status_code == 429 or code in {4, 17, 32, 613} or "rate limit" in low or "too many" in low:
        return FacebookApiError(
            "Facebook rate limit reached. Wait before retrying this upload.",
            technical_detail=detail, code=code, subcode=subcode, http_status=status_code,
            retryable=True, rate_limited=True, retry_after_seconds=retry_after_sec or 60,
        )
    if "scheduled_publish_time" in low or ("schedule" in low and ("unsupported" in low or "not allowed" in low or "between" in low)):
        return FacebookApiError(
            "Scheduling is unavailable for this request or Page. Verify the time is between 10 minutes and 29 days ahead.",
            technical_detail=detail, code=code, subcode=subcode, http_status=status_code,
            retryable=False, scheduling_unsupported=True,
        )
    if status_code >= 500 or code in {1, 2}:
        return FacebookApiError(
            "Facebook temporarily returned a server error. You can safely retry.",
            technical_detail=detail, code=code, subcode=subcode, http_status=status_code,
            retryable=True,
        )
    return FacebookApiError(
        "Facebook rejected the publishing request. Expand technical details for more information.",
        technical_detail=detail, code=code, subcode=subcode, http_status=status_code,
        retryable=False,
    )


class FacebookReelsClient:
    """Thin, testable HTTP adapter for Meta Graph API Facebook Reels endpoints."""

    def __init__(
        self,
        *,
        api_version: str = FACEBOOK_GRAPH_API_VERSION,
        session: requests.Session | None = None,
        timeout: tuple[float, float] = (15.0, 60.0),
        upload_timeout: tuple[float, float] = (20.0, 300.0),
    ) -> None:
        self.api_version = api_version
        self._session = session or requests.Session()
        self.timeout = timeout
        self.upload_timeout = upload_timeout

    @property
    def graph_base(self) -> str:
        return f"https://{FACEBOOK_GRAPH_HOST}/{self.api_version}"

    def _request_json(
        self,
        method: str,
        url: str,
        *,
        token: str,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: tuple[float, float] | None = None,
        auth_scheme: str = "Bearer",
        allowed_hosts: frozenset[str] = frozenset({FACEBOOK_GRAPH_HOST}),
    ) -> dict[str, Any]:
        safe_url = validate_facebook_url(url, allowed_hosts=allowed_hosts)
        req_headers = {"Authorization": f"{auth_scheme} {token}"}
        if headers:
            req_headers.update(headers)
        try:
            response = self._session.request(
                method,
                safe_url,
                params=params,
                data=data,
                headers=req_headers,
                timeout=timeout or self.timeout,
            )
        except requests.Timeout as exc:
            raise FacebookApiError(
                "Connection to Facebook timed out.",
                technical_detail=redact_secrets(str(exc), (token,)),
                retryable=True,
                ambiguous=True,
            ) from exc
        except requests.RequestException as exc:
            raise FacebookApiError(
                "Could not reach Facebook. Check your internet connection.",
                technical_detail=redact_secrets(str(exc), (token,)),
                retryable=True,
                ambiguous=True,
            ) from exc

        payload: dict[str, Any] | None = None
        try:
            parsed = response.json()
            if isinstance(parsed, dict):
                payload = parsed
        except ValueError:
            payload = None

        if response.status_code >= 400 or (payload and "error" in payload):
            raise _translate_graph_error(
                response.status_code,
                payload,
                response.text[:400],
                tokens=(token,),
                retry_after=response.headers.get("Retry-After"),
            )
        return payload if payload is not None else {}

    def verify_page_connection(self, page_id: str, token: str) -> FacebookPageVerification:
        """Verify token validity, actual Facebook Page identity, tasks, and available permissions."""
        clean_page_id = validate_page_id(page_id)
        clean_token = str(token or "").strip()
        if not clean_token:
            raise ValueError("Enter a Facebook Page Access Token.")

        # 1. Verify actual Page identity and tasks directly.
        page_data = self._request_json(
            "GET",
            f"{self.graph_base}/{clean_page_id}",
            token=clean_token,
            params={"fields": "id,name,tasks"},
        )
        verified_id = str(page_data.get("id") or "").strip()
        verified_name = str(page_data.get("name") or "").strip()
        if not verified_id or not verified_name:
            raise FacebookApiError(
                "Could not verify the Facebook Page identity. Check the Page ID and Page Access Token.",
                technical_detail=f"Missing id/name in response for page {clean_page_id}",
                auth_error=True,
            )
        raw_tasks = page_data.get("tasks")
        tasks = tuple(str(t).strip() for t in raw_tasks if str(t).strip()) if isinstance(raw_tasks, list) else ()

        diagnostics: list[str] = [f"Verified Page: {verified_name} (ID: {verified_id}) via Graph API {self.api_version}."]

        # 2. Best-effort permission check via /me/permissions.
        granted_perms: list[str] = []
        missing_perms: list[str] = []
        try:
            perm_data = self._request_json(
                "GET",
                f"{self.graph_base}/me/permissions",
                token=clean_token,
            )
            rows = perm_data.get("data") if isinstance(perm_data.get("data"), list) else []
            for row in rows:
                if isinstance(row, dict) and row.get("status") == "granted" and row.get("permission"):
                    granted_perms.append(str(row["permission"]))
            if granted_perms:
                missing_perms = [p for p in REQUIRED_FACEBOOK_PERMISSIONS if p not in granted_perms]
                diagnostics.append(f"Granted permissions: {', '.join(sorted(set(granted_perms)))}.")
                if missing_perms:
                    diagnostics.append(f"Missing recommended permissions: {', '.join(missing_perms)}.")
        except FacebookApiError as exc:
            # Page Access Tokens frequently cannot query /me/permissions directly; record diagnostic without failing.
            diagnostics.append(f"Permission inspection unavailable for this token type ({exc.code or exc.http_status or 'limited'}).")

        # 3. Best-effort Page discovery via /me/accounts (only when token type supports it).
        discovered: list[FacebookPageInfo] = []
        try:
            acct_data = self._request_json(
                "GET",
                f"{self.graph_base}/me/accounts",
                token=clean_token,
                params={"fields": "id,name,tasks"},
            )
            rows = acct_data.get("data") if isinstance(acct_data.get("data"), list) else []
            for row in rows:
                if isinstance(row, dict) and row.get("id") and row.get("name"):
                    r_tasks = tuple(str(t) for t in (row.get("tasks") or ()) if str(t).strip())
                    discovered.append(
                        FacebookPageInfo(
                            id=str(row["id"]).strip(),
                            name=str(row["name"]).strip(),
                            tasks=r_tasks,
                            permissions=tuple(sorted(set(granted_perms))),
                            missing_permissions=tuple(missing_perms),
                            can_publish=(not r_tasks or bool(REQUIRED_PAGE_TASKS & set(r_tasks))),
                        )
                    )
        except FacebookApiError:
            # Expected for single-Page Access Tokens.
            pass

        can_publish = (not tasks or bool(REQUIRED_PAGE_TASKS & set(tasks))) and ("pages_manage_posts" not in missing_perms)
        if tasks and not (REQUIRED_PAGE_TASKS & set(tasks)):
            diagnostics.append("Page role is missing CREATE_CONTENT task required to publish Reels.")
        elif tasks:
            diagnostics.append(f"Page tasks: {', '.join(tasks)}.")

        primary = FacebookPageInfo(
            id=verified_id,
            name=verified_name,
            tasks=tasks,
            permissions=tuple(sorted(set(granted_perms))),
            missing_permissions=tuple(missing_perms),
            can_publish=can_publish,
        )
        if not any(p.id == primary.id for p in discovered):
            discovered.insert(0, primary)

        return FacebookPageVerification(
            primary_page=primary,
            discovered_pages=tuple(discovered),
            permissions=tuple(sorted(set(granted_perms))),
            missing_permissions=tuple(missing_perms),
            diagnostics=tuple(diagnostics),
        )

    def start_upload_session(self, page_id: str, token: str) -> UploadSession:
        """Step 1: POST /{page_id}/video_reels?upload_phase=start -> video_id + validated rupload URL."""
        clean_page_id = validate_page_id(page_id)
        data = self._request_json(
            "POST",
            f"{self.graph_base}/{clean_page_id}/video_reels",
            token=token,
            data={"upload_phase": "start"},
        )
        video_id = str(data.get("video_id") or "").strip()
        upload_url = str(data.get("upload_url") or "").strip()
        if not video_id or not upload_url:
            raise FacebookApiError(
                "Facebook did not return a valid Reels upload session.",
                technical_detail=f"Missing video_id or upload_url in start response keys={sorted(data.keys())}",
                retryable=True,
            )
        safe_upload_url = validate_facebook_url(upload_url, allowed_hosts=frozenset({FACEBOOK_RUPLOAD_HOST}))
        return UploadSession(video_id=video_id, upload_url=safe_upload_url)

    def upload_video_file(
        self,
        upload_url: str,
        token: str,
        file_path: Path,
        *,
        offset: int = 0,
        progress_cb: Callable[[int, int, float], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Step 2: Stream local video binary to Meta's rupload.facebook.com endpoint."""
        safe_url = validate_facebook_url(upload_url, allowed_hosts=frozenset({FACEBOOK_RUPLOAD_HOST}))
        if not file_path.is_file():
            raise FacebookApiError("Selected clip is no longer available.", retryable=False)
        file_size = file_path.stat().st_size
        reader = _StreamingFileReader(
            file_path,
            offset=offset,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
        )
        headers = {
            "Authorization": f"OAuth {token}",
            "offset": str(max(0, int(offset))),
            "file_size": str(file_size),
            "Content-Type": "application/octet-stream",
        }
        try:
            response = self._session.post(
                safe_url,
                headers=headers,
                data=reader,
                timeout=self.upload_timeout,
            )
        except FacebookApiError:
            raise
        except requests.Timeout as exc:
            raise FacebookApiError(
                "Upload interrupted because the connection timed out.",
                technical_detail=redact_secrets(str(exc), (token,)),
                retryable=True,
                ambiguous=True,
            ) from exc
        except requests.RequestException as exc:
            raise FacebookApiError(
                "Upload interrupted due to a network error.",
                technical_detail=redact_secrets(str(exc), (token,)),
                retryable=True,
                ambiguous=True,
            ) from exc

        payload: dict[str, Any] | None = None
        try:
            parsed = response.json()
            if isinstance(parsed, dict):
                payload = parsed
        except ValueError:
            payload = None

        if response.status_code >= 400 or (payload and "error" in payload):
            raise _translate_graph_error(
                response.status_code,
                payload,
                response.text[:400],
                tokens=(token,),
                retry_after=response.headers.get("Retry-After"),
            )
        if progress_cb is not None:
            progress_cb(file_size, file_size, 0.0)
        return payload if payload is not None else {"success": True}

    def finish_upload(
        self,
        page_id: str,
        token: str,
        video_id: str,
        *,
        description: str = "",
        video_state: str = "PUBLISHED",
        scheduled_publish_time: int | None = None,
    ) -> dict[str, Any]:
        """Step 3: POST /{page_id}/video_reels with upload_phase=finish and verified publishing state."""
        clean_page_id = validate_page_id(page_id)
        if video_state not in {"PUBLISHED", "SCHEDULED", "DRAFT"}:
            raise ValueError(f"Unsupported Facebook Reel video_state: {video_state!r}")
        form: dict[str, Any] = {
            "upload_phase": "finish",
            "video_id": str(video_id).strip(),
            "video_state": video_state,
        }
        if description.strip():
            form["description"] = description.strip()
        if video_state == "SCHEDULED":
            if scheduled_publish_time is None:
                raise ValueError("scheduled_publish_time is required when video_state is SCHEDULED.")
            form["scheduled_publish_time"] = str(int(scheduled_publish_time))
        return self._request_json(
            "POST",
            f"{self.graph_base}/{clean_page_id}/video_reels",
            token=token,
            data=form,
        )

    def get_video_status(self, video_id: str, token: str) -> RemoteVideoStatus:
        """Step 4: GET /{video_id}?fields=status,permalink_url,post_id for processing & publication reconciliation."""
        clean_vid = str(video_id or "").strip()
        data = self._request_json(
            "GET",
            f"{self.graph_base}/{clean_vid}",
            token=token,
            params={"fields": "status,permalink_url,post_id"},
        )
        status_block = data.get("status") if isinstance(data.get("status"), dict) else {}
        uploading = status_block.get("uploading_phase") if isinstance(status_block.get("uploading_phase"), dict) else {}
        processing = status_block.get("processing_phase") if isinstance(status_block.get("processing_phase"), dict) else {}
        publishing = status_block.get("publishing_phase") if isinstance(status_block.get("publishing_phase"), dict) else {}

        err_msg = ""
        for phase in (uploading, processing, publishing):
            errors = phase.get("errors")
            if isinstance(errors, list) and errors:
                first = errors[0]
                err_msg = str(first.get("message") if isinstance(first, dict) else first)
                break
            err_obj = phase.get("error")
            if isinstance(err_obj, dict) and err_obj.get("message"):
                err_msg = str(err_obj["message"])
                break

        try:
            bytes_transferred = int(uploading.get("bytes_transferred") or 0)
        except (TypeError, ValueError):
            bytes_transferred = 0

        video_status = str(status_block.get("video_status") or "").strip().lower()
        up_status = str(uploading.get("status") or "").strip().lower()
        proc_status = str(processing.get("status") or "").strip().lower()
        pub_status = str(publishing.get("status") or "").strip().lower()
        publish_state = str(publishing.get("publish_status") or "").strip().lower()
        permalink = normalize_permalink_url(str(data.get("permalink_url") or ""))
        post_id = str(data.get("post_id") or publishing.get("post_id") or "").strip()

        summary_parts = [
            f"video={video_status}" if video_status else "",
            f"upload={up_status}" if up_status else "",
            f"processing={proc_status}" if proc_status else "",
            f"publishing={publish_state or pub_status}" if (publish_state or pub_status) else "",
        ]
        summary = ", ".join(p for p in summary_parts if p) or "status received"

        return RemoteVideoStatus(
            video_id=clean_vid,
            video_status=video_status,
            uploading_status=up_status,
            bytes_transferred=bytes_transferred,
            processing_status=proc_status,
            publishing_status=pub_status,
            publish_status=publish_state,
            permalink_url=permalink,
            post_id=post_id,
            error_message=redact_secrets(err_msg, (token,)),
            raw_summary=summary,
        )
