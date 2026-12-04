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


## Phase 3 additions

| Coverage | Fixture or check |
| --- | --- |
| Editing plan, validation & undo/redo | Valid plan round-trip, unsupported schema, missing clip, duplicate ID, unknown effect/transition, NaN/Inf params, out-of-range params, unsafe strings, enable/disable, lock, `EditingPlanHistory` undo/redo (`tests/test_manual_editing_plan.py`) |
| Composition, transitions & subtitle sync | 3-clip multi-transition (5 s + 6 s + 4 s with 500 ms + 250 ms crossfades → 14,250 ms at 24 fps), all 7 transitions (`hard_cut`, `crossfade`, `fade_black`, `fade_white`, `slide_left`, `slide_right`, `zoom_in`), short-clip & 3-way middle-clip overlap rejection, reorder stale-boundary warning & pruning, remapped Combined vs clip-local Individual Phase 2 subtitles (`tests/test_manual_editing_plan.py`, `tests/test_manual_effects_real_media.py`) |
| All 11 visual effects & layer isolation | Decoded before/during/after pixel verification of `punch_zoom`, `screen_shake` (zero black borders), `spotlight_zoom`, `freeze_frame` (unchanged duration + frozen pixels + muted audio policy), `grayscale` with vibrant yellow Phase 2 subtitles on top, `sepia`, `red_rage`, `flash` vs `reduced_flash` cap, `zoom_blur`, `comedic_warp`, and `speed_lines` (`tests/test_manual_effects_real_media.py`) |
| Local asset library & security | 13 bundled CC0-1.0 assets, valid PNG/MP4/WAV user imports, fake-extension/corrupt rejection, executable/archive `.exe` rejection, `../` path traversal rejection, deduplication, relink after move, non-destructive remove preserving user file, thumbnail cache (`tests/test_manual_editing_plan.py`) |
| Overlays, PiP & full-frame | Bundled transparent PNG graphic (`gfx_arrow_red`), reaction PNG, video PiP (4 px white border, aspect preservation, shorter-than-window `eof_action=pass`), and duration-preserving full-frame replacement (`tests/test_manual_effects_real_media.py`) |
| Audio SFX mixing, ducking & smart export | RMS spike at target timestamps, `alimiter` peak headroom (`<= 0.995`), optional base-audio ducking (`< 0.55x`), silent no-audio stereo synthesis, 2-track preservation, and audio-only SFX with Lossless video stream copy (`tests/test_manual_effects_real_media.py`) |
| Preview, Queue, Portrait, Unicode & Persistence | Bounded short effect/transition preview cold→warm cache hit & cancellation hygiene, 9:16 portrait FX + subtitles, Unicode filename (`Momen_Lucu_日本語.mp4`), Queue `PipelineWorker` + SQLite Generated Clips, schema v1/v2→v3 migration, and `capability_catalog.json` (`tests/test_manual_editing_plan.py`, `tests/test_manual_effects_real_media.py`) |
| Native Desktop UI | Editing Setup Phase 3 card, Editing Review (`CompositionOverviewWidget`, event table, schema-driven inspector, undo/redo, real short FFmpeg preview playback), `AssetLibraryDialog` (13 bundled assets + search), Dark/Light/Narrow (`horizontalScrollBar.maximum() == 0`), state retention, and unchanged `Poppins 13px` global font (`tests/manual_clipping_phase3_ui_smoke.py`) |


## Phase 4 additions

| Coverage | Fixture or check |
| --- | --- |
| Context, privacy & prompt-injection defense | Selected-range-only context (unselected clips excluded), neutral `speaker_N` anonymization, zero local paths/API keys/raw frames in prompts/caches/v4 project files, `<MEDIA_DATA>` isolation, malicious injection JSON rejection (URLs, absolute paths, `..`, shell/FFmpeg/Python tokens, unknown fields, fake evidence, unregistered assets, disallowed permissions, NaN/Inf, >256 KiB / >12 depth) (`tests/test_manual_ai_director.py`) |
| Budgets, flash safety, locks & partial regen | `subtle`/`balanced`/`energetic` deterministic caps outside LLM, `reduced_flash` enforcement, `locked=True` & `origin="manual"` preservation, candidate-vs-approved isolation + Approve/Reject, stale-snapshot detection, single-clip partial regeneration, deduplication, non-destructive subtitle overrides preserving `text`/`original_text`, invalid JSON bounded repair & provider failure fallback (`tests/test_manual_ai_director.py`) |
| Caching, chunking, provider adapter & schema v4 | `DirectorAnalysisCache` cold→warm hit + LRU eviction + `StorageService` `"analysis"` registration, clip-boundary chunking, `AIProvider.complete_with_meta()` Gemini/OpenAI usage metadata + JPEG payload + HTTP 400 fallback, schema v1/v2/v3→v4 migration & backward compatibility (`tests/test_manual_ai_director.py`) |
| Real-media E2E, Visual Context, Offline & `no_edits` | Real FFmpeg PCM audio feature extraction (`relative_energy="high"` on loud punchline), 3-clip Indonesian gaming comedy E2E via `PipelineWorker` + SQLite DB (4 outputs, combined 14,583 ms, decoded punch_zoom + exclamation overlay + Pop-In caption + `fade_black` dark dip + grayscale with vibrant yellow caption on top + SFX RMS spike), approved `<=480p` Visual Context frames preserving off-center focal anchor `(0.72, 0.42)`, Automatic Generate mode, offline v4 reopening & export with `director_provider=None, settings=None`, and `no_edits` preserving `LOSSLESS` `"Stream copy"` (`tests/test_manual_ai_director_real_media.py`) |
| Native Desktop UI & visual verification | Editing Setup AI Comedy Director card (mode, provider/model, visual consent, review toggle, collapsible Permissions & Token Budget, live Analysis Summary), Editing Review AI banner (Awaiting Review → Approve/Reject/Generate/Regenerate/Cancel), `[AI]` event badges, AI Rationale & Evidence quote in inspector, Dark/Light/Narrow (`horizontalScrollBar.maximum() == 0`), and unchanged `Poppins 13px Normal` global typography (`tests/manual_clipping_phase4_ui_smoke.py`) |
| Live external provider semantic test | `NOT RUN` (awaiting explicit user authorization to spend paid API credits) |
