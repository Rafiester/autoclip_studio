"""Real-media end-to-end verification & benchmarks for Phase 4 AI Comedy Director (Sections 96, 97, 99, 100, 103)."""
from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace
import wave

import av
import cv2
import numpy as np
import pytest

from autoclip_studio.database import Database
from autoclip_studio.manual_ai_director import (
    AIComedyDirectorService,
    DirectorAnalysisCache,
    MockDirectorProvider,
    approve_candidate_plan,
    build_director_context,
)
from autoclip_studio.manual_assets import AssetLibrary
from autoclip_studio.manual_export import LOSSLESS, export_manual
from autoclip_studio.manual_files import load_project, project_record, save_project
from autoclip_studio.manual_media import inspect_source
from autoclip_studio.manual_project import ClipRange, ManualProject
from autoclip_studio.manual_subtitles import add_manual_event, create_speaker
from autoclip_studio.models import ProjectOptions
from autoclip_studio.process import ProcessManager, find_media_tool
from autoclip_studio.worker import PipelineWorker

SCREENSHOT_DIR = Path(__file__).resolve().parent.parent / "docs" / "manual-clipping" / "screenshots" / "phase-4"

CLIP_A = "30000000000000000000000000000001"
CLIP_B = "30000000000000000000000000000002"
CLIP_C = "30000000000000000000000000000003"


def _decode_frame(path: Path, at_s: float, save_png: Path | None = None) -> np.ndarray:
    with av.open(str(path)) as container:
        st = container.streams.video[0]
        chosen = None
        last = None
        for fr in container.decode(st):
            last = fr
            if fr.time is not None and fr.time >= at_s:
                chosen = fr
                break
        rgb = (chosen or last).to_ndarray(format="rgb24")
    if save_png is not None:
        save_png.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(save_png), cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
    return rgb


def _decode_audio(path: Path) -> tuple[np.ndarray, int]:
    chunks = []
    sr = 48000
    with av.open(str(path)) as container:
        st = container.streams.audio[0]
        sr = int(st.rate or 48000)
        for fr in container.decode(st):
            arr = fr.to_ndarray()
            arr = arr.astype(np.float32) / 32768.0 if arr.dtype == np.int16 else arr.astype(np.float32)
            chunks.append(arr.mean(axis=0) if arr.ndim == 2 and arr.shape[0] <= 8 else (arr.mean(axis=1) if arr.ndim == 2 else arr))
    return (np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)), sr


def _rms(pcm: np.ndarray, sr: int, s: float, e: float) -> float:
    seg = pcm[max(0, int(s * sr)) : min(len(pcm), int(e * sr))]
    return float(np.sqrt(np.mean(seg * seg))) if seg.size else 0.0


@pytest.fixture(scope="module")
def e2e_video(tmp_path_factory) -> Path:
    """18s 960x540 @ 24fps 1s-GOP H.264/AAC fixture with loud reaction burst in Clip B (9.0..10.2s)."""
    root = tmp_path_factory.mktemp("phase4_e2e")
    out = root / "gaming_e2e_24fps.mp4"
    raw_v = root / "raw.mp4"
    raw_a = root / "raw.wav"
    w, h, fps, dur = 960, 540, 24, 18

    with av.open(str(raw_v), mode="w") as container:
        st = container.add_stream("libx264", rate=fps)
        st.width, st.height, st.pix_fmt = w, h, "yuv420p"
        st.options = {"preset": "ultrafast", "crf": "20", "g": str(fps), "keyint_min": str(fps), "sc_threshold": "0"}
        for idx in range(fps * dur):
            t = idx / fps
            rgb = np.zeros((h, w, 3), dtype=np.uint8)
            rgb[:, :] = (188, 44, 44) if t < 5.5 else ((38, 154, 76) if t < 12.5 else (44, 86, 198))
            rgb[::60, :] = np.clip(rgb[::60, :].astype(np.int16) + 32, 0, 255).astype(np.uint8)
            rgb[:, ::80] = np.clip(rgb[:, ::80].astype(np.int16) + 32, 0, 255).astype(np.uint8)
            cv2.rectangle(rgb, (34, 30), (250, 92), (20, 24, 34), -1)
            cv2.putText(rgb, f"t={t:04.2f}s", (48, 70), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (245, 245, 245), 2, cv2.LINE_AA)
            cv2.circle(rgb, (int(w * 0.72), int(h * 0.42)), 36, (255, 255, 255), 4, cv2.LINE_AA)
            cv2.circle(rgb, (int(w * 0.72), int(h * 0.42)), 14, (255, 220, 40), -1, cv2.LINE_AA)
            vf = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            for pkt in st.encode(vf):
                container.mux(pkt)
        for pkt in st.encode():
            container.mux(pkt)

    sr = 48000
    t_arr = np.linspace(0, dur, sr * dur, endpoint=False)
    # Normal base level 0.14; spike to 0.55 during Clip B punchline (9.0..10.2s) for real audio-feature verification!
    amp = np.where((t_arr >= 9.0) & (t_arr <= 10.2), 0.55, 0.14)
    mono = (amp * np.sin(2 * np.pi * 420 * t_arr) * 32767.0).astype(np.int16)
    with wave.open(str(raw_a), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(np.column_stack((mono, mono)).ravel().tobytes())

    ProcessManager().run([
        find_media_tool("ffmpeg"), "-hide_banner", "-v", "error", "-y",
        "-i", str(raw_v), "-i", str(raw_a),
        "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out),
    ])
    raw_v.unlink(missing_ok=True)
    raw_a.unlink(missing_ok=True)
    return out


def _build_e2e_project(video: Path, out_dir: Path) -> ManualProject:
    src = inspect_source(video, ProcessManager())
    proj = ManualProject(
        source=src,
        clips=(
            ClipRange(CLIP_A, "Setup A", 0, 5000),
            ClipRange(CLIP_B, "Punchline B", 6000, 12000),
            ClipRange(CLIP_C, "Fail C", 13000, 17000),
        ),
    )
    proj.editing.select_preset("Gaming Comedy")
    proj.editing.subtitles.mode = "manual"
    proj.editing.subtitles.delivery = "burn_in_and_files"
    proj.editing.subtitles.speaker_colors = True
    proj.editing.director.enabled = True
    proj.editing.director.mode = "text"
    proj.editing.export.folder = str(out_dir)
    proj.editing.export.precision = "Precise"
    proj.editing.export.acceleration = "CPU"
    proj.editing.export.mode = "both"

    sp1 = create_speaker(proj.subtitles, "Raka", color="#FFE600")
    sp2 = create_speaker(proj.subtitles, "Budi", color="#00E5FF")
    add_manual_event(proj.subtitles, proj.clips[0], "Aman kok santai aja", 1000, 2800, speaker_id=sp1.id)
    add_manual_event(proj.subtitles, proj.clips[1], "Woy ada orang!", 1200, 2400, speaker_id=sp2.id)
    add_manual_event(proj.subtitles, proj.clips[1], "Belakang lu anjir!", 3000, 4400, speaker_id=sp2.id)
    add_manual_event(proj.subtitles, proj.clips[2], "Yah mati deh gagal!", 1200, 3000, speaker_id=sp1.id)
    return proj


def test_phase4_full_e2e_text_audio_features_render_and_timing(tmp_path: Path, e2e_video: Path) -> None:
    mgr = ProcessManager()
    lib = AssetLibrary(user_manifest=tmp_path / "u.json", thumb_dir=tmp_path / "t")
    out_dir = tmp_path / "e2e_out"
    out_dir.mkdir()
    proj = _build_e2e_project(e2e_video, out_dir)

    ev_b2 = proj.subtitles.events_for_clip(CLIP_B)[1]  # 3000..4400 ms ("Belakang lu anjir!" -> matches 9.0..10.2s spike!)
    ev_c1 = proj.subtitles.events_for_clip(CLIP_C)[0]  # 1200..3000 ms ("Yah mati deh gagal!")

    # Verify real FFmpeg lightweight audio feature extraction detects HIGH relative energy on ev_b2!
    ctx = build_director_context(proj, include_audio_features=True, manager=mgr)
    b_segs = {s["id"]: s for s in ctx["clips"][1]["segments"]}
    assert b_segs[ev_b2.id]["audio"]["relative_energy"] == "high"
    assert b_segs[ev_b2.id]["audio"]["audio_source_kind"] == "mixed_audio"

    # Full fixture-based AI Director response (1 caption override, 1 punch zoom, 1 grayscale, 1 SFX, 1 fade_black, 1 overlay)
    ai_resp = {
        "schema_version": 1,
        "composition_revision": proj.editing_plan.composition_revision,
        "analysis_status": "complete",
        "moments": [
            {
                "id": "m_b_shock",
                "clip_id": CLIP_B,
                "category": "unexpected_reaction",
                "quality_label": "strong_match",
                "evidence_segment_ids": [ev_b2.id],
                "reason": "Sudden enemy behind teammate triggers loud reaction.",
                "editing_decisions": [
                    {"type": "visual_effect", "effect_id": "punch_zoom", "start_ms": 3000, "duration_ms": 900, "params": {"scale": 1.35}},
                    {"type": "overlay", "asset_id": "gfx_exclamation", "start_ms": 3000, "duration_ms": 900, "mode": "annotation", "x_norm": 0.22, "y_norm": 0.28, "scale": 0.20},
                    {"type": "audio_effect", "asset_id": "sfx_comedy_impact", "start_ms": 3000, "gain_db": -2.0},
                    {"type": "caption_override", "caption_id": ev_b2.id, "animation": "Pop-In", "emphasis_words": ["BELAKANG", "ANJIR"], "uppercase": True},
                ],
            },
            {
                "id": "m_c_fail",
                "clip_id": CLIP_C,
                "category": "gameplay_failure",
                "quality_label": "strong_match",
                "evidence_segment_ids": [ev_c1.id],
                "reason": "Desaturate gameplay on failure while keeping yellow caption vibrant.",
                "editing_decisions": [
                    {"type": "visual_effect", "effect_id": "grayscale", "start_ms": 1000, "duration_ms": 2200},
                ],
            },
        ],
        "transitions": [
            {"from_clip_id": CLIP_B, "to_clip_id": CLIP_C, "transition_type": "fade_black", "duration_ms": 400, "reason": "Dramatic dip into fail"},
        ],
    }

    svc = AIComedyDirectorService(asset_library=lib, cache=DirectorAnalysisCache(tmp_path / "cache"))
    mock = MockDirectorProvider([json.dumps(ai_resp)])
    st = svc.generate_plan(proj, mock, mgr, include_audio_features=True)
    assert st.status == "awaiting_review" and st.accepted_decisions == 6
    assert approve_candidate_plan(proj) is True

    # Run through real Queue PipelineWorker + SQLite Database!
    db = Database(tmp_path / "p4_queue.db")
    pipeline = SimpleNamespace(database=db, manager=ProcessManager(), settings=None)
    opts = ProjectOptions(str(e2e_video), output_dir=str(out_dir), manual_export=project_record(proj))
    job_id = db.create_project(opts.source, asdict(opts))
    PipelineWorker(pipeline, job_id, opts).run()
    row = db.get_project(job_id)
    assert row["status"] == "completed", f"Queue job failed: {row['error']}"
    rows = db.clips()
    assert len(rows) == 4  # 3 individual + 1 combined

    combined_path = Path(next(r["path"] for r in rows if "combined" in Path(r["path"]).name.lower()))
    comb_meta = inspect_source(combined_path, mgr)
    # 5000 + 6000 + 4000 - 400ms (quantized at 24fps to 417ms) ~= 14583ms!
    assert abs(comb_meta.duration_ms - 14_583) <= 180

    # Inspect actual rendered frames at exact composition timestamps!
    # Clip B starts at 5.0s -> punch_zoom + gfx_exclamation + Pop-In caption at 5.0 + 3.4s = 8.4s!
    f_b_fx = _decode_frame(combined_path, 8.4, SCREENSHOT_DIR / "p4_e2e_clip_b_punchline.png")
    # Fade-black midpoint at ~10.8s
    f_tr = _decode_frame(combined_path, 10.8, SCREENSHOT_DIR / "p4_e2e_transition_bc.png")
    assert float(f_tr.mean()) < 65.0
    # Clip C starts at 10.583s -> grayscale + vibrant yellow caption at 10.583 + 1.8s = 12.38s!
    f_c_gray = _decode_frame(combined_path, 12.38, SCREENSHOT_DIR / "p4_e2e_clip_c_grayscale_sub.png")
    bg = f_c_gray[140:260, 120:380]
    assert abs(float(bg[:, :, 0].mean()) - float(bg[:, :, 1].mean())) < 10.0  # Grayscale gameplay!
    sub_band = f_c_gray[360:530, 140:820]
    yellow_px = int(((sub_band[:, :, 0] > 180) & (sub_band[:, :, 1] > 160) & (sub_band[:, :, 2] < 85)).sum())
    assert yellow_px > 120, f"Yellow subtitle missing on Clip C grayscale: {yellow_px}"

    # Verify SFX audio energy jumped at Clip B 8.05s (5.0 + 3.0s) without hard clipping!
    pcm, sr = _decode_audio(combined_path)
    assert float(np.max(np.abs(pcm))) <= 1.05
    assert _rms(pcm, sr, 8.02, 8.32) > _rms(pcm, sr, 6.2, 6.8) * 1.4


def test_phase4_visual_context_auto_generate_offline_reopen_and_benchmarks(tmp_path: Path, e2e_video: Path) -> None:
    mgr = ProcessManager()
    lib = AssetLibrary(user_manifest=tmp_path / "u.json", thumb_dir=tmp_path / "t")
    cache = DirectorAnalysisCache(tmp_path / "bench_cache")
    svc = AIComedyDirectorService(asset_library=lib, cache=cache)
    bench: dict[str, float] = {}

    # 1. Visual Context Mode (Scenario D): approved bounded <=480p JPEG frames sent + focal anchor preserved!
    out_vis = tmp_path / "vis_out"
    out_vis.mkdir()
    p_vis = _build_e2e_project(e2e_video, out_vis)
    p_vis.editing.director.mode = "visual"
    p_vis.editing.director.allow_visual_frames = True
    p_vis.editing.director.max_sampled_frames = 4
    ev_b2 = p_vis.subtitles.events_for_clip(CLIP_B)[1]

    vis_resp = {
        "schema_version": 1, "analysis_status": "complete",
        "moments": [{
            "id": "m_vis", "clip_id": CLIP_B, "category": "reaction",
            "evidence_segment_ids": [ev_b2.id], "reason": "Focal target spotted in sampled frame.",
            "editing_decisions": [
                {"type": "visual_effect", "effect_id": "punch_zoom", "start_ms": 3000, "duration_ms": 600, "params": {"scale": 1.30, "anchor_x": 0.72, "anchor_y": 0.42}},
            ],
        }], "transitions": [],
    }
    mock_vis = MockDirectorProvider([json.dumps(vis_resp)], supports_vision=True)
    t0 = perf_counter()
    st_vis = svc.generate_plan(p_vis, mock_vis, mgr, use_cache=False, include_audio_features=True)
    bench["ai_visual_context_analysis_s"] = round(perf_counter() - t0, 3)
    assert st_vis.status == "awaiting_review"
    assert 1 <= mock_vis.recorded_requests[0]["images_count"] <= 4
    # Because real visual frames were sent, off-center focal anchor (0.72, 0.42) is preserved!
    assert st_vis.candidate_plan.effects[0].params["anchor_x"] == 0.72

    # 2. Automatic Generate mode (auto_apply=True) via export_manual + Benchmark text-only E2E
    out_auto = tmp_path / "auto_out"
    out_auto.mkdir()
    p_auto = _build_e2e_project(e2e_video, out_auto)
    p_auto.editing.export.mode = "combined"
    p_auto.editing.director.auto_apply = True
    p_auto.editing.director.review = False
    ev_b2_a = p_auto.subtitles.events_for_clip(CLIP_B)[1]
    auto_resp = {
        "schema_version": 1, "analysis_status": "complete",
        "moments": [{
            "id": "m_auto", "clip_id": CLIP_B, "category": "punchline",
            "evidence_segment_ids": [ev_b2_a.id], "reason": "Auto punch zoom.",
            "editing_decisions": [{"type": "visual_effect", "effect_id": "punch_zoom", "start_ms": 3000, "duration_ms": 500}],
        }], "transitions": [],
    }
    t_auto = perf_counter()
    auto_outs = export_manual(
        p_auto, out_auto, mgr, lambda *_: None, asset_library=lib,
        director_provider=MockDirectorProvider([json.dumps(auto_resp)]),
    )
    bench["ai_text_auto_generate_e2e_s"] = round(perf_counter() - t_auto, 3)
    assert len(auto_outs) == 1 and auto_outs[0].path.is_file()
    assert p_auto.director_state.status == "approved"

    # 3. Scenario H (Offline Reopening): save approved v4 project, reopen, export with NO provider/settings!
    saved_v4 = tmp_path / "offline_approved.autoclip.json"
    save_project(saved_v4, p_auto)
    reopened = load_project(saved_v4)
    out_off = tmp_path / "offline_out"
    out_off.mkdir()
    reopened.editing.export.folder = str(out_off)
    off_outs = export_manual(reopened, out_off, mgr, lambda *_: None, asset_library=lib, director_provider=None, settings=None)
    assert len(off_outs) == 1 and off_outs[0].path.is_file()

    # 4. Scenario I (No-Edits AI plan preserves Lossless Stream Copy!)
    out_ll = tmp_path / "lossless_noedit"
    out_ll.mkdir()
    p_ll = _build_e2e_project(e2e_video, out_ll)
    p_ll.editing.subtitles.enabled = False
    p_ll.editing.export.mode = "combined"
    p_ll.editing.export.precision = LOSSLESS
    p_ll.editing.director.auto_apply = True
    t_ll = perf_counter()
    ll_outs = export_manual(
        p_ll, out_ll, mgr, lambda *_: None, asset_library=lib,
        director_provider=MockDirectorProvider([json.dumps({"schema_version": 1, "analysis_status": "no_edits", "moments": [], "transitions": []})]),
    )
    bench["no_edits_lossless_copy_s"] = round(perf_counter() - t_ll, 3)
    assert ll_outs[0].method == "Stream copy"

    # 5. Context + Audio features timing & Cached analysis timing
    t_ctx = perf_counter()
    build_director_context(p_auto, include_audio_features=True, manager=mgr)
    bench["context_and_audio_features_ms"] = round((perf_counter() - t_ctx) * 1000.0, 1)

    t_c1 = perf_counter()
    svc.generate_plan(p_auto, MockDirectorProvider([json.dumps(auto_resp)]), mgr, use_cache=True, include_audio_features=False)
    bench["director_cold_mock_ms"] = round((perf_counter() - t_c1) * 1000.0, 1)
    t_c2 = perf_counter()
    st_warm = svc.generate_plan(p_auto, MockDirectorProvider([]), mgr, use_cache=True, include_audio_features=False)
    bench["director_warm_cache_ms"] = round((perf_counter() - t_c2) * 1000.0, 2)
    assert st_warm.usage.cache_hits == 1

    print("\nPHASE4_BENCHMARKS=" + json.dumps(bench, sort_keys=True))
