# Decisions

| Decision | Reason and implication |
| --- | --- |
| Mount both workflows within Project | A new sidebar route would split source workflows across the app. The AI page remains the startup default. |
| Use a native tab bar with a sibling stacked container | A QTabWidget prototype introduced transient clipping in the narrow AI Project layout. The stack lets the existing scroll and footer layout settle correctly. |
| Create the workspace on first use and the player on first import | Startup and repeated switches avoid media initialization. Existing Qt playback avoids a separate decoder and agrees with the platform backend policy. |
| Use a separate fullscreen output window | In native Windows testing, fullscreening the embedded QVideoWidget itself left the native video surface positioned over the main window after exit. The existing Generated Clips fullscreen component moves output between two surfaces and keeps the same player. |
| Use millisecond range state and lightweight canvas | Qt already exposes a millisecond clock. Allocating decoded thumbnails or estimating frame numbers from FPS would exceed Phase 0 scope. |
| Keep session state out of existing saved projects and jobs | It prevents schema changes and gives Phase 1 space to specify a versioned format and real export contracts. |
| Store future options in one model | Editing Setup can retain the user's choices and show a real duration estimate without calling any processing engine. |

## Phase 1 decisions

- Keep the editable millisecond clock and use actual microsecond presentation timestamps for bounded frame inspection. Existing selections and Qt positions share a clock, while the decoder retains the precision needed to identify the viewed frame.
- Treat a project file and a queue snapshot as versioned records over the same model. The current project remains editable independently of submitted work.
- Constrain stream copy to MP4-compatible media and matching start keyframes. Arbitrary starts use Precise, and duration differences are verified and disclosed.
- Reuse selected segment encodes for combined delivery and preserve all mapped audio streams.


## Phase 2 decisions

- **Keep gaming subtitles strictly scoped to Manual Clipping**: New presets, multi-speaker lanes, glow layers, and Subtitle Review live in `manual_subtitles.py` / `manual_subtitle_renderer.py` / `ui/manual_clipping/subtitle_review.py`, leaving `captions.py` (AI Auto Clipping / podcast presets) and global application typography completely untouched.
- **Selected-range seek extraction into short-lived 16 kHz mono WAV**: Avoids full-source decoding/copying and bounds scratch disk to ~32 KB/s per range, deleting each WAV immediately after transcription.
- **Segment-level subtitle burn-in before concat in Combined/Both modes**: Because Phase 2 uses hard cuts, burning clip-local `.ass` during each clip's single encode pass and concatenating verified segments (`-c copy`) produces composition-aligned subtitles with zero double re-encoding.
- **Honest optional speaker diarization**: Rather than shipping heavyweight mandatory PyTorch/pyannote packages or fabricating mock speaker labels, Phase 2 ships full manual and multi-track isolated voice identification plus an optional ONNX speaker-embedding adapter reported transparently in Editing Setup and Dependency Manager.
- **Reuse bundled OFL Poppins + verified OS display fonts**: Avoids downloading untrusted third-party font files, passes bundled Poppins to FFmpeg via `fontsdir` only, and discloses any font fallback explicitly.
- **Dual preview strategy (instant interactive + debounced/on-demand exact FFmpeg/libass frame)**: Keeps styling controls responsive while guaranteeing pixel-exact verification via the same libass backend used for final export.

## Phase 3 decisions

- **Declarative, schema-validated editing plan over raw FFmpeg strings**: Separates editing intent from rendering so Editing Review, final export, short previews, and future Phase 4 AI output all pass through one central validator (`validate_editing_plan`) with zero code/expression injection surface.
- **Strict 6-layer compositing order with post-effect subtitles**: Gameplay transforms (`freeze_frame`, zoom, shake, warp, zoom_blur) and color treatments (`grayscale`, `sepia`, `red_rage`, `flash`) run strictly before Phase 2 ASS subtitles so expressive captions remain crisp and colorful even over desaturated or zoomed footage.
- **100% original procedural bundled assets (CC0-1.0) + local reference user library**: Ships 7 transparent RGBA PNG graphics and 6 synthesized 48 kHz WAV SFX (~1.1 MB) with zero third-party copyright risk, while allowing users to import their own local images/videos/SFX by reference without duplicating large files or ever deleting originals on remove.
- **Headroom-safe audio mixing (`amix=normalize=0` + `alimiter=0.95`) and smart audio-only lossless video copy**: Prevents SFX from attenuating gameplay volume or clipping peaks, preserves extra source audio tracks, and keeps `-c:v copy` when only SFX audio mixing is requested in Lossless mode.
- **Uniform `setsar=1` output normalization across mixed-effect clips**: Guarantees clips with dynamic `scale(..., eval=frame)` transforms concatenate cleanly via `-c copy` alongside untouched clips in hard-cut combined exports.
- **Internal 4th stacked Editing Review step**: Keeps Project strictly at two tabs (`AI Auto Clipping`, `Manual Clipping`) and avoids turning AutoClip Studio into a multi-track NLE while providing full event inspection, asset browsing, per-boundary transition editing, and short cached FFmpeg previews.

## Phase 4 decisions

- **Modular decision layer reusing existing `AIProvider` & `SettingsStore` (no second provider stack or AI renderer)**: Extending `AIProvider` with non-breaking `complete_with_meta()` preserves OS Keyring security, retry/redaction logic, and AI Auto Clipping untouched while compiling all AI choices exclusively into Phase 3 `ManualEditingPlan` events and Phase 2 non-destructive subtitle overrides.
- **Deterministic safety, intensity budgets, and user-lock enforcement outside the LLM**: Never trust a language model to self-police effect density, flash spacing, parameter bounds, or locked user edits; enforce all policies deterministically in `parser_validator.py` + `compiler.py` + Stage B `validate_editing_plan()`.
- **Strict data minimization & explicit consent for Visual Context**: Default to `manual` or `text`-only selected-range analysis (compact transcript + FFmpeg/NumPy RMS/pause summaries + neutral `speaker_N` IDs + bounded asset shortlist with zero local paths); gate `<= 480p` JPEG frame sampling behind explicit `visual_frames_approved` opt-in and never persist frames to disk.
- **Explicit `settb=AVTB` normalization in `compile_combined_transitions()`**: Phase 4 E2E testing uncovered an FFmpeg timebase mismatch (`1/1000000` vs `1/24`) when chaining `hard_cut` (`concat`) followed by `xfade` in the same combined filter graph; normalizing every transition segment and intermediate output to `settb=AVTB` guarantees deterministic mixed hard-cut + transition rendering.
- **Mock-provider automated verification without spending user API credits**: Automated tests exercise the full end-to-end orchestration, validation, compilation, FFmpeg rendering, UI, and offline persistence via `MockDirectorProvider`, keeping live paid provider semantic evaluation explicitly opt-in (`NOT RUN` unless user-authorized).
