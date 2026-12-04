"""Modular speaker identification for Manual Clipping (manual, multi-track, optional auto diarization).

Honest capability separation:
  - Manual assignment: always available, zero dependencies.
  - Multi-track voice identification: maps user-selected isolated audio tracks
    to stable speaker identities without assuming every track is single-speaker.
  - Optional automatic diarization: probes for local ONNX speaker embedding
    models, sherpa-onnx, or optional pyannote.audio. Never fabricates mock
    speaker labels or bypasses gated model requirements; falls back cleanly to
    ordinary captions when unavailable.
"""
from __future__ import annotations

from dataclasses import dataclass
import importlib.util
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Sequence

if TYPE_CHECKING:
    import numpy as np

from .manual_subtitles import (
    CAPTION_LANES,
    ManualSubtitleState,
    SpeakerProfile,
    TranscriptSegment,
    UNKNOWN_SPEAKER_ID,
    create_speaker,
    ensure_unknown_speaker,
)
from .paths import MODEL_CACHE
from .process import ProcessManager

if TYPE_CHECKING:
    from .manual_project import AudioTrack

DIARIZATION_MODEL_DIR = MODEL_CACHE / "diarization"
_PREFERRED_LANES = (
    "lower_center",
    "upper_center",
    "lower_left",
    "lower_right",
    "upper_left",
    "upper_right",
)


@dataclass(frozen=True)
class DiarizationBackendStatus:
    available: bool
    backend: str  # "onnx_embedding" | "sherpa_onnx" | "pyannote" | "unavailable"
    detail: str
    requires_auth: bool = False
    model_path: str = ""


@dataclass(frozen=True)
class DiarizationResult:
    segments: tuple[TranscriptSegment, ...]
    assigned: bool
    backend: str
    speakers_created: tuple[SpeakerProfile, ...] = ()
    warnings: tuple[str, ...] = ()
    centroids: dict[str, tuple[float, ...]] | None = None


def inspect_diarization_backend(*, model_dir: Path | None = None) -> DiarizationBackendStatus:
    """Inspect whether an optional local speaker diarization backend is actually installed."""
    root = model_dir or DIARIZATION_MODEL_DIR
    has_ort = importlib.util.find_spec("onnxruntime") is not None
    if has_ort and root.is_dir():
        onnx_models = sorted(root.glob("*.onnx"))
        if onnx_models:
            return DiarizationBackendStatus(
                available=True,
                backend="onnx_embedding",
                detail=f"Local ONNX speaker embedding model ready ({onnx_models[0].name}).",
                requires_auth=False,
                model_path=str(onnx_models[0]),
            )

    if importlib.util.find_spec("sherpa_onnx") is not None:
        if root.is_dir() and any(root.rglob("*.onnx")):
            return DiarizationBackendStatus(
                available=True,
                backend="sherpa_onnx",
                detail="Sherpa-ONNX speaker diarization runtime and local model detected.",
                requires_auth=False,
                model_path=str(root),
            )
        return DiarizationBackendStatus(
            available=False,
            backend="unavailable",
            detail="sherpa-onnx is installed, but no local diarization ONNX model was found in the model cache.",
            requires_auth=False,
        )

    has_pyannote = False
    try:
        has_pyannote = (
            importlib.util.find_spec("pyannote") is not None
            and importlib.util.find_spec("pyannote.audio") is not None
        )
    except (ImportError, ValueError):
        has_pyannote = False

    if has_pyannote:
        return DiarizationBackendStatus(
            available=False,
            backend="pyannote",
            detail=(
                "pyannote.audio is installed, but gated Hugging Face speaker diarization models require "
                "accepting upstream terms and providing a Hugging Face token. Ordinary subtitles and "
                "manual/track speaker assignment do not require an account."
            ),
            requires_auth=True,
        )

    return DiarizationBackendStatus(
        available=False,
        backend="unavailable",
        detail=(
            "Optional automatic speaker diarization model is not installed. "
            "Manual speaker assignment and multi-track voice identification work without extra downloads."
        ),
        requires_auth=False,
    )


def ensure_track_speaker(
    state: ManualSubtitleState,
    track: AudioTrack,
    track_order: int,
) -> SpeakerProfile:
    """Return or create a deterministic SpeakerProfile bound to an isolated audio track."""
    for existing in state.speakers:
        if existing.track_index == track.index:
            return existing
    speaker_id = f"spk_track_{track.index}"
    existing_by_id = state.speaker(speaker_id)
    if existing_by_id is not None:
        return existing_by_id
    label = track.title.strip()
    display = f"Speaker {track_order} ({label})" if label else f"Speaker {track_order} (Track {track_order})"
    lane = _PREFERRED_LANES[(track_order - 1) % len(_PREFERRED_LANES)]
    return create_speaker(
        state,
        name=display,
        default_lane=lane,
        origin="track",
        track_index=track.index,
        speaker_id=speaker_id,
    )


def _cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    import numpy as np

    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na <= 1e-8 or nb <= 1e-8:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


def _agglomerative_cosine_cluster(
    embeddings: list[np.ndarray],
    *,
    threshold: float = 0.62,
    max_speakers: int = 6,
) -> tuple[list[int], dict[int, np.ndarray]]:
    """Deterministic greedy-agglomerative cosine clustering over L2-normalized embeddings."""
    import numpy as np

    if not embeddings:
        return [], {}
    clusters: list[list[int]] = [[i] for i in range(len(embeddings))]

    def centroid(indices: list[int]) -> np.ndarray:
        vec = np.mean([embeddings[i] for i in indices], axis=0)
        norm = float(np.linalg.norm(vec))
        return vec / norm if norm > 1e-8 else vec

    while len(clusters) > 1:
        best_sim = -1.0
        best_pair = (0, 1)
        cents = [centroid(c) for c in clusters]
        for i in range(len(clusters)):
            for j in range(i + 1, len(clusters)):
                sim = _cosine_similarity(cents[i], cents[j])
                if sim > best_sim:
                    best_sim = sim
                    best_pair = (i, j)
        if best_sim < threshold and len(clusters) <= max_speakers:
            break
        i, j = best_pair
        clusters[i] = clusters[i] + clusters[j]
        clusters.pop(j)

    # Order clusters deterministically by earliest segment index
    clusters.sort(key=lambda c: min(c))
    labels = [0] * len(embeddings)
    final_centroids: dict[int, np.ndarray] = {}
    for cid, members in enumerate(clusters):
        final_centroids[cid] = centroid(members)
        for idx in members:
            labels[idx] = cid
    return labels, final_centroids


def _load_wav_mono_f32(wav_path: Path) -> tuple[np.ndarray, int]:
    import wave
    import numpy as np

    with wave.open(str(wav_path), "rb") as wf:
        rate = wf.getframerate()
        channels = wf.getnchannels()
        width = wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())
    if width != 2:
        raise ValueError(f"Expected 16-bit PCM WAV, got {width * 8}-bit.")
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    return samples, rate


def _compute_log_fbank_80(audio: np.ndarray, sample_rate: int = 16000) -> np.ndarray:
    """Compute 80-bin log Mel filterbank features using NumPy for ONNX speaker embedding models."""
    import numpy as np

    frame_len = int(round(0.025 * sample_rate))
    frame_step = int(round(0.010 * sample_rate))
    n_fft = 512
    n_mels = 80
    if len(audio) < frame_len:
        audio = np.pad(audio, (0, frame_len - len(audio)))
    num_frames = 1 + (len(audio) - frame_len) // frame_step
    indices = (
        np.tile(np.arange(0, frame_len), (num_frames, 1))
        + np.tile(np.arange(0, num_frames * frame_step, frame_step), (frame_len, 1)).T
    )
    frames = audio[indices] * np.hamming(frame_len).astype(np.float32)
    mag = np.abs(np.fft.rfft(frames, n=n_fft)) ** 2
    low_mel = 0.0
    high_mel = 2595.0 * np.log10(1.0 + (sample_rate / 2.0) / 700.0)
    mel_points = np.linspace(low_mel, high_mel, n_mels + 2)
    hz_points = 700.0 * (10.0 ** (mel_points / 2595.0) - 1.0)
    bins = np.floor((n_fft + 1) * hz_points / sample_rate).astype(int)
    fbank = np.zeros((n_mels, n_fft // 2 + 1), dtype=np.float32)
    for m in range(1, n_mels + 1):
        left, center, right = bins[m - 1], bins[m], bins[m + 1]
        for k in range(left, center):
            if center > left:
                fbank[m - 1, k] = (k - left) / (center - left)
        for k in range(center, right):
            if right > center:
                fbank[m - 1, k] = (right - k) / (right - center)
    energies = np.maximum(np.dot(mag, fbank.T), 1e-10)
    feats = np.log(energies).astype(np.float32)
    feats -= feats.mean(axis=0, keepdims=True)
    return feats


def diarize_clip_segments(
    segments: Sequence[TranscriptSegment],
    wav_path: Path,
    *,
    extract_origin_ms: int,
    state: ManualSubtitleState,
    clip_label: str,
    manager: ProcessManager,
    existing_centroids: dict[str, tuple[float, ...]] | None = None,
    model_dir: Path | None = None,
    log: Callable[[str], None] | None = None,
) -> DiarizationResult:
    """Attempt optional local speaker diarization on transcribed segments.

    Never fabricates mock speaker labels: if no real diarization model is
    installed, returns `assigned=False` with a clear warning so basic captions
    continue normally.
    """
    manager.check_cancelled()
    status = inspect_diarization_backend(model_dir=model_dir)
    if not status.available or status.backend != "onnx_embedding":
        return DiarizationResult(
            segments=tuple(segments),
            assigned=False,
            backend=status.backend,
            warnings=(status.detail,),
        )
    if not segments:
        return DiarizationResult(segments=(), assigned=False, backend=status.backend)

    try:
        import numpy as np
        import onnxruntime as ort

        audio, rate = _load_wav_mono_f32(wav_path)
        session = ort.InferenceSession(status.model_path, providers=["CPUExecutionProvider"])
        input_meta = session.get_inputs()[0]
        input_name = input_meta.name

        embeddings: list[np.ndarray] = []
        valid_indices: list[int] = []
        for idx, seg in enumerate(segments):
            manager.check_cancelled()
            rel_s = max(0.0, (seg.source_start_ms - extract_origin_ms) / 1000.0)
            rel_e = max(rel_s, (seg.source_end_ms - extract_origin_ms) / 1000.0)
            i0 = max(0, min(len(audio), int(round(rel_s * rate))))
            i1 = max(i0, min(len(audio), int(round(rel_e * rate))))
            if i1 - i0 < int(0.30 * rate):
                continue
            feats = _compute_log_fbank_80(audio[i0:i1], rate)
            inp = feats[np.newaxis, :, :]
            out = session.run(None, {input_name: inp})[0]
            emb = np.asarray(out, dtype=np.float32).reshape(-1)
            norm = float(np.linalg.norm(emb))
            if norm > 1e-8:
                embeddings.append(emb / norm)
                valid_indices.append(idx)

        if not embeddings:
            return DiarizationResult(
                segments=tuple(segments),
                assigned=False,
                backend=status.backend,
                warnings=("Audio segments were too short for reliable speaker embedding extraction.",),
            )

        labels, clip_centroids = _agglomerative_cosine_cluster(embeddings)
        merged_centroids = dict(existing_centroids or {})
        cluster_to_speaker: dict[int, SpeakerProfile] = {}
        created: list[SpeakerProfile] = []

        for cid, cvec in clip_centroids.items():
            matched_id: str | None = None
            best_sim = 0.65
            for existing_id, ref_tuple in merged_centroids.items():
                ref = np.asarray(ref_tuple, dtype=np.float32)
                if ref.shape == cvec.shape:
                    sim = _cosine_similarity(cvec, ref)
                    if sim >= best_sim:
                        best_sim = sim
                        matched_id = existing_id
            if matched_id and (existing_spk := state.speaker(matched_id)) is not None:
                cluster_to_speaker[cid] = existing_spk
            else:
                lane = _PREFERRED_LANES[len([s for s in state.speakers if s.id != UNKNOWN_SPEAKER_ID]) % len(_PREFERRED_LANES)]
                spk = create_speaker(state, default_lane=lane, origin="diarization")
                cluster_to_speaker[cid] = spk
                created.append(spk)
                merged_centroids[spk.id] = tuple(float(x) for x in cvec.tolist())

        updated_segments = list(segments)
        for seg_idx, cid in zip(valid_indices, labels):
            spk = cluster_to_speaker[cid]
            sim = _cosine_similarity(embeddings[valid_indices.index(seg_idx)], clip_centroids[cid])
            seg = updated_segments[seg_idx]
            updated_segments[seg_idx] = TranscriptSegment(
                id=seg.id,
                source_start_ms=seg.source_start_ms,
                source_end_ms=seg.source_end_ms,
                clip_start_ms=seg.clip_start_ms,
                clip_end_ms=seg.clip_end_ms,
                text=seg.text,
                words=seg.words,
                speaker_id=spk.id,
                confidence=seg.confidence,
                speaker_confidence=max(0.0, min(1.0, round((sim + 1.0) / 2.0, 3))),
                original_text=seg.original_text,
                edited=seg.edited,
            )

        if log:
            log(f"Diarized {clip_label}: {len(cluster_to_speaker)} speaker(s) via {status.backend}")
        return DiarizationResult(
            segments=tuple(updated_segments),
            assigned=True,
            backend=status.backend,
            speakers_created=tuple(created),
            centroids=merged_centroids,
        )
    except Exception as error:
        return DiarizationResult(
            segments=tuple(segments),
            assigned=False,
            backend=status.backend,
            warnings=(f"Optional speaker diarization failed ({error}); kept ordinary captions.",),
        )


def reconcile_cross_clip_speakers(
    state: ManualSubtitleState,
    clip_speaker_pairs: Sequence[tuple[str, str]],
) -> int:
    """Explicitly reconcile (merge) speaker IDs identified across separate clips."""
    from .manual_subtitles import merge_speakers

    total = 0
    for src_id, dst_id in clip_speaker_pairs:
        total += merge_speakers(state, src_id, dst_id)
    ensure_unknown_speaker(state)
    return total
