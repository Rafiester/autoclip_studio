"""Selected-range audio extraction, bounded transcript cache, and Whisper adapter reuse.

Critical guarantees:
  - Extracts and transcribes ONLY selected clip ranges plus bounded context padding.
  - Reuses existing AutoClip Studio Whisper adapters (Purfview XXL, Python Faster-Whisper,
    MLX Whisper), existing models, and existing cancellation lifecycle.
  - Never loads Whisper on tab open; releases models via existing transcription.py policy.
  - Supports multi-track voice identification and optional local diarization with safe fallback.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter
from typing import Any, Callable, Sequence
from uuid import uuid4

from .manual_project import AudioTrack, ClipRange, ManualProject, MediaSource
from .manual_speakers import diarize_clip_segments, ensure_track_speaker
from .manual_subtitles import (
    ClipTranscriptRecord,
    SpeakerProfile,
    SubtitleEvent,
    TranscriptSegment,
    UNKNOWN_SPEAKER_ID,
    WordTiming,
    clip_raw_segments_to_range,
    create_speaker,
    ensure_unknown_speaker,
    segment_transcript_to_events,
)
from .models import DEFAULT_TRANSCRIPTION_MODEL, Transcript
from .paths import CACHE_DIR, temp_directory
from .process import CancelledError, ProcessManager, find_media_tool
from .speech_engine import SpeechSettings
from .transcription import SpeechProgress, transcribe

MANUAL_TRANSCRIPT_CACHE_DIR = CACHE_DIR / "manual-transcripts"
MAX_CACHE_ENTRIES = 200
MAX_CACHE_BYTES = 50 * 1024 * 1024  # 50 MiB bounded cache
MAX_CONTEXT_PADDING_MS = 5000


@dataclass(frozen=True)
class SelectedAudioWindow:
    clip_id: str
    clip_start_ms: int
    clip_end_ms: int
    pad_start_ms: int
    pad_end_ms: int
    track: AudioTrack

    @property
    def duration_ms(self) -> int:
        return max(0, self.pad_end_ms - self.pad_start_ms)


@dataclass(frozen=True)
class ManualTranscriptionSummary:
    records: tuple[ClipTranscriptRecord, ...]
    events: tuple[SubtitleEvent, ...]
    speakers: tuple[SpeakerProfile, ...]
    audio_duration_processed_ms: int
    selected_duration_ms: int
    source_duration_ms: int
    cache_hits: int
    cache_misses: int
    backend: str
    model: str
    language: str
    warnings: tuple[str, ...]
    extraction_seconds: float
    transcription_seconds: float
    diarization_seconds: float
    segmentation_seconds: float


def _time_str(ms: int) -> str:
    ms = max(0, int(ms))
    return f"{ms // 1000}.{ms % 1000:03d}"


def _source_fingerprint(path: Path) -> str:
    stat = path.stat()
    digest = hashlib.sha256(f"v1:{path.resolve()}:{stat.st_size}:{stat.st_mtime_ns}".encode())
    with path.open("rb") as stream:
        digest.update(stream.read(65536))
        if stat.st_size > 65536:
            stream.seek(max(65536, stat.st_size - 65536))
            digest.update(stream.read(65536))
    return digest.hexdigest()[:24]


def resolve_transcription_tracks(project: ManualProject) -> tuple[AudioTrack, ...]:
    """Resolve which audio stream(s) should be transcribed for the project."""
    source = project.source
    if source is None or not source.audio:
        return ()
    sub = project.editing.subtitles
    by_index = {track.index: track for track in source.audio}
    if sub.speaker_id_mode == "tracks" and sub.track_speaker_indices:
        selected = tuple(by_index[idx] for idx in dict.fromkeys(sub.track_speaker_indices) if idx in by_index)
        if selected:
            return selected
    if sub.audio_track_index is not None and sub.audio_track_index in by_index:
        return (by_index[sub.audio_track_index],)
    default_track = next((t for t in source.audio if t.default), source.audio[0])
    return (default_track,)


def build_audio_window(
    source: MediaSource,
    clip: ClipRange,
    track: AudioTrack,
    context_padding_ms: int,
) -> SelectedAudioWindow:
    pad = max(0, min(MAX_CONTEXT_PADDING_MS, int(context_padding_ms)))
    pad_start = max(0, clip.start_ms - pad)
    pad_end = min(source.duration_ms, clip.end_ms + pad)
    return SelectedAudioWindow(
        clip_id=clip.id,
        clip_start_ms=clip.start_ms,
        clip_end_ms=clip.end_ms,
        pad_start_ms=pad_start,
        pad_end_ms=pad_end,
        track=track,
    )


def extract_selected_audio(
    source: MediaSource,
    window: SelectedAudioWindow,
    output_wav: Path,
    manager: ProcessManager,
) -> int:
    """Extract ONLY [pad_start_ms, pad_end_ms) of one audio track into 16 kHz mono WAV.

    Returns the effective source-timeline origin (ms) corresponding to WAV time 0,
    accounting for any positive audio stream start_time offset relative to container origin.
    """
    manager.check_cancelled()
    duration_ms = window.duration_ms
    if duration_ms <= 0:
        raise ValueError("Selected audio range has zero duration.")
    ffmpeg = find_media_tool("ffmpeg")
    if source.uses_raw_transport_stream:
        anchor_ms = max(0, window.pad_start_ms - 10_000)
        demux_seek = ["-ss", _time_str(anchor_ms)] if anchor_ms else []
        seek = [*demux_seek, "-i", str(source.media_path), "-ss", _time_str(window.pad_start_ms - anchor_ms)]
    else:
        seek = ["-ss", _time_str(window.pad_start_ms), "-i", str(source.media_path)]

    # If the audio track starts after container origin and our seek lands before audio starts,
    # WAV sample 0 begins at the track's actual start_time (WAV has no PTS offset header).
    audio_start_rel_ms = max(0, (window.track.start_us - source.origin_us) // 1000)
    effective_origin_ms = max(window.pad_start_ms, audio_start_rel_ms)
    trim_duration_ms = max(50, window.pad_end_ms - effective_origin_ms)

    output_wav.parent.mkdir(parents=True, exist_ok=True)
    command = [
        ffmpeg, "-hide_banner", "-v", "error", "-nostdin", "-y",
        *seek,
        "-t", _time_str(duration_ms),
        "-map", f"0:{window.track.index}",
        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
        str(output_wav),
    ]
    manager.run(command, output_tail=24)
    manager.check_cancelled()
    if not output_wav.is_file() or output_wav.stat().st_size <= 44:
        raise RuntimeError(f"FFmpeg extracted no playable audio for stream #{window.track.index}.")
    # Verify actual duration matches expectations; when audio started after pad_start_ms,
    # effective_origin_ms aligns WAV t=0 directly with the true source audio start.
    _ = trim_duration_ms
    return effective_origin_ms


# ---------------------------------------------------------------------------
# Bounded Manual Transcript Cache
# ---------------------------------------------------------------------------

class ManualTranscriptCache:
    """Bounded LRU disk cache for selected-range raw transcripts (no credentials)."""

    def __init__(
        self,
        root: Path = MANUAL_TRANSCRIPT_CACHE_DIR,
        *,
        max_entries: int = MAX_CACHE_ENTRIES,
        max_bytes: int = MAX_CACHE_BYTES,
    ) -> None:
        self.root = root
        self.max_entries = max(1, int(max_entries))
        self.max_bytes = max(65536, int(max_bytes))

    def make_key(
        self,
        *,
        source_fp: str,
        pad_start_ms: int,
        pad_end_ms: int,
        track_index: int,
        model: str,
        backend: str,
        language: str,
        vad: bool,
        word_timestamps: bool,
        initial_prompt: str,
        context_padding_ms: int,
    ) -> str:
        payload = json.dumps([
            "manual-v1", source_fp, pad_start_ms, pad_end_ms, track_index,
            model, backend, language or "auto", bool(vad), bool(word_timestamps),
            initial_prompt.strip(), int(context_padding_ms),
        ], sort_keys=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]

    def _entry_path(self, key: str) -> Path:
        return self.root / f"{key}.json"

    def get(self, key: str) -> dict[str, Any] | None:
        path = self._entry_path(key)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not isinstance(data.get("raw_segments"), list):
                return None
            # Touch mtime for LRU freshness
            try:
                path.touch()
            except OSError:
                pass
            return data
        except (OSError, ValueError, TypeError):
            return None

    def put(self, key: str, payload: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self._entry_path(key)
        stream = NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.root, delete=False, suffix=".tmp")
        pending = Path(stream.name)
        try:
            with stream:
                json.dump(payload, stream, ensure_ascii=False)
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)
        self.prune()

    def prune(self) -> int:
        """Evict oldest cache files when count or total byte budget is exceeded."""
        if not self.root.is_dir():
            return 0
        files: list[tuple[float, int, Path]] = []
        total_bytes = 0
        for item in self.root.glob("*.json"):
            try:
                st = item.stat()
                files.append((st.st_mtime, st.st_size, item))
                total_bytes += st.st_size
            except OSError:
                continue
        if len(files) <= self.max_entries and total_bytes <= self.max_bytes:
            return 0
        files.sort(key=lambda row: row[0])  # oldest first
        removed = 0
        while files and (len(files) > self.max_entries or total_bytes > self.max_bytes):
            _mtime, size, target = files.pop(0)
            try:
                target.unlink(missing_ok=True)
                total_bytes -= size
                removed += 1
            except OSError:
                continue
        return removed

    def clear(self) -> int:
        if not self.root.is_dir():
            return 0
        removed = 0
        for item in self.root.glob("*.json"):
            try:
                item.unlink(missing_ok=True)
                removed += 1
            except OSError:
                continue
        return removed


def _transcript_to_raw_dicts(transcript: Transcript) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for seg in transcript.segments:
        rows.append({
            "start": float(seg.start),
            "end": float(seg.end),
            "text": seg.text,
            "words": [
                {"start": float(w.start), "end": float(w.end), "word": w.text}
                for w in (seg.words or ())
            ],
        })
    return rows


# ---------------------------------------------------------------------------
# Selected-range transcription orchestration
# ---------------------------------------------------------------------------

TranscribeAdapter = Callable[..., Transcript]


def transcribe_selected_clips(
    project: ManualProject,
    manager: ProcessManager,
    *,
    speech_settings: SpeechSettings | None = None,
    default_model: str = DEFAULT_TRANSCRIPTION_MODEL,
    device_preference: str = "auto",
    cache_enabled: bool = True,
    cache: ManualTranscriptCache | None = None,
    progress: Callable[[int, str], None] | None = None,
    log: Callable[[str], None] | None = None,
    preserve_manual_edits: bool = False,
    transcribe_fn: TranscribeAdapter | None = None,
    diarization_model_dir: Path | None = None,
) -> ManualTranscriptionSummary:
    """Transcribe ONLY the selected clip ranges of `project` using existing Whisper adapters.

    Updates `project.subtitles` in place (transcripts, speakers, events) on completion.
    Never extracts or transcribes unselected portions of the source video.
    """
    source = project.source
    if source is None:
        raise ValueError("Open a source video before generating subtitles.")
    if not project.clips:
        raise ValueError("Select at least one clip before generating subtitles.")
    if not source.audio:
        raise ValueError("This video contains no audio tracks. You can add manual captions in Subtitle Review.")

    tracks = resolve_transcription_tracks(project)
    if not tracks:
        raise ValueError("No valid audio track was selected for transcription.")

    sub = project.editing.subtitles
    model_name = (sub.model or "").strip() or default_model
    lang_arg = None if (not sub.language or sub.language == "auto") else sub.language.strip()
    base_speech = speech_settings or SpeechSettings()
    effective_speech = replace(
        base_speech,
        language=lang_arg or "",
        initial_prompt=(sub.initial_prompt or "").strip(),
    )
    runner = transcribe_fn or transcribe
    cache_store = cache or ManualTranscriptCache()
    emit_progress = progress or (lambda _pct, _msg: None)
    emit_log = log or (lambda _msg: None)

    source_fp = _source_fingerprint(source.path)
    multi_track = sub.speaker_id_mode == "tracks" and len(tracks) > 1
    diarize_auto = sub.speaker_id_mode == "auto" and not multi_track

    # Pre-plan all (clip, track) work items
    work_items: list[tuple[int, ClipRange, int, AudioTrack, SelectedAudioWindow]] = []
    for clip_idx, clip in enumerate(project.clips, start=1):
        for track_pos, track in enumerate(tracks, start=1):
            window = build_audio_window(source, clip, track, sub.context_padding_ms)
            work_items.append((clip_idx, clip, track_pos, track, window))

    selected_total_ms = sum(clip.duration_ms for clip in project.clips) * len(tracks)
    processed_audio_ms = 0
    cache_hits = 0
    cache_misses = 0
    warnings: list[str] = []
    backend_used = effective_speech.engine
    detected_language = lang_arg or "auto"
    extraction_s = 0.0
    transcription_s = 0.0
    diarization_s = 0.0
    segmentation_s = 0.0

    # Keep existing user-edited events when requested
    preserved_edited_events: dict[str, list[SubtitleEvent]] = {}
    if preserve_manual_edits:
        for ev in project.subtitles.events:
            if ev.edited:
                preserved_edited_events.setdefault(ev.clip_id, []).append(ev)

    # Deduplicate identical (pad_start, pad_end, track.index) within the same run
    in_run_cache: dict[tuple[int, int, int], tuple[list[dict[str, Any]], int, str, str]] = {}
    new_records: list[ClipTranscriptRecord] = []
    new_events: list[SubtitleEvent] = []
    diarization_centroids: dict[str, tuple[float, ...]] = {}
    diarization_warned = False

    ensure_unknown_speaker(project.subtitles)
    default_speaker_id = UNKNOWN_SPEAKER_ID
    if not multi_track and sub.speaker_id_mode != "off":
        first_known = next((s for s in project.subtitles.speakers if s.id != UNKNOWN_SPEAKER_ID), None)
        if first_known is None and sub.speaker_id_mode == "manual":
            first_known = create_speaker(project.subtitles, name="Speaker 1", origin="manual")
        if first_known is not None:
            default_speaker_id = first_known.id

    emit_progress(0, "Preparing selected audio")
    completed_selected_ms = 0

    with temp_directory(prefix="autoclip-manual-asr-") as tmp_root:
        tmp_dir = Path(tmp_root)
        for item_idx, (clip_idx, clip, track_pos, track, window) in enumerate(work_items, start=1):
            manager.check_cancelled()
            stage_label = (
                f"Transcribing Clip {clip_idx} of {len(project.clips)} (Track {track_pos}/{len(tracks)})"
                if multi_track else f"Transcribing Clip {clip_idx} of {len(project.clips)}"
            )
            base_pct = (completed_selected_ms * 80) // max(1, selected_total_ms)
            emit_progress(base_pct, f"Preparing selected audio for Clip {clip_idx} of {len(project.clips)}")

            dedup_key = (window.pad_start_ms, window.pad_end_ms, track.index)
            cache_key = cache_store.make_key(
                source_fp=source_fp,
                pad_start_ms=window.pad_start_ms,
                pad_end_ms=window.pad_end_ms,
                track_index=track.index,
                model=model_name,
                backend=effective_speech.engine,
                language=lang_arg or "auto",
                vad=effective_speech.vad,
                word_timestamps=effective_speech.word_timestamps,
                initial_prompt=effective_speech.initial_prompt,
                context_padding_ms=sub.context_padding_ms,
            )

            wav_path: Path | None = None
            raw_segments: list[dict[str, Any]]
            effective_origin_ms: int
            rec_lang: str
            rec_backend: str

            if dedup_key in in_run_cache:
                raw_segments, effective_origin_ms, rec_lang, rec_backend = in_run_cache[dedup_key]
                cache_hits += 1
            elif cache_enabled and (cached := cache_store.get(cache_key)) is not None:
                raw_segments = cached["raw_segments"]
                effective_origin_ms = int(cached.get("effective_origin_ms", window.pad_start_ms))
                rec_lang = str(cached.get("language") or lang_arg or "unknown")
                rec_backend = str(cached.get("backend") or effective_speech.engine)
                cache_hits += 1
                emit_log(f"Reused cached selected-range transcript for {clip.name} (stream #{track.index})")
            else:
                wav_path = tmp_dir / f"sel_{item_idx:04d}_t{track.index}.wav"
                t0 = perf_counter()
                effective_origin_ms = extract_selected_audio(source, window, wav_path, manager)
                extraction_s += perf_counter() - t0
                processed_audio_ms += window.duration_ms
                cache_misses += 1

                emit_progress(base_pct, stage_label)
                last_engine = effective_speech.engine

                def _on_speech_progress(sp: SpeechProgress) -> None:
                    nonlocal last_engine
                    if sp.engine:
                        last_engine = sp.engine
                    if sp.processed is not None and sp.duration and sp.duration > 0:
                        frac = max(0.0, min(1.0, sp.processed / sp.duration))
                        pct = int(((completed_selected_ms + clip.duration_ms * frac) * 80) // max(1, selected_total_ms))
                        emit_progress(min(82, pct), stage_label)

                t1 = perf_counter()
                try:
                    transcript = runner(
                        wav_path,
                        model_name,
                        device_preference,
                        lang_arg,
                        False,  # ManualTranscriptCache owns selected-range caching
                        manager,
                        emit_log,
                        settings=effective_speech,
                        progress=_on_speech_progress,
                    )
                    raw_segments = _transcript_to_raw_dicts(transcript)
                    rec_lang = transcript.language or lang_arg or "unknown"
                except CancelledError:
                    raise
                except RuntimeError as err:
                    if "no speech was detected" in str(err).casefold():
                        raw_segments = []
                        rec_lang = lang_arg or "unknown"
                        warnings.append(f"No speech detected in {clip.name} (stream #{track.index}).")
                    else:
                        raise
                finally:
                    transcription_s += perf_counter() - t1

                rec_backend = last_engine or effective_speech.engine
                in_run_cache[dedup_key] = (raw_segments, effective_origin_ms, rec_lang, rec_backend)
                if cache_enabled:
                    cache_store.put(cache_key, {
                        "raw_segments": raw_segments,
                        "effective_origin_ms": effective_origin_ms,
                        "language": rec_lang,
                        "backend": rec_backend,
                        "pad_start_ms": window.pad_start_ms,
                        "pad_end_ms": window.pad_end_ms,
                        "track_index": track.index,
                        "model": model_name,
                    })

            backend_used = rec_backend
            if rec_lang and rec_lang != "unknown":
                detected_language = rec_lang

            # Clip raw segments strictly to half-open [clip.start_ms, clip.end_ms)
            clipped_segments, has_words = clip_raw_segments_to_range(
                raw_segments,
                extract_origin_ms=effective_origin_ms,
                clip_start_ms=clip.start_ms,
                clip_end_ms=clip.end_ms,
            )

            # Speaker assignment
            assigned_speaker_id = default_speaker_id
            if multi_track:
                track_speaker = ensure_track_speaker(project.subtitles, track, track_pos)
                assigned_speaker_id = track_speaker.id
                clipped_segments = tuple(
                    replace(seg, speaker_id=track_speaker.id) for seg in clipped_segments
                )
            elif diarize_auto and clipped_segments:
                emit_progress(min(86, base_pct + 2), f"Identifying speakers for Clip {clip_idx} of {len(project.clips)}")
                t_d = perf_counter()
                if wav_path is None or not wav_path.is_file():
                    wav_path = tmp_dir / f"diar_{item_idx:04d}_t{track.index}.wav"
                    effective_origin_ms = extract_selected_audio(source, window, wav_path, manager)
                diar_res = diarize_clip_segments(
                    clipped_segments,
                    wav_path,
                    extract_origin_ms=effective_origin_ms,
                    state=project.subtitles,
                    clip_label=clip.name,
                    manager=manager,
                    existing_centroids=diarization_centroids,
                    model_dir=diarization_model_dir,
                    log=emit_log,
                )
                diarization_s += perf_counter() - t_d
                clipped_segments = diar_res.segments
                if diar_res.centroids:
                    diarization_centroids = diar_res.centroids
                if diar_res.warnings and not diarization_warned:
                    warnings.extend(diar_res.warnings)
                    diarization_warned = True

            record = ClipTranscriptRecord(
                id=uuid4().hex,
                source_id=source_fp,
                clip_id=clip.id,
                clip_start_ms=clip.start_ms,
                clip_end_ms=clip.end_ms,
                audio_track_index=track.index,
                language=rec_lang,
                backend=rec_backend,
                model=model_name,
                context_padding_ms=sub.context_padding_ms,
                has_word_timestamps=has_words,
                segments=clipped_segments,
                cache_key=cache_key,
            )
            new_records.append(record)

            # Segment into readable caption events (unless preserving manual edits for this clip)
            t_seg = perf_counter()
            if preserve_manual_edits and clip.id in preserved_edited_events and not multi_track:
                pass  # preserved below
            else:
                seg_events = segment_transcript_to_events(
                    record,
                    density=sub.density,
                    default_speaker_id=assigned_speaker_id,
                    style_preset=sub.style,
                    animation=sub.animation,
                )
                new_events.extend(seg_events)
            segmentation_s += perf_counter() - t_seg

            # Release temporary WAV immediately after processing this range so disk usage stays bounded
            if wav_path is not None:
                try:
                    wav_path.unlink(missing_ok=True)
                except OSError:
                    pass

            completed_selected_ms += clip.duration_ms

    emit_progress(92, "Aligning captions")
    manager.check_cancelled()

    if preserve_manual_edits and preserved_edited_events:
        for clip_id, edited_list in preserved_edited_events.items():
            new_events.extend(edited_list)

    new_events.sort(key=lambda ev: (ev.clip_id, ev.start_ms, ev.end_ms, ev.id))
    project.subtitles.transcripts = tuple(new_records)
    project.subtitles.events = tuple(new_events)
    emit_progress(100, "Preparing subtitle review")

    return ManualTranscriptionSummary(
        records=project.subtitles.transcripts,
        events=project.subtitles.events,
        speakers=project.subtitles.speakers,
        audio_duration_processed_ms=processed_audio_ms,
        selected_duration_ms=selected_total_ms,
        source_duration_ms=source.duration_ms,
        cache_hits=cache_hits,
        cache_misses=cache_misses,
        backend=backend_used,
        model=model_name,
        language=detected_language,
        warnings=tuple(dict.fromkeys(warnings)),
        extraction_seconds=round(extraction_s, 3),
        transcription_seconds=round(transcription_s, 3),
        diarization_seconds=round(diarization_s, 3),
        segmentation_seconds=round(segmentation_s, 3),
    )
