"""Bounded local LRU cache for validated AI Comedy Director responses (zero credentials or raw frames)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from ..paths import CACHE_DIR

DIRECTOR_CACHE_DIR = CACHE_DIR / "manual-director"
MAX_DIRECTOR_CACHE_FILES = 100
MAX_DIRECTOR_CACHE_BYTES = 20 * 1024 * 1024


class DirectorAnalysisCache:
    """Stores validated parsed AI Director responses keyed by deterministic project/capability/prompt hashes."""

    def __init__(self, cache_dir: Path = DIRECTOR_CACHE_DIR) -> None:
        self.cache_dir = cache_dir

    @staticmethod
    def build_key(key_parts: dict[str, Any]) -> str:
        raw = json.dumps(key_parts, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]

    def get(self, key: str) -> dict[str, Any] | None:
        path = self.cache_dir / f"{key}.json"
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("version") == 1 and isinstance(data.get("payload"), dict):
                path.touch()
                return data["payload"]
        except (OSError, ValueError):
            path.unlink(missing_ok=True)
        return None

    def put(self, key: str, payload: dict[str, Any]) -> Path:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        target = self.cache_dir / f"{key}.json"
        stream = NamedTemporaryFile("w", encoding="utf-8", dir=self.cache_dir, delete=False, suffix=".tmp")
        tmp = Path(stream.name)
        try:
            with stream:
                json.dump({"version": 1, "payload": payload}, stream, ensure_ascii=False, indent=2)
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)
        self._prune()
        return target

    def invalidate(self, key: str) -> None:
        (self.cache_dir / f"{key}.json").unlink(missing_ok=True)

    def clear(self) -> int:
        if not self.cache_dir.is_dir():
            return 0
        count = 0
        for p in self.cache_dir.glob("*.json"):
            p.unlink(missing_ok=True)
            count += 1
        return count

    def _prune(self) -> None:
        if not self.cache_dir.is_dir():
            return
        rows: list[tuple[float, int, Path]] = []
        total = 0
        for p in self.cache_dir.glob("*.json"):
            try:
                st = p.stat()
                rows.append((st.st_mtime, st.st_size, p))
                total += st.st_size
            except OSError:
                continue
        rows.sort(key=lambda r: r[0])
        while rows and (len(rows) > MAX_DIRECTOR_CACHE_FILES or total > MAX_DIRECTOR_CACHE_BYTES):
            _mt, sz, old = rows.pop(0)
            old.unlink(missing_ok=True)
            total -= sz
