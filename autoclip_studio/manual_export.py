"""FFmpeg-backed export of a saved, ordered Manual Clipping snapshot (Phase 1 + Phase 2 subtitles + Phase 3 effects/transitions/SFX)."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory, mkdtemp

from .diagnostics import LOG, redact
from .manual_ai_director import (
    AIComedyDirectorService,
    DIRECTOR_MODES,
    DirectorProviderAdapter,
    LiveDirectorProvider,
    is_snapshot_stale,
)
from .manual_assets import AssetLibrary
from .manual_editing_plan import (
    EDITING_PRESET_CATALOG,
    build_composition_timeline,
    validate_editing_plan,
)
from .manual_ffmpeg_compiler import (
    compile_clip_filter_graph,
    compile_combined_transitions,
    discover_ffmpeg_capabilities,
)
from .manual_files import source_signature
from .manual_media import inspect_source
from .manual_project import ManualProject, MediaSource
from .manual_subtitle_renderer import (
    build_subtitles_filter_arg,
    resolve_subtitle_style,
    write_manual_ass,
)
from .manual_subtitles import (
    SUBTITLE_DELIVERY_MODES,
    format_srt_entries,
    validate_subtitle_events,
    write_clip_srt,
)
from .manual_transcription import TranscribeAdapter, transcribe_selected_clips
from .models import DEFAULT_TRANSCRIPTION_MODEL
from .process import ProcessManager, find_media_tool
from .project_naming import sanitize_project_dir_name
from .rendering import detect_hw_encoder
from .speech_engine import SpeechSettings

LOSSLESS = "Lossless when compatible"
SUPPORTED_PRESETS = set(EDITING_PRESET_CATALOG.keys())


@dataclass(frozen=True)
class ManualOutput:
    path: Path
    title: str
    duration_ms: int
    kind: str
    method: str
    subtitle_paths: tuple[Path, ...] = ()


def validate_export(
    project: ManualProject,
    *,
    require_folder: bool = True,
    asset_library: AssetLibrary | None = None,
    capabilities=None,
) -> None:
    source, editing = project.source, project.editing
    options = editing.export
    sub = editing.subtitles
    plan = project.editing_plan
    if not source or not project.clips:
        raise ValueError("Select at least one clip before exporting.")
    if any(not 0 <= clip.start_ms < clip.end_ms <= source.duration_ms for clip in project.clips):
        raise ValueError("Every range must fit inside the source duration.")
    if (editing.preset not in SUPPORTED_PRESETS or editing.effects.enabled
            or editing.transitions.kind != "Hard Cut"
            or editing.audio.enhance or editing.audio.contextual_sounds):
        raise ValueError("Turn off legacy reserved options (reserved for later phases).")
    if editing.director.enabled and editing.director.mode not in DIRECTOR_MODES:
        raise ValueError(f"Unsupported AI Comedy Director mode: {editing.director.mode}")
    if (options.mode not in {"individual", "combined", "both"} or options.precision not in {"Precise", LOSSLESS}
            or options.aspect_ratio != "Original" or options.resolution != "Source" or options.fps != "Source"
            or options.codec != "H.264" or options.acceleration not in {"Auto", "CPU"}):
        raise ValueError("Choose a supported output mode and keep the original aspect, resolution and frame rate.")
    if require_folder and (not isinstance(options.folder, str) or not options.folder.strip()):
        raise ValueError("Choose a destination folder.")

    combined_requested = options.mode in {"combined", "both"}
    has_visual_fx = plan.has_visual_processing(combined=combined_requested)
    burns_in = bool(sub.enabled and sub.delivery in {"burn_in", "burn_in_and_files"})

    if sub.enabled:
        if sub.delivery not in SUBTITLE_DELIVERY_MODES:
            raise ValueError(f"Unsupported subtitle delivery mode: {sub.delivery}")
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

    if has_visual_fx and options.precision == LOSSLESS:
        raise ValueError(
            "Visual effects, overlays, and overlapping transitions require video re-encoding. "
            "Choose Precise · H.264 or remove visual effects to keep Lossless export."
        )

    plan_report = validate_editing_plan(project, asset_library=asset_library, capabilities=capabilities)
    if not plan_report.valid:
        raise ValueError(f"Editing plan validation failed: {plan_report.errors[0].message}")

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
    with av.open(str(source.media_path)) as container:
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
            lossless: bool, manager: ProcessManager, *, allow_extra_audio: bool = False) -> MediaSource:
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError("FFmpeg did not produce a video file.")
    output = inspect_source(path, manager)
    expected_width, expected_height = output_dimensions(source, lossless)
    if (output.width, output.height) != (expected_width, expected_height):
        raise ValueError("The exported video dimensions differ from the expected source dimensions.")
    expected_codec = source.codec if lossless else "h264"
    if output.codec != expected_codec:
        raise ValueError("The exported video codec does not match the job.")
    if not allow_extra_audio and len(output.audio) != audio_count:
        raise ValueError("The exported audio track count does not match the job.")
    tolerance = max(200, round(2500 / max(1, source.nominal_fps))) if not lossless else 1500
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


def _write_timeline_srt(timeline, output: Path) -> int:
    entries = [(item.composed_start_ms, item.composed_end_ms, item.event.text) for item in timeline.subtitles]
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(format_srt_entries(entries), encoding="utf-8")
    return len(entries)


def _write_timeline_ass(project: ManualProject, timeline, resolution: tuple[int, int], output: Path):
    projected = [
        replace(
            item.event,
            start_ms=item.composed_start_ms,
            end_ms=item.composed_end_ms,
            words=item.words,
            has_word_timing=bool(item.words) and item.event.has_word_timing,
        )
        for item in timeline.subtitles
    ]
    return write_manual_ass(projected, project.subtitles.speakers, project.editing.subtitles, resolution, output)


def _run_with_hw_fallback(
    manager: ProcessManager,
    prefix_cmd: list,
    encoder: str,
    suffix_cmd: list,
    *,
    cwd: Path,
    on_line: Callable[[str], None],
    on_fallback: Callable[[str], None],
) -> str:
    try:
        manager.run([*prefix_cmd, *_encoder_args(encoder), *suffix_cmd], cwd=cwd, on_output=on_line, output_tail=24)
        return encoder
    except subprocess.CalledProcessError as error:
        if encoder == "cpu":
            raise
        on_fallback(f"{encoder} failed. Retrying with CPU encoding.")
        LOG.warning("Manual %s encoder failed: %s", encoder, redact(error.output or ""))
        manager.run([*prefix_cmd, *_encoder_args("cpu"), *suffix_cmd], cwd=cwd, on_output=on_line, output_tail=24)
        return "cpu"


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
    asset_library: AssetLibrary | None = None,
    director_provider: DirectorProviderAdapter | None = None,
    settings=None,
) -> tuple[ManualOutput, ...]:
    plan = project.editing_plan
    needs_assets = bool(
        project.editing.director.enabled
        or any(e.enabled and e.effect_type in {"speed_lines", "spotlight_zoom"} for e in plan.effects)
        or any(o.enabled for o in plan.overlays)
        or any(a.enabled for a in plan.audio_events)
    )
    assets = asset_library if asset_library is not None else (AssetLibrary() if needs_assets else None)
    caps = discover_ffmpeg_capabilities(manager) if (
        project.editing.director.enabled
        or plan.has_visual_processing(combined=(project.editing.export.mode != "individual"))
        or plan.has_audio_events()
    ) else None

    progress(0, "Validating editing plan")
    validate_export(project, asset_library=assets, capabilities=caps)
    original = project.source
    source = inspect_source(original.path, manager)
    if source_signature(source) != source_signature(original):
        raise ValueError("The source changed after submission. Reopen it and submit the project again.")
    if source.timeline_path is not None:
        project = replace(project, source=source)

    editing = project.editing
    options = editing.export
    sub = editing.subtitles
    lossless = options.precision == LOSSLESS
    subtitles_enabled = bool(sub.enabled)
    burn_in = subtitles_enabled and sub.delivery in {"burn_in", "burn_in_and_files"}
    write_srt_sidecar = subtitles_enabled and sub.delivery in {"external_srt", "burn_in_and_files"}
    write_ass_sidecar = subtitles_enabled and sub.delivery in {"external_ass", "burn_in_and_files"}

    has_transitions = options.mode != "individual" and len(project.clips) > 1 and plan.has_overlapping_transitions()
    has_comp_events = options.mode != "individual" and (
        any(o.enabled and o.scope == "composition" for o in plan.overlays)
        or any(a.enabled and a.scope == "composition" for a in plan.audio_events)
    )
    needs_transition_compose = has_transitions or has_comp_events

    audio = source.audio if editing.audio.preserve_original else ()
    ffmpeg = find_media_tool("ffmpeg")
    progress(0, "Preparing manual export")

    render_start_pct = 0
    if subtitles_enabled and not project.subtitles.events and sub.mode != "manual":
        render_start_pct = 30

        def _asr_progress(pct: int, stage: str) -> None:
            progress(max(0, min(29, pct * 29 // 100)), stage)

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

    # Phase 4 Automatic Generate mode: run AI Comedy Director ONLY when explicitly enabled + auto_apply
    # and no up-to-date approved plan already exists (preserves 100% offline reopening of approved plans!)
    director_cfg = editing.director
    if director_cfg.enabled and director_cfg.auto_apply and director_cfg.mode != "manual":
        already_ready = (
            project.director_state.status in {"approved", "no_edits"}
            and not is_snapshot_stale(project, project.director_state.snapshot, assets)
        )
        if not already_ready:
            render_start_pct = max(render_start_pct, 42)
            active_provider = director_provider
            if active_provider is None:
                if settings is None:
                    raise ValueError(
                        "AI Comedy Director automatic mode requires configured AI Provider settings. "
                        "Configure a provider in Settings or disable AI Director to use manual/offline export."
                    )
                active_provider = LiveDirectorProvider(
                    settings,
                    provider_override=director_cfg.provider,
                    model_override=director_cfg.model,
                )
            dir_service = AIComedyDirectorService(asset_library=assets, capabilities=caps)
            dir_base = 30 if subtitles_enabled else 0

            def _dir_progress(pct: int, stage: str) -> None:
                progress(min(41, dir_base + (pct * (41 - dir_base) // 100)), stage)

            dir_service.generate_plan(
                project,
                active_provider,
                manager,
                progress=_dir_progress,
                auto_apply=True,
                use_cache=cache_enabled,
            )
            manager.check_cancelled()
            # Re-bind updated plan and re-validate export rules (e.g., lossless vs visual FX)
            plan = project.editing_plan
            validate_export(project, asset_library=assets, capabilities=caps)
            has_transitions = options.mode != "individual" and len(project.clips) > 1 and plan.has_overlapping_transitions()
            has_comp_events = options.mode != "individual" and (
                any(o.enabled and o.scope == "composition" for o in plan.overlays)
                or any(a.enabled and a.scope == "composition" for a in plan.audio_events)
            )
            needs_transition_compose = has_transitions or has_comp_events

    timeline = build_composition_timeline(project, include_subtitles=subtitles_enabled)
    render_span_pct = (82 if needs_transition_compose else 90) - render_start_pct
    if subtitles_enabled or plan.has_visual_processing(combined=True) or plan.has_audio_events():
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

    # Ensure AssetLibrary exists if any clip uses effects/overlays/SFX
    if assets is None and (plan.effects or plan.overlays or plan.audio_events):
        assets = AssetLibrary()

    with TemporaryDirectory(prefix=".manual-work-", dir=directory) as staging:
        work = Path(staging)
        parts: list[tuple[Path, MediaSource]] = []
        transition_parts: list[tuple[Path, MediaSource]] = []

        for index, (clip, start) in enumerate(zip(project.clips, starts), 1):
            manager.check_cancelled()
            clip_fx = [e for e in plan.effects if e.enabled and e.scope == "clip" and e.clip_id == clip.id]
            clip_ov = [o for o in plan.overlays if o.enabled and o.scope == "clip" and o.clip_id == clip.id]
            clip_au = [a for a in plan.audio_events if a.enabled and a.scope == "clip" and a.clip_id == clip.id]
            clip_events = project.subtitles.events_for_clip(clip.id, enabled_only=True) if subtitles_enabled else ()
            has_clip_graph = bool(clip_fx or clip_ov or clip_au)

            stage = f"Exporting clip {index} of {len(project.clips)}"
            progress(render_start_pct + (completed_ms * render_span_pct // total_ms), stage)

            if source.uses_raw_transport_stream and not lossless:
                anchor_ms = max(0, clip.start_ms - 10_000)
                demux_seek = ["-ss", _time(anchor_ms)] if anchor_ms else []
                seek = [*demux_seek, "-i", source.media_path, "-ss", _time(clip.start_ms - anchor_ms)]
            else:
                seek = ["-ss", start, "-i", source.media_path]

            last_percent = -1

            def on_line(line: str) -> None:
                nonlocal last_percent
                if line.startswith("out_time_us=") and line[12:].lstrip("-").isdigit():
                    local = max(0, min(clip.duration_ms, int(line[12:]) // 1000))
                    percent = render_start_pct + ((completed_ms + local) * render_span_pct // total_ms)
                    if percent > last_percent:
                        last_percent = percent
                        progress(percent, stage)

            clip_ass_path: Path | None = None
            ass_fonts_dir: Path | None = None
            if burn_in and clip_events:
                clip_ass_path = work / f"clip-{index:05d}.ass"
                _p, font = write_manual_ass(
                    clip_events, project.subtitles.speakers, sub, (out_w, out_h), clip_ass_path,
                )
                ass_fonts_dir = font.fonts_dir

            # Helper to render a clip segment (with or without burned-in subtitles)
            def _render_segment(seg_out: Path, *, include_burn_sub: bool, norm_fps: float | None = None) -> MediaSource:
                nonlocal encoder
                audio_indices = [t.index for t in audio]
                # Case 1: Pure lossless stream copy (Phase 1 fast path)
                if lossless and not has_clip_graph:
                    cmd = [*prefix, *seek, "-t", _time(clip.duration_ms), "-map", f"0:{source.video_index}"]
                    for tr in audio:
                        cmd.extend(["-map", f"0:{tr.index}"])
                    manager.run([*cmd, "-c", "copy", seg_out], on_output=on_line, output_tail=24)
                    return _verify(seg_out, source, len(audio), clip.duration_ms, True, manager)

                # Case 2: Smart audio-only SFX with lossless video copy!
                if lossless and clip_au and not clip_fx and not clip_ov and not include_burn_sub:
                    assert assets is not None
                    compiled = compile_clip_filter_graph(
                        width=out_w, height=out_h, clip_duration_ms=clip.duration_ms,
                        source_video_index=source.video_index, audio_stream_indices=audio_indices,
                        effects=(), overlays=(), audio_events=clip_au, asset_library=assets,
                        include_video=False,
                    )
                    cmd = [*prefix, *seek, "-t", _time(clip.duration_ms), *compiled.inputs,
                           "-filter_complex", compiled.filter_complex, "-map", f"0:{source.video_index}"]
                    for amap in compiled.audio_maps:
                        cmd.extend(["-map", amap])
                    manager.run([*cmd, "-t", _time(clip.duration_ms), "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", seg_out],
                                cwd=work, on_output=on_line, output_tail=24)
                    exp_a = max(1, len(audio)) if clip_au else len(audio)
                    return _verify(seg_out, source, exp_a, clip.duration_ms, True, manager, allow_extra_audio=True)

                # Case 3: Phase 3 filter-graph render (effects, overlays, SFX, optional subtitles)
                if has_clip_graph:
                    assert assets is not None
                    compiled = compile_clip_filter_graph(
                        width=out_w, height=out_h, clip_duration_ms=clip.duration_ms,
                        source_video_index=source.video_index, audio_stream_indices=audio_indices,
                        effects=clip_fx, overlays=clip_ov, audio_events=clip_au,
                        asset_library=assets, reduced_flash=plan.reduced_flash,
                        ass_filename=(clip_ass_path.name if (include_burn_sub and clip_ass_path) else ""),
                        ass_fonts_dir=ass_fonts_dir, normalize_fps=norm_fps,
                    )
                    cmd_pre = [*prefix, *seek, "-t", _time(clip.duration_ms), *compiled.inputs,
                               "-filter_complex", compiled.filter_complex, "-map", compiled.video_map]
                    for amap in compiled.audio_maps:
                        cmd_pre.extend(["-map", amap])
                    cmd_suf = ["-fps_mode", "passthrough" if not norm_fps else "cfr",
                               "-t", _time(clip.duration_ms), "-pix_fmt", "yuv420p",
                               "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                               "-video_track_timescale", "90000", seg_out]
                    encoder = _run_with_hw_fallback(
                        manager, cmd_pre, encoder, cmd_suf, cwd=work, on_line=on_line,
                        on_fallback=lambda msg: progress(render_start_pct + (completed_ms * render_span_pct // total_ms), msg),
                    )
                    exp_a = len(compiled.audio_maps)
                    return _verify(seg_out, source, exp_a, clip.duration_ms, False, manager, allow_extra_audio=bool(clip_au))

                # Case 4: Standard Precise Phase 1/2 render (optional burned-in subtitles only)
                cmd_pre = [*prefix, *seek, "-t", _time(clip.duration_ms), "-map", f"0:{source.video_index}"]
                for tr in audio:
                    cmd_pre.extend(["-map", f"0:{tr.index}"])
                vf_chain = "pad=ceil(iw/2)*2:ceil(ih/2)*2,setsar=1"
                if norm_fps and norm_fps > 0:
                    vf_chain += f",fps={norm_fps:.6g}:round=near"
                if include_burn_sub and clip_ass_path is not None:
                    vf_chain += "," + build_subtitles_filter_arg(clip_ass_path.name, ass_fonts_dir)
                cmd_suf = ["-fps_mode", "passthrough" if not norm_fps else "cfr", "-vf", vf_chain,
                           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                           "-video_track_timescale", "90000", seg_out]
                encoder = _run_with_hw_fallback(
                    manager, cmd_pre, encoder, cmd_suf, cwd=work, on_line=on_line,
                    on_fallback=lambda msg: progress(render_start_pct + (completed_ms * render_span_pct // total_ms), msg),
                )
                return _verify(seg_out, source, len(audio), clip.duration_ms, False, manager)

            # Produce individual / hard-cut segment when needed
            need_indiv_seg = (options.mode != "combined") or (not needs_transition_compose)
            if need_indiv_seg:
                segment = work / f"part-{index:05d}.mp4"
                verified = _render_segment(segment, include_burn_sub=burn_in)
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
                    outputs.append((segment, name, clip.name, verified.duration_ms, "individual", sidecars))

            # Produce clean pre-subtitle segment for transition composition when transitions/comp-events are active
            if needs_transition_compose:
                if need_indiv_seg and not (burn_in and clip_events):
                    # Reuse the exact segment already rendered!
                    transition_parts.append(parts[-1])
                else:
                    t_seg = work / f"tpart-{index:05d}.mp4"
                    t_ver = _render_segment(t_seg, include_burn_sub=False, norm_fps=timeline.composition_fps)
                    transition_parts.append((t_seg, t_ver))

            progress(render_start_pct + ((completed_ms + clip.duration_ms) * render_span_pct // total_ms),
                     f"Verifying clip {index}")
            completed_ms += clip.duration_ms

        # Combined output assembly
        if options.mode != "individual":
            combined = work / "combined.mp4"
            if needs_transition_compose:
                progress(85, "Composing transitions and final timeline")
                if assets is None:
                    assets = AssetLibrary()
                in_args, fc, v_map, a_map = compile_combined_transitions(
                    segment_paths=[p for p, _ in transition_parts],
                    segment_durations_ms=[v.duration_ms for _, v in transition_parts],
                    timeline=timeline,
                    has_audio_per_segment=[bool(v.audio) for _, v in transition_parts],
                    project=project,
                    asset_library=assets,
                    width=out_w,
                    height=out_h,
                    work_dir=work,
                    burn_subtitles=burn_in,
                )
                cmd_pre = [*prefix, *in_args, "-filter_complex", fc, "-map", v_map]
                if a_map is not None:
                    cmd_pre.extend(["-map", a_map])
                cmd_suf = [
                    "-pix_fmt", "yuv420p",
                    *(("-c:a", "aac", "-b:a", "192k", "-ar", "48000") if a_map is not None else ("-an",)),
                    "-movflags", "+faststart", combined,
                ]
                encoder = _run_with_hw_fallback(
                    manager, cmd_pre, encoder, cmd_suf, cwd=work,
                    on_line=lambda _l: None,
                    on_fallback=lambda msg: progress(88, msg),
                )
                progress(96, "Verifying combined video")
                exp_audio = 1 if a_map is not None else 0
                duration = _verify(
                    combined, source, exp_audio, timeline.total_duration_ms, False, manager,
                    allow_extra_audio=True,
                ).duration_ms
            else:
                progress(92, "Combining clips in selected order")
                first_signature = _concat_signature(parts[0][1])
                if any(_concat_signature(item) != first_signature for _, item in parts[1:]):
                    raise ValueError("The exported segments have incompatible streams. Retry using Precise and CPU.")
                manifest = work / "concat.txt"
                manifest.write_text("".join(f"file '{segment.name}'\n" for segment, _ in parts), encoding="ascii")
                manager.run([*prefix, "-f", "concat", "-safe", "1", "-i", manifest.name,
                             "-map", "0", "-c", "copy", combined], cwd=work, output_tail=24)
                progress(96, "Verifying combined video")
                expected = sum(item.duration_ms for _, item in parts) if lossless else total_ms
                duration = _verify(
                    combined, source, len(parts[0][1].audio), expected, lossless, manager,
                    allow_extra_audio=plan.has_audio_events(),
                ).duration_ms

            combined_sidecars: list[tuple[Path, str]] = []
            if subtitles_enabled and timeline.subtitles:
                if write_srt_sidecar:
                    c_srt = work / f"{label}_combined.srt"
                    _write_timeline_srt(timeline, c_srt)
                    combined_sidecars.append((c_srt, f"{label}_combined.srt"))
                if write_ass_sidecar:
                    c_ass = work / f"{label}_combined.ass"
                    _write_timeline_ass(project, timeline, (out_w, out_h), c_ass)
                    combined_sidecars.append((c_ass, f"{label}_combined.ass"))
            outputs.append((combined, f"{label}_combined.mp4", f"{label} combined", duration, "combined", combined_sidecars))

        progress(99, "Finalizing export")
        manager.check_cancelled()
        destination = Path(mkdtemp(prefix=f"{label}-", dir=directory))
        try:
            final_outputs: list[ManualOutput] = []
            # Honest descriptive export method metadata (never fabricates AI scores!)
            tags: list[str] = ["Stream copy" if lossless else "Precise"]
            if resolved_style and burn_in:
                tags.append(f"{resolved_style.preset_name} Subtitles")
            fx_count = sum(1 for e in plan.effects if e.enabled) + sum(1 for o in plan.overlays if o.enabled)
            if fx_count:
                tags.append(f"{fx_count} FX")
            if has_transitions:
                tags.append("Transitions")
            sfx_count = sum(1 for a in plan.audio_events if a.enabled)
            if sfx_count:
                tags.append(f"{sfx_count} SFX")
            method = " · ".join(tags)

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
