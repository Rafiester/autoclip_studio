from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from subprocess import CalledProcessError
from tempfile import NamedTemporaryFile
from time import time
from urllib.parse import quote, urlsplit

import requests

from .download_state import DEFAULT_AUTH_INSTRUCTIONS, download_coordinator, format_cooldown
from .heatmap import parse_heatmap
from .media import parse_retry_after, youtube_id, youtube_watch_url, yt_dlp_command
from .paths import CACHE_DIR
from .process import ProcessManager


_CACHE_TTL = 24 * 60 * 60
_CACHE_SCHEMA_VERSION = 2
_MAX_THUMBNAIL_BYTES = 3 * 1024 * 1024
_METADATA_FIELDS = "%(.{id,title,channel,uploader,duration,view_count,upload_date,availability,formats,thumbnails,thumbnail,heatmap,subtitles,automatic_captions,language})j"
_SESSION_LOCAL = threading.local()


def _http_session() -> requests.Session:
    """Return a per-thread persistent requests.Session for HTTP keep-alive connection reuse."""
    session = getattr(_SESSION_LOCAL, "session", None)
    if session is None:
        session = requests.Session()
        session.headers.update({"User-Agent": "AutoClipStudio/1.0"})
        _SESSION_LOCAL.session = session
    return session


def direct_thumbnail_urls(video_id: str) -> list[str]:
    """Return fast official YouTube CDN thumbnail candidates for immediate parallel loading."""
    return [
        f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        f"https://i.ytimg.com/vi/{video_id}/hq720.jpg",
        f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg",
    ]


def fetch_youtube_oembed(video_id: str, manager: ProcessManager) -> tuple[str, str] | None:
    """Fetch fast official YouTube oEmbed title/channel (~100-200ms) without spawning yt-dlp."""
    manager.check_cancelled()
    allowed, _cat, _rem, _until = download_coordinator().check_request_allowed(video_id)
    if not allowed:
        return None
    watch_url = youtube_watch_url(video_id)
    endpoint = f"https://www.youtube.com/oembed?url={quote(watch_url, safe='')}&format=json"
    try:
        resp = _http_session().get(endpoint, timeout=(2.0, 2.5), allow_redirects=False)
        manager.check_cancelled()
        if resp.status_code != 200:
            return None
        payload = resp.json()
        if not isinstance(payload, dict):
            return None
        title = " ".join(str(payload.get("title") or "").split())
        channel = " ".join(str(payload.get("author_name") or "").split())
        if not title:
            return None
        return title, channel
    except (requests.RequestException, ValueError, TypeError):
        return None


class YouTubeMetadataError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        category: str = "unknown",
        temporary: bool = False,
        retry_after_seconds: float | None = None,
        retry_after_epoch: float | None = None,
    ) -> None:
        self.category = category
        self.temporary = temporary
        self.retry_after_seconds = retry_after_seconds
        self.retry_after_epoch = retry_after_epoch
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class YouTubeMetadata:
    video_id: str
    title: str
    channel: str
    duration: int | None
    resolution: str
    view_count: int | None
    upload_date: str | None
    heatmap: tuple[dict[str, float], ...] = ()
    subtitle_languages: tuple[str, ...] = ()
    auto_caption_languages: tuple[str, ...] = ()
    language: str = ""
    fetched_at: float = 0.0

    @property
    def has_heatmap(self) -> bool:
        return (not self.fetched_at or time() - self.fetched_at <= _CACHE_TTL) and bool(
            parse_heatmap(self.heatmap, duration=self.duration)
        )

    @property
    def has_subtitles(self) -> bool:
        return bool(self.subtitle_languages or self.auto_caption_languages)


def _nonnegative_int(value: object) -> int | None:
    if type(value) in (int, float) and 0 <= value < float("inf"):
        return int(value)
    return None


def _highest_resolution(info: dict) -> str:
    dimensions = []
    for stream in info.get("formats") or [info]:
        if stream.get("vcodec") == "none" or stream.get("protocol") == "mhtml" or stream.get("has_drm"):
            continue
        width, height = (_nonnegative_int(stream.get(key)) for key in ("width", "height"))
        if width and height:
            dimensions.append((width, height))
    if not dimensions:
        return ""
    width, height = max(dimensions, key=lambda size: (size[0] * size[1], size[1]))
    return f"{width} × {height}"


def _date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _is_bot_verification_error(output: str) -> bool:
    detail = output.casefold()
    return any(
        tok in detail
        for tok in ("sign in to confirm", "confirm you’re not a bot", "confirm you're not a bot")
    )


def _classify_extraction_error(output: str) -> tuple[str, str, bool]:
    """Return `(message, category, is_temporary)` keeping 429/auth separate from permanent unavailability."""
    detail = output.casefold()
    if any(word in detail for word in ("http error 429", "429: too many requests", "too many requests", "rate limit")):
        return (
            "YouTube temporarily rate-limited requests (HTTP 429 Too Many Requests). Wait briefly before retrying.",
            "http_429",
            True,
        )
    if "private video" in detail or "this video is private" in detail:
        return "This YouTube video is private.", "private", False
    if any(word in detail for word in ("sign in", "log in", "login required", "confirm you’re not a bot", "confirm you're not a bot")):
        return "YouTube requires sign-in or verification for this video.", "auth_required", True
    if any(word in detail for word in ("video unavailable", "video is unavailable", "not available", "removed", "copyright",
                                        "has been terminated", "members-only")):
        return "This YouTube video is unavailable.", "unavailable", False
    if any(word in detail for word in ("timed out", "network", "connection", "unable to download",
                                        "getaddrinfo", "certificate", "http error", "winerror")):
        return "Could not reach YouTube. Check your connection and retry.", "network_error", True
    return "YouTube metadata could not be retrieved. Retry or check the link in your browser.", "unknown", True


def _extraction_error(output: str) -> str:
    return _classify_extraction_error(output)[0]


def _thumbnail_urls(info: dict) -> list[str]:
    def rank(item: dict) -> float:
        width = item.get("width") or 0
        name = str(item.get("id", ""))
        return max(width, 1280 if "maxres" in name else 0)

    ranked = sorted(info.get("thumbnails") or [], key=rank, reverse=True)
    candidates = dict.fromkeys([item.get("url") for item in ranked] + [info.get("thumbnail")])
    urls = []
    for url in candidates:
        if not isinstance(url, str):
            continue
        parsed = urlsplit(url)
        if parsed.scheme == "https" and parsed.hostname in {"i.ytimg.com", "i9.ytimg.com", "img.youtube.com"}:
            urls.append(url)
    return urls


def _fetch_thumbnail(urls: list[str], manager: ProcessManager) -> bytes:
    session = _http_session()
    for url in urls[:3]:
        manager.check_cancelled()
        try:
            with session.get(url, stream=True, timeout=(2.5, 3.0), allow_redirects=False) as result:
                if result.status_code != 200 or not result.headers.get("Content-Type", "").startswith("image/"):
                    continue
                data = bytearray()
                for chunk in result.iter_content(32 * 1024):
                    manager.check_cancelled()
                    data.extend(chunk)
                    if len(data) > _MAX_THUMBNAIL_BYTES:
                        break
                else:
                    if data:
                        return bytes(data)
        except requests.RequestException:
            continue
    return b""


def _save_cache(path: Path, data: bytes) -> None:
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as pending:
            temporary = Path(pending.name)
            pending.write(data)
        temporary.replace(path)
    except OSError:
        pass
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def _extract(video_id: str, manager: ProcessManager, *, explicit_retry: bool = False) -> tuple[YouTubeMetadata, list[str]]:
    coordinator = download_coordinator()
    allowed, block_cat, remaining, until = coordinator.check_request_allowed(
        video_id, allow_explicit_auth_retry=explicit_retry,
    )
    if not allowed:
        if block_cat == "http_429":
            raise YouTubeMetadataError(
                f"YouTube rate limit cooldown active. Retry available in {format_cooldown(remaining)}.",
                category="http_429",
                temporary=True,
                retry_after_seconds=remaining,
                retry_after_epoch=until,
            )
        raise YouTubeMetadataError(
            "YouTube requires sign-in or verification. Automatic metadata lookups are paused.",
            category="auth_required",
            temporary=True,
        )

    base_cmd = yt_dlp_command() + [
        "--ignore-config", "--no-warnings", "--no-playlist", "--skip-download", "--simulate", "--print", _METADATA_FIELDS,
        "--ignore-no-formats-error", "--socket-timeout", "8", "--retries", "1", "--extractor-retries", "1",
        "--encoding", "utf-8",
    ]
    watch_url = youtube_watch_url(video_id)
    fast_cmd = [*base_cmd, "--extractor-args", "youtube:player_skip=js", watch_url]
    try:
        output = manager.run(fast_cmd, output_tail=24).stdout
    except CalledProcessError as error:
        raw = error.output or ""
        msg, category, temporary = _classify_extraction_error(raw)
        if category == "unknown":
            # Retry once without player_skip=js if extraction unexpectedly required full JS evaluation.
            try:
                output = manager.run([*base_cmd, watch_url], output_tail=24).stdout
            except CalledProcessError as full_error:
                raw = full_error.output or ""
                msg, category, temporary = _classify_extraction_error(raw)
                if category == "http_429":
                    retry_after = parse_retry_after(raw)
                    until, cooldown = coordinator.record_rate_limit(video_id, retry_after_seconds=retry_after)
                    raise YouTubeMetadataError(
                        f"YouTube rate-limited metadata extraction (HTTP 429). Retry available in {format_cooldown(cooldown)}.",
                        category="http_429",
                        temporary=True,
                        retry_after_seconds=cooldown,
                        retry_after_epoch=until,
                    ) from full_error
                if category == "auth_required" and _is_bot_verification_error(raw):
                    coordinator.record_auth_required(video_id, DEFAULT_AUTH_INSTRUCTIONS, supplemental=True)
                raise YouTubeMetadataError(msg, category=category, temporary=temporary) from full_error
        else:
            if category == "http_429":
                retry_after = parse_retry_after(raw)
                until, cooldown = coordinator.record_rate_limit(video_id, retry_after_seconds=retry_after)
                raise YouTubeMetadataError(
                    f"YouTube rate-limited metadata extraction (HTTP 429). Retry available in {format_cooldown(cooldown)}.",
                    category="http_429",
                    temporary=True,
                    retry_after_seconds=cooldown,
                    retry_after_epoch=until,
                ) from error
            if category == "auth_required" and _is_bot_verification_error(raw):
                coordinator.record_auth_required(video_id, DEFAULT_AUTH_INSTRUCTIONS, supplemental=True)
            raise YouTubeMetadataError(msg, category=category, temporary=temporary) from error
    lines = output.splitlines()
    info = next((line for line in reversed(lines) if line.startswith("{")), "")
    diagnostics = "\n".join(line for line in lines if line != info)
    try:
        data = json.loads(info)
    except ValueError:
        msg, category, temporary = _classify_extraction_error(diagnostics)
        if category == "http_429":
            until, cooldown = coordinator.record_rate_limit(video_id, retry_after_seconds=parse_retry_after(diagnostics))
            raise YouTubeMetadataError(
                f"YouTube rate-limited metadata extraction (HTTP 429). Retry available in {format_cooldown(cooldown)}.",
                category="http_429",
                temporary=True,
                retry_after_seconds=cooldown,
                retry_after_epoch=until,
            ) from None
        if category == "auth_required" and _is_bot_verification_error(diagnostics):
            coordinator.record_auth_required(video_id, DEFAULT_AUTH_INSTRUCTIONS, supplemental=True)
        raise YouTubeMetadataError(msg, category=category, temporary=temporary) from None
    availability = data.get("availability")
    if availability == "private":
        raise YouTubeMetadataError("This YouTube video is private.", category="private", temporary=False)
    if availability == "needs_auth":
        raise YouTubeMetadataError(
            "YouTube requires sign-in or verification for this video.", category="auth_required", temporary=True,
        )
    if availability in {"subscriber_only", "premium_only"}:
        raise YouTubeMetadataError(
            "This YouTube video is unavailable without the required membership.", category="unavailable", temporary=False,
        )
    if data.get("id") != video_id or "entries" in data or not data.get("title"):
        raise YouTubeMetadataError("This YouTube video is unavailable.", category="unavailable", temporary=False)
    title = " ".join(data["title"].split())
    if not title or title == f"youtube video #{video_id}":
        msg, category, temporary = _classify_extraction_error(diagnostics)
        raise YouTubeMetadataError(msg, category=category, temporary=temporary)
    duration_val = _nonnegative_int(data.get("duration"))
    heatmap_points = parse_heatmap(data.get("heatmap"), duration=duration_val)
    heatmap_dicts = tuple(pt.to_dict() for pt in heatmap_points)

    def _lang_keys(mapping: object) -> tuple[str, ...]:
        if not isinstance(mapping, dict):
            return ()
        return tuple(
            str(k) for k, v in mapping.items()
            if isinstance(k, str) and k.strip() and k != "live_chat" and isinstance(v, list) and v
        )

    metadata = YouTubeMetadata(
        video_id, title, data.get("channel") or data.get("uploader") or "",
        duration_val, _highest_resolution(data),
        _nonnegative_int(data.get("view_count")), _date(data.get("upload_date")),
        heatmap=heatmap_dicts,
        subtitle_languages=_lang_keys(data.get("subtitles")),
        auto_caption_languages=_lang_keys(data.get("automatic_captions")),
        language=str(data.get("language") or "").strip(),
        fetched_at=time(),
    )
    coordinator.record_success(video_id)
    return metadata, _thumbnail_urls(data)


def fetch_youtube_metadata(
    video_id: str,
    manager: ProcessManager,
    *,
    cache_dir: Path | None = None,
    explicit_retry: bool = False,
    include_thumbnail: bool = True,
) -> tuple[YouTubeMetadata, bytes]:
    if youtube_id(youtube_watch_url(video_id)) != video_id:
        raise YouTubeMetadataError("Enter a complete link to a YouTube video or Short.", category="invalid_url")
    manager.check_cancelled()
    cache = cache_dir if cache_dir is not None else CACHE_DIR / "youtube-metadata"
    record_path, thumbnail_path = cache / f"{video_id}.json", cache / f"{video_id}.thumb"

    def _read_cached_record() -> tuple[YouTubeMetadata, list[str]]:
        if time() - record_path.stat().st_mtime > _CACHE_TTL:
            raise ValueError("Expired metadata")
        record = json.loads(record_path.read_bytes())
        if int(record.get("schema_version") or 1) < _CACHE_SCHEMA_VERSION:
            raise ValueError("Upgrade cached metadata to include heatmap and subtitle tracks")
        raw_meta = dict(record["metadata"])
        raw_meta.setdefault("fetched_at", record_path.stat().st_mtime)
        raw_meta["heatmap"] = tuple(raw_meta.get("heatmap") or ())
        raw_meta["subtitle_languages"] = tuple(raw_meta.get("subtitle_languages") or ())
        raw_meta["auto_caption_languages"] = tuple(raw_meta.get("auto_caption_languages") or ())
        metadata = YouTubeMetadata(**raw_meta)
        if metadata.video_id != video_id:
            raise ValueError("Cached video ID mismatch")
        return metadata, record["thumbnails"]

    def _load_or_extract() -> tuple[YouTubeMetadata, list[str]]:
        try:
            return _read_cached_record()
        except (OSError, ValueError, TypeError, KeyError):
            pass
        metadata, urls = _extract(video_id, manager, explicit_retry=explicit_retry)
        manager.check_cancelled()
        _save_cache(
            record_path,
            json.dumps({
                "schema_version": _CACHE_SCHEMA_VERSION,
                "metadata": asdict(metadata),
                "thumbnails": urls,
            }).encode("utf-8"),
        )
        return metadata, urls

    # Deduplicate simultaneous in-flight metadata extractions for the same video ID + cache root.
    flight_key = f"meta:{cache.resolve()}:{video_id}"
    try:
        metadata, urls = _read_cached_record()
    except (OSError, ValueError, TypeError, KeyError):
        metadata, urls = download_coordinator().deduplicate_extraction(
            flight_key, _load_or_extract, check_cancelled=manager.check_cancelled,
        )
    if not include_thumbnail:
        manager.check_cancelled()
        return metadata, b""
    try:
        thumbnail = thumbnail_path.read_bytes()
    except OSError:
        thumbnail = b""
    if not thumbnail:
        thumbnail = _fetch_thumbnail(urls, manager)
        if thumbnail:
            _save_cache(thumbnail_path, thumbnail)
    manager.check_cancelled()
    return metadata, thumbnail
