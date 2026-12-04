"""FFmpeg-backed export of a saved, ordered Manual Clipping snapshot."""

from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory, mkdtemp

from .diagnostics import LOG, redact
from .manual_files import source_signature
from .manual_media import inspect_source
from .manual_project import ManualProject, MediaSource
from .process import ProcessManager, find_media_tool
from .project_naming import sanitize_project_dir_name
from .rendering import detect_hw_encoder

LOSSLESS = "Lossless when compatible"


@dataclass(frozen=True)
class ManualOutput:
    path: Path
    title: str
    duration_ms: int
    kind: str
    method: str


def validate_export(project: ManualProject, *, require_folder: bool = True) -> None:
    source, editing = project.source, project.editing
    options = editing.export
    if not source or not project.clips:
        raise ValueError("Select at least one clip before exporting.")
    if any(not 0 <= clip.start_ms < clip.end_ms <= source.duration_ms for clip in project.clips):
        raise ValueError("Every range must fit inside the source duration.")
    if (editing.preset != "Original / Clean Cut" or editing.subtitles.enabled or editing.effects.enabled
            or editing.transitions.kind != "Hard Cut" or editing.director.enabled or editing.audio.enhance
            or editing.audio.contextual_sounds):
        raise ValueError("Choose Original / Clean Cut and turn off features reserved for later phases.")
    if (options.mode not in {"individual", "combined", "both"} or options.precision not in {"Precise", LOSSLESS}
            or options.aspect_ratio != "Original" or options.resolution != "Source" or options.fps != "Source"
            or options.codec != "H.264" or options.acceleration not in {"Auto", "CPU"}):
        raise ValueError("Choose a supported output mode and keep the original aspect, resolution and frame rate.")
    if require_folder and (not isinstance(options.folder, str) or not options.folder.strip()):
        raise ValueError("Choose a destination folder.")
    if options.precision == LOSSLESS and (
        "mp4" not in source.container.split(",") or source.codec not in {"h264", "hevc"} or
        (editing.audio.preserve_original and any(track.codec != "aac" for track in source.audio))
    ):
        raise ValueError("Lossless MP4 requires an MP4/MOV source with H.264 or HEVC and compatible AAC audio. "
                         "Choose Precise for this source.")


def _time(ms: int) -> str:
    return f"{ms // 1000}.{ms % 1000:03d}"


def _keyframe(source: MediaSource, ms: int, manager: ProcessManager) -> str:
    import av

    target_us = source.origin_us + ms * 1000
    with av.open(str(source.path)) as container:
        stream = container.streams[source.video_index]
        base = stream.time_base
        if base:
            seek = (Fraction(target_us + 1000, 1_000_000) / base).__ceil__()
            container.seek(seek, stream=stream, backward=True)
            for count, packet in enumerate(container.demux(stream)):
                manager.check_cancelled()
                if count > 512:
                    break
                if packet.pts is None:
                    continue
                pts_us = round(packet.pts * base * 1_000_000)
                if packet.is_keyframe and abs(pts_us - target_us) <= 1000:
                    relative = max(0, pts_us - source.origin_us)
                    return f"{relative // 1_000_000}.{relative % 1_000_000:06d}"
                if pts_us > target_us + 1_000_000:
                    break
    raise ValueError(f"Lossless export needs a keyframe near start {_time(ms)} s. Choose Precise or adjust the start.")


def _encoder_args(encoder: str) -> list[str]:
    if encoder == "nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-cq", "21"]
    if encoder == "videotoolbox":
        return ["-c:v", "h264_videotoolbox", "-q:v", "65"]
    return ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-threads:v", "4"]


def output_dimensions(source: MediaSource, lossless: bool) -> tuple[int, int]:
    width, height = source.width, source.height
    if lossless:
        return width, height
    if source.rotation % 180:
        width, height = height, width
    return width + width % 2, height + height % 2


def _verify(path: Path, source: MediaSource, audio_count: int, expected_ms: int,
            lossless: bool, manager: ProcessManager) -> MediaSource:
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError("FFmpeg did not produce a video file.")
    output = inspect_source(path, manager)
    expected_width, expected_height = output_dimensions(source, lossless)
    if (output.width, output.height) != (expected_width, expected_height):
        raise ValueError("The exported video dimensions differ from the expected source dimensions.")
    expected_codec = source.codec if lossless else "h264"
    if output.codec != expected_codec or len(output.audio) != audio_count:
        raise ValueError("The exported codec or audio track count does not match the job.")
    tolerance = max(160, round(2000 / max(1, source.nominal_fps))) if not lossless else 1500
    if abs(output.duration_ms - expected_ms) > tolerance:
        raise ValueError(f"Export duration {output.duration_ms} ms differs from the expected {expected_ms} ms. "
                         "Try Precise or select a longer range.")
    manager.run([find_media_tool("ffmpeg"), "-nostdin", "-v", "error", "-xerror", "-i", path,
                 "-map", "0:v:0", "-frames:v", "1", "-f", "null", "-"], output_tail=12)
    return output


def _concat_signature(source: MediaSource) -> tuple:
    return (source.codec, source.width, source.height, source.sample_aspect,
            source.time_base, source.rotation,
            tuple((track.codec, track.rate, track.channels) for track in source.audio))


def export_manual(project: ManualProject, directory: Path, manager: ProcessManager,
                  progress: Callable[[int, str], None]) -> tuple[ManualOutput, ...]:
    validate_export(project)
    original = project.source
    source = inspect_source(original.path, manager)
    if source_signature(source) != source_signature(original):
        raise ValueError("The source changed after submission. Reopen it and submit the project again.")
    editing = project.editing
    options = editing.export
    lossless = options.precision == LOSSLESS
    audio = source.audio if editing.audio.preserve_original else ()
    ffmpeg = find_media_tool("ffmpeg")
    progress(0, "Preparing manual export")
    starts = [_keyframe(source, clip.start_ms, manager) if lossless else _time(clip.start_ms)
              for clip in project.clips]
    encoder = detect_hw_encoder(manager) if not lossless and options.acceleration == "Auto" else "cpu"
    directory = directory.expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    label = sanitize_project_dir_name(options.name or source.path.stem, fallback="manual")
    prefix = [ffmpeg, "-hide_banner", "-v", "error", "-nostdin", "-y", "-progress", "pipe:1", "-nostats"]
    outputs = []
    completed_ms = 0
    total_ms = project.total_ms
    with TemporaryDirectory(prefix=".manual-work-", dir=directory) as staging:
        work = Path(staging)
        parts = []
        for index, (clip, start) in enumerate(zip(project.clips, starts), 1):
            manager.check_cancelled()
            segment = work / f"part-{index:05d}.mp4"
            stage = f"Exporting clip {index} of {len(project.clips)}"
            progress(completed_ms * 90 // total_ms, stage)
            if source.container == "mpegts" and not lossless:
                # An unindexed TS seek can land beyond the nearest keyframe. Leave input
                # preroll and discard up to the exact requested boundary after demuxing.
                anchor_ms = max(0, clip.start_ms - 10_000)
                demux_seek = ["-ss", _time(anchor_ms)] if anchor_ms else []
                seek = [*demux_seek, "-i", source.path, "-ss", _time(clip.start_ms - anchor_ms)]
            else:
                seek = ["-ss", start, "-i", source.path]
            command = [*prefix, *seek, "-t", _time(clip.duration_ms),
                       "-map", f"0:{source.video_index}"]
            for track in audio:
                command.extend(["-map", f"0:{track.index}"])
            last_percent = -1

            def on_line(line: str) -> None:
                nonlocal last_percent
                if line.startswith("out_time_us=") and line[12:].lstrip("-").isdigit():
                    local = max(0, min(clip.duration_ms, int(line[12:]) // 1000))
                    percent = (completed_ms + local) * 90 // total_ms
                    if percent > last_percent:
                        last_percent = percent
                        progress(percent, stage)

            if lossless:
                manager.run([*command, "-c", "copy", segment], on_output=on_line, output_tail=24)
            else:
                suffix = ["-fps_mode", "passthrough", "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
                          "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                          "-video_track_timescale", "90000", segment]
                try:
                    manager.run([*command, *_encoder_args(encoder), *suffix], on_output=on_line, output_tail=24)
                except subprocess.CalledProcessError as error:
                    if encoder == "cpu":
                        raise
                    progress(completed_ms * 90 // total_ms, f"{encoder} failed. Retrying this clip with CPU encoding.")
                    LOG.warning("Manual %s encoder failed: %s", encoder, redact(error.output or ""))
                    encoder = "cpu"
                    manager.run([*command, *_encoder_args(encoder), *suffix], on_output=on_line, output_tail=24)
            progress((completed_ms + clip.duration_ms) * 90 // total_ms, f"Verifying clip {index}")
            verified = _verify(segment, source, len(audio), clip.duration_ms, lossless, manager)
            duration = verified.duration_ms
            parts.append((segment, verified))
            if options.mode != "combined":
                name = f"{index:03d}_{sanitize_project_dir_name(clip.name, fallback='clip')}.mp4"
                outputs.append((segment, name, clip.name, duration, "individual"))
            completed_ms += clip.duration_ms
        if options.mode != "individual":
            progress(92, "Combining clips in selected order")
            combined = work / "combined.mp4"
            # All input paths are controlled relative names and share the same stream mapping.
            first_signature = _concat_signature(parts[0][1])
            if any(_concat_signature(item) != first_signature for _, item in parts[1:]):
                raise ValueError("The exported segments have incompatible streams. Retry using Precise and CPU.")
            manifest = work / "concat.txt"
            manifest.write_text("".join(f"file '{segment.name}'\n" for segment, _ in parts), encoding="ascii")
            manager.run([*prefix, "-f", "concat", "-safe", "1", "-i", manifest.name,
                         "-map", "0", "-c", "copy", combined], cwd=work, output_tail=24)
            progress(96, "Verifying combined video")
            expected = sum(item.duration_ms for _, item in parts) if lossless else total_ms
            duration = _verify(combined, source, len(audio), expected, lossless, manager).duration_ms
            outputs.append((combined, f"{label}_combined.mp4", f"{label} combined", duration, "combined"))
        progress(99, "Finalizing export")
        manager.check_cancelled()
        destination = Path(mkdtemp(prefix=f"{label}-", dir=directory))
        try:
            for segment, name, *_ in outputs:
                segment.replace(destination / name)
        except OSError:
            shutil.rmtree(destination, ignore_errors=True)
            raise
    method = "Stream copy" if lossless else "Precise"
    return tuple(ManualOutput(destination / name, title, duration, kind, method)
                 for _, name, title, duration, kind in outputs)
