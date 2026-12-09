"""Versioned manual project files and immutable queue snapshots."""

from dataclasses import asdict, fields
import json
import os
from pathlib import Path
import tempfile
from typing import TypeVar
from uuid import UUID

from .manual_ai_director.policies import director_state_from_dict, director_state_to_dict
from .manual_editing_plan import plan_from_dict, plan_to_dict
from .manual_project import (
    AudioSettings, AudioTrack, ClipRange, DirectorSettings, EditingSettings, EffectSettings,
    ExportSettings, ManualProject, MediaSource, SubtitleSettings, TransitionSettings,
)
from .manual_subtitles import (
    ClipTranscriptRecord, EmphasisSpan, ManualSubtitleState, SpeakerProfile,
    SubtitleEvent, SubtitlePositionOverride, TranscriptSegment, WordTiming,
)

T = TypeVar("T")
SCHEMA_VERSION = 4
SUPPORTED_SCHEMA_VERSIONS = (1, 2, 3, 4)


def _record(cls: type[T], value: object) -> T:
    if not isinstance(value, dict):
        raise ValueError(f"Invalid {cls.__name__} settings.")
    declared = {field.name: field.default for field in fields(cls)}
    items = {key: item for key, item in value.items() if key in declared}
    for key, item in list(items.items()):
        default = declared[key]
        if type(default) is float and isinstance(item, int) and not isinstance(item, bool):
            items[key] = float(item)
            continue
        if type(default) in (str, int, bool, float) and type(default) is not type(item):
            raise ValueError(f"Invalid {cls.__name__} field {key}.")
    return cls(**items)


def _identifier(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Missing project or clip identifier.")
    return UUID(value).hex


def source_signature(source: MediaSource) -> tuple:
    return (
        source.size_bytes, source.modified_ns, source.duration_ms,
        source.codec, source.width, source.height, source.video_index,
        source.origin_us,
        tuple((t.index, t.codec, t.rate, t.channels, t.title) for t in source.audio),
    )


def _word_from_dict(raw: object) -> WordTiming:
    if not isinstance(raw, dict):
        raise ValueError("Invalid word timing record.")
    conf = raw.get("confidence")
    return WordTiming(
        start_ms=int(raw["start_ms"]),
        end_ms=int(raw["end_ms"]),
        text=str(raw["text"]),
        estimated=bool(raw.get("estimated", False)),
        confidence=float(conf) if isinstance(conf, (int, float)) else None,
    )


def _segment_from_dict(raw: object) -> TranscriptSegment:
    if not isinstance(raw, dict):
        raise ValueError("Invalid transcript segment record.")
    conf = raw.get("confidence")
    spk_conf = raw.get("speaker_confidence")
    return TranscriptSegment(
        id=str(raw.get("id") or ""),
        source_start_ms=int(raw["source_start_ms"]),
        source_end_ms=int(raw["source_end_ms"]),
        clip_start_ms=int(raw["clip_start_ms"]),
        clip_end_ms=int(raw["clip_end_ms"]),
        text=str(raw.get("text") or ""),
        words=tuple(_word_from_dict(w) for w in raw.get("words") or ()),
        speaker_id=str(raw["speaker_id"]) if raw.get("speaker_id") is not None else None,
        confidence=float(conf) if isinstance(conf, (int, float)) else None,
        speaker_confidence=float(spk_conf) if isinstance(spk_conf, (int, float)) else None,
        original_text=str(raw.get("original_text") or ""),
        edited=bool(raw.get("edited", False)),
    )


def _transcript_from_dict(raw: object) -> ClipTranscriptRecord:
    if not isinstance(raw, dict):
        raise ValueError("Invalid transcript record.")
    return ClipTranscriptRecord(
        id=str(raw.get("id") or ""),
        source_id=str(raw.get("source_id") or ""),
        clip_id=str(raw["clip_id"]),
        clip_start_ms=int(raw["clip_start_ms"]),
        clip_end_ms=int(raw["clip_end_ms"]),
        audio_track_index=int(raw.get("audio_track_index", 0)),
        language=str(raw.get("language") or "unknown"),
        backend=str(raw.get("backend") or ""),
        model=str(raw.get("model") or ""),
        context_padding_ms=int(raw.get("context_padding_ms", 1500)),
        has_word_timestamps=bool(raw.get("has_word_timestamps", False)),
        segments=tuple(_segment_from_dict(s) for s in raw.get("segments") or ()),
        cache_key=str(raw.get("cache_key") or ""),
        created_utc=str(raw.get("created_utc") or ""),
    )


def _speaker_from_dict(raw: object) -> SpeakerProfile:
    if not isinstance(raw, dict):
        raise ValueError("Invalid speaker profile.")
    track = raw.get("track_index")
    return SpeakerProfile(
        id=str(raw["id"]),
        name=str(raw.get("name") or "Speaker"),
        color=str(raw.get("color") or "#00E5FF"),
        outline_color=str(raw.get("outline_color") or ""),
        glow_color=str(raw.get("glow_color") or ""),
        text_color=str(raw.get("text_color") or ""),
        default_lane=str(raw.get("default_lane") or "lower_center"),
        origin=str(raw.get("origin") or "manual"),
        track_index=int(track) if isinstance(track, int) and not isinstance(track, bool) else None,
        user_overridden=bool(raw.get("user_overridden", False)),
    )


def _emphasis_from_dict(raw: object) -> EmphasisSpan:
    if not isinstance(raw, dict):
        raise ValueError("Invalid emphasis span.")
    bold = raw.get("bold")
    italic = raw.get("italic")
    return EmphasisSpan(
        start_word=int(raw["start_word"]),
        end_word=int(raw["end_word"]),
        color=str(raw.get("color") or ""),
        scale=float(raw.get("scale", 1.18)),
        bold=bool(bold) if isinstance(bold, bool) else None,
        italic=bool(italic) if isinstance(italic, bool) else None,
        outline_boost=float(raw.get("outline_boost", 0.0)),
        glow=bool(raw.get("glow", False)),
        animation_override=str(raw.get("animation_override") or ""),
    )


def _position_from_dict(raw: object) -> SubtitlePositionOverride | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("Invalid subtitle position override.")
    xn = raw.get("x_norm")
    yn = raw.get("y_norm")
    return SubtitlePositionOverride(
        lane=str(raw.get("lane") or ""),
        x_norm=float(xn) if isinstance(xn, (int, float)) else None,
        y_norm=float(yn) if isinstance(yn, (int, float)) else None,
    )


def _event_from_dict(raw: object) -> SubtitleEvent:
    if not isinstance(raw, dict):
        raise ValueError("Invalid subtitle event.")
    track = raw.get("track_index")
    conf = raw.get("confidence")
    spk_conf = raw.get("speaker_confidence")
    intensity = raw.get("audio_intensity")
    local_ov = raw.get("local_overrides")
    ann = raw.get("annotations")
    return SubtitleEvent(
        id=str(raw["id"]),
        clip_id=str(raw["clip_id"]),
        speaker_id=str(raw.get("speaker_id") or "unknown"),
        text=str(raw.get("text") or ""),
        original_text=str(raw.get("original_text") or ""),
        start_ms=int(raw["start_ms"]),
        end_ms=int(raw["end_ms"]),
        source_start_ms=int(raw.get("source_start_ms", 0)),
        source_end_ms=int(raw.get("source_end_ms", 0)),
        words=tuple(_word_from_dict(w) for w in raw.get("words") or ()),
        has_word_timing=bool(raw.get("has_word_timing", False)),
        style_preset=str(raw.get("style_preset") or ""),
        position=_position_from_dict(raw.get("position")),
        animation=str(raw.get("animation") or ""),
        emphasis=tuple(_emphasis_from_dict(e) for e in raw.get("emphasis") or ()),
        local_overrides=dict(local_ov) if isinstance(local_ov, dict) else {},
        enabled=bool(raw.get("enabled", True)),
        edited=bool(raw.get("edited", False)),
        track_index=int(track) if isinstance(track, int) and not isinstance(track, bool) else None,
        confidence=float(conf) if isinstance(conf, (int, float)) else None,
        speaker_confidence=float(spk_conf) if isinstance(spk_conf, (int, float)) else None,
        audio_intensity=float(intensity) if isinstance(intensity, (int, float)) else None,
        annotations=dict(ann) if isinstance(ann, dict) else {},
    )


def _subtitles_state_from_dict(raw: object) -> ManualSubtitleState:
    if raw is None:
        return ManualSubtitleState()
    if not isinstance(raw, dict):
        raise ValueError("Invalid subtitles state.")
    return ManualSubtitleState(
        speakers=tuple(_speaker_from_dict(s) for s in raw.get("speakers") or ()),
        transcripts=tuple(_transcript_from_dict(t) for t in raw.get("transcripts") or ()),
        events=tuple(_event_from_dict(e) for e in raw.get("events") or ()),
        reviewed=bool(raw.get("reviewed", False)),
    )


def _subtitle_settings_from_dict(raw: object) -> SubtitleSettings:
    if not isinstance(raw, dict):
        raise ValueError("Invalid SubtitleSettings settings.")
    cleaned = dict(raw)
    if "track_speaker_indices" in cleaned:
        vals = cleaned["track_speaker_indices"]
        if not isinstance(vals, (list, tuple)):
            raise ValueError("Invalid SubtitleSettings field track_speaker_indices.")
        cleaned["track_speaker_indices"] = tuple(int(v) for v in vals)
    if "audio_track_index" in cleaned and cleaned["audio_track_index"] is not None:
        val = cleaned["audio_track_index"]
        if isinstance(val, bool) or not isinstance(val, int):
            raise ValueError("Invalid SubtitleSettings field audio_track_index.")
    if "uppercase" in cleaned and cleaned["uppercase"] is not None:
        if not isinstance(cleaned["uppercase"], bool):
            raise ValueError("Invalid SubtitleSettings field uppercase.")
    return _record(SubtitleSettings, cleaned)


def project_record(project: ManualProject) -> dict:
    if project.source is None:
        raise ValueError("Open a source before saving a project.")
    data = asdict(project)
    data["version"] = SCHEMA_VERSION
    data["time_unit"] = "ms"
    data["source"]["path"] = str(project.source.path)
    data["source"].pop("timeline_path")
    data["editing_plan"] = plan_to_dict(project.editing_plan)
    data["director_state"] = director_state_to_dict(project.director_state)
    return data


def project_from_record(data: object) -> ManualProject:
    if (not isinstance(data, dict) or data.get("version") not in SUPPORTED_SCHEMA_VERSIONS
            or data.get("time_unit") != "ms"):
        raise ValueError("This Manual Clipping project format is unsupported.")
    try:
        source_values = dict(data["source"])
        path = source_values["path"]
        if not isinstance(path, str) or not path.strip():
            raise ValueError("The source path is missing.")
        source_values["path"] = Path(path)
        source_values.pop("timeline_path", None)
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
            _subtitle_settings_from_dict(settings.get("subtitles", {})),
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
        subtitles = _subtitles_state_from_dict(data.get("subtitles"))
        editing_plan = plan_from_dict(data.get("editing_plan"))
        director_state = director_state_from_dict(data.get("director_state"))
        project = ManualProject(
            source, tuple(clips), editing, _identifier(data.get("id")),
            subtitles=subtitles, editing_plan=editing_plan, director_state=director_state,
        )
        if isinstance(data.get("created_utc"), str):
            project.created_utc = data["created_utc"]
        return project
    except (KeyError, TypeError, AttributeError, OverflowError) as error:
        raise ValueError("The Manual Clipping project is malformed.") from error


def load_project(path: Path) -> ManualProject:
    if path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("This Manual Clipping project exceeds the 16 MiB document limit.")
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
