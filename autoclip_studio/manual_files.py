"""Versioned manual project files and immutable queue snapshots."""

from dataclasses import asdict, fields
import json
import os
from pathlib import Path
import tempfile
from typing import TypeVar
from uuid import UUID

from .manual_project import (
    AudioSettings, AudioTrack, ClipRange, DirectorSettings, EditingSettings, EffectSettings,
    ExportSettings, ManualProject, MediaSource, SubtitleSettings, TransitionSettings,
)

T = TypeVar("T")
SCHEMA_VERSION = 1


def _record(cls: type[T], value: object) -> T:
    if not isinstance(value, dict):
        raise ValueError(f"Invalid {cls.__name__} settings.")
    declared = {field.name: field.default for field in fields(cls)}
    items = {key: item for key, item in value.items() if key in declared}
    for key, item in items.items():
        default = declared[key]
        if type(default) in (str, int, bool) and type(default) is not type(item):
            raise ValueError(f"Invalid {cls.__name__} field {key}.")
    return cls(**items)


def _identifier(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Missing project or clip identifier.")
    return UUID(value).hex


def source_signature(source: MediaSource) -> tuple:
    return (source.size_bytes, source.modified_ns, source.duration_ms,
            source.codec, source.width, source.height, source.video_index,
            source.origin_us, source.audio)


def project_record(project: ManualProject) -> dict:
    if project.source is None:
        raise ValueError("Open a source before saving a project.")
    data = asdict(project)
    data["version"] = SCHEMA_VERSION
    data["time_unit"] = "ms"
    data["source"]["path"] = str(project.source.path)
    return data


def project_from_record(data: object) -> ManualProject:
    if (not isinstance(data, dict) or data.get("version") != SCHEMA_VERSION
            or data.get("time_unit") != "ms"):
        raise ValueError("This Manual Clipping project format is unsupported.")
    try:
        source_values = dict(data["source"])
        path = source_values["path"]
        if not isinstance(path, str) or not path.strip():
            raise ValueError("The source path is missing.")
        source_values["path"] = Path(path)
        source_values["audio"] = tuple(_record(AudioTrack, track) for track in source_values.get("audio", ()))
        source = _record(MediaSource, source_values)
        if type(source.duration_ms) is not int or source.duration_ms <= 0:
            raise ValueError("The saved source duration is invalid.")
        settings = data.get("editing", {})
        if not isinstance(settings, dict):
            raise ValueError("Invalid editing settings.")
        export = _record(ExportSettings, settings.get("export", {}))
        effects = _record(EffectSettings, settings.get("effects", {}))
        effects.enabled = tuple(effects.enabled)
        editing = EditingSettings(
            str(settings.get("preset", "Original / Clean Cut")),
            _record(SubtitleSettings, settings.get("subtitles", {})),
            _record(TransitionSettings, settings.get("transitions", {})),
            effects,
            _record(AudioSettings, settings.get("audio", {})),
            _record(DirectorSettings, settings.get("director", {})),
            export,
        )
        clips = []
        ids = set()
        for row in data.get("clips", ()):
            clip = _record(ClipRange, row)
            clip_id = _identifier(clip.id)
            if (clip_id in ids or not isinstance(clip.name, str) or not clip.name.strip()
                    or type(clip.start_ms) is not int or type(clip.end_ms) is not int
                    or not 0 <= clip.start_ms < clip.end_ms <= source.duration_ms):
                raise ValueError("The project contains an invalid or duplicate clip.")
            ids.add(clip_id)
            clips.append(ClipRange(clip_id, clip.name, clip.start_ms, clip.end_ms))
        project = ManualProject(source, tuple(clips), editing, _identifier(data.get("id")))
        if isinstance(data.get("created_utc"), str):
            project.created_utc = data["created_utc"]
        return project
    except (KeyError, TypeError, AttributeError, OverflowError) as error:
        raise ValueError("The Manual Clipping project is malformed.") from error


def load_project(path: Path) -> ManualProject:
    if path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("This Manual Clipping project exceeds the 8 MiB document limit.")
    with path.open(encoding="utf-8") as stream:
        return project_from_record(json.load(stream))


def save_project(path: Path, project: ManualProject) -> None:
    path = path.resolve()
    if project.source and (path == project.source.path.resolve()
                           or (path.exists() and project.source.path.exists() and path.samefile(project.source.path))):
        raise ValueError("Choose a project file separate from the source video.")
    data = project_record(project)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=".manual-", suffix=".tmp",
                                     encoding="utf-8", delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(data, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
