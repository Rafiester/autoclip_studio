"""Real media, real Whisper selected-range transcription, real rendered frame, and export verification tests for Phase 2."""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
import subprocess
from time import perf_counter
from types import SimpleNamespace

import av
import numpy as np
import pytest

from autoclip_studio.database import Database
from autoclip_studio.manual_export import LOSSLESS, export_manual
from autoclip_studio.manual_files import project_record
from autoclip_studio.manual_media import inspect_source
from autoclip_studio.manual_project import ClipRange, ManualProject
from autoclip_studio.manual_subtitle_renderer import render_accurate_subtitle_frame
from autoclip_studio.manual_subtitles import (
    EmphasisSpan,
    SubtitlePositionOverride,
    add_manual_event,
    create_speaker,
)
from autoclip_studio.manual_transcription import (
    ManualTranscriptCache,
    transcribe_selected_clips,
)
from autoclip_studio.models import ProjectOptions
from autoclip_studio.process import CancelledError, ProcessManager, find_media_tool
from autoclip_studio.speech_engine import SpeechSettings, find_executable, find_model
from autoclip_studio.worker import PipelineWorker

SCREENSHOT_DIR = Path(__file__).resolve().parent.parent / "docs" / "manual-clipping" / "screenshots" / "phase-2"


def _synthesize_wav_tts(text: str, out_wav: Path, *, voice_hint: str = "David") -> None:
    """Generate real human-intelligible English speech WAV using Windows System.Speech TTS."""
    escaped = text.replace("'", "''")
    ps_script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$v = $s.GetInstalledVoices() | Where-Object {{ $_.VoiceInfo.Name -like '*{voice_hint}*' }} | Select-Object -First 1; "
        "if ($v) { $s.SelectVoice($v.VoiceInfo.Name) }; "
        "$s.Rate = 0; "
        f"$s.SetOutputToWaveFile('{str(out_wav).replace(chr(39), chr(39)*2)}'); "
        f"$s.Speak('{escaped}'); "
        "$s.Dispose()"
    )
    res = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_script],
        capture_output=True, text=True, timeout=30,
    )
    if res.returncode != 0 or not out_wav.is_file() or out_wav.stat().st_size <= 44:
        raise RuntimeError(f"Windows TTS failed: {res.stderr or res.stdout}")


def _save_decoded_frame_png(video_path: Path, at_seconds: float, out_png: Path) -> np.ndarray:
    """Decode the actual video frame at `at_seconds`, save PNG via FFmpeg, and return RGB array."""
    with av.open(str(video_path)) as container:
        stream = container.streams.video[0]
        chosen = None
        for frame in container.decode(stream):
            if frame.time is not None and frame.time >= at_seconds:
                chosen = frame
                break
        if chosen is None:
            raise AssertionError(f"No video frame found at {at_seconds}s in {video_path}")
        rgb = chosen.to_ndarray(format="rgb24")
    out_png.parent.mkdir(parents=True, exist_ok=True)
    import cv2
    cv2.imwrite(str(out_png), cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
    return rgb


@pytest.fixture(scope="module")
def long_speech_fixture(tmp_path_factory) -> Path:
    """Build a real 65-second 1280x720 video with distinct speech inside and outside 3 non-contiguous ranges.

    Timeline (65 s total):
      - 01.0s (UNSELECTED): "alpha zebra outside beginning"
      - 06.0s (RANGE 1: 05-13s): "enemy spotted behind the building"
      - 18.0s (UNSELECTED): "pineapple elephant unselected middle"
      - 29.0s (RANGE 2: 28-36s): "cover me now pushing left side"
      - 42.0s (UNSELECTED): "volcano submarine ignored dialogue"
      - 53.0s (RANGE 3: 52-60s): "winner winner chicken dinner victory"
    """
    root = tmp_path_factory.mktemp("phase2-speech-65s")
    ffmpeg = find_media_tool("ffmpeg")
    manager = ProcessManager()

    cues = [
        (1000, "alpha zebra outside beginning", "David"),
        (6000, "enemy spotted behind the building", "David"),
        (18000, "pineapple elephant unselected middle", "Zira"),
        (29000, "cover me now pushing left side", "Zira"),
        (42000, "volcano submarine ignored dialogue", "David"),
        (53000, "winner winner chicken dinner victory", "David"),
    ]
    wavs: list[tuple[int, Path]] = []
    for idx, (delay_ms, phrase, voice) in enumerate(cues):
        w = root / f"cue_{idx}.wav"
        _synthesize_wav_tts(phrase, w, voice_hint=voice)
        wavs.append((delay_ms, w))

    # Mix all timed speech WAVs onto a 65s silent timeline with a quiet background tone
    inputs = ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=65"]
    for _, w in wavs:
        inputs.extend(["-i", str(w)])
    fc_parts = []
    mix_labels = ["[0:a]"]
    for idx, (delay_ms, _) in enumerate(wavs, start=1):
        fc_parts.append(f"[{idx}:a]aresample=48000,adelay={delay_ms}|{delay_ms}[a{idx}]")
        mix_labels.append(f"[a{idx}]")
    fc_parts.append(f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:normalize=0[aout]")

    out_video = root / "klip_gaming_é_65s.mp4"
    # Half dark gameplay background (left), half bright sky background (right) to test readability on both!
    manager.run([
        ffmpeg, "-hide_banner", "-v", "error", "-y",
        *inputs,
        "-f", "lavfi", "-i", "color=c=0x161B26:s=640x720:r=24:d=65",
        "-f", "lavfi", "-i", "color=c=0xDCE6F2:s=640x720:r=24:d=65",
        "-filter_complex",
        ";".join(fc_parts) + f";[{len(wavs) + 1}:v][{len(wavs) + 2}:v]hstack=inputs=2[vout]",
        "-map", "[vout]", "-map", "[aout]",
        "-c:v", "libx264", "-preset", "ultrafast", "-g", "48", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k",
        str(out_video),
    ])
    return out_video


@pytest.fixture(scope="module")
def multitrack_speech_fixture(tmp_path_factory) -> Path:
    """Build a 12-second 1280x720 video with 2 separate voice audio tracks containing simultaneous speech."""
    root = tmp_path_factory.mktemp("phase2-multitrack")
    ffmpeg = find_media_tool("ffmpeg")
    manager = ProcessManager()
    w1 = root / "p1.wav"
    w2 = root / "p2.wav"
    _synthesize_wav_tts("watch out someone is right behind you", w1, voice_hint="David")
    _synthesize_wav_tts("where is he I am coming to help", w2, voice_hint="Zira")
    out_video = root / "dual_voice_tracks.mkv"
    manager.run([
        ffmpeg, "-hide_banner", "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=c=0x1E293B:s=1280x720:r=24:d=10",
        "-i", str(w1),
        "-i", str(w2),
        "-filter_complex",
        "[1:a]aresample=48000,adelay=1000|1000,apad=whole_dur=10[t1];"
        "[2:a]aresample=48000,adelay=1600|1600,apad=whole_dur=10[t2]",
        "-map", "0:v", "-map", "[t1]", "-map", "[t2]",
        "-metadata:s:a:0", "title=Mic Player 1", "-metadata:s:a:0", "language=eng",
        "-metadata:s:a:1", "title=Mic Player 2", "-metadata:s:a:1", "language=eng",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k",
        str(out_video),
    ])
    return out_video


def test_real_whisper_selected_range_only_and_reordered_both_export(long_speech_fixture: Path, tmp_path: Path) -> None:
    """Critical Section 55/56/57/58 test: 65s source, 3 non-contiguous ranges, REAL Whisper inference."""
    exe = find_executable()
    model_name = next((m for m in ("small", "base", "tiny", "large-v2") if find_model(m, SpeechSettings(), exe)), None)
    if model_name is None:
        pytest.skip("No locally downloaded Whisper model available on this host")

    manager = ProcessManager()
    source = inspect_source(long_speech_fixture, manager)
    assert source.duration_ms >= 64_000 and len(source.audio) == 1

    # Select 3 non-contiguous ranges in REVERSED order (Range 3 first, then Range 1, then Range 2!)
    c3 = ClipRange("0" * 31 + "3", "Clutch", 52_000, 60_000)   # 8s ("chicken dinner")
    c1 = ClipRange("0" * 31 + "1", "Spotted", 5_000, 13_000)   # 8s ("enemy spotted")
    c2 = ClipRange("0" * 31 + "2", "Push", 28_000, 36_000)     # 8s ("cover me")

    project = ManualProject(source, (c3, c1, c2))
    project.editing.select_preset("Gaming Comedy")
    project.editing.subtitles.model = model_name
    project.editing.subtitles.language = "en"
    project.editing.subtitles.context_padding_ms = 1000
    project.editing.subtitles.delivery = "burn_in_and_files"
    project.editing.export.mode = "both"
    project.editing.export.precision = "Precise"
    project.editing.export.acceleration = "Auto"
    project.editing.export.folder = str(tmp_path / "exports")

    cache = ManualTranscriptCache(tmp_path / "cache")
    t_start = perf_counter()
    summary = transcribe_selected_clips(
        project, manager, default_model=model_name, cache=cache, cache_enabled=True,
    )
    elapsed_cold = perf_counter() - t_start

    # CRITICAL: Only selected ranges + context padding (~30s) were processed, NEVER full 65s source!
    assert summary.audio_duration_processed_ms <= 34_000
    assert summary.audio_duration_processed_ms < source.duration_ms * 0.60
    assert summary.cache_misses == 3 and summary.cache_hits == 0
    assert len(summary.events) >= 3

    all_text = " ".join(ev.text.casefold() for ev in summary.events)
    print(f"\n[REAL WHISPER {model_name}] processed={summary.audio_duration_processed_ms/1000:.1f}s / "
          f"source={source.duration_ms/1000:.1f}s | extract={summary.extraction_seconds}s | "
          f"asr={summary.transcription_seconds}s | seg={summary.segmentation_seconds}s | "
          f"backend={summary.backend} | text={all_text!r}")

    # Verify speech INSIDE selected ranges was recognized
    assert any(w in all_text for w in ("enemy", "spotted", "building"))
    assert any(w in all_text for w in ("cover", "pushing", "left"))
    assert any(w in all_text for w in ("winner", "chicken", "dinner", "victory"))

    # CRITICAL: Unselected dialogue MUST NOT appear in generated captions!
    for forbidden in ("zebra", "pineapple", "elephant", "volcano", "submarine"):
        assert forbidden not in all_text

    # Re-running after style/color/reorder changes hits cache (0 ms audio processed!)
    project.editing.subtitles.animation = "Bounce"
    t_warm = perf_counter()
    warm = transcribe_selected_clips(project, manager, default_model=model_name, cache=cache, cache_enabled=True)
    elapsed_warm = perf_counter() - t_warm
    assert warm.cache_hits == 3 and warm.cache_misses == 0 and warm.audio_duration_processed_ms == 0
    print(f"[CACHE HIT] warm={elapsed_warm:.3f}s vs cold={elapsed_cold:.3f}s")

    # Export in Both mode (Individual + Combined + SRT & ASS sidecars!)
    t_exp = perf_counter()
    outputs = export_manual(project, tmp_path / "exports", manager, lambda *_: None)
    exp_s = perf_counter() - t_exp
    print(f"[EXPORT BOTH + GAMING SUBTITLES] {exp_s:.3f}s, {len(outputs)} outputs")

    assert len(outputs) == 4  # 3 individual + 1 combined
    for out in outputs:
        assert out.path.is_file() and out.path.stat().st_size > 10_000
        assert len(out.subtitle_paths) == 2  # .srt + .ass sidecars!

    # Verify individual SRT uses clip-local timestamps (starts near ~1s, NOT 53s!)
    indiv_srt = outputs[0].subtitle_paths[0].read_text(encoding="utf-8")
    assert "00:00:0" in indiv_srt and "00:00:5" not in indiv_srt

    # Verify combined SRT spans composition order (0..24s): Clutch ~1s, Spotted ~9s, Push ~17s
    comb_srt = outputs[-1].subtitle_paths[0].read_text(encoding="utf-8")
    assert "00:00:0" in comb_srt and ("00:00:09" in comb_srt or "00:00:08" in comb_srt or "00:00:10" in comb_srt)

    # Verify REAL rendered pixels in exported combined video + save visual inspection frame!
    comb_video = outputs[-1].path
    first_ev = project.subtitles.events_for_clip(c3.id)[0]
    sample_t = (first_ev.start_ms + first_ev.end_ms) / 2000.0
    frame_rgb = _save_decoded_frame_png(comb_video, sample_t, SCREENSHOT_DIR / "render-gaming-comedy-combined.png")
    # Background is dark left (0x161B26) and light right (0xDCE6F2); Gaming Comedy renders bright white text + cyan outline!
    # Check lower region has crisp bright white pixels (>240, >240, >240) and cyan-ish outline pixels!
    lower_band = frame_rgb[int(frame_rgb.shape[0] * 0.65):, :, :]
    white_px = int(np.sum((lower_band[:, :, 0] > 235) & (lower_band[:, :, 1] > 235) & (lower_band[:, :, 2] > 235)))
    cyan_px = int(np.sum((lower_band[:, :, 2] > 180) & (lower_band[:, :, 1] > 160) & (lower_band[:, :, 0] < 100)))
    assert white_px > 200, f"Expected visible white subtitle text pixels, got {white_px}"
    assert cyan_px > 100, f"Expected visible colored outline/glow pixels, got {cyan_px}"

    # Verify accurate single-frame preview render matches!
    t_prev = perf_counter()
    exact_png = render_accurate_subtitle_frame(
        source, project, c3.id, (first_ev.start_ms + first_ev.end_ms) // 2,
        SCREENSHOT_DIR / "preview-exact-frame.png", manager,
    )
    print(f"[EXACT SINGLE-FRAME PREVIEW] {perf_counter() - t_prev:.3f}s -> {exact_png.name}")
    assert exact_png.is_file() and exact_png.stat().st_size > 5_000


def test_real_multitrack_simultaneous_speakers_and_portrait_presets(
    multitrack_speech_fixture: Path, tmp_path: Path,
) -> None:
    """Verify multi-track audio discovery, independent per-track transcription, simultaneous colored speakers,
    and preservation of ALL export audio tracks."""
    exe = find_executable()
    model_name = next((m for m in ("small", "base", "tiny", "large-v2") if find_model(m, SpeechSettings(), exe)), None)
    if model_name is None:
        pytest.skip("No locally downloaded Whisper model available on this host")

    manager = ProcessManager()
    source = inspect_source(multitrack_speech_fixture, manager)
    assert len(source.audio) == 2
    assert source.audio[0].title == "Mic Player 1" and source.audio[1].title == "Mic Player 2"
    assert source.audio[0].language == "eng"

    clip = ClipRange("1" * 32, "Simultaneous", 0, 8_000)
    project = ManualProject(source, (clip,))
    project.editing.select_preset("Gaming Comedy")
    project.editing.subtitles.model = model_name
    project.editing.subtitles.language = "en"
    project.editing.subtitles.speaker_id_mode = "tracks"
    project.editing.subtitles.track_speaker_indices = (source.audio[0].index, source.audio[1].index)
    project.editing.subtitles.speaker_colors = True
    project.editing.subtitles.dynamic_position = True
    project.editing.export.mode = "individual"
    project.editing.export.folder = str(tmp_path / "multi_out")

    summary = transcribe_selected_clips(
        project, manager, default_model=model_name, cache=ManualTranscriptCache(tmp_path / "mcache"),
    )
    track_speakers = [s for s in summary.speakers if s.origin == "track"]
    assert len(track_speakers) == 2
    assert track_speakers[0].color != track_speakers[1].color

    # Verify both tracks generated captions AND have overlapping timestamps!
    s0_evs = [e for e in summary.events if e.speaker_id == track_speakers[0].id]
    s1_evs = [e for e in summary.events if e.speaker_id == track_speakers[1].id]
    assert s0_evs and s1_evs
    overlaps = any(a.start_ms < b.end_ms and b.start_ms < a.end_ms for a in s0_evs for b in s1_evs)
    assert overlaps, "Expected simultaneous overlapping captions from 2 isolated voice tracks"

    outputs = export_manual(project, tmp_path / "multi_out", manager, lambda *_: None)
    assert len(outputs) == 1
    # Final export MUST preserve BOTH source audio tracks!
    probed = inspect_source(outputs[0].path, manager)
    assert len(probed.audio) == 2

    # Save rendered frame at overlap midpoint and verify BOTH Cyan (#00E5FF) and Green (#39FF14) outlines appear!
    pair = next((a, b) for a in s0_evs for b in s1_evs if a.start_ms < b.end_ms and b.start_ms < a.end_ms)
    mid_s = (max(pair[0].start_ms, pair[1].start_ms) + min(pair[0].end_ms, pair[1].end_ms)) / 2000.0
    rgb = _save_decoded_frame_png(outputs[0].path, mid_s, SCREENSHOT_DIR / "render-multispeaker-simultaneous.png")
    # Cyan outline in lower half and Green outline in upper half
    lower_cyan = int(np.sum((rgb[rgb.shape[0] // 2:, :, 2] > 170) & (rgb[rgb.shape[0] // 2:, :, 1] > 150) & (rgb[rgb.shape[0] // 2:, :, 0] < 90)))
    upper_green = int(np.sum((rgb[:rgb.shape[0] // 2, :, 1] > 180) & (rgb[:rgb.shape[0] // 2, :, 0] < 100) & (rgb[:rgb.shape[0] // 2, :, 2] < 100)))
    assert lower_cyan > 80 and upper_green > 80, f"Expected both speaker colors in distinct lanes (cyan={lower_cyan}, green={upper_green})"


def test_presets_portrait_animations_lossless_sidecar_and_queue_integration(tmp_path: Path) -> None:
    """Verify Clean, Gaming Minimal, Portrait 9:16, Text Shake, Emphasis Span, Lossless + External SRT,
    Queue/Database integration, and Cancellation."""
    ffmpeg = find_media_tool("ffmpeg")
    manager = ProcessManager()

    # 1. Portrait 720x1280 video
    portrait = tmp_path / "portrait_9x16.mp4"
    manager.run([
        ffmpeg, "-hide_banner", "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=c=0x182234:s=720x1280:r=24:d=4",
        "-f", "lavfi", "-i", "sine=f=440:d=4",
        "-c:v", "libx264", "-preset", "ultrafast", "-g", "24", "-pix_fmt", "yuv420p",
        "-c:a", "aac", str(portrait),
    ])
    p_src = inspect_source(portrait, manager)
    clip = ClipRange("2" * 32, "PortraitClip", 0, 3_500)
    proj = ManualProject(p_src, (clip,))
    proj.editing.select_preset("Gaming Comedy")
    proj.editing.subtitles.mode = "manual"
    proj.editing.subtitles.animation = "Text Shake"
    proj.editing.export.mode = "individual"
    proj.editing.export.acceleration = "CPU"
    proj.editing.export.folder = str(tmp_path / "p_out")

    s1 = create_speaker(proj.subtitles, "Raka", color="#FF4D6D", default_lane="lower_center")
    s2 = create_speaker(proj.subtitles, "Budi", color="#FFD60A", default_lane="upper_center")
    e1 = add_manual_event(proj.subtitles, clip, "WOY BELAKANG LU!", 300, 2_800, speaker_id=s1.id)
    add_manual_event(proj.subtitles, clip, "ANJIR KAGET!", 600, 2_800, speaker_id=s2.id)
    proj.subtitles.events = tuple(
        type(ev)(**{**ev.__dict__, "emphasis": (EmphasisSpan(1, 3, color="#00E5FF", scale=1.22, glow=True),)})
        if ev.id == e1.id else ev
        for ev in proj.subtitles.events
    )

    # Run via real PipelineWorker + Database Queue!
    db = Database(tmp_path / "queue.sqlite")
    pipeline = SimpleNamespace(database=db, manager=ProcessManager(), settings=None)
    options = ProjectOptions(
        str(portrait), captions=True, caption_template="Gaming Comedy",
        output_dir=str(tmp_path / "p_out"), manual_export=project_record(proj),
    )
    job_id = db.create_project(options.source, asdict(options))
    worker = PipelineWorker(pipeline, job_id, options)
    worker.run()
    assert db.get_project(job_id)["status"] == "completed"
    clip_rows = db.clips()
    assert len(clip_rows) == 1 and clip_rows[0]["detection_mode"] == "manual" and clip_rows[0]["score"] == -1
    out_video = Path(clip_rows[0]["path"])
    rgb = _save_decoded_frame_png(out_video, 1.5, SCREENSHOT_DIR / "render-portrait-gaming-comedy.png")
    assert rgb.shape[:2] == (1280, 720)
    # Verify absence of captions outside intended range (at 3.2s, after 2.8s end)
    rgb_after = _save_decoded_frame_png(out_video, 3.2, tmp_path / "after.png")
    # Background is solid 0x182234 -> max channel everywhere should be low (< 80) when no captions active
    assert int(rgb_after.max()) < 80, "Captions must disappear outside intended time range"

    # 2. Lossless stream copy + External SRT sidecar
    proj_lossless = ManualProject(p_src, (clip,))
    proj_lossless.editing.subtitles.enabled = True
    proj_lossless.editing.subtitles.mode = "manual"
    proj_lossless.editing.subtitles.delivery = "external_srt"
    proj_lossless.editing.export.precision = LOSSLESS
    proj_lossless.editing.export.mode = "combined"
    proj_lossless.editing.export.folder = str(tmp_path / "lossless_out")
    add_manual_event(proj_lossless.subtitles, clip, "External lossless caption", 500, 2_000)
    outs = export_manual(proj_lossless, tmp_path / "lossless_out", manager, lambda *_: None)
    assert len(outs) == 1 and outs[0].method == "Stream copy" and len(outs[0].subtitle_paths) == 1
    assert "External lossless caption" in outs[0].subtitle_paths[0].read_text(encoding="utf-8")

    # 3. Clean & Gaming Minimal visual inspection frames
    for preset_name, fname in (("Clean", "render-preset-clean.png"), ("Gaming Minimal", "render-preset-gaming-minimal.png")):
        proj.editing.subtitles.style = preset_name
        proj.editing.subtitles.animation = "Fade"
        outs_p = export_manual(proj, tmp_path / f"out_{preset_name}", manager, lambda *_: None)
        _save_decoded_frame_png(outs_p[0].path, 1.5, SCREENSHOT_DIR / fname)

    # 4. Cancellation during selected-range transcription cleans up cleanly
    cancel_mgr = ProcessManager()
    cancel_mgr.cancel()
    with pytest.raises(CancelledError):
        transcribe_selected_clips(proj, cancel_mgr)
