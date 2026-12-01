"""Deterministic highlight ranking on existing transcript and media evidence."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from contextlib import suppress
from dataclasses import asdict, dataclass
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
from tempfile import NamedTemporaryFile
from typing import Callable

from .heatmap import HeatmapPoint, detect_highlight_regions, region_replay_score
from .models import Highlight, Transcript
from .paths import CACHE_DIR
from .process import ProcessManager, find_media_tool

WEIGHTS = {"replay": 30, "speech": 20, "audio": 15, "phrase": 15, "sentence": 15, "scene": 5}
SMART_CACHE_VERSION = 4
_WORDS = re.compile(r"[^\W_]+(?:[-’'][^\W_]+)*")
_END = re.compile(r"""(?:[!?]|(?<!\.)\.)["'”’)]*$""")
_SENTENCES = re.compile(r"""(?<=[.!?…])\s+|(?<=[.!?…]["”’)])\s+""")
_CONTINUATION = re.compile(r"^(?:and|but|then|because|therefore|dan|tapi|lalu|karena|terus)\b", re.I)
_FILLER_OPENING = re.compile(r"^(?:all right|so here we are|you know|okay|jadi gini|nah|oke)[.!?]*$", re.I)
_NON_SPEECH = re.compile(r"\[(?:music|musik|applause|laughter|silence|tepuk tangan|tawa|hening)\]", re.I)
_HANGING_END = re.compile(
    r"\b(?:and|or|but|because|the|an?|of|to|with|from|yang|dan|atau|karena|bahwa|untuk|dengan|kepada|sebagai|pada|di|dari)"
    r"""\s*[,;:…"”’)]*$""",
    re.I,
)
_FOLLOWING_CLAUSE = re.compile(r"^(?:who|which|whose|of|adalah|merupakan|ialah|yang|dengan|kepada)\b", re.I)
_PHRASES = tuple(re.compile(pattern, re.I) for pattern in (
    r"\b(?:the interesting thing is|what people don['’]t realize|it turns out|ternyata|yang menarik)\b",
    r"\b(?:here['’]s why|the biggest mistake|the problem is|masalahnya|kenapa)\b",
    r"\b(?:imagine if|i remember|i learned|gue baru sadar|aku baru sadar|bayangin|waktu itu)\b",
    r"\b(?:the most important thing|you should|my advice|yang paling penting|sebaiknya|saran saya)\b",
    r"\b(?:the reason is|in the end|my point is|jadi sebenarnya|intinya|menurut saya)\b",
))


@dataclass(frozen=True, slots=True)
class SpeechCue:
    start: float
    end: float
    text: str
    speech: tuple[tuple[float, float], ...]


@dataclass(slots=True)
class Candidate:
    start: float
    end: float
    text: str
    features: dict[str, float | None]
    penalty: float
    terms: frozenset[str]


def active_weights(features: dict[str, float | None]) -> dict[str, float]:
    available = {
        key: weight for key, weight in WEIGHTS.items()
        if features.get(key) is not None and math.isfinite(features[key])
    }
    total = sum(available.values())
    return {key: weight / total for key, weight in available.items()}


def weighted_score(features: dict[str, float | None], penalty: float = 0.0) -> float:
    total = sum(weight * _unit(features[key]) for key, weight in active_weights(features).items())
    return _unit(total - penalty)


def _unit(value: float) -> float:
    return max(0.0, min(1.0, value))


def _speech_cues(transcript: Transcript, manager: ProcessManager | None) -> list[SpeechCue]:
    cues = []
    for i, segment in enumerate(transcript.segments):
        if manager and i % 64 == 0:
            manager.check_cancelled()
        if not (math.isfinite(segment.start) and math.isfinite(segment.end)
                and segment.end <= transcript.duration + .05):
            continue
        start, end = max(0.0, segment.start), min(transcript.duration, segment.end)
        text = " ".join(_NON_SPEECH.sub(" ", segment.text).split())
        if not text or end <= start:
            continue
        words = segment.words
        if not words or any(not math.isfinite(w.start) or not math.isfinite(w.end)
                            or not start - .05 <= w.start < w.end <= end + .05 for w in words):
            cues.append(SpeechCue(start, end, text, ((start, end),)))
            continue
        intervals = tuple((max(start, w.start), min(end, w.end)) for w in words)
        if [w.start for w in words] != sorted(w.start for w in words) or (
            " ".join(" ".join(w.text.split()) for w in words) != text
        ):
            cues.append(SpeechCue(start, end, text, intervals))
            continue
        first = 0
        for index, word in enumerate(words, 1):
            if index < len(words) and not _END.search(word.text.rstrip()):
                continue
            speech = intervals[first:index]
            cues.append(SpeechCue(speech[0][0], max(b for _, b in speech),
                                  " ".join(w.text.strip() for w in words[first:index]), speech))
            first = index
    return sorted(cues, key=lambda cue: (cue.start, cue.end))


def _coverage(intervals, start: float, end: float) -> tuple[float, float]:
    finish, covered, longest_pause = start, 0.0, 0.0
    for first, last in sorted(intervals):
        first, last = max(start, first), min(end, last)
        if last <= first:
            continue
        longest_pause = max(longest_pause, first - finish)
        covered += max(0.0, last - max(finish, first))
        finish = max(finish, last)
    return covered / (end - start), max(longest_pause, end - finish)


def _candidates(cues: list[SpeechCue], duration: float, points: list[HeatmapPoint], minimum: int,
                maximum: int, manager: ProcessManager | None) -> list[Candidate]:
    starts = [cue.start for cue in cues]
    complete_endings = [bool(_END.search(cue.text)) for cue in cues]
    hanging_endings = [bool(_HANGING_END.search(cue.text)) for cue in cues]
    continuations = [bool(_FOLLOWING_CLAUSE.match(cue.text)) for cue in cues]
    regions = detect_highlight_regions(points, min_duration=minimum, max_duration=maximum,
                                       video_duration=duration, max_regions=32)
    peaks = sorted(region.peak_time for region in regions)
    candidates = []
    previous_end = 0.0
    for i, cue in enumerate(cues):
        if manager and i % 64 == 0:
            manager.check_cancelled()
        natural_open = i == 0 or cue.start - previous_end >= .45 or complete_endings[i - 1]
        # Overlapping rolling cues cannot establish a clean opening.
        if cue.start < previous_end - .05:
            previous_end = max(previous_end, cue.end)
            continue
        previous_end = max(previous_end, cue.end)
        upper = bisect_right(starts, cue.start + maximum, lo=i + 1)
        peak = bisect_left(peaks, cue.start)
        choices = {}
        window_end = cue.start
        for j in range(i, upper):
            tail = cues[j]
            if tail.end < window_end:
                continue  # An earlier cue would be cut before it finishes.
            window_end = tail.end
            span = tail.end - cue.start
            if not minimum <= span <= maximum or hanging_endings[j]:
                continue
            if j + 1 < len(cues) and cues[j + 1].start < tail.end - .05:
                continue
            complete = complete_endings[j]
            pause = j + 1 == len(cues) or cues[j + 1].start - tail.end >= .45
            if not (complete or pause) and continuations[j + 1]:
                continue
            contains_peak = peak < len(peaks) and peaks[peak] <= tail.end
            quality = (complete, pause, -span)
            for group in ("any", "peak") if contains_peak else ("any",):
                if group not in choices or quality > choices[group][0]:
                    choices[group] = quality, j, complete, pause
        for j, complete, pause in dict.fromkeys((j, complete, pause) for _, j, complete, pause in choices.values()):
            window = cues[i:j + 1]
            end = window[-1].end
            text = " ".join(item.text for item in window)
            words = [word.lower() for word in _WORDS.findall(text)]
            coverage, longest_pause = _coverage((span for item in window for span in item.speech), cue.start, end)
            if len(words) < 6 or coverage < .35 or longest_pause > .55 * (end - cue.start):
                continue
            unique = len(set(words))
            if unique < 4:
                continue
            hook = text[:240]
            phrase = min(.8, sum(.26 for pattern in _PHRASES if pattern.search(hook)) + (.2 if "?" in hook else 0))
            opening = (1.0 if natural_open else .35) * (.65 if _CONTINUATION.match(hook) else 1.0)
            closing = 1.0 if complete else (.67 if pause else .28)
            sentence = (opening + closing) / 2
            penalty = (.12 * (1 - sentence) + .15 * longest_pause / (end - cue.start)
                       + .20 * max(0.0, .55 - unique / len(words)))
            replay = None
            if any(point.start_time < end and point.end_time > cue.start for point in points):
                replay = region_replay_score(cue.start, end, points) / 100
            features = {"speech": _unit(coverage / .82), "phrase": .35 + phrase * .65, "sentence": sentence,
                        "replay": replay, "audio": None, "scene": None}
            candidates.append(Candidate(cue.start, end, text, features, penalty, frozenset(words)))
    return candidates


def _audio_bin_seconds(duration: float) -> int:
    return max(2, math.ceil(duration / 3600))


def _audio_bins(source: Path, duration: float, manager: ProcessManager) -> list[tuple[float, float]]:
    # Analyze mono RMS in bounded, timestamped bins. FFmpeg decodes only audio.
    seconds = _audio_bin_seconds(duration)
    rows = []
    timestamp = None

    def consume(line: str) -> None:
        nonlocal timestamp
        if "pts_time:" in line:
            try:
                timestamp = float(line.rsplit("pts_time:", 1)[1].split()[0])
            except (ValueError, IndexError):
                timestamp = None
        if "lavfi.astats.Overall.RMS_level=" in line and timestamp is not None:
            try:
                level = float(line.rsplit("=", 1)[1])
            except ValueError:
                return
            if 0 <= timestamp < duration and not math.isnan(level):
                rows.append((timestamp, max(-90.0, min(0.0, level))))

    try:
        manager.run([
            find_media_tool("ffmpeg"), "-hide_banner", "-nostats", "-threads", "1", "-i", source,
            "-vn", "-sn", "-dn", "-map", "0:a:0",
            "-af", f"aresample=8000,aformat=channel_layouts=mono,asetnsamples=n={8000 * seconds}:p=0,"
                   "astats=metadata=1:reset=1:measure_perchannel=none:measure_overall=RMS_level,"
                   "ametadata=mode=print:key=lavfi.astats.Overall.RMS_level:file=-",
            "-t", str(duration), "-f", "null", "-",
        ], on_output=consume, output_tail=10)
    except (OSError, subprocess.CalledProcessError):
        return []
    return rows


def _score_audio(candidates: list[Candidate], rows: list[tuple[float, float]],
                 cues: list[SpeechCue], bin_seconds: int) -> None:
    if len(rows) < 3:
        return
    times = [t for t, _ in rows]
    levels = sorted(level for _, level in rows)
    floor, high = levels[len(levels) // 5], levels[len(levels) * 4 // 5]
    if high < -58 or high - floor < 5:
        return  # Flat noise, music beds and silence supply no positive evidence.
    ends = []
    for cue in cues:
        ends.append(max(ends[-1] if ends else 0.0, cue.end))
    starts = [cue.start for cue in cues]
    for candidate in candidates:
        active, background = [], []
        first = bisect_right(times, candidate.start - bin_seconds)
        for t, db in rows[first:bisect_left(times, candidate.end)]:
            value = _unit((db - floor) / (high - floor))
            if bisect_left(starts, t + bin_seconds) > bisect_right(ends, t):
                active.append(value)
            else:
                background.append(value)
        if len(active) < 2:
            continue
        volume = sum(active) / len(active)
        dynamics = sum(abs(b - a) for a, b in zip(active, active[1:])) / (len(active) - 1)
        noise = max(0., sum(background) / len(background) - volume) if background else 0.
        candidate.features["audio"] = _unit(.40 + .35 * volume + .25 * dynamics - .6 * noise)
        candidate.penalty += .10 * noise


def _score_scenes(source: Path, candidates: list[Candidate], manager: ProcessManager) -> None:
    try:
        import cv2
        from .smart_reframe import _is_scene_cut
    except ImportError:
        return
    capture = cv2.VideoCapture(str(source))
    frames = {}
    try:
        if not capture.isOpened():
            return
        for candidate in candidates:
            manager.check_cancelled()
            scores = []
            for boundary in (candidate.start, candidate.end):
                if boundary not in frames:
                    pair = []
                    for timestamp in (max(0., boundary - .20), boundary + .20):
                        if capture.set(cv2.CAP_PROP_POS_MSEC, timestamp * 1000):
                            ok, image = capture.read()
                        else:
                            ok = False
                        if ok:
                            small = cv2.resize(image, (64, 36), interpolation=cv2.INTER_AREA)
                            pair.append(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))
                    frames[boundary] = _is_scene_cut(*pair) if len(pair) == 2 else None
                if frames[boundary] is not None:
                    scores.append(frames[boundary])
            if any(scores):
                candidate.features["scene"] = 1.0
    except (OSError, cv2.error):
        pass
    finally:
        capture.release()


def _cache_path(source: Path | None, transcript: Transcript, points: list[HeatmapPoint],
                count: int, minimum: int, maximum: int, audio: bool, scenes: bool) -> Path | None:
    try:
        stat = source.stat() if source else None
    except OSError:
        return None
    identity = (str(source.resolve()), stat.st_size, stat.st_mtime_ns, stat.st_ino) if stat else None
    payload = (SMART_CACHE_VERSION, identity, transcript.to_dict(), [asdict(p) for p in points],
               count, minimum, maximum, audio, scenes)
    digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    return CACHE_DIR / "highlights" / f"smart-{digest}.json"


def _title(text: str, index: int, language: str) -> str:
    for sentence in _SENTENCES.split(re.sub(r"\s*[\[(][^\])]*[\])]", "", text)):
        sentence = sentence.strip()
        if not _END.search(sentence):
            continue
        for phrase in (sentence, re.split(r"[,;:]", sentence)[-1].strip()):
            if 3 <= len(_WORDS.findall(phrase)) <= 12 and len(phrase) <= 82 and not _FILLER_OPENING.fullmatch(phrase):
                return phrase.rstrip(".")
    return f"{'Sorotan' if language.lower().startswith('id') else 'Highlight'} {index}"


def smart_highlights(transcript: Transcript, count: int, minimum: int, maximum: int, *,
                     points: list[HeatmapPoint], source: Path | None, manager: ProcessManager | None,
                     log: Callable[[str], None], cache: bool, audio: bool = True) -> list[Highlight]:
    if not (count > 0 and 0 < minimum <= maximum and math.isfinite(transcript.duration) and transcript.duration > 0):
        return []
    if manager:
        manager.check_cancelled()
    scan_media = source is not None and manager is not None
    key = _cache_path(source, transcript, points, count, minimum, maximum, audio and scan_media, scan_media) if cache else None
    if key:
        try:
            result = [Highlight.from_dict(item) for item in json.loads(key.read_text(encoding="utf-8"))]
        except (OSError, ValueError, TypeError, KeyError, OverflowError, AttributeError):
            pass
        else:
            log(f"Using cached Smart Detection results ({len(result)} clips)")
            if len(result) < count:
                log(f"Smart Detection found {len(result)} suitable moments. Requested {count}.")
            return result

    log("Analyzing speech activity and evaluating highlight candidates")
    cues = _speech_cues(transcript, manager)
    candidates = _candidates(cues, transcript.duration, points, minimum, maximum, manager)
    if candidates and scan_media:
        if audio:
            log("Evaluating audio signals")
            _score_audio(candidates, _audio_bins(source, transcript.duration, manager),
                         cues, _audio_bin_seconds(transcript.duration))
        # Reuse Smart Reframe's cut test with bounded thumbnail-size boundary samples.
        # Per-clip face/track plans cannot describe candidates before they are selected.
        shortlist = sorted(candidates, key=lambda item: (-weighted_score(item.features, item.penalty), item.start))
        log("Checking visual boundaries")
        _score_scenes(source, shortlist[:min(24, max(8, count * 3))], manager)

    log("Selecting the best distinct moments")
    highlights, selected = [], []
    for candidate in sorted(candidates, key=lambda item: (-weighted_score(item.features, item.penalty), item.start, item.end)):
        if manager:
            manager.check_cancelled()
        if any(
            max(0., min(item.end, candidate.end) - max(item.start, candidate.start)) /
            min(item.end - item.start, candidate.end - candidate.start) > .25
            or len(item.terms & candidate.terms) / len(item.terms | candidate.terms) >= .86
            for item in selected
        ):
            continue
        result_score = weighted_score(candidate.features, candidate.penalty)
        if result_score < .43:
            continue
        selected.append(candidate)
        summary = candidate.text if len(candidate.text) <= 240 else candidate.text[:237].rsplit(" ", 1)[0] + "…"
        replay = candidate.features["replay"]
        highlights.append(Highlight(
            candidate.start, candidate.end, _title(candidate.text, len(highlights) + 1, transcript.language or ""),
            _SENTENCES.split(summary, maxsplit=1)[0], summary, round(100 * result_score),
            "Selected using " + ", ".join(active_weights(candidate.features)) + " signals.",
            replay_score=round(100 * replay) if replay is not None else None, detection_mode="smart",
        ))
        if len(highlights) == count:
            break
    if len(highlights) < count:
        log(f"Smart Detection found {len(highlights)} suitable moments. Requested {count}.")
    if key and highlights:
        temporary = None
        try:
            key.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=key.parent, suffix=".tmp", delete=False, mode="w", encoding="utf-8") as stream:
                temporary = Path(stream.name)
                json.dump([asdict(item) for item in highlights], stream, ensure_ascii=False)
            if manager:
                manager.check_cancelled()
            temporary.replace(key)
        except OSError:
            pass
        finally:
            if temporary is not None:
                with suppress(OSError):
                    temporary.unlink(missing_ok=True)
    return highlights
