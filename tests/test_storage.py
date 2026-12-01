from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

import pytest

from autoclip_studio.database import Database
from autoclip_studio.storage import CATEGORIES, StorageService, format_storage_bytes


def write(root: Path, relative: str, payload: bytes = b"1234") -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


def library_clip(db, root, source, *, name="First", number=1, project_id=None, options=None):
    if project_id is None:
        project_id = db.create_project(str(source), {"output_dir": str(root), **(options or {})})
        db.update_project(project_id, status="completed")
    folder = root / name
    video = write(folder, f"{number:02}-clip.mp4", b"disposable-video")
    thumb = write(folder, f"thumbnails/{video.stem}.thumb.jpg")
    raw = write(folder, f"thumbnails/{video.stem}.raw.jpg")
    manifest = folder / "project.json"
    payload = json.loads(manifest.read_text()) if manifest.is_file() else {"project_id": project_id, "clips": []}
    payload["clips"].append({"path": str(video)})
    manifest.write_text(json.dumps(payload), encoding="utf-8")
    clip_id = db.add_clip(project_id, str(video), name, "", "", 50, 3,
                          thumbnail_path=str(thumb), thumbnail_raw_path=str(raw))
    return project_id, clip_id, video, thumb, raw, manifest


@pytest.fixture
def storage(tmp_path):
    root = tmp_path / "application"
    root.mkdir()
    db = Database(root / "autoclip.db")
    return StorageService(db, data=root, cache=root / "cache", output=root / "output")


def test_scan_classifies_and_deduplicates_managed_bytes(storage, tmp_path):
    cache = storage.cache
    own = {
        "downloads": write(cache, "downloads/jNQXAC9IVRw.mp4", b"a" * 1000),
        "transcripts": write(cache, f"transcripts/{'a'*32}.json", b"b" * 2000),
        "analysis": write(cache, f"highlights/smart-{'b'*64}.json", b"c" * 3000),
        "temporary": write(cache, "caption-previews/clean-1234567812345678.mp4", b"d" * 4000),
    }
    model = write(cache, "models/model.bin")
    dependency = write(storage.data, "tools/ffmpeg.exe")
    preferences = write(storage.data, "settings.json", b"{}")
    alias = cache / "transcripts" / f"{'f'*32}.json"
    os.link(model, alias)
    external_dir = tmp_path / "exports"
    source = write(tmp_path, "original.mp4")
    _, _, video, thumb, raw, manifest = library_clip(storage.db, external_dir, source)
    shared_file = write(external_dir, "First/unrelated.mp4")
    snapshot = storage.scan(output=str(external_dir))
    assert snapshot.cache_size == 10_000
    assert snapshot.generated_size == sum(p.stat().st_size for p in (video, thumb, raw, manifest))
    assert snapshot.protected.size == sum(p.stat().st_size for p in (preferences, storage.db.path, model))
    assert snapshot.library_count == 1
    assert len(snapshot.available) == 1
    assert format_storage_bytes(0) == "0 B"
    assert format_storage_bytes(1250) == "1.2 KB"
    assert format_storage_bytes(10**12) == "1 TB"
    assert [entry.path for entry in snapshot.candidates["transcripts"]] == [own["transcripts"]]
    result = storage.clear_cache(snapshot, set(CATEGORIES), output=str(external_dir))
    assert (result.files, result.bytes, result.skipped, result.failed) == (4, 10_000, 0, 0)
    assert not any(path.exists() for path in own.values())
    assert all(p.is_file() for p in (alias, model, dependency, preferences, video, source, shared_file))


def test_inputs_checkpoints_queued_dependencies_and_changed_files(storage, tmp_path, monkeypatch):
    voice = write(storage.cache, "downloads/jNQXAC9IVRw.mp4")
    words = write(storage.cache, f"transcripts/{'a'*32}.json")
    transcript = write(storage.cache, "youtube-subtitles/jNQXAC9IVRw_en_manual.json")
    source_project = storage.db.create_project(str(voice), {"srt_path": str(transcript)})
    storage.db.update_project(source_project, status="completed")
    queued = storage.db.create_project("https://youtu.be/zzzzzzzzzzz", {})
    download = write(storage.cache, "downloads/zzzzzzzzzzz.mp4")
    job = storage.cache / "jobs" / queued
    checkpoint = write(job, "analysis.json", json.dumps({"source": str(voice)}).encode())
    captions = write(job, "clip-1/captions.ass")
    partial = write(storage.cache, "downloads/workspaces/yt-zzzzzzzzzzz/zzzzzzzzzzz.mp4.part")
    other = write(storage.cache, "downloads/yyyyyyyyyyy.mp4")
    active = write(storage.cache, "caption-previews/clean-1234567812345678.mp4")
    snapshot = storage.scan(in_use=(str(active),))
    assert {entry.path for entry in snapshot.candidates["downloads"]} == {other}
    assert not any(snapshot.candidates[key] for key in ("transcripts", "analysis", "temporary"))
    other.write_bytes(b"updated after scan")
    assert storage.clear_cache(snapshot, {"downloads"}).skipped == 1
    assert all(p.exists() for p in (voice, words, transcript, download, checkpoint, captions, partial, active, other))

    storage.db.update_project(queued, status="processing")
    assert storage.clear_cache(storage.scan(), set(CATEGORIES)).files == 0
    storage.db.update_project(queued, status="completed")
    snapshot = storage.scan()
    original = Path.unlink

    def deny(path, *args, **kwargs):
        if path == other:
            raise PermissionError("a private path")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", deny)
    result = storage.clear_cache(snapshot, {"downloads", "transcripts"})
    assert result.files == 2 and result.failed == 1
    assert other.exists() and not words.exists() and not download.exists()
    assert voice.exists() and transcript.exists()


def test_directory_links_and_boundary_are_excluded(storage, tmp_path):
    outside = tmp_path / "outside"
    original = write(outside, f"{'a'*32}.json")
    storage.cache.mkdir()
    linked = storage.cache / "transcripts"
    if os.name == "nt":
        result = subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(linked), str(outside)], capture_output=True)
        if result.returncode:
            pytest.skip("Junction creation unavailable")
    else:
        linked.symlink_to(outside, target_is_directory=True)
    try:
        snapshot = storage.scan()
        assert snapshot.inaccessible == 1
        assert snapshot.cache_size == 0
        assert storage.clear_cache(snapshot, {"transcripts"}).files == 0
        assert original.is_file()
    finally:
        if os.name == "nt":
            linked.rmdir()
        else:
            linked.unlink()


def test_generated_cleanup_sync_partial_failure_missing_and_shared(storage, tmp_path):
    source = write(tmp_path, "source.mp4")
    output = tmp_path / "custom"
    db = storage.db
    pid, ready, video, thumb, raw, manifest = library_clip(db, output, source)
    _, locked, video_locked, locked_thumb, _, _ = library_clip(db, output, source, number=2, project_id=pid)
    _, missing, video_missing, _, _, _ = library_clip(db, output, source, number=3, project_id=pid)
    _, playing, video_playing, _, _, _ = library_clip(db, output, source, number=4, project_id=pid)
    _, busy, video_busy, _, _, _ = library_clip(db, output, source, number=5, project_id=pid)
    video_missing.unlink()
    kept = write(output, "First/unrelated.mp4")
    subtitle_export = write(output, "First/transcript.srt")
    fake_id = db.add_clip(pid, str(kept), "Unverified", "", "", 0, 1, thumbnail_path=str(raw))
    unrelated = write(tmp_path, "personal/01-clip.mp4")
    db.add_clip(pid, str(unrelated), "Outside", "", "", 0, 1)
    snapshot = storage.scan(in_use=(str(video_playing),), busy_ids=frozenset({busy}))
    assert set(snapshot.generated) == {ready, locked, missing}
    external_recycle = tmp_path / "fake-trash"
    external_recycle.mkdir()

    def trash(path):
        if path == video_locked:
            return False, "Permission denied"
        path.replace(external_recycle / path.name)
        return True, ""

    report = storage.clear_generated(snapshot, trash=trash, in_use=(str(video_playing),), busy_ids=frozenset({busy}))
    assert report.in_trash and report.failed == 1 and report.missing_records == 1
    assert set(report.deleted_ids) == {ready, missing}
    assert report.skipped == 1 and report.files == 4
    assert (external_recycle / video.name).is_file()
    assert not thumb.exists()
    assert all(p.exists() for p in (raw, video_locked, locked_thumb, kept, unrelated, source,
                                    subtitle_export, video_playing, video_busy))
    assert {row["id"] for row in db.clips()} >= {locked, fake_id, playing, busy}
    assert len(db.projects()) == 1 and db.projects()[0]["status"] == "completed"
    assert [row["path"] for row in json.loads(manifest.read_text())["clips"]] == [
        str(video_locked), str(video_playing), str(video_busy)]
    assert storage.scan().videos.count == 3


def test_generated_refuses_replacement_and_legacy_is_scoped(storage, tmp_path):
    source = write(tmp_path, "source.mp4")
    pid, cid, video, _, _, _ = library_clip(storage.db, storage.output, source)
    original_snapshot = storage.scan()
    assert cid in original_snapshot.generated
    video.write_bytes(b"replacement")
    result = storage.clear_generated(original_snapshot, trash=lambda _file: pytest.fail("Replaced file was targeted"))
    assert result.files == 0 and result.failed == 1 and storage.db.get_clip(cid)
    legacy = write(storage.output, f"{pid}/01-legacy.mp4")
    legacy_id = storage.db.add_clip(pid, str(legacy), "Legacy", "", "", 0, 1)
    assert legacy_id in storage.scan().generated


def test_linked_cache_file_is_excluded(storage, tmp_path):
    external = write(tmp_path, "outside/original.json")
    transcript = storage.cache / "transcripts" / f"{'a'*32}.json"
    transcript.parent.mkdir(parents=True)
    try:
        transcript.symlink_to(external)
    except OSError:
        pytest.skip("File symlinks are unavailable in this Windows configuration")
    snapshot = storage.scan()
    assert snapshot.inaccessible == 1 and not snapshot.candidates["transcripts"]
    assert external.is_file()


def test_escaped_library_record_is_excluded_even_with_manifest(storage, tmp_path):
    source = write(tmp_path, "original.mp4")
    pid, _, _, _, _, _ = library_clip(storage.db, storage.output, source)
    escaped = write(tmp_path, "outside/01-escaped.mp4")
    manifest = {"project_id": pid, "clips": [{"path": str(escaped)}]}
    write(escaped.parent, "project.json", json.dumps(manifest).encode())
    clip_id = storage.db.add_clip(pid, str(escaped), "External", "", "", 50, 3)
    assert clip_id not in storage.scan().generated and escaped.is_file()
