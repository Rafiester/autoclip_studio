# Subtitle Pipeline (Phase 2)

## 1. Selected-range audio extraction (`manual_transcription.py`)

- Transcription NEVER processes the full source video unless the user explicitly selected the entire video.
- For each `(clip, track)` pair, `build_audio_window()` computes `[max(0, clip.start_ms - pad), min(source.duration_ms, clip.end_ms + pad)]` with configurable `context_padding_ms` (default 1500 ms, capped at 5000 ms).
- `extract_selected_audio()` runs managed FFmpeg input seeking (`-ss <pad_start> -i <source> -t <pad_dur> -map 0:<track.index> -vn -ac 1 -ar 16000 -c:a pcm_s16le`) into a short-lived temporary WAV (~32 KB/s, ~5.3 MB for 2m45s) inside a `TemporaryDirectory`, deleting each WAV immediately after its range finishes.
- MPEG-TS sources use 10-second input preroll + output seek to avoid unindexed seek drift.
- Positive audio stream offsets (`AudioTrack.start_us - MediaSource.origin_us`) are preserved via `effective_origin_ms`.

## 2. Existing transcription adapter reuse

- Reuses `autoclip_studio.transcription.transcribe()` and `autoclip_studio.speech_engine` (`Purfview Faster-Whisper-XXL` on Windows CUDA, `Python Faster-Whisper` CPU/CUDA fallback, `MLX Whisper` on Apple Silicon).
- Reuses global model discovery (`find_model`), model cache (`model_cache_root`), and `SpeechSettings`.
- Optional `initial_prompt` on `SpeechSettings` passes local gaming/Indonesian vocabulary only when the backend supports it (`faster_whisper`, `mlx_whisper`, and Purfview if `--initial_prompt` is present).
- Lazy model lifecycle: Whisper is never initialized when opening Manual Clipping; models unload per existing `transcription.py` policy (`model.model.unload_model()`, `release_mlx_memory()`, or Purfview subprocess exit).
- Silent or gameplay-only clips (`No speech was detected`) produce empty `ClipTranscriptRecord`s with a non-fatal warning rather than failing the batch.

## 3. Context padding, boundary clipping, and 3-domain timing

- Authoritative unit: integer milliseconds, half-open intervals `[start_ms, end_ms)`.
- `clip_raw_segments_to_range()` discards all context speech outside `[clip.start_ms, clip.end_ms)` and drops `<50 ms` edge-bleed words (<25% inside the clip). Adjacent clips `[A, B)` and `[B, C)` are disjoint and never duplicate boundary words.
- Three distinct domains:
  1. **Source**: `[source_start_ms, source_end_ms)` relative to FFprobe origin.
  2. **Clip-local**: `source_ms - clip.start_ms` inside `[0, clip.duration_ms)`.
  3. **Composition**: `composed_start + clip_local_ms` via `map_events_to_composition(project, transition_overlaps_ms=...)`. Reordering clips updates composition offsets without rerunning Whisper.

## 4. Word timestamps & caption segmentation (`manual_subtitles.py`)

- Backend word timestamps are validated for monotonicity and non-zero span; missing or scrambled word timings set `has_word_timing=False` and `words=()` (never fabricated).
- `segment_transcript_to_events()` splits speech using pause gaps, sentence/clause punctuation, word count, character limits, and anti-orphan rebalancing across four density modes: `Short Phrase`, `Standard Phrase`, `Word Highlight`, `Full Sentence`.
- Indonesian casual/slang vocabulary and mixed ID-EN dialogue are preserved verbatim without automatic censorship or paid LLM rewriting.

## 5. Bounded transcription cache (`ManualTranscriptCache`)

- Stored in `CACHE_DIR / "manual-transcripts"` and registered in `StorageService` under `"transcripts"`.
- Keyed on source fingerprint (path, size, mtime, head+tail 64 KB hash), padded range, track index, model, backend, language, VAD, word timestamps, initial prompt, and context padding.
- Bounded to at most 200 entries and 50 MiB via mtime LRU eviction. Never stores credentials.
- Invalidation rules:
  - Style, font, color, glow, shadow, animation, speaker color, clip output order, and output path changes NEVER invalidate transcription.
  - Editing a clip's source range invalidates only that `clip_id`.
  - Corrupt or missing cache entries never discard manually edited `SubtitleEvent`s.

## 6. Preview & final rendering (`manual_subtitle_renderer.py`, `manual_export.py`)

- **Interactive preview**: `SubtitlePreviewCanvas` paints decoded frames with `QPainter` using the exact `layout_subtitle_events()` coordinates, resolved font, speaker outline, glow halo, and shadow. Clearly labeled `Interactive Approximation`.
- **Exact preview**: `render_accurate_subtitle_frame()` writes the exact clip `.ass` and renders one frame via bundled FFmpeg + libass (`setpts=PTS-STARTPTS+<t>/TB,subtitles=...`) in ~90–100 ms. Clearly labeled `Exact FFmpeg/libass Render`.
- **Individual export**: burns clip-local `.ass` per segment (Precise H.264, NVENC/VideoToolbox with CPU fallback) and/or writes clip-local `.srt`/`.ass` sidecars.
- **Combined & Both export**: concatenates verified clip segments via FFmpeg concat demuxer (`-c copy`) with zero double re-encoding; combined `.srt`/`.ass` sidecars use composition timestamps from `map_events_to_composition()`.
- **Subtitles disabled**: preserves the exact Phase 1 path including lossless stream copy without transcription.
