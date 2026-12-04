"""Inspect existing storage and restrict cleanup to files owned by AutoClip Studio."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat

from .clip_cleanup import delete_clips_transaction, move_path_to_trash
from .database import Database
from .diagnostics import LOG
from .media import MEDIA_EXTENSIONS, youtube_id
from .paths import APP_ROOT, CACHE_DIR, DATA_ROOT, OUTPUT_DIR


CATEGORIES = {
    "downloads": ("Downloaded Videos", "Cached source videos used for faster project reuse."),
    "transcripts": ("Transcript Cache", "Saved speech and subtitle data used to avoid repeating transcription."),
    "analysis": ("Analysis Cache", "Reusable highlight, replay, and tracking data."),
    "temporary": ("Temporary Files", "Unused render and caption preview files."),
}
_DOWNLOAD_KEY = r"(?:[\w-]{11}|url-[0-9a-f]{24})"
_VIDEO_NAME = r"[0-9]{2,}-[a-z0-9-]+\.mp4"
_PROTECTED_STATES = {"queued", "processing", "paused", "analysis_failed", "auth_required", "rate_limited"}
_PATTERNS = {
    "transcripts": ("transcripts", r"(?:[a-f0-9]{20}|[a-f0-9]{32})\.json"),
    "manual-transcripts": ("transcripts", r"[a-f0-9]{32}\.json"),
    "youtube-subtitles": ("transcripts", r"[\w-]{11}_[\w-]+_(?:manual|auto)\.json"),
    "highlights": ("analysis", r"(?:[a-f0-9]{32}|smart-[a-f0-9]{64})\.json"),
    "manual-director": ("analysis", r"[a-f0-9]{32}\.json"),
    "tracking": ("analysis", r"[a-f0-9]{32}\.json"),
    "youtube-metadata": ("analysis", r"[\w-]{11}\.(?:json|thumb)"),
    "caption-previews": ("temporary", r"[a-z0-9-]+-[a-f0-9]{16}\.mp4"),
    "manual-effect-previews": ("temporary", r"(?:fx|tr)-[a-f0-9]{24}\.mp4"),
    "manual-asset-thumbs": ("temporary", r"[a-z0-9_-]+-[a-f0-9]{12}\.png"),
}


def format_storage_bytes(size: int) -> str:
    """Use decimal storage units, as reported by the operating system."""
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1000 or unit == "TB":
            return f"{value:.0f} B" if unit == "B" else f"{value:.1f}".removesuffix(".0") + f" {unit}"
        value /= 1000
    raise AssertionError("No storage unit")


class UnsafePath(OSError):
    pass


def _safe_stat(path: Path) -> os.stat_result:
    """Reject traversal and every link/reparse component, including the root itself."""
    if not path.is_absolute() or ".." in path.parts:
        raise UnsafePath("Unexpected path")
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise UnsafePath("Linked path")
        if part != path and not stat.S_ISDIR(info.st_mode):
            raise UnsafePath("Unexpected ancestor")
    return info


def _key(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _json_object(value: str) -> dict:
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def _path(raw: str) -> Path | None:
    if not isinstance(raw, str) or not raw or "\x00" in raw or "://" in raw:
        return None
    try:
        return Path(raw).expanduser().absolute()
    except (OSError, RuntimeError, ValueError):
        return None


def _refs(raw: str) -> set[Path]:
    try:
        path = _path(raw)
        return {path, path.resolve()} if path is not None else set()
    except (OSError, RuntimeError, ValueError):
        return set()


@dataclass(frozen=True, slots=True)
class StorageFile:
    path: Path
    identity: tuple[int, int, int, int, int]

    @property
    def size(self) -> int:
        return self.identity[2]

    def unchanged(self) -> bool:
        info = _safe_stat(self.path)
        return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and _key(info) == self.identity


@dataclass(slots=True)
class Usage:
    size: int = 0
    count: int = 0

    def add(self, size: int) -> None:
        self.size += size
        self.count += 1


@dataclass(slots=True)
class StorageSnapshot:
    scanned_at: datetime = field(default_factory=lambda: datetime.now().astimezone())
    cache: dict[str, Usage] = field(default_factory=lambda: {key: Usage() for key in CATEGORIES})
    candidates: dict[str, list[StorageFile]] = field(default_factory=lambda: {key: [] for key in CATEGORIES})
    protected: Usage = field(default_factory=Usage)
    videos: Usage = field(default_factory=Usage)
    assets: Usage = field(default_factory=Usage)
    generated: dict[str, dict] = field(default_factory=dict)
    generated_files: dict[Path, StorageFile] = field(default_factory=dict)
    manifests: dict[Path, StorageFile] = field(default_factory=dict)
    available: list[tuple[str, int]] = field(default_factory=list)
    missing: int = 0
    inaccessible: int = 0
    excluded_clips: int = 0
    publishing_protected_clips: int = 0
    library_count: int = 0
    active_project: bool = False

    @property
    def cache_size(self) -> int:
        return sum(usage.size for usage in self.cache.values())

    @property
    def generated_size(self) -> int:
        return self.videos.size + self.assets.size

    @property
    def total(self) -> int:
        return self.cache_size + self.generated_size + self.protected.size


@dataclass(slots=True)
class CleanupResult:
    files: int = 0
    bytes: int = 0
    skipped: int = 0
    failed: int = 0
    deleted_ids: list[str] = field(default_factory=list)
    missing_records: int = 0
    in_trash: bool = False


class StorageService:
    def __init__(self, database: Database, *, data: Path = DATA_ROOT, cache: Path = CACHE_DIR,
                 output: Path = OUTPUT_DIR) -> None:
        self.db = database
        self.data, self.cache, self.output = data.absolute(), cache.absolute(), output.absolute()

    def _cache_category(self, path: Path, retry_ids: set[str]) -> str | None:
        parts = path.relative_to(self.cache).parts
        if len(parts) == 2 and parts[0] in _PATTERNS:
            category, pattern = _PATTERNS[parts[0]]
            if re.fullmatch(pattern, parts[1]):
                return category
        if len(parts) == 2 and parts[0] == "downloads":
            if path.suffix.lower() in MEDIA_EXTENSIONS and re.fullmatch(_DOWNLOAD_KEY, path.stem):
                return "downloads"
        if (len(parts) == 3 and parts[0] == "yt-dlp" and re.fullmatch(r"[\w-]+", parts[1])
                and re.fullmatch(r"[\w.%-]+\.json", parts[2])):
            return "analysis"
        if len(parts) == 3 and parts[0] == "caption-previews" and re.fullmatch(r"caption-preview-[\w-]+", parts[1]):
            if parts[2] in {"captions.ass", "preview.mp4"}:
                return "temporary"
        if len(parts) == 4 and parts[0] == "jobs" and parts[1] not in retry_ids:
            if re.fullmatch(r"[0-9a-f]{32}", parts[1]):
                if re.fullmatch(r"clip-[0-9]+", parts[2]) and parts[3] == "captions.ass":
                    return "temporary"
                if parts[2] == "download" and path.suffix.lower() in MEDIA_EXTENSIONS and re.fullmatch(_DOWNLOAD_KEY, path.stem):
                    return "temporary"
        return None

    def _walk(self, root: Path, snapshot: StorageSnapshot, directories: set[Path]):
        stack = [root]
        while stack:
            folder = stack.pop()
            if folder in directories:
                continue
            directories.add(folder)
            try:
                if not stat.S_ISDIR(_safe_stat(folder).st_mode):
                    snapshot.inaccessible += 1
                    continue
                with os.scandir(folder) as entries:
                    for entry in entries:
                        path = Path(entry.path)
                        try:
                            # Windows DirEntry.stat omits file identity and hard-link count.
                            info = path.lstat() if os.name == "nt" else entry.stat(follow_symlinks=False)
                            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                                snapshot.inaccessible += 1
                            elif stat.S_ISDIR(info.st_mode):
                                stack.append(path)
                            elif stat.S_ISREG(info.st_mode):
                                yield path, info
                        except OSError:
                            snapshot.inaccessible += 1
            except FileNotFoundError:
                continue
            except OSError:
                snapshot.inaccessible += 1

    def scan(self, *, output: str = "", in_use: tuple[str, ...] = (),
             busy_ids: frozenset[str] = frozenset(),
             publishing_protected_ids: frozenset[str] = frozenset()) -> StorageSnapshot:
        snapshot = StorageSnapshot()
        projects = {p["id"]: p for p in self.db.projects(-1)}
        clips = self.db.clips(-1)
        settings = {pid: _json_object(p["options"]) for pid, p in projects.items()}
        live_refs: set[Path] = set().union(*(_refs(raw) for raw in in_use))
        inputs: set[Path] = set()
        protected_downloads: set[str] = set()
        retry_ids = set()
        snapshot.active_project = any(p["status"] == "processing" for p in projects.values())
        queued = any(p["status"] == "queued" for p in projects.values())
        clip_paths = Counter(_path(c[column]) for c in clips
                             for column in ("path", "thumbnail_path", "thumbnail_raw_path"))
        all_library_refs: set[Path] = set()
        for clip in clips:
            for column in ("path", "thumbnail_path", "thumbnail_raw_path"):
                all_library_refs.update(_refs(clip[column]))
        roots = {self.output}
        if configured := _path(output):
            roots.add(configured)
        for pid, project in projects.items():
            options = settings[pid]
            inputs.update(_refs(project["source"]) | _refs(options.get("source", "")) | _refs(options.get("srt_path", "")))
            if configured := _path(options.get("output_dir", "")):
                roots.add(configured)
            if project["status"] in _PROTECTED_STATES or project.get("download_state") and project["status"] == "failed":
                retry_ids.add(pid)
                if vid := youtube_id(project["source"]):
                    protected_downloads.add(vid)
                elif project["source"].startswith(("http://", "https://")):
                    protected_downloads.add("url-" + hashlib.sha256(project["source"].encode()).hexdigest()[:24])
                if re.fullmatch(r"[0-9a-f]{32}", pid):
                    checkpoint = self.cache / "jobs" / pid / "analysis.json"
                    inputs.update(_refs(self._read_json(checkpoint).get("source", "")))

        seen: set[tuple | Path] = set()

        def account(path: Path, info: os.stat_result, usage: Usage) -> None:
            identity = (info.st_dev, info.st_ino) if info.st_ino else path
            if identity not in seen:
                seen.add(identity)
                usage.add(info.st_size)

        manifests: dict[Path, tuple[dict, set[Path]]] = {}
        for clip in clips:
            pid = clip["project_id"]
            path = _path(clip["path"])
            if path is None or pid not in projects:
                snapshot.excluded_clips += 1
                continue
            try:
                info = _safe_stat(path)
                if not stat.S_ISREG(info.st_mode):
                    raise UnsafePath("Unexpected clip type")
                snapshot.library_count += 1
            except FileNotFoundError:
                info = None
                snapshot.missing += 1
            except OSError:
                snapshot.inaccessible += 1
                snapshot.excluded_clips += 1
                continue
            folder = path.parent
            manifest = folder / "project.json"
            if (folder.parent not in roots or not re.fullmatch(_VIDEO_NAME, path.name) or path in inputs
                    or path.is_relative_to(self.cache) or path.is_relative_to(APP_ROOT / ".git")):
                snapshot.excluded_clips += 1
                continue
            if folder not in manifests:
                data = self._read_json(manifest)
                entries = data.get("clips")
                manifests[folder] = (data, {
                    entry_path for row in (entries if isinstance(entries, list) else [])
                    if isinstance(row, dict) and (entry_path := _path(row.get("path", ""))) is not None
                })
            data, recorded = manifests[folder]
            manifest_owned = folder.parent in roots and data.get("project_id") == pid and path in recorded
            legacy_owned = (folder.parent in roots and folder.name == pid and not data
                            and re.fullmatch(r"[0-9a-f]{32}", pid))
            if not (manifest_owned or legacy_owned):
                snapshot.excluded_clips += 1
                continue
            if info is not None:
                account(path, info, snapshot.videos)
            pub_protected = clip["id"] in publishing_protected_ids
            blocked = (pid in retry_ids or clip["id"] in busy_ids or pub_protected or path in live_refs
                       or clip_paths[path] != 1 or bool(info and info.st_nlink != 1))
            if not blocked:
                snapshot.generated[clip["id"]] = clip
                if info is not None:
                    snapshot.generated_files[path] = StorageFile(path, _key(info))
            else:
                snapshot.excluded_clips += 1
                if pub_protected:
                    snapshot.publishing_protected_clips += 1
            if manifest_owned:
                for name in ("project.json", "transcript.json", "transcript.srt"):
                    metadata = folder / name
                    meta_info = self._regular_file(metadata)
                    if meta_info and metadata not in inputs:
                        account(metadata, meta_info, snapshot.assets)
                        if name == "project.json" and not blocked and meta_info.st_nlink == 1:
                            snapshot.manifests[metadata] = StorageFile(metadata, _key(meta_info))
            for col, suffix in (("thumbnail_path", ".thumb.jpg"), ("thumbnail_raw_path", ".raw.jpg")):
                thumb = folder / "thumbnails" / (path.stem + suffix)
                if _path(clip[col]) != thumb or thumb in inputs:
                    continue
                if thumb_info := self._regular_file(thumb):
                    account(thumb, thumb_info, snapshot.assets)
                    if not blocked and thumb not in live_refs and thumb_info.st_nlink == 1 and clip_paths[thumb] == 1:
                        snapshot.generated_files[thumb] = StorageFile(thumb, _key(thumb_info))

        directories: set[Path] = set()
        for path, info in self._walk(self.cache, snapshot, directories):
            category = self._cache_category(path, retry_ids)
            if category is None or info.st_nlink != 1 or path in inputs or path in all_library_refs:
                account(path, info, snapshot.protected)
            else:
                account(path, info, snapshot.cache[category])
                # Fingerprinted transcript and analysis files cannot be mapped back to waiting jobs.
                if (not snapshot.active_project and path not in live_refs
                        and not (queued and category in {"analysis", "transcripts"})
                        and not (category == "downloads" and path.stem in protected_downloads)):
                    snapshot.candidates[category].append(StorageFile(path, _key(info)))
        for path, info in self._walk(self.data / "logs", snapshot, directories):
            account(path, info, snapshot.protected)
        for name in ("autoclip.db", "autoclip.db-wal", "autoclip.db-shm", "settings.json"):
            path = self.data / name
            if info := self._regular_file(path):
                account(path, info, snapshot.protected)

        # Cleared projects keep their manifest and transcript exports. Enumerate only first-level
        # folders and only account sidecars belonging to a recorded project.
        for root in roots:
            if root.is_relative_to(self.cache) or root.is_relative_to(APP_ROOT / ".git"):
                continue
            try:
                if not stat.S_ISDIR(_safe_stat(root).st_mode):
                    continue
                with os.scandir(root) as entries:
                    for entry in entries:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        folder = Path(entry.path)
                        if folder in manifests:
                            continue
                        manifest = folder / "project.json"
                        pid = self._read_json(manifest).get("project_id")
                        if not isinstance(pid, str) or pid not in projects:
                            continue
                        for name in ("project.json", "transcript.json", "transcript.srt"):
                            path = folder / name
                            if path not in inputs and (info := self._regular_file(path)):
                                account(path, info, snapshot.assets)
            except FileNotFoundError:
                continue
            except OSError:
                snapshot.inaccessible += 1

        seen_devices: set[int] = set()
        volume_roots = [("Application data", self.data)]
        if self.cache != self.data / "cache":
            volume_roots.append(("Cache", self.cache))
        for index, root in enumerate(sorted(roots), start=1):
            volume_roots.append(("Output" if len(roots) == 1 else f"Output location {index}", root))
        for label, root in volume_roots:
            # Output locations may not exist until their first export.
            for ancestor in (root, *root.parents):
                try:
                    info = _safe_stat(ancestor)
                    if not stat.S_ISDIR(info.st_mode) or info.st_dev in seen_devices:
                        break
                    drive = f" ({ancestor.drive})" if ancestor.drive else ""
                    snapshot.available.append((label + drive, shutil.disk_usage(ancestor).free))
                    seen_devices.add(info.st_dev)
                    break
                except FileNotFoundError:
                    continue
                except OSError:
                    break
        return snapshot

    @staticmethod
    def _regular_file(path: Path) -> os.stat_result | None:
        try:
            info = _safe_stat(path)
            return info if stat.S_ISREG(info.st_mode) else None
        except OSError:
            return None

    def _read_json(self, path: Path) -> dict:
        if self._regular_file(path) is None:
            return {}
        try:
            return _json_object(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def clear_cache(self, confirmed: StorageSnapshot, keys: set[str], **scan_options) -> CleanupResult:
        current = self.scan(**scan_options)
        report = CleanupResult()
        for key in CATEGORIES.keys() & keys:
            available = set(current.candidates[key]) if not current.active_project else set()
            for entry in confirmed.candidates[key]:
                try:
                    if entry not in available or not entry.unchanged():
                        report.skipped += 1
                        continue
                    entry.path.unlink()
                    report.files += 1
                    report.bytes += entry.size
                except (FileNotFoundError, UnsafePath):
                    report.skipped += 1
                except OSError as error:
                    report.failed += 1
                    LOG.warning("Storage cleanup could not remove a %s file (%s).", key, type(error).__name__)
        return report

    def clear_generated(self, confirmed: StorageSnapshot, *, trash=move_path_to_trash, **scan_options) -> CleanupResult:
        current = self.scan(**scan_options)
        report = CleanupResult(in_trash=True)
        rows = [row for cid, row in confirmed.generated.items()
                if not current.active_project and row == current.generated.get(cid)]
        report.skipped = len(confirmed.generated) - len(rows)
        files = set(current.generated_files.values()) & set(confirmed.generated_files.values())
        entries = {entry.path: entry for entry in files}
        missing_paths = {_path(row["path"]) for row in rows
                         if _path(row["path"]) not in confirmed.generated_files
                         and _path(row["path"]) not in current.generated_files}

        def eligible(raw: Path) -> bool:
            path = raw.absolute()
            try:
                entry = entries.get(path)
                if entry:
                    return entry.unchanged()
                _safe_stat(path)
            except FileNotFoundError:
                return path in missing_paths
            except OSError:
                pass
            return False

        def send_to_trash(raw: Path) -> tuple[bool, str]:
            path = raw.absolute()
            if path not in entries or not eligible(path):
                return False, "File changed or is protected."
            size = entries[path].size
            try:
                success, _ = trash(path)
            except OSError:
                success = False
            if success and not path.exists():
                report.bytes += size
                report.files += 1
                return True, ""
            return False, "The file could not be moved to Trash."

        def can_update_manifest(path: Path) -> bool:
            path = path.absolute()
            entry = current.manifests.get(path)
            try:
                return entry is not None and entry == confirmed.manifests.get(path) and entry.unchanged()
            except OSError:
                return False

        deletion = delete_clips_transaction(rows, self.db, delete_files=True, trash_fn=send_to_trash,
                                            eligible=eligible, can_update_manifest=can_update_manifest,
                                            protected_roots=(self.cache, self.data / "logs"))
        report.deleted_ids = deletion.deleted_ids
        report.missing_records = deletion.cleaned_missing_count
        report.skipped += deletion.skipped_shared_assets
        report.failed = len(deletion.failed_items) + deletion.failed_assets
        if report.failed:
            LOG.warning("Generated storage cleanup reported %d unsuccessful file removals.", report.failed)
        return report
