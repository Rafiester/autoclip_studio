# Phase 1 performance

## Method

Windows source runtime, Python 3.12.16, PySide6 6.8.3, PyAV 15.1.0 and bundled FFmpeg 9.1. The elapsed times below use local synthetic fixtures and wall time. The first probe and repeat probe share OS file cache conditions. No cold disk-cache comparison was run. Staging sizes are samples at verification and publication boundaries, excluding process scratch and metadata buffers.

| Workload | Observation |
| --- | --- |
| 21 s, 160×96 at 24 fps, two AAC tracks, Unicode path, 395,657 bytes | Three metadata probes took 45, 45 and 36 ms. |
| Three ranges totaling 10 s, Precise CPU | Individual 0.615 s, Combined 0.745 s, Both 0.746 s. Sampled staging was 495,122 bytes for Individual and 986,490 bytes for Combined and Both. Both reused the same segment encodes. |
| Two aligned ranges, 4 s selected, stream copy | Combined in 0.470 s. Output duration was 4.263 s. |
| 1 fps, 1:00:10 H.264 synthetic source, 64×64, 101,082 bytes | Playback became ready in 0.281 s and sought near 59:59. This exercises the duration and viewport calculations, with a much smaller payload than gameplay media. |
| Native desktop, 20 tab round trips after opening an 8 s fixture | Process RSS increased by 1.88 MiB and the thread count was 75 before and after in one short sample. The same player was retained. This does not establish long-run memory behavior. |

Import does not enumerate video frames. The only complete-media pass is optional audio waveform analysis, performed by FFmpeg and reduced to at most 2,400 bins. Thumbnails are bounded in memory. Export staging scales with selected ranges, with a second copy of the selected encoded data during combined assembly. The 18-minute, 1.8 GB, 1080p60 target was unavailable, so its startup, I/O and memory characteristics are unmeasured.


## Phase 2 performance (measured on Windows RTX 3050 6GB + Purfview Faster-Whisper-XXL)

Method: Windows source runtime, Python 3.12.16, PySide6 6.8.3, bundled FFmpeg 9.1, NVIDIA GeForce RTX 3050 6GB Laptop GPU (~5.9 GiB free), Purfview Faster-Whisper-XXL 1.1.1 (`small` model). Synthetic speech generated via Windows System.Speech TTS (`David` and `Zira`).

| Workload | Measured observation |
| --- | --- |
| 65.0 s 1280×720 source, 3 non-contiguous 8 s clips (24 s selected + 1 s context padding = 30.0 s processed) | Audio extraction: **0.208 s**; Cold real Whisper `small` transcription (3 windows): **20.941 s** (RTF **0.698**, includes 3 subprocess startups of Purfview XXL); Segmentation: **< 0.001 s**. Only **30.0 s / 65.0 s (46%)** of source audio was decoded/transcribed. |
| Warm cache hit after style/animation change (`ManualTranscriptCache`) | **0.005 s** (vs 21.158 s cold), **0 ms** audio extracted/transcribed, 3/3 cache hits. |
| Accurate single-frame FFmpeg/libass preview (`render_accurate_subtitle_frame`) | **0.093–0.100 s** for 1280×720 exact burned-in PNG. |
| Both export (3 individual + 1 combined + 8 SRT/ASS sidecars) with Gaming Comedy burned-in subtitles | **2.741 s** total wall time (single encode pass per clip + stream-copy concat). |
| Temporary audio disk footprint | ~32 KB/s 16 kHz mono WAV (~320 KB per 10 s clip window; ~5.3 MB for 2m45s), deleted immediately after each range finishes. |
| Optional diarization overhead when disabled | **0 ms** (never loaded at startup or during standard transcription). |
| 18-minute / 1.8 GB 1080p60 physical gameplay file | **UNMEASURED** (no physical 1.8 GB file in repository; selected-range extraction cost scales linearly with selected window count and duration via FFmpeg input seek). |


## Phase 3 performance (measured on Windows, FFmpeg 9.1, CPU libx264)

Method: Windows source runtime, Python 3.12.16, PySide6 6.8.3, PyAV 15.1.0, bundled FFmpeg 9.1. Synthetic 3-clip 960×540 @ 24 fps H.264/AAC fixture (1-second GOP, Clip A 5 s + Clip B 6 s + Clip C 4 s = 15 s total), CPU `libx264` (`medium`, `crf=18`) for deterministic cross-machine comparability, measured in `tests/test_manual_effects_real_media.py`.

| Configuration / Operation | Measured wall time | Notes |
| --- | --- | --- |
| Plan validation (`validate_editing_plan`) | **0.10 ms** | Schema, bounds, conflicts, budgets, assets, and cached FFmpeg filter capabilities. |
| Short effect preview — cold (`render_clip_event_preview`, 1.8 s @ ≤720p) | **0.122 s** | Exact FFmpeg effect compiler into bounded `manual-effect-previews` LRU cache. |
| Short effect preview — warm cache hit | **0.49 ms** | Zero FFmpeg invocation on repeat inspection. |
| Config A — Clean Cut Lossless stream copy (Combined, 15 s) | **0.551 s** | Phase 1 fast path preserved untouched (`-c copy`). |
| Config F — Audio-only SFX + Lossless video stream copy (Combined, 15 s) | **0.619 s** | `-c:v copy` with `amix=normalize=0,alimiter=0.95` AAC mix (+12% vs pure stream copy, 2× faster than video re-encode). |
| Config B — Precise H.264 re-encode (Combined, 15 s, no FX) | **1.249 s** | Baseline precise encode + stream-copy concat. |
| Config D — Camera FX (`punch_zoom` + `screen_shake`, Combined, 15 s) | **1.344 s** | Dynamic `scale(..., eval=frame)` + overscan crop + `setsar=1`. |
| Config C — Color FX (`grayscale` + `red_rage`, Combined, 15 s) | **1.945 s** | `hue`, `colorchannelmixer`, `eq`, `vignette`, stream-copy concat with untouched Clip C. |
| Config E — Multi-transition + Overlay + SFX (`crossfade` 500 ms + `slide_left` 300 ms + reaction PNG + SFX, Combined) | **1.948 s** | `xfade` + `acrossfade` + overlay + SFX mixing. |
| Cache bounds | **60 files / 120 MiB** (`manual-effect-previews`), **200 files** (`manual-asset-thumbs`) | Registered under `StorageService` `"temporary"` category. |
| 18-minute / 1.8 GB 1080p60 physical gameplay file | **UNMEASURED** | Not present in repository; Phase 3 only processes selected clip ranges and short preview windows (`<= 8 s`). |


## Phase 4 performance (measured on Windows, FFmpeg 9.1, CPU libx264, MockDirectorProvider)

Method: Windows source runtime, Python 3.12.16, PySide6 6.8.3, PyAV 15.1.0, NumPy, bundled FFmpeg 9.1. Synthetic 3-clip 960×540 @ 24 fps H.264/AAC gaming comedy fixture (Clip A 5 s + Clip B 5 s loud punchline + Clip C 5 s quiet fail = 15 s selected from 18 s source), measured in `tests/test_manual_ai_director_real_media.py` using `MockDirectorProvider` (excludes external network/LLM latency).

| Workload / Stage | Measured wall time | Notes |
| --- | --- | --- |
| Selected-range context build + FFmpeg/NumPy audio features (`build_director_context`) | **81.9 ms** | Streams 8 kHz mono PCM from selected ranges only (never decodes full video); computes RMS/peak/pause/speech-rate summaries. |
| Director cold orchestration + two-stage validation + compilation (`MockDirectorProvider`) | **5.70 ms** | Includes prompt build, safe JSON parse, Stage A validation, budget enforcement, Stage B `validate_editing_plan`, and disk cache write (`manual-director`). |
| Director warm cache hit (`DirectorAnalysisCache`) | **9.55 ms** | Zero provider calls on identical input snapshot; includes disk JSON read + re-compilation/validation. |
| Visual Context mode bounded frame sampling + orchestration (`<= 480p` PyAV JPEG) | **0.191 s** | Extracts bounded candidate frames strictly from selected ranges on approved consent; never persists frames. |
| End-to-end AI Text-Analysis Automatic Generate + `PipelineWorker` Both export (3 clips + combined 14.583 s w/ zoom, overlay, grayscale, `fade_black`, SFX, gaming subtitles) | **1.361 s** | Reuses Phase 3 deterministic FFmpeg compiler + SQLite Generated Clips publication (4 MP4 outputs). |
| AI `no_edits` plan + `LOSSLESS` stream-copy export | **0.630 s** | Preserves Phase 1 `"Stream copy"` fast path with zero re-encoding. |
| Cache bounds (`manual-director`) | **100 files / 20 MiB** LRU | Registered with `StorageService` under `"analysis"` category; stores zero credentials or raw frames. |
| Live external LLM latency & 1.8 GB physical gameplay file | **UNMEASURED** | Live paid API calls not run without user authorization; no physical 1.8 GB file in repository. |
