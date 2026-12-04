"""Mandatory Phase 2 unit, persistence, styling, speaker, timestamp, and export contract tests."""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path

import pytest

from autoclip_studio.manual_export import LOSSLESS, validate_export
from autoclip_studio.manual_files import (
    SCHEMA_VERSION,
    load_project,
    project_from_record,
    project_record,
    save_project,
)
from autoclip_studio.manual_project import AudioTrack, ClipRange, ManualProject, MediaSource, SelectionState
from autoclip_studio.manual_speakers import (
    diarize_clip_segments,
    ensure_track_speaker,
    inspect_diarization_backend,
    reconcile_cross_clip_speakers,
)
from autoclip_studio.manual_subtitle_renderer import (
    PRESET_SPECS,
    escape_ass_text,
    layout_subtitle_events,
    resolve_subtitle_font,
    resolve_subtitle_style,
    write_composed_ass,
    write_manual_ass,
)
from autoclip_studio.manual_subtitles import (
    ClipTranscriptRecord,
    EmphasisSpan,
    ManualSubtitleState,
    SubtitleEvent,
    SubtitleHistory,
    SubtitlePositionOverride,
    TranscriptSegment,
    UNKNOWN_SPEAKER_ID,
    WordTiming,
    add_manual_event,
    clip_raw_segments_to_range,
    clip_to_composition_ms,
    clip_to_source_ms,
    create_speaker,
    edit_event_text,
    edit_event_timing,
    ensure_unknown_speaker,
    import_srt_to_manual,
    map_events_to_composition,
    merge_events,
    merge_speakers,
    reassign_event_speaker,
    rename_speaker,
    restore_event_original_text,
    segment_transcript_to_events,
    source_to_clip_ms,
    split_event,
    update_speaker_style,
    validate_subtitle_events,
    write_clip_srt,
    write_composed_srt,
)
from autoclip_studio.manual_transcription import (
    ManualTranscriptCache,
    build_audio_window,
    resolve_transcription_tracks,
)
from autoclip_studio.process import ProcessManager


def _make_source(tmp_path: Path, *, duration_ms: int = 120_000, tracks: int = 2) -> MediaSource:
    audio = tuple(
        AudioTrack(i + 1, "aac", 48000, 2, title="" if i == 0 else f"Voice {i}", language="id" if i == 0 else "en", default=(i == 0))
        for i in range(tracks)
    )
    return MediaSource(
        path=tmp_path / "gameplay.mp4",
        duration_ms=duration_ms,
        width=1920,
        height=1080,
        nominal_fps=60.0,
        size_bytes=123456,
        modified_ns=999,
        container="mov,mp4,m4a,3gp,3g2,mj2",
        codec="h264",
        audio=audio,
    )


def _clip(idx: int, start_ms: int, end_ms: int, name: str = "") -> ClipRange:
    return ClipRange(f"{idx:032x}", name or f"Clip {idx}", start_ms, end_ms)


# ===========================================================================
# 1. Timestamp tests
# ===========================================================================

def test_three_domain_timestamps_reordered_repeated_overlapping_and_phase3_overlap(tmp_path: Path) -> None:
    project = ManualProject(_make_source(tmp_path))
    c_a = _clip(1, 16_000, 26_000, "Clip A")  # 10s
    c_b = _clip(2, 2_000, 7_000, "Clip B")    # 5s
    c_rep = _clip(3, 16_000, 22_000, "Clip A Repeat")  # overlapping/repeated source range!
    project.clips = (c_b, c_a, c_rep)

    assert source_to_clip_ms(18_400, c_a.start_ms) == 2_400
    assert clip_to_source_ms(2_400, c_a.start_ms) == 18_400

    ev_a = add_manual_event(project.subtitles, c_a, "WOY ADA ORANG!", 2_400, 4_800)
    ev_b = add_manual_event(project.subtitles, c_b, "READY!", 1_000, 2_500)
    ev_r = add_manual_event(project.subtitles, c_rep, "REPEAT!", 500, 1_500)

    composed = map_events_to_composition(project)
    by_id = {item.event.id: item for item in composed}
    assert (by_id[ev_b.id].composed_start_ms, by_id[ev_b.id].composed_end_ms) == (1_000, 2_500)
    # c_a follows 5_000 ms c_b -> 5000 + 2400 = 7400
    assert (by_id[ev_a.id].composed_start_ms, by_id[ev_a.id].composed_end_ms) == (7_400, 9_800)
    assert (by_id[ev_a.id].source_start_ms, by_id[ev_a.id].source_end_ms) == (18_400, 20_800)
    # c_rep follows 15_000 ms -> 15000 + 500 = 15500
    assert (by_id[ev_r.id].composed_start_ms, by_id[ev_r.id].composed_end_ms) == (15_500, 16_500)

    # Reorder c_a to front WITHOUT re-transcribing: composition offsets update cleanly!
    project.clips = (c_a, c_b, c_rep)
    reordered = {item.event.id: item for item in map_events_to_composition(project)}
    assert (reordered[ev_a.id].composed_start_ms, reordered[ev_a.id].composed_end_ms) == (2_400, 4_800)
    assert (reordered[ev_b.id].composed_start_ms, reordered[ev_b.id].composed_end_ms) == (11_000, 12_500)
    assert clip_to_composition_ms(1_000, c_b.id, project.composition()) == 11_000

    # Future Phase 3 transition overlap contract (300 ms crossfade between clip 0 and clip 1)
    overlapped = {item.event.id: item for item in map_events_to_composition(project, transition_overlaps_ms=(300, 0))}
    assert overlapped[ev_b.id].composed_start_ms == 10_700


def test_context_padding_boundary_clipping_and_adjacent_ranges(tmp_path: Path) -> None:
    src = _make_source(tmp_path, duration_ms=60_000)
    clip1 = _clip(1, 10_000, 20_000)
    clip2 = _clip(2, 20_000, 30_000)  # adjacent half-open [10s, 20s) and [20s, 30s)

    win = build_audio_window(src, clip1, src.audio[0], context_padding_ms=2000)
    assert (win.pad_start_ms, win.pad_end_ms) == (8_000, 22_000)
    # Clamping near 0
    win_start = build_audio_window(src, _clip(3, 500, 4_000), src.audio[0], context_padding_ms=2000)
    assert win_start.pad_start_ms == 0

    raw_segments = [
        # Entirely in leading context (8.0s - 9.5s) -> MUST be discarded
        {"start": 0.0, "end": 1.5, "text": "before clip", "words": [{"start": 0.0, "end": 1.5, "word": "before"}]},
        # Starts before 10s, continues inside clip1 -> edge word before 10s dropped, inside words kept
        {
            "start": 1.5, "end": 3.5, "text": "out inside clip",
            "words": [
                {"start": 1.5, "end": 2.02, "word": "out"},       # only 20ms inside clip -> edge bleed dropped!
                {"start": 2.10, "end": 2.80, "word": "inside"},
                {"start": 2.85, "end": 3.50, "word": "clip"},
            ],
        },
        # Exactly at boundary 20.0s (relative 12.0s from 8.0s) -> belongs ONLY to clip2, NOT clip1!
        {"start": 12.0, "end": 13.0, "text": "next clip", "words": [{"start": 12.0, "end": 13.0, "word": "next"}]},
    ]
    segs1, has_w1 = clip_raw_segments_to_range(
        raw_segments, extract_origin_ms=8_000, clip_start_ms=clip1.start_ms, clip_end_ms=clip1.end_ms,
    )
    assert has_w1
    assert len(segs1) == 1
    assert segs1[0].text == "inside clip"
    assert segs1[0].clip_start_ms >= 0 and segs1[0].clip_end_ms <= clip1.duration_ms
    assert segs1[0].source_start_ms == 10_100

    segs2, _ = clip_raw_segments_to_range(
        raw_segments, extract_origin_ms=8_000, clip_start_ms=clip2.start_ms, clip_end_ms=clip2.end_ms,
    )
    assert len(segs2) == 1
    assert segs2[0].text == "next"
    assert segs2[0].clip_start_ms == 0

    # Non-zero audio offset shifts timestamps deterministically
    segs_off, _ = clip_raw_segments_to_range(
        [{"start": 1.0, "end": 2.0, "text": "offset"}],
        extract_origin_ms=10_000, clip_start_ms=10_000, clip_end_ms=20_000, audio_offset_ms=250,
    )
    assert segs_off[0].clip_start_ms == 1_250 and segs_off[0].clip_end_ms == 2_250


def test_invalid_caption_duration_rejected(tmp_path: Path) -> None:
    project = ManualProject(_make_source(tmp_path))
    clip = _clip(1, 0, 5_000)
    project.clips = (clip,)
    with pytest.raises(ValueError):
        add_manual_event(project.subtitles, clip, "bad", 3_000, 3_000)
    with pytest.raises(ValueError):
        add_manual_event(project.subtitles, clip, "bad", -10, 1_000)
    with pytest.raises(ValueError):
        add_manual_event(project.subtitles, clip, "bad", 4_000, 6_000)


# ===========================================================================
# 2. Transcript, Word Timing, Segmentation, & Indonesian Gaming Language tests
# ===========================================================================

def test_transcript_word_validation_unicode_indonesian_and_segmentation() -> None:
    # Missing & invalid word timestamps -> safe segment fallback, NO fabricated word timestamps
    segs_missing, has_w_missing = clip_raw_segments_to_range(
        [{"start": 0.5, "end": 2.5, "text": "Anjir, woy! Knock satu di kanan, push bro!"}],
        extract_origin_ms=0, clip_start_ms=0, clip_end_ms=5_000,
    )
    assert not has_w_missing and segs_missing[0].words == ()
    assert segs_missing[0].confidence is None  # Never fabricated!

    segs_scrambled, has_w_scrambled = clip_raw_segments_to_range(
        [{
            "start": 0.5, "end": 2.0, "text": "one two",
            "words": [{"start": 1.5, "end": 1.8, "word": "one"}, {"start": 0.6, "end": 0.9, "word": "two"}],
        }],
        extract_origin_ms=0, clip_start_ms=0, clip_end_ms=5_000,
    )
    assert not has_w_scrambled and segs_scrambled[0].words == ()

    # Valid Indonesian + English gaming dialogue with word timings
    raw_id_en = [{
        "start": 0.2, "end": 3.4,
        "text": "Woy anjir, knock satu! Revive dulu bang, cover kiri!",
        "words": [
            {"start": 0.20, "end": 0.45, "word": "Woy"},
            {"start": 0.46, "end": 0.78, "word": "anjir,"},
            {"start": 0.80, "end": 1.08, "word": "knock"},
            {"start": 1.10, "end": 1.45, "word": "satu!"},
            {"start": 1.95, "end": 2.25, "word": "Revive"},
            {"start": 2.28, "end": 2.55, "word": "dulu"},
            {"start": 2.58, "end": 2.85, "word": "bang,"},
            {"start": 2.90, "end": 3.15, "word": "cover"},
            {"start": 3.18, "end": 3.40, "word": "kiri!"},
        ],
    }]
    segs, has_w = clip_raw_segments_to_range(raw_id_en, extract_origin_ms=10_000, clip_start_ms=10_000, clip_end_ms=15_000)
    assert has_w
    rec = ClipTranscriptRecord(
        id="rec1", source_id="src1", clip_id="0" * 32, clip_start_ms=10_000, clip_end_ms=15_000,
        audio_track_index=1, language="id", backend="faster-whisper", model="small",
        has_word_timestamps=True, segments=segs,
    )
    short_events = segment_transcript_to_events(rec, density="Short Phrase")
    full_events = segment_transcript_to_events(rec, density="Full Sentence")
    assert len(short_events) >= 2
    assert len(full_events) <= len(short_events)
    # Casual slang preserved verbatim (no censorship or destructive rewriting)
    joined = " ".join(ev.text for ev in short_events)
    for token in ("Woy", "anjir,", "knock", "Revive", "bang,", "cover", "kiri!"):
        assert token in joined
    assert all(ev.has_word_timing for ev in short_events)

    # Empty transcript returns empty events gracefully
    empty_rec = replace(rec, segments=())
    assert segment_transcript_to_events(empty_rec) == ()


def test_manual_text_edit_preserves_original_invalidates_stale_words_and_undo_redo(tmp_path: Path) -> None:
    state = ManualSubtitleState()
    history = SubtitleHistory()
    clip = _clip(1, 10_000, 20_000)
    ev = SubtitleEvent(
        id="ev1", clip_id=clip.id, speaker_id=UNKNOWN_SPEAKER_ID,
        text="Dia di belakang rumah.", original_text="Dia di belakang rumah.",
        start_ms=1_000, end_ms=3_000, source_start_ms=11_000, source_end_ms=13_000,
        words=(
            WordTiming(1_000, 1_400, "Dia"),
            WordTiming(1_400, 1_800, "di"),
            WordTiming(1_800, 2_400, "belakang"),
            WordTiming(2_400, 3_000, "rumah."),
        ),
        has_word_timing=True,
    )
    state.events = (ev,)

    # Same token count correction keeps aligned words updated
    history.push(state)
    assert edit_event_text(state, "ev1", "Dia di belakang lu!")
    assert state.event("ev1").text == "Dia di belakang lu!"
    assert state.event("ev1").original_text == "Dia di belakang rumah."
    assert state.event("ev1").edited is True
    assert state.event("ev1").has_word_timing is True
    assert state.event("ev1").words[-1].text == "lu!"

    # Different token count safely invalidates word alignment (never retains wrong mapping!)
    history.push(state)
    assert edit_event_text(state, "ev1", "BELAKANG LU!")
    assert state.event("ev1").has_word_timing is False
    assert state.event("ev1").words == ()

    # Undo & redo
    assert history.undo(state) and state.event("ev1").text == "Dia di belakang lu!"
    assert history.redo(state) and state.event("ev1").text == "BELAKANG LU!"
    assert restore_event_original_text(state, "ev1")
    assert state.event("ev1").text == "Dia di belakang rumah."

    # Split & merge
    s1, s2 = split_event(state, "ev1")
    assert s1.end_ms == s2.start_ms and s1.start_ms < s1.end_ms < s2.end_ms
    merged = merge_events(state, s1.id, s2.id)
    assert merged.text == "Dia di belakang rumah."


# ===========================================================================
# 3. Speaker management & honest diarization fallback tests
# ===========================================================================

def test_speaker_lifecycle_merge_reconcile_simultaneous_and_honest_diarization(tmp_path: Path) -> None:
    state = ManualSubtitleState()
    ensure_unknown_speaker(state)
    s1 = create_speaker(state, "Player A")
    s2 = create_speaker(state, "Player B")
    assert s1.id != s2.id and s1.color != s2.color

    clip = _clip(1, 0, 10_000)
    ev1 = add_manual_event(state, clip, "WOY ADA ORANG!", 1_000, 3_000, speaker_id=s1.id)
    ev2 = add_manual_event(state, clip, "DI MANA?", 1_500, 3_200, speaker_id=s2.id)
    assert ev1.speaker_id == s1.id and ev2.speaker_id == s2.id

    # Cross-speaker merge blocked without explicit confirmation
    with pytest.raises(ValueError, match="different speakers"):
        merge_events(state, ev1.id, ev2.id)

    # Rename preserves ID and does not alter caption text
    assert rename_speaker(state, s1.id, "Budi")
    assert state.speaker(s1.id).name == "Budi"
    assert state.event(ev1.id).text == "WOY ADA ORANG!"

    # Update color & lane
    assert update_speaker_style(state, s1.id, color="#FF4D6D", default_lane="upper_left")
    assert state.speaker(s1.id).color == "#FF4D6D"
    assert state.speaker(s1.id).default_lane == "upper_left"

    # Merge speakers preserves ALL events (never deletes captions!)
    moved = merge_speakers(state, s2.id, s1.id)
    assert moved == 1
    assert len(state.events) == 2
    assert all(e.speaker_id == s1.id for e in state.events)

    # Reassign back to unknown speaker
    assert reassign_event_speaker(state, ev2.id, UNKNOWN_SPEAKER_ID)
    assert state.event(ev2.id).speaker_id == UNKNOWN_SPEAKER_ID

    # Track-based deterministic speaker creation
    trk = AudioTrack(2, "aac", 48000, 1, title="Mic Budi")
    ts1 = ensure_track_speaker(state, trk, 1)
    ts1_again = ensure_track_speaker(state, trk, 1)
    assert ts1.id == ts1_again.id and ts1.origin == "track"

    # Cross-clip speaker reconciliation
    c_spk = create_speaker(state, "Clip 2 Speaker")
    ev3 = add_manual_event(state, clip, "GAS!", 4_000, 5_000, speaker_id=c_spk.id)
    assert reconcile_cross_clip_speakers(state, [(c_spk.id, s1.id)]) == 1
    assert state.event(ev3.id).speaker_id == s1.id

    # Honest diarization fallback when no local ONNX model exists (never fabricates mock speakers!)
    status = inspect_diarization_backend(model_dir=tmp_path / "empty-diar")
    assert not status.available
    seg = TranscriptSegment("s1", 0, 1000, 0, 1000, "Halo")
    diar = diarize_clip_segments(
        (seg,), tmp_path / "missing.wav", extract_origin_ms=0, state=state,
        clip_label="Clip 1", manager=ProcessManager(), model_dir=tmp_path / "empty-diar",
    )
    assert diar.assigned is False and diar.warnings


# ===========================================================================
# 4. Style, Presets, Font Fallback, Multi-Speaker Layout, Animation & ASS Escaping tests
# ===========================================================================

def test_presets_fonts_layout_collision_animations_and_ass_escaping(tmp_path: Path) -> None:
    project = ManualProject(_make_source(tmp_path))
    clip = _clip(1, 0, 10_000)
    project.clips = (clip,)

    for preset_name in ("Clean", "Gaming Comedy", "Gaming Minimal", "Custom"):
        assert preset_name in PRESET_SPECS
        project.editing.subtitles.style = preset_name
        resolved = resolve_subtitle_style(project.editing.subtitles)
        assert resolved.preset_name == preset_name

    # Missing font discloses fallback honestly
    missing_font = resolve_subtitle_font("NonExistentGamingFontXYZ")
    assert missing_font.fallback_used and "NonExistentGamingFontXYZ" in missing_font.fallback_reason

    # Multi-speaker simultaneous captions avoid lane collisions across landscape and portrait!
    s1 = create_speaker(project.subtitles, "S1", color="#00E5FF", default_lane="lower_center")
    s2 = create_speaker(project.subtitles, "S2", color="#39FF14", default_lane="lower_center")
    s3 = create_speaker(project.subtitles, "S3", color="#FF4D6D", default_lane="lower_center")

    e1 = add_manual_event(project.subtitles, clip, "WOY, ADA ORANG!", 1_000, 3_500, speaker_id=s1.id)
    e2 = add_manual_event(project.subtitles, clip, "DI MANA?", 1_200, 3_500, speaker_id=s2.id)
    e3 = add_manual_event(project.subtitles, clip, "BELAKANG LU! {\\i1}\\N", 1_400, 3_500, speaker_id=s3.id)
    # Add manual emphasis span on e3
    project.subtitles.events = tuple(
        replace(ev, emphasis=(EmphasisSpan(0, 2, color="#FFD60A", scale=1.25, bold=True, glow=True),))
        if ev.id == e3.id else ev
        for ev in project.subtitles.events
    )

    project.editing.subtitles.enabled = True
    project.editing.subtitles.style = "Gaming Comedy"
    project.editing.subtitles.speaker_colors = True
    project.editing.subtitles.dynamic_position = True
    project.editing.subtitles.animation = "Progressive Reveal"  # missing word timings -> must fallback cleanly!

    for res in ((1920, 1080), (1080, 1920), (1080, 1080)):
        placed = layout_subtitle_events(
            project.subtitles.events, project.subtitles.speakers, project.editing.subtitles, *res,
        )
        assert len(placed) == 3
        lanes = [p.lane for p in placed]
        assert len(set(lanes)) == 3  # All 3 simultaneous speakers placed in distinct lanes!
        assert all(p.scale_factor >= 0.78 for p in placed)  # Never shrunk until unreadable
        assert all(p.animation == "Pop-In" and p.animation_fallback for p in placed)
        assert {p.outline_color for p in placed} == {"#00E5FF", "#39FF14", "#FF4D6D"}

    # ASS generation & injection escaping
    assert "\\{" in escape_ass_text("{\\b1}test\\N")
    ass_path = tmp_path / "gaming.ass"
    write_manual_ass(project.subtitles.events, project.subtitles.speakers, project.editing.subtitles, (1920, 1080), ass_path)
    content = ass_path.read_text(encoding="utf-8-sig")
    assert "Dialogue: 0," in content  # Glow layer
    assert "Dialogue: 1," in content  # Crisp outline + primary fill layer
    assert "\\{\\" in content  # User braces/backslashes safely escaped!
    assert "&HFFE500&" in content  # Cyan BGR outline color

    # Invalid colors caught by validator
    project.editing.subtitles.text_color = "not-a-color"
    report = validate_subtitle_events(project)
    assert not report.valid and any(err.code == "invalid_color" for err in report.errors)


# ===========================================================================
# 5. Persistence, Phase 1 Migration, & Bounded Cache tests
# ===========================================================================

def test_phase1_migration_phase2_roundtrip_and_bounded_cache(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    clip = _clip(1, 5_000, 15_000, "Highlight")

    # Simulate an existing Phase 1 version=1 project JSON lacking all Phase 2 fields
    phase1_payload = {
        "version": 1,
        "time_unit": "ms",
        "id": "a" * 32,
        "created_utc": "2026-01-01T00:00:00+00:00",
        "source": {
            "path": str(src.path), "duration_ms": src.duration_ms, "width": 1920, "height": 1080,
            "nominal_fps": 60.0, "size_bytes": 123456, "modified_ns": 999,
            "container": src.container, "codec": "h264", "video_index": 0,
            "audio": [{"index": 1, "codec": "aac", "rate": 48000, "channels": 2, "title": ""}],
        },
        "clips": [{"id": clip.id, "name": clip.name, "start_ms": clip.start_ms, "end_ms": clip.end_ms}],
        "editing": {
            "preset": "Original / Clean Cut",
            "subtitles": {"enabled": False, "language": "auto", "style": "Clean"},
            "transitions": {"kind": "Hard Cut", "duration_ms": 300, "apply_to_all": True},
            "effects": {"enabled": []},
            "audio": {"preserve_original": True, "enhance": False, "contextual_sounds": False, "sound_intensity": "Medium"},
            "director": {"enabled": False},
            "export": {"mode": "combined", "precision": "Precise", "folder": str(tmp_path)},
        },
    }
    loaded_v1 = project_from_record(phase1_payload)
    assert loaded_v1.editing.subtitles.enabled is False  # Never unexpectedly enabled!
    assert loaded_v1.subtitles.events == () and loaded_v1.subtitles.speakers == ()

    # Full Phase 2 round trip
    project = ManualProject(src, (clip,))
    project.editing.select_preset("Gaming Comedy")
    project.editing.subtitles.language = "id"
    project.editing.subtitles.track_speaker_indices = (1, 2)
    project.editing.subtitles.initial_prompt = "Anjir, woy, knock, revive"
    spk = create_speaker(project.subtitles, "Raka", color="#00E5FF", default_lane="upper_center")
    ev = add_manual_event(project.subtitles, clip, "WOY PUSH!", 1_000, 2_500, speaker_id=spk.id)
    project.subtitles.events = (
        replace(
            ev,
            position=SubtitlePositionOverride(lane="upper_left"),
            emphasis=(EmphasisSpan(1, 2, color="#FFD60A", scale=1.25),),
            annotations={"phase4_hint": "punchline"},
        ),
    )
    proj_file = tmp_path / "phase2.autoclip.json"
    save_project(proj_file, project)
    raw_saved = json.loads(proj_file.read_text(encoding="utf-8"))
    assert raw_saved["version"] == SCHEMA_VERSION
    reloaded = load_project(proj_file)
    assert reloaded == project
    assert reloaded.subtitles.events[0].annotations == {"phase4_hint": "punchline"}

    # Corrupt project rejected cleanly
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{bad json", encoding="utf-8")
    with pytest.raises(ValueError):
        load_project(corrupt)

    # Bounded LRU cache enforces entry count and handles corrupt cache entry safely
    cache = ManualTranscriptCache(tmp_path / "mcache", max_entries=3, max_bytes=1_000_000)
    for i in range(5):
        cache.put(f"{i:032x}", {"raw_segments": [{"start": 0.0, "end": 1.0, "text": f"entry {i}"}]})
    assert len(list((tmp_path / "mcache").glob("*.json"))) == 3
    # Corrupt cache file returns None without raising
    corrupt_cache = tmp_path / "mcache" / ("f" * 32 + ".json")
    corrupt_cache.write_text("not-json", encoding="utf-8")
    assert cache.get("f" * 32) is None


# ===========================================================================
# 6. Export validation, SRT/ASS import & export, and track resolution tests
# ===========================================================================

def test_export_validation_lossless_guard_and_srt_import_export(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    c1 = _clip(1, 10_000, 15_000, "First")
    c2 = _clip(2, 2_000, 6_000, "Second")
    project = ManualProject(src, (c1, c2))
    project.editing.export.folder = str(tmp_path)

    # Subtitle-disabled lossless remains valid (Phase 1 regression check)
    project.editing.export.precision = LOSSLESS
    validate_export(project)

    # Burn-in subtitles + Lossless MUST be rejected clearly
    project.editing.select_preset("Gaming Comedy")
    project.editing.subtitles.delivery = "burn_in"
    with pytest.raises(ValueError, match="Burned-in subtitles require video re-encoding"):
        validate_export(project)

    # External SRT delivery + Lossless IS allowed!
    project.editing.subtitles.delivery = "external_srt"
    validate_export(project)

    # Phase 4 AI Director remains rejected for later phases
    project.editing.director.enabled = True
    with pytest.raises(ValueError, match="later phases"):
        validate_export(project)
    project.editing.director.enabled = False

    # Track resolution: single vs multi-track
    project.editing.subtitles.speaker_id_mode = "tracks"
    project.editing.subtitles.track_speaker_indices = (1, 2)
    assert [t.index for t in resolve_transcription_tracks(project)] == [1, 2]
    project.editing.subtitles.speaker_id_mode = "off"
    project.editing.subtitles.audio_track_index = 2
    assert [t.index for t in resolve_transcription_tracks(project)] == [2]

    # SRT & ASS export (clip-local vs composition) + SRT import
    add_manual_event(project.subtitles, c1, "Halo satu", 1_000, 2_500)
    add_manual_event(project.subtitles, c2, "Halo dua", 500, 2_000)

    clip_srt = tmp_path / "clip1.srt"
    comp_srt = tmp_path / "combined.srt"
    comp_ass = tmp_path / "combined.ass"
    assert write_clip_srt(project.subtitles.events_for_clip(c1.id), clip_srt) == 1
    assert write_composed_srt(project, comp_srt) == 2
    placed, _ = write_composed_ass(project, (1920, 1080), comp_ass)
    assert len(placed) == 2

    comp_srt_txt = comp_srt.read_text(encoding="utf-8")
    assert "00:00:01,000 --> 00:00:02,500" in comp_srt_txt
    # Clip 2 starts at composition time 5_000 ms -> 5000 + 500 = 5500 ms
    assert "00:00:05,500 --> 00:00:07,000" in comp_srt_txt

    # Import external SRT with explicit source time domain (preserves original file untouched!)
    ext_srt = tmp_path / "external.srt"
    orig_srt_content = "1\n00:00:11,000 --> 00:00:13,000\nImported line\n"
    ext_srt.write_text(orig_srt_content, encoding="utf-8")
    project2 = ManualProject(src, (c1, c2))
    added = import_srt_to_manual(ext_srt, project2, time_domain="source")
    assert len(added) == 1 and added[0].clip_id == c1.id and added[0].start_ms == 1_000
    assert ext_srt.read_text(encoding="utf-8") == orig_srt_content  # Original file untouched!
