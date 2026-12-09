from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .diagnostics import redact
from .paths import DB_PATH, ensure_directories


class Database:
    def __init__(self, path: Path = DB_PATH) -> None:
        ensure_directories()
        self.path = path
        self._lock = threading.Lock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with closing(self._connect()) as db, db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY, source TEXT NOT NULL, status TEXT NOT NULL,
                    progress INTEGER NOT NULL DEFAULT 0, options TEXT NOT NULL,
                    error TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    queue_order INTEGER NOT NULL DEFAULT 0,
                    stage TEXT NOT NULL DEFAULT '',
                    download_state TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS clips (
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, path TEXT NOT NULL,
                    title TEXT NOT NULL, hook TEXT NOT NULL, description TEXT NOT NULL,
                    score INTEGER NOT NULL, duration REAL NOT NULL, created_at TEXT NOT NULL,
                    thumbnail_path TEXT NOT NULL DEFAULT '',
                    thumbnail_raw_path TEXT NOT NULL DEFAULT '',
                    thumbnail_timestamp REAL,
                    thumbnail_cache_key TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(project_id) REFERENCES projects(id)
                );
            """)
            proj_existing = {row["name"] for row in db.execute("PRAGMA table_info(projects)")}
            for col, defn in (
                ("queue_order", "INTEGER NOT NULL DEFAULT 0"),
                ("stage", "TEXT NOT NULL DEFAULT ''"),
                ("download_state", "TEXT NOT NULL DEFAULT ''"),
            ):
                if col not in proj_existing:
                    db.execute(f"ALTER TABLE projects ADD COLUMN {col} {defn}")
            existing = {row["name"] for row in db.execute("PRAGMA table_info(clips)")}
            migrations = (
                ("thumbnail_path", "TEXT NOT NULL DEFAULT ''"),
                ("thumbnail_raw_path", "TEXT NOT NULL DEFAULT ''"),
                ("thumbnail_timestamp", "REAL"),
                ("thumbnail_cache_key", "TEXT NOT NULL DEFAULT ''"),
                ("ai_score", "INTEGER"),
                ("replay_score", "INTEGER"),
                ("reason", "TEXT NOT NULL DEFAULT ''"),
                ("detection_mode", "TEXT NOT NULL DEFAULT 'ai'"),
            )
            for column, definition in migrations:
                if column not in existing:
                    db.execute(f"ALTER TABLE clips ADD COLUMN {column} {definition}")

    def create_project(self, source: str, options: dict[str, Any]) -> str:
        project_id = uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, closing(self._connect()) as db, db:
            next_order = int(db.execute("SELECT COALESCE(MAX(queue_order), 0) + 1 FROM projects").fetchone()[0])
            db.execute(
                "INSERT INTO projects (id, source, status, progress, options, error, created_at, updated_at, queue_order, stage) "
                "VALUES (?, ?, 'queued', 0, ?, '', ?, ?, ?, '')",
                (project_id, source, json.dumps(options), now, now, next_order),
            )
        return project_id

    def update_project(self, project_id: str, *, status: str | None = None,
                       progress: int | None = None, error: str | None = None,
                       stage: str | None = None,
                       download_state: dict[str, Any] | str | None = None) -> None:
        changes: list[str] = ["updated_at = ?"]
        values: list[Any] = [datetime.now(timezone.utc).isoformat()]
        serialized_dl: str | None = None
        if download_state is not None:
            serialized_dl = (
                json.dumps(download_state, ensure_ascii=False)
                if isinstance(download_state, dict)
                else str(download_state)
            )
        for column, value in (
            ("status", status),
            ("progress", progress),
            ("error", redact(error) if error is not None else None),
            ("stage", stage),
            ("download_state", serialized_dl),
        ):
            if value is not None:
                changes.append(f"{column} = ?")
                values.append(value)
        values.append(project_id)
        with self._lock, closing(self._connect()) as db, db:
            db.execute(f"UPDATE projects SET {', '.join(changes)} WHERE id = ?", values)

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
            return dict(row) if row else None

    def recover_interrupted_projects(self) -> list[dict[str, Any]]:
        """Restore persisted download recovery state across restarts without auto-restarting requests."""
        from .download_state import DownloadState, download_coordinator, inspect_partial_files, load_download_state

        recovered: list[dict[str, Any]] = []
        coordinator = download_coordinator()
        for row in self.projects():
            pid = str(row["id"])
            status = str(row.get("status") or "")
            raw_dl = str(row.get("download_state") or "").strip()
            dl_dict: dict[str, Any] = {}
            if raw_dl:
                try:
                    parsed = json.loads(raw_dl)
                    if isinstance(parsed, dict):
                        dl_dict = parsed
                except ValueError:
                    dl_dict = {}

            ws_dir = Path(str(dl_dict.get("workspace_dir") or "")) if dl_dict.get("workspace_dir") else None
            if ws_dir and ws_dir.is_dir():
                disk_state = load_download_state(ws_dir)
                disk_bytes, partial_files = inspect_partial_files(ws_dir)
                if disk_state is not None:
                    dl_dict = disk_state.to_dict()
                dl_dict["downloaded_bytes"] = disk_bytes
                dl_dict["partial_files"] = partial_files

            if status == "processing":
                if dl_dict and (dl_dict.get("downloaded_bytes") or dl_dict.get("workspace_dir")):
                    dl_dict["status"] = "paused"
                    self.update_project(
                        pid,
                        status="paused",
                        stage="Download paused (recovered)",
                        error="",
                        download_state=dl_dict,
                    )
                    recovered.append({"id": pid, "status": "paused", "download_state": dl_dict})
                else:
                    self.update_project(
                        pid,
                        status="failed",
                        stage="Interrupted",
                        error="Processing was interrupted before completion. Click Retry Failed Stage to continue.",
                    )
                    recovered.append({"id": pid, "status": "failed"})
            elif status == "rate_limited":
                state = DownloadState.from_dict(dl_dict)
                if state and state.retry_after_epoch:
                    coordinator.restore_rate_limit(state.video_id, float(state.retry_after_epoch))
                if dl_dict:
                    self.update_project(pid, download_state=dl_dict)
            elif status == "auth_required":
                state = DownloadState.from_dict(dl_dict)
                if state:
                    coordinator.record_auth_required(state.video_id, state.auth_instructions)
                if dl_dict:
                    self.update_project(pid, download_state=dl_dict)
            elif status == "paused" and dl_dict:
                self.update_project(pid, download_state=dl_dict)
        return recovered

    def reorder_queued_project(self, project_id: str, direction: int) -> bool:
        """Move a queued project up (direction < 0) or down (direction > 0) in queue_order."""
        with self._lock, closing(self._connect()) as db, db:
            rows = list(db.execute(
                "SELECT id, queue_order FROM projects WHERE status = 'queued' ORDER BY queue_order ASC, created_at ASC"
            ))
            idx = next((i for i, r in enumerate(rows) if r["id"] == project_id), -1)
            swap_idx = idx - 1 if direction < 0 else idx + 1
            if idx < 0 or not (0 <= swap_idx < len(rows)):
                return False
            a_id, a_ord = rows[idx]["id"], int(rows[idx]["queue_order"])
            b_id, b_ord = rows[swap_idx]["id"], int(rows[swap_idx]["queue_order"])
            if a_ord == b_ord:
                a_ord, b_ord = idx + 1, swap_idx + 1
            db.execute("UPDATE projects SET queue_order = ? WHERE id = ?", (b_ord, a_id))
            db.execute("UPDATE projects SET queue_order = ? WHERE id = ?", (a_ord, b_id))
            return True

    def delete_project_history(self, project_id: str) -> bool:
        """Remove a non-active project row from history without deleting video or clip files."""
        with self._lock, closing(self._connect()) as db, db:
            return db.execute(
                "DELETE FROM projects WHERE id = ? AND status != 'processing'", (project_id,)
            ).rowcount == 1

    def next_queued_project(self) -> dict[str, Any] | None:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT * FROM projects WHERE status = 'queued' ORDER BY queue_order ASC, created_at ASC LIMIT 1"
            ).fetchone()
            return dict(row) if row else None

    def claim_analysis_retry(self, project_id: str, options: dict[str, Any]) -> bool:
        with self._lock, closing(self._connect()) as db, db:
            return db.execute(
                "UPDATE projects SET status = 'processing', updated_at = ?, error = '', options = ? "
                "WHERE id = ? AND status = 'analysis_failed'",
                (datetime.now(timezone.utc).isoformat(), json.dumps(options), project_id),
            ).rowcount == 1

    def complete_manual_export(self, project_id: str, outputs) -> None:
        """Publish the generated rows and completed job status in one transaction."""
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, closing(self._connect()) as db, db:
            for output in outputs:
                db.execute(
                    "INSERT INTO clips (id, project_id, path, title, hook, description, score, duration, "
                    "created_at, reason, detection_mode) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (uuid.uuid4().hex, project_id, str(output.path), output.title, "",
                     f"{output.kind.capitalize()} export · {output.method} · {output.path.stat().st_size:,} bytes",
                     -1, output.duration_ms / 1000, now, "", "manual"),
                )
            db.execute("UPDATE projects SET status='completed', progress=100, stage='Completed', "
                       "error='', updated_at=? WHERE id=?", (now, project_id))

    def add_clip(self, project_id: str, path: str, title: str, hook: str,
                 description: str, score: int, duration: float, *,
                 thumbnail_path: str = "", thumbnail_raw_path: str = "",
                 thumbnail_timestamp: float | None = None,
                 thumbnail_cache_key: str = "",
                 ai_score: int | None = None,
                 replay_score: int | None = None,
                 reason: str = "",
                 detection_mode: str = "ai") -> str:
        clip_id = uuid.uuid4().hex
        with self._lock, closing(self._connect()) as db, db:
            db.execute(
                "INSERT INTO clips (id, project_id, path, title, hook, description, score, duration, created_at, "
                "thumbnail_path, thumbnail_raw_path, thumbnail_timestamp, thumbnail_cache_key, "
                "ai_score, replay_score, reason, detection_mode) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (clip_id, project_id, path, title, hook, description, score, duration,
                 datetime.now(timezone.utc).isoformat(), thumbnail_path, thumbnail_raw_path,
                 thumbnail_timestamp, thumbnail_cache_key, ai_score, replay_score, reason, detection_mode),
            )
        return clip_id

    def update_clip_thumbnail(self, clip_id: str, thumbnail_path: str, thumbnail_raw_path: str,
                              thumbnail_timestamp: float | None, thumbnail_cache_key: str) -> None:
        with self._lock, closing(self._connect()) as db, db:
            db.execute(
                "UPDATE clips SET thumbnail_path = ?, thumbnail_raw_path = ?, "
                "thumbnail_timestamp = ?, thumbnail_cache_key = ? WHERE id = ?",
                (thumbnail_path, thumbnail_raw_path, thumbnail_timestamp, thumbnail_cache_key, clip_id),
            )

    def rename_clip(self, clip_id: str, title: str) -> bool:
        cleaned = title.strip()
        if not cleaned:
            return False
        with self._lock, closing(self._connect()) as db, db:
            return db.execute("UPDATE clips SET title = ? WHERE id = ?", (cleaned, clip_id)).rowcount == 1

    def update_clip_metadata(
        self,
        clip_id: str,
        *,
        title: str | None = None,
        hook: str | None = None,
        description: str | None = None,
        reason: str | None = None,
    ) -> bool:
        """Persist updated descriptive metadata fields for an existing generated clip."""
        updates: list[str] = []
        values: list[Any] = []
        for col, raw in (("title", title), ("hook", hook), ("description", description), ("reason", reason)):
            if raw is not None:
                cleaned = raw.strip()
                if cleaned:
                    updates.append(f"{col} = ?")
                    values.append(cleaned)
        if not updates:
            return False
        values.append(clip_id)
        with self._lock, closing(self._connect()) as db, db:
            return db.execute(f"UPDATE clips SET {', '.join(updates)} WHERE id = ?", values).rowcount == 1

    def get_clip(self, clip_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
            return dict(row) if row else None

    def delete_clip(self, clip_id: str) -> dict[str, Any] | None:
        with self._lock, closing(self._connect()) as db, db:
            row = db.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
            if row is None:
                return None
            db.execute("DELETE FROM clips WHERE id = ?", (clip_id,))
            return dict(row)

    def delete_clips(self, clip_ids: list[str]) -> list[dict[str, Any]]:
        """Atomically delete multiple clip records and return the removed rows."""
        unique_ids = [cid for cid in dict.fromkeys(str(c) for c in clip_ids) if cid]
        if not unique_ids:
            return []
        rows = []
        with self._lock, closing(self._connect()) as db, db:
            for offset in range(0, len(unique_ids), 900):
                batch = unique_ids[offset:offset + 900]
                placeholders = ",".join("?" for _ in batch)
                rows.extend(dict(r) for r in db.execute(f"SELECT * FROM clips WHERE id IN ({placeholders})", batch))
                db.execute(f"DELETE FROM clips WHERE id IN ({placeholders})", batch)
        return rows

    def other_clips_asset_refs(self, exclude_clip_ids: set[str]) -> set[Path]:
        """Collect all resolved media, thumbnail, and project source paths referenced outside `exclude_clip_ids`."""
        refs: set[Path] = set()

        def add_reference(raw: str) -> None:
            path = Path(raw)
            try:
                refs.add(path.resolve())
            except (OSError, RuntimeError, ValueError):
                refs.add(path.absolute())

        with closing(self._connect()) as db:
            for row in db.execute("SELECT id, path, thumbnail_path, thumbnail_raw_path FROM clips"):
                if str(row["id"]) in exclude_clip_ids:
                    continue
                for col in ("path", "thumbnail_path", "thumbnail_raw_path"):
                    raw = str(row[col] or "").strip()
                    if raw:
                        add_reference(raw)
            for row in db.execute("SELECT source FROM projects"):
                raw_src = str(row["source"] or "").strip()
                if raw_src and not raw_src.lower().startswith(("http://", "https://")):
                    add_reference(raw_src)
        return refs

    def projects(self, limit: int = 100) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM projects ORDER BY created_at DESC LIMIT ?", (limit,)
            )]

    def clips(self, limit: int = 200) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM clips ORDER BY created_at DESC LIMIT ?", (limit,)
            )]

    def project_count(self) -> int:
        with closing(self._connect()) as db:
            return int(db.execute("SELECT count(*) FROM projects").fetchone()[0])

    def clip_count(self) -> int:
        with closing(self._connect()) as db:
            return int(db.execute("SELECT count(*) FROM clips").fetchone()[0])
