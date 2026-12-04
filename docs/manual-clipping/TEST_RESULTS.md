# Verification results

Windows source runtime, Python 3.12.16 and PySide6 6.8.3. Desktop scaling was 125%.

| Status | Command or scenario | Result |
| --- | --- | --- |
| PASS | Baseline source startup through main.main | Project opened as the default route with its nested Link and Local modes. The application exited with code 0. |
| PASS | Baseline and final .venv\Scripts\python.exe -m tests.integration_smoke | Native NVENC rendered and validated a 6.30 s clip with captions. |
| PASS | CPU variant of tests.integration_smoke.main | Overrode only runtime encoder availability in the smoke process. The existing CPU render also produced and validated a 6.30 s clip. |
| PASS | .venv\Scripts\python.exe -m pytest -v --tb=short tests/test_manual_clipping.py tests/test_project_workspace.py | 9 passed. Includes normal Project entry, both workflows, range validation, active clip editing, zoom and pan, state retention and scoped shortcuts. |
| PASS | .venv\Scripts\python.exe -m tests.manual_clipping_native_smoke | Source launch and close, preview in both orientations, speed/mute control availability, seek, playback, fullscreen return, invalid source recovery, selection, Editing Setup and back, Settings, Queue, Clips, and light/dark captures. Opened a 1:00:10 fixture and sought to 59:59. After 20 tab switches the player instance was reused, RSS rose 11.78 MiB and the thread count went from 70 to 69. This is a short smoke sample. |
| PASS | Native Windows pytest for test_player_audio.py, test_dependencies.py and test_provider_reliability.py | 18 passed using a fresh AUTOCLIP_DATA_DIR. |
| PASS | Fresh-profile pytest for test_local_and_srt.py | 7 passed. |
| PASS | Fresh-profile pytest for test_queue_workspace.py and test_generated_clips_bulk.py | 8 passed. |
| PASS | Fresh-profile pytest for test_theme_system.py and, separately, test_persistent_settings.py | 4 and 7 passed. |
| PASS | Fresh-profile pytest for test_download_recovery.py and test_startup_and_downloader.py | 29 passed, 1 skipped. |
| PASS | Fresh-profile pytest for test_floating_sidebar_navigation.py | 1 passed. |
| MIXED | test_navigation_naming_and_wheel_protection.py | All 3 assertions passed in the baseline and native Windows comparisons. An offscreen branch run reported 3 passes and returned a nonzero process status after the summary. |
| PASS | .venv\Scripts\python.exe -m compileall -q main.py autoclip_studio tests/test_manual_clipping.py tests/manual_clipping_native_smoke.py | Syntax and import entry points verified. The project has no configured standalone lint or type-check command. |
| PRE-EXISTING ISSUE | tools\uv.exe pip check --python .\.venv\Scripts\python.exe | Duplicate installed distribution metadata for PySide6, Qt Essentials, Qt Addons, Shiboken and yt-dlp. Runtime Qt imported as 6.8.3. The Python environment initially lacked pytest, so its repository-pinned version was installed with the bundled uv. |
| PRE-EXISTING ISSUE | test_new_project_ui_tabs_and_srt_import with the existing application profile | The test requires a default clip count of 3 but reads the saved value of 10. Reproduced on baseline dd724b5 and the branch. It passes using a fresh AUTOCLIP_DATA_DIR. |
| PRE-EXISTING ISSUE | Fresh-profile .venv\Scripts\python.exe -m pytest -x -vv --tb=short tests/test_ui_theme.py | On both baseline dd724b5 and the branch, 3 passed and the splash font test failed with Poppins 400 at 13 px instead of 700 at 24 px. This failure appears in module order. The same test passes when run alone. |
| PRE-EXISTING ISSUE | Forced offscreen player test on Windows | Both baseline and branch raised an access violation in vector_text._glyph_outline from the existing Generated Clips preview. Native Qt is the applicable backend for this regression. |
| BLOCKED | Native macOS validation | This host is Windows. Apple Silicon hardware is needed for native AVFoundation playback and the Mac UI comparison. |
| NOT RUN | Physical source file larger than 1.8 GB and fresh OneDir or macOS packaging builds | The long-duration fixture has a small payload. This change leaves packaging configuration alone. |

The initial unfiltered baseline pytest and the combined regression run were stopped after the individual regression groups and baseline comparisons. There is no full-suite pass. The isolated commands above are the completed evidence.

During development the first tab container temporarily clipped the AI form at minimum width. The final native tab bar and stacked container passed the existing narrow Project regression. Switching the embedded video surface itself into fullscreen also mispositioned the native child surface on Windows. The final shared fullscreen window passed source playback and return-to-preview checks.

## Phase 1 verification

Windows source runtime with bundled FFmpeg/FFprobe. See PERFORMANCE.md for input sizes, resource sampling, and the limits of the benchmark.

| Status | Command or scenario | Result |
| --- | --- | --- |
| PASS | .venv\Scripts\python.exe -m pytest tests/test_manual_clipping.py tests/test_project_workspace.py on 6cf4e1d | 9 baseline tests passed. |
| PASS | .venv\Scripts\python.exe -m pytest -s -x tests/test_manual_media_export.py | 18 passed. Includes real media ordering, 240 decoded montage frames, two exported AAC tracks, a 250 ms offset-audio check within 50 ms, FFmpeg failure, saved snapshot retry, cancellation, cleanup, hardware and software paths. |
| PASS | .venv\Scripts\python.exe -m tests.manual_clipping_native_smoke | Windows desktop at 125%. Includes two aspect ratios, playback rates reported by Qt, decoded forward/back stepping, thumbnails, waveform, failed import recovery, project relink, Queue Both export and three Generated Clips, long-source seek and shutdown. |
| PASS | Fresh-profile pytest for Manual Clipping, media export, Project, Queue, Generated Clips and Local/SRT test modules | 32 passed at the integration checkpoint. The media suite was subsequently expanded. |
| PASS | Final pytest for tests/test_manual_media_export.py, tests/test_queue_workspace.py and tests/test_generated_clips_bulk.py | 26 passed. |
| PASS | Fresh-profile pytest for tests/test_startup_and_downloader.py, tests/test_dependencies.py, tests/test_provider_reliability.py, tests/test_process.py and tests/test_download_recovery.py | 45 passed, 1 skipped. |
| PASS | Native Windows pytest for tests/test_player_audio.py | 3 passed. |
| PASS | .venv\Scripts\python.exe -m tests.integration_smoke | Existing NVENC render and MP4 verification passed. |
| PRE-EXISTING ISSUE | Windows offscreen Qt typography tests | Phase 0 reproductions of splash-font mismatch and vector-text access violation are recorded above. Global typography and Qt versions stay outside Phase 1. |
| BLOCKED | Apple Silicon, AVFoundation and VideoToolbox validation | Windows host only. |
| NOT RUN | Full repository suite, sustained large-file workloads, fresh packaging builds and physical audio-device listening | Targeted regression tests, verified audio streams and the native desktop smoke supply the available evidence. |

Fixes found by tests include explicit multi-audio concat mapping, preroll for unindexed TS, cancellation assertions at real FFmpeg progress, asynchronous waveform reduction through the managed FFmpeg process, and source-video specs displayed on manual Queue rows. Generated manual rows display an unscored marker and do not enter the score average.


## Phase 2 verification

Windows source runtime, Python 3.12.16, PySide6 6.8.3, bundled FFmpeg 9.1, NVIDIA GeForce RTX 3050 6GB Laptop GPU, Purfview Faster-Whisper-XXL 1.1.1 (`small` model). Desktop scaling 125%.

| Status | Command or scenario | Result |
| --- | --- | --- |
| PASS | `.\.venv\Scripts\python.exe -m pytest -q tests/test_manual_clipping.py tests/test_manual_media_export.py` (baseline on `1d71f18`) | 21 passed. |
| PASS | `.\.venv\Scripts\python.exe -m pytest -v tests/test_manual_subtitles.py` | 9 passed in 0.41s. Covers 3-domain timestamps, reordered/repeated/overlapping ranges, Phase 3 transition overlap hook, context padding & half-open boundary clipping, invalid durations, missing/scrambled word fallback, Indonesian slang & mixed ID-EN segmentation, non-destructive edits & undo/redo, speaker lifecycle/merge/reconcile, honest diarization unavailable fallback, 4 presets, font fallback disclosure, 3-speaker simultaneous lane avoidance across 16:9/9:16/1:1, ASS escaping, Phase 1 v1 migration, Phase 2 v2 round trip, bounded LRU cache, lossless burn-in guard, and SRT/ASS import/export. |
| PASS | `.\.venv\Scripts\python.exe -m pytest -v -s tests/test_manual_subtitles_real_media.py` | 3 passed in 43.18s. Verified real Purfview CUDA Whisper `small` on 65 s speech fixture processing ONLY 30.0 s selected ranges (0 unselected words leaked; 0.005 s warm cache hit; 2.741 s Both export with 4 videos + 8 SRT/ASS sidecars; 0.100 s exact single-frame preview), multi-track simultaneous 2-speaker MKV with Cyan + Green rendered pixel checks and 2 preserved export audio tracks, portrait 9:16 Gaming Comedy + EmphasisSpan + Text Shake, Queue/Database integration, Lossless + external SRT sidecar, Clean & Gaming Minimal rendered frames, and cancellation cleanup. |
| PASS | `.\.venv\Scripts\python.exe -m tests.manual_clipping_phase2_ui_smoke` | Passed. Verified 2 Project tabs, connected Editing Setup & Subtitle Review across Dark, Light, and Narrow (0 horizontal scroll overflow) layouts, exact FFmpeg/libass frame preview, state retention returning to Editing Setup, and zero global typography mutation (`Poppins 13px Normal` preserved). |
| PASS | `.\.venv\Scripts\python.exe -m pytest -q tests/test_manual_clipping.py tests/test_manual_media_export.py tests/test_dependencies.py tests/test_storage.py tests/test_captions.py tests/test_caption_positioning.py tests/test_caption_sync.py` | 51 passed, 1 skipped. Verified zero regressions across Phase 1 Manual Clipping, Dependency Manager (including optional diarization status), StorageService (`manual-transcripts`), and AI Auto Clipping podcast captions. |
| PASS | Fresh-profile `.\.venv\Scripts\python.exe -m pytest -v tests/test_transcription_engines.py tests/test_local_and_srt.py tests/test_manual_clipping.py tests/test_manual_subtitles.py` + `compileall` | 28 passed in 54.16s; `compileall` exited 0. |
| PASS | Fresh-profile `test_project_workspace.py` (6 passed), `test_queue_workspace.py` (5 passed), and `test_generated_clips_bulk.py` (3 passed) | 14 passed total across Project, Queue, and Generated Clips regression tests. |
| PASS | `.\.venv\Scripts\python.exe -m tests.integration_smoke` | Existing AI Auto Clipping NVENC render + captions validated (1,501,361 bytes, 6.30 s). |
| PASS | `.\.venv\Scripts\python.exe -m tests.manual_clipping_native_smoke` | Full Phase 1 native Windows smoke passed (playback, stepping, thumbnails, waveform, relink, Queue Both export, Clips, 1:00:10 long source seek, shutdown). |
| BLOCKED | Native macOS Apple Silicon verification (MLX Whisper, AVFoundation, VideoToolbox) | Windows host only; requires Apple Silicon hardware. |
| NOT RUN | Optional neural speaker diarization ONNX inference | No ONNX speaker-embedding model pre-installed on this host; honest unavailability status and graceful fallback verified. |
| NOT RUN | Physical 18-minute / 1.8 GB 1080p60 gameplay file benchmark & fresh OneDir/macOS packaging builds | No 1.8 GB file in repository; packaging spec already bundles `autoclip_studio/assets` including OFL Poppins fonts. |
| PRE-EXISTING ISSUE | Windows offscreen Qt typography & duplicate dist metadata | Carried forward unchanged from Phase 0/1 baseline (global typography untouched). |

### Introduced defects caught and fixed during Phase 2 verification

1. `importlib.util.find_spec("pyannote.audio")` raised `ModuleNotFoundError` when parent package `pyannote` was absent (`test_dependencies.py`); fixed in `manual_speakers.py` to probe `pyannote` first inside a guarded check.
2. MP4 audio stream `-metadata:s:a title=...` is stored in `tags.handler_name` by FFmpeg rather than `tags.title`; updated `manual_media.py` to read `tags.title` and non-generic `tags.handler_name`.
3. Narrow Subtitle Review layout overflowed horizontally at 780 px width, caption table squeezed text column, FlowLayout containers showed mismatched backgrounds on `SectionCard`, and preview mode pill overlapped upper-center captions; all four fixed and re-verified visually in Dark, Light, and Narrow captures.


## Phase 3 verification

Windows source runtime, Python 3.12.16, PySide6 6.8.3, PyAV 15.1.0, bundled FFmpeg 9.1, NVIDIA GeForce RTX 3050 6GB Laptop GPU. Desktop scaling 125%.

| Status | Command or scenario | Result |
| --- | --- | --- |
| PASS | `.\.venv\Scripts\python.exe -m pytest -q tests/test_manual_editing_plan.py` | 7 passed. Covers schema v1/v2→v3 persistence & migration, `ManualEditingPlan` round-trip, NaN/Inf/unsafe-string/out-of-range/duplicate-ID/missing-clip validation, `EditingPlanHistory` undo/redo, 3-clip overlapping composition & subtitle remapping without Whisper re-runs, short-clip & 3-way middle-clip overlap rejection, reorder stale-boundary pruning, conflict groups, flash safety spacing (`>= 600 ms`), concurrent budgets, missing FFmpeg filter capability rejection, `export_capability_catalog()`, 13 bundled CC0-1.0 assets, import security (fake PNG, `.exe`, `../`), deduplication, relink, non-destructive remove, thumbnails, and lossless/audio-only-SFX/Phase-4 export guards. |
| PASS | `.\.venv\Scripts\python.exe -m pytest -s tests/test_manual_effects_real_media.py` | 7 passed in 37.84 s. Verified 3-clip multi-transition fixture (5 s + 6 s + 4 s with 500 ms + 250 ms crossfades → 14,250 ms at 24 fps) + remapped Combined vs clip-local Individual Phase 2 subtitles; all 7 advertised transitions decoded frame-by-frame; all 11 visual effects verified before/during/after including grayscale with vibrant yellow subtitles on top and `freeze_frame` duration preservation + mute audio policy; bundled graphic arrow, reaction PNG, video PiP (`eof_action=pass` + border), full-frame replacement; SFX RMS spike, `alimiter` peak `<= 0.995`, optional ducking (`< 0.55x`), silent no-audio stereo synthesis, 2-track preservation, audio-only SFX lossless video copy; bounded short preview cold→warm cache hit & cancellation cleanup; portrait 9:16 FX + subtitles; Unicode filename (`Momen_Lucu_日本語.mp4`); Queue `PipelineWorker` + SQLite Generated Clips; and Section 89 real benchmarks. |
| PASS | Visual inspection of rendered media frames (`docs/manual-clipping/screenshots/phase-3/`) | Inspected 12 rendered frames (`transition_crossfade_ab`, `transition_slide_left`, `transition_zoom_in`, `fx_grayscale_with_color_subtitles`, `fx_spotlight_zoom`, `fx_speed_lines`, `fx_red_rage`, `fx_zoom_blur`, `fx_sepia`, `overlay_pip_and_graphics`, `portrait_9x16_fx`, `combined_clip_b_subtitled`). Confirmed clean layer isolation, crisp overlays, zero black borders on shake/zoom, and vibrant captions over grayscale. |
| PASS | `.\.venv\Scripts\python.exe -m tests.manual_clipping_phase3_ui_smoke` | Passed. Verified 2 Project tabs, connected Editing Setup Phase 3 card, Editing Review (`CompositionOverviewWidget`, event table, schema-driven inspector, undo/redo, real short FFmpeg preview playback), `AssetLibraryDialog` (13 bundled CC0-1.0 assets + search), Dark/Light/Narrow (`horizontalScrollBar.maximum() == 0`), state retention returning to Editing Setup, and unchanged `Poppins 13px Normal` global typography. All 5 desktop captures visually inspected. |
| PASS | `.\.venv\Scripts\python.exe -m compileall -q main.py autoclip_studio tests/test_manual_editing_plan.py tests/test_manual_effects_real_media.py tests/manual_clipping_phase3_ui_smoke.py` | Exited 0. |
| PASS | `.\.venv\Scripts\python.exe -m pytest -q tests/test_manual_editing_plan.py tests/test_manual_subtitles.py tests/test_manual_clipping.py tests/test_manual_media_export.py tests/test_storage.py tests/test_dependencies.py tests/test_captions.py tests/test_caption_positioning.py tests/test_caption_sync.py` | 69 passed, 1 skipped. Zero regressions across Phase 1/2 Manual Clipping, StorageService (`manual-effect-previews`, `manual-asset-thumbs`), Dependency Manager, and AI Auto Clipping podcast captions. |
| PASS | `.\.venv\Scripts\python.exe -m tests.integration_smoke` | Passed. Existing AI Auto Clipping NVENC render + captions validated (`1,501,361 bytes, 6.30 s`). |
| PASS | `.\.venv\Scripts\python.exe -m tests.manual_clipping_native_smoke` + fresh-profile `test_project_workspace.py` & `test_queue_workspace.py` | Full Phase 1 native smoke passed (`Native lifecycle and media checks passed`, 1:00:10 long source ready in 1.172 s) and all Project/Queue workspace regression tests passed. |
| BLOCKED | Native macOS Apple Silicon verification (AVFoundation, VideoToolbox, MLX Whisper, macOS UI) | Windows host only; requires Apple Silicon hardware. |
| NOT RUN | Physical 18-minute / 1.8 GB 1080p60 gameplay file benchmark & fresh PyInstaller OneDir / macOS bundle build | No 1.8 GB file in repository; `packaging/AutoClipStudio.spec` already bundles `autoclip_studio/assets` (including `manual_library/`). |

### Introduced defects caught and fixed during Phase 3 verification

1. `freeze_frame` zoom branch (`scale={zw}:{zh},crop=...`) altered SAR slightly vs untouched branches, causing FFmpeg `concat` to fail; fixed by appending `,setsar=1` to the zoomed freeze branch in `manual_ffmpeg_compiler.py`.
2. Mixed-effect hard-cut Combined exports (dynamic `punch_zoom`/`screen_shake` clip next to untouched clip) triggered `_concat_signature` SAR mismatch; fixed by adding final `setsar=1` in `compile_clip_filter_graph()` and `,setsar=1` in `manual_export.py` Case 4.
3. Audio-only SFX + Lossless video stream copy left a dangling `[v1]setsar=1[v2]` chain when stripping video filters; fixed cleanly by adding `include_video: bool = True` to `compile_clip_filter_graph()` so Case 2 compiles an audio-only graph with zero string splitting.
4. Visual inspection of native UI captures caught `CompositionOverviewWidget` orange transition badges overlapping `"Clip 2"` text and `inspector_form_widget` showing a grey box in Light theme; fixed in `editing_review.py` and re-verified visually across Dark, Light, and Narrow captures.


## Phase 4 verification

Windows source runtime, Python 3.12.16, PySide6 6.8.3, PyAV 15.1.0, NumPy, bundled FFmpeg 9.1, NVIDIA GeForce RTX 3050 6GB Laptop GPU. Desktop scaling 125%. Automated AI Director tests used `MockDirectorProvider` (zero paid external API requests sent).

| Status | Command or scenario | Result |
| --- | --- | --- |
| PASS | `.\.venv\Scripts\python.exe -m compileall -q main.py autoclip_studio tests/test_manual_ai_director.py tests/test_manual_ai_director_real_media.py tests/manual_clipping_phase4_ui_smoke.py` | Exited 0. |
| PASS | `.\.venv\Scripts\python.exe -m pytest -q tests/test_manual_ai_director.py tests/test_manual_editing_plan.py tests/test_manual_subtitles.py tests/test_manual_clipping.py tests/test_manual_media_export.py tests/test_storage.py tests/test_dependencies.py tests/test_provider_reliability.py tests/test_captions.py tests/test_caption_positioning.py tests/test_caption_sync.py` | **84 passed, 1 skipped.** Covers Phase 4 context/privacy/prompt-injection defense, deterministic intensity budgets & flash safety, locked/manual preservation, partial regeneration, candidate approval/rejection, stale-snapshot detection, invalid JSON bounded repair, fallback, LRU cache (`manual-director`), `AIProvider.complete_with_meta()` metadata/vision/400 fallback, schema v1–v3→v4 migration, and zero regressions across Phase 1–3, StorageService, Dependencies, Providers, and podcast captions. |
| PASS | `.\.venv\Scripts\python.exe -m pytest -q tests/test_manual_effects_real_media.py tests/test_manual_ai_director_real_media.py` | **9 passed** (7 Phase 3 + 2 Phase 4). Verified real FFmpeg PCM audio feature extraction (`relative_energy="high"` on loud punchline), 3-clip Indonesian gaming comedy E2E via `PipelineWorker` + SQLite DB (4 outputs, combined 14,583 ms, decoded punch_zoom + `!` overlay + Pop-In caption + `fade_black` dip + grayscale with vibrant yellow caption on top + SFX RMS spike), consent-gated `<=480p` Visual Context frames preserving focal anchor `(0.72, 0.42)`, Automatic Generate mode, offline v4 reopening & export (`director_provider=None, settings=None`), `no_edits` preserving `LOSSLESS` `"Stream copy"`, and zero regressions across all Phase 3 effects/transitions after the `settb=AVTB` fix. |
| PASS | `.\.venv\Scripts\python.exe -m tests.manual_clipping_phase4_ui_smoke` | Passed (`PHASE4_UI_SMOKE_OK ('Poppins', -1, 13, Normal)`). Verified Editing Setup AI Comedy Director card, Editing Review AI banner (Awaiting Review → Approve/Reject/Generate/Regenerate/Cancel), `[AI]` event badges, AI Rationale & Evidence quote inspector, Dark/Light/Narrow (`horizontalScrollBar.maximum() == 0`), and unchanged global typography. All 7 Phase 4 screenshots (`p4_e2e_*.png`, `ui_p4_*.png`) visually inspected. |
| PASS | `.\.venv\Scripts\python.exe -m tests.integration_smoke` | Existing AI Auto Clipping NVENC render + captions validated (`1,501,361 bytes, 6.30s`). |
| PASS | `.\.venv\Scripts\python.exe -m pytest -q tests/test_project_workspace.py tests/test_queue_workspace.py tests/test_generated_clips_bulk.py` | **14 passed.** Verified Project, Queue, and Generated Clips workspaces remain intact. |
| PASS | `.\.venv\Scripts\python.exe -m tests.manual_clipping_native_smoke` | Passed (`20 switches: RSS change +0.61 MiB, threads 75 to 76`, `Long source (1:00:10, 101,082 bytes) playback ready in 1.266s`, `Native lifecycle and media checks passed`). |
| NOT RUN | Live external AI provider semantic test (Gemini / OpenAI / custom endpoint) | Intentionally not run without explicit user authorization before spending API credits. |
| BLOCKED | Native macOS Apple Silicon validation (AVFoundation, VideoToolbox, MLX Whisper, macOS Keychain & UI) | Windows host only; requires Apple Silicon hardware. |
| NOT RUN | Physical 18-minute / 1.8 GB 1080p60 gameplay file benchmark & fresh PyInstaller OneDir / macOS bundle build | No 1.8 GB file in repository; zero new third-party dependencies added. |

### Introduced defects caught and fixed during Phase 4 verification

1. Circular import in `manual_ai_director/policies.py` importing `SUBTITLE_ANIMATIONS` from `manual_subtitle_renderer.py`; fixed by importing lazily from `manual_subtitles.py` and guarding type imports under `TYPE_CHECKING`.
2. `DirectorAnalysisCache` key used unsorted shortlisted asset IDs (order could shift after `recently_used` re-ranking); fixed by sorting asset IDs before hashing so repeat runs hit the warm cache cleanly.
3. Real FFmpeg E2E caught a timebase mismatch (`1/1000000` vs `1/24`) in `compile_combined_transitions()` when chaining `hard_cut` (`concat`) followed by `xfade`; fixed in `autoclip_studio/manual_ffmpeg_compiler.py` by normalizing every transition segment and intermediate output with `settb=AVTB`.
4. Visual inspection of `ui_p4_editing_review_candidate_dark.png` caught `self.director_task.busy` still returning `True` inside `_on_director_done` so `Cancel AI Analysis` remained visible until a subsequent refresh; fixed in `autoclip_studio/ui/manual_clipping/editing_review.py` with an explicit `_director_running` state flag and re-verified visually.
