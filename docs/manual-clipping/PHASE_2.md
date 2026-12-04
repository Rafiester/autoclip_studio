# Phase 2 implementation — Gaming Subtitle, Speaker Identification & Expressive Typography Engine

Phase 2 extends the Manual Clipping workflow with selected-range transcription, multi-track and manual speaker identification, expressive gaming-oriented captions, a Subtitle Review workspace, and subtitle-aware export integration.

## Milestones

| Milestone | Status | Outcome |
| --- | --- | --- |
| 2.1 Handover & baseline | Done | Verified Phase 0/1 docs, baseline tests (21/21 pass), existing Purfview XXL CUDA / Python Faster-Whisper / FFmpeg libass inventory. |
| 2.2 Selected-range transcription | Done | `manual_transcription.py` extracts only selected ranges + configurable context padding via FFmpeg seek into bounded temp WAVs; reuses existing Whisper adapters and models (`small`, `large-v2`, `large-v3`); exposes neutral/metadata-rich audio track discovery (`title` + custom MP4 `handler_name`, language, codec, channels, default, offset). |
| 2.3 Transcript & subtitle models | Done | `manual_subtitles.py` separates raw `ClipTranscriptRecord` from editable `SubtitleEvent`, implements 3-domain integer-ms mapping, half-open boundary clipping, 4 density segmentation modes, bounded LRU cache (`CACHE_DIR/manual-transcripts`, registered in `StorageService`), and SRT import/export. |
| 2.4 Speaker management | Done | `manual_speakers.py` + `manual_subtitles.py` provide stable speaker IDs, deterministic 7-color palette, manual CRUD/merge (preserving all events), multi-track isolated voice identification, and honest optional ONNX/sherpa/pyannote diarization probing integrated into Dependency Manager. |
| 2.5 Gaming subtitle styling | Done | `manual_subtitle_renderer.py` implements `Clean`, `Gaming Comedy`, `Gaming Minimal`, and `Custom` presets scoped strictly to Manual Clipping, bundled OFL Poppins + system display font resolution with fallback disclosure, thick colored outlines, matching glow layer, shadow, and 8-lane multi-speaker collision avoidance across landscape/portrait/square resolutions. |
| 2.6 Caption animation | Done | Verified libass animations: `None`, `Fade`, `Pop-In`, `Bounce`, `Progressive Reveal`, `Word Highlight`, `Emphasis Punch`, `Text Shake` (caption-only), plus structured `EmphasisSpan` styling and safe fallbacks when word timestamps are unavailable. |
| 2.7 Subtitle Review UI | Done | Internal stacked step `ui/manual_clipping/subtitle_review.py` + connected `editing.py`: interactive preview canvas + debounced/on-demand pixel-exact single-frame FFmpeg/libass preview, 3-domain timecode display, caption table, inspector, undo/redo, speaker manager, SRT/ASS import/export, and full state retention across navigation. |
| 2.8 Export integration | Done | `manual_export.py`, `worker.py`, and `gui.py` support `burn_in`, `external_srt`, `external_ass`, and `burn_in_and_files` across Individual, Combined, and Both modes; lossless guard rejects burn-in + Stream Copy while allowing external SRT/ASS + Lossless; subtitle-disabled path preserves Phase 1 lossless export untouched. |
| 2.9 Persistence & lifecycle | Done | `manual_files.py` bumped to `SCHEMA_VERSION = 2` while loading Phase 1 `version = 1` files cleanly (`subtitles.enabled = False`); verified round-trip persistence, corrupt/missing cache resilience, cancellation cleanup, and bounded temp WAV disposal. |
| 2.10 Stabilization & handover | Done | Verified with 9 contract unit tests, 3 real-media/real-Whisper/rendered-pixel tests, native Windows UI smoke (Dark/Light/Narrow + zero global font mutation), AI `integration_smoke`, Phase 1 `manual_clipping_native_smoke`, and focused regression suite. |

## Windows visual captures

### Rendered video frames (actual FFmpeg/libass output)

- [Gaming Comedy combined export (dark + light background)](screenshots/phase-2/render-gaming-comedy-combined.png)
- [Exact single-frame FFmpeg/libass preview](screenshots/phase-2/preview-exact-frame.png)
- [Simultaneous multi-speaker isolated tracks (Cyan + Green lanes)](screenshots/phase-2/render-multispeaker-simultaneous.png)
- [Portrait 9:16 Gaming Comedy with Emphasis Span](screenshots/phase-2/render-portrait-gaming-comedy.png)
- [Clean preset](screenshots/phase-2/render-preset-clean.png)
- [Gaming Minimal preset](screenshots/phase-2/render-preset-gaming-minimal.png)

### Native Windows desktop UI captures

- [Dark Editing Setup with Automatic Subtitles](screenshots/phase-2/ui-dark-editing-subtitles.png)
- [Dark Subtitle Review (exact FFmpeg/libass frame)](screenshots/phase-2/ui-dark-subtitle-review-exact.png)
- [Light Subtitle Review](screenshots/phase-2/ui-light-subtitle-review.png)
- [Narrow Light Subtitle Review](screenshots/phase-2/ui-light-subtitle-review-narrow.png)

See [SUBTITLE_PIPELINE.md](SUBTITLE_PIPELINE.md), [SPEAKER_IDENTIFICATION.md](SPEAKER_IDENTIFICATION.md), [SUBTITLE_PRESETS.md](SUBTITLE_PRESETS.md), [CONTRACTS.md](CONTRACTS.md), [TEST_RESULTS.md](TEST_RESULTS.md), and [PERFORMANCE.md](PERFORMANCE.md).
