# Phase 3 Render & Preview Pipeline (`manual_ffmpeg_compiler.py` & `manual_export.py`)

Phase 3 extends `manual_export.py` with a smart multi-mode render pipeline that preserves Phase 1 stream-copy speed when possible, avoids unnecessary re-encodes, enforces deterministic layer ordering, and shares the exact same FFmpeg compiler between final exports and short cached UI previews.

## Smart Export Path Selection

For each selected clip segment in `export_manual()`:

1. **Case 1 — Clean Lossless Stream Copy (Phase 1 fast path)**:
   - Selected when `precision == "Lossless when compatible"`, no clip-local visual FX/overlays, no clip-local SFX, no burned-in subtitles, and no overlapping transitions.
   - Executes `-c copy` directly (zero video or audio re-encoding).
2. **Case 2 — Audio-Only SFX with Lossless Video Stream Copy**:
   - Selected when `precision == "Lossless when compatible"`, clip-local SFX exist, and no visual FX, overlays, overlapping transitions, or burned-in subtitles are active.
   - Calls `compile_clip_filter_graph(..., include_video=False)` and executes `-c:v copy -c:a aac -b:a 192k -ar 48000`.
3. **Case 3 — Phase 3 Filter-Graph Render (Effects, Overlays, SFX, Optional Subtitles)**:
   - Selected when clip-local visual effects, overlays, or SFX require video processing.
   - Compiles the deterministic 6-layer graph (`freeze_frame` → camera/distortion → color/lighting → overlays/`speed_lines` → ASS subtitles → audio mix + limiter + `setsar=1`) and encodes in a single pass with hardware acceleration (`h264_nvenc` / `h264_videotoolbox`) and automatic CPU `libx264` fallback.
4. **Case 4 — Standard Precise Render (Phase 1/2)**:
   - Selected when `precision == "Precise"` with no clip-local Phase 3 events (optional burned-in subtitles only). Uses `pad=ceil(iw/2)*2:ceil(ih/2)*2,setsar=1` so mixed-effect projects remain stream-copy-concat compatible across Case 3 and Case 4 segments.

## Combined Assembly Modes

- **Hard-cut combined (`needs_transition_compose=False`)**: Concatenates verified segments directly via FFmpeg concat demuxer (`-c copy`) with zero double re-encoding.
- **Overlapping transition / composition-scoped combined (`needs_transition_compose=True`)**:
  - Renders clean pre-subtitle segments normalized to `timeline.composition_fps`.
  - Calls `compile_combined_transitions()` to chain `xfade` + `acrossfade`, apply composition-scoped overlays, burn post-transition composition-remapped Phase 2 ASS subtitles, and mix composition-scoped SFX.
  - In `mode="both"`, individual clip exports keep clip-local timing and unshifted sidecars, while the combined output uses transition-adjusted timing and remapped sidecars.

## Short Bounded Preview Engine

- **`render_clip_event_preview()`**: Extracts only `[window_start_ms, window_start_ms + window_duration_ms]` (capped at `<= 8000 ms`, `<= 720p`) and invokes `compile_clip_filter_graph(..., time_offset_ms=win_s, window_duration_ms=win_d)` so preview output matches final export expressions identically.
- **`render_transition_preview()`**: Renders a short 2.5–3.0 s segment spanning the outgoing clip tail and incoming clip head through exact `xfade` + `acrossfade`.
- **Cache**: Stored in `CACHE_DIR/manual-effect-previews` (registered in `StorageService` under `"temporary"`), bounded to **60 files / 120 MiB LRU**, keyed by SHA-256 of source metadata + event parameters + subtitle state. Fully cancellable via `ProcessManager` with automatic temp-directory cleanup.
