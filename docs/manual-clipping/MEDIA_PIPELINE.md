# Media pipeline

## Import, preview and timeline

The workspace checks local readability and uses FFprobe through ProcessManager. This reads stream and container metadata without enumerating frames. The current source stays usable if a replacement fails inspection. Qt Multimedia owns continuous playback, its audio-track picker, seeking, playback speed and fullscreen. Previous and Next Frame use the existing PyAV dependency to decode around the requested time and display a separate paused frame image. Each request is limited to 4,096 decoded frames and a five-second decode budget. Long or hard-to-seek GOPs can hit the limit. Timeline mouse coordinates use integer milliseconds, the ruler can scrub, and playhead-anchored zoom pans the existing canvas. An inspected-frame snap near the playhead preserves the decoded frame's selection timestamp.

## Select and edit ranges

Click the timeline to seek and set the anchor. Shift-click another position to highlight the range in either direction. Further Shift-clicks move the endpoint while keeping the anchor fixed. If no anchor is set, the first Shift-click uses the current playhead. Choose **Add Selection** to commit the range and then repeat for other clips. Drag the ruler to scrub without marking a range. **Mark In** and **Mark Out** remain available for precise cuts, and **Edit Range** in Selected Clips edits the exact timestamps of a committed clip.

Selected Clips and the native player sit above the full-width timeline. Drag the vertical divider to adjust their widths and the horizontal divider to give the timeline more height. The compact toolbar directly above the ruler provides selection, history, zoom, track display, and **Proceed to Editing**.

After zooming in, drag the scrollbar below the tracks to move through the recording. Horizontal wheel or trackpad input and **Shift + mouse wheel** also pan. Track labels stay fixed, and panning preserves the playhead, selection anchor, and clip ranges. **Fit** restores the full source view. **Ctrl + mouse wheel** still zooms.

Visible thumbnails are debounced and requested in batches of at most nine timestamps, with one worker and a memory cache of up to 72 images. Waveform is off by default and uses one managed FFmpeg process to downsample the first audio track to mono at 4 kHz and report at most 2,400 peak bins. Waveform and thumbnails create no disk cache. The viewport uses the fixed whole-source waveform envelope, so visual detail does not improve at deep zoom. These tasks are cancellable and discard obsolete results.

## Cutting and export

Precise MP4 uses FFmpeg input seeking with accurate decoding and bounds each clip by selection duration. It retains source frame timing, pads odd dimensions to an even size for H.264 as required, and normalizes encoded audio to AAC at 48 kHz. MPEG-TS uses input preroll and output-side trimming to recover frames after an unindexed seek. Original aspect and multiple audio tracks are supported, and Preserve Audio can remove them all explicitly. The preview audio picker affects playback only. Seek-based import and export behavior follow [FFmpeg input seeking documentation](https://ffmpeg.org/ffmpeg.html#Main-options).

Stream-copy MP4 accepts MP4/MOV input with H.264 or HEVC video and AAC if audio is preserved. The requested start must match a nearby keyframe within one millisecond. Arbitrary starts require Precise. End boundaries and actual durations remain packet- and GOP-dependent, and the Clips entry shows observed duration. Each successfully produced segment is probed and decoded at the beginning. Combined and Both concatenate compatible segments with explicit stream mapping, in selection order. Both reuses the verified individual encodes. The manifests use controlled relative filenames and FFmpeg safe mode. [FFmpeg concat demuxer](https://ffmpeg.org/ffmpeg-formats.html#concat)

Auto can select NVENC or VideoToolbox through the existing probed encoder path. The first runtime hardware failure logs the failure and switches to CPU for the rest of that job. CPU can also be selected directly. After range validation and media verification, the worker moves final outputs from a job-specific staging directory to a unique destination directory. Normal exceptions and cancellation remove incomplete staging. The database records files and job completion together. The source is read-only throughout.


## Phase 2 media pipeline additions

- **Audio stream discovery (`manual_media.py`)**: Reads audio `language`, `default` disposition, stream `start_time` (`start_us`), and track titles from `tags.title` or non-generic MP4 `tags.handler_name`.
- **Selected-range transcription (`manual_transcription.py`)**: Uses FFmpeg seek extraction (`-ss <pad_start> -i <source> -t <pad_dur> -map 0:<stream> -vn -ac 1 -ar 16000 -c:a pcm_s16le`) into short-lived temporary WAV files, passing only selected audio to existing Whisper adapters (`transcription.py`).
- **Burned-in & sidecar subtitle export (`manual_export.py`)**: When subtitles are disabled, Phase 1 lossless and precise paths execute unchanged. When `burn_in` or `burn_in_and_files` is active, incompatible `Lossless` stream copy is rejected cleanly; each segment writes a clip-local `.ass` file inside the staging directory and applies `pad=ceil(iw/2)*2:ceil(ih/2)*2,subtitles='clip-NNNNN.ass'[:fontsdir=...]` in a single encode pass (NVENC/VideoToolbox with CPU fallback). Combined and Both modes concatenate verified segments via `-c copy` without double re-encoding, and sidecar `.srt`/`.ass` files use clip-local timing for individual clips and composition timing for combined outputs.

## Phase 3 media pipeline additions

- **Runtime FFmpeg capability discovery (`manual_ffmpeg_compiler.py`)**: Probes `-filters` once per FFmpeg binary (`size`, `mtime_ns` cache key) and gates effect/transition plans before invoking FFmpeg.
- **Smart 4-case segment rendering (`manual_export.py`)**:
  1. Clean lossless stream copy (`-c copy`) unchanged when no FX/overlays/SFX/burn-in/transitions are active.
  2. Audio-only SFX + Lossless video stream copy (`compile_clip_filter_graph(..., include_video=False)` + `-c:v copy -c:a aac`).
  3. Phase 3 single-pass filter-graph encode (`freeze_frame` → camera/distortion → color/lighting → overlays/`speed_lines` → ASS subtitles → `setsar=1` + `amix=normalize=0,alimiter=0.95`).
  4. Standard Precise encode (`pad=...,setsar=1`) stream-copy-concat-compatible with Case 3 clips.
- **Overlapping transition composition (`compile_combined_transitions`)**: Chains normalized pre-subtitle segments through FFmpeg `xfade` + `acrossfade`, composites composition-scoped overlays, burns transition-remapped Phase 2 ASS subtitles **after** transitions, and mixes composition-scoped SFX.
- **Short cached effect & transition preview**: `render_clip_event_preview()` and `render_transition_preview()` render `<= 8 s` (`<= 720p`) MP4s into bounded `CACHE_DIR/manual-effect-previews` (60 files / 120 MiB LRU, registered in `storage.py`).
