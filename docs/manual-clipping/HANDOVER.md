# Handover

Read `STATUS.md`, `PHASE_2.md`, `SUBTITLE_PIPELINE.md`, `SPEAKER_IDENTIFICATION.md`, `SUBTITLE_PRESETS.md`, `CONTRACTS.md`, `TEST_RESULTS.md`, and `PERFORMANCE.md`, inspect Git state and actual source, and continue from the verified Phase 2 checkpoint. Preserve Phase 0, Phase 1, and Phase 2 behavior. Phase 3 requires separate authorization.

## Implementation map

- `autoclip_studio/manual_project.py`: Millisecond selection, extended `AudioTrack` metadata (`language`, `default`, `start_us`, `display_label()`), Phase 2 `SubtitleSettings`, hard-cut composition mapping, and `ManualProject.subtitles` (`ManualSubtitleState`).
- `autoclip_studio/manual_subtitles.py`: Authoritative Phase 2 contracts (`WordTiming`, `TranscriptSegment`, `ClipTranscriptRecord`, `SpeakerProfile`, `EmphasisSpan`, `SubtitlePositionOverride`, `SubtitleEvent`, `ComposedSubtitleEvent`, `ManualSubtitleState`, `SubtitleHistory`), 3-domain timestamp mapping (with Phase 3 `transition_overlaps_ms` hook), half-open boundary clipping, language-aware phrase segmentation, non-destructive caption editing, speaker management, validation, and SRT import/export.
- `autoclip_studio/manual_transcription.py`: Selected-range FFmpeg seek audio extraction (`16 kHz mono WAV` in bounded `TemporaryDirectory`), configurable context padding, reuse of `transcription.transcribe` / `speech_engine`, and `ManualTranscriptCache` (`CACHE_DIR/manual-transcripts`, max 200 entries / 50 MiB LRU, registered in `storage.py`).
- `autoclip_studio/manual_speakers.py`: Modular speaker identification (`manual`, `tracks` multi-track isolated voices, optional `auto` ONNX/sherpa/pyannote probe with honest Dependency Manager status in `dependencies.py` and safe fallback).
- `autoclip_studio/manual_subtitle_renderer.py`: Manual-only presets (`Clean`, `Gaming Comedy`, `Gaming Minimal`, `Custom`), bundled OFL Poppins + system display font resolver with fallback disclosure, 8-lane multi-speaker collision-avoiding layout, 8 verified libass animations, safe ASS escaping, two-layer glow + colored outline + shadow ASS compiler, and `render_accurate_subtitle_frame()`.
- `autoclip_studio/manual_files.py`: `SCHEMA_VERSION = 2` (accepting `version in (1, 2)` for seamless Phase 1 project loading with `subtitles.enabled = False`).
- `autoclip_studio/manual_export.py`, `worker.py`, `gui.py`: Subtitle-aware Individual, Combined, and Both export (`burn_in`, `external_srt`, `external_ass`, `burn_in_and_files`), lossless incompatibility guard for burn-in, zero double re-encoding in Combined/Both, and untouched Phase 1 fast path when subtitles are disabled.
- `autoclip_studio/ui/manual_clipping/editing.py`, `subtitle_review.py`, `workspace.py`: Connected Editing Setup subtitle section + internal Subtitle Review stacked workspace (no third Project tab; zero global typography mutation).
- `autoclip_studio/speech_engine.py`, `transcription.py`: Added optional `SpeechSettings.initial_prompt` (default `""`) for optional local gaming vocabulary without altering AI Auto Clipping behavior.
- `autoclip_studio/manual_media.py`: Extracts audio stream `language`, `default`, `start_us`, and non-generic MP4 `handler_name` alongside `tags.title`.

## Verification commands

```powershell
.\.venv\Scripts\python.exe -m pytest -v tests/test_manual_subtitles.py
.\.venv\Scripts\python.exe -m pytest -v -s tests/test_manual_subtitles_real_media.py
.\.venv\Scripts\python.exe -m tests.manual_clipping_phase2_ui_smoke
.\.venv\Scripts\python.exe -m tests.manual_clipping_native_smoke
.\.venv\Scripts\python.exe -m tests.integration_smoke
```

## Known limitations & platform gaps

- **Optional automatic diarization**: No neural diarization ONNX model is pre-installed on this Windows host; `auto` mode reports unavailability honestly and falls back to ordinary subtitles without failing. Manual and multi-track speaker identification are fully functional and verified.
- **Overlapping speech on mixed audio**: Single-track Whisper transcription may omit or merge simultaneous voices; isolated participant audio tracks are recommended for reliable simultaneous multi-speaker captions.
- **Cross-platform gap**: Verified on Windows only (Python 3.12.16, PySide6 6.8.3, RTX 3050 6GB Purfview XXL CUDA + NVENC + CPU). Apple Silicon MLX Whisper, AVFoundation, and VideoToolbox must be verified on macOS hardware.
- **Large physical file benchmark**: A 1.8 GB / 18-minute 1080p60 physical gameplay file was unavailable in the workspace; selected-range scaling was verified on a 65-second real-speech fixture (30.0s processed out of 65.0s).

## Instructions for next model (Phase 3)

Do not redesign Phase 1 or Phase 2 modules. Start Phase 3 (when authorized) by reading `CONTRACTS.md` and extending `manual_export.py` and `EditingSettings` with transition/effect transforms that pass actual overlap durations into `map_events_to_composition(project, transition_overlaps_ms=...)` so captions remap cleanly without re-running Whisper.
