# Status

- **Current phase** Phase 2, Gaming Subtitle, Speaker Identification & Expressive Typography Engine.
- **Current milestone** 2.10 stabilization and handover (complete on Windows).
- **Phase status** Phase 2 core implementation and real-media/real-Whisper/UI verification complete on Windows. Optional neural speaker diarization remains honestly reported as optional/uninstalled; native Apple Silicon validation remains blocked on this Windows host.
- **Completed**
  - Phase 0 workspace and Project two-tab integration.
  - Phase 1 media playback, timeline selection, persistence, lossless/precise cutting, Queue and Clips integration.
  - Phase 2 selected-range audio extraction and Whisper reuse (`manual_transcription.py`), 3-domain timing and subtitle contracts (`manual_subtitles.py`), modular manual/multi-track/optional-ONNX speaker system (`manual_speakers.py`), expressive gaming presets/layout/animations/ASS & exact-frame preview renderer (`manual_subtitle_renderer.py`), connected Editing Setup & Subtitle Review UI (`editing.py`, `subtitle_review.py`, `workspace.py`), subtitle-aware export & Queue integration (`manual_export.py`, `worker.py`, `gui.py`), schema v2 persistence with v1 compatibility (`manual_files.py`), bounded cache registered in `StorageService`, and optional diarization status in `dependencies.py`.
- **Last verified checkpoint**
  - `tests/test_manual_subtitles.py`: 9/9 passed.
  - `tests/test_manual_subtitles_real_media.py`: 3/3 passed (real Purfview CUDA Whisper `small` on 65s fixture processing only 30.0s selected audio; multi-track simultaneous 2-speaker transcription & rendered pixel verification; portrait/presets/Queue/lossless sidecar/cancellation).
  - `tests/manual_clipping_phase2_ui_smoke.py`: passed (Dark/Light/Narrow captures, exact FFmpeg/libass preview, zero global font mutation).
  - `tests/integration_smoke.py`: passed (NVENC AI Auto Clipping render).
  - `tests/manual_clipping_native_smoke.py`: passed (Phase 1 full native smoke).
  - Focused regression suite + `compileall`: passed.
- **Outstanding / Platform & Optional Gaps**
  - Native Apple Silicon verification (MLX Whisper, AVFoundation playback, VideoToolbox export).
  - Optional neural diarization model download/runtime verification (no pre-installed ONNX diarization weights on this host; manual and multi-track speaker identification are fully verified).
  - Representative 18-minute / 1.8 GB 1080p60 physical gameplay file benchmark (not present in repository).

## Next action

Do not begin Phase 3 until separately authorized. When Phase 3 (Effects, Transitions, and Asset Engine) is authorized, consume `ManualProject.subtitles.events`, `SpeakerProfile`, `WordTiming`, `EmphasisSpan`, `annotations`, and `map_events_to_composition(..., transition_overlaps_ms=...)` from `autoclip_studio/manual_subtitles.py` without redesigning Phase 1 or Phase 2 contracts. On an Apple Silicon host, run `tests/manual_clipping_native_smoke.py` and `tests/test_manual_subtitles_real_media.py` to verify MLX Whisper and VideoToolbox.
