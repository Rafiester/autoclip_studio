# Decisions

| Decision | Reason and implication |
| --- | --- |
| Mount both workflows within Project | A new sidebar route would split source workflows across the app. The AI page remains the startup default. |
| Use a native tab bar with a sibling stacked container | A QTabWidget prototype introduced transient clipping in the narrow AI Project layout. The stack lets the existing scroll and footer layout settle correctly. |
| Create the workspace on first use and the player on first import | Startup and repeated switches avoid media initialization. Existing Qt playback avoids a separate decoder and agrees with the platform backend policy. |
| Use a separate fullscreen output window | In native Windows testing, fullscreening the embedded QVideoWidget itself left the native video surface positioned over the main window after exit. The existing Generated Clips fullscreen component moves output between two surfaces and keeps the same player. |
| Use millisecond range state and lightweight canvas | Qt already exposes a millisecond clock. Allocating decoded thumbnails or estimating frame numbers from FPS would exceed Phase 0 scope. |
| Keep session state out of existing saved projects and jobs | It prevents schema changes and gives Phase 1 space to specify a versioned format and real export contracts. |
| Store future options in one model | Editing Setup can retain the user's choices and show a real duration estimate without calling any processing engine. |

## Phase 1 decisions

- Keep the editable millisecond clock and use actual microsecond presentation timestamps for bounded frame inspection. Existing selections and Qt positions share a clock, while the decoder retains the precision needed to identify the viewed frame.
- Treat a project file and a queue snapshot as versioned records over the same model. The current project remains editable independently of submitted work.
- Constrain stream copy to MP4-compatible media and matching start keyframes. Arbitrary starts use Precise, and duration differences are verified and disclosed.
- Reuse selected segment encodes for combined delivery and preserve all mapped audio streams.


## Phase 2 decisions

- **Keep gaming subtitles strictly scoped to Manual Clipping**: New presets, multi-speaker lanes, glow layers, and Subtitle Review live in `manual_subtitles.py` / `manual_subtitle_renderer.py` / `ui/manual_clipping/subtitle_review.py`, leaving `captions.py` (AI Auto Clipping / podcast presets) and global application typography completely untouched.
- **Selected-range seek extraction into short-lived 16 kHz mono WAV**: Avoids full-source decoding/copying and bounds scratch disk to ~32 KB/s per range, deleting each WAV immediately after transcription.
- **Segment-level subtitle burn-in before concat in Combined/Both modes**: Because Phase 2 uses hard cuts, burning clip-local `.ass` during each clip's single encode pass and concatenating verified segments (`-c copy`) produces composition-aligned subtitles with zero double re-encoding.
- **Honest optional speaker diarization**: Rather than shipping heavyweight mandatory PyTorch/pyannote packages or fabricating mock speaker labels, Phase 2 ships full manual and multi-track isolated voice identification plus an optional ONNX speaker-embedding adapter reported transparently in Editing Setup and Dependency Manager.
- **Reuse bundled OFL Poppins + verified OS display fonts**: Avoids downloading untrusted third-party font files, passes bundled Poppins to FFmpeg via `fontsdir` only, and discloses any font fallback explicitly.
- **Dual preview strategy (instant interactive + debounced/on-demand exact FFmpeg/libass frame)**: Keeps styling controls responsive while guaranteeing pixel-exact verification via the same libass backend used for final export.
