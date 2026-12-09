"""Selected-range context builder, lightweight audio feature analyzer, asset retriever, and optional frame sampler.

Privacy & performance guarantees:
  - Processes ONLY selected clip ranges (never full source recordings).
  - Never emits absolute local file paths, credentials, or raw full-res video.
  - Uses neutral speaker identifiers in external AI payloads.
  - Visual frame sampling runs ONLY when mode == 'visual' AND visual_frames_approved is True.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from ..manual_assets import AssetLibrary
from ..manual_editing_plan import (
    EFFECT_REGISTRY,
    TRANSITION_REGISTRY,
    export_capability_catalog,
)
from ..process import ProcessManager, find_media_tool
from .policies import (
    DIRECTOR_BUDGET_BY_INTENSITY,
    DirectorBudgetConfig,
    DirectorPermissions,
    DirectorSnapshotMeta,
    POLICY_VERSION,
    PROMPT_VERSION,
)

if TYPE_CHECKING:
    from ..manual_project import ClipRange, ManualProject

# Contextual Indonesian + English gaming cue map for lightweight asset shortlist retrieval ONLY
# (never forces effects; only retrieves relevant candidate assets from the local library!)
_ASSET_CUE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "impact": ("anjir", "woy", "gila", "astaga", "kaget", "boom", "ledak", "headshot", "knock", "hit", "punch", "shock", "what"),
    "comedy": ("wkwk", "haha", "lucu", "ngakak", "kocak", "bro", "bang", "anjay", "lol", "lmao", "pop"),
    "failure": ("mati", "gagal", "kalah", "fail", "knock", "jatuh", "salah", "rip", "yah", "aduh", "oof", "blunder", "miss"),
    "tension": ("belakang", "awas", "musuh", "enemy", "spot", "alert", "ding", "hati-hati", "diam", "wait", "tunggu"),
    "transition": ("next", "lanjut", "pindah", "rush", "push", "gas", "go", "whoosh"),
    "annotations": ("apa", "mana", "kok", "kenapa", "hah", "what", "huh", "confused", "question", "kaget", "woy", "exclamation"),
    "pointers": ("situ", "sana", "lihat", "tuh", "ini", "arrow", "pointer", "cursor", "circle", "target", "focus"),
    "speed_lines": ("lari", "kabur", "rush", "gas", "cepat", "fast", "anime", "action", "panic", "panik"),
    "reaction": ("anjir", "gila", "parah", "kok", "serius", "bro", "reaction", "meme", "shock", "wow"),
}

_TOKEN_WORD_RE = re.compile(r"[a-zA-Z0-9_']+")


@dataclass(frozen=True)
class SampledFrame:
    frame_id: str
    clip_id: str
    clip_ms: int
    width: int
    height: int
    mime_type: str
    jpeg_bytes: bytes


@dataclass(frozen=True)
class DirectorRequestEstimate:
    selected_clips: int
    selected_duration_ms: int
    transcript_segments: int
    speaker_count: int
    available_effects: int
    available_transitions: int
    asset_shortlist_count: int
    estimated_input_tokens: int
    max_output_tokens: int
    estimated_requests: int
    planned_frames: int
    mode: str
    cost_note: str


def compute_project_revisions(
    project: ManualProject,
    asset_library: AssetLibrary | None = None,
) -> dict[str, str]:
    """Compute deterministic lightweight revision hashes for stale-result & cache tracking."""
    src = project.source
    src_sig = (
        f"{src.size_bytes}:{src.modified_ns}:{src.duration_ms}:{src.width}x{src.height}"
        if src else "no_source"
    )
    clip_raw = [(c.id, c.start_ms, c.end_ms) for c in project.clips]
    clip_rev = hashlib.sha256(json.dumps(clip_raw).encode("utf-8")).hexdigest()[:16]

    sub_raw = [
        (e.id, e.clip_id, e.start_ms, e.end_ms, e.text, e.speaker_id, e.enabled)
        for e in project.subtitles.events
    ]
    tx_rev = hashlib.sha256(json.dumps(sub_raw, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]

    asset_rev = "none"
    if asset_library is not None:
        a_rows = [(a.id, a.kind, a.checksum) for a in asset_library.list_assets(available_only=True)]
        asset_rev = hashlib.sha256(json.dumps(a_rows).encode("utf-8")).hexdigest()[:16]

    return {
        "source_signature": src_sig,
        "clip_revision": clip_rev,
        "transcript_revision": tx_rev,
        "asset_revision": asset_rev,
    }


def make_snapshot_meta(
    project: ManualProject,
    *,
    provider: str,
    model: str,
    mode: str,
    intensity: str,
    asset_library: AssetLibrary | None = None,
) -> DirectorSnapshotMeta:
    revs = compute_project_revisions(project, asset_library)
    return DirectorSnapshotMeta(
        project_id=project.id,
        source_signature=revs["source_signature"],
        clip_revision=revs["clip_revision"],
        transcript_revision=revs["transcript_revision"],
        composition_revision=project.editing_plan.composition_revision,
        provider=provider,
        model=model,
        mode=mode,
        intensity=intensity,
        prompt_version=PROMPT_VERSION,
        policy_version=POLICY_VERSION,
        asset_revision=revs["asset_revision"],
    )


def extract_clip_audio_features(
    project: ManualProject,
    clip: ClipRange,
    segments: Sequence[dict[str, Any]],
    manager: ProcessManager,
) -> tuple[str, dict[str, dict[str, Any]]]:
    """Extract lightweight local RMS/peak/pause/speech-rate features on ONE selected clip range ONLY.

    Uses FFmpeg seek pipe at 8 kHz mono PCM (zero temp files, zero heavyweight models).
    Returns `(audio_source_kind, {segment_id: features_dict})`.
    """
    source = project.source
    if source is None or not source.audio or not source.path.is_file():
        return "no_audio", {}

    sub_cfg = project.editing.subtitles
    if sub_cfg.speaker_id_mode == "tracks" and sub_cfg.track_speaker_indices:
        track_idx = sub_cfg.track_speaker_indices[0]
        audio_kind = "isolated_voice"
    elif sub_cfg.audio_track_index is not None and len(source.audio) > 1:
        track_idx = sub_cfg.audio_track_index
        audio_kind = "selected_track"
    else:
        track_idx = source.audio[0].index
        audio_kind = "mixed_audio" if len(source.audio) == 1 else "primary_track"

    ffmpeg = find_media_tool("ffmpeg")
    sr = 8000
    cmd = [
        ffmpeg, "-hide_banner", "-v", "error", "-nostdin",
        "-ss", f"{clip.start_ms / 1000.0:.4f}",
        "-t", f"{clip.duration_ms / 1000.0:.4f}",
        "-i", str(source.media_path),
        "-map", f"0:{track_idx}",
        "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "pipe:1",
    ]
    manager.check_cancelled()
    try:
        import numpy as np

        proc = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15, check=False,
        )
        pcm = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    except Exception:
        return audio_kind, {}

    if pcm.size < 80:
        return audio_kind, {}

    clip_rms = float(np.sqrt(np.mean(pcm * pcm))) + 1e-6
    out: dict[str, dict[str, Any]] = {}
    ordered = sorted(segments, key=lambda s: (int(s["start_ms"]), int(s["end_ms"])))
    for i, seg in enumerate(ordered):
        s_ms = max(0, int(seg["start_ms"]))
        e_ms = max(s_ms + 1, int(seg["end_ms"]))
        i0 = min(pcm.size - 1, int(s_ms * sr / 1000))
        i1 = min(pcm.size, max(i0 + 1, int(e_ms * sr / 1000)))
        chunk = pcm[i0:i1]
        seg_rms = float(np.sqrt(np.mean(chunk * chunk))) + 1e-6
        seg_peak = float(np.max(np.abs(chunk))) + 1e-6
        ratio = seg_rms / clip_rms
        rel_energy = "high" if ratio >= 1.38 else ("low" if ratio <= 0.65 else "medium")

        prev_end = int(ordered[i - 1]["end_ms"]) if i > 0 else 0
        next_start = int(ordered[i + 1]["start_ms"]) if i + 1 < len(ordered) else clip.duration_ms
        pause_before = max(0, s_ms - prev_end)
        pause_after = max(0, next_start - e_ms)

        words = seg.get("words") or ()
        dur_s = max(0.1, (e_ms - s_ms) / 1000.0)
        word_count = len(words) if words else len(_TOKEN_WORD_RE.findall(str(seg.get("text") or "")))
        wps = word_count / dur_s
        if word_count <= 0:
            speech_rate = "unknown"
        elif wps >= 3.4:
            speech_rate = "fast"
        elif wps <= 1.5:
            speech_rate = "slow"
        else:
            speech_rate = "normal"

        out[str(seg["id"])] = {
            "audio_source_kind": audio_kind,
            "relative_energy": rel_energy,
            "rms_dbfs": round(20.0 * math.log10(seg_rms), 1),
            "peak_dbfs": round(20.0 * math.log10(seg_peak), 1),
            "pause_before_ms": pause_before,
            "pause_after_ms": pause_after,
            "speech_rate": speech_rate,
        }
    return audio_kind, out


def shortlist_assets(
    asset_library: AssetLibrary | None,
    transcript_texts: Sequence[str],
    *,
    allow_overlays: bool = True,
    allow_sfx: bool = True,
    max_candidates: int = 12,
    recently_used_ids: Mapping[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Deterministically retrieve a bounded, relevant asset shortlist (IDs + compact metadata ONLY, zero paths)."""
    if asset_library is None or (not allow_overlays and not allow_sfx) or max_candidates <= 0:
        return []

    allowed_kinds: set[str] = set()
    if allow_overlays:
        allowed_kinds.update({"graphic", "image", "video"})
    if allow_sfx:
        allowed_kinds.add("audio")

    available = [a for a in asset_library.list_assets(available_only=True) if a.kind in allowed_kinds]
    if not available:
        return []

    joined = " ".join(transcript_texts).casefold()
    words = set(_TOKEN_WORD_RE.findall(joined))
    used = recently_used_ids or {}

    scored: list[tuple[float, str, Any]] = []
    for asset in available:
        score = 1.0
        # Direct match against asset name/tags/category
        hay_tokens = set(_TOKEN_WORD_RE.findall(f"{asset.name} {asset.category} {' '.join(asset.tags)} {asset.description}".casefold()))
        score += 3.0 * len(words & hay_tokens)
        # Contextual ID/EN gaming category cues
        for cat_key, cues in _ASSET_CUE_KEYWORDS.items():
            if asset.category == cat_key or cat_key in asset.tags:
                matches = sum(1 for cue in cues if cue in joined)
                score += 1.8 * min(3, matches)
        # Prefer slight variation against heavily reused assets
        score -= 0.4 * float(used.get(asset.id, 0))
        scored.append((score, asset.id, asset))

    scored.sort(key=lambda r: (-r[0], r[1]))

    # Keep balanced mix of audio & visual assets when both are allowed
    chosen: list[Any] = []
    if allow_overlays and allow_sfx:
        half = max(1, max_candidates // 2)
        vis = [a for _, _, a in scored if a.kind != "audio"][:half]
        aud = [a for _, _, a in scored if a.kind == "audio"][: max_candidates - len(vis)]
        chosen = vis + aud
        if len(chosen) < max_candidates:
            seen = {a.id for a in chosen}
            for _, _, a in scored:
                if a.id not in seen:
                    chosen.append(a)
                    seen.add(a.id)
                    if len(chosen) >= max_candidates:
                        break
    else:
        chosen = [a for _, _, a in scored[:max_candidates]]

    return [
        {
            "asset_id": a.id,
            "type": a.kind,
            "name": a.name,
            "category": a.category,
            "tags": list(a.tags[:6]),
            "duration_ms": a.duration_ms,
        }
        for a in chosen
    ]


def build_capability_subset(
    *,
    capabilities: Any = None,
    permissions: DirectorPermissions,
    reduced_flash: bool = False,
) -> dict[str, Any]:
    """Build a compact runtime-verified capability catalog derived directly from Phase 3 registries."""
    from ..manual_subtitles import SUBTITLE_ANIMATIONS

    full = export_capability_catalog(asset_library=None, capabilities=capabilities)
    out: dict[str, Any] = {
        "catalog_version": full["catalog_version"],
        "time_unit": "ms",
        "reduced_flash": reduced_flash,
        "supported_effects": [],
        "supported_transitions": [],
        "supported_subtitle_animations": list(SUBTITLE_ANIMATIONS) if permissions.subtitle_enhancements else [],
    }
    if permissions.visual_effects:
        for fx in full["effects"]:
            if not fx["runtime_available"]:
                continue
            params_compact = {
                p["name"]: {
                    k: v for k, v in (
                        ("type", p["type"]),
                        ("default", p["default"]),
                        ("min", p["min"]),
                        ("max", p["max"]),
                        ("choices", p["choices"]),
                    ) if v is not None
                }
                for p in fx["parameters"]
            }
            out["supported_effects"].append({
                "id": fx["id"],
                "category": fx["category"],
                "use_cases": fx["use_cases"],
                "min_ms": fx["min_duration_ms"],
                "max_ms": fx["max_duration_ms"],
                "conflict_group": fx["conflict_group"],
                "params": params_compact,
            })
    if permissions.transitions:
        for tr in full["transitions"]:
            if not tr["runtime_available"]:
                continue
            out["supported_transitions"].append({
                "id": tr["id"],
                "overlaps": tr["overlaps"],
                "min_ms": tr["min_duration_ms"],
                "max_ms": tr["max_duration_ms"],
            })
    return out


def sample_candidate_frames(
    project: ManualProject,
    clips: Sequence[ClipRange],
    candidate_points: Sequence[tuple[str, int]],
    *,
    budget: DirectorBudgetConfig,
    permissions: DirectorPermissions,
    manager: ProcessManager,
    max_side: int = 480,
) -> list[SampledFrame]:
    """Decode bounded <=480p JPEG frames from selected clip ranges ONLY when explicitly approved."""
    if not permissions.visual_frames_approved:
        return []
    source = project.source
    if source is None or not source.path.is_file():
        return []

    clip_map = {c.id: c for c in clips}
    capped_points = list(candidate_points)[: max(0, int(budget.max_sampled_frames))]
    if not capped_points:
        return []

    import av
    import cv2

    frames: list[SampledFrame] = []
    with av.open(str(source.media_path)) as container:
        if not container.streams.video:
            return []
        stream = container.streams.video[0]
        tb = stream.time_base
        for clip_id, clip_ms in capped_points:
            manager.check_cancelled()
            clip = clip_map.get(clip_id)
            if clip is None:
                continue
            safe_local_ms = max(0, min(clip.duration_ms - 1, int(clip_ms)))
            abs_ms = clip.start_ms + safe_local_ms
            try:
                if tb:
                    seek_pts = max(0, int((abs_ms / 1000.0) / float(tb)))
                    container.seek(seek_pts, stream=stream, backward=True)
                decoded = None
                for vf in container.decode(stream):
                    manager.check_cancelled()
                    decoded = vf
                    if vf.time is not None and vf.time * 1000.0 >= abs_ms - 40:
                        break
                if decoded is None:
                    continue
                rgb = decoded.to_ndarray(format="rgb24")
                h, w = rgb.shape[:2]
                scale = min(1.0, max_side / max(1, max(w, h)))
                nw, nh = max(32, round(w * scale)), max(32, round(h * scale))
                resized = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_AREA) if scale < 1.0 else rgb
                ok, enc = cv2.imencode(".jpg", cv2.cvtColor(resized, cv2.COLOR_RGB2BGR), [int(cv2.IMWRITE_JPEG_QUALITY), 72])
                if not ok:
                    continue
                fid = f"frm_{clip.id[:8]}_{safe_local_ms}"
                frames.append(SampledFrame(
                    frame_id=fid,
                    clip_id=clip.id,
                    clip_ms=safe_local_ms,
                    width=nw,
                    height=nh,
                    mime_type="image/jpeg",
                    jpeg_bytes=enc.tobytes(),
                ))
            except Exception:
                continue
    return frames


def build_director_context(
    project: ManualProject,
    *,
    target_clips: Sequence[ClipRange] | None = None,
    include_audio_features: bool = True,
    sampled_frames: Sequence[SampledFrame] = (),
    manager: ProcessManager | None = None,
) -> dict[str, Any]:
    """Build deterministic, selected-range-only, privacy-safe JSON context payload (ZERO local file paths!)."""
    clips = tuple(target_clips) if target_clips is not None else tuple(project.clips)
    mgr = manager or ProcessManager()

    # Map real speaker IDs to neutral privacy-safe IDs (`speaker_1`, `speaker_2`, ...)
    speaker_alias: dict[str, str] = {}
    speaker_idx = 1
    for sp in project.subtitles.speakers:
        if sp.id == "unknown":
            speaker_alias[sp.id] = "unknown"
        else:
            speaker_alias[sp.id] = f"speaker_{speaker_idx}"
            speaker_idx += 1

    clip_entries: list[dict[str, Any]] = []
    frame_by_clip: dict[str, list[dict[str, Any]]] = {}
    for fr in sampled_frames:
        frame_by_clip.setdefault(fr.clip_id, []).append({
            "frame_id": fr.frame_id,
            "clip_ms": fr.clip_ms,
            "width": fr.width,
            "height": fr.height,
        })

    for order_idx, clip in enumerate(clips):
        mgr.check_cancelled()
        # Prefer user-edited SubtitleEvents; fall back to raw ClipTranscriptRecord segments if events absent
        sub_events = project.subtitles.events_for_clip(clip.id, enabled_only=True)
        seg_entries: list[dict[str, Any]] = []
        if sub_events:
            for ev in sub_events:
                sp_code = speaker_alias.get(ev.speaker_id, "unknown")
                row: dict[str, Any] = {
                    "id": ev.id,
                    "speaker_id": sp_code,
                    "start_ms": ev.start_ms,
                    "end_ms": ev.end_ms,
                    "text": ev.text,
                    "user_edited": bool(ev.edited),
                }
                if ev.has_word_timing and ev.words and len(ev.words) <= 18:
                    row["words"] = [
                        {"t": w.text, "s": w.start_ms, "e": w.end_ms}
                        for w in ev.words
                    ]
                seg_entries.append(row)
        else:
            rec = next((r for r in project.subtitles.transcripts if r.clip_id == clip.id), None)
            if rec:
                for seg in rec.segments:
                    seg_entries.append({
                        "id": seg.id,
                        "speaker_id": "unknown",
                        "start_ms": seg.start_ms,
                        "end_ms": seg.end_ms,
                        "text": seg.text,
                        "user_edited": False,
                    })

        audio_kind = "no_audio"
        if include_audio_features and seg_entries:
            audio_kind, feat_map = extract_clip_audio_features(project, clip, seg_entries, mgr)
            for row in seg_entries:
                if row["id"] in feat_map:
                    row["audio"] = feat_map[row["id"]]

        # Summarize locked / manual existing events so AI avoids colliding with user-authored work
        existing_locked = [
            {"kind": "fx", "type": e.effect_type, "start_ms": e.start_ms, "duration_ms": e.duration_ms, "locked": e.locked}
            for e in project.editing_plan.effects
            if e.enabled and e.clip_id == clip.id and (e.locked or e.origin == "manual")
        ] + [
            {"kind": "ov", "asset_id": o.asset_id, "start_ms": o.start_ms, "duration_ms": o.duration_ms, "locked": o.locked}
            for o in project.editing_plan.overlays
            if o.enabled and o.clip_id == clip.id and (o.locked or o.origin == "manual")
        ] + [
            {"kind": "au", "asset_id": a.asset_id, "start_ms": a.start_ms, "locked": a.locked}
            for a in project.editing_plan.audio_events
            if a.enabled and a.clip_id == clip.id and (a.locked or a.origin == "manual")
        ]

        clip_entries.append({
            "clip_id": clip.id,
            "order_index": order_idx,
            "duration_ms": clip.duration_ms,
            "audio_source_kind": audio_kind,
            "segments": seg_entries,
            "existing_protected_events": existing_locked,
            "sampled_frames": frame_by_clip.get(clip.id, []),
        })

    return {
        "project_id": project.id,
        "composition_revision": project.editing_plan.composition_revision,
        "editing_preset": project.editing.preset,
        "intensity": project.editing_plan.intensity,
        "selected_clip_count": len(clips),
        "selected_duration_ms": sum(c.duration_ms for c in clips),
        "adjacent_boundaries": [
            {"from_clip_id": clips[i].id, "to_clip_id": clips[i + 1].id}
            for i in range(len(clips) - 1)
        ],
        "clips": clip_entries,
    }


def pick_visual_candidate_points(
    context_payload: Mapping[str, Any],
    *,
    budget: DirectorBudgetConfig,
) -> list[tuple[str, int]]:
    """Select up to `max_sampled_frames` bounded timestamps around high-energy or reaction segments."""
    scored: list[tuple[float, str, int, int]] = []
    for clip in context_payload.get("clips", ()):
        cid = str(clip["clip_id"])
        dur = int(clip["duration_ms"])
        segs = clip.get("segments") or ()
        if not segs:
            # Visual-only clip: sample midpoint only
            scored.append((1.0, cid, dur // 2, dur))
            continue
        for seg in segs:
            score = 1.0
            au = seg.get("audio") or {}
            if au.get("relative_energy") == "high":
                score += 2.5
            if int(au.get("pause_after_ms") or 0) >= 500:
                score += 1.0
            txt = str(seg.get("text") or "").casefold()
            if any(w in txt for w in ("!", "?", "anjir", "woy", "lihat", "mana", "belakang", "gila")):
                score += 1.5
            mid_ms = (int(seg["start_ms"]) + int(seg["end_ms"])) // 2
            scored.append((score, cid, mid_ms, dur))

    scored.sort(key=lambda r: -r[0])
    points: list[tuple[str, int]] = []
    per_cand = max(1, min(3, int(budget.max_frames_per_candidate)))
    offsets = (0,) if per_cand == 1 else ((-400, 0) if per_cand == 2 else (-500, 0, 500))
    for _score, cid, center_ms, dur in scored:
        for off in offsets:
            if len(points) >= budget.max_sampled_frames:
                return points
            t_ms = max(0, min(dur - 1, center_ms + off))
            if (cid, t_ms) not in points:
                points.append((cid, t_ms))
    return points


def estimate_tokens_conservative(text: str, *, frame_count: int = 0) -> int:
    """Conservative token estimate (~3.5 chars/token + ~260 tokens per low-res 480p image)."""
    text_est = max(1, math.ceil(len(text) / 3.5))
    return text_est + (max(0, int(frame_count)) * 260)


def estimate_director_request(
    project: ManualProject,
    *,
    asset_library: AssetLibrary | None = None,
    capabilities: Any = None,
    mode: str = "text",
    permissions: DirectorPermissions | None = None,
    budget: DirectorBudgetConfig | None = None,
) -> DirectorRequestEstimate:
    """Compute a transparent, zero-network pre-run summary & conservative token estimate."""
    perms = permissions or DirectorPermissions()
    bcfg = budget or DirectorBudgetConfig()
    cap_sub = build_capability_subset(
        capabilities=capabilities, permissions=perms, reduced_flash=project.editing_plan.reduced_flash,
    )
    texts = [e.text for e in project.subtitles.events if e.enabled]
    shortlist = shortlist_assets(
        asset_library, texts, allow_overlays=perms.overlays, allow_sfx=perms.sound_effects,
        max_candidates=bcfg.max_asset_candidates,
    )
    ctx = build_director_context(project, include_audio_features=False)
    serialized = json.dumps({"cap": cap_sub, "assets": shortlist, "ctx": ctx}, ensure_ascii=False)
    planned_frames = (
        min(bcfg.max_sampled_frames, max(1, len(project.clips) * min(3, bcfg.max_frames_per_candidate)))
        if (mode == "visual" and perms.visual_frames_approved)
        else 0
    )
    est_tokens = estimate_tokens_conservative(serialized, frame_count=planned_frames) + 420  # system prompt overhead
    est_reqs = max(1, min(bcfg.max_requests, math.ceil(est_tokens / max(1000, bcfg.max_input_tokens))))
    seg_count = sum(len(c["segments"]) for c in ctx["clips"])
    speakers = {e.speaker_id for e in project.subtitles.events if e.enabled and e.speaker_id}
    return DirectorRequestEstimate(
        selected_clips=len(project.clips),
        selected_duration_ms=project.total_ms,
        transcript_segments=seg_count,
        speaker_count=len(speakers),
        available_effects=len(cap_sub["supported_effects"]),
        available_transitions=len(cap_sub["supported_transitions"]),
        asset_shortlist_count=len(shortlist),
        estimated_input_tokens=est_tokens,
        max_output_tokens=bcfg.max_output_tokens,
        estimated_requests=est_reqs,
        planned_frames=planned_frames,
        mode=mode,
        cost_note="Provider-dependent (pricing not reported)",
    )
