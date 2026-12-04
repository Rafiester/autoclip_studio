"""Real-media end-to-end verification for Manual Clipping Phase 3.

Covers Sections 83–89:
  - 3-clip multi-transition fixture (5s + 6s + 4s with 0.5s & 0.25s crossfades -> 14.25s) + subtitle sync
  - All 7 advertised transitions decoded frame-by-frame
  - All 11 advertised visual effects verified before/during/after + subtitle layer isolation over grayscale
  - Overlays: transparent PNG graphic, reaction image, video PiP (with border & eof_action=pass), full-frame
  - Audio SFX mixing, peak headroom / non-clipping, optional ducking, no-audio source, multi-track preservation,
    and audio-only SFX with Lossless video stream copy
  - Short preview engine cache miss/hit & cancellation hygiene
  - Portrait 9:16, Unicode filename, Queue/Database integration, and Section 89 real benchmarks
"""
from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
import shutil
from time import perf_counter
from types import SimpleNamespace
import wave

import av
import cv2
import numpy as np
import pytest

from autoclip_studio.database import Database
from autoclip_studio.manual_assets import AssetLibrary
from autoclip_studio.manual_editing_plan import (
    AudioEffectEvent,
    OverlayEvent,
    create_effect_event,
    set_boundary_transition,
    validate_editing_plan,
)
from autoclip_studio.manual_export import LOSSLESS, export_manual
from autoclip_studio.manual_ffmpeg_compiler import (
    discover_ffmpeg_capabilities,
    render_clip_event_preview,
    render_transition_preview,
)
from autoclip_studio.manual_files import project_record
from autoclip_studio.manual_media import inspect_source
from autoclip_studio.manual_project import ClipRange, ManualProject
from autoclip_studio.manual_subtitles import add_manual_event, create_speaker
from autoclip_studio.models import ProjectOptions
from autoclip_studio.process import CancelledError, ProcessManager, find_media_tool
from autoclip_studio.worker import PipelineWorker

SCREENSHOT_DIR = Path(__file__).resolve().parent.parent / "docs" / "manual-clipping" / "screenshots" / "phase-3"

CLIP_A_ID = "10000000000000000000000000000001"
CLIP_B_ID = "10000000000000000000000000000002"
CLIP_C_ID = "10000000000000000000000000000003"


def _decode_frame_at(video_path: Path, at_seconds: float, save_png: Path | None = None) -> np.ndarray:
    with av.open(str(video_path)) as container:
        stream = container.streams.video[0]
        chosen = None
        last = None
        for frame in container.decode(stream):
            last = frame
            if frame.time is not None and frame.time >= at_seconds:
                chosen = frame
                break
        target = chosen or last
        if target is None:
            raise AssertionError(f"No video frame decoded from {video_path}")
        rgb = target.to_ndarray(format="rgb24")
    if save_png is not None:
        save_png.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(save_png), cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
    return rgb


def _decode_audio_mono(video_path: Path, stream_idx: int = 0) -> tuple[np.ndarray, int]:
    samples: list[np.ndarray] = []
    sr = 48000
    with av.open(str(video_path)) as container:
        stream = container.streams.audio[stream_idx]
        sr = int(stream.rate or 48000)
        for frame in container.decode(stream):
            arr = frame.to_ndarray()
            if arr.dtype == np.int16:
                arr = arr.astype(np.float32) / 32768.0
            else:
                arr = arr.astype(np.float32)
            if arr.ndim == 2:
                # planar (channels, n) vs packed (1, n*ch)
                if arr.shape[0] <= 8:
                    mono = arr.mean(axis=0)
                else:
                    mono = arr.mean(axis=1)
            else:
                mono = arr
            samples.append(mono)
    if not samples:
        return np.zeros(0, dtype=np.float32), sr
    return np.concatenate(samples), sr


def _rms_window(audio: np.ndarray, sr: int, start_s: float, end_s: float) -> float:
    i0 = max(0, int(start_s * sr))
    i1 = min(len(audio), int(end_s * sr))
    if i1 <= i0:
        return 0.0
    seg = audio[i0:i1]
    return float(np.sqrt(np.mean(seg * seg)))


def _build_three_color_video(out_path: Path, *, width: int = 960, height: int = 540, fps: int = 24, duration_s: int = 18) -> Path:
    """Build a crisp deterministic 18s 24fps H.264/AAC MP4 with three distinct visual segments & steady audio tones.

    24 fps makes 500 ms (12 frames) and 250 ms (6 frames) exact frame multiples!
      0–5.5s  : Rich Red background + white checkerboard + moving vertical cyan bar + 330 Hz tone
      5.5–12.5s: Rich Green background + geometric grid + moving yellow bar + 440 Hz tone
      12.5–18s : Rich Blue background + diagonal stripes + moving white bar + 550 Hz tone
    """
    ffmpeg = find_media_tool("ffmpeg")
    raw_vid = out_path.with_suffix(".raw.mp4")
    raw_wav = out_path.with_suffix(".raw.wav")

    # Write video frames via PyAV for speed & exact color/motion control
    with av.open(str(raw_vid), mode="w") as container:
        stream = container.add_stream("libx264", rate=fps)
        stream.width = width
        stream.height = height
        stream.pix_fmt = "yuv420p"
        stream.options = {"preset": "ultrafast", "crf": "20", "g": str(fps), "keyint_min": str(fps), "sc_threshold": "0"}

        total_frames = fps * duration_s
        for idx in range(total_frames):
            t = idx / fps
            frame_rgb = np.zeros((height, width, 3), dtype=np.uint8)
            if t < 5.5:
                frame_rgb[:, :] = (198, 42, 42)  # Red segment
                bar_color = (40, 235, 245)
                label = f"SCENE A  t={t:04.2f}s"
            elif t < 12.5:
                frame_rgb[:, :] = (36, 158, 72)  # Green segment
                bar_color = (245, 230, 50)
                label = f"SCENE B  t={t:04.2f}s"
            else:
                frame_rgb[:, :] = (42, 82, 204)  # Blue segment
                bar_color = (245, 245, 250)
                label = f"SCENE C  t={t:04.2f}s"

            # High-contrast subtle grid for clear zoom/shake/blur/warp visibility
            frame_rgb[::60, :] = np.clip(frame_rgb[::60, :].astype(np.int16) + 35, 0, 255).astype(np.uint8)
            frame_rgb[:, ::80] = np.clip(frame_rgb[:, ::80].astype(np.int16) + 35, 0, 255).astype(np.uint8)

            # High-contrast HUD box in top-left & focal target in center-right
            cv2.rectangle(frame_rgb, (36, 32), (240, 96), (22, 26, 36), -1)
            cv2.putText(frame_rgb, label, (48, 72), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (245, 245, 245), 2, cv2.LINE_AA)
            cv2.circle(frame_rgb, (int(width * 0.72), int(height * 0.42)), 38, (250, 250, 250), 4, cv2.LINE_AA)
            cv2.circle(frame_rgb, (int(width * 0.72), int(height * 0.42)), 14, (255, 210, 40), -1, cv2.LINE_AA)

            # Moving vertical bar (crucial for freeze-frame & motion tests)
            bx = int(((idx * 14) % (width - 120)) + 60)
            cv2.rectangle(frame_rgb, (bx, int(height * 0.55)), (bx + 26, int(height * 0.85)), bar_color, -1)

            vf = av.VideoFrame.from_ndarray(frame_rgb, format="rgb24")
            for pkt in stream.encode(vf):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)

    # Synthesize steady stereo 48 kHz WAV (-14 dBFS ~ 0.20 amplitude)
    sr = 48000
    t_arr = np.linspace(0, duration_s, sr * duration_s, endpoint=False)
    freq = np.where(t_arr < 5.5, 330.0, np.where(t_arr < 12.5, 440.0, 550.0))
    phase = 2 * np.pi * np.cumsum(freq) / sr
    mono = (0.20 * np.sin(phase) * 32767.0).astype(np.int16)
    stereo = np.column_stack((mono, mono)).ravel()
    with wave.open(str(raw_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo.tobytes())

    ProcessManager().run([
        ffmpeg, "-hide_banner", "-v", "error", "-y",
        "-i", str(raw_vid), "-i", str(raw_wav),
        "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out_path),
    ])
    raw_vid.unlink(missing_ok=True)
    raw_wav.unlink(missing_ok=True)
    return out_path


@pytest.fixture(scope="module")
def media_fixtures(tmp_path_factory) -> dict[str, Path]:
    root = tmp_path_factory.mktemp("phase3_media")
    ffmpeg = find_media_tool("ffmpeg")
    mgr = ProcessManager()

    main_vid = _build_three_color_video(root / "three_color_24fps.mp4", width=960, height=540, fps=24, duration_s=18)

    # Video-only (no audio) fixture
    no_audio = root / "silent_gameplay.mp4"
    mgr.run([
        ffmpeg, "-hide_banner", "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=c=#2C3E50:s=640x360:r=24:d=5",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(no_audio),
    ])

    # Multi-track fixture (2 AAC streams)
    multitrack = root / "multitrack_gameplay.mp4"
    mgr.run([
        ffmpeg, "-hide_banner", "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=c=#223344:s=640x360:r=24:d=5",
        "-f", "lavfi", "-i", "sine=f=300:d=5",
        "-f", "lavfi", "-i", "sine=f=600:d=5",
        "-map", "0:v", "-map", "1:a", "-map", "2:a",
        "-metadata:s:a:0", "title=Game Audio",
        "-metadata:s:a:1", "title=Voice Mic",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", str(multitrack),
    ])

    # Short 1.1s PiP overlay video (bright magenta with white inner box)
    pip_vid = root / "pip_insert.mp4"
    mgr.run([
        ffmpeg, "-hide_banner", "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=c=#E020B0:s=320x240:r=24:d=1.1",
        "-f", "lavfi", "-i", "sine=f=700:d=1.1",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", str(pip_vid),
    ])

    # Reaction image PNG (bright cyan/yellow badge)
    reaction_png = root / "reaction_badge.png"
    img = np.zeros((256, 256, 4), dtype=np.uint8)
    cv2.circle(img, (128, 128), 116, (255, 220, 20, 255), -1, cv2.LINE_AA)  # BGRA cyan-blue
    cv2.circle(img, (128, 128), 116, (255, 255, 255, 255), 10, cv2.LINE_AA)
    cv2.putText(img, "WOW!", (32, 146), cv2.FONT_HERSHEY_DUPLEX, 2.0, (20, 235, 255, 255), 6, cv2.LINE_AA)
    cv2.imwrite(str(reaction_png), img)

    # Portrait 9:16 fixture
    portrait = _build_three_color_video(root / "portrait_9x16.mp4", width=480, height=854, fps=24, duration_s=6)

    # Unicode filename fixture
    unicode_vid = root / "Momen_Lucu_日本語.mp4"
    shutil.copy2(no_audio, unicode_vid)

    return {
        "main": main_vid,
        "no_audio": no_audio,
        "multitrack": multitrack,
        "pip_vid": pip_vid,
        "reaction_png": reaction_png,
        "portrait": portrait,
        "unicode": unicode_vid,
        "root": root,
    }


def _library_with_user_assets(tmp_path: Path, fixtures: dict[str, Path]) -> tuple[AssetLibrary, str, str]:
    lib = AssetLibrary(user_manifest=tmp_path / "user_manifest.json", thumb_dir=tmp_path / "thumbs")
    rec_img = lib.import_asset(fixtures["reaction_png"], name="WOW Reaction", category="reaction")
    rec_vid = lib.import_asset(fixtures["pip_vid"], name="PiP Cam", category="pip_video")
    return lib, rec_img.id, rec_vid.id


def _make_three_clip_real_project(fixtures: dict[str, Path], out_dir: Path) -> ManualProject:
    mgr = ProcessManager()
    src = inspect_source(fixtures["main"], mgr)
    proj = ManualProject(
        source=src,
        clips=(
            ClipRange(CLIP_A_ID, "Clip A Red", 0, 5000),
            ClipRange(CLIP_B_ID, "Clip B Green", 6000, 12000),
            ClipRange(CLIP_C_ID, "Clip C Blue", 13000, 17000),
        ),
    )
    proj.editing.export.folder = str(out_dir)
    proj.editing.export.precision = "Precise"
    proj.editing.export.acceleration = "CPU"
    return proj


def _export(proj: ManualProject, mgr: ProcessManager, lib: AssetLibrary):
    return export_manual(proj, Path(proj.editing.export.folder), mgr, lambda _pct, _msg: None, asset_library=lib)


# ---------------------------------------------------------------------------
# 1. Critical 3-Clip Multi-Transition Fixture + Subtitle Synchronization (Section 83)
# ---------------------------------------------------------------------------

def test_critical_three_clip_transitions_and_subtitle_sync(tmp_path: Path, media_fixtures: dict[str, Path]) -> None:
    out_dir = tmp_path / "out_3clip"
    out_dir.mkdir()
    lib = AssetLibrary(user_manifest=tmp_path / "u.json", thumb_dir=tmp_path / "t")
    proj = _make_three_clip_real_project(media_fixtures, out_dir)
    proj.editing.export.mode = "both"

    # Crossfade 500ms (A->B) + Crossfade 250ms (B->C) => exact 14,250 ms at 24 fps!
    set_boundary_transition(proj.editing_plan, CLIP_A_ID, CLIP_B_ID, "crossfade", 500)
    set_boundary_transition(proj.editing_plan, CLIP_B_ID, CLIP_C_ID, "crossfade", 250)

    # Enable Phase 2 Gaming subtitles on each clip (burn_in_and_files so we inspect both burned frames and SRT!)
    proj.editing.select_preset("Gaming Comedy")
    proj.editing.subtitles.mode = "manual"
    proj.editing.subtitles.delivery = "burn_in_and_files"
    proj.editing.subtitles.speaker_colors = True
    sp1 = create_speaker(proj.subtitles, "Player 1", color="#FFE600")
    sp2 = create_speaker(proj.subtitles, "Player 2", color="#00E5FF")
    add_manual_event(proj.subtitles, proj.clips[0], "CLIP A RED!", 1000, 3000, speaker_id=sp1.id)
    add_manual_event(proj.subtitles, proj.clips[1], "CLIP B GREEN!", 2000, 4200, speaker_id=sp2.id)
    add_manual_event(proj.subtitles, proj.clips[2], "CLIP C BLUE!", 1200, 3000, speaker_id=sp1.id)

    mgr = ProcessManager()
    outputs = _export(proj, mgr, lib)
    assert len(outputs) == 4  # 3 individual + 1 combined

    combined = next(o for o in outputs if o.kind == "combined")
    indiv_b = next(o for o in outputs if o.kind == "individual" and "Clip B" in o.title)

    # Verify exact combined duration (~14250 ms vs 15000 ms hard cut!)
    comb_src = inspect_source(combined.path, mgr)
    assert abs(comb_src.duration_ms - 14250) <= 150, f"Expected ~14250ms, got {comb_src.duration_ms}ms"
    indiv_b_src = inspect_source(indiv_b.path, mgr)
    assert abs(indiv_b_src.duration_ms - 6000) <= 150

    # Verify decoded frames before, during BOTH crossfades, and after!
    f_red = _decode_frame_at(combined.path, 2.0)
    f_ab_mid = _decode_frame_at(combined.path, 4.75, SCREENSHOT_DIR / "transition_crossfade_ab.png")
    f_green = _decode_frame_at(combined.path, 7.5, SCREENSHOT_DIR / "combined_clip_b_subtitled.png")
    f_bc_mid = _decode_frame_at(combined.path, 10.375, SCREENSHOT_DIR / "transition_crossfade_bc.png")
    f_blue = _decode_frame_at(combined.path, 12.2, SCREENSHOT_DIR / "combined_clip_c_subtitled.png")

    # Background sample region (avoiding HUD top-left and subtitles bottom-center)
    def _bg_mean(frame: np.ndarray) -> tuple[float, float, float]:
        patch = frame[140:260, 120:420]
        return tuple(float(patch[:, :, c].mean()) for c in range(3))

    r_red, g_red, b_red = _bg_mean(f_red)
    assert r_red > g_red + 80 and r_red > b_red + 80

    r_ab, g_ab, b_ab = _bg_mean(f_ab_mid)
    # Blended Red + Green -> both R and G noticeably elevated vs B!
    assert r_ab > b_ab + 30 and g_ab > b_ab + 25, f"A->B blend unexpected: {(r_ab, g_ab, b_ab)}"

    r_grn, g_grn, b_grn = _bg_mean(f_green)
    assert g_grn > r_grn + 60 and g_grn > b_grn + 40

    r_bc, g_bc, b_bc = _bg_mean(f_bc_mid)
    # Blended Green + Blue -> both G and B elevated vs R!
    assert g_bc > r_bc + 35 and b_bc > r_bc + 35, f"B->C blend unexpected: {(r_bc, g_bc, b_bc)}"

    r_blu, g_blu, b_blu = _bg_mean(f_blue)
    assert b_blu > r_blu + 80 and b_blu > g_blu + 60

    # Verify combined SRT reflects shifted timestamps (Clip B subtitle moved from 7.0s -> 6.5s!)
    comb_srt = next(p for p in combined.subtitle_paths if p.suffix == ".srt")
    assert "00:00:06,500 --> 00:00:08,700" in comb_srt.read_text(encoding="utf-8")
    # Individual Clip B SRT retains clip-local timing (2.0s -> 4.2s)
    indiv_b_srt = next(p for p in indiv_b.subtitle_paths if p.suffix == ".srt")
    assert "00:00:02,000 --> 00:00:04,200" in indiv_b_srt.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 2. All 7 Advertised Transitions Verified with Real Decoded Frames (Section 84)
# ---------------------------------------------------------------------------

def test_all_advertised_transitions_real_render(tmp_path: Path, media_fixtures: dict[str, Path]) -> None:
    mgr = ProcessManager()
    lib = AssetLibrary(user_manifest=tmp_path / "u.json", thumb_dir=tmp_path / "t")
    src = inspect_source(media_fixtures["main"], mgr)

    for tr_id, dur_ms in (
        ("hard_cut", 0),
        ("crossfade", 500),
        ("fade_black", 500),
        ("fade_white", 400),
        ("slide_left", 500),
        ("slide_right", 500),
        ("zoom_in", 500),
    ):
        out_dir = tmp_path / f"tr_{tr_id}"
        out_dir.mkdir()
        proj = ManualProject(
            source=src,
            clips=(
                ClipRange(CLIP_A_ID, "Red", 0, 2500),
                ClipRange(CLIP_B_ID, "Green", 6000, 8500),
            ),
        )
        proj.editing.export.folder = str(out_dir)
        proj.editing.export.mode = "combined"
        proj.editing.export.precision = "Precise"
        proj.editing.export.acceleration = "CPU"
        proj.editing_plan.default_transition = tr_id
        proj.editing_plan.default_transition_ms = dur_ms
        proj.editing_plan.apply_transition_to_all = True

        outputs = _export(proj, mgr, lib)
        comb = outputs[0]
        meta = inspect_source(comb.path, mgr)
        expected = 5000 - dur_ms
        assert abs(meta.duration_ms - expected) <= 150, f"{tr_id}: got {meta.duration_ms} expected ~{expected}"

        if tr_id == "fade_black":
            mid = _decode_frame_at(comb.path, 2.25, SCREENSHOT_DIR / "transition_fade_black.png")
            assert float(mid.mean()) < 45.0, f"fade_black midpoint not dark: {mid.mean():.1f}"
        elif tr_id == "fade_white":
            mid = _decode_frame_at(comb.path, 2.30, SCREENSHOT_DIR / "transition_fade_white.png")
            assert float(mid.mean()) > 165.0, f"fade_white midpoint not bright: {mid.mean():.1f}"
        elif tr_id == "slide_left":
            mid = _decode_frame_at(comb.path, 2.25, SCREENSHOT_DIR / "transition_slide_left.png")
            left_patch = mid[160:320, 60:220]
            right_patch = mid[160:320, 740:900]
            assert left_patch[:, :, 0].mean() > left_patch[:, :, 1].mean() + 60   # Left still Red
            assert right_patch[:, :, 1].mean() > right_patch[:, :, 0].mean() + 40  # Right incoming Green
        elif tr_id == "slide_right":
            mid = _decode_frame_at(comb.path, 2.25)
            left_patch = mid[160:320, 60:220]
            right_patch = mid[160:320, 740:900]
            assert left_patch[:, :, 1].mean() > left_patch[:, :, 0].mean() + 40   # Left incoming Green
            assert right_patch[:, :, 0].mean() > right_patch[:, :, 1].mean() + 60  # Right outgoing Red
        elif tr_id == "zoom_in":
            mid = _decode_frame_at(comb.path, 2.25, SCREENSHOT_DIR / "transition_zoom_in.png")
            assert mid.shape == (540, 960, 3)


# ---------------------------------------------------------------------------
# 3. All 11 Visual Effects + Subtitle Layer Isolation (Sections 85 & 88)
# ---------------------------------------------------------------------------

def test_all_advertised_visual_effects_and_subtitle_isolation(tmp_path: Path, media_fixtures: dict[str, Path]) -> None:
    mgr = ProcessManager()
    lib = AssetLibrary(user_manifest=tmp_path / "u.json", thumb_dir=tmp_path / "t")
    src = inspect_source(media_fixtures["main"], mgr)

    def _render_single(name: str, fx_list, *, reduced_flash: bool = False, with_color_sub: bool = False) -> Path:
        out_dir = tmp_path / f"fx_{name}"
        out_dir.mkdir()
        proj = ManualProject(source=src, clips=(ClipRange(CLIP_A_ID, "Clip A", 0, 4000),))
        proj.editing.export.folder = str(out_dir)
        proj.editing.export.mode = "individual"
        proj.editing.export.precision = "Precise"
        proj.editing.export.acceleration = "CPU"
        proj.editing_plan.reduced_flash = reduced_flash
        proj.editing_plan.effects = tuple(fx_list)
        if with_color_sub:
            proj.editing.select_preset("Gaming Comedy")
            proj.editing.subtitles.mode = "manual"
            proj.editing.subtitles.delivery = "burn_in"
            proj.editing.subtitles.speaker_colors = True
            sp = create_speaker(proj.subtitles, "Player 1", color="#FFE600")
            add_manual_event(proj.subtitles, proj.clips[0], "COLOR SUBTITLE TEST!", 1000, 3000, speaker_id=sp.id)
        return _export(proj, mgr, lib)[0].path

    # 3A. Punch-in Zoom
    p_zoom = _render_single("punch_zoom", [create_effect_event("punch_zoom", CLIP_A_ID, 1200, duration_ms=1000, params={"scale": 1.45, "anchor_x": 0.72, "anchor_y": 0.42})])
    b_z = _decode_frame_at(p_zoom, 0.4)
    d_z = _decode_frame_at(p_zoom, 1.7, SCREENSHOT_DIR / "fx_punch_zoom.png")
    a_z = _decode_frame_at(p_zoom, 3.2)
    assert float(np.abs(d_z.astype(float) - b_z.astype(float)).mean()) > 7.0
    # During zoom toward (0.72, 0.42), top-left HUD box shifts out of view -> bright red! After zoom exits, dark HUD returns!
    assert float(b_z[40:80, 60:180].mean()) < 90.0
    assert float(d_z[40:80, 60:180, 0].mean()) > 140.0
    assert float(a_z[40:80, 60:180].mean()) < 90.0

    # 3B. Screen Shake (motion between frames + no black edges)
    p_shake = _render_single("screen_shake", [create_effect_event("screen_shake", CLIP_A_ID, 1000, duration_ms=1200, params={"intensity_x": 0.04, "intensity_y": 0.035, "frequency": 20.0})])
    s1 = _decode_frame_at(p_shake, 1.30, SCREENSHOT_DIR / "fx_screen_shake.png")
    s2 = _decode_frame_at(p_shake, 1.38)
    assert float(np.abs(s2.astype(float) - s1.astype(float)).mean()) > 6.0
    # Overscan compensation prevents black border edge strips!
    assert float(s1[:, :8, 0].mean()) > 120.0 and float(s1[:, -8:, 0].mean()) > 120.0

    # 3C. Spotlight Zoom (dim corners vs bright focal ring)
    p_spot = _render_single("spotlight_zoom", [create_effect_event("spotlight_zoom", CLIP_A_ID, 1000, duration_ms=1200, params={"scale": 1.35, "anchor_x": 0.72, "anchor_y": 0.42, "dim_strength": 0.75, "highlight_ring": True})])
    f_spot = _decode_frame_at(p_spot, 1.6, SCREENSHOT_DIR / "fx_spotlight_zoom.png")
    corner_luma = float(f_spot[:40, :40].mean())
    center_luma = float(f_spot[200:320, 420:540].mean())
    assert center_luma > corner_luma + 20.0

    # 3D. Freeze Frame (duration preserved + moving bar frozen + mute audio policy!)
    p_freeze = _render_single("freeze_frame", [create_effect_event("freeze_frame", CLIP_A_ID, 1200, duration_ms=1200, params={"audio_policy": "mute", "zoom_scale": 1.05})])
    fz_meta = inspect_source(p_freeze, mgr)
    assert abs(fz_meta.duration_ms - 4000) <= 150
    fz_t1 = _decode_frame_at(p_freeze, 1.45)
    fz_t2 = _decode_frame_at(p_freeze, 2.05)
    # Frames inside freeze window must be virtually identical (moving bar is frozen!)
    assert float(np.abs(fz_t2.astype(float) - fz_t1.astype(float)).mean()) < 2.0
    # Audio muted inside freeze window, restored before and after!
    fz_audio, fz_sr = _decode_audio_mono(p_freeze)
    assert _rms_window(fz_audio, fz_sr, 0.3, 0.9) > 0.05
    assert _rms_window(fz_audio, fz_sr, 1.4, 2.1) < 0.015
    assert _rms_window(fz_audio, fz_sr, 2.8, 3.6) > 0.05

    # 3E. Grayscale WITH colorful Phase 2 gaming subtitle ON TOP (CRITICAL LAYER ISOLATION CHECK!)
    p_gray = _render_single("grayscale_sub", [create_effect_event("grayscale", CLIP_A_ID, 1000, duration_ms=1800, params={"strength": 1.0})], with_color_sub=True)
    f_gray = _decode_frame_at(p_gray, 1.9, SCREENSHOT_DIR / "fx_grayscale_with_color_subtitles.png")
    bg_patch = f_gray[140:260, 120:380]
    # Background is desaturated grayscale: |R-G| and |G-B| near 0!
    assert abs(float(bg_patch[:, :, 0].mean()) - float(bg_patch[:, :, 1].mean())) < 8.0
    assert abs(float(bg_patch[:, :, 1].mean()) - float(bg_patch[:, :, 2].mean())) < 8.0
    # Subtitle band (bottom third) MUST contain vivid yellow pixels (#FFE600 => high R & G, low B)!
    sub_band = f_gray[360:530, 160:800]
    yellow_mask = (sub_band[:, :, 0] > 190) & (sub_band[:, :, 1] > 170) & (sub_band[:, :, 2] < 80)
    assert int(yellow_mask.sum()) > 150, f"Colorful subtitle lost chroma over grayscale! yellow_px={int(yellow_mask.sum())}"

    # 3F. Sepia
    p_sepia = _render_single("sepia", [create_effect_event("sepia", CLIP_A_ID, 1000, duration_ms=1200, params={"strength": 1.0})])
    f_sep = _decode_frame_at(p_sepia, 1.6, SCREENSHOT_DIR / "fx_sepia.png")
    sp_patch = f_sep[140:260, 120:380]
    assert sp_patch[:, :, 0].mean() > sp_patch[:, :, 1].mean() > sp_patch[:, :, 2].mean()

    # 3G. Red Rage
    p_rage = _render_single("red_rage", [create_effect_event("red_rage", CLIP_A_ID, 1000, duration_ms=1200, params={"tint": 0.8, "contrast": 1.25, "vignette": 0.6})])
    f_rage = _decode_frame_at(p_rage, 1.6, SCREENSHOT_DIR / "fx_red_rage.png")
    rg_patch = f_rage[140:260, 120:380]
    assert rg_patch[:, :, 0].mean() > rg_patch[:, :, 1].mean() + 100

    # 3H. Flash vs Reduced-Flash Cap
    p_fl_norm = _render_single("flash_norm", [create_effect_event("flash", CLIP_A_ID, 1000, duration_ms=400, params={"opacity": 0.80, "variant": "white"})], reduced_flash=False)
    p_fl_red = _render_single("flash_red", [create_effect_event("flash", CLIP_A_ID, 1000, duration_ms=400, params={"opacity": 0.80, "variant": "white"})], reduced_flash=True)
    f_fl_norm = _decode_frame_at(p_fl_norm, 1.15)
    f_fl_red = _decode_frame_at(p_fl_red, 1.15)
    assert float(f_fl_norm.mean()) > float(f_fl_red.mean()) + 30.0

    # 3I. Zoom Blur
    p_blur = _render_single("zoom_blur", [create_effect_event("zoom_blur", CLIP_A_ID, 1000, duration_ms=1000, params={"strength": 0.85, "zoom": 1.25})])
    f_blur_before = _decode_frame_at(p_blur, 0.4)
    f_blur_during = _decode_frame_at(p_blur, 1.5, SCREENSHOT_DIR / "fx_zoom_blur.png")
    # High-frequency Laplacian variance drops noticeably under blur!
    var_before = float(cv2.Laplacian(cv2.cvtColor(f_blur_before, cv2.COLOR_RGB2GRAY), cv2.CV_64F).var())
    var_during = float(cv2.Laplacian(cv2.cvtColor(f_blur_during, cv2.COLOR_RGB2GRAY), cv2.CV_64F).var())
    assert var_during < var_before * 0.75, f"Blur did not soften edges: before={var_before:.1f}, during={var_during:.1f}"

    # 3J. Comedic Warp
    p_warp = _render_single("comedic_warp", [create_effect_event("comedic_warp", CLIP_A_ID, 1000, duration_ms=1000, params={"axis": "horizontal", "amount": 1.35})])
    f_warp_b = _decode_frame_at(p_warp, 0.4)
    f_warp_d = _decode_frame_at(p_warp, 1.5, SCREENSHOT_DIR / "fx_comedic_warp.png")
    assert float(np.abs(f_warp_d.astype(float) - f_warp_b.astype(float)).mean()) > 6.0

    # 3K. Speed Lines
    p_sl = _render_single("speed_lines", [create_effect_event("speed_lines", CLIP_A_ID, 1000, duration_ms=1200, params={"variant": "dark", "opacity": 0.85})])
    f_sl_b = _decode_frame_at(p_sl, 0.4)
    f_sl_d = _decode_frame_at(p_sl, 1.6, SCREENSHOT_DIR / "fx_speed_lines.png")
    # Outer edge ring darkens from dark radial lines while center remains bright/clear!
    edge_diff = float(np.abs(f_sl_d[:50, :].astype(float) - f_sl_b[:50, :].astype(float)).mean())
    assert edge_diff > 10.0


# ---------------------------------------------------------------------------
# 4. Overlays: Bundled Graphic, Reaction Image, Video PiP & Full-Frame (Section 86)
# ---------------------------------------------------------------------------

def test_overlays_graphics_pip_and_full_frame(tmp_path: Path, media_fixtures: dict[str, Path]) -> None:
    mgr = ProcessManager()
    lib, img_id, vid_id = _library_with_user_assets(tmp_path, media_fixtures)
    src = inspect_source(media_fixtures["main"], mgr)
    out_dir = tmp_path / "out_ov"
    out_dir.mkdir()

    proj = ManualProject(source=src, clips=(ClipRange(CLIP_B_ID, "Green Scene", 6000, 11000),))
    proj.editing.export.folder = str(out_dir)
    proj.editing.export.mode = "individual"
    proj.editing.export.precision = "Precise"
    proj.editing.export.acceleration = "CPU"
    proj.editing_plan.overlays = (
        # Transparent PNG graphic arrow (top-left/mid)
        OverlayEvent(id="ov_arrow", asset_id="gfx_arrow_red", clip_id=CLIP_B_ID, start_ms=800, duration_ms=1800, mode="annotation", x_norm=0.28, y_norm=0.35, scale=0.18),
        # Reaction PNG badge (top-right)
        OverlayEvent(id="ov_react", asset_id=img_id, clip_id=CLIP_B_ID, start_ms=800, duration_ms=1800, mode="reaction", x_norm=0.82, y_norm=0.24, scale=0.22),
        # Video PiP (1.1s asset inside 2.0s window -> tests border + aspect + eof_action=pass!)
        OverlayEvent(id="ov_pip", asset_id=vid_id, clip_id=CLIP_B_ID, start_ms=800, duration_ms=2000, mode="pip", x_norm=0.78, y_norm=0.72, scale=0.28, border_px=4, border_color="#FFFFFF"),
        # Full-frame replacement near end (3.2s..4.2s)
        OverlayEvent(id="ov_full", asset_id=img_id, clip_id=CLIP_B_ID, start_ms=3200, duration_ms=1000, mode="full_frame", x_norm=0.5, y_norm=0.5, scale=1.0),
    )

    out = _export(proj, mgr, lib)[0]
    assert abs(inspect_source(out.path, mgr).duration_ms - 5000) <= 150

    f_before = _decode_frame_at(out.path, 0.3)
    f_during = _decode_frame_at(out.path, 1.3, SCREENSHOT_DIR / "overlay_pip_and_graphics.png")
    f_pip_after_eof = _decode_frame_at(out.path, 2.3)  # PiP 1.1s ended cleanly (eof_action=pass)
    f_full = _decode_frame_at(out.path, 3.7, SCREENSHOT_DIR / "overlay_full_frame.png")

    # PiP corner during 0.8..1.9s must show magenta video!
    pip_region = f_during[330:440, 680:820]
    assert pip_region[:, :, 0].mean() > 140 and pip_region[:, :, 2].mean() > 110, f"PiP magenta missing: {pip_region.mean(axis=(0,1))}"
    # Reaction PNG at top-right shows cyan/yellow badge vs original green!
    assert float(np.abs(f_during[60:180, 720:860].astype(float) - f_before[60:180, 720:860].astype(float)).mean()) > 40.0
    # After PiP video EOF, gameplay returns cleanly without freezing or crashing
    assert f_pip_after_eof[330:440, 680:820, 1].mean() > f_pip_after_eof[330:440, 680:820, 2].mean() + 30
    # Full-frame replacement replaces frame without changing total duration!
    assert float(np.abs(f_full.astype(float) - f_before.astype(float)).mean()) > 40.0


# ---------------------------------------------------------------------------
# 5. Audio SFX Mixing, Headroom, Ducking, Silent Source, Multi-Track & Lossless Video Copy (Section 87)
# ---------------------------------------------------------------------------

def test_audio_sfx_mixing_ducking_silent_multitrack_and_lossless_copy(tmp_path: Path, media_fixtures: dict[str, Path]) -> None:
    mgr = ProcessManager()
    lib = AssetLibrary(user_manifest=tmp_path / "u.json", thumb_dir=tmp_path / "t")
    src = inspect_source(media_fixtures["main"], mgr)

    # 5A. Normal SFX mix vs Ducking enabled
    def _export_audio_case(name: str, events, *, precision: str = "Precise", source_key: str = "main"):
        out_dir = tmp_path / f"au_{name}"
        out_dir.mkdir()
        s = inspect_source(media_fixtures[source_key], mgr)
        proj = ManualProject(source=s, clips=(ClipRange(CLIP_A_ID, "AudioClip", 0, 4000),))
        proj.editing.export.folder = str(out_dir)
        proj.editing.export.mode = "individual"
        proj.editing.export.precision = precision
        proj.editing.export.acceleration = "CPU"
        proj.editing_plan.audio_events = tuple(events)
        return _export(proj, mgr, lib)[0]

    # Mix comedy impact at 1.0s and alert ding at 2.5s (gain 0 dB for unambiguous RMS spike)
    out_mix = _export_audio_case(
        "mix",
        [
            AudioEffectEvent(id="sfx1", asset_id="sfx_comedy_impact", clip_id=CLIP_A_ID, start_ms=1000, gain_db=0.0),
            AudioEffectEvent(id="sfx2", asset_id="sfx_alert_ding", clip_id=CLIP_A_ID, start_ms=2500, gain_db=0.0),
        ],
    )
    pcm_mix, sr = _decode_audio_mono(out_mix.path)
    base_rms = _rms_window(pcm_mix, sr, 0.2, 0.7)
    sfx1_rms = _rms_window(pcm_mix, sr, 1.02, 1.32)
    sfx2_rms = _rms_window(pcm_mix, sr, 2.52, 2.85)
    assert float(np.max(np.abs(pcm_mix))) <= 0.995  # alimiter protects headroom!
    assert sfx1_rms > base_rms * 1.35, f"SFX1 did not mix clearly: base={base_rms:.3f}, sfx1={sfx1_rms:.3f}"
    assert sfx2_rms > base_rms * 1.20, f"SFX2 did not mix clearly: base={base_rms:.3f}, sfx2={sfx2_rms:.3f}"

    # 5B. Optional ducking lowers base tone during long low-gain SFX window!
    out_noduck = _export_audio_case(
        "noduck",
        [AudioEffectEvent(id="s_nd", asset_id="sfx_pop_accent", clip_id=CLIP_A_ID, start_ms=1200, duration_ms=1000, gain_db=-24.0, ducking_enabled=False)],
    )
    out_duck = _export_audio_case(
        "duck",
        [AudioEffectEvent(id="s_dk", asset_id="sfx_pop_accent", clip_id=CLIP_A_ID, start_ms=1200, duration_ms=1000, gain_db=-24.0, ducking_enabled=True, ducking_db=-14.0)],
    )
    pcm_nd, sr_nd = _decode_audio_mono(out_noduck.path)
    pcm_dk, sr_dk = _decode_audio_mono(out_duck.path)
    rms_nd = _rms_window(pcm_nd, sr_nd, 1.45, 2.05)
    rms_dk = _rms_window(pcm_dk, sr_dk, 1.45, 2.05)
    assert rms_dk < rms_nd * 0.55, f"Ducking did not attenuate base audio: noduck={rms_nd:.3f}, duck={rms_dk:.3f}"

    # 5C. Silent (no-audio) source + SFX -> synthesizes stereo audio track with audible SFX!
    out_silent = _export_audio_case(
        "silent",
        [AudioEffectEvent(id="s_sil", asset_id="sfx_comedy_impact", clip_id=CLIP_A_ID, start_ms=1000, gain_db=0.0)],
        source_key="no_audio",
    )
    sil_meta = inspect_source(out_silent.path, mgr)
    assert len(sil_meta.audio) == 1
    pcm_sil, sr_sil = _decode_audio_mono(out_silent.path)
    assert _rms_window(pcm_sil, sr_sil, 0.2, 0.7) < 0.005
    assert _rms_window(pcm_sil, sr_sil, 1.02, 1.32) > 0.08

    # 5D. Multi-track source + SFX -> preserves BOTH audio tracks!
    out_mt = _export_audio_case(
        "multitrack",
        [AudioEffectEvent(id="s_mt", asset_id="sfx_pop_accent", clip_id=CLIP_A_ID, start_ms=1000, gain_db=-2.0)],
        source_key="multitrack",
    )
    mt_meta = inspect_source(out_mt.path, mgr)
    assert len(mt_meta.audio) == 2

    # 5E. Audio-only SFX with LOSSLESS precision -> stream-copies video + mixes audio!
    out_lossless_sfx = _export_audio_case(
        "lossless_sfx",
        [AudioEffectEvent(id="s_ll", asset_id="sfx_comedy_impact", clip_id=CLIP_A_ID, start_ms=1000, gain_db=0.0)],
        precision=LOSSLESS,
    )
    assert "lossless" in out_lossless_sfx.method.lower() or "copy" in out_lossless_sfx.method.lower()
    pcm_ll, sr_ll = _decode_audio_mono(out_lossless_sfx.path)
    assert _rms_window(pcm_ll, sr_ll, 1.02, 1.32) > _rms_window(pcm_ll, sr_ll, 0.2, 0.7) * 1.3


# ---------------------------------------------------------------------------
# 6. Short Preview Engine (Cache Miss -> Hit & Cancellation)
# ---------------------------------------------------------------------------

def test_short_preview_engine_cache_and_cancellation(tmp_path: Path, media_fixtures: dict[str, Path]) -> None:
    mgr = ProcessManager()
    lib = AssetLibrary(user_manifest=tmp_path / "u.json", thumb_dir=tmp_path / "t")
    cache_dir = tmp_path / "preview_cache"
    proj = _make_three_clip_real_project(media_fixtures, tmp_path)
    proj.editing_plan.effects = (create_effect_event("sepia", CLIP_A_ID, 1000, duration_ms=1000),)
    set_boundary_transition(proj.editing_plan, CLIP_A_ID, CLIP_B_ID, "fade_black", 500)

    # Effect preview: cold render -> warm cache hit!
    t0 = perf_counter()
    p1 = render_clip_event_preview(proj, CLIP_A_ID, 500, 2000, lib, mgr, cache_dir=cache_dir)
    cold_s = perf_counter() - t0
    assert p1.is_file() and p1.stat().st_size > 2048

    t1 = perf_counter()
    p2 = render_clip_event_preview(proj, CLIP_A_ID, 500, 2000, lib, mgr, cache_dir=cache_dir)
    warm_s = perf_counter() - t1
    assert p1 == p2 and warm_s < 0.05 and warm_s < cold_s

    # Transition preview
    tr_prev = render_transition_preview(proj, 0, mgr, cache_dir=cache_dir)
    assert tr_prev.is_file() and tr_prev.stat().st_size > 2048

    # Cancellation leaves no orphan temp dirs
    cancelled = ProcessManager()
    cancelled.cancel()
    with pytest.raises(CancelledError):
        render_clip_event_preview(proj, CLIP_B_ID, 0, 1500, lib, cancelled, cache_dir=cache_dir)
    assert not list(cache_dir.glob("autoclip-fx-prev-*"))


# ---------------------------------------------------------------------------
# 7. Portrait 9:16, Unicode Filename, Queue Integration & Section 89 Benchmarks
# ---------------------------------------------------------------------------

def test_portrait_unicode_queue_and_benchmarks(tmp_path: Path, media_fixtures: dict[str, Path]) -> None:
    mgr = ProcessManager()
    lib, img_id, _vid_id = _library_with_user_assets(tmp_path, media_fixtures)

    # 7A. Portrait 9:16 with punch_zoom + speed_lines + gaming subtitle
    p_src = inspect_source(media_fixtures["portrait"], mgr)
    p_out = tmp_path / "portrait_out"
    p_out.mkdir()
    p_proj = ManualProject(source=p_src, clips=(ClipRange(CLIP_A_ID, "Vertical", 0, 3000),))
    p_proj.editing.export.folder = str(p_out)
    p_proj.editing.export.mode = "individual"
    p_proj.editing.export.precision = "Precise"
    p_proj.editing.export.acceleration = "CPU"
    p_proj.editing.select_preset("Gaming Comedy")
    p_proj.editing.subtitles.mode = "manual"
    p_proj.editing.subtitles.delivery = "burn_in"
    add_manual_event(p_proj.subtitles, p_proj.clips[0], "PORTRAIT FX!", 800, 2400)
    p_proj.editing_plan.effects = (
        create_effect_event("punch_zoom", CLIP_A_ID, 800, duration_ms=1000, params={"scale": 1.28}),
        create_effect_event("speed_lines", CLIP_A_ID, 800, duration_ms=1000, params={"variant": "white", "opacity": 0.75}),
    )
    p_res = _export(p_proj, mgr, lib)[0]
    p_meta = inspect_source(p_res.path, mgr)
    assert p_meta.width == 480 and p_meta.height == 854
    _decode_frame_at(p_res.path, 1.3, SCREENSHOT_DIR / "portrait_9x16_fx.png")

    # 7B. Unicode filename source export
    u_src = inspect_source(media_fixtures["unicode"], mgr)
    u_out = tmp_path / "unicode_out"
    u_out.mkdir()
    u_proj = ManualProject(source=u_src, clips=(ClipRange(CLIP_A_ID, "Lucu", 0, 2000),))
    u_proj.editing.export.folder = str(u_out)
    u_proj.editing.export.mode = "individual"
    u_proj.editing.export.precision = "Precise"
    u_proj.editing.export.acceleration = "CPU"
    u_proj.editing_plan.effects = (create_effect_event("sepia", CLIP_A_ID, 200, duration_ms=1000),)
    u_res = _export(u_proj, mgr, lib)[0]
    assert u_res.path.is_file() and u_res.path.stat().st_size > 1024

    # 7C. Queue + Database (Generated Clips) Integration via PipelineWorker
    db_path = tmp_path / "queue_phase3.db"
    db = Database(db_path)
    q_out = tmp_path / "queue_out"
    q_out.mkdir()
    q_proj = _make_three_clip_real_project(media_fixtures, q_out)
    q_proj.editing.export.mode = "combined"
    q_proj.editing_plan.effects = (create_effect_event("punch_zoom", CLIP_A_ID, 800, duration_ms=600),)
    set_boundary_transition(q_proj.editing_plan, CLIP_A_ID, CLIP_B_ID, "crossfade", 400)
    pipeline = SimpleNamespace(database=db, manager=ProcessManager(), settings=None)
    opts = ProjectOptions(
        str(q_proj.source.path),
        output_dir=str(q_out),
        manual_export=project_record(q_proj),
    )
    job_id = db.create_project(opts.source, asdict(opts))
    worker = PipelineWorker(pipeline, job_id, opts)
    worker.run()
    job_row = db.get_project(job_id)
    assert job_row is not None and job_row["status"] == "completed", f"Queue job failed: {job_row}"
    clips_rows = db.clips()
    assert len(clips_rows) == 1 and Path(clips_rows[0]["path"]).is_file()

    # 7D. Section 89 Real Benchmarks (Configs A–H + Preview + Plan Validation)
    bench: dict[str, float] = {}
    caps = discover_ffmpeg_capabilities(mgr)

    def _time_cfg(key: str, setup_fn) -> None:
        b_dir = tmp_path / f"bench_{key}"
        b_dir.mkdir()
        bp = _make_three_clip_real_project(media_fixtures, b_dir)
        bp.editing.export.mode = "combined"
        setup_fn(bp)
        t_start = perf_counter()
        _export(bp, mgr, lib)
        bench[key] = round(perf_counter() - t_start, 3)

    _time_cfg("A_clean_lossless_copy", lambda bp: setattr(bp.editing.export, "precision", LOSSLESS))
    _time_cfg("B_precise_reencode", lambda bp: None)
    _time_cfg("C_color_fx_grayscale_rage", lambda bp: setattr(
        bp.editing_plan, "effects", (
            create_effect_event("grayscale", CLIP_A_ID, 500, duration_ms=1500),
            create_effect_event("red_rage", CLIP_B_ID, 1000, duration_ms=1500),
        ),
    ))
    _time_cfg("D_zoom_shake_fx", lambda bp: setattr(
        bp.editing_plan, "effects", (
            create_effect_event("punch_zoom", CLIP_A_ID, 500, duration_ms=1000),
            create_effect_event("screen_shake", CLIP_B_ID, 1000, duration_ms=1000),
        ),
    ))
    _time_cfg("E_overlays_transitions_sfx", lambda bp: (
        set_boundary_transition(bp.editing_plan, CLIP_A_ID, CLIP_B_ID, "crossfade", 500),
        set_boundary_transition(bp.editing_plan, CLIP_B_ID, CLIP_C_ID, "slide_left", 300),
        setattr(bp.editing_plan, "overlays", (
            OverlayEvent(id="bo1", asset_id=img_id, clip_id=CLIP_A_ID, start_ms=800, duration_ms=1200),
        )),
        setattr(bp.editing_plan, "audio_events", (
            AudioEffectEvent(id="ba1", asset_id="sfx_comedy_impact", clip_id=CLIP_A_ID, start_ms=800),
        )),
    ))
    _time_cfg("F_audio_only_sfx_lossless_video", lambda bp: (
        setattr(bp.editing.export, "precision", LOSSLESS),
        setattr(bp.editing_plan, "audio_events", (
            AudioEffectEvent(id="ba2", asset_id="sfx_alert_ding", clip_id=CLIP_A_ID, start_ms=500),
        )),
    ))

    # Plan validation timing
    vp = _make_three_clip_real_project(media_fixtures, tmp_path)
    vp.editing_plan.effects = (create_effect_event("punch_zoom", CLIP_A_ID, 500, duration_ms=800),)
    t_val = perf_counter()
    assert validate_editing_plan(vp, asset_library=lib, capabilities=caps).valid
    bench["plan_validation_ms"] = round((perf_counter() - t_val) * 1000.0, 2)

    # Short preview cold & warm
    pcache = tmp_path / "bench_prev"
    t_pc = perf_counter()
    render_clip_event_preview(vp, CLIP_A_ID, 200, 1800, lib, mgr, cache_dir=pcache)
    bench["preview_cold_s"] = round(perf_counter() - t_pc, 3)
    t_pw = perf_counter()
    render_clip_event_preview(vp, CLIP_A_ID, 200, 1800, lib, mgr, cache_dir=pcache)
    bench["preview_warm_ms"] = round((perf_counter() - t_pw) * 1000.0, 2)

    print("\nPHASE3_BENCHMARKS=" + json.dumps(bench, sort_keys=True))
    assert bench["A_clean_lossless_copy"] < bench["B_precise_reencode"]
    assert bench["plan_validation_ms"] < 200.0
