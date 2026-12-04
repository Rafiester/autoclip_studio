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
