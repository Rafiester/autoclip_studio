"""Phase 3 unit tests: Editing Plan, Composition/Transitions, Effect Registry, Asset Library, Persistence v1/v2->v3, and Export Validation."""
from __future__ import annotations

import json
import math
from pathlib import Path
import struct
import wave

import cv2
import numpy as np
import pytest

from autoclip_studio.manual_assets import AssetLibrary
from autoclip_studio.manual_editing_plan import (
    AudioEffectEvent,
    EDITING_PLAN_SCHEMA_VERSION,
    EFFECT_BUDGET,
    EFFECT_REGISTRY,
    EditingPlanHistory,
    INTENSITY_PRESETS,
    ManualEditingPlan,
    OverlayEvent,
    TRANSITION_REGISTRY,
    TransitionEvent,
    VisualEffectEvent,
    build_composition_timeline,
    create_effect_event,
    export_capability_catalog,
    plan_from_dict,
    plan_to_dict,
    prune_stale_plan_events,
    quantize_ms_to_fps,
    set_boundary_transition,
    validate_editing_plan,
)
from autoclip_studio.manual_export import LOSSLESS, validate_export
from autoclip_studio.manual_ffmpeg_compiler import FFmpegCapabilities
from autoclip_studio.manual_files import SCHEMA_VERSION, load_project, save_project
from autoclip_studio.manual_project import (
    AudioTrack,
    ClipRange,
    ManualProject,
    MediaSource,
    SelectionState,
)
from autoclip_studio.manual_subtitles import SubtitleEvent, WordTiming


def _fake_source(tmp_path: Path, *, duration_ms: int = 20_000, fps: float = 30.0, has_audio: bool = True) -> MediaSource:
    media = tmp_path / "gameplay.mp4"
    if not media.exists():
        media.write_bytes(b"fake-mp4-header")
    st = media.stat()
    audio = (AudioTrack(index=1, codec="aac", channels=2, rate=48000, title="Game Audio"),) if has_audio else ()
    return MediaSource(
        path=media,
        duration_ms=duration_ms,
        width=1280,
        height=720,
        nominal_fps=fps,
        size_bytes=st.st_size,
        modified_ns=st.st_mtime_ns,
        container="mov,mp4,m4a,3gp,3g2,mj2",
        codec="h264",
        video_index=0,
        audio=audio,
    )


CLIP_A_ID = "0000000000000000000000000000000a"
CLIP_B_ID = "0000000000000000000000000000000b"
CLIP_C_ID = "0000000000000000000000000000000c"


def _make_three_clip_project(tmp_path: Path, *, fps: float = 20.0) -> ManualProject:
    # 20 fps makes 500 ms (10 frames) and 250 ms (5 frames) exact frame multiples!
    src = _fake_source(tmp_path, duration_ms=20_000, fps=fps)
    proj = ManualProject(
        source=src,
        clips=(
            ClipRange(id=CLIP_A_ID, name="Clip A", start_ms=0, end_ms=5000),
            ClipRange(id=CLIP_B_ID, name="Clip B", start_ms=6000, end_ms=12000),
            ClipRange(id=CLIP_C_ID, name="Clip C", start_ms=13000, end_ms=17000),
        ),
    )
    proj.editing.export.folder = str(tmp_path)
    return proj


def _write_test_png(path: Path, w: int = 160, h: int = 120) -> Path:
    img = np.zeros((h, w, 4), dtype=np.uint8)
    img[:, :, 2] = 240
    img[:, :, 3] = 255
    cv2.imwrite(str(path), img)
    return path


def _write_test_wav(path: Path, duration_s: float = 0.3, sr: int = 48000) -> Path:
    t = np.linspace(0, duration_s, int(sr * duration_s), endpoint=False)
    mono = (0.5 * np.sin(2 * np.pi * 660 * t) * 32767).astype(np.int16)
    stereo = np.column_stack((mono, mono)).ravel()
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo.tobytes())
    return path


def _isolated_library(tmp_path: Path) -> AssetLibrary:
    return AssetLibrary(
        user_manifest=tmp_path / "user_manifest.json",
        thumb_dir=tmp_path / "thumbs",
    )


# ---------------------------------------------------------------------------
# 1. Editing Plan Validation, Undo/Redo, and Serialization
# ---------------------------------------------------------------------------

def test_editing_plan_valid_and_serialization_roundtrip(tmp_path: Path) -> None:
    proj = _make_three_clip_project(tmp_path)
    lib = _isolated_library(tmp_path)
    fx = create_effect_event("punch_zoom", CLIP_A_ID, 1000, duration_ms=600, intensity="balanced")
    ov = OverlayEvent(
        id="ov_1", asset_id="gfx_arrow_red", clip_id=CLIP_A_ID, start_ms=1200, duration_ms=900,
        mode="annotation", x_norm=0.72, y_norm=0.28, scale=0.24, opacity=0.95, locked=True, origin="manual",
    )
    ae = AudioEffectEvent(
        id="sfx_1", asset_id="sfx_comedy_impact", clip_id=CLIP_A_ID, start_ms=1000,
        gain_db=-4.5, ducking_enabled=True, ducking_db=-8.0, origin="preset",
    )
    proj.editing_plan.effects = (fx,)
    proj.editing_plan.overlays = (ov,)
    proj.editing_plan.audio_events = (ae,)
    set_boundary_transition(proj.editing_plan, CLIP_A_ID, CLIP_B_ID, "crossfade", 500)

    report = validate_editing_plan(proj, asset_library=lib)
    assert report.valid, [i.message for i in report.errors]

    raw = plan_to_dict(proj.editing_plan)
    assert raw["schema_version"] == EDITING_PLAN_SCHEMA_VERSION
    assert raw["time_unit"] == "ms"
    restored = plan_from_dict(raw)
    assert restored.effects == proj.editing_plan.effects
    assert restored.overlays == proj.editing_plan.overlays
    assert restored.audio_events == proj.editing_plan.audio_events
    assert restored.transitions == proj.editing_plan.transitions


def test_editing_plan_rejects_invalid_schema_nan_unsafe_and_missing_clip(tmp_path: Path) -> None:
    proj = _make_three_clip_project(tmp_path)
    lib = _isolated_library(tmp_path)
    proj.editing_plan.schema_version = 99
    proj.editing_plan.effects = (
        VisualEffectEvent(id="dup_1", effect_type="punch_zoom", clip_id=CLIP_A_ID, start_ms=100, duration_ms=400, params={"scale": float("nan")}),
        VisualEffectEvent(id="dup_1", effect_type="grayscale", clip_id=CLIP_A_ID, start_ms=100, duration_ms=400),
        VisualEffectEvent(id="bad_fx", effect_type="teleport_laser", clip_id=CLIP_A_ID, start_ms=100, duration_ms=400),
        VisualEffectEvent(id="missing_clip_fx", effect_type="grayscale", clip_id="nope", start_ms=100, duration_ms=400),
        VisualEffectEvent(id="unsafe_str", effect_type="punch_zoom", clip_id=CLIP_A_ID, start_ms=800, duration_ms=400, params={"easing": "$(rm -rf /)"}),
        VisualEffectEvent(id="out_of_range", effect_type="punch_zoom", clip_id=CLIP_A_ID, start_ms=1500, duration_ms=400, params={"scale": 5.0}),
    )
    report = validate_editing_plan(proj, asset_library=lib)
    codes = {i.code for i in report.errors}
    assert "unsupported_schema" in codes
    assert "invalid_param_value" in codes
    assert "duplicate_event_id" in codes
    assert "unknown_effect" in codes
    assert "missing_clip" in codes
    assert "unsafe_param" in codes
    assert "param_above_max" in codes


def test_editing_plan_disabled_events_bypass_conflict_and_history_undo_redo(tmp_path: Path) -> None:
    proj = _make_three_clip_project(tmp_path)
    hist = EditingPlanHistory()
    hist.push(proj.editing_plan)

    fx1 = create_effect_event("grayscale", CLIP_A_ID, 500, duration_ms=1000)
    fx2 = create_effect_event("sepia", CLIP_A_ID, 700, duration_ms=1000)
    proj.editing_plan.effects = (fx1, fx2)
    assert any(i.code == "effect_conflict" for i in validate_editing_plan(proj).errors)

    # Disabling one resolves the conflict cleanly
    proj.editing_plan.effects = (fx1, VisualEffectEvent(**{**fx2.__dict__, "enabled": False}))
    assert validate_editing_plan(proj).valid

    # Undo/Redo restores previous plan state
    assert hist.can_undo()
    assert hist.undo(proj.editing_plan)
    assert len(proj.editing_plan.effects) == 0
    assert hist.can_redo()
    assert hist.redo(proj.editing_plan)
    assert len(proj.editing_plan.effects) == 2


# ---------------------------------------------------------------------------
# 2. Composition Timeline, Transitions & Subtitle Remapping
# ---------------------------------------------------------------------------

def test_composition_three_clip_transitions_and_subtitle_remapping(tmp_path: Path) -> None:
    proj = _make_three_clip_project(tmp_path, fps=20.0)
    # Clip A = 5000 ms, Clip B = 6000 ms, Clip C = 4000 ms -> hard-cut total = 15000 ms
    hard = build_composition_timeline(proj)
    assert hard.total_duration_ms == 15_000
    assert all(b.transition_type == "hard_cut" and b.effective_duration_ms == 0 for b in hard.boundaries)

    # Add Crossfade 500 ms (A->B) and Crossfade 250 ms (B->C) => expected 14250 ms!
    set_boundary_transition(proj.editing_plan, CLIP_A_ID, CLIP_B_ID, "crossfade", 500)
    set_boundary_transition(proj.editing_plan, CLIP_B_ID, CLIP_C_ID, "crossfade", 250)

    # Attach Phase 2 subtitles to each clip
    proj.subtitles.events = [
        SubtitleEvent(id="s1", clip_id=CLIP_A_ID, start_ms=1000, end_ms=2500, text="Alpha", words=(WordTiming(1000, 2500, "Alpha"),), has_word_timing=True),
        SubtitleEvent(id="s2", clip_id=CLIP_B_ID, start_ms=1000, end_ms=2500, text="Bravo", words=(WordTiming(1000, 2500, "Bravo"),), has_word_timing=True),
        SubtitleEvent(id="s3", clip_id=CLIP_C_ID, start_ms=1000, end_ms=2500, text="Charlie", words=(WordTiming(1000, 2500, "Charlie"),), has_word_timing=True),
    ]

    tl = build_composition_timeline(proj)
    assert tl.hard_cut_duration_ms == 15_000
    assert tl.total_duration_ms == 14_250
    assert proj.estimated_combined_ms() == 14_250
    assert tl.clips[0].comp_start_ms == 0 and tl.clips[0].comp_end_ms == 5000
    assert tl.clips[1].comp_start_ms == 4500 and tl.clips[1].comp_end_ms == 10_500
    assert tl.clips[2].comp_start_ms == 10_250 and tl.clips[2].comp_end_ms == 14_250

    # Subtitle remapping shifts Clip B by -500 ms and Clip C by -750 ms WITHOUT rerunning Whisper!
    by_id = {s.event.id: s for s in tl.subtitles}
    assert (by_id["s1"].composed_start_ms, by_id["s1"].composed_end_ms) == (1000, 2500)
    assert (by_id["s2"].composed_start_ms, by_id["s2"].composed_end_ms) == (5500, 7000)
    assert (by_id["s3"].composed_start_ms, by_id["s3"].composed_end_ms) == (11_250, 12_750)
    assert by_id["s3"].words[0].start_ms == 11_250


def test_transition_rejects_short_clip_and_three_way_overlap_and_flags_stale_on_reorder(tmp_path: Path) -> None:
    proj = _make_three_clip_project(tmp_path, fps=20.0)
    # Shorten middle clip to 900 ms and apply 500 ms incoming + 500 ms outgoing -> 1000 >= 900!
    proj.clips = (proj.clips[0], ClipRange(id=CLIP_B_ID, name="Short B", start_ms=6000, end_ms=6900), proj.clips[2])
    set_boundary_transition(proj.editing_plan, CLIP_A_ID, CLIP_B_ID, "crossfade", 500)
    set_boundary_transition(proj.editing_plan, CLIP_B_ID, CLIP_C_ID, "fade_black", 500)
    report = validate_editing_plan(proj)
    assert any(i.code == "three_way_transition_overlap" for i in report.errors)

    # Single transition longer than clip
    proj.clips = (proj.clips[0], ClipRange(id=CLIP_B_ID, name="Tiny B", start_ms=6000, end_ms=6300), proj.clips[2])
    set_boundary_transition(proj.editing_plan, CLIP_B_ID, CLIP_C_ID, "hard_cut", 0)
    report2 = validate_editing_plan(proj)
    assert any(i.code == "transition_exceeds_clip" for i in report2.errors)

    # Reorder clips: clip-local effect stays on clip_a, stale (clip_a, clip_b) boundary produces warning and can be pruned
    proj = _make_three_clip_project(tmp_path, fps=30.0)
    fx_a = create_effect_event("punch_zoom", CLIP_A_ID, 500, duration_ms=500)
    proj.editing_plan.effects = (fx_a,)
    set_boundary_transition(proj.editing_plan, CLIP_A_ID, CLIP_B_ID, "crossfade", 400)
    proj.clips = (proj.clips[1], proj.clips[0], proj.clips[2])  # B, A, C
    report3 = validate_editing_plan(proj)
    assert any(i.code == "stale_transition_boundary" for i in report3.warnings)
    assert proj.editing_plan.effects[0].clip_id == CLIP_A_ID
    removed = prune_stale_plan_events(proj.editing_plan, proj.clips)
    assert removed == 1
    assert len(proj.editing_plan.transitions) == 0
    assert len(proj.editing_plan.effects) == 1

    # Frame quantization check at 30 fps
    assert quantize_ms_to_fps(300, 30.0) == 300
    assert quantize_ms_to_fps(250, 30.0) in {233, 267}


# ---------------------------------------------------------------------------
# 3. Effect Registry, Conflict Groups, Budgets, Safety & Capability Catalog
# ---------------------------------------------------------------------------

def test_effect_registry_conflicts_flash_safety_budgets_and_capabilities(tmp_path: Path) -> None:
    assert len(EFFECT_REGISTRY) == 11
    assert len(TRANSITION_REGISTRY) == 7
    assert set(INTENSITY_PRESETS) == {"subtle", "balanced", "energetic"}

    proj = _make_three_clip_project(tmp_path)
    lib = _isolated_library(tmp_path)

    # Conflict group: punch_zoom + spotlight_zoom overlapping
    proj.editing_plan.effects = (
        create_effect_event("punch_zoom", CLIP_A_ID, 500, duration_ms=800),
        create_effect_event("spotlight_zoom", CLIP_A_ID, 900, duration_ms=800),
    )
    assert any(i.code == "effect_conflict" for i in validate_editing_plan(proj).errors)

    # Flash safety spacing (< 600 ms rejected, >= 600 ms allowed)
    proj.editing_plan.effects = (
        create_effect_event("flash", CLIP_A_ID, 500, duration_ms=200),
        create_effect_event("flash", CLIP_A_ID, 900, duration_ms=200),  # gap 200 ms < 600 ms
    )
    assert any(i.code == "flash_safety_spacing" for i in validate_editing_plan(proj).errors)

    proj.editing_plan.effects = (
        create_effect_event("flash", CLIP_A_ID, 500, duration_ms=200),
        create_effect_event("flash", CLIP_A_ID, 1500, duration_ms=200),  # gap 800 ms >= 600 ms
    )
    assert validate_editing_plan(proj).valid

    # Concurrent visual effect budget (> 4 simultaneous)
    proj.editing_plan.effects = (
        create_effect_event("punch_zoom", CLIP_A_ID, 500, duration_ms=1000),
        create_effect_event("screen_shake", CLIP_A_ID, 500, duration_ms=1000),
        create_effect_event("grayscale", CLIP_A_ID, 500, duration_ms=1000),
        create_effect_event("flash", CLIP_A_ID, 500, duration_ms=200),
        create_effect_event("speed_lines", CLIP_A_ID, 500, duration_ms=1000),
    )
    assert any(i.code == "concurrent_effect_limit" for i in validate_editing_plan(proj).errors)

    # Competing full_frame overlays
    proj.editing_plan.effects = ()
    proj.editing_plan.overlays = (
        OverlayEvent(id="ff1", asset_id="gfx_exclamation", clip_id=CLIP_A_ID, start_ms=200, duration_ms=800, mode="full_frame"),
        OverlayEvent(id="ff2", asset_id="gfx_question", clip_id=CLIP_A_ID, start_ms=400, duration_ms=800, mode="full_frame"),
    )
    assert any(i.code == "full_frame_conflict" for i in validate_editing_plan(proj, asset_library=lib).errors)

    # Missing FFmpeg filter capability rejection
    proj.editing_plan.overlays = ()
    proj.editing_plan.effects = (create_effect_event("zoom_blur", CLIP_A_ID, 500, duration_ms=600),)
    limited_caps = FFmpegCapabilities("ffmpeg", frozenset({"scale", "crop"}))  # missing gblur
    rep = validate_editing_plan(proj, capabilities=limited_caps)
    assert any(i.code == "missing_filter_capability" for i in rep.errors)

    # Machine-readable Phase 4 Capability Catalog
    catalog = export_capability_catalog(asset_library=lib, capabilities=limited_caps)
    assert catalog["catalog_version"] == 1
    assert catalog["time_unit"] == "ms"
    assert len(catalog["effects"]) == 11
    assert len(catalog["transitions"]) == 7
    assert len(catalog["assets"]) >= 13
    zb = next(e for e in catalog["effects"] if e["id"] == "zoom_blur")
    assert zb["runtime_available"] is False
    pz = next(e for e in catalog["effects"] if e["id"] == "punch_zoom")
    assert pz["runtime_available"] is True


# ---------------------------------------------------------------------------
# 4. Asset Library: Bundled CC0, Import Security, Relink, Remove, Thumbnails
# ---------------------------------------------------------------------------

def test_asset_library_bundled_security_relink_and_remove(tmp_path: Path) -> None:
    lib = _isolated_library(tmp_path)
    bundled = lib.list_assets(available_only=True)
    assert len(bundled) == 13
    assert all("CC0-1.0" in a.license for a in bundled)
    assert lib.get("gfx_speed_lines_dark") is not None
    assert lib.get("sfx_comedy_impact") is not None

    # Security: path traversal, forbidden scripts/archives, fake extension PNG
    with pytest.raises(ValueError, match="traversal"):
        lib.import_asset(Path("../secret.png"))

    exe = tmp_path / "payload.exe"
    exe.write_bytes(b"MZ-not-media")
    with pytest.raises(ValueError, match="Executable or archive"):
        lib.import_asset(exe)

    fake_png = tmp_path / "corrupt.png"
    fake_png.write_bytes(b"definitely-not-a-png")
    with pytest.raises(ValueError, match="valid image"):
        lib.import_asset(fake_png)

    # Valid image + WAV import + deduplication + thumbnail + reload persistence
    img_path = _write_test_png(tmp_path / "reaction_pic.png")
    wav_path = _write_test_wav(tmp_path / "custom_ding.wav")
    rec_img = lib.import_asset(img_path, name="Shock Face", category="reaction", tags=("shock", "meme"))
    assert rec_img.kind == "image" and rec_img.width == 160 and rec_img.height == 120
    # Deduplicate same path
    assert lib.import_asset(img_path).id == rec_img.id
    # Thumbnail generated
    thumb = lib.thumbnail_path(rec_img.id)
    assert thumb is not None and thumb.is_file()

    rec_wav = lib.import_asset(wav_path, name="Custom Ding", category="comedy")
    assert rec_wav.kind == "audio" and rec_wav.duration_ms >= 250

    # Reload from user manifest preserves user assets
    lib2 = _isolated_library(tmp_path)
    assert lib2.get(rec_img.id) is not None
    assert lib2.get(rec_wav.id) is not None

    # Relink missing user asset
    moved_path = tmp_path / "relocated_reaction.png"
    img_path.replace(moved_path)
    assert lib2.get(rec_img.id).available is False
    relinked = lib2.relink_asset(rec_img.id, moved_path)
    assert relinked.available is True and relinked.path == moved_path.resolve()

    # Removing from library NEVER deletes the user's file on disk!
    assert lib2.remove_asset(rec_img.id) is True
    assert lib2.get(rec_img.id) is None
    assert moved_path.is_file()


# ---------------------------------------------------------------------------
# 5. Schema v1 / v2 -> v3 Persistence Compatibility & Export Validation
# ---------------------------------------------------------------------------

def test_project_persistence_v1_v2_migration_and_v3_roundtrip(tmp_path: Path) -> None:
    assert SCHEMA_VERSION >= 3
    proj = _make_three_clip_project(tmp_path)
    lib = _isolated_library(tmp_path)

    # Write a legacy Phase 1 v1 project file (no subtitles, no editing_plan)
    v1_path = tmp_path / "legacy_v1.autoclip-manual.json"
    v1_payload = {
        "version": 1,
        "time_unit": "ms",
        "id": "11111111111111111111111111111111",
        "source": {"path": str(proj.source.path), "size_bytes": proj.source.size_bytes, "modified_ns": proj.source.modified_ns, "duration_ms": 20000},
        "clips": [{"id": CLIP_A_ID, "name": "Clip 1", "start_ms": 0, "end_ms": 3000}],
        "editing": {"preset": "Original / Clean Cut"},
    }
    v1_path.write_text(json.dumps(v1_payload), encoding="utf-8")
    loaded_v1 = load_project(v1_path)
    assert loaded_v1.editing_plan.effects == ()
    assert loaded_v1.editing_plan.default_transition == "hard_cut"

    # Write a legacy Phase 2 v2 project file (subtitles present, no editing_plan)
    v2_path = tmp_path / "legacy_v2.autoclip-manual.json"
    v2_payload = {**v1_payload, "version": 2, "subtitles": {"events": [], "speakers": []}}
    v2_path.write_text(json.dumps(v2_payload), encoding="utf-8")
    loaded_v2 = load_project(v2_path)
    assert loaded_v2.editing_plan.default_transition == "hard_cut"

    # Full Phase 3 v3 round-trip
    proj.editing_plan.intensity = "energetic"
    proj.editing_plan.reduced_flash = True
    proj.editing_plan.effects = (create_effect_event("red_rage", CLIP_A_ID, 500, duration_ms=1000),)
    proj.editing_plan.overlays = (OverlayEvent(id="ov_r", asset_id="gfx_exclamation", clip_id=CLIP_B_ID, start_ms=200, duration_ms=600),)
    proj.editing_plan.audio_events = (AudioEffectEvent(id="au_r", asset_id="sfx_alert_ding", clip_id=CLIP_C_ID, start_ms=100),)
    set_boundary_transition(proj.editing_plan, CLIP_A_ID, CLIP_B_ID, "slide_left", 300)

    v3_path = tmp_path / "phase3_v3.autoclip-manual.json"
    save_project(v3_path, proj)
    reloaded = load_project(v3_path)
    assert reloaded.editing_plan.intensity == "energetic"
    assert reloaded.editing_plan.reduced_flash is True
    assert len(reloaded.editing_plan.effects) == 1 and reloaded.editing_plan.effects[0].effect_type == "red_rage"
    assert len(reloaded.editing_plan.overlays) == 1 and reloaded.editing_plan.overlays[0].asset_id == "gfx_exclamation"
    assert len(reloaded.editing_plan.audio_events) == 1 and reloaded.editing_plan.audio_events[0].asset_id == "sfx_alert_ding"
    assert len(reloaded.editing_plan.transitions) == 1 and reloaded.editing_plan.transitions[0].transition_type == "slide_left"
    assert validate_editing_plan(reloaded, asset_library=lib).valid


def test_export_validation_lossless_rules_and_audio_only_sfx(tmp_path: Path) -> None:
    proj = _make_three_clip_project(tmp_path)
    lib = _isolated_library(tmp_path)
    proj.editing.export.precision = LOSSLESS
    proj.editing.export.mode = "combined"

    # 1. Clean project -> Lossless allowed!
    validate_export(proj, asset_library=lib)

    # 2. Audio-only SFX + Lossless -> ALLOWED (lossless video stream copy + mixed audio)!
    proj.editing_plan.audio_events = (AudioEffectEvent(id="au1", asset_id="sfx_pop_accent", clip_id=CLIP_A_ID, start_ms=500),)
    validate_export(proj, asset_library=lib)

    # 3. Visual FX + Lossless -> REJECTED!
    proj.editing_plan.effects = (create_effect_event("grayscale", CLIP_A_ID, 500, duration_ms=600),)
    with pytest.raises(ValueError, match="Lossless"):
        validate_export(proj, asset_library=lib)

    # 4. Transition + Lossless -> REJECTED!
    proj.editing_plan.effects = ()
    proj.editing_plan.default_transition = "crossfade"
    proj.editing_plan.default_transition_ms = 300
    with pytest.raises(ValueError, match="Lossless"):
        validate_export(proj, asset_library=lib)

    # 5. Precise mode with effects + transitions -> ALLOWED!
    proj.editing.export.precision = "Precise"
    proj.editing_plan.effects = (create_effect_event("grayscale", CLIP_A_ID, 500, duration_ms=600),)
    validate_export(proj, asset_library=lib)

    # 6. Phase 4 AI Director enabled with valid mode is allowed; invalid mode is rejected
    proj.editing.director.enabled = True
    proj.editing.director.mode = "text"
    validate_export(proj, asset_library=lib)
    proj.editing.director.mode = "invalid_mode"
    with pytest.raises(ValueError, match="Unsupported AI Comedy Director mode"):
        validate_export(proj, asset_library=lib)
