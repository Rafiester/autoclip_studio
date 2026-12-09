from __future__ import annotations

import inspect
import json
import math
import re
import shutil
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable

from .config import SettingsStore
from .database import Database
from .diagnostics import LOG, SUCCESS, log_error, redact
from .download_state import DownloadState, cleanup_workspace
from .heatmap import HeatmapPoint, parse_heatmap
from .highlights import select_highlights
from .media import DownloadError, DownloadProgress, acquire_source, is_youtube_url, youtube_id
from .models import ProjectOptions, RenderedClip, Transcript
from .paths import CACHE_DIR, OUTPUT_DIR
from .performance import HardwareMonitor, resolve_profile_limits
from .process import CancelledError, PausedError, ProcessManager
from .project_naming import allocate_project_output_dir, derive_project_name
from .providers import AIProvider, ProviderError
from .rendering import render_clip, source_metadata
from .subtitles import parse_srt_file
from .thumbnails import generate_clip_thumbnail
from .transcription import SpeechProgress, export_transcript, transcribe
from .youtube_metadata import YouTubeMetadata, YouTubeMetadataError, fetch_youtube_metadata
from .youtube_subtitles import fetch_youtube_transcript


Progress = Callable[[int, str], None]


def map_download_overall_progress(progress: Any, current_overall: int = 3) -> tuple[int, str, str]:
    """Map a DownloadProgress snapshot onto monotonic overall job %, operation label, and stage %."""
    stage = str(getattr(progress, "stage", "transfer") or "transfer")
    stream = str(getattr(progress, "stream", "") or "").strip().lower()
    if stage == "preparing":
        return max(3, int(current_overall)), "Preparing download", ""
    if stage == "finalizing":
        return max(11, int(current_overall)), "Finalizing download", ""

    downloaded = getattr(progress, "downloaded", None)
    total = getattr(progress, "total", None)
    estimated = bool(getattr(progress, "estimated", False))
    finished = bool(getattr(progress, "finished", False))

    stage_label = f"Downloading {stream}" if stream else "Downloading video"
    if finished:
        mapped = 10
        return max(3, int(current_overall), mapped), stage_label, "100.0%"
    if total and total > 0 and downloaded is not None and downloaded >= 0:
        ceiling = 99.9 if estimated else 100.0
        stage_pct = min(ceiling, 100.0 * float(downloaded) / float(total))
        mapped = 3 + int(round(min(1.0, stage_pct / 100.0) * 7))
        return max(3, int(current_overall), mapped), stage_label, f"{stage_pct:.1f}%"
    return max(3, int(current_overall)), stage_label, ""


def map_speech_overall_progress(progress: Any, current_overall: int = 12) -> tuple[int, str, str]:
    """Map a SpeechProgress snapshot onto monotonic overall job %, operation label, and stage %."""
    stage = str(getattr(progress, "stage", "") or "Transcribing").strip()
    processed = getattr(progress, "processed", None)
    duration = getattr(progress, "duration", None)
    reliable = bool(getattr(progress, "reliable_percentage", False))
    if reliable and processed is not None and duration and duration > 0:
        frac = min(1.0, max(0.0, float(processed) / float(duration)))
        mapped = 12 + int(round(frac * 27))
        return max(12, int(current_overall), mapped), "Transcribing audio", f"{frac * 100.0:.1f}%"
    return max(12, int(current_overall)), stage or "Transcribing audio", ""


class Pipeline:
    def __init__(self, database: Database, settings: SettingsStore,
                 manager: ProcessManager | None = None,
                 monitor: HardwareMonitor | None = None) -> None:
        self.database = database
        self.settings = settings
        self.manager = manager or ProcessManager()
        self.monitor = monitor or HardwareMonitor()

    def run(self, project_id: str, options: ProjectOptions, progress: Progress, *,
            resume_analysis: bool = False, explicit_retry: bool = False,
            warning: Callable[[str], None] | None = None,
            download_progress: Callable[[DownloadProgress], None] | None = None,
            download_log: Callable[[str], None] | None = None,
            speech_progress: Callable[[SpeechProgress], None] | None = None,
            speech_log: Callable[[str], None] | None = None) -> list[RenderedClip]:
        initial_stage = (
            "Retrying AI analysis" if resume_analysis
            else ("Preparing download" if is_youtube_url(options.source) else "Preparing local video")
        )
        initial_progress = 40 if resume_analysis else 1
        if resume_analysis:
            if not self.database.claim_analysis_retry(project_id, asdict(options)):
                raise RuntimeError("This project is no longer waiting for a highlight analysis retry.")
        else:
            self.database.update_project(project_id, status="processing", progress=initial_progress, error="", stage=initial_stage)
        LOG.info("Project %s %s", project_id, "retrying highlight analysis" if resume_analysis else "started")
        job_dir = CACHE_DIR / "jobs" / project_id
        checkpoint = job_dir / "analysis.json"
        keep_job = False
        analysis_pending = resume_analysis
        last_download_state: list[DownloadState | None] = [None]
        live_progress_state: list[Any] = [initial_progress, initial_stage, time.monotonic()]

        def _persist_live_stage(pct: int, label: str, *, force: bool = False) -> None:
            safe_pct = max(int(live_progress_state[0]), max(0, min(100, int(pct))))
            clean_label = redact(label).partition("\n")[0].strip() or str(live_progress_state[1])
            now = time.monotonic()
            stage_changed = clean_label != live_progress_state[1]
            pct_changed = safe_pct != live_progress_state[0]
            if force or stage_changed or (pct_changed and now - live_progress_state[2] >= 1.0):
                live_progress_state[0] = safe_pct
                live_progress_state[1] = clean_label
                live_progress_state[2] = now
                self.database.update_project(project_id, progress=safe_pct, stage=clean_label)

        def _forward_download_progress(dl: DownloadProgress) -> None:
            pct, op_label, _ = map_download_overall_progress(dl, int(live_progress_state[0]))
            _persist_live_stage(pct, op_label)
            if download_progress is not None:
                download_progress(dl)

        def _forward_speech_progress(sp: SpeechProgress) -> None:
            pct, op_label, _ = map_speech_overall_progress(sp, int(live_progress_state[0]))
            _persist_live_stage(pct, op_label)
            if speech_progress is not None:
                speech_progress(sp)

        def _on_download_state(dl_state: DownloadState) -> None:
            last_download_state[0] = dl_state
            self.database.update_project(project_id, download_state=dl_state.to_dict())

        self.monitor.begin_processing_session()
        try:
            speech = self.settings.speech()
            perf = self.settings.performance()
            snap = self.monitor.snapshot()
            limits = resolve_profile_limits(perf.profile, snap)
            self.manager.default_creationflags = limits.subprocess_priority_flags
            LOG.info(
                "Performance profile=%s (cpu_threads=%s, ffmpeg_threads=%s, batch=%s, track_interval=%.2fs)",
                limits.profile, limits.cpu_threads, limits.ffmpeg_threads,
                limits.whisper_batch_size, limits.tracking_sample_interval,
            )
            job_dir.mkdir(parents=True, exist_ok=True)
            youtube_source = is_youtube_url(options.source)
            if resume_analysis:
                source, dimensions, transcript, saved_metadata = _load_analysis(checkpoint)
                metadata = source_metadata(source, self.manager)
                if metadata.dimensions != dimensions:
                    raise RuntimeError("The prepared video dimensions changed. Start a new project to prepare it again.")
                yt_meta_obj = _metadata_from_options(options, saved_metadata)
            else:
                yt_meta_obj = _metadata_from_options(options)
                vid_id = youtube_id(options.source) if youtube_source else None
                if youtube_source and vid_id and yt_meta_obj is None and (
                    options.highlight_mode in {"smart", "hybrid", "most_replayed"} or options.use_youtube_subtitles
                ) and not options.youtube_preview_failed:
                    try:
                        yt_meta_obj, _ = fetch_youtube_metadata(
                            vid_id, self.manager, explicit_retry=explicit_retry, include_thumbnail=False,
                        )
                    except (YouTubeMetadataError, OSError) as meta_err:
                        LOG.warning("YouTube metadata unavailable for %s: %s", vid_id, meta_err)
                    except CancelledError:
                        self.manager.check_cancelled()
                        LOG.info("Shared YouTube preview cancelled for %s. Continuing without preview metadata.", vid_id)
                self._update(
                    project_id, 3,
                    "Downloading YouTube video" if youtube_source else "Importing local video (download skipped)",
                    progress,
                )
                acquire_kwargs: dict[str, object] = {
                    "job_dir": job_dir,
                    "progress": _forward_download_progress,
                }
                sig = inspect.signature(acquire_source)
                if "project_id" in sig.parameters:
                    acquire_kwargs["project_id"] = project_id
                if "explicit_retry" in sig.parameters:
                    acquire_kwargs["explicit_retry"] = explicit_retry
                if youtube_source and "youtube_auth" in sig.parameters:
                    acquire_kwargs["youtube_auth"] = self.settings.youtube_auth()
                if "on_state" in sig.parameters:
                    acquire_kwargs["on_state"] = _on_download_state
                source = acquire_source(
                    options.source, options.cache_enabled, self.manager,
                    download_log or self._logger(progress, 4),
                    **acquire_kwargs,
                )
                # Download succeeded — clear transient download recovery metadata.
                self.database.update_project(project_id, download_state="")
                metadata = source_metadata(source, self.manager)
                dimensions = metadata.dimensions
                self.monitor.wait_if_constrained(perf, self.manager.cancel_event, self._logger(progress, 11))
                # Transcript priority: 1) User SRT -> 2) YouTube subtitles -> 3) Local/Cloud Speech-to-Text
                transcript = None
                if options.srt_path:
                    self._update(project_id, 12, "Importing external SRT subtitles (transcription skipped)", progress)
                    srt_result = parse_srt_file(
                        Path(options.srt_path),
                        offset_seconds=options.srt_offset_seconds,
                        fallback_duration=metadata.duration,
                    )
                    transcript = srt_result.transcript
                    LOG.info(
                        "Imported SRT %s (%s cues, lang=%s, encoding=%s)",
                        Path(options.srt_path).name, srt_result.cue_count,
                        srt_result.detected_language, srt_result.encoding,
                    )
                elif youtube_source and vid_id and options.use_youtube_subtitles and yt_meta_obj is not None:
                    self._update(project_id, 12, "Checking YouTube subtitles / automatic captions", progress)
                    vid_dur = metadata.duration or yt_meta_obj.duration or 0.0
                    yt_sub = fetch_youtube_transcript(
                        vid_id,
                        self.manager,
                        metadata=yt_meta_obj,
                        preferred_language=options.youtube_subtitle_language or options.language or "",
                        video_duration=vid_dur,
                        cache_enabled=options.cache_enabled,
                        log=self._logger(progress, 12),
                    )
                    if yt_sub is not None:
                        transcript, sub_label = yt_sub
                        self._update(project_id, 28, f"Using {sub_label} (transcription skipped)", progress)
                if transcript is None:
                    self._update(project_id, 12, "Generating timestamped transcript", progress)
                    transcript = transcribe(
                        source, options.whisper_model, options.whisper_device, options.language,
                        options.cache_enabled, self.manager, speech_log or self._logger(progress, 13),
                        settings=speech, progress=_forward_speech_progress, profile_limits=limits,
                    )
                self._update(project_id, 40, "Selecting the strongest highlights", progress)
            self.manager.check_cancelled()
            self.monitor.wait_if_constrained(perf, self.manager.cancel_event, self._logger(progress, 40))
            heatmap_points: list[HeatmapPoint] = (
                parse_heatmap(yt_meta_obj.heatmap, duration=transcript.duration)
                if youtube_source and yt_meta_obj is not None and yt_meta_obj.has_heatmap else []
            )
            mode = options.highlight_mode
            if mode == "smart":
                self._update(project_id, 40, "Smart Detection", progress)
                if youtube_source and not heatmap_points:
                    self._logger(progress, 40)("Replay data unavailable. Using local analysis instead.")
            try:
                provider = self._provider(options.provider, options.model, warning) if mode in {"ai", "hybrid"} else None
                if resume_analysis and provider is not None:
                    progress(40, redact(
                        f"Retrying AI analysis with {provider.kind} model {provider.model} "
                        "using the prepared video and transcript", provider.api_key,
                    ))
                highlights = select_highlights(
                    transcript, options.clip_count, options.min_duration, options.max_duration,
                    provider, self._logger(progress, 40), source, options.multimodal,
                    manager=self.manager, cache_enabled=options.cache_enabled,
                    mode=mode, heatmap_points=heatmap_points, ai_weight=options.ai_weight,
                    has_audio=metadata.has_audio, media_duration=metadata.duration,
                )
            except ProviderError as error:
                self.manager.check_cancelled()
                if not resume_analysis:
                    _save_analysis(checkpoint, source, dimensions, transcript, yt_meta_obj)
                keep_job = True
                message = redact(str(error))
                stage = "Replay data unavailable" if error.category == "heatmap" else "Highlight analysis failed"
                self.database.update_project(project_id, status="analysis_failed", progress=40, error=message, stage=stage)
                LOG.error("Project %s highlight analysis failed\n%s", project_id, message)
                raise
            self.manager.check_cancelled()
            analysis_pending = False
            if not highlights:
                raise RuntimeError("No usable highlights were found. Try a shorter minimum duration or a video with more speech.")
            for h_idx, item in enumerate(highlights, 1):
                if (
                    not math.isfinite(item.start)
                    or not math.isfinite(item.end)
                    or item.start < 0.0
                    or item.end <= item.start
                ):
                    raise ValueError(
                        f"Highlight {h_idx}/{len(highlights)} has invalid timestamps "
                        f"(start={item.start!r}, end={item.end!r})."
                    )
                if metadata.duration > 0 and item.start >= metadata.duration:
                    raise ValueError(
                        f"Highlight {h_idx}/{len(highlights)} starts at {item.start:.3f}s, "
                        f"beyond source duration {metadata.duration:.3f}s."
                    )
            resolved_dir_label = options.project_name.strip() or derive_project_name(
                options.source,
                youtube_title=yt_meta_obj.title if yt_meta_obj else "",
                local_name=source.stem if not youtube_source else "",
            )
            project_output = allocate_project_output_dir(self._output_root(options), resolved_dir_label, project_id)
            if speech.export_srt:
                export_transcript(transcript, project_output)
            rendered: list[RenderedClip] = []
            encoder_support: dict[str, bool] = {}
            hardware_encoding = bool(self.settings.data.get("hardware_encoding", True))
            render_progress = 48
            for index, highlight in enumerate(highlights, 1):
                self.manager.check_cancelled()
                self.monitor.wait_if_constrained(perf, self.manager.cancel_event, self._logger(progress, render_progress))
                start_progress = 48 + round((index - 1) / len(highlights) * 47)
                end_progress = 48 + round(index / len(highlights) * 47)
                render_progress = start_progress
                render_message = f"Rendering clip {index}/{len(highlights)}"
                self._update(project_id, render_progress, render_message, progress)

                def on_encode_progress(fraction: float) -> None:
                    nonlocal render_progress
                    value = min(end_progress - 1, start_progress + int(fraction * (end_progress - start_progress)))
                    if value > render_progress:
                        render_progress = value
                        self._update(project_id, value, f"{render_message} ({int(fraction * 100)}% encoded)", progress)

                def render_log(message: str) -> None:
                    self._logger(progress, render_progress)(message)

                slug = _slug(highlight.title) or f"clip-{index}"
                output = project_output / f"{index:02d}-{slug}.mp4"
                duration = render_clip(
                    source, highlight, transcript, output, job_dir / f"clip-{index}",
                    options.output_size, options.aspect_ratio, options.face_tracking,
                    options.captions, options.caption_template,
                    hardware_encoding, self.manager, render_log,
                    metadata=metadata, on_encode_progress=on_encode_progress, encoder_support=encoder_support,
                    profile_limits=limits, cache_enabled=options.cache_enabled,
                    reframe_mode=options.reframe_mode if options.face_tracking else "off",
                    reframe_style=options.reframe_style,
                    caption_sync_mode=options.caption_sync_mode,
                    caption_offset_ms=options.caption_offset_ms,
                    caption_y_ratio=options.caption_y_ratio,
                    caption_avoid_faces=options.caption_avoid_faces,
                    caption_platform_guide=options.caption_safe_area_platform,
                    clip_index=index,
                    total_clips=len(highlights),
                )
                rendered_clip = RenderedClip(output, highlight, duration)
                rendered.append(rendered_clip)
                thumb_path = thumb_raw = thumb_key = ""
                thumb_ts: float | None = None
                try:
                    thumb = generate_clip_thumbnail(
                        output, project_output / "thumbnails",
                        title=highlight.title, profile=limits.profile,
                    )
                    thumb_path = str(thumb.preview_path)
                    thumb_raw = str(thumb.raw_path)
                    thumb_ts = thumb.timestamp
                    thumb_key = thumb.cache_key
                except Exception as thumb_error:
                    LOG.warning("Thumbnail generation failed for %s: %s", output.name, thumb_error)
                self.database.add_clip(
                    project_id, str(output), highlight.title, highlight.hook,
                    highlight.description, highlight.score, duration,
                    thumbnail_path=thumb_path, thumbnail_raw_path=thumb_raw,
                    thumbnail_timestamp=thumb_ts, thumbnail_cache_key=thumb_key,
                    ai_score=highlight.ai_score, replay_score=highlight.replay_score,
                    reason=highlight.reason, detection_mode=highlight.detection_mode,
                )
            manifest = {
                "project_id": project_id,
                "source": options.source if source.is_relative_to(job_dir.resolve()) else str(source),
                "options": asdict(options),
                "clips": [{"path": str(item.path), "duration": item.duration,
                           "highlight": asdict(item.highlight)} for item in rendered],
            }
            self.manager.check_cancelled()
            pending_manifest = project_output / "project.json.tmp"
            try:
                pending_manifest.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
                pending_manifest.replace(project_output / "project.json")
            finally:
                pending_manifest.unlink(missing_ok=True)
            self._update(project_id, 100, f"Completed {len(rendered)} clips", progress)
            self.database.update_project(project_id, status="completed", progress=100)
            LOG.log(SUCCESS, "Project %s completed with %s clips", project_id, len(rendered))
            return rendered
        except PausedError:
            keep_job = True
            dl_payload = last_download_state[0].to_dict() if last_download_state[0] else None
            self.database.update_project(
                project_id,
                status="paused",
                stage="Download paused",
                error="",
                download_state=dl_payload,
            )
            LOG.info("Project %s paused by user (partial download preserved).", project_id)
            raise
        except CancelledError:
            self.manager.wait_for_cancellation()
            if analysis_pending and checkpoint.exists():
                keep_job = True
                self.database.update_project(project_id, status="analysis_failed", error="Highlight analysis retry cancelled")
            else:
                if last_download_state[0] and last_download_state[0].workspace_dir:
                    cleanup_workspace(last_download_state[0].workspace_dir)
                self.database.update_project(
                    project_id, status="cancelled", stage="Cancelled", error="Cancelled by user", download_state="",
                )
            raise
        except DownloadError as error:
            if keep_job:
                raise
            if self.manager.pause_event.is_set():
                keep_job = True
                dl_payload = last_download_state[0].to_dict() if last_download_state[0] else None
                self.database.update_project(
                    project_id, status="paused", stage="Download paused", error="", download_state=dl_payload,
                )
                raise PausedError("Download paused") from error
            if self.manager.cancel_event.is_set():
                self.manager.wait_for_cancellation()
                if error.workspace:
                    cleanup_workspace(error.workspace)
                self.database.update_project(
                    project_id, status="cancelled", stage="Cancelled", error="Cancelled by user", download_state="",
                )
                raise CancelledError("Processing cancelled") from error
            log_error(f"Project {project_id} download failed ({error.category})", error)
            if error.category == "http_429":
                keep_job = True
                self.database.update_project(
                    project_id, status="rate_limited", stage="Rate Limited", error=redact(str(error)),
                )
            elif error.category == "auth_required":
                keep_job = True
                self.database.update_project(
                    project_id, status="auth_required", stage="Authentication Required", error=redact(str(error)),
                )
            else:
                if error.partial_bytes > 0:
                    keep_job = True
                self.database.update_project(
                    project_id, status="failed", stage="Download failed", error=redact(str(error)),
                )
            raise
        except Exception as error:
            if keep_job:
                raise
            if self.manager.pause_event.is_set():
                keep_job = True
                self.database.update_project(project_id, status="paused", stage="Download paused", error="")
                raise PausedError("Download paused") from error
            if self.manager.cancel_event.is_set():
                self.database.update_project(project_id, status="cancelled", error="Cancelled by user")
                raise CancelledError("Processing cancelled") from error
            log_error(f"Project {project_id} failed", error)
            self.database.update_project(project_id, status="failed", error=redact(str(error)))
            raise
        finally:
            self.monitor.end_processing_session()
            if not keep_job:
                shutil.rmtree(job_dir, ignore_errors=True)

    def _provider(self, name: str, model: str, warning: Callable[[str], None] | None) -> AIProvider | None:
        resolved = self.settings.resolve_provider_config(name, model_override=model)
        if not resolved["api_key"]:
            return None
        return AIProvider(
            resolved["provider"], resolved["api_key"], resolved["base_url"], resolved["model"],
            fallback_models=tuple(resolved["fallback_models"]), auto_fallback=bool(resolved["auto_fallback"]),
            cancel_event=self.manager.cancel_event, notify=warning,
        )

    def _output_root(self, options: ProjectOptions) -> Path:
        configured = options.output_dir or self.settings.data.get("output_dir")
        return Path(configured).expanduser() if configured else OUTPUT_DIR

    def _update(self, project_id: str, value: int, message: str, callback: Progress) -> None:
        LOG.info("Project %s: %s", project_id, message)
        clean_stage = redact(message).partition("\n")[0].strip()
        self.database.update_project(project_id, progress=value, stage=clean_stage)
        callback(value, message)

    @staticmethod
    def _logger(callback: Progress, value: int) -> Callable[[str], None]:
        def emit(message: str) -> None:
            if message.startswith(("Loading Faster-Whisper", "Rendering with")):
                LOG.info("%s", message)
            callback(value, message)
        return emit


def _metadata_from_options(options: ProjectOptions, prepared: object = None) -> YouTubeMetadata | None:
    raw = prepared if prepared is not None else options.youtube_metadata
    if not isinstance(raw, dict) or not raw.get("video_id") or raw["video_id"] != youtube_id(options.source):
        return None
    try:
        return YouTubeMetadata(
            video_id=str(raw["video_id"]),
            title=str(raw.get("title") or ""),
            channel=str(raw.get("channel") or ""),
            duration=int(raw["duration"]) if raw.get("duration") is not None else None,
            resolution=str(raw.get("resolution") or ""),
            view_count=int(raw["view_count"]) if raw.get("view_count") is not None else None,
            upload_date=str(raw["upload_date"]) if raw.get("upload_date") else None,
            heatmap=tuple(raw.get("heatmap") or ()),
            subtitle_languages=tuple(raw.get("subtitle_languages") or ()),
            auto_caption_languages=tuple(raw.get("auto_caption_languages") or ()),
            language=str(raw.get("language") or ""),
            fetched_at=float(raw.get("fetched_at") or 0),
        )
    except (TypeError, ValueError, KeyError):
        return None


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:55]


def _save_analysis(path: Path, source: Path, dimensions: tuple[int, int], transcript: Transcript,
                   metadata: YouTubeMetadata | None) -> None:
    pending = path.with_suffix(".tmp")
    try:
        with pending.open("w", encoding="utf-8") as stream:
            json.dump({"source": str(source.resolve()), "dimensions": dimensions, "transcript": transcript.to_dict(),
                       "youtube_metadata": asdict(metadata) if metadata else None}, stream)
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def _load_analysis(path: Path) -> tuple[Path, tuple[int, int], Transcript, object]:
    try:
        with path.open(encoding="utf-8") as stream:
            state = json.load(stream)
        source = Path(state["source"])
        width, height = state["dimensions"]
        transcript = Transcript.from_dict(state["transcript"])
        if source.is_file() and transcript.segments and width > 0 and height > 0:
            return source, (width, height), transcript, state.get("youtube_metadata")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    raise RuntimeError("The prepared video or transcript is unavailable. Start a new project to prepare it again.")
