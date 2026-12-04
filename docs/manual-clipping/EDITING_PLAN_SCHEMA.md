# Editing Plan Schema & Validation (`manual_editing_plan.py`)

Phase 3 introduces a structured, versioned, non-destructive editing plan (`ManualEditingPlan`) persisted inside Manual Clipping project schema v3 (`manual_files.py`) and consumed identically by the validator, FFmpeg compiler, Editing Review UI, and future Phase 4 AI Comedy Director.

## Top-Level `ManualEditingPlan` Record

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema_version` | `int` | `1` | Authoritative editing plan schema version (`EDITING_PLAN_SCHEMA_VERSION = 1`). |
| `time_unit` | `str` | `"ms"` | Integer milliseconds everywhere (matches Phase 1 & Phase 2). |
| `composition_revision` | `int` | `1` | Incremented on every plan mutation; invalidates stale preview/composition assumptions. |
| `intensity` | `str` | `"balanced"` | One of `subtle`, `balanced`, `energetic`, `custom`. |
| `default_transition` | `str` | `"hard_cut"` | Key in `TRANSITION_REGISTRY`. |
| `default_transition_ms` | `int` | `300` | Default overlap duration when `default_transition` overlaps. |
| `apply_transition_to_all` | `bool` | `True` | When `False`, per-boundary `TransitionEvent` overrides take precedence. |
| `reduced_flash` | `bool` | `False` | Safety cap limiting flash effect opacity to `<= 0.30`. |
| `seed` | `int` | `42` | Deterministic seed for reproducible camera/shake patterns. |
| `transitions` | `list[TransitionEvent]` | `[]` | Per-boundary transitions keyed by `(from_clip_id, to_clip_id)`. |
| `effects` | `list[VisualEffectEvent]` | `[]` | Timed visual effect events (`scope`: `"clip"` \| `"composition"`). |
| `overlays` | `list[OverlayEvent]` | `[]` | Image, graphic, video, PiP, and full-frame overlay events. |
| `audio_events` | `list[AudioEffectEvent]` | `[]` | Sound effect playback and optional ducking events. |

## Event Types

- **`TransitionEvent`**: `id`, `from_clip_id`, `to_clip_id`, `transition_type`, `duration_ms`, `audio_crossfade`, `enabled`, `origin` (`manual|preset|rule|ai`), `locked`, `params`.
- **`VisualEffectEvent`**: `id`, `effect_type`, `clip_id`, `start_ms`, `duration_ms`, `scope`, `target_layer`, `intensity`, `params`, `enabled`, `origin`, `priority`, `seed`, `subtitle_event_id`, `locked`.
- **`OverlayEvent`**: `id`, `asset_id`, `clip_id`, `start_ms`, `duration_ms`, `mode` (`reaction|corner|center|pip|full_frame|annotation`), `scope`, `asset_offset_ms`, `x_norm`, `y_norm`, `scale`, `opacity`, `rotation_deg`, `preserve_aspect`, `border_px`, `border_color`, `include_audio`, `audio_gain_db`, `entry_fade_ms`, `exit_fade_ms`, `target_layer`, `enabled`, `origin`, `locked`, `subtitle_event_id`.
- **`AudioEffectEvent`**: `id`, `asset_id`, `clip_id`, `start_ms`, `duration_ms`, `scope`, `asset_offset_ms`, `gain_db`, `fade_in_ms`, `fade_out_ms`, `ducking_enabled`, `ducking_db`, `duck_attack_ms`, `duck_release_ms`, `target_track_index`, `enabled`, `origin`, `locked`, `subtitle_event_id`.

## Central Validation (`validate_editing_plan`)

Enforces all safety, schema, timing, conflict, asset, and runtime filter rules before rendering or previewing:

1. Schema version, intensity level, default transition, and project event budget (`<= 200`).
2. Unique non-empty event IDs across all event lists.
3. Finite numeric values (rejects `NaN`, `±Inf`, booleans masquerading as numbers).
4. Rejects unsafe strings (`$(`, backticks, `&&`, `||`, `;rm `, `system(`, `__import__`).
5. Transition bounds, short-clip rejection (`transition_exceeds_clip`), 3-way middle-clip overlap rejection (`three_way_transition_overlap`), and stale boundary warnings (`stale_transition_boundary`).
6. Effect/overlay/audio bounds against clip or composition duration, declared parameter ranges/enums/hex colors, exclusive conflict groups, flash safety spacing (`>= 600 ms`), and concurrent budgets (4 FX, 3 overlays, 4 SFX warning).
7. Asset registration, type matching (`graphic|image|video` vs `audio`), and file availability on disk.
8. FFmpeg filter availability against `discover_ffmpeg_capabilities()`.

## Persistence & Backward Compatibility (`manual_files.py`)

- Project schema bumped to `SCHEMA_VERSION = 3` (`SUPPORTED_SCHEMA_VERSIONS = (1, 2, 3)`).
- Phase 1 (`version: 1`) and Phase 2 (`version: 2`) project files load cleanly with an empty default `ManualEditingPlan`.
- Editing Review maintains a 100-step non-destructive undo/redo stack (`EditingPlanHistory`).
- `locked=True` and `origin` (`manual|preset|rule|ai`) are persisted so Phase 4 AI Director will never overwrite user-locked events.
