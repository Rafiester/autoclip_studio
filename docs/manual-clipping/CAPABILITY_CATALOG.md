# Phase 4 Machine-Readable Capability Catalog (`capability_catalog.json`)

To prepare cleanly for Phase 4 (AI Comedy Director) without implementing any Phase 4 AI logic in Phase 3, `export_capability_catalog()` in `autoclip_studio/manual_editing_plan.py` generates a single-source-of-truth machine-readable catalog directly from the exact registries enforced by `validate_editing_plan()` and `manual_ffmpeg_compiler.py`.

## Artifact Location

- [capability_catalog.json](file:///c:/Users/Suzurui/Documents/Antigravity/OShorts/docs/manual-clipping/capability_catalog.json) — generated on this Windows host with bundled FFmpeg 9.1 and the 13 bundled CC0-1.0 assets.

## Catalog Contents (`catalog_version: 1`)

- **`editing_plan_schema_version`**: `1`, **`time_unit`**: `"ms"`.
- **`budget`**: Hard numeric limits (`max_concurrent_visual_effects=4`, `max_concurrent_overlays=3`, `max_concurrent_audio_events=4`, `max_events_per_project=200`, `min_flash_spacing_ms=600`, `reduced_flash_max_opacity=0.30`, etc.).
- **`intensity_levels`**: `subtle`, `balanced`, `energetic` numeric presets.
- **`presets`**: `Original / Clean Cut`, `Gaming Comedy`, `Gaming Minimal`, `Dramatic Montage`, `Custom`.
- **`transitions`** (7 entries): Each includes `id`, `name`, `overlaps`, `default/min/max_duration_ms`, `audio_behavior`, `lossless_compatible`, `flash_sensitive`, `required_filters`, and `runtime_available` (probed against FFmpeg).
- **`effects`** (11 entries): Each includes `id`, `name`, `category`, `use_cases`, `default/min/max_duration_ms`, `supported_layers`, `conflict_group`, `relative_cost`, `required_filters`, `runtime_available`, and full typed `parameters` schema (`name`, `type`, `default`, `min`, `max`, `choices`).
- **`overlay_modes`** & **`overlay_layers`**: Allowed presentation modes and compositing layers.
- **`assets`** (13 bundled + any available user-imported assets): `id`, `type`, `name`, `category`, `tags`, `duration_ms`, `width`, `height`, `origin`, `license`, `available`.

## Phase 4 Integration Contract

When Phase 4 is authorized, the AI Comedy Director must:
1. Read `export_capability_catalog(asset_library=..., capabilities=...)` rather than hardcoding effect/asset IDs or parameter ranges.
2. Emit structured `ManualEditingPlan` events tagged with `origin="ai"` and `locked=False`.
3. Never overwrite or delete user events with `locked=True`.
4. Pass every AI-generated plan through `validate_editing_plan()` before previewing or exporting.
5. Never emit raw FFmpeg expressions, shell commands, or filesystem paths outside registered `asset_id`s.
