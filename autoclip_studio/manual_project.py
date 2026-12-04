"""In-memory Manual Clipping project and editing contracts."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from uuid import uuid4


@dataclass(frozen=True)
class MediaSource:
    path: Path
    duration_ms: int
    width: int = 0
    height: int = 0
    nominal_fps: float = 0.0
    size_bytes: int = 0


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
    language: str = "auto"
    speaker_colors: bool = False
    dynamic_position: bool = False
    animation: str = "None"
    style: str = "Clean"
    review: bool = True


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


EDITING_PRESETS = {
    "Original / Clean Cut": ("Clean", False),
    "Gaming Comedy": ("Gaming Comedy", True),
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


@dataclass
class ManualProject:
    source: MediaSource | None = None
    clips: tuple[ClipRange, ...] = ()
    editing: EditingSettings = field(default_factory=EditingSettings)

    @property
    def total_ms(self) -> int:
        return sum(clip.duration_ms for clip in self.clips)

    def estimated_combined_ms(self) -> int | None:
        transition = self.editing.transitions
        if self.editing.export.mode == "individual":
            return None
        if len(self.clips) <= 1 or transition.kind == "Hard Cut":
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
