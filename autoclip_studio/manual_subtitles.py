"""Structured Phase 2 subtitle, transcript, speaker, timing, and segmentation contracts.

Authoritative timestamps use integer milliseconds matching ManualProject's
half-open range contract:
  1. Source timeline:      [source_start_ms, source_end_ms) relative to FFprobe origin.
  2. Clip-local timeline:  [start_ms, end_ms) relative to clip.start_ms.
  3. Composition timeline: [composed_start_ms, composed_end_ms) in ordered output.

Raw transcription records are stored separately from user-editable SubtitleEvent
entries so style, speaker color, animation, and clip reordering never require
re-running Whisper.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any, Sequence
import unicodedata
from uuid import uuid4

from .subtitles import SrtValidationError, parse_srt_file

UNKNOWN_SPEAKER_ID = "unknown"
UNKNOWN_SPEAKER_NAME = "Unknown Speaker"

SPEAKER_PALETTE: tuple[tuple[str, str], ...] = (
    ("Cyan", "#00E5FF"),
    ("Green", "#39FF14"),
    ("Purple", "#C084FC"),
    ("Red", "#FF4D6D"),
    ("Yellow", "#FFD60A"),
    ("Orange", "#FF9F1C"),
    ("Blue", "#4CC9F0"),
)

CAPTION_LANES: tuple[str, ...] = (
    "lower_center",
    "upper_center",
    "lower_left",
    "lower_right",
    "upper_left",
    "upper_right",
    "middle_left",
    "middle_right",
)

LANE_LABELS: dict[str, str] = {
    "lower_center": "Lower Center",
    "upper_center": "Upper Center",
    "lower_left": "Lower Left",
    "lower_right": "Lower Right",
    "upper_left": "Upper Left",
    "upper_right": "Upper Right",
    "middle_left": "Middle Left",
    "middle_right": "Middle Right",
}

CAPTION_DENSITIES: tuple[str, ...] = (
    "Short Phrase",
    "Standard Phrase",
    "Word Highlight",
    "Full Sentence",
)

SUBTITLE_PRESETS: tuple[str, ...] = (
    "Clean",
    "Gaming Comedy",
    "Gaming Minimal",
    "Custom",
)

SUBTITLE_ANIMATIONS: tuple[str, ...] = (
    "None",
    "Fade",
    "Pop-In",
    "Bounce",
    "Progressive Reveal",
    "Word Highlight",
    "Emphasis Punch",
    "Text Shake",
)

SUBTITLE_DELIVERY_MODES: tuple[str, ...] = (
    "burn_in",
    "external_srt",
    "external_ass",
    "burn_in_and_files",
)

SUBTITLE_MODES: tuple[str, ...] = (
    "standard",
    "gaming",
    "manual",
)

SPEAKER_ID_MODES: tuple[str, ...] = (
    "off",
    "manual",
    "tracks",
    "auto",
)

_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_SENTENCE_END = frozenset(".!?")
_CLAUSE_END = frozenset(",;:")
_HYPHEN_CHARS = frozenset("-\u2010\u2011\u2013\u2014")
_EDGE_BLEED_MS = 50


def is_valid_hex_color(value: str) -> bool:
    return isinstance(value, str) and bool(_HEX_COLOR_RE.match(value.strip()))


def normalize_hex_color(value: str, fallback: str = "#FFFFFF") -> str:
    if isinstance(value, str) and _HEX_COLOR_RE.match(value.strip()):
        return value.strip().upper()
    return fallback.upper()


def palette_color_for_index(index: int) -> str:
    return SPEAKER_PALETTE[index % len(SPEAKER_PALETTE)][1]


@dataclass(frozen=True)
class WordTiming:
    """Single word timing in integer milliseconds (clip-local inside SubtitleEvent,
    or clip-local inside TranscriptSegment)."""
    start_ms: int
    end_ms: int
    text: str
    estimated: bool = False
    confidence: float | None = None


@dataclass(frozen=True)
class TranscriptSegment:
    """Raw recognized speech segment preserving both source and clip-local timing."""
    id: str
    source_start_ms: int
    source_end_ms: int
    clip_start_ms: int
    clip_end_ms: int
    text: str
    words: tuple[WordTiming, ...] = ()
    speaker_id: str | None = None
    confidence: float | None = None
    speaker_confidence: float | None = None
    original_text: str = ""
    edited: bool = False


@dataclass(frozen=True)
class ClipTranscriptRecord:
    """Raw transcription result for a specific (clip_id, audio_track_index)."""
    id: str
    source_id: str
    clip_id: str
    clip_start_ms: int
    clip_end_ms: int
    audio_track_index: int
    language: str
    backend: str
    model: str
    context_padding_ms: int = 1500
    has_word_timestamps: bool = False
    segments: tuple[TranscriptSegment, ...] = ()
    cache_key: str = ""
    created_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


@dataclass(frozen=True)
class SpeakerProfile:
    """Stable speaker identity decoupled from display name."""
    id: str
    name: str
    color: str
    outline_color: str = ""
    glow_color: str = ""
    text_color: str = ""
    default_lane: str = "lower_center"
    origin: str = "manual"  # manual | track | diarization | default
    track_index: int | None = None
    user_overridden: bool = False

    @property
    def effective_outline_color(self) -> str:
        return normalize_hex_color(self.outline_color or self.color, "#00E5FF")

    @property
    def effective_glow_color(self) -> str:
        return normalize_hex_color(self.glow_color or self.color, "#00E5FF")


@dataclass(frozen=True)
class EmphasisSpan:
    """Structured local emphasis over [start_word, end_word) without altering text."""
    start_word: int
    end_word: int
    color: str = ""
    scale: float = 1.18
    bold: bool | None = None
    italic: bool | None = None
    outline_boost: float = 0.0
    glow: bool = False
    animation_override: str = ""


@dataclass(frozen=True)
class SubtitlePositionOverride:
    """Resolution-independent caption placement override."""
    lane: str = ""
    x_norm: float | None = None
    y_norm: float | None = None


@dataclass(frozen=True)
class SubtitleEvent:
    """Non-destructive, user-editable styled subtitle event in clip-local time.

    Phase 3 / Phase 4 extension points:
      - `emphasis`: word-range local styling overrides
      - `local_overrides`: validated per-event style overrides
      - `audio_intensity`: optional normalized RMS/peak marker [0..1]
      - `annotations`: optional Phase 3/4 semantic tags (never alters raw transcript)
    """
    id: str
    clip_id: str
    speaker_id: str = UNKNOWN_SPEAKER_ID
    text: str = ""
    original_text: str = ""
    start_ms: int = 0
    end_ms: int = 0
    source_start_ms: int = 0
    source_end_ms: int = 0
    words: tuple[WordTiming, ...] = ()
    has_word_timing: bool = False
    style_preset: str = ""
    position: SubtitlePositionOverride | None = None
    animation: str = ""
    emphasis: tuple[EmphasisSpan, ...] = ()
    local_overrides: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    edited: bool = False
    track_index: int | None = None
    confidence: float | None = None
    speaker_confidence: float | None = None
    audio_intensity: float | None = None
    annotations: dict[str, Any] = field(default_factory=dict)

    @property
    def duration_ms(self) -> int:
        return max(0, self.end_ms - self.start_ms)


@dataclass(frozen=True)
class ComposedSubtitleEvent:
    """Subtitle event projected onto the ordered composition timeline."""
    event: SubtitleEvent
    clip_index: int
    clip_name: str
    composed_start_ms: int
    composed_end_ms: int
    clip_local_start_ms: int
    clip_local_end_ms: int
    source_start_ms: int
    source_end_ms: int
    words: tuple[WordTiming, ...] = ()


@dataclass
class ManualSubtitleState:
    """Project-scoped subtitle state persisted compatibly in ManualProject."""
    speakers: tuple[SpeakerProfile, ...] = ()
    transcripts: tuple[ClipTranscriptRecord, ...] = ()
    events: tuple[SubtitleEvent, ...] = ()
    reviewed: bool = False

    def speaker(self, speaker_id: str | None) -> SpeakerProfile | None:
        if not speaker_id:
            return None
        return next((item for item in self.speakers if item.id == speaker_id), None)

    def event(self, event_id: str | None) -> SubtitleEvent | None:
        if not event_id:
            return None
        return next((item for item in self.events if item.id == event_id), None)

    def events_for_clip(self, clip_id: str, *, enabled_only: bool = False) -> tuple[SubtitleEvent, ...]:
        items = [
            ev for ev in self.events
            if ev.clip_id == clip_id and (not enabled_only or ev.enabled)
        ]
        items.sort(key=lambda ev: (ev.start_ms, ev.end_ms, ev.id))
        return tuple(items)

    def has_manual_edits(self) -> bool:
        return any(ev.edited for ev in self.events)


@dataclass(frozen=True)
class SubtitleValidationIssue:
    severity: str  # "error" | "warning"
    code: str
    message: str
    event_id: str = ""
    clip_id: str = ""


@dataclass(frozen=True)
class SubtitleValidationReport:
    issues: tuple[SubtitleValidationIssue, ...] = ()

    @property
    def errors(self) -> tuple[SubtitleValidationIssue, ...]:
        return tuple(item for item in self.issues if item.severity == "error")

    @property
    def warnings(self) -> tuple[SubtitleValidationIssue, ...]:
        return tuple(item for item in self.issues if item.severity == "warning")

    @property
    def valid(self) -> bool:
        return not self.errors


class SubtitleHistory:
    """Bounded undo/redo history for Subtitle Review edits (up to 100 snapshots)."""

    def __init__(self, limit: int = 100) -> None:
        self.limit = max(10, int(limit))
        self.undo_stack: list[tuple[tuple[SpeakerProfile, ...], tuple[SubtitleEvent, ...]]] = []
        self.redo_stack: list[tuple[tuple[SpeakerProfile, ...], tuple[SubtitleEvent, ...]]] = []

    def push(self, state: ManualSubtitleState) -> None:
        snap = (state.speakers, state.events)
        if self.undo_stack and self.undo_stack[-1] == snap:
            return
        self.undo_stack.append(snap)
        if len(self.undo_stack) > self.limit:
            del self.undo_stack[:-self.limit]
        self.redo_stack.clear()

    def can_undo(self) -> bool:
        return bool(self.undo_stack)

    def can_redo(self) -> bool:
        return bool(self.redo_stack)

    def undo(self, state: ManualSubtitleState) -> bool:
        if not self.undo_stack:
            return False
        self.redo_stack.append((state.speakers, state.events))
        state.speakers, state.events = self.undo_stack.pop()
        return True

    def redo(self, state: ManualSubtitleState) -> bool:
        if not self.redo_stack:
            return False
        self.undo_stack.append((state.speakers, state.events))
        state.speakers, state.events = self.redo_stack.pop()
        return True

    def clear(self) -> None:
        self.undo_stack.clear()
        self.redo_stack.clear()


# ---------------------------------------------------------------------------
# Three-domain timestamp mapping & boundary clipping
# ---------------------------------------------------------------------------

def source_to_clip_ms(source_ms: int, clip_start_ms: int) -> int:
    return int(source_ms) - int(clip_start_ms)


def clip_to_source_ms(clip_local_ms: int, clip_start_ms: int) -> int:
    return int(clip_start_ms) + int(clip_local_ms)


def clip_to_composition_ms(
    clip_local_ms: int,
    clip_id: str,
    composition: Sequence[tuple[Any, int, int]],
    *,
    transition_overlaps_ms: Sequence[int] | None = None,
) -> int | None:
    """Project a clip-local timestamp into composition time, honoring optional
    Phase 3 transition overlap offsets without requiring re-transcription."""
    cumulative_overlap = 0
    for idx, (clip, comp_start, _comp_end) in enumerate(composition):
        if idx > 0 and transition_overlaps_ms and idx - 1 < len(transition_overlaps_ms):
            cumulative_overlap += max(0, int(transition_overlaps_ms[idx - 1]))
        if clip.id == clip_id:
            return max(0, int(comp_start) - cumulative_overlap + int(clip_local_ms))
    return None


def map_events_to_composition(
    project: Any,
    events: Sequence[SubtitleEvent] | None = None,
    *,
    enabled_only: bool = True,
    transition_overlaps_ms: Sequence[int] | None = None,
) -> tuple[ComposedSubtitleEvent, ...]:
    """Map clip-local SubtitleEvents onto the project's ordered composition timeline.

    Supports reordered clips, repeated source ranges, overlapping source selections,
    and future Phase 3 transition overlaps without re-running Whisper.
    """
    source_events = project.subtitles.events if events is None else events
    by_clip: dict[str, list[SubtitleEvent]] = {}
    for ev in source_events:
        if enabled_only and not ev.enabled:
            continue
        by_clip.setdefault(ev.clip_id, []).append(ev)

    composition = project.composition()
    mapped: list[ComposedSubtitleEvent] = []
    cumulative_overlap = 0
    for idx, (clip, comp_start, _comp_end) in enumerate(composition):
        if idx > 0 and transition_overlaps_ms and idx - 1 < len(transition_overlaps_ms):
            cumulative_overlap += max(0, int(transition_overlaps_ms[idx - 1]))
        effective_start = max(0, comp_start - cumulative_overlap)
        clip_dur = clip.duration_ms
        for ev in sorted(by_clip.get(clip.id, ()), key=lambda item: (item.start_ms, item.end_ms, item.id)):
            local_start = max(0, min(clip_dur, int(ev.start_ms)))
            local_end = max(0, min(clip_dur, int(ev.end_ms)))
            if local_end <= local_start:
                continue
            comp_ev_start = effective_start + local_start
            comp_ev_end = effective_start + local_end
            mapped_words: list[WordTiming] = []
            if ev.has_word_timing and ev.words:
                for w in ev.words:
                    ws = max(local_start, min(local_end, int(w.start_ms)))
                    we = max(ws, min(local_end, int(w.end_ms)))
                    if we > ws:
                        mapped_words.append(
                            WordTiming(
                                effective_start + ws,
                                effective_start + we,
                                w.text,
                                estimated=w.estimated,
                                confidence=w.confidence,
                            )
                        )
            mapped.append(
                ComposedSubtitleEvent(
                    event=ev,
                    clip_index=idx,
                    clip_name=clip.name,
                    composed_start_ms=comp_ev_start,
                    composed_end_ms=comp_ev_end,
                    clip_local_start_ms=local_start,
                    clip_local_end_ms=local_end,
                    source_start_ms=clip.start_ms + local_start,
                    source_end_ms=clip.start_ms + local_end,
                    words=tuple(mapped_words),
                )
            )
    mapped.sort(key=lambda item: (item.composed_start_ms, item.composed_end_ms, item.clip_index, item.event.id))
    return tuple(mapped)


def _is_pure_punct(text: str) -> bool:
    return bool(text) and all(unicodedata.category(ch).startswith("P") for ch in text)


def _merge_split_words(words: list[WordTiming]) -> list[WordTiming]:
    """Attach split hyphenated stems and detached trailing punctuation cleanly."""
    merged: list[WordTiming] = []
    join_next = False
    for raw in words:
        text = raw.text.strip()
        if not text:
            continue
        if join_next and merged:
            prev = merged[-1]
            merged[-1] = WordTiming(
                prev.start_ms, max(prev.end_ms, raw.end_ms), prev.text + text,
                estimated=prev.estimated or raw.estimated, confidence=prev.confidence,
            )
            join_next = text[-1] in _HYPHEN_CHARS
            continue
        if merged:
            prev = merged[-1]
            gap = raw.start_ms - prev.end_ms
            if text in _HYPHEN_CHARS and gap <= 350:
                merged[-1] = WordTiming(
                    prev.start_ms, max(prev.end_ms, raw.end_ms), prev.text + "-",
                    estimated=prev.estimated or raw.estimated, confidence=prev.confidence,
                )
                join_next = True
                continue
            if (text[0] in _HYPHEN_CHARS or text[0] in "'’" or _is_pure_punct(text)) and gap <= 350:
                merged[-1] = WordTiming(
                    prev.start_ms, max(prev.end_ms, raw.end_ms), prev.text + text,
                    estimated=prev.estimated or raw.estimated, confidence=prev.confidence,
                )
                join_next = False
                continue
        merged.append(WordTiming(raw.start_ms, raw.end_ms, text, raw.estimated, raw.confidence))
        join_next = False
    return merged


def clip_raw_segments_to_range(
    raw_segments: Sequence[dict[str, Any]],
    *,
    extract_origin_ms: int,
    clip_start_ms: int,
    clip_end_ms: int,
    audio_offset_ms: int = 0,
) -> tuple[tuple[TranscriptSegment, ...], bool]:
    """Convert backend segments (relative to extracted audio start) into clipped
    TranscriptSegment records strictly bounded to [clip_start_ms, clip_end_ms).

    Boundary policy:
      - Context audio outside [clip_start_ms, clip_end_ms) is discarded.
      - Half-open intersection [clip_start_ms, clip_end_ms) prevents duplicate
        captions across adjacent ranges [A, B) and [B, C).
      - Words partially crossing a boundary are retained only if at least 50 ms
        (or >=25% of their duration) falls inside the clip; otherwise dropped as
        edge bleed.
      - Word timings are validated monotonically; invalid or missing word arrays
        fall back to segment-level timing with has_word_timestamps=False (never
        fabricated).
    """
    clip_dur = max(0, int(clip_end_ms) - int(clip_start_ms))
    if clip_dur <= 0:
        return (), False

    result: list[TranscriptSegment] = []
    any_valid_words = False

    for raw in raw_segments:
        text = str(raw.get("text") or "").strip()
        if not text:
            continue
        raw_s = raw.get("start")
        raw_e = raw.get("end")
        if raw_s is None or raw_e is None:
            continue
        try:
            src_s = int(round(float(raw_s) * 1000)) + int(extract_origin_ms) + int(audio_offset_ms)
            src_e = int(round(float(raw_e) * 1000)) + int(extract_origin_ms) + int(audio_offset_ms)
        except (TypeError, ValueError):
            continue
        if src_e <= src_s:
            continue
        # Half-open intersection with [clip_start_ms, clip_end_ms)
        if src_e <= clip_start_ms or src_s >= clip_end_ms:
            continue

        conf_raw = raw.get("confidence")
        confidence: float | None = None
        if isinstance(conf_raw, (int, float)) and 0.0 <= float(conf_raw) <= 1.0:
            confidence = float(conf_raw)

        # Validate word timestamps if provided
        raw_words = raw.get("words") or ()
        parsed_words: list[WordTiming] = []
        words_valid = bool(raw_words)
        prev_ws: int | None = None
        for item in raw_words:
            w_text = str(item.get("word") if "word" in item else item.get("text", "")).strip()
            if not w_text:
                continue
            try:
                ws_src = int(round(float(item["start"]) * 1000)) + int(extract_origin_ms) + int(audio_offset_ms)
                we_src = int(round(float(item["end"]) * 1000)) + int(extract_origin_ms) + int(audio_offset_ms)
            except (KeyError, TypeError, ValueError):
                words_valid = False
                break
            if prev_ws is not None and ws_src + 50 < prev_ws:
                words_valid = False
                break
            prev_ws = ws_src
            w_conf = item.get("confidence")
            w_conf_val = float(w_conf) if isinstance(w_conf, (int, float)) and 0.0 <= float(w_conf) <= 1.0 else None
            parsed_words.append(WordTiming(ws_src, max(ws_src, we_src), w_text, estimated=False, confidence=w_conf_val))

        if words_valid and parsed_words:
            merged_words = _merge_split_words(parsed_words)
            zero_dur = sum(1 for w in merged_words if w.end_ms <= w.start_ms)
            if not merged_words or zero_dur == len(merged_words) or (zero_dur / len(merged_words) >= 0.45):
                words_valid = False
            else:
                # Repair isolated zero-duration tokens tightly without fabricating whole-segment timing
                repaired: list[WordTiming] = []
                for idx, w in enumerate(merged_words):
                    ws, we = w.start_ms, w.end_ms
                    if repaired:
                        ws = max(ws, repaired[-1].end_ms)
                    if we <= ws:
                        nxt_s = merged_words[idx + 1].start_ms if idx + 1 < len(merged_words) else max(src_e, ws + 40)
                        we = max(ws + 20, min(nxt_s, ws + 80))
                    repaired.append(WordTiming(ws, we, w.text, w.estimated, w.confidence))
                # Clip words to [clip_start_ms, clip_end_ms)
                clipped_words: list[WordTiming] = []
                for w in repaired:
                    orig_dur = max(1, w.end_ms - w.start_ms)
                    rel_s = w.start_ms - clip_start_ms
                    rel_e = w.end_ms - clip_start_ms
                    clamped_s = max(0, rel_s)
                    clamped_e = min(clip_dur, rel_e)
                    kept = clamped_e - clamped_s
                    if kept <= 0:
                        continue
                    if (rel_s < 0 or rel_e > clip_dur) and kept < _EDGE_BLEED_MS and (kept / orig_dur) < 0.25:
                        continue
                    if clipped_words:
                        clamped_s = max(clamped_s, clipped_words[-1].end_ms)
                    if clamped_e > clamped_s:
                        clipped_words.append(
                            WordTiming(clamped_s, clamped_e, w.text, estimated=False, confidence=w.confidence)
                        )
                if not clipped_words:
                    continue
                any_valid_words = True
                loc_s = clipped_words[0].start_ms
                loc_e = clipped_words[-1].end_ms
                seg_text = " ".join(w.text for w in clipped_words)
                result.append(
                    TranscriptSegment(
                        id=uuid4().hex,
                        source_start_ms=clip_start_ms + loc_s,
                        source_end_ms=clip_start_ms + loc_e,
                        clip_start_ms=loc_s,
                        clip_end_ms=loc_e,
                        text=seg_text,
                        words=tuple(clipped_words),
                        speaker_id=raw.get("speaker_id"),
                        confidence=confidence,
                        speaker_confidence=raw.get("speaker_confidence"),
                        original_text=seg_text,
                        edited=False,
                    )
                )
                continue

        # Segment-level fallback (no valid word timings)
        orig_seg_dur = max(1, src_e - src_s)
        loc_s = max(0, src_s - clip_start_ms)
        loc_e = min(clip_dur, src_e - clip_start_ms)
        kept = loc_e - loc_s
        if kept <= 0:
            continue
        if (src_s < clip_start_ms or src_e > clip_end_ms) and kept < 80 and (kept / orig_seg_dur) < 0.20:
            continue
        result.append(
            TranscriptSegment(
                id=uuid4().hex,
                source_start_ms=clip_start_ms + loc_s,
                source_end_ms=clip_start_ms + loc_e,
                clip_start_ms=loc_s,
                clip_end_ms=loc_e,
                text=text,
                words=(),
                speaker_id=raw.get("speaker_id"),
                confidence=confidence,
                speaker_confidence=raw.get("speaker_confidence"),
                original_text=text,
                edited=False,
            )
        )

    result.sort(key=lambda seg: (seg.clip_start_ms, seg.clip_end_ms, seg.id))
    return tuple(result), any_valid_words


# ---------------------------------------------------------------------------
# Caption segmentation engine
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SegmentationPolicy:
    max_words: int
    max_chars: int
    max_duration_ms: int
    min_duration_ms: int
    pause_break_ms: int


_DENSITY_POLICIES: dict[str, SegmentationPolicy] = {
    "Short Phrase": SegmentationPolicy(
        max_words=4, max_chars=24, max_duration_ms=2200, min_duration_ms=420, pause_break_ms=340,
    ),
    "Standard Phrase": SegmentationPolicy(
        max_words=7, max_chars=38, max_duration_ms=3600, min_duration_ms=520, pause_break_ms=420,
    ),
    "Word Highlight": SegmentationPolicy(
        max_words=3, max_chars=20, max_duration_ms=1800, min_duration_ms=350, pause_break_ms=300,
    ),
    "Full Sentence": SegmentationPolicy(
        max_words=14, max_chars=74, max_duration_ms=6000, min_duration_ms=650, pause_break_ms=650,
    ),
}


def segmentation_policy(density: str) -> SegmentationPolicy:
    return _DENSITY_POLICIES.get(density, _DENSITY_POLICIES["Standard Phrase"])


def _group_words_for_policy(words: Sequence[WordTiming], policy: SegmentationPolicy) -> list[list[WordTiming]]:
    if not words:
        return []
    groups: list[list[WordTiming]] = []
    for word in words:
        if not groups:
            groups.append([word])
            continue
        current = groups[-1]
        prev = current[-1]
        pause_ms = word.start_ms - prev.end_ms
        prev_char = prev.text[-1] if prev.text else ""
        projected_chars = sum(len(item.text) + 1 for item in current) + len(word.text)
        projected_dur = word.end_ms - current[0].start_ms
        should_break = (
            pause_ms > policy.pause_break_ms
            or prev_char in _SENTENCE_END
            or (prev_char in _CLAUSE_END and (len(current) >= 2 or (prev.end_ms - current[0].start_ms) >= 650))
            or len(current) >= policy.max_words
            or projected_chars > policy.max_chars
            or projected_dur > policy.max_duration_ms
        )
        if should_break:
            groups.append([word])
        else:
            current.append(word)

    # Anti-orphan rebalance for smoother reading rhythm (avoid 4+1 tails in same clause)
    if policy.max_words >= 3 and len(groups) > 1:
        changed = True
        while changed:
            changed = False
            for idx in range(1, len(groups)):
                prev_g = groups[idx - 1]
                curr_g = groups[idx]
                if len(curr_g) != 1 or len(prev_g) < 3:
                    continue
                gap = curr_g[0].start_ms - prev_g[-1].end_ms
                prev_char = prev_g[-1].text[-1] if prev_g[-1].text else ""
                if gap > policy.pause_break_ms or prev_char in _SENTENCE_END:
                    continue
                tail = prev_g[-1]
                combined_chars = len(tail.text) + 1 + len(curr_g[0].text)
                if combined_chars <= policy.max_chars + 4:
                    groups[idx - 1] = prev_g[:-1]
                    groups[idx] = [tail, curr_g[0]]
                    changed = True
                    break
    return groups


def _split_unworded_text(text: str, policy: SegmentationPolicy) -> list[str]:
    """Split segment text into readable phrase chunks when word timestamps are absent."""
    cleaned = " ".join(text.split())
    if not cleaned:
        return []
    tokens = cleaned.split(" ")
    if len(tokens) <= policy.max_words and len(cleaned) <= policy.max_chars:
        return [cleaned]
    chunks: list[list[str]] = []
    for tok in tokens:
        if not chunks:
            chunks.append([tok])
            continue
        cur = chunks[-1]
        prev_char = cur[-1][-1] if cur[-1] else ""
        projected = sum(len(w) + 1 for w in cur) + len(tok)
        if (
            prev_char in _SENTENCE_END
            or (prev_char in _CLAUSE_END and len(cur) >= 2)
            or len(cur) >= policy.max_words
            or projected > policy.max_chars
        ):
            chunks.append([tok])
        else:
            cur.append(tok)
    if len(chunks) > 1 and len(chunks[-1]) == 1 and len(chunks[-2]) >= 3:
        chunks[-1].insert(0, chunks[-2].pop())
    return [" ".join(c) for c in chunks]


def segment_transcript_to_events(
    record: ClipTranscriptRecord,
    *,
    density: str = "Standard Phrase",
    default_speaker_id: str = UNKNOWN_SPEAKER_ID,
    style_preset: str = "",
    animation: str = "",
) -> tuple[SubtitleEvent, ...]:
    """Segment a ClipTranscriptRecord into readable, bounded clip-local SubtitleEvents.

    Never removes meaningful dialogue, avoids ultra-short unreadable flashes by
    extending cleanly into available silence (without overlapping same-speaker
    subsequent captions), and never fabricates word timings when missing.
    """
    policy = segmentation_policy(density)
    clip_dur = max(0, record.clip_end_ms - record.clip_start_ms)
    if clip_dur <= 0:
        return ()

    raw_events: list[SubtitleEvent] = []
    for seg in record.segments:
        speaker = seg.speaker_id or default_speaker_id
        if seg.words:
            for grp in _group_words_for_policy(seg.words, policy):
                text = " ".join(w.text for w in grp).strip()
                if not text:
                    continue
                start_ms = max(0, min(clip_dur, grp[0].start_ms))
                end_ms = max(start_ms, min(clip_dur, grp[-1].end_ms))
                if end_ms <= start_ms:
                    continue
                raw_events.append(
                    SubtitleEvent(
                        id=uuid4().hex,
                        clip_id=record.clip_id,
                        speaker_id=speaker,
                        text=text,
                        original_text=text,
                        start_ms=start_ms,
                        end_ms=end_ms,
                        source_start_ms=record.clip_start_ms + start_ms,
                        source_end_ms=record.clip_start_ms + end_ms,
                        words=tuple(grp),
                        has_word_timing=True,
                        style_preset=style_preset,
                        animation=animation,
                        enabled=True,
                        edited=False,
                        track_index=record.audio_track_index,
                        confidence=seg.confidence,
                        speaker_confidence=seg.speaker_confidence,
                    )
                )
        else:
            chunks = _split_unworded_text(seg.text, policy)
            if not chunks:
                continue
            seg_start = max(0, min(clip_dur, seg.clip_start_ms))
            seg_end = max(seg_start, min(clip_dur, seg.clip_end_ms))
            span = seg_end - seg_start
            if span <= 0:
                continue
            if len(chunks) == 1:
                raw_events.append(
                    SubtitleEvent(
                        id=uuid4().hex,
                        clip_id=record.clip_id,
                        speaker_id=speaker,
                        text=chunks[0],
                        original_text=chunks[0],
                        start_ms=seg_start,
                        end_ms=seg_end,
                        source_start_ms=record.clip_start_ms + seg_start,
                        source_end_ms=record.clip_start_ms + seg_end,
                        words=(),
                        has_word_timing=False,
                        style_preset=style_preset,
                        animation=animation,
                        enabled=True,
                        edited=False,
                        track_index=record.audio_track_index,
                        confidence=seg.confidence,
                        speaker_confidence=seg.speaker_confidence,
                    )
                )
            else:
                # Proportionally split segment interval across phrase chunks; keep has_word_timing=False
                weights = [max(1, len(c)) for c in chunks]
                total_w = sum(weights)
                cursor = seg_start
                for idx, (chunk_text, weight) in enumerate(zip(chunks, weights)):
                    c_end = seg_end if idx == len(chunks) - 1 else min(seg_end, cursor + round(span * weight / total_w))
                    if c_end <= cursor:
                        c_end = min(seg_end, cursor + 100)
                    if c_end > cursor:
                        raw_events.append(
                            SubtitleEvent(
                                id=uuid4().hex,
                                clip_id=record.clip_id,
                                speaker_id=speaker,
                                text=chunk_text,
                                original_text=chunk_text,
                                start_ms=cursor,
                                end_ms=c_end,
                                source_start_ms=record.clip_start_ms + cursor,
                                source_end_ms=record.clip_start_ms + c_end,
                                words=(),
                                has_word_timing=False,
                                style_preset=style_preset,
                                animation=animation,
                                enabled=True,
                                edited=False,
                                track_index=record.audio_track_index,
                                confidence=seg.confidence,
                                speaker_confidence=seg.speaker_confidence,
                            )
                        )
                    cursor = c_end

    # Enforce readable minimum duration per speaker without overlapping same-speaker next caption
    raw_events.sort(key=lambda ev: (ev.start_ms, ev.end_ms, ev.id))
    by_speaker: dict[str, list[SubtitleEvent]] = {}
    for ev in raw_events:
        by_speaker.setdefault(ev.speaker_id, []).append(ev)

    adjusted: list[SubtitleEvent] = []
    for spk_events in by_speaker.values():
        for idx, ev in enumerate(spk_events):
            next_start = spk_events[idx + 1].start_ms if idx + 1 < len(spk_events) else clip_dur
            start_ms = ev.start_ms
            if idx > 0 and start_ms < spk_events[idx - 1].end_ms:
                start_ms = spk_events[idx - 1].end_ms
            end_ms = ev.end_ms
            if end_ms <= start_ms:
                continue
            if end_ms - start_ms < policy.min_duration_ms:
                end_ms = min(clip_dur, next_start, start_ms + policy.min_duration_ms)
            # Small trailing hold (<= 80 ms) into silence prevents jarring abrupt cut-offs
            elif next_start - end_ms > 120:
                end_ms = min(clip_dur, next_start - 40, end_ms + 80)
            if end_ms <= start_ms:
                continue
            spk_events[idx] = replace(
                ev,
                start_ms=start_ms,
                end_ms=end_ms,
                source_start_ms=record.clip_start_ms + start_ms,
                source_end_ms=record.clip_start_ms + end_ms,
            )
            adjusted.append(spk_events[idx])

    adjusted.sort(key=lambda ev: (ev.start_ms, ev.end_ms, ev.id))
    return tuple(adjusted)


# ---------------------------------------------------------------------------
# Speaker management operations
# ---------------------------------------------------------------------------

def ensure_unknown_speaker(state: ManualSubtitleState) -> SpeakerProfile:
    existing = state.speaker(UNKNOWN_SPEAKER_ID)
    if existing is not None:
        return existing
    profile = SpeakerProfile(
        id=UNKNOWN_SPEAKER_ID,
        name=UNKNOWN_SPEAKER_NAME,
        color="#E2E8F0",
        outline_color="#111827",
        glow_color="#00E5FF",
        default_lane="lower_center",
        origin="default",
    )
    state.speakers = (*state.speakers, profile)
    return profile


def create_speaker(
    state: ManualSubtitleState,
    name: str = "",
    *,
    color: str = "",
    default_lane: str = "lower_center",
    origin: str = "manual",
    track_index: int | None = None,
    speaker_id: str | None = None,
) -> SpeakerProfile:
    known_count = sum(1 for s in state.speakers if s.id != UNKNOWN_SPEAKER_ID)
    clean_name = name.strip() or f"Speaker {known_count + 1}"
    chosen_color = normalize_hex_color(color, palette_color_for_index(known_count)) if color else palette_color_for_index(known_count)
    lane = default_lane if default_lane in CAPTION_LANES else "lower_center"
    profile = SpeakerProfile(
        id=speaker_id or f"spk_{uuid4().hex[:12]}",
        name=clean_name,
        color=chosen_color,
        outline_color=chosen_color,
        glow_color=chosen_color,
        default_lane=lane,
        origin=origin,
        track_index=track_index,
        user_overridden=(origin == "manual"),
    )
    state.speakers = (*state.speakers, profile)
    return profile


def rename_speaker(state: ManualSubtitleState, speaker_id: str, new_name: str) -> bool:
    clean = new_name.strip()
    if not clean or speaker_id == UNKNOWN_SPEAKER_ID:
        return False
    updated = []
    found = False
    for spk in state.speakers:
        if spk.id == speaker_id:
            updated.append(replace(spk, name=clean, user_overridden=True))
            found = True
        else:
            updated.append(spk)
    if found:
        state.speakers = tuple(updated)
    return found


def update_speaker_style(
    state: ManualSubtitleState,
    speaker_id: str,
    *,
    color: str | None = None,
    outline_color: str | None = None,
    glow_color: str | None = None,
    text_color: str | None = None,
    default_lane: str | None = None,
) -> bool:
    updated = []
    found = False
    for spk in state.speakers:
        if spk.id == speaker_id:
            new_color = normalize_hex_color(color, spk.color) if color else spk.color
            new_outline = normalize_hex_color(outline_color, new_color) if outline_color else (
                new_color if color and spk.outline_color == spk.color else spk.outline_color
            )
            new_glow = normalize_hex_color(glow_color, new_color) if glow_color else (
                new_color if color and spk.glow_color == spk.color else spk.glow_color
            )
            new_text = normalize_hex_color(text_color, "") if text_color else spk.text_color
            new_lane = default_lane if (default_lane and default_lane in CAPTION_LANES) else spk.default_lane
            updated.append(replace(
                spk,
                color=new_color,
                outline_color=new_outline,
                glow_color=new_glow,
                text_color=new_text,
                default_lane=new_lane,
                user_overridden=True,
            ))
            found = True
        else:
            updated.append(spk)
    if found:
        state.speakers = tuple(updated)
    return found


def reassign_event_speaker(state: ManualSubtitleState, event_id: str, speaker_id: str) -> bool:
    if speaker_id != UNKNOWN_SPEAKER_ID and state.speaker(speaker_id) is None:
        return False
    if speaker_id == UNKNOWN_SPEAKER_ID:
        ensure_unknown_speaker(state)
    found = False
    updated = []
    for ev in state.events:
        if ev.id == event_id:
            updated.append(replace(ev, speaker_id=speaker_id))
            found = True
        else:
            updated.append(ev)
    if found:
        state.events = tuple(updated)
    return found


def merge_speakers(state: ManualSubtitleState, source_speaker_id: str, target_speaker_id: str) -> int:
    """Merge source speaker into target speaker, preserving all subtitle events."""
    if source_speaker_id == target_speaker_id or source_speaker_id == UNKNOWN_SPEAKER_ID:
        return 0
    if state.speaker(source_speaker_id) is None:
        return 0
    if target_speaker_id == UNKNOWN_SPEAKER_ID:
        ensure_unknown_speaker(state)
    elif state.speaker(target_speaker_id) is None:
        return 0

    reassigned = 0
    new_events = []
    for ev in state.events:
        if ev.speaker_id == source_speaker_id:
            new_events.append(replace(ev, speaker_id=target_speaker_id))
            reassigned += 1
        else:
            new_events.append(ev)
    state.events = tuple(new_events)
    state.speakers = tuple(spk for spk in state.speakers if spk.id != source_speaker_id)
    return reassigned


# ---------------------------------------------------------------------------
# Non-destructive subtitle event editing
# ---------------------------------------------------------------------------

def edit_event_text(state: ManualSubtitleState, event_id: str, new_text: str) -> bool:
    """Edit caption text non-destructively.

    Preserves `original_text` for restoration and invalidates word timings if
    the token list changed so stale alignments are never retained silently.
    """
    cleaned = new_text.strip()
    if not cleaned:
        return False
    found = False
    updated = []
    for ev in state.events:
        if ev.id == event_id:
            if ev.text == cleaned:
                updated.append(ev)
                found = True
                continue
            old_tokens = ev.text.split()
            new_tokens = cleaned.split()
            keep_words = (
                ev.has_word_timing
                and len(ev.words) == len(new_tokens)
                and len(old_tokens) == len(new_tokens)
            )
            if keep_words:
                new_words = tuple(replace(w, text=tok) for w, tok in zip(ev.words, new_tokens))
                has_wt = True
            else:
                new_words = ()
                has_wt = False
            # Drop emphasis spans that exceed the new token count
            valid_spans = tuple(
                sp for sp in ev.emphasis if 0 <= sp.start_word < sp.end_word <= len(new_tokens)
            )
            updated.append(
                replace(
                    ev,
                    text=cleaned,
                    original_text=ev.original_text or ev.text,
                    words=new_words,
                    has_word_timing=has_wt,
                    emphasis=valid_spans,
                    edited=True,
                )
            )
            found = True
        else:
            updated.append(ev)
    if found:
        state.events = tuple(updated)
    return found


def restore_event_original_text(state: ManualSubtitleState, event_id: str) -> bool:
    found = False
    updated = []
    for ev in state.events:
        if ev.id == event_id and ev.original_text:
            updated.append(replace(ev, text=ev.original_text, edited=False))
            found = True
        else:
            updated.append(ev)
    if found:
        state.events = tuple(updated)
    return found


def edit_event_timing(
    state: ManualSubtitleState,
    event_id: str,
    start_ms: int,
    end_ms: int,
    *,
    clip_start_ms: int,
    clip_duration_ms: int,
) -> bool:
    s = int(start_ms)
    e = int(end_ms)
    if not (0 <= s < e <= clip_duration_ms):
        return False
    found = False
    updated = []
    for ev in state.events:
        if ev.id == event_id:
            # Clamp word timings to new bounds; invalidate if words fall outside
            new_words: tuple[WordTiming, ...] = ()
            has_wt = False
            if ev.has_word_timing and ev.words:
                clamped = []
                for w in ev.words:
                    ws = max(s, min(e, w.start_ms))
                    we = max(ws, min(e, w.end_ms))
                    if we > ws:
                        clamped.append(replace(w, start_ms=ws, end_ms=we))
                if len(clamped) == len(ev.words):
                    new_words = tuple(clamped)
                    has_wt = True
            updated.append(
                replace(
                    ev,
                    start_ms=s,
                    end_ms=e,
                    source_start_ms=clip_start_ms + s,
                    source_end_ms=clip_start_ms + e,
                    words=new_words,
                    has_word_timing=has_wt,
                    edited=True,
                )
            )
            found = True
        else:
            updated.append(ev)
    if found:
        updated.sort(key=lambda item: (item.clip_id, item.start_ms, item.end_ms, item.id))
        state.events = tuple(updated)
    return found


def add_manual_event(
    state: ManualSubtitleState,
    clip: Any,
    text: str,
    start_ms: int,
    end_ms: int,
    *,
    speaker_id: str = UNKNOWN_SPEAKER_ID,
    animation: str = "",
) -> SubtitleEvent:
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("Caption text cannot be empty.")
    s, e = int(start_ms), int(end_ms)
    if not (0 <= s < e <= clip.duration_ms):
        raise ValueError("Caption timing must stay inside the selected clip.")
    if speaker_id == UNKNOWN_SPEAKER_ID:
        ensure_unknown_speaker(state)
    event = SubtitleEvent(
        id=uuid4().hex,
        clip_id=clip.id,
        speaker_id=speaker_id,
        text=cleaned,
        original_text=cleaned,
        start_ms=s,
        end_ms=e,
        source_start_ms=clip.start_ms + s,
        source_end_ms=clip.start_ms + e,
        words=(),
        has_word_timing=False,
        animation=animation,
        enabled=True,
        edited=True,
    )
    items = [*state.events, event]
    items.sort(key=lambda item: (item.clip_id, item.start_ms, item.end_ms, item.id))
    state.events = tuple(items)
    return event


def remove_event(state: ManualSubtitleState, event_id: str) -> bool:
    before = len(state.events)
    state.events = tuple(ev for ev in state.events if ev.id != event_id)
    return len(state.events) != before


def set_event_enabled(state: ManualSubtitleState, event_id: str, enabled: bool) -> bool:
    found = False
    updated = []
    for ev in state.events:
        if ev.id == event_id:
            updated.append(replace(ev, enabled=bool(enabled)))
            found = True
        else:
            updated.append(ev)
    if found:
        state.events = tuple(updated)
    return found


def split_event(
    state: ManualSubtitleState,
    event_id: str,
    *,
    split_ms: int | None = None,
    split_word_index: int | None = None,
) -> tuple[SubtitleEvent, SubtitleEvent] | None:
    """Split a subtitle event into two valid non-overlapping events."""
    ev = state.event(event_id)
    if ev is None or ev.duration_ms < 100:
        return None
    tokens = ev.text.split()
    if len(tokens) < 2:
        return None
    idx = split_word_index if split_word_index is not None else len(tokens) // 2
    idx = max(1, min(len(tokens) - 1, idx))
    left_text = " ".join(tokens[:idx])
    right_text = " ".join(tokens[idx:])

    if ev.has_word_timing and len(ev.words) == len(tokens):
        left_words = ev.words[:idx]
        right_words = ev.words[idx:]
        mid_ms = split_ms if (split_ms is not None and ev.start_ms < split_ms < ev.end_ms) else right_words[0].start_ms
        if mid_ms <= ev.start_ms or mid_ms >= ev.end_ms:
            mid_ms = (ev.start_ms + ev.end_ms) // 2
        has_wt = True
    else:
        left_words = ()
        right_words = ()
        has_wt = False
        if split_ms is not None and ev.start_ms < split_ms < ev.end_ms:
            mid_ms = int(split_ms)
        else:
            ratio = len(left_text) / max(1, len(left_text) + len(right_text))
            mid_ms = ev.start_ms + max(50, min(ev.duration_ms - 50, round(ev.duration_ms * ratio)))

    clip_origin = ev.source_start_ms - ev.start_ms
    first = replace(
        ev,
        text=left_text,
        original_text=ev.original_text or ev.text,
        end_ms=mid_ms,
        source_end_ms=clip_origin + mid_ms,
        words=left_words,
        has_word_timing=has_wt,
        emphasis=(),
        edited=True,
    )
    second = replace(
        ev,
        id=uuid4().hex,
        text=right_text,
        original_text=right_text,
        start_ms=mid_ms,
        source_start_ms=clip_origin + mid_ms,
        words=right_words,
        has_word_timing=has_wt,
        emphasis=(),
        edited=True,
    )
    updated = []
    for item in state.events:
        if item.id == event_id:
            updated.extend((first, second))
        else:
            updated.append(item)
    state.events = tuple(updated)
    return first, second


def merge_events(
    state: ManualSubtitleState,
    first_id: str,
    second_id: str,
    *,
    allow_different_speakers: bool = False,
) -> SubtitleEvent | None:
    """Merge two compatible events belonging to the same clip."""
    first = state.event(first_id)
    second = state.event(second_id)
    if first is None or second is None or first.id == second.id:
        return None
    if first.clip_id != second.clip_id:
        raise ValueError("Only captions inside the same clip can be merged.")
    if first.speaker_id != second.speaker_id and not allow_different_speakers:
        raise ValueError("Cannot merge captions from different speakers without explicit confirmation.")
    left, right = (first, second) if (first.start_ms, first.end_ms) <= (second.start_ms, second.end_ms) else (second, first)
    merged_text = f"{left.text} {right.text}".strip()
    if left.has_word_timing and right.has_word_timing and left.words and right.words:
        words = (*left.words, *right.words)
        has_wt = all(b.start_ms >= a.start_ms for a, b in zip(words, words[1:]))
        if not has_wt:
            words = ()
    else:
        words = ()
        has_wt = False
    clip_origin = left.source_start_ms - left.start_ms
    merged = replace(
        left,
        text=merged_text,
        original_text=merged_text,
        start_ms=min(left.start_ms, right.start_ms),
        end_ms=max(left.end_ms, right.end_ms),
        source_start_ms=clip_origin + min(left.start_ms, right.start_ms),
        source_end_ms=clip_origin + max(left.end_ms, right.end_ms),
        words=words,
        has_word_timing=has_wt,
        emphasis=(),
        edited=True,
    )
    updated = []
    for item in state.events:
        if item.id == left.id:
            updated.append(merged)
        elif item.id == right.id:
            continue
        else:
            updated.append(item)
    state.events = tuple(updated)
    return merged


def invalidate_clip_subtitles(state: ManualSubtitleState, clip_id: str) -> None:
    """Invalidate raw transcripts and subtitle events for a single changed/removed clip."""
    state.transcripts = tuple(rec for rec in state.transcripts if rec.clip_id != clip_id)
    state.events = tuple(ev for ev in state.events if ev.clip_id != clip_id)


def prune_stale_clip_subtitles(state: ManualSubtitleState, clips: Sequence[Any]) -> int:
    """Remove transcripts/events belonging to deleted clips or clips whose source range changed."""
    clip_map = {clip.id: clip for clip in clips}
    removed = 0
    kept_transcripts = []
    stale_clip_ids: set[str] = set()
    for rec in state.transcripts:
        clip = clip_map.get(rec.clip_id)
        if clip is None or clip.start_ms != rec.clip_start_ms or clip.end_ms != rec.clip_end_ms:
            stale_clip_ids.add(rec.clip_id)
            removed += 1
        else:
            kept_transcripts.append(rec)
    state.transcripts = tuple(kept_transcripts)
    kept_events = []
    for ev in state.events:
        clip = clip_map.get(ev.clip_id)
        if clip is None or ev.clip_id in stale_clip_ids:
            removed += 1
            continue
        # If event still fits inside clip bounds, keep it (preserves manual captions)
        if 0 <= ev.start_ms < ev.end_ms <= clip.duration_ms:
            kept_events.append(ev)
        else:
            removed += 1
    state.events = tuple(kept_events)
    return removed


# ---------------------------------------------------------------------------
# Subtitle validation (Section 39)
# ---------------------------------------------------------------------------

def validate_subtitle_events(project: Any, *, resolved_font_fallback: str = "") -> SubtitleValidationReport:
    """Validate all enabled subtitle events and configuration before export."""
    issues: list[SubtitleValidationIssue] = []
    clips_by_id = {clip.id: clip for clip in project.clips}
    speakers_by_id = {spk.id: spk for spk in project.subtitles.speakers}
    settings = project.editing.subtitles

    if settings.style not in SUBTITLE_PRESETS:
        issues.append(SubtitleValidationIssue("error", "invalid_preset", f"Unsupported subtitle preset: {settings.style}"))
    if settings.animation not in SUBTITLE_ANIMATIONS:
        issues.append(SubtitleValidationIssue("error", "invalid_animation", f"Unsupported subtitle animation: {settings.animation}"))
    for field_name, val in (
        ("text_color", settings.text_color),
        ("outline_color", settings.outline_color),
    ):
        if val and not is_valid_hex_color(val):
            issues.append(SubtitleValidationIssue("error", "invalid_color", f"Invalid {field_name}: {val}"))
    for spk in project.subtitles.speakers:
        if not is_valid_hex_color(spk.color):
            issues.append(SubtitleValidationIssue("error", "invalid_speaker_color", f"Speaker {spk.name} has invalid color {spk.color}"))
        if spk.default_lane not in CAPTION_LANES:
            issues.append(SubtitleValidationIssue("error", "invalid_lane", f"Speaker {spk.name} has invalid lane {spk.default_lane}"))

    if resolved_font_fallback:
        issues.append(SubtitleValidationIssue("warning", "font_fallback", resolved_font_fallback))

    seen_ids: set[str] = set()
    by_clip_speaker: dict[tuple[str, str], list[SubtitleEvent]] = {}
    for ev in project.subtitles.events:
        if not ev.id or ev.id in seen_ids:
            issues.append(SubtitleValidationIssue("error", "duplicate_id", "Subtitle event has missing or duplicate ID.", ev.id, ev.clip_id))
            continue
        seen_ids.add(ev.id)
        if not ev.enabled:
            continue
        clip = clips_by_id.get(ev.clip_id)
        if clip is None:
            issues.append(SubtitleValidationIssue("error", "invalid_clip", "Subtitle event references a missing clip.", ev.id, ev.clip_id))
            continue
        if ev.start_ms < 0:
            issues.append(SubtitleValidationIssue("error", "negative_start", "Subtitle start timestamp cannot be negative.", ev.id, ev.clip_id))
        if ev.end_ms <= ev.start_ms:
            issues.append(SubtitleValidationIssue("error", "invalid_duration", "Subtitle end timestamp must be after start.", ev.id, ev.clip_id))
        if ev.end_ms > clip.duration_ms:
            issues.append(SubtitleValidationIssue("error", "out_of_clip_bounds", "Subtitle extends beyond its clip boundary.", ev.id, ev.clip_id))
        if not ev.text.strip():
            issues.append(SubtitleValidationIssue("warning", "empty_text", "Enabled subtitle event has empty text.", ev.id, ev.clip_id))
        if ev.style_preset and ev.style_preset not in SUBTITLE_PRESETS:
            issues.append(SubtitleValidationIssue("error", "invalid_event_style", f"Unsupported event style: {ev.style_preset}", ev.id, ev.clip_id))
        if ev.animation and ev.animation not in SUBTITLE_ANIMATIONS:
            issues.append(SubtitleValidationIssue("error", "invalid_event_animation", f"Unsupported event animation: {ev.animation}", ev.id, ev.clip_id))
        if ev.position is not None:
            if ev.position.lane and ev.position.lane not in CAPTION_LANES:
                issues.append(SubtitleValidationIssue("error", "invalid_position_lane", f"Unsupported lane: {ev.position.lane}", ev.id, ev.clip_id))
            for coord_name, coord in (("x_norm", ev.position.x_norm), ("y_norm", ev.position.y_norm)):
                if coord is not None and not (0.02 <= coord <= 0.98):
                    issues.append(SubtitleValidationIssue("error", "invalid_position_coord", f"Position {coord_name} must be within [0.02, 0.98].", ev.id, ev.clip_id))
        if ev.speaker_id != UNKNOWN_SPEAKER_ID and ev.speaker_id not in speakers_by_id:
            issues.append(SubtitleValidationIssue("warning", "unresolved_speaker", f"Speaker {ev.speaker_id} not found; will fall back to Unknown Speaker.", ev.id, ev.clip_id))
        elif ev.speaker_id == UNKNOWN_SPEAKER_ID and settings.speaker_colors:
            issues.append(SubtitleValidationIssue("warning", "unknown_speaker", "Caption is assigned to Unknown Speaker while speaker colors are enabled.", ev.id, ev.clip_id))
        if ev.duration_ms < 220:
            issues.append(SubtitleValidationIssue("warning", "short_caption", f"Very short caption duration ({ev.duration_ms} ms).", ev.id, ev.clip_id))
        if ev.duration_ms > 8000:
            issues.append(SubtitleValidationIssue("warning", "long_caption", f"Long caption duration ({ev.duration_ms / 1000:.1f} s).", ev.id, ev.clip_id))
        if len(ev.text) > 90:
            issues.append(SubtitleValidationIssue("warning", "text_overflow", f"Caption has {len(ev.text)} characters and may wrap or overflow.", ev.id, ev.clip_id))
        effective_anim = ev.animation or settings.animation
        if effective_anim in {"Progressive Reveal", "Word Highlight"} and not ev.has_word_timing:
            issues.append(SubtitleValidationIssue(
                "warning", "missing_word_timing",
                f"Animation '{effective_anim}' lacks word timestamps; will fall back cleanly to phrase animation.",
                ev.id, ev.clip_id,
            ))
        by_clip_speaker.setdefault((ev.clip_id, ev.speaker_id), []).append(ev)

    # Check same-speaker overlaps (different-speaker overlaps are intentionally valid!)
    for (clip_id, speaker_id), items in by_clip_speaker.items():
        items.sort(key=lambda item: (item.start_ms, item.end_ms))
        for prev, curr in zip(items, items[1:]):
            if curr.start_ms < prev.end_ms:
                issues.append(SubtitleValidationIssue(
                    "warning", "same_speaker_overlap",
                    f"Overlapping captions for the same speaker ({speaker_id}) at {curr.start_ms} ms.",
                    curr.id, clip_id,
                ))

    return SubtitleValidationReport(tuple(issues))


# ---------------------------------------------------------------------------
# SRT Export & Import (Section 38)
# ---------------------------------------------------------------------------

def _srt_timestamp(ms: int) -> str:
    ms = max(0, int(ms))
    seconds, millis = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def format_srt_entries(entries: Sequence[tuple[int, int, str]]) -> str:
    lines: list[str] = []
    index = 1
    for start_ms, end_ms, text in entries:
        cleaned = text.strip()
        if not cleaned or end_ms <= start_ms:
            continue
        lines.append(f"{index}\n{_srt_timestamp(start_ms)} --> {_srt_timestamp(end_ms)}\n{cleaned}\n")
        index += 1
    return "\n".join(lines)


def write_clip_srt(events: Sequence[SubtitleEvent], output: Path) -> int:
    """Write clip-local SRT file for an individual clip export."""
    entries = [
        (ev.start_ms, ev.end_ms, ev.text)
        for ev in sorted(events, key=lambda item: (item.start_ms, item.end_ms, item.id))
        if ev.enabled and ev.text.strip() and ev.end_ms > ev.start_ms
    ]
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(format_srt_entries(entries), encoding="utf-8")
    return len(entries)


def write_composed_srt(project: Any, output: Path) -> int:
    """Write composition-timed SRT file for a combined export."""
    composed = map_events_to_composition(project, enabled_only=True)
    entries = [(item.composed_start_ms, item.composed_end_ms, item.event.text) for item in composed]
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(format_srt_entries(entries), encoding="utf-8")
    return len(entries)


def import_srt_to_manual(
    path: Path,
    project: Any,
    *,
    time_domain: str,
    clip_id: str | None = None,
    speaker_id: str = UNKNOWN_SPEAKER_ID,
) -> tuple[SubtitleEvent, ...]:
    """Import an external .srt file into ManualProject without modifying the source file.

    `time_domain` must be explicitly `"source"` or `"clip_local"` so timing is never guessed.
    """
    if time_domain not in {"source", "clip_local"}:
        raise ValueError("Specify an explicit SRT time domain: 'source' or 'clip_local'.")
    if not project.clips:
        raise ValueError("Select at least one clip before importing subtitles.")
    parsed = parse_srt_file(path)
    if speaker_id == UNKNOWN_SPEAKER_ID:
        ensure_unknown_speaker(project.subtitles)

    imported: list[SubtitleEvent] = []
    if time_domain == "clip_local":
        target_clip = next((c for c in project.clips if c.id == clip_id), None)
        if target_clip is None:
            raise ValueError("Choose a target clip when importing clip-local SRT subtitles.")
        for seg in parsed.transcript.segments:
            s = max(0, round(seg.start * 1000))
            e = min(target_clip.duration_ms, round(seg.end * 1000))
            if e <= s or not seg.text.strip():
                continue
            imported.append(
                SubtitleEvent(
                    id=uuid4().hex,
                    clip_id=target_clip.id,
                    speaker_id=speaker_id,
                    text=seg.text.strip(),
                    original_text=seg.text.strip(),
                    start_ms=s,
                    end_ms=e,
                    source_start_ms=target_clip.start_ms + s,
                    source_end_ms=target_clip.start_ms + e,
                    words=(),
                    has_word_timing=False,
                    enabled=True,
                    edited=True,
                )
            )
    else:
        for clip in project.clips:
            raw = [{"start": seg.start, "end": seg.end, "text": seg.text} for seg in parsed.transcript.segments]
            segs, _ = clip_raw_segments_to_range(
                raw, extract_origin_ms=0, clip_start_ms=clip.start_ms, clip_end_ms=clip.end_ms,
            )
            for seg in segs:
                imported.append(
                    SubtitleEvent(
                        id=uuid4().hex,
                        clip_id=clip.id,
                        speaker_id=speaker_id,
                        text=seg.text,
                        original_text=seg.text,
                        start_ms=seg.clip_start_ms,
                        end_ms=seg.clip_end_ms,
                        source_start_ms=seg.source_start_ms,
                        source_end_ms=seg.source_end_ms,
                        words=(),
                        has_word_timing=False,
                        enabled=True,
                        edited=True,
                    )
                )

    if not imported:
        raise SrtValidationError("No cues in the SRT file fell inside the selected clip range(s).")
    merged = [*project.subtitles.events, *imported]
    merged.sort(key=lambda ev: (ev.clip_id, ev.start_ms, ev.end_ms, ev.id))
    project.subtitles.events = tuple(merged)
    return tuple(imported)
