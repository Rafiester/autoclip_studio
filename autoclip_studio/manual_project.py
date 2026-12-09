"""In-memory Manual Clipping project and editing contracts."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .manual_ai_director.policies import DirectorAnalysisState
from .manual_editing_plan import (
    EDITING_PRESET_CATALOG,
    ManualEditingPlan,
    build_composition_timeline,
    prune_stale_plan_events,
)
from .manual_subtitles import ManualSubtitleState, prune_stale_clip_subtitles


@dataclass(frozen=True)
class AudioTrack:
    index: int
    codec: str
    rate: int
    channels: int
    title: str = ""
    language: str = ""
    default: bool = False
    start_us: int = 0

    def display_label(self, position: int) -> str:
        """Build a neutral, metadata-rich display label without guessing track role from order."""
        base = self.title.strip() or f"Audio Track {position}"
        details: list[str] = [f"stream #{self.index}"]
        if self.language and self.language.lower() not in {"und", "unknown"}:
            details.append(self.language)
        if self.codec:
            details.append(self.codec)
        if self.channels:
            details.append(f"{self.channels}ch")
        if self.default:
            details.append("default")
        return f"{base} ({' · '.join(details)})"


@dataclass(frozen=True)
class MediaSource:
    path: Path
    duration_ms: int
    width: int = 0
    height: int = 0
    nominal_fps: float = 0.0
    size_bytes: int = 0
    modified_ns: int = 0
    container: str = ""
    codec: str = ""
    video_index: int = 0
    sample_aspect: str = ""
    display_aspect: str = ""
    nominal_rate: str = ""
    average_rate: str = ""
    time_base: str = ""
    origin_us: int = 0
    video_start_us: int = 0
    rotation: int = 0
    timing: str = "undetermined"
    audio: tuple[AudioTrack, ...] = ()
    timeline_path: Path | None = None

    @property
    def media_path(self) -> Path:
        return self.timeline_path or self.path

    @property
    def uses_raw_transport_stream(self) -> bool:
        return self.container == "mpegts" and self.timeline_path is None


@dataclass(frozen=True)
class ClipRange:
    id: str
    name: str
    start_ms: int
    end_ms: int

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms


@dataclass
class SubtitleSettings:
    enabled: bool = False
    mode: str = "standard"  # standard | gaming | manual
    language: str = "auto"
    model: str = ""
    audio_track_index: int | None = None
    track_speaker_indices: tuple[int, ...] = ()
    speaker_id_mode: str = "off"  # off | manual | tracks | auto
    speaker_colors: bool = False
    dynamic_position: bool = False
    animation: str = "None"
    style: str = "Clean"
    density: str = "Standard Phrase"
    delivery: str = "burn_in"  # burn_in | external_srt | external_ass | burn_in_and_files
    context_padding_ms: int = 1500
    initial_prompt: str = ""
    review: bool = True
    # Optional appearance overrides (empty / 0 / -1 / None = inherit preset)
    font_family: str = ""
    font_size: int = 0
    text_color: str = ""
    outline_width: float = -1.0
    outline_color: str = ""
    glow_intensity: float = -1.0
    shadow_opacity: float = -1.0
    shadow_offset: float = -1.0
    alignment: str = ""
    vertical_position: str = ""
    horizontal_position: str = ""
    max_width_pct: int = 0
    uppercase: bool | None = None
    word_emphasis: bool = True


@dataclass
class TransitionSettings:
    kind: str = "Hard Cut"
    duration_ms: int = 300
    apply_to_all: bool = True


@dataclass
class EffectSettings:
    enabled: tuple[str, ...] = ()


@dataclass
class AudioSettings:
    preserve_original: bool = True
    enhance: bool = False
    contextual_sounds: bool = False
    sound_intensity: str = "Medium"


@dataclass
class DirectorSettings:
    enabled: bool = False
    intensity: str = "Medium"
    effect_frequency: str = "Medium"
    humor_style: str = "Contextual"
    review: bool = True
    # Phase 4 AI Comedy Director controls (defaults preserve Phase 1–3 offline behavior)
    mode: str = "text"  # "manual" | "text" | "visual"
    provider: str = ""
    model: str = ""
    allow_visual_effects: bool = True
    allow_subtitles: bool = True
    allow_transitions: bool = True
    allow_sfx: bool = True
    allow_overlays: bool = True
    allow_visual_frames: bool = False
    max_input_tokens: int = 6000
    max_output_tokens: int = 2000
    max_requests: int = 4
    max_sampled_frames: int = 9
    max_repair_attempts: int = 1
    auto_apply: bool = False


@dataclass
class ExportSettings:
    mode: str = "combined"
    aspect_ratio: str = "Original"
    resolution: str = "Source"
    fps: str = "Source"
    codec: str = "H.264"
    acceleration: str = "Auto"
    precision: str = "Precise"
    folder: str = ""
    name: str = ""


EDITING_PRESETS = {
    "Original / Clean Cut": ("Clean", False),
    "Gaming Comedy": ("Gaming Comedy", True),
    "Gaming Minimal": ("Gaming Minimal", True),
    "Dramatic Montage": ("Clean", False),
    "Custom": None,
}


@dataclass
class EditingSettings:
    preset: str = "Original / Clean Cut"
    subtitles: SubtitleSettings = field(default_factory=SubtitleSettings)
    transitions: TransitionSettings = field(default_factory=TransitionSettings)
    effects: EffectSettings = field(default_factory=EffectSettings)
    audio: AudioSettings = field(default_factory=AudioSettings)
    director: DirectorSettings = field(default_factory=DirectorSettings)
    export: ExportSettings = field(default_factory=ExportSettings)

    def select_preset(self, name: str) -> None:
        defaults = EDITING_PRESETS[name]
        self.preset = name
        if defaults is not None:
            self.subtitles.style, self.subtitles.enabled = defaults
            if name == "Gaming Comedy":
                self.subtitles.mode = "gaming"
                self.subtitles.speaker_colors = True
                self.subtitles.dynamic_position = True
                self.subtitles.animation = "Pop-In"
                self.subtitles.density = "Short Phrase"
            elif name == "Gaming Minimal":
                self.subtitles.mode = "gaming"
                self.subtitles.speaker_colors = True
                self.subtitles.dynamic_position = False
                self.subtitles.animation = "Fade"
                self.subtitles.density = "Standard Phrase"
            elif name == "Dramatic Montage":
                self.subtitles.mode = "standard"
                self.subtitles.speaker_colors = False
                self.subtitles.dynamic_position = False
                self.subtitles.animation = "Fade"
                self.subtitles.density = "Standard Phrase"
            elif name == "Original / Clean Cut":
                self.subtitles.mode = "standard"
                self.subtitles.speaker_colors = False
                self.subtitles.dynamic_position = False
                self.subtitles.animation = "None"
                self.subtitles.density = "Standard Phrase"


@dataclass
class ManualProject:
    source: MediaSource | None = None
    clips: tuple[ClipRange, ...] = ()
    editing: EditingSettings = field(default_factory=EditingSettings)
    id: str = field(default_factory=lambda: uuid4().hex)
    created_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    subtitles: ManualSubtitleState = field(default_factory=ManualSubtitleState)
    editing_plan: ManualEditingPlan = field(default_factory=ManualEditingPlan)
    director_state: DirectorAnalysisState = field(default_factory=DirectorAnalysisState)

    def composition(self) -> tuple[tuple[ClipRange, int, int], ...]:
        """Return ranges and their half-open positions in the hard-cut composition."""
        offset = 0
        entries = []
        for clip in self.clips:
            end = offset + clip.duration_ms
            entries.append((clip, offset, end))
            offset = end
        return tuple(entries)

    @property
    def total_ms(self) -> int:
        return sum(clip.duration_ms for clip in self.clips)

    def estimated_combined_ms(self) -> int | None:
        if self.editing.export.mode == "individual":
            return None
        if len(self.clips) <= 1:
            return self.total_ms
        if self.editing_plan.has_overlapping_transitions():
            return build_composition_timeline(self, include_subtitles=False).total_duration_ms
        transition = self.editing.transitions
        if transition.kind == "Hard Cut":
            return self.total_ms
        if not transition.apply_to_all or transition.kind != "Crossfade":
            return None
        durations = [clip.duration_ms for clip in self.clips]
        overlap = sum(min(transition.duration_ms, left // 2, right // 2)
                      for left, right in zip(durations, durations[1:]))
        return self.total_ms - overlap


class SelectionState:
    """Owns temporary marks and bounded history of committed range edits."""

    def __init__(self) -> None:
        self.project = ManualProject()
        self.start_ms: int | None = None
        self.end_ms: int | None = None
        self.active_id: str | None = None
        self.editing_id: str | None = None
        self.undo_stack: list[tuple[ClipRange, ...]] = []
        self.redo_stack: list[tuple[ClipRange, ...]] = []

    @property
    def valid(self) -> bool:
        return (self.project.source is not None and self.start_ms is not None and self.end_ms is not None
                and 0 <= self.start_ms < self.end_ms <= self.project.source.duration_ms)

    def clear_marks(self) -> None:
        self.start_ms = self.end_ms = None
        self.editing_id = None

    def reset_source(self, source: MediaSource | None) -> None:
        self.project.source = source
        self.project.clips = ()
        self.project.subtitles = ManualSubtitleState()
        self.project.editing_plan = ManualEditingPlan()
        self.active_id = None
        self.clear_marks()
        self.undo_stack.clear()
        self.redo_stack.clear()

    def clear_clips(self) -> None:
        self._change(())
        self.clear_marks()

    def clip(self, clip_id: str | None) -> ClipRange | None:
        return next((clip for clip in self.project.clips if clip.id == clip_id), None)

    def commit(self) -> bool:
        start, end = self.start_ms, self.end_ms
        if start is None or end is None or not self.valid:
            return False
        clip = self.clip(self.editing_id)
        if clip:
            clips = tuple(replace(item, start_ms=start, end_ms=end) if item.id == clip.id else item
                          for item in self.project.clips)
        else:
            names = {item.name for item in self.project.clips}
            number = len(self.project.clips) + 1
            while f"Clip {number}" in names:
                number += 1
            clip = ClipRange(uuid4().hex, f"Clip {number}", start, end)
            clips = (*self.project.clips, clip)
        self._change(clips)
        self.active_id = clip.id
        self.clear_marks()
        return True

    def edit_range(self, clip: ClipRange) -> None:
        self.active_id = self.editing_id = clip.id
        self.start_ms, self.end_ms = clip.start_ms, clip.end_ms

    def remove(self, clip_id: str) -> None:
        self._change(tuple(clip for clip in self.project.clips if clip.id != clip_id))
        if self.editing_id == clip_id:
            self.clear_marks()

    def rename(self, clip_id: str, name: str) -> None:
        if name.strip():
            self._change(tuple(replace(clip, name=name.strip()) if clip.id == clip_id else clip
                               for clip in self.project.clips))

    def move(self, clip_id: str, offset: int) -> None:
        clips = list(self.project.clips)
        for index, clip in enumerate(clips):
            if clip.id == clip_id and 0 <= index + offset < len(clips):
                clips.insert(index + offset, clips.pop(index))
                self._change(tuple(clips))
                return

    def _restore(self, clips: tuple[ClipRange, ...]) -> None:
        self.project.clips = clips
        prune_stale_clip_subtitles(self.project.subtitles, clips)
        prune_stale_plan_events(self.project.editing_plan, clips)
        if self.clip(self.active_id) is None:
            self.active_id = None

    def _change(self, clips: tuple[ClipRange, ...]) -> None:
        if clips == self.project.clips:
            return
        self.undo_stack.append(self.project.clips)
        del self.undo_stack[:-100]
        self.redo_stack.clear()
        self._restore(clips)

    def undo(self) -> None:
        if self.undo_stack:
            self.redo_stack.append(self.project.clips)
            self._restore(self.undo_stack.pop())
            self.clear_marks()

    def redo(self) -> None:
        if self.redo_stack:
            self.undo_stack.append(self.project.clips)
            self._restore(self.redo_stack.pop())
            self.clear_marks()


def timestamp(ms: int) -> str:
    seconds, milliseconds = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{milliseconds:03d}"

def parse_timestamp(text: str) -> int:
    """Read seconds or H:MM:SS.mmm into integer milliseconds."""
    from decimal import Decimal, InvalidOperation

    parts = text.strip().split(":")
    if not 1 <= len(parts) <= 3 or any(not item.isdecimal() for item in parts[:-1]):
        raise ValueError("Enter seconds or a time such as 01:02:03.456.")
    try:
        seconds = Decimal(parts[-1])
        if not seconds.is_finite() or seconds < 0 or (len(parts) > 1 and seconds >= 60):
            raise ValueError("Seconds must be nonnegative and below 60 in a timecode.")
        if len(parts) == 3 and int(parts[1]) >= 60:
            raise ValueError("Minutes must be below 60 in a timecode.")
        total = seconds + sum(int(part) * 60 ** index for index, part in enumerate(reversed(parts[:-1]), 1))
        return round(total * 1000)
    except InvalidOperation as error:
        raise ValueError("Enter seconds or a time such as 01:02:03.456.") from error
