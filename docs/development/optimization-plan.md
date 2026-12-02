# AutoClip Studio optimization audit

November 25, 2026

Keep the existing PySide6 application, sequential job queue, and native Windows source and OneDir workflows. Preserve local and YouTube import, optional AI providers and no-key scoring, Whisper word timestamps, face tracking, caption templates, clip preview, MP4 output, and existing project data. Apply the work in small changes with the CPU paths available throughout.

## December 1 OpenReel P0 follow-through

| Phase | Status |
| --- | --- |
| P0-A Frame Picker | Background decoder, coalescing and exact displayed-image handoff verified on Windows. The final-paint p95 target showed fixture-dependent results. |
| P0-B Source metadata and render progress | Verified once-per-job source probing for the test fixture, monotonic encode callbacks, old-output preservation on cancellation and byte-identical validated exports. |
| P0-C Caption quality | Verified diagnostics-only integration. All 12 templates produced byte-identical ASS with the callback enabled. |
| P0-D Gallery and queue refresh | Profiling complete. Any changed-card/row implementation needs approval. |
| P1 Manual editing, P2 advanced editing, P3 meme editing | Future backlog. |

See the [OpenReel P0 optimization report](../research/OPENREEL_P0_OPTIMIZATION_REPORT.md) for the benchmark scripts, validation results, open issues and rollback boundaries.

## Baseline from this checkout

- All 8 unit tests passed on Windows with Python 3.12.16 and PySide6 6.8.3.
- The media smoke test produced a valid 6.30-second MP4 with tracking and burned-in ASS captions on the RTX 3050 Laptop GPU through FFmpeg 9.1. The same fixture passed through libx264 when the NVENC capability check was forced off for that run. These two small runs establish functionality. A timing comparison needs representative fixtures and repeated runs.
- The bundled FFmpeg advertises NVENC, AMF, and QSV. NVENC was exercised. CTranslate2 4.9.1 reported CUDA float16 support. Actual CUDA transcription, AMF/QSV rendering, and recovery from an NVENC runtime failure remain unverified.
- All six pages constructed in Qt offscreen mode at a 1.5 scale factor. At a 1,000 × 680 window size, the Dashboard reported a 1,657-pixel minimum width hint for a 780-pixel content area. The source contains a long, non-wrapping Dashboard label. Native Windows visual and assistive-technology checks, full speech transcription, live provider and YouTube calls, and the packaged application remain outside this baseline.
- Local reproduction confirmed that a valid top-level provider JSON array raises `AttributeError`, and that two distinct accepted YouTube `/live/` links both resolve to the same generic download basename. No downloads were made for that check.

## P0 · Establish the Windows performance baseline

Use a short local speech fixture and representative long 1080p sources with dense speech, multiple excerpts, captions and face tracking. Include vertical or rotated footage, a variable-frame-rate input, video without audio, and paths with spaces and non-ASCII characters in the regression fixtures. Run repeatable cold and warm scenarios with fixed settings. Record stage wall times, application and child-process peak working sets, CPU and GPU utilization, VRAM, temporary disk growth, output size and cancellation latency. Report the median and range and distinguish a warm model from a transcript-cache hit. Use `cProfile` or `tracemalloc` for suspected Python costs and native process metrics for FFmpeg, OpenCV, and Whisper. Record tool versions and the selected runtime paths.

## P1 · Protect results and make cancellation predictable

| Area | Evidence and proposed change | Acceptance check |
| --- | --- | --- |
| Cancellation and shutdown | [Pipeline](../../autoclip_studio/pipeline.py) checks cancellation around major stages, and [provider analysis](../../autoclip_studio/highlights.py) makes synchronous requests without a cancellation check between chunks. [Gemini upload and polling](../../autoclip_studio/providers.py) also run synchronously. Pass cooperative cancellation through chunk processing and polling, make polling waits interruptible, and bound in-flight work while preserving long-upload support and remote-file cleanup. Add a clear cancelling state and keep Windows Job Object process cleanup. Measure shutdown during local inference as well. | Cancel during download, local transcription, mocked upload or polling, tracking, and FFmpeg. Verify terminal status, responsive UI, and owned-process cleanup. |
| Cache identity | [Downloads](../../autoclip_studio/media.py) share a fallback basename for accepted URLs without a parsed video ID. A cache-disabled import still targets the shared downloads location. [Transcripts](../../autoclip_studio/transcription.py) key on file identity and model but omit requested language. Use distinct, stable source identities and version the transcript key with result-affecting options. Keep valid legacy hits where their provenance is known and isolate job-owned downloads. | Different URLs or requested languages cannot reuse one another's media or transcripts. Existing settings and exports continue to open. |
| Partial jobs and parser inputs | [Rendering](../../autoclip_studio/rendering.py) writes to the final MP4 path before validation, and [pipeline cleanup](../../autoclip_studio/pipeline.py) runs only on success. Stage each clip, validate it, then publish it while preserving completed clips from prior steps. Write manifests atomically and define cleanup for incomplete job artifacts. Normalize supported object and array responses before [parsing highlights](../../autoclip_studio/highlights.py) and skip malformed entries safely. | Simulate failed render, failed validation, cancellation and a retry. Check that valid clips remain usable, partial files are absent from final output, and valid object/array responses produce equivalent highlights. |

## P1 · Fix desktop layout and feedback

- Wrap long Dashboard and status copy and make the sidebar and preview layout fit a smaller work area. Keep generation, provider settings and queue cancellation reachable across supported window sizes. Verify on a native Windows display at 100%, 125% and 150% scaling. Qt measures widget geometry in device-independent pixels. [Qt high-DPI documentation](https://doc.qt.io/qt-6/highdpi.html)
- Add visible keyboard focus for custom-styled controls, names or label associations for source and clip fields, and a readable numeric progress indicator. The current stylesheet makes progress-bar text transparent, and the calculated white-on-purple primary hover contrast is about 3.87:1. Check the updated states with Tab, Shift+Tab, Enter, Windows Narrator and contrast measurements. [GUI](../../autoclip_studio/gui.py) · [Qt stylesheet](../../autoclip_studio/ui/style.py)
- Keep generated-clips selection and preview stable across history refreshes. Show playback errors and use a dedicated cancellation status. Prevent overlapping provider operations from overwriting newer form state and refresh only the data affected by a completed action. Check navigation, existing clip playback, invalid input, missing files, provider errors, and cancellation. [GUI refresh and preview](../../autoclip_studio/gui.py) · [Provider utility threads](../../autoclip_studio/gui.py)

## P2 · Reduce FFmpeg and face-tracking work

- Probe immutable source metadata once per job and reuse it in each clip render. Retain result validation for every export. Compare the OpenCV seek-per-sample path with forward decoding or grouped seeks on representative GOP lengths and formats. Reuse the cascade where practical and guarantee capture release on errors and cancellation. Check sampled timestamps and crop trajectories before adopting a new strategy. [Rendering](../../autoclip_studio/rendering.py) · [Tracking](../../autoclip_studio/tracking.py)
- Use FFmpeg's structured progress output and throttle UI updates. Keep a bounded error tail for verbose subprocesses while preserving full machine-readable output for commands such as ffprobe. Measure the CPU impact of Lanczos and x264 presets at matched visual quality and file size before changing defaults. Verify crop motion, subtitle placement and timing, dimensions, aspect ratio, duration, A/V sync, and playback. [Process capture](../../autoclip_studio/process.py) · [FFmpeg documentation](https://ffmpeg.org/ffmpeg.html)
- Replace the process-wide encoder-list check with a runtime smoke probe scoped to the FFmpeg executable and device configuration. Cache capability failures for the relevant session or job so one unavailable backend does not cost a retry on every clip. Keep fallback for individual encode failures. NVENC currently accelerates encoding while crop, Lanczos scaling and ASS rendering use software filters. Benchmark any hardware-decoding experiment with the full filter chain and account for GPU-to-CPU transfers. Evaluate AMF or QSV only on supported hardware and with output parity and demonstrated benefit. [NVENC selection](../../autoclip_studio/rendering.py) · [FFmpeg hardware acceleration documentation](https://ffmpeg.org/ffmpeg.html#Advanced-Video-options)

## P2 · Optimize Python and resource lifetime where profiling supports it

- First profile model construction, audio decoding and inference separately. If repeat-job model loads matter, compare one bounded warm model with the current per-job load and measure idle RAM/VRAM cost. Benchmark thread counts and optional batching against the current transcription settings on CPU and CUDA. Preserve word timings, language handling, transcription quality and CPU fallback. [Transcription](../../autoclip_studio/transcription.py) · [Faster-Whisper upstream documentation](https://github.com/SYSTRAN/faster-whisper/tree/v1.2.1)
- Remove the per-anchor tail slice in local highlight scoring. If long transcripts show measurable cost, index timestamp ranges for provider chunks and per-clip captions. Check identical candidate ranking, tie ordering, overlap handling and ASS output on fixed fixtures. [Highlight scoring](../../autoclip_studio/highlights.py) · [Caption generation](../../autoclip_studio/captions.py)
- Close SQLite connections explicitly after their transactions. Profile the limited history queries and table rebuilds before adding indexes or a Qt item model. Dashboard counts currently reflect the 100-project and 200-clip query limits. Use separate counts if the metrics represent totals. Measure cache growth and failed-job residue and establish retention for job-owned data while preserving media exports, model assets and valid shared caches. [Database](../../autoclip_studio/database.py) · [Dashboard refresh](../../autoclip_studio/gui.py)

## P3 · Harden the native build and maintain the code incrementally

- Make source setup and packaging reproducible by recording and verifying the supported FFmpeg build and aligning or documenting the scope of the distinct yt-dlp versions used by source and packaged launchers. Exercise both paths with the same fixtures. Before touching forced exit in the packaged application, reproduce the documented Windows DLL shutdown issue and measure startup, clean exit, and installer footprint. [Setup script](../../scripts/setup.py) · [Build script](../../packaging/build.py) · [Application entry point](../../main.py)
- Keep behavior changes small and give new regression coverage to the failure cases above. Separate GUI construction from job or provider state only as needed to make the affected behavior testable. Verify the completed changes from a source checkout and a native Windows OneDir build, including on a system without a working NVIDIA encoder. Use controlled provider substitutes for automated tests and record which live-provider paths were exercised.

## Implementation and verification

- Implemented cooperative cancellation around provider analysis, upload reads and polling. Active sockets and native inference can still wait for the underlying call to return. Added separate download and transcript cache identities, job-scoped uncached downloads, validated clip publication, atomic manifest writes, and job artifact cleanup.
- Reduced the desktop minimum window to 760 × 560 and improved keyboard focus, progress display, and clip selection. All six pages fit the minimum width in Qt offscreen tests at 100%, 125%, and 150% scale. The native OneDir smoke completed a three-clip project and exited normally. A second run closed during FFmpeg rendering, terminated its owned FFmpeg process within the five-second test limit, and recorded a cancelled project.
- Reused source dimensions per job, tested NVENC at runtime, bounded retained subprocess logs, and used structured FFmpeg progress. A 241-sample crop expression for a 180-second clip failed the old FFmpeg expression parser path and passed with balanced interpolation. A rotated, variable-frame-rate, silent source rendered successfully through libx264 from paths containing spaces and Unicode.
- The 16-test suite passed. Controlled tests exercised provider cancellation and Gemini file deletion, distinct cache identities, and NVENC-to-libx264 recovery with a staged export. Both source and packaged downloader executables successfully transferred a local HTTP fixture. Live AI providers, YouTube extraction, AMF, QSV and Windows Narrator were outside this verification.
- The Windows x64 OneDir build measured 812.1 MiB. The pinned FFmpeg 9.1 ZIP matched the published SHA-256, and the required executables were present in the archive. The build and application tests used disposable locations without reinstalling the source environment or the Windows installer.

### Windows measurements

The 83-second 720p speech fixture generated three 720 × 1280 clips with tracking and captions on an RTX 3050 Laptop GPU. CPU transcription used Faster-Whisper tiny. The initial measured run had local model weights and no transcript cache. Peaks are sampled Windows working sets and in-progress file sizes. These are single-machine observations.

| Run | Wall time | App peak | Child-process peak | Temporary working files |
| --- | ---: | ---: | ---: | ---: |
| Fresh transcript | 19.87 s | 329.6 MiB | 288.6 MiB | 6.0 MiB |
| Transcript cache hit, two runs | 6.95–7.12 s | 332.5–332.9 MiB | 288.4–288.5 MiB | 5.8–6.0 MiB |

On a separate synthetic transcript of 8,000 segments, local highlight scoring returned the same nine results. Median time across five runs per implementation went from 3.513 s to 0.334 s by removing repeated tail copies and stopping deduplication once enough candidates were accepted. This measures the selector alone.

Two CPU Whisper runs with cached weights spent 0.21–0.64 s constructing the model and 6.23–6.78 s decoding and transcribing. That cost did not justify retaining a resident model for this fixture. Forward tracking decode matched 96 of 96 sampled frames on the constant-frame-rate fixture and took 0.89 s versus 4.11 s for repeated seeks. The application retains its current sampling to preserve behavior across variable frame rates and codecs until broader parity is established.

An actual CUDA transcription attempt found that `cublas64_12.dll` could not load. CPU fallback completed with 20 transcript segments. Broader GPU comparisons need the corresponding runtime libraries and hardware. NVENC was verified independently and used in the successful native desktop run.
