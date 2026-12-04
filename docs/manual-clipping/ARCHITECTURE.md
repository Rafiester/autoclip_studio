# Architecture

Project keeps the native AI Auto Clipping and Manual Clipping tabs. The Manual workspace is created on first use. It owns one project, the Qt playback adapter, a timeline canvas, and separate single-flight tasks for metadata, frame inspection, thumbnails and waveform. Closing MainWindow cancels those tasks and waits for them through the existing background-job shutdown gate.

| Module | Responsibility |
| --- | --- |
| manual_project.py | Source and audio metadata, immutable ranges, selection history, settings and hard-cut composition mapping. |
| manual_media.py | Managed FFprobe metadata and bounded PyAV frame decoding. Streams optional audio analysis into a fixed-size envelope. |
| manual_files.py | Versioned JSON, validation and atomic file replacement. |
| manual_export.py | Source identity check, output validation, range extraction, FFmpeg concat and publication of verified files. |
| ui/manual_clipping | Existing workspace and Qt backend with frame inspection, timeline media cache, local project controls and Clean Cut settings. |
| gui.py, worker.py and database.py | Saved manual options pass through the existing dispatcher and PipelineWorker. Verified video paths and job completion are published in the existing database transaction. |
| ui/queue_workspace.py and ui/clips_workspace.py | Manual export stages and unscored media use the existing Queue and Clips actions. |
| manual_subtitles.py | Phase 2 transcript/event/speaker data contracts, 3-domain integer-ms mapping, segmentation, validation, undo/redo, and SRT import/export. |
| manual_transcription.py | Selected-range FFmpeg audio extraction, context padding, reuse of existing Whisper adapters (`transcription.py` / `speech_engine.py`), and bounded LRU cache (`manual-transcripts`). |
| manual_speakers.py | Modular speaker identification (manual, multi-track isolated voices, optional ONNX/sherpa/pyannote probe integrated with `dependencies.py`). |
| manual_subtitle_renderer.py | Manual-only gaming presets (`Clean`, `Gaming Comedy`, `Gaming Minimal`, `Custom`), font resolution, 8-lane multi-speaker layout, 8 libass animations, ASS compiler, and accurate single-frame preview. |
| ui/manual_clipping/subtitle_review.py | Internal stacked Subtitle Review step inside `ManualClippingWorkspace` (no third Project tab): interactive + exact FFmpeg/libass preview, caption event table/inspector, and speaker management. |

The existing ProcessManager continues owning subprocess trees and cancellation. Subtitle-disabled Manual exports bypass transcription and preserve Phase 1 stream copy; subtitle-enabled Manual exports reuse existing Whisper adapters and models on selected ranges only. There is one application Queue. Manual exports reuse the existing encoder probes and preserve the independent AI Auto Clipping and podcast subtitle pipelines.
