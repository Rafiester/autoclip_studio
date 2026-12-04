# Contracts

## Time and selection

The authoritative editable, persisted, and export time unit continues to be integer milliseconds from the FFprobe container start. Clip ranges are half-open and valid when their start is nonnegative, end exceeds start, and end is within the source duration. Each UUID survives range changes, moving and serialization. The enclosing project identifies the single source. Its ordered tuple gives output order, independent of source time. Overlap is allowed and visibly warns about repeated footage. Undo stores at most 100 committed range snapshots.

FFprobe stores the signed origin and video start in integer microseconds and preserves rational nominal and average rates and stream time base. PyAV inspection uses actual decoded PTS relative to that origin. Frame inspection displays the decoded image and elapsed microseconds, and shows original PTS and time base in the clock tooltip. Stepping from an inspected frame uses its actual PTS. Qt continuous playback and first-step anchor use its millisecond playback clock. Marking or snapping an inspected frame floors its relative PTS into the project clock so a precise cut can include that frame at the start or exclude it at the end. This millisecond compatibility contract cannot distinguish frames less than one millisecond apart. A global CFR/VFR classification is undetermined without a broader timing analysis.

A clip-local time is the source time minus the clip start. ManualProject.composition returns each range with cumulative half-open composed start and end in explicit tuple order. The Phase 1 composition is a hard-cut plan. Phase 2 can attach source-timed cues by intersecting the range then applying the clip-local and composed offsets. A later transition engine needs actual overlap offsets and concurrent-cue policy.

## Project document and job snapshot

Version 1 JSON carries a project UUID and creation time, source path and metadata (including size and modification time), ordered ranges, and editing and export settings. Timestamp fields are explicitly tagged with time_unit "ms". Source content and service credentials stay outside the project file. Relative paths resolve beside the project, while a missing source prompts for a local relink. Source signature compares size, modification time, video and audio metadata. A changed signature asks the user to confirm the relink and all ranges must still fit. This metadata fingerprint is lightweight and cannot establish byte-for-byte identity. A project written to a sibling temporary file replaces its destination atomically.

ProjectOptions.manual_export stores an independent serialized project record in the existing Queue. Workers recheck the source and validate settings at start. Retries use that saved snapshot. Output rows retain the existing SQLite shape, store detection_mode "manual" and use -1 as the unscored sentinel for the legacy required score field. The library excludes that sentinel from score averages and displays Manual on cards. The row also carries file path, duration, method, output type and byte size. Future processing phases should consume the immutable snapshot and add explicit timeline transforms.


## Phase 2 subtitle, transcript, speaker, and future Phase 3/4 contracts

- **Three time domains (integer ms, half-open `[start_ms, end_ms)`)**:
  1. Source timeline: `[source_start_ms, source_end_ms)` relative to FFprobe origin.
  2. Clip-local timeline: `start_ms = source_ms - clip.start_ms` inside `[0, clip.duration_ms)`.
  3. Composition timeline: `map_events_to_composition(project, events, transition_overlaps_ms=...)` computes `[composed_start_ms, composed_end_ms)` in explicit clip tuple order without re-transcribing on reorder or future transition overlap.
- **Raw transcript vs styled event separation**:
  - `ClipTranscriptRecord` stores `(clip_id, clip_start_ms, clip_end_ms, audio_track_index, language, backend, model, context_padding_ms, has_word_timestamps, segments, cache_key)`. `TranscriptSegment` preserves both source and clip-local timing plus optional `WordTiming(start_ms, end_ms, text, estimated, confidence)` and `confidence: float | None` (never fabricated).
  - `SubtitleEvent` stores non-destructive editable captions (`id, clip_id, speaker_id, text, original_text, start_ms, end_ms, source_start_ms, source_end_ms, words, has_word_timing, style_preset, position, animation, emphasis, local_overrides, enabled, edited, track_index, confidence, speaker_confidence, audio_intensity, annotations`).
- **Speaker contract**: `SpeakerProfile(id, name, color, outline_color, glow_color, text_color, default_lane, origin, track_index, user_overridden)` with stable `id` decoupled from `name`, built-in `UNKNOWN_SPEAKER_ID = "unknown"`, and deterministic 7-color palette.
- **Style, layout, and animation contracts**: `SubtitlePresetSpec`, `ResolvedFont`, `ResolvedSubtitleStyle`, `PlacedCaption`, `EmphasisSpan`, and `SubtitlePositionOverride(lane, x_norm, y_norm)`. Rendering adapters (`write_manual_ass`, `write_composed_ass`, `render_accurate_subtitle_frame`) consume structured events cleanly without leaking ASS syntax into UI classes.
- **Cache invalidation rules**: Style, font, color, glow, shadow, animation, speaker color, clip output order, and output destination changes NEVER invalidate `ClipTranscriptRecord` or `ManualTranscriptCache`. Editing a clip's source range or removing a clip invalidates only that `clip_id` via `prune_stale_clip_subtitles()`. Corrupt/missing cache files never discard manually edited `SubtitleEvent`s.
- **Project schema v2 compatibility**: `manual_files.py` writes `version: 2` (`time_unit: "ms"`) and reads `version in (1, 2)`. Phase 1 `version: 1` files initialize empty `ManualSubtitleState` with `subtitles.enabled = False`.
- **Phase 3 & Phase 4 extension points**:
  - Phase 3 (Effects & Transitions): pass transition overlap durations into `map_events_to_composition(..., transition_overlaps_ms=...)` so captions shift cleanly across transitions without re-transcribing; consume `SubtitleEvent.id`, `clip_id`, `words`, `emphasis`, `audio_intensity`, and `annotations`.
  - Phase 4 (AI Comedy Director): attach validated style/emphasis/lane/animation overrides via `EmphasisSpan`, `SubtitlePositionOverride`, `local_overrides`, and `annotations` without mutating raw `ClipTranscriptRecord` or `original_text`.
