# Phase 3 implementation — Visual Effects, Transitions, Sound Effects & Local Asset Engine

Phase 3 delivers a structured, schema-validated, AI-ready editing plan, a reusable transition and visual effects engine, an original + user-imported local asset library, image/video/PiP/graphic overlays, headroom-safe sound effect mixing & ducking, a bounded short preview engine, connected Editing Setup + Editing Review UI, smart export/Queue/Clips integration, and schema v3 persistence with v1/v2 compatibility.

## Milestones

| Milestone | Status | Summary |
| --- | --- | --- |
| 3.1 Handover & FFmpeg capability probe | Done | Verified Phase 0–2 checkpoint (`00bd16f`) and bundled FFmpeg 9.1 filter support (`eval=frame`, `xfade`, `acrossfade`, `sidechaincompress`, `alimiter`, `hue`, `colorchannelmixer`, `vignette`, `gblur`, `tpad`). |
| 3.2 Editing plan, registries & validator | Done | Created `autoclip_studio/manual_editing_plan.py`: `ManualEditingPlan`, `TRANSITION_REGISTRY` (7 transitions), `EFFECT_REGISTRY` (11 effects), `EDITING_PRESET_CATALOG` (5 presets), `INTENSITY_PRESETS`, `EFFECT_BUDGET`, `EditingPlanHistory` (100-step undo/redo), central `validate_editing_plan()`, and single-source-of-truth `export_capability_catalog()`. |
| 3.3 Composition & transitions | Done | `build_composition_timeline()` resolves `(from_clip_id, to_clip_id)` boundaries, quantizes overlap durations to composition FPS, rejects short clips & 3-way middle-clip overlaps, and remaps Phase 2 subtitles via `map_events_to_composition(..., transition_overlaps_ms=...)` without re-running Whisper. |
| 3.4–3.5 Visual effects | Done | Implemented deterministic layer-ordered compiler in `autoclip_studio/manual_ffmpeg_compiler.py`: `freeze_frame` (duration-preserving + audio policy), `punch_zoom`, `spotlight_zoom`, `screen_shake` (overscan-compensated), `comedic_warp`, `zoom_blur`, `grayscale`, `sepia`, `red_rage`, `flash` (safety spacing + reduced-flash cap), and `speed_lines`. Subtitles strictly render AFTER gameplay effects. |
| 3.6 Local asset library | Done | Created `autoclip_studio/manual_assets.py` and generated 13 original CC0-1.0 bundled assets (`autoclip_studio/assets/manual_library/`: 7 transparent RGBA PNG graphics + 6 stereo 48 kHz WAV SFX, ~1.1 MB total). Added safe user import (OpenCV/FFprobe verification, blocks scripts/archives/path traversal), relinking, non-destructive remove, and bounded thumbnail cache (`manual-asset-thumbs`). |
| 3.7 Overlays, PiP & SFX audio | Done | Implemented transparent graphic, reaction image, video PiP (border, aspect, `eof_action=pass`), and full-frame overlays; SFX mixing (`amix=normalize=0` + `alimiter=0.95`), optional base-audio ducking, silent-source stereo synthesis, multi-track preservation, and audio-only SFX lossless video copy. |
| 3.8 Editing Setup & Editing Review UI | Done | Connected Editing Setup transitions, intensity, reduced-flash, and summary controls (`editing.py`); created internal stacked `EditingReviewWorkspace` + `CompositionOverviewWidget` + `AssetLibraryDialog` (`editing_review.py`, `workspace.py`). Preserved 2 Project tabs and global `Poppins 13px` typography. |
| 3.9 Preview engine | Done | Added `render_clip_event_preview()` and `render_transition_preview()` reusing the exact export compiler with bounded LRU disk cache (`manual-effect-previews`, 60 files / 120 MiB, registered in `storage.py`) and cancellation cleanup. |
| 3.10–3.11 Export, Queue & persistence | Done | Updated `manual_export.py` (smart stream-copy preservation, audio-only SFX video copy, post-transition remapped subtitles, mixed-effect SAR normalization) and `manual_files.py` (`SCHEMA_VERSION = 3` reading v1/v2/v3 cleanly). |
| 3.12 Verification & Phase 4 handover | Done | Verified unit tests, real-media effects/transitions/overlays/audio/preview/Queue/benchmarks, visual inspection of rendered frames and Dark/Light/Narrow desktop UI, regressions, and exported `docs/manual-clipping/capability_catalog.json`. |

## Explicitly Deferred to Phase 4

- AI Comedy Director, external LLM calls, semantic comedic timing, automatic highlight/kill detection, OCR, YOLO, gaming telemetry, and generative video/image/audio remain strictly outside Phase 3 (`editing.director.enabled` continues to be rejected cleanly).
