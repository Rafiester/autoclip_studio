# Known Limitations & Platform Gaps (Phases 0–4)

This document records verified boundaries, platform gaps, and intentional non-goals at the completion of Phase 4.

## Platform & Hardware Verification Gaps

1. **Native macOS Apple Silicon verification — BLOCKED on Windows host**:
   - All Phase 0–4 runtime tests were executed on Windows 11 x86-64 (Python 3.12.16, PySide6 6.8.3, bundled FFmpeg 9.1, RTX 3050 6GB).
   - Native Apple Silicon verification (AVFoundation playback, VideoToolbox encoding, MLX Whisper selected-range transcription, macOS Keychain AI provider resolution, and macOS Light/Dark UI visual comparison) must be run on Apple Silicon hardware.
2. **Live External AI Provider Semantic Test — NOT RUN**:
   - Automated Phase 4 verification used `MockDirectorProvider` and unit-tested `AIProvider.complete_with_meta()` HTTP payload/metadata/fallback behavior without invoking paid external APIs.
   - Real-world comedic quality, latency, and JSON compliance of live Gemini / OpenAI / local OpenAI-compatible models should be evaluated by the user with their own authorized API key/endpoint.
3. **Physical 18-minute / 1.8 GB 1080p60 gameplay file benchmark — NOT RUN**:
   - No 1.8 GB physical gameplay recording exists in the repository. Long-duration timeline handling used a synthetic 1:00:10 H.264 fixture, and all Phase 2–4 operations (selected-range extraction, audio features, frame sampling, short previews, export) are architected to process only selected clip ranges rather than decoding full source files.
4. **Fresh PyInstaller OneDir / macOS `.app` packaging build — NOT RUN**:
   - `packaging/AutoClipStudio.spec` already bundles the `autoclip_studio` package tree (including `manual_ai_director`) and `autoclip_studio/assets` (including `manual_library/` and OFL Poppins fonts), and Phase 4 added zero new third-party dependencies. A fresh standalone build should still be smoke-tested before release.
5. **Optional Phase 2 Neural Speaker Diarization — NOT RUN**:
   - No ONNX speaker-embedding model is pre-installed on this host. Manual speaker assignment and multi-track isolated audio speaker assignment are fully verified; optional neural diarization reports unavailability honestly and falls back gracefully.
6. **Pre-existing Environment Notes (unchanged from baseline)**:
   - `tools\uv.exe pip check` reports duplicate distribution metadata for PySide6/Shiboken/yt-dlp inherited from the pre-existing `.venv`.
   - `tests/test_ui_theme.py` has a pre-existing module-order splash font sensitivity when run as a whole module (passes standalone) and forced offscreen Qt mode on Windows hits a pre-existing `vector_text._glyph_outline` crash (native Qt is the supported backend).

## Intentional Scope Boundaries (Not Implemented)

- Not a full nonlinear video editor (no arbitrary multi-track keyframe timeline or node compositor).
- No OCR, YOLO, game telemetry hooks, or automatic full-video highlight/kill detection in Manual Clipping.
- No generative AI image/video/audio creation or MMAudio synthesis (uses bundled CC0-1.0 assets + user local Asset Library only).
- No LangChain, CrewAI, AutoGen, or vector databases.
- Existing AI Auto Clipping workflow and podcast captions (`captions.py`) remain independent and untouched.
