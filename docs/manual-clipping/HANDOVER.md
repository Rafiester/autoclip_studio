# Handover

Read `STATUS.md`, `PHASE_3.md`, `EFFECT_ENGINE.md`, `TRANSITION_ENGINE.md`, `EDITING_PLAN_SCHEMA.md`, `ASSET_LIBRARY.md`, `AUDIO_EFFECT_ENGINE.md`, `RENDER_PIPELINE.md`, `CAPABILITY_CATALOG.md`, `CONTRACTS.md`, `TEST_RESULTS.md`, and `PERFORMANCE.md`, inspect Git state and actual source, and continue from the verified Phase 3 checkpoint. Preserve Phase 0–3 behavior. Phase 4 (AI Comedy Director) requires separate authorization.

## Implementation map (Phase 0–3)

- `autoclip_studio/manual_project.py`: Millisecond selection, extended `AudioTrack` metadata, Phase 2 `SubtitleSettings`, Phase 3 `ManualEditingPlan` attachment, expanded `EDITING_PRESETS` (`Original / Clean Cut`, `Gaming Comedy`, `Gaming Minimal`, `Dramatic Montage`, `Custom`), and transition-aware `estimated_combined_ms()`.
- `autoclip_studio/manual_editing_plan.py`: Authoritative Phase 3 structured editing plan (`ManualEditingPlan`, `TransitionEvent`, `VisualEffectEvent`, `OverlayEvent`, `AudioEffectEvent`), `TRANSITION_REGISTRY` (7 transitions), `EFFECT_REGISTRY` (11 effects), `EDITING_PRESET_CATALOG` (5 presets), `INTENSITY_PRESETS`, `EFFECT_BUDGET`, `EditingPlanHistory` (100-step undo/redo), `build_composition_timeline()` (with Phase 2 subtitle overlap remapping), central `validate_editing_plan()`, `prune_stale_plan_events()`, serialization (`plan_to_dict` / `plan_from_dict`), and single-source-of-truth `export_capability_catalog()`.
- `autoclip_studio/manual_assets.py` & `autoclip_studio/assets/manual_library/`: `AssetLibrary` managing 13 bundled original CC0-1.0 assets (7 transparent RGBA PNG graphics + 6 stereo 48 kHz WAV SFX, `manifest.json`) and safe reference-based user local imports (`DATA_ROOT/manual_assets/user_manifest.json`), OpenCV/FFprobe media verification, script/archive/traversal rejection, relinking, non-destructive removal, and bounded thumbnail cache (`CACHE_DIR/manual-asset-thumbs`).
- `autoclip_studio/manual_ffmpeg_compiler.py`: `discover_ffmpeg_capabilities()` (cached per binary), deterministic 6-layer `compile_clip_filter_graph()` (with `include_video=False` for audio-only lossless video copy and final `setsar=1` for mixed-effect stream-copy concat), `compile_combined_transitions()` (`xfade` + `acrossfade` + post-transition remapped subtitles + composition overlays/SFX), and bounded short preview engine (`render_clip_event_preview`, `render_transition_preview`, `CACHE_DIR/manual-effect-previews`).
- `autoclip_studio/manual_files.py`: `SCHEMA_VERSION = 3` (`SUPPORTED_SCHEMA_VERSIONS = (1, 2, 3)`), seamless Phase 1 v1 and Phase 2 v2 loading with empty default `ManualEditingPlan`.
- `autoclip_studio/manual_export.py`, `storage.py`, `worker.py`, `gui.py`: Smart 4-case export preserving Phase 1 lossless stream copy and supporting audio-only SFX lossless video copy, post-transition remapped subtitles & sidecars, `manual-effect-previews` and `manual-asset-thumbs` cache registration in `StorageService`, and Queue/Generated Clips integration.
- `autoclip_studio/ui/manual_clipping/editing.py`, `editing_review.py`, `subtitle_review.py`, `workspace.py`: Connected Editing Setup transitions/effects card + internal 4th stacked `EditingReviewWorkspace` (`CompositionOverviewWidget`, short rendered FFmpeg preview player, per-boundary transition editor, filterable event table, schema-driven inspector, undo/redo, `AssetLibraryDialog`). Project strictly retains two tabs (`AI Auto Clipping`, `Manual Clipping`) and zero global typography mutation.
- `autoclip_studio/manual_subtitles.py`, `manual_transcription.py`, `manual_speakers.py`, `manual_subtitle_renderer.py`: Phase 2 subtitle, selected-range Whisper, speaker, and expressive ASS rendering modules (reused directly without redesign).
- `docs/manual-clipping/capability_catalog.json`: Machine-readable Phase 4 capability catalog generated directly from `export_capability_catalog()`.

## Verification commands

```powershell
.\.venv\Scripts\python.exe -m pytest -v tests/test_manual_editing_plan.py
.\.venv\Scripts\python.exe -m pytest -v -s tests/test_manual_effects_real_media.py
.\.venv\Scripts\python.exe -m tests.manual_clipping_phase3_ui_smoke
.\.venv\Scripts\python.exe -m pytest -q tests/test_manual_subtitles.py tests/test_manual_clipping.py tests/test_manual_media_export.py tests/test_storage.py tests/test_dependencies.py tests/test_captions.py
.\.venv\Scripts\python.exe -m tests.manual_clipping_native_smoke
.\.venv\Scripts\python.exe -m tests.integration_smoke
```

## Known limitations & platform gaps

- **Cross-platform gap**: Verified on Windows only (Python 3.12.16, PySide6 6.8.3, FFmpeg 9.1, RTX 3050 6GB NVENC + CPU). Apple Silicon VideoToolbox, AVFoundation playback, MLX Whisper, and macOS UI layout require verification on macOS hardware.
- **Large physical file benchmark**: A 1.8 GB / 18-minute 1080p60 physical gameplay file was unavailable in the repository; Phase 3 renders only selected clip ranges and bounded `<= 8 s` previews.
- **Optional Phase 2 diarization**: No ONNX speaker-embedding model is pre-installed on this Windows host; manual and multi-track speaker identification remain fully verified.

## Instructions for next model (Phase 4 — AI Comedy Director)

Do not redesign Phase 0–3 engines or replace the structured `ManualEditingPlan` schema. Start Phase 4 (when separately authorized) by reading `CAPABILITY_CATALOG.md`, `EDITING_PLAN_SCHEMA.md`, and `capability_catalog.json`:
1. Consume Phase 2 transcripts/words/speakers/intensity and Phase 3's `export_capability_catalog()` dynamically.
2. Emit structured `TransitionEvent`, `VisualEffectEvent`, `OverlayEvent`, and `AudioEffectEvent` entries tagged `origin="ai"`, `locked=False`, linking relevant captions via `subtitle_event_id`.
3. Never overwrite or delete user-locked (`locked=True`) events, and validate every AI plan through `validate_editing_plan()` before previewing or exporting.
4. Keep `editing.director.enabled` gated behind explicit user opt-in and preserve Clean Cut / manual-only workflows.
