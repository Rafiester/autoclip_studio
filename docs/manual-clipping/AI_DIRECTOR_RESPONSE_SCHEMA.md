# AI Comedy Director Response Schema (`ai_director_response_schema.json`)

The authoritative JSON Schema for AI Comedy Director responses is generated directly from the live Phase 2 & Phase 3 registries via `export_ai_response_schema()` in [policies.py](file:///c:/Users/Suzurui/Documents/Antigravity/OShorts/autoclip_studio/manual_ai_director/policies.py):

- Machine-readable JSON Schema: [ai_director_response_schema.json](file:///c:/Users/Suzurui/Documents/Antigravity/OShorts/docs/manual-clipping/ai_director_response_schema.json)
- Valid, no-edit, and rejected invalid examples: [ai_director_examples.json](file:///c:/Users/Suzurui/Documents/Antigravity/OShorts/docs/manual-clipping/ai_director_examples.json)

## Contract Summary (`schema_version: 1`)

- **Top-level fields** (`additionalProperties: false`): `schema_version` (`1`), `composition_revision`, `analysis_status` (`complete` | `no_edits` | `partial`), `moments` (max 80), `transitions` (max 40), `warnings`.
- **Moment object**: `id`, `clip_id`, `category` (`setup`, `build_up`, `punchline`, `reaction`, `unexpected_reaction`, `awkward_silence`, `callback`, `gameplay_failure`, `celebration`, `neutral`), `quality_label` (`strong_match`, `moderate_match`, `uncertain`, `review_recommended`), `uncertain`, `evidence_segment_ids`, `evidence_frame_ids`, `reason` (max 300 chars), `editing_decisions` (max 12).
- **Decision types**:
  1. `visual_effect`: `effect_id` (derived from `EFFECT_REGISTRY`), `start_ms` or `anchor_segment_id` + `offset_ms`, `duration_ms`, validated `params`.
  2. `overlay`: registered `asset_id` (`graphic|image|video`), `start_ms`, `duration_ms`, `mode`, `x_norm`, `y_norm`, `scale`, `opacity`.
  3. `audio_effect`: registered `asset_id` (`audio`), `start_ms`, `gain_db` (`[-40, +12]`), `ducking_enabled`.
  4. `caption_override`: existing `caption_id`, `animation` (from `SUBTITLE_ANIMATIONS`), `emphasis_words`, `uppercase`, `scale_override` (`[0.85, 1.45]`), `glow_override` (`[0, 1]`). Spoken dialogue text is immutable.
- **Transitions**: adjacent `(from_clip_id, to_clip_id)`, `transition_type` (from `TRANSITION_REGISTRY`), `duration_ms`, `reason`.

## Two-Stage Enforcement

- **Stage A (`parser_validator.py`)**: Strict JSON parsing (`<= 256 KiB`, depth `<= 12`, rejects NaN/Inf), rejects unknown fields, external URLs, local paths, shell/FFmpeg commands, fake clip/segment/frame IDs, unregistered assets, disallowed permissions, and unapproved off-center focal anchors.
- **Stage B (`compiler.py` → `validate_editing_plan`)**: Compiles into `ManualEditingPlan` and runs the authoritative Phase 3 validator; any AI event violating renderer bounds, conflict groups, flash safety, or 3-way transition overlap is dropped cleanly and logged in `skipped_decisions`.
