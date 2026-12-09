from dataclasses import replace
from pathlib import Path
import sys
from time import perf_counter

import av
import numpy as np
import pytest

from autoclip_studio.manual_export import LOSSLESS, export_manual, validate_export
from autoclip_studio.manual_files import load_project, project_from_record, project_record, save_project
from autoclip_studio.manual_media import decode_frame, inspect_source, probe, waveform_envelope
from autoclip_studio.manual_project import ClipRange, ManualProject, parse_timestamp
from autoclip_studio.process import CancelledError, ProcessManager, find_media_tool


@pytest.fixture(scope="module")
def source_video(tmp_path_factory):
    path = tmp_path_factory.mktemp("manual-phase-one") / "fixture \u00e9 with spaces.mp4"
    filter_graph = (
        "color=red:size=160x96:duration=7:rate=24[r];"
        "color=green:size=160x96:duration=7:rate=24[g];"
        "color=blue:size=160x96:duration=7:rate=24[b];"
        "[r][g][b]concat=n=3:v=1:a=0[video]"
    )
    ProcessManager().run([
        find_media_tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "sine=f=300:d=21",
        "-f", "lavfi", "-i", "sine=f=700:d=21", "-filter_complex", filter_graph,
        "-map", "[video]", "-map", "0:a", "-map", "1:a", "-c:v", "libx264",
        "-g", "48", "-keyint_min", "48", "-sc_threshold", "0", "-c:a", "aac", path,
    ])
    return path


def _project(path, folder):
    source = inspect_source(path, ProcessManager())
    project = ManualProject(source)
    project.editing.export.folder = str(folder)
    project.editing.export.acceleration = "CPU"
    return project


def _clip_ms(start, end, name, index):
    return ClipRange(f"{index:032x}", name, start, end)


def test_timestamp_and_project_roundtrip(source_video, tmp_path):
    assert parse_timestamp("1:02:03.456") == 3_723_456
    assert parse_timestamp("23.976") == 23_976
    for invalid in ("-2", "NaN", "00:61:01", "a", "1:90"):
        with pytest.raises(ValueError):
            parse_timestamp(invalid)
    project = _project(source_video, tmp_path)
    project.clips = (_clip_ms(16_000, 19_000, "Blue", 1), _clip_ms(2100, 5100, "Red", 2))
    assert [(start, end) for _, start, end in project.composition()] == [(0, 3000), (3000, 6000)]
    folder = tmp_path / "project.autoclip.json"
    save_project(folder, project)
    assert load_project(folder) == project
    with pytest.raises(ValueError, match="separate"):
        save_project(source_video, project)
    data = project_record(project)
    data["clips"][0]["end_ms"] = -10
    with pytest.raises(ValueError, match="invalid"):
        project_from_record(data)


def test_metadata_frames_and_waveform(source_video):
    manager = ProcessManager()
    elapsed = []
    for _ in range(3):
        before = perf_counter()
        source = inspect_source(source_video, manager)
        elapsed.append(round(perf_counter() - before, 3))
    print(f"Metadata probes: {elapsed} s · {source.size_bytes:,} bytes")
    assert len(source.audio) == 2
    assert source.width == 160 and source.nominal_rate == "24" and source.time_base
    first = decode_frame(source, 0, 0, manager)
    next_frame = decode_frame(source, first.pts_us, 1, manager)
    back = decode_frame(source, next_frame.pts_us, -1, manager)
    assert (first.pts_us, next_frame.pts_us, back.pts_us) == (0, 41_667, 0)
    assert first.rgb.shape == (96, 160, 3)
    peaks = waveform_envelope(source, manager)
    assert len(peaks) == 2400 and 0.02 < max(peaks) < 1


@pytest.mark.parametrize("mode", ("individual", "combined", "both"))
def test_precise_export_reordered_noncontiguous_ranges(source_video, tmp_path, mode):
    project = _project(source_video, tmp_path)
    project.clips = (_clip_ms(16_000, 19_000, "Blue", 1), _clip_ms(2000, 5000, "Red", 2),
                     _clip_ms(8000, 12_000, "Green", 3))
    project.editing.export.mode = mode
    phases = []
    staging_samples = []

    def record(percent, stage):
        phases.append((percent, stage))
        if stage.startswith(("Verifying", "Finalizing")):
            staging_samples.append(sum(path.stat().st_size for path in tmp_path.glob(".manual-work-*/*.mp4")))

    before = perf_counter()
    outputs = export_manual(project, tmp_path, ProcessManager(), record)
    print(f"Precise {mode}: {perf_counter() - before:.3f}s, sampled staging {max(staging_samples):,} bytes")
    assert len(outputs) == {"individual": 3, "combined": 1, "both": 4}[mode]
    assert phases[0][0] == 0 and phases[-1] == (99, "Finalizing export")
    assert not list(tmp_path.glob(".manual-work-*"))
    if mode == "individual":
        assert [item.title for item in outputs] == ["Blue", "Red", "Green"]
        return
    result = outputs[-1]
    assert abs(result.duration_ms - 10_000) <= 160
    with av.open(str(result.path)) as container:
        assert len(container.streams.audio) == 2
        samples = {}
        for frame_count, frame in enumerate(container.decode(video=0), 1):
            for index, target in enumerate((1.0, 4.0, 8.0)):
                if frame.time >= target and index not in samples:
                    samples[index] = int(frame.to_ndarray(format="rgb24")[40, 40].argmax())
        assert frame_count == 240
        assert samples == {0: 2, 1: 0, 2: 1}
        for track in container.streams.audio:
            assert abs(float(track.duration * track.time_base) - 10) < 0.16


def test_copy_and_invalid_boundaries(source_video, tmp_path):
    project = _project(source_video, tmp_path)
    project.editing.export.precision = LOSSLESS
    project.clips = (_clip_ms(2000, 4000, "Red", 1), _clip_ms(8000, 10_000, "Green", 2))
    start = perf_counter()
    combined, = export_manual(project, tmp_path, ProcessManager(), lambda *_: None)
    print(f"Stream copy combined: {perf_counter() - start:.3f}s, {combined.duration_ms} ms")
    assert combined.method == "Stream copy" and 3900 <= combined.duration_ms <= 4300
    project.clips = (_clip_ms(2400, 4000, "Off keyframe", 1),)
    with pytest.raises(ValueError, match="keyframe"):
        export_manual(project, tmp_path, ProcessManager(), lambda *_: None)
    project.source = replace(project.source, codec="vp9")
    with pytest.raises(ValueError, match="Lossless MP4"):
        validate_export(project)


def test_export_cancellation(source_video, tmp_path):
    project = _project(source_video, tmp_path)
    project.clips = (_clip_ms(2000, 8000, "Cancelled", 1),)
    manager = ProcessManager()

    def progress(_percent, stage):
        if stage.startswith("Exporting"):
            manager.cancel()

    with pytest.raises(CancelledError):
        export_manual(project, tmp_path, manager, progress)
    assert not list(tmp_path.iterdir())


def test_vfr_nonzero_origin_no_audio_portrait(tmp_path):
    video = tmp_path / "portrait.mkv"
    manager = ProcessManager()
    manager.run([
        find_media_tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=96x160:rate=30:duration=3",
        "-vf", "select=not(mod(n\\,2))+not(mod(n\\,5))", "-fps_mode", "vfr",
        "-c:v", "libx264", "-output_ts_offset", "2", video,
    ])
    project = _project(video, tmp_path / "exports")
    source = project.source
    assert source.origin_us == 2_000_000 and 2900 <= source.duration_ms <= 3000 and not source.audio
    first = decode_frame(source, 0, 0, manager)
    second = decode_frame(source, first.pts_us, 1, manager)
    third = decode_frame(source, second.pts_us, 1, manager)
    fourth = decode_frame(source, third.pts_us, 1, manager)
    assert fourth.pts_us - third.pts_us != third.pts_us - second.pts_us
    project.clips = (_clip_ms(500, 1900, "Portrait", 1),)
    output, = export_manual(project, Path(project.editing.export.folder), manager, lambda *_: None)
    result = inspect_source(output.path, manager)
    assert (result.width, result.height) == (96, 160)
    assert not result.audio and abs(result.duration_ms - 1400) <= 160


def test_hardware_failure_can_fallback_to_cpu(source_video, tmp_path, monkeypatch):
    from autoclip_studio import manual_export as engine

    project = _project(source_video, tmp_path)
    project.clips = (_clip_ms(2100, 3200, "Fallback", 1),)
    project.editing.export.acceleration = "Auto"
    monkeypatch.setattr(engine, "detect_hw_encoder", lambda _: "nvenc")
    original = engine._encoder_args
    monkeypatch.setattr(engine, "_encoder_args",
                        lambda name: ["-c:v", "unavailable_test_encoder"] if name == "nvenc" else original(name))
    stages = []
    video, = export_manual(project, tmp_path, ProcessManager(), lambda _, stage: stages.append(stage))
    assert video.path.is_file()
    assert any("CPU encoding" in stage for stage in stages)


def test_position_of_offset_audio_in_precise_export(tmp_path):
    source_path = tmp_path / "offset audio.mp4"
    manager = ProcessManager()
    manager.run([
        find_media_tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=96x64:rate=25:d=3",
        "-itsoffset", "0.25", "-f", "lavfi", "-i", "sine=f=440:d=2.5", "-c:v", "libx264",
        "-c:a", "aac", source_path,
    ])
    project = _project(source_path, tmp_path / "exports")
    project.clips = (_clip_ms(0, 2000, "Offset", 1),)
    result, = export_manual(project, Path(project.editing.export.folder), manager, lambda *_: None)
    with av.open(str(result.path)) as container:
        video, audio = container.streams.video[0], container.streams.audio[0]
        delta = float(audio.start_time * audio.time_base - video.start_time * video.time_base)
        assert abs(delta - 0.25) <= 0.05


@pytest.mark.parametrize("rate", ("24000/1001", "30000/1001", "60000/1001"))
def test_fractional_frame_rates(tmp_path, rate):
    from fractions import Fraction

    path = tmp_path / "fractional.mov"
    manager = ProcessManager()
    manager.run([find_media_tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i",
                 f"testsrc2=size=96x64:rate={rate}:duration=1", "-c:v", "libx264", path])
    source = inspect_source(path, manager)
    assert source.nominal_rate == rate
    frame = decode_frame(source, 0, 1, manager)
    assert abs(frame.pts_us - round(1_000_000 / Fraction(rate))) <= 1


@pytest.mark.parametrize(("extension", "codec"), (("ts", "libx264"), ("webm", "libvpx-vp9"), ("m4v", "libx264")))
def test_source_containers(tmp_path, extension, codec):
    path = tmp_path / f"source.{extension}"
    manager = ProcessManager()
    args = ["-f", "mp4"] if extension == "m4v" else []
    manager.run([find_media_tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i",
                 "testsrc2=size=128x96:rate=30:duration=2", "-c:v", codec, *args, path])
    project = _project(path, tmp_path / "out")
    assert inspect_source(path, manager).duration_ms >= 1900
    project.clips = (_clip_ms(300, 1400, "Media", 1),)
    output, = export_manual(project, Path(project.editing.export.folder), manager, lambda *_: None)
    assert abs(output.duration_ms - 1100) <= 160


def test_probe_keeps_diagnostics_out_of_json(tmp_path):
    class DiagnosticProbe(ProcessManager):
        def run(self, command, **kwargs):
            return super().run([
                sys.executable, "-c",
                'import sys; print("[mpegts] corrupt packet", file=sys.stderr, flush=True); '
                'print(\'{ "format": {"format_name": "mpegts"}, "streams": [] }\')',
            ], **kwargs)

    assert probe(tmp_path / "recording.ts", DiagnosticProbe(), detailed=True)["format"]["format_name"] == "mpegts"


@pytest.mark.parametrize("case", ("continuous", "forward-jump", "backward-jump", "missing-duration"))
def test_transport_stream_preview_and_export(tmp_path, monkeypatch, case):
    monkeypatch.setattr("autoclip_studio.manual_media.CACHE_DIR", tmp_path / "cache")
    manager = ProcessManager()
    path = tmp_path / ("recording.mpg" if case == "missing-duration" else "recording.ts")
    ffmpeg = find_media_tool("ffmpeg")

    def make_segment(target, color, offset, tone):
        manager.run([
            ffmpeg, "-v", "error", "-f", "lavfi", "-i", f"color={color}:s=96x64:r=25:d=2",
            "-f", "lavfi", "-i", f"sine=f={tone}:r=48000:d=2",
            "-vf", "drawbox=c=white:t=fill:enable='gte(t,0.72)'",
            "-af", "volume='if(gte(t,0.72),1,0)':eval=frame", "-c:v", "libx264", "-g", "25",
            "-c:a", "aac", "-output_ts_offset", str(offset), "-f", "mpegts", target,
        ])

    discontinuous = case.endswith("-jump")
    if discontinuous:
        first, second = tmp_path / "first.ts", tmp_path / "second.ts"
        make_segment(first, "red", 5, 440)
        make_segment(second, "blue", 21 if case == "forward-jump" else 1, 660)
        path.write_bytes(first.read_bytes() + second.read_bytes())
    else:
        make_segment(path, "blue", 5, 660)

    if case == "missing-duration":
        def probe_without_duration(filename, manager, *, detailed):
            info = probe(filename, manager, detailed=detailed)
            if filename == path:
                for section in (info["format"], *info["streams"]):
                    section.pop("duration", None)
            return info

        monkeypatch.setattr("autoclip_studio.manual_media.probe", probe_without_duration)
    project = _project(path, tmp_path / "exports")
    source = project.source
    assert (source.width, source.height, source.nominal_rate, source.codec) == (96, 64, "25", "h264")
    assert len(source.audio) == 1 and source.audio[0].codec == "aac"
    assert source.path == path and source.container == "mpegts"
    assert bool(source.timeline_path) == (case != "continuous")
    assert abs(source.duration_ms - (4000 if discontinuous else 2000)) <= 100
    if case == "continuous":
        assert source.origin_us > 5_000_000
        assert source.time_base == "1/90000"
    start = 2350 if discontinuous else 350
    frame = decode_frame(source, start * 1000, 0, manager)
    assert start <= frame.selection_ms <= start + 40
    assert frame.rgb[0, 0, 2] > 200

    project.clips = (_clip_ms(start, start + 800, "Blue", 1),)
    saved = project_record(project)
    assert "timeline_path" not in saved["source"]
    output, = export_manual(project_from_record(saved), Path(project.editing.export.folder), manager, lambda *_: None)
    assert abs(output.duration_ms - 800) <= 45
    with av.open(str(output.path)) as container:
        frames = container.decode(video=0)
        assert next(frames).to_ndarray(format="rgb24")[0, 0, 2] > 200
        flash = next(frame.time for frame in frames if frame.to_ndarray(format="rgb24")[0, 0, 0] > 200)
    with av.open(str(output.path)) as container:
        beep = next(frame.time for frame in container.decode(audio=0) if np.max(np.abs(frame.to_ndarray())) > 0.04)
    assert abs(flash - 0.37) <= 0.08
    assert abs(flash - beep) <= 0.05


def test_actual_hardware_encoder_when_present(source_video, tmp_path):
    from autoclip_studio.media import probe
    from autoclip_studio.rendering import detect_hw_encoder

    manager = ProcessManager()
    backend = detect_hw_encoder(manager)
    if backend == "cpu":
        pytest.skip("No compatible hardware encoder on this host")
    project = _project(source_video, tmp_path)
    project.clips = (_clip_ms(2000, 3600, "Hardware", 1),)
    project.editing.export.acceleration = "Auto"
    job, = export_manual(project, tmp_path, manager, lambda *_: None)
    video, *_ = probe(job.path, manager, detailed=True)["streams"]
    # Combined concat may remux away the originating encoder tag.
    if backend == "nvenc":
        project.editing.export.mode = "individual"
        individual, = export_manual(project, tmp_path, manager, lambda *_: None)
        video, *_ = probe(individual.path, manager, detailed=True)["streams"]
        assert "nvenc" in video.get("tags", {}).get("encoder", "")
    print(f"Manual Auto hardware run used {backend}: {job.duration_ms} ms")


def test_saved_queue_snapshot_failure_retry_and_cancel(source_video, tmp_path):
    from dataclasses import asdict
    from types import SimpleNamespace

    from autoclip_studio.database import Database
    from autoclip_studio.models import ProjectOptions
    from autoclip_studio.worker import PipelineWorker

    destination = tmp_path / "occupied"
    destination.touch()
    project = _project(source_video, destination)
    project.clips = (_clip_ms(2000, 3800, "Saved title", 1),)
    options = ProjectOptions(str(source_video), manual_export=project_record(project), output_dir=str(destination))
    project.clips = (_clip_ms(8000, 9000, "Later edit", 2),)
    database = Database(tmp_path / "jobs.sqlite")
    pipeline = SimpleNamespace(database=database, manager=ProcessManager())
    job = database.create_project(options.source, asdict(options))
    errors = []
    worker = PipelineWorker(pipeline, job, options)
    worker.failed.connect(lambda _, message: errors.append(message))
    worker.run()
    assert database.get_project(job)["status"] == "failed" and errors
    assert not database.clips()

    destination.unlink()
    database.update_project(job, status="queued")
    worker.run()
    assert database.get_project(job)["status"] == "completed"
    assert database.clips()[0]["title"] == f"{source_video.stem} combined"
    assert abs(database.clips()[0]["duration"] - 1.8) <= 0.16

    cancelled = database.create_project(options.source, asdict(options))
    worker = PipelineWorker(pipeline, cancelled, options)
    worker.progress.connect(lambda percent, stage: pipeline.manager.cancel()
                            if percent > 0 and stage.startswith("Exporting") else None)
    worker.run()
    assert database.get_project(cancelled)["status"] == "cancelled"
    assert len(database.clips()) == 1
    assert not list(destination.glob(".manual-work-*"))
