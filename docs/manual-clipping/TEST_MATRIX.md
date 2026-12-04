# Test matrix

| Coverage | Scenario | Evidence |
| --- | --- | --- |
| Baseline | Native source startup, existing Project source modes, media render, repository suite | TEST_RESULTS.md |
| Range state | Invalid and zero-length ranges, duration, stable ID, rename, boundary update, output reorder, clear, undo/redo, source reset | tests/test_manual_clipping.py |
| Settings | Defaults, Gaming Comedy, Custom, uniform crossfade overlap, unknown boundary configurations, individual export | tests/test_manual_clipping.py |
| Project integration | Exactly two Project tabs, default AI, Link/Local state, SRT input, clip count, repeated switches, retained Manual ranges, setup and back | tests/test_manual_clipping.py and tests/test_project_workspace.py |
| Native UI | Dark and light, wide and narrow, 125% display scaling, controls, active indicators, focus, available actions | screenshots and TEST_RESULTS.md |
| Media and lifecycle | Native import, invalid file, preservation of previous source after failed replacement, portrait and landscape, pause on hide, fullscreen exit, source reuse, shutdown | Native source smoke and TEST_RESULTS.md |
| Regression | Queue, Clips, Settings, provider configuration, dependency manager, settings persistence, existing player, typography and startup | Existing pytest suite and native smoke |
| Cross-platform | Native Apple Silicon playback, fullscreen and UI comparison | Run on an Apple Silicon host |
| Deferred | Real cutting, file persistence, rendered effects, subtitles, AI directing and export | Disabled actions or labeled configuration |

## Phase 1 additions

| Coverage | Fixture or check |
| --- | --- |
| Source clock | Fractional MOV frame rates, VFR portrait with a nonzero Matroska start, TS input preroll, MP4/M4V/WebM, corrupt file, audio and no-audio |
| Timeline | Native playback, frame inspection, optional amplitude envelope, thumbnails, dark and light layouts and zoom/scroll regression |
| Persistence | Atomic round trip, UUID and output order, malformed range rejection, source-overwrite protection, native relink after rename |
| Export | All modes with color-coded order, 240 decoded frames for 10 s at 24 fps, multi-audio map, offset audio, keyframe-limited copy and unsupported mode rejection |
| Job lifecycle | Persisted snapshot, actual unwritable target, successful retry, cancelled FFmpeg processing, cleanup, database and native Queue/Clips |
| Hardware | Native NVIDIA run, compatibility-oriented CPU encode, and real FFmpeg error followed by software fallback |


## Phase 2 additions

| Coverage | Fixture or check |
| --- | --- |
| 3-domain timing & boundaries | Source/clip/composition mapping, reordered clips, repeated/overlapping ranges, context padding, half-open boundary exclusion, audio offset, Phase 3 transition overlap hook (`tests/test_manual_subtitles.py`) |
| Transcript & segmentation | Missing/scrambled word fallback, Indonesian slang & mixed ID-EN preservation, 4 density modes, non-destructive edit + original restore + word invalidation + undo/redo (`tests/test_manual_subtitles.py`) |
| Speakers & multi-track | Stable IDs, deterministic palette, rename/recolor/merge (zero deleted captions), track-based speaker assignment, honest diarization unavailable fallback (`tests/test_manual_subtitles.py`, `tests/test_manual_subtitles_real_media.py`) |
| Presets, layout & ASS | Clean / Gaming Comedy / Gaming Minimal / Custom, font fallback disclosure, 3-speaker simultaneous lane avoidance across 16:9 / 9:16 / 1:1, ASS control-tag escaping, EmphasisSpan, 8 animations + fallbacks |
| Real media & real Whisper | 65 s speech fixture with 3 non-contiguous ranges + unselected dialogue verified with real Purfview CUDA Whisper `small`, multi-track simultaneous 2-speaker MKV, pixel-verified rendered frames, portrait 9:16, exact single-frame preview, Both export with SRT/ASS sidecars, Lossless + external SRT, Queue DB & cancellation (`tests/test_manual_subtitles_real_media.py`) |
| Native Desktop UI | Connected Editing Setup + Subtitle Review workspace across Dark, Light, and Narrow layouts, exact FFmpeg/libass preview in-app, state retention, and global `Poppins 13px` typography non-mutation (`tests/manual_clipping_phase2_ui_smoke.py`) |
