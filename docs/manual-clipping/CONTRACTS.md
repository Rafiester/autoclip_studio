# Contracts

## Source and range clocks

MediaSource describes one local Path, duration_ms, width and height in pixels, nominal_fps and size_bytes. Zero means unknown for optional metadata. Qt positions use integer milliseconds. ClipRange is immutable, has a stable UUID string and a user-visible name, and represents [start_ms, end_ms) in original source time. Valid marks satisfy 0 <= start_ms < end_ms <= duration_ms.

ManualProject.clips is a tuple in explicit output order. Overlap between independent source ranges is allowed. Renaming, editing boundaries and moving preserve the clip ID. Replacing the source clears ranges and their history after the new source is accepted. A failed replacement attempts to reopen the previous local source and restore its playback position. Editing settings are session preferences retained within the current workspace.

SelectionState owns temporary marks, the active and edited IDs, and at most 100 snapshots of committed range tuples. Undo and redo apply to committed add, remove, rename, reorder, range updates and clear-all. Marking and viewport changes are transient. Moving a temporary handle updates marks; Update Range retains the existing ID. Clear Selection only clears temporary marks.

Clip-local time begins at zero and maps to source time by adding start_ms. The composed clock begins at zero and follows tuple order. Output timestamps and subtitle offsets must derive from the eventual applied composition. For hard cuts a clip starts at the sum of prior clip durations, and its subtitle cues need trimming to its selected source interval before mapping to clip-local and composed clocks.

## Settings and estimates

EditingSettings aggregates SubtitleSettings, TransitionSettings, EffectSettings, AudioSettings, DirectorSettings and ExportSettings. EDITING_PRESETS provides reusable Clean Cut, Gaming Comedy and Custom defaults. Selecting a named preset sets subtitle enablement and style. Custom retains current settings. Default output combines the ranges using Hard Cut, original audio, source aspect, resolution and frame rate, and H.264.

For a uniform Crossfade estimate each adjacent pair overlaps by min(requested duration, half of the left range, half of the right range). Total overlap is subtracted once per boundary. This cap keeps an interior clip's overlap within its own duration. Fade Through Black timing and per-boundary timing are unspecified, so estimates are unavailable in those configurations. Individual exports use their own range duration and ignore transitions.

## Future boundaries

Phase 1 should add a source timing and frame-index contract behind the adapter using actual presentation timestamps. Nominal FPS is metadata and cannot identify an exact frame for variable-frame-rate media. Phase 0 displays elapsed milliseconds, and exact HH:MM:SS:FF and frame stepping are deferred. Qt seek and range playback are approximate.

Later, define an EditingPlan when it has a consuming engine. It should reference stable clip IDs and carry local-time instructions for subtitles, effects and audio, with explicit mappings for final composition offsets. Crossfades can make two clips contribute at one composed time. Subtitle mapping will need the actual applied overlaps and a policy for concurrent cues. Keep JSON serialization and migration versioning at the future Manual project-file boundary.
