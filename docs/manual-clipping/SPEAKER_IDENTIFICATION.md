# Speaker Identification Architecture (Phase 2)

## Modular strategies (`manual_speakers.py`, `manual_subtitles.py`)

1. **Manual assignment (`speaker_id_mode="manual"`)** — Always available, zero extra dependencies. Users create speakers, rename them, assign palette colors and default lanes, reassign events, merge speakers (preserving all captions), or mark events as `Unknown Speaker`.
2. **Multi-track isolated voice identification (`speaker_id_mode="tracks"`)** — Available whenever the source has multiple audio streams (`AudioTrack` metadata exposes stream index, title/handler name, language, codec, channels, default disposition, and start offset).
   - Users explicitly check which isolated voice tracks to transcribe; mixed game/Discord tracks are never automatically treated as single-speaker tracks.
   - Each selected track receives a deterministic `SpeakerProfile` (`spk_track_<stream_index>`) and is transcribed independently over the selected clip ranges.
   - Simultaneous speech across isolated tracks produces overlapping `SubtitleEvent`s placed into separate non-overlapping screen lanes, while final export preserves all configured source audio tracks.
3. **Optional automatic diarization (`speaker_id_mode="auto"`)** — Modular runtime probe (`inspect_diarization_backend()`) integrated as a non-mandatory `"Optional"` component in Dependency Manager (`speaker_diarization_optional`):
   - **Local ONNX embedding backend (`onnx_embedding`)**: executes real local 80-bin log-Mel + ONNX speaker embedding extraction (`onnxruntime` CPU) with greedy agglomerative cosine clustering and cross-clip centroid matching when a user/environment places an ONNX speaker embedding model in `MODEL_CACHE/diarization/*.onnx`.
   - **Sherpa-ONNX (`sherpa_onnx`)**: detected if installed with local ONNX models.
   - **pyannote.audio (`pyannote`)**: explicitly documents Hugging Face gated terms and authentication token requirements without fabricating credentials or requiring an account for ordinary subtitles.
   - **Current Windows host status**: no neural diarization model is pre-installed. Automatic diarization honestly reports `Optional automatic speaker diarization model is not installed`, never fabricates mock speaker labels, and falls back gracefully to ordinary captions without failing transcription.

## Speaker identity & color system

- Each `SpeakerProfile` has a stable `id` decoupled from display `name`, plus `color`, `outline_color`, `glow_color`, `text_color`, `default_lane`, `origin` (`manual | track | diarization | default`), `track_index`, and `user_overridden`.
- Default deterministic 7-color high-contrast gaming palette: Cyan (`#00E5FF`), Green (`#39FF14`), Purple (`#C084FC`), Red (`#FF4D6D`), Yellow (`#FFD60A`), Orange (`#FF9F1C`), Blue (`#4CC9F0`).
- Cross-clip handling: with embedding centroids, speakers matching >= 0.65 cosine similarity link across clips; without embeddings, temporary per-clip labels are never silently merged — users reconcile them explicitly via `merge_speakers()` / `reconcile_cross_clip_speakers()`.
- Speaker identity is user-defined metadata, never a biometric identity database.

## Overlapping speech limitations

- Overlapping captions from different speakers are supported in data, layout, validation, and ASS rendering.
- Transcribing a single mixed audio track with Whisper cannot reliably recover every word of simultaneous overlapping speakers; isolated voice tracks provide reliable overlap capture, and users can add or correct simultaneous captions manually in Subtitle Review.
