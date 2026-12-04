# Architecture

Project keeps the native AI Auto Clipping and Manual Clipping tabs. The Manual workspace is created on first use. It owns one project, the Qt playback adapter, a timeline canvas, and separate single-flight tasks for metadata, frame inspection, thumbnails and waveform. Closing MainWindow cancels those tasks and waits for them through the existing background-job shutdown gate.

| Module | Responsibility |
| --- | --- |
| manual_project.py | Source and audio metadata, immutable ranges, selection history, settings and hard-cut composition mapping. |
| manual_media.py | Managed FFprobe metadata and bounded PyAV frame decoding. Streams optional audio analysis into a fixed-size envelope. |
| manual_files.py | Versioned JSON, validation and atomic file replacement. |
| manual_export.py | Source identity check, output validation, range extraction, FFmpeg concat and publication of verified files. |
| ui/manual_clipping | Existing workspace and Qt backend with frame inspection, timeline media cache, local project controls and Clean Cut settings. |
| gui.py, worker.py and database.py | Saved manual options pass through the existing dispatcher and PipelineWorker. Verified video paths and job completion are published in the existing database transaction. |
| ui/queue_workspace.py and ui/clips_workspace.py | Manual export stages and unscored media use the existing Queue and Clips actions. |
| manual_subtitles.py | Phase 2 transcript/event/speaker data contracts, 3-domain integer-ms mapping, segmentation, validation, undo/redo, and SRT import/export. |
| manual_transcription.py | Selected-range FFmpeg audio extraction, context padding, reuse of existing Whisper adapters (`transcription.py` / `speech_engine.py`), and bounded LRU cache (`manual-transcripts`). |
| manual_speakers.py | Modular speaker identification (manual, multi-track isolated voices, optional ONNX/sherpa/pyannote probe integrated with `dependencies.py`). |
| manual_subtitle_renderer.py | Manual-only gaming presets (`Clean`, `Gaming Comedy`, `Gaming Minimal`, `Custom`), font resolution, 8-lane multi-speaker layout, 8 libass animations, ASS compiler, and accurate single-frame preview. |
| ui/manual_clipping/subtitle_review.py | Internal stacked Subtitle Review step inside `ManualClippingWorkspace` (no third Project tab): interactive + exact FFmpeg/libass preview, caption event table/inspector, and speaker management. |
| manual_editing_plan.py | Phase 3 structured `ManualEditingPlan`, `TRANSITION_REGISTRY` (7 transitions), `EFFECT_REGISTRY` (11 effects), `EDITING_PRESET_CATALOG` (5 presets), `INTENSITY_PRESETS`, `EFFECT_BUDGET`, `EditingPlanHistory`, `build_composition_timeline()`, `validate_editing_plan()`, and `export_capability_catalog()`. |
| manual_assets.py | Phase 3 `AssetLibrary` managing 13 bundled CC0-1.0 original procedural graphics/SFX (`autoclip_studio/assets/manual_library/`) + validated user local imports, relinking, safe non-destructive removal, and bounded thumbnail cache (`manual-asset-thumbs`). |
| manual_ffmpeg_compiler.py | Phase 3 FFmpeg capability discovery (`discover_ffmpeg_capabilities`), deterministic 6-layer single-clip filter-graph compiler (`compile_clip_filter_graph`), overlapping multi-clip transition composer (`compile_combined_transitions`), and bounded short preview engine (`render_clip_event_preview`, `render_transition_preview`, `manual-effect-previews`). |
| ui/manual_clipping/editing_review.py | Internal 4th stacked step (`EditingReviewWorkspace`) inside `ManualClippingWorkspace` (still 2 Project tabs): `CompositionOverviewWidget`, AI Comedy Director review banner (Approve/Reject/Generate/Regenerate/Cancel), short rendered FFmpeg preview player, per-boundary transition editor, event table/filters with `[AI]` badges, schema-driven inspector with AI rationale & evidence quotes, undo/redo, and `AssetLibraryDialog`. |
| manual_ai_director/ | Phase 4 modular AI Comedy Director (`policies.py`, `prompts.py`, `context_builder.py`, `provider_adapter.py`, `parser_validator.py`, `compiler.py`, `cache.py`, `service.py`). Reuses `SettingsStore` + `AIProvider.complete_with_meta()` (no duplicate provider/credential manager, no AI-specific renderer), compiles strictly into Phase 3 `ManualEditingPlan` events + non-destructive Phase 2 subtitle overrides, and caches validated responses in `CACHE_DIR/manual-director`. |

The existing ProcessManager continues owning subprocess trees and cancellation. Clean Cut exports with no visual FX, transitions, or burned-in subtitles (including AI `no_edits` results) preserve Phase 1 lossless stream copy; audio-only SFX preserves lossless video stream copy with mixed AAC audio; Phase 3/4 effects and transitions reuse existing hardware encoder probes with CPU fallback. There is one application Queue and independent AI Auto Clipping and podcast subtitle pipelines remain untouched.
