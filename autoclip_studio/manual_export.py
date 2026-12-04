"""FFmpeg-backed export of a saved, ordered Manual Clipping snapshot (Phase 1 + Phase 2 subtitles)."""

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
from .manual_subtitle_renderer import (
    build_subtitles_filter_arg,
    resolve_subtitle_style,
    write_composed_ass,
    write_manual_ass,
)
from .manual_subtitles import (
    SUBTITLE_DELIVERY_MODES,
    validate_subtitle_events,
    write_clip_srt,
    write_composed_srt,
)
from .manual_transcription import TranscribeAdapter, transcribe_selected_clips
from .models import DEFAULT_TRANSCRIPTION_MODEL
from .process import ProcessManager, find_media_tool
from .project_naming import sanitize_project_dir_name
from .rendering import detect_hw_encoder
from .speech_engine import SpeechSettings

LOSSLESS = "Lossless when compatible"
SUPPORTED_PRESETS = {"Original / Clean Cut", "Gaming Comedy", "Custom"}


@dataclass(frozen=True)
class ManualOutput:
    path: Path
    title: str
    duration_ms: int
    kind: str
    method: str
    subtitle_paths: tuple[Path, ...] = ()


def validate_export(project: ManualProject, *, require_folder: bool = True) -> None:
    source, editing = project.source, project.editing
    options = editing.export
    sub = editing.subtitles
    if not source or not project.clips:
        raise ValueError("Select at least one clip before exporting.")
    if any(not 0 <= clip.start_ms < clip.end_ms <= source.duration_ms for clip in project.clips):
        raise ValueError("Every range must fit inside the source duration.")
    if (editing.preset not in SUPPORTED_PRESETS or editing.effects.enabled
            or editing.transitions.kind != "Hard Cut" or editing.director.enabled
            or editing.audio.enhance or editing.audio.contextual_sounds):
        raise ValueError("Turn off transitions, visual effects, audio enhancement, and AI Director reserved for later phases.")
    if (options.mode not in {"individual", "combined", "both"} or options.precision not in {"Precise", LOSSLESS}
            or options.aspect_ratio != "Original" or options.resolution != "Source" or options.fps != "Source"
            or options.codec != "H.264" or options.acceleration not in {"Auto", "CPU"}):
        raise ValueError("Choose a supported output mode and keep the original aspect, resolution and frame rate.")
    if require_folder and (not isinstance(options.folder, str) or not options.folder.strip()):
        raise ValueError("Choose a destination folder.")
    if sub.enabled:
        if sub.delivery not in SUBTITLE_DELIVERY_MODES:
            raise ValueError(f"Unsupported subtitle delivery mode: {sub.delivery}")
        burns_in = sub.delivery in {"burn_in", "burn_in_and_files"}
        if burns_in and options.precision == LOSSLESS:
            raise ValueError(
                "Burned-in subtitles require video re-encoding. Choose Precise · H.264, "
                "or select External SRT/ASS delivery to keep Lossless stream copy."
            )
        if not project.subtitles.events and sub.mode != "manual" and not source.audio:
            raise ValueError(
                "This video has no audio track for automatic transcription. "
                "Add manual captions in Subtitle Review or disable Automatic Subtitles."
            )
        if project.subtitles.events:
            report = validate_subtitle_events(project)
            if not report.valid:
                raise ValueError(f"Subtitle validation failed: {report.errors[0].message}")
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


def export_manual(
    project: ManualProject,
    directory: Path,
    manager: ProcessManager,
    progress: Callable[[int, str], None],
    *,
    speech_settings: SpeechSettings | None = None,
    default_model: str = DEFAULT_TRANSCRIPTION_MODEL,
    device_preference: str = "auto",
    cache_enabled: bool = True,
    transcribe_fn: TranscribeAdapter | None = None,
) -> tuple[ManualOutput, ...]:
    validate_export(project)
    original = project.source
    source = inspect_source(original.path, manager)
    if source_signature(source) != source_signature(original):
        raise ValueError("The source changed after submission. Reopen it and submit the project again.")
    editing = project.editing
    options = editing.export
    sub = editing.subtitles
    lossless = options.precision == LOSSLESS
    subtitles_enabled = bool(sub.enabled)
    burn_in = subtitles_enabled and sub.delivery in {"burn_in", "burn_in_and_files"}
    write_srt_sidecar = subtitles_enabled and sub.delivery in {"external_srt", "burn_in_and_files"}
    write_ass_sidecar = subtitles_enabled and sub.delivery in {"external_ass", "burn_in_and_files"}

    audio = source.audio if editing.audio.preserve_original else ()
    ffmpeg = find_media_tool("ffmpeg")
    progress(0, "Preparing manual export")

    # If subtitles are enabled and no events exist yet (e.g., user queued directly without Subtitle Review),
    # run selected-range transcription automatically using the existing Whisper infrastructure and cache.
    render_start_pct = 0
    if subtitles_enabled and not project.subtitles.events and sub.mode != "manual":
        render_start_pct = 35

        def _asr_progress(pct: int, stage: str) -> None:
            scaled = max(0, min(34, pct * 34 // 100))
            progress(scaled, stage)

        transcribe_selected_clips(
            project,
            manager,
            speech_settings=speech_settings,
            default_model=default_model,
            device_preference=device_preference,
            cache_enabled=cache_enabled,
            progress=_asr_progress,
            transcribe_fn=transcribe_fn,
        )
        manager.check_cancelled()
        report = validate_subtitle_events(project)
        if not report.valid:
            raise ValueError(f"Generated subtitle validation failed: {report.errors[0].message}")

    render_span_pct = 90 - render_start_pct
    if subtitles_enabled:
        progress(render_start_pct, "Preparing render")

    out_w, out_h = output_dimensions(source, lossless)
    resolved_style = resolve_subtitle_style(sub) if subtitles_enabled else None

    starts = [_keyframe(source, clip.start_ms, manager) if lossless else _time(clip.start_ms)
              for clip in project.clips]
    encoder = detect_hw_encoder(manager) if not lossless and options.acceleration == "Auto" else "cpu"
    directory = directory.expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    label = sanitize_project_dir_name(options.name or source.path.stem, fallback="manual")
    prefix = [ffmpeg, "-hide_banner", "-v", "error", "-nostdin", "-y", "-progress", "pipe:1", "-nostats"]
    outputs: list[tuple[Path, str, str, int, str, list[tuple[Path, str]]]] = []
    completed_ms = 0
    total_ms = project.total_ms

    with TemporaryDirectory(prefix=".manual-work-", dir=directory) as staging:
        work = Path(staging)
        parts = []
        for index, (clip, start) in enumerate(zip(project.clips, starts), 1):
            manager.check_cancelled()
            segment = work / f"part-{index:05d}.mp4"
            stage = f"Exporting clip {index} of {len(project.clips)}"
            progress(render_start_pct + (completed_ms * render_span_pct // total_ms), stage)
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
                    percent = render_start_pct + ((completed_ms + local) * render_span_pct // total_ms)
                    if percent > last_percent:
                        last_percent = percent
                        progress(percent, stage)

            clip_events = project.subtitles.events_for_clip(clip.id, enabled_only=True) if subtitles_enabled else ()
            clip_ass_path: Path | None = None
            vf_chain = "pad=ceil(iw/2)*2:ceil(ih/2)*2"
            if burn_in and clip_events:
                clip_ass_path = work / f"clip-{index:05d}.ass"
                _placed, font = write_manual_ass(
                    clip_events, project.subtitles.speakers, sub, (out_w, out_h), clip_ass_path,
                )
                vf_chain += "," + build_subtitles_filter_arg(clip_ass_path.name, font.fonts_dir)

            if lossless:
                manager.run([*command, "-c", "copy", segment], on_output=on_line, output_tail=24)
            else:
                suffix = ["-fps_mode", "passthrough", "-vf", vf_chain,
                          "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                          "-video_track_timescale", "90000", segment]
                try:
                    manager.run(
                        [*command, *_encoder_args(encoder), *suffix],
                        cwd=work,
                        on_output=on_line,
                        output_tail=24,
                    )
                except subprocess.CalledProcessError as error:
                    if encoder == "cpu":
                        raise
                    progress(
                        render_start_pct + (completed_ms * render_span_pct // total_ms),
                        f"{encoder} failed. Retrying this clip with CPU encoding.",
                    )
                    LOG.warning("Manual %s encoder failed: %s", encoder, redact(error.output or ""))
                    encoder = "cpu"
                    manager.run(
                        [*command, *_encoder_args(encoder), *suffix],
                        cwd=work,
                        on_output=on_line,
                        output_tail=24,
                    )
            progress(render_start_pct + ((completed_ms + clip.duration_ms) * render_span_pct // total_ms),
                     f"Verifying clip {index}")
            verified = _verify(segment, source, len(audio), clip.duration_ms, lossless, manager)
            duration = verified.duration_ms
            parts.append((segment, verified))
            if options.mode != "combined":
                stem = f"{index:03d}_{sanitize_project_dir_name(clip.name, fallback='clip')}"
                name = f"{stem}.mp4"
                sidecars: list[tuple[Path, str]] = []
                if clip_events and write_srt_sidecar:
                    srt_src = work / f"{stem}.srt"
                    write_clip_srt(clip_events, srt_src)
                    sidecars.append((srt_src, f"{stem}.srt"))
                if clip_events and write_ass_sidecar:
                    ass_src = clip_ass_path if clip_ass_path and clip_ass_path.is_file() else (work / f"{stem}.ass")
                    if not ass_src.is_file():
                        write_manual_ass(clip_events, project.subtitles.speakers, sub, (out_w, out_h), ass_src)
                    sidecars.append((ass_src, f"{stem}.ass"))
                outputs.append((segment, name, clip.name, duration, "individual", sidecars))
            completed_ms += clip.duration_ms

        if options.mode != "individual":
            progress(92, "Combining clips in selected order")
            combined = work / "combined.mp4"
            # All input paths are controlled relative names and share the same stream mapping.
            # Because each clip segment already carries its own clip-local burned-in captions,
            # concatenating verified segments yields composition-aligned captions with zero double re-encoding.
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
            combined_sidecars: list[tuple[Path, str]] = []
            if subtitles_enabled and any(ev.enabled for ev in project.subtitles.events):
                if write_srt_sidecar:
                    c_srt = work / f"{label}_combined.srt"
                    write_composed_srt(project, c_srt)
                    combined_sidecars.append((c_srt, f"{label}_combined.srt"))
                if write_ass_sidecar:
                    c_ass = work / f"{label}_combined.ass"
                    write_composed_ass(project, (out_w, out_h), c_ass)
                    combined_sidecars.append((c_ass, f"{label}_combined.ass"))
            outputs.append((combined, f"{label}_combined.mp4", f"{label} combined", duration, "combined", combined_sidecars))

        progress(99, "Finalizing export")
        manager.check_cancelled()
        destination = Path(mkdtemp(prefix=f"{label}-", dir=directory))
        try:
            final_outputs: list[ManualOutput] = []
            method = "Stream copy" if lossless else ("Precise + Subtitles" if burn_in else "Precise")
            if resolved_style and burn_in:
                method = f"Precise · {resolved_style.preset_name} Subtitles"
            for segment, name, title, duration, kind, sidecars in outputs:
                video_dst = destination / name
                if segment.exists():
                    segment.replace(video_dst)
                published_subs: list[Path] = []
                for sc_src, sc_name in sidecars:
                    sc_dst = destination / sc_name
                    if sc_src.exists():
                        shutil.copy2(sc_src, sc_dst)
                        published_subs.append(sc_dst)
                final_outputs.append(ManualOutput(video_dst, title, duration, kind, method, tuple(published_subs)))
        except OSError:
            shutil.rmtree(destination, ignore_errors=True)
            raise
    return tuple(final_outputs)
