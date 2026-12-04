# Handover

All five planned phases (Phases 0–4) of AutoClip Studio's Manual Clipping and Automated Editing feature are complete and verified on Windows. Read `FINAL_ACCEPTANCE_REPORT.md`, `STATUS.md`, `PHASE_4.md`, `AI_DIRECTOR_ARCHITECTURE.md`, `AI_DIRECTOR_PRIVACY.md`, `TEST_RESULTS.md`, `PERFORMANCE.md`, and `KNOWN_LIMITATIONS.md` for full verification details.

## Implementation map (Phases 0–4)

- **Phase 0–1 (Core Workspace, Timeline & Cutting):**
  - `autoclip_studio/manual_project.py`, `manual_media.py`, `manual_files.py`, `manual_export.py`, `ui/manual_clipping/` (`workspace.py`, `timeline.py`, `preview.py`, `editing.py`, `tasks.py`, `persistence.py`).
- **Phase 2 (Gaming Subtitles & Speakers):**
  - `autoclip_studio/manual_subtitles.py`, `manual_transcription.py`, `manual_speakers.py`, `manual_subtitle_renderer.py`, `ui/manual_clipping/subtitle_review.py`.
- **Phase 3 (Visual Effects, Transitions, SFX & Local Asset Engine):**
  - `autoclip_studio/manual_editing_plan.py`, `manual_assets.py`, `manual_ffmpeg_compiler.py`, `autoclip_studio/assets/manual_library/` (13 CC0-1.0 original graphics & SFX), `ui/manual_clipping/editing_review.py`, `docs/manual-clipping/capability_catalog.json`.
- **Phase 4 (AI Comedy Director & Final System Integration):**
  - `autoclip_studio/providers.py`: Non-breaking `AIProvider.complete_with_meta()` with Gemini/OpenAI token usage metadata, bounded JPEG vision payloads, and HTTP 400 plain-text JSON fallback.
  - `autoclip_studio/manual_ai_director/`:
    - `policies.py`: `PROMPT_VERSION = "4.0.0"`, `POLICY_VERSION = "4.0.0"`, intensity budgets (`subtle`/`balanced`/`energetic`), `DirectorPermissions`, `DirectorAnalysisState`, `export_ai_response_schema()`.
    - `prompts.py`: Versioned gaming comedy prompt with `<MEDIA_DATA>` prompt-injection isolation and repair prompts.
    - `context_builder.py`: Selected-range-only context, FFmpeg 8 kHz mono PCM + NumPy audio features, deterministic ID/EN asset shortlisting, explicit-consent `<= 480p` PyAV frame sampling, token/cost estimation.
    - `provider_adapter.py`: Conservative capability discovery, `LiveDirectorProvider` (reusing `SettingsStore` + `AIProvider`), and deterministic `MockDirectorProvider`.
    - `parser_validator.py`: Safe JSON parser (`<= 256 KiB`, depth `<= 12`) and Stage A semantic/security validator.
    - `compiler.py`: Deterministic Phase 3 `ManualEditingPlan` compiler with intensity budgets, flash safety, locked/manual protection, deduplication, partial regeneration, Stage B `validate_editing_plan()`, and non-destructive Phase 2 subtitle overrides.
    - `cache.py`: Bounded LRU cache (`CACHE_DIR/manual-director`, 100 files / 20 MiB, registered with `StorageService` under `"analysis"`).
    - `service.py`: Clip-boundary chunking, bounded repair, stale-snapshot detection, candidate Approve/Reject lifecycle.
  - `autoclip_studio/manual_files.py`: Schema v4 (`SUPPORTED_SCHEMA_VERSIONS = (1, 2, 3, 4)`) with offline reopening and zero credentials/frames stored.
  - `autoclip_studio/worker.py`, `manual_export.py`, `storage.py`, `ui/manual_clipping/editing.py`, `editing_review.py`, `workspace.py`: Review-First & Automatic Generate workflows, Queue/Export integration, and full cancellation hygiene.
  - `docs/manual-clipping/ai_director_response_schema.json` & `ai_director_examples.json`: Machine-readable response contract and validated examples.

## Verification commands

```powershell
.\.venv\Scripts\python.exe -m compileall -q main.py autoclip_studio tests/test_manual_ai_director.py tests/test_manual_ai_director_real_media.py tests/manual_clipping_phase4_ui_smoke.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_manual_ai_director.py tests/test_manual_editing_plan.py tests/test_manual_subtitles.py tests/test_manual_clipping.py tests/test_manual_media_export.py tests/test_storage.py tests/test_dependencies.py tests/test_provider_reliability.py tests/test_captions.py tests/test_caption_positioning.py tests/test_caption_sync.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_manual_effects_real_media.py tests/test_manual_ai_director_real_media.py
.\.venv\Scripts\python.exe -m tests.manual_clipping_phase4_ui_smoke
.\.venv\Scripts\python.exe -m pytest -q tests/test_project_workspace.py tests/test_queue_workspace.py tests/test_generated_clips_bulk.py
.\.venv\Scripts\python.exe -m tests.manual_clipping_native_smoke
.\.venv\Scripts\python.exe -m tests.integration_smoke
```

## Remaining Optional / Cross-Platform Checks

- **Apple Silicon macOS**: Run the verification commands above on macOS to verify AVFoundation playback, VideoToolbox export, MLX Whisper, macOS Keychain AI provider resolution, and macOS Light/Dark UI layout.
- **User-authorized live AI provider test**: Run Editing Setup → Generate AI Editing Plan against a configured Gemini / OpenAI / local compatible endpoint on real gaming footage to evaluate live semantic quality and latency.
- **Standalone packaging**: Run `packaging/build.py --standalone` (Windows) and `packaging/build_macos.py` (macOS) before cutting a release.
