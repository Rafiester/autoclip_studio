"""Read local manual source metadata with the managed FFprobe."""

from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from hashlib import sha256
from os import stat_result
from pathlib import Path
from subprocess import CalledProcessError
from time import monotonic

from .manual_project import AudioTrack, MediaSource
from .media import probe
from .paths import CACHE_DIR, temp_directory
from .process import ProcessManager, find_media_tool

VIDEO_EXTENSIONS = {".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v", ".ts", ".mts", ".m2ts"}
TS_DISCONTINUITY_SECONDS = 1
TS_INSPECTION_PACKETS = 24_000
TS_PREVIEW_COPY_LIMIT = 128 * 1024 * 1024


_GENERIC_AUDIO_HANDLERS = frozenset({
    "soundhandler",
    "core media audio",
    "audiohandler",
    "iso media file produced by google",
})


def _audio_track_title(stream: dict) -> str:
    tags = stream.get("tags") or {}
    title = str(tags.get("title") or "").strip()
    if title:
        return title
    handler = str(tags.get("handler_name") or "").strip()
    if handler and handler.casefold() not in _GENERIC_AUDIO_HANDLERS:
        return handler
    return ""


def microseconds(value: object, default: int = 0) -> int:
    try:
        return round(Decimal(str(value)) * 1_000_000)
    except (InvalidOperation, ValueError, OverflowError):
        return default


def rational(value: object) -> Fraction:
    try:
        return Fraction(str(value))
    except (ValueError, ZeroDivisionError):
        return Fraction(0)


def inspect_source(filename: Path, manager: ProcessManager) -> MediaSource:
    try:
        path = filename.resolve(strict=True)
        if not path.is_file():
            raise OSError("The path is not a regular file.")
        with path.open("rb"):
            pass
        stat = path.stat()
    except OSError as error:
        raise ValueError(f"Cannot read {filename.name}. Check the file location and permissions.") from error
    source = _probe_source(path, stat, manager)
    if source.container == "mpegts":
        cached = _transport_cache_path(source, normalize=True)
        if cached.is_file() or source.duration_ms <= 0 or _has_timestamp_jumps(source, manager):
            remuxed = remux_transport_stream(source, manager, normalize=True)
            normalized = _probe_source(remuxed, stat, manager)
            source = replace(normalized, path=path, container=source.container, timeline_path=remuxed)
    if source.duration_ms <= 0:
        raise ValueError("FFprobe could not determine a positive video duration.")
    return source


def _probe_source(path: Path, stat: stat_result, manager: ProcessManager) -> MediaSource:
    try:
        info = probe(path, manager, detailed=True)
    except (CalledProcessError, ValueError) as error:
        raise ValueError(f"FFprobe could not read {path.name}. Check whether it plays in another player.") from error
    streams = info.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    if not video:
        raise ValueError("The file has no playable video track.")
    if video.get("index") is None or not video.get("width") or not video.get("height"):
        raise ValueError("FFprobe could not determine the video stream or frame dimensions.")
    container = info.get("format", {})
    origin = microseconds(container.get("start_time"), microseconds(video.get("start_time")))
    video_start = microseconds(video.get("start_time"), origin)
    duration = microseconds(container.get("duration"))
    container_name = str(container.get("format_name", ""))
    # FFprobe's Matroska duration includes initial timestamp offset in files with a DURATION tag.
    if "matroska" in container_name and origin > 0 and duration > origin:
        tagged_end = video.get("tags", {}).get("DURATION", "").split(":")
        if len(tagged_end) == 3:
            clock_end = sum(microseconds(piece) * multiplier for piece, multiplier
                            in zip(tagged_end, (3600, 60, 1)))
            if abs(clock_end - duration) <= 1000:
                duration -= origin
    if duration <= 0:
        video_duration = microseconds(video.get("duration"))
        if video_duration > 0:
            duration = video_duration + max(0, video_start - origin)
    nominal = rational(video.get("r_frame_rate"))
    average = rational(video.get("avg_frame_rate"))
    nominal = nominal or average
    rotation = next((int(item["rotation"]) for item in video.get("side_data_list", []) if "rotation" in item), 0)
    audio = tuple(
        AudioTrack(
            int(s["index"]),
            str(s.get("codec_name", "")),
            int(s.get("sample_rate") or 0),
            int(s.get("channels") or 0),
            _audio_track_title(s),
            str(s.get("tags", {}).get("language", "") or ""),
            bool(s.get("disposition", {}).get("default")),
            microseconds(s.get("start_time"), origin),
        )
        for s in streams if s.get("codec_type") == "audio"
    )
    return MediaSource(
        path, (duration + 999) // 1000, int(video.get("width") or 0), int(video.get("height") or 0),
        float(nominal), stat.st_size, stat.st_mtime_ns, container_name,
        str(video.get("codec_name", "")), int(video["index"]), str(video.get("sample_aspect_ratio", "")),
        str(video.get("display_aspect_ratio", "")), str(nominal), str(average), str(video.get("time_base", "")),
        origin, video_start, rotation, "undetermined", audio,
    )


def _stream_indexes(source: MediaSource) -> list[int]:
    return [source.video_index, *(track.index for track in source.audio)]


def _has_timestamp_jumps(source: MediaSource, manager: ProcessManager) -> bool:
    """Sample the start of the recording for obvious decode timestamp jumps."""
    import av

    expected = {}
    try:
        with av.open(str(source.path)) as container:
            streams = [container.streams[index] for index in _stream_indexes(source)]
            for index, packet in enumerate(container.demux(streams)):
                if index >= TS_INSPECTION_PACKETS:
                    break
                if index % 1024 == 0:
                    manager.check_cancelled()
                if packet.dts is None or not packet.time_base:
                    continue
                stream = packet.stream.index
                time_base = float(packet.time_base)
                timestamp = packet.dts * time_base
                if stream in expected and abs(timestamp - expected[stream]) > TS_DISCONTINUITY_SECONDS:
                    return True
                expected[stream] = timestamp + (packet.duration or 0) * time_base
    except av.FFmpegError:
        # Give the managed FFmpeg build a chance to recover a partially damaged stream.
        return True
    return False


def _transport_cache_path(source: MediaSource, *, normalize: bool) -> Path:
    # MP4 stream copy also works with the native macOS backend for H.264/HEVC and AAC.
    mp4 = source.codec in {"h264", "hevc"} and all(track.codec == "aac" for track in source.audio)
    suffix = ".mp4" if mp4 else ".mkv"
    identity = (str(source.path), source.size_bytes, source.modified_ns, normalize)
    key = sha256(repr(identity).encode("utf-8")).hexdigest()
    return CACHE_DIR / "manual-ts" / (key + suffix)


def remux_transport_stream(source: MediaSource, manager: ProcessManager, *, normalize: bool = False) -> Path:
    """Stream-copy audio and video together so their relative timestamps are preserved."""
    target = _transport_cache_path(source, normalize=normalize)
    if target.is_file():
        return target
    with temp_directory("ts-", dir=target.parent) as work:
        staging = Path(work) / target.name
        maps = [arg for index in _stream_indexes(source) for arg in ("-map", f"0:{index}")]
        timestamp_options = ["-dts_delta_threshold", str(TS_DISCONTINUITY_SECONDS)] if normalize else []
        video_tag = ["-tag:v", "hvc1"] if source.codec == "hevc" and target.suffix == ".mp4" else []
        try:
            manager.run([
                find_media_tool("ffmpeg"), "-nostdin", "-v", "error", "-fflags", "+genpts",
                *timestamp_options, "-i", source.path, *maps, "-c", "copy", *video_tag,
                "-avoid_negative_ts", "make_zero", staging,
            ])
        except CalledProcessError as error:
            raise ValueError(f"FFmpeg could not prepare playback timestamps for {source.path.name}.") from error
        manager.check_cancelled()
        stat = source.path.stat()
        if (stat.st_size, stat.st_mtime_ns) != (source.size_bytes, source.modified_ns):
            raise ValueError("The recording changed while it was opened. Finish recording and reopen it.")
        try:
            staging.replace(target)
        except PermissionError:
            if not target.is_file():
                raise
    return target


@dataclass(frozen=True)
class DecodedFrame:
    pts_us: int
    rgb: object
    label: str

    @property
    def selection_ms(self) -> int:
        # A floor preserves the intended half-open boundary at typical video rates.
        return self.pts_us // 1000


def decode_frame(source: MediaSource, position_us: int, direction: int, manager: ProcessManager,
                 *, width: int = 960) -> DecodedFrame | None:
    """Decode a local GOP. direction=0 selects the first frame at or after the time."""
    import av

    manager.check_cancelled()
    with av.open(str(source.media_path)) as container:
        stream = container.streams[source.video_index]
        stream.codec_context.thread_count = 2
        base = stream.time_base
        if not base:
            return None
        # Seek earlier for backwards stepping, including when positioned on a keyframe.
        target = source.origin_us + position_us
        preroll = 10_000_000 if source.uses_raw_transport_stream else (1_000_000 if direction < 0 else 0)
        anchor = max(source.video_start_us, target - preroll)
        if anchor > source.video_start_us:
            container.seek(int(Fraction(anchor, 1_000_000) // base), stream=stream, backward=True)
        deadline = monotonic() + 5
        chosen = None
        chosen_us = 0
        for count, frame in enumerate(container.decode(stream)):
            manager.check_cancelled()
            if count >= 4096 or (count >= 96 and monotonic() > deadline):
                raise ValueError("The nearby frames could not be decoded within the preview limit.")
            if frame.pts is None:
                continue
            pts_us = round(frame.pts * (frame.time_base or base) * 1_000_000) - source.origin_us
            if pts_us < 0:
                continue
            if direction < 0:
                if pts_us >= position_us:
                    break
                chosen, chosen_us = frame, pts_us
            elif pts_us > position_us or (direction == 0 and pts_us == position_us):
                chosen, chosen_us = frame, pts_us
                break
        if chosen is None:
            return None
        aspect = rational(source.sample_aspect.replace(":", "/")) or 1
        display_ratio = Fraction(chosen.width, chosen.height) * aspect
        target_width = min(width, max(1, round(width * display_ratio)), chosen.width)
        target_height = max(1, round(target_width / display_ratio))
        rgb = chosen.reformat(width=target_width, height=target_height, format="rgb24").to_ndarray()
        base_label = f"PTS {chosen.pts} × {chosen.time_base or base}"
        return DecodedFrame(chosen_us, rgb, base_label)

def waveform_envelope(source: MediaSource, manager: ProcessManager, *, bins: int = 2400) -> tuple[float, ...]:
    """Stream the first audio track through a fixed number of FFmpeg peak windows."""
    if not source.audio:
        return ()
    samples_per_bin = max(1, (source.duration_ms * 4 + bins - 1) // bins)
    key = "lavfi.astats.Overall.Peak_level"
    filters = (f"aresample=4000,aformat=channel_layouts=mono,asetnsamples=n={samples_per_bin}:p=0,"
               "astats=metadata=1:reset=1:measure_perchannel=none:measure_overall=Peak_level,"
               f"ametadata=mode=print:key={key}:file=-")
    result = manager.run([
        find_media_tool("ffmpeg"), "-nostdin", "-v", "error", "-i", source.media_path,
        "-map", f"0:{source.audio[0].index}", "-vn", "-ac", "1", "-af", filters,
        "-f", "null", "-",
    ], output_tail=bins * 2 + 16)
    values = [0.0] * bins
    point = 0
    for line in result.stdout.splitlines():
        if "pts_time:" in line:
            ms = microseconds(line.rsplit("pts_time:", 1)[-1].strip()) // 1000
            point = max(0, min(bins - 1, ms * bins // source.duration_ms))
        elif line.startswith(f"{key}="):
            level = float(line.split("=", 1)[1])
            if level <= 0:
                values[point] = max(values[point], 10 ** (level / 20))
    return tuple(values)
