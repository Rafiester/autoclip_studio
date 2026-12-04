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
