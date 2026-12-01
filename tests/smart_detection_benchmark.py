"""Benchmark selection only using an identical transcript and source for every trial."""

import argparse
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
import tracemalloc
from unittest.mock import patch

from autoclip_studio.highlights import local_highlights
from autoclip_studio.models import Segment, Transcript
from autoclip_studio.process import ProcessManager, find_media_tool
from autoclip_studio.smart_detection import smart_highlights


def fixture(root: Path, seconds: int) -> tuple[Path, Transcript]:
    path = root / "fixture.mp4"
    ProcessManager().run([
        find_media_tool("ffmpeg"), "-hide_banner", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=10:duration={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=16000:duration={seconds}",
        "-af", "volume=0.4+0.4*sin(t):eval=frame", "-c:v", "libx264", "-preset", "ultrafast",
        "-pix_fmt", "yuv420p", "-g", "20", "-c:a", "aac", path,
    ])
    sentences = (
        "It turns out the rain made the first experiment easier.",
        "Here's why you should leave more time between checks.",
        "We set out to understand how shade changes plant growth.",
        "The most important thing is to repeat the same measurement.",
        "Imagine if we could record all those observations automatically.",
    )
    cues = [Segment(t, t + 5.5, sentences[i % len(sentences)] + f" Trial {i + 1} had a different starting point.")
            for i, t in enumerate(range(0, seconds - 6, 6))]
    return path, Transcript(seconds, "en", cues)


def run(root: Path, source: Path, transcript: Transcript, trials: int) -> dict:
    def smart(scan_media, cache):
        return smart_highlights(
            transcript, 3, 25, 60, points=[], source=source if scan_media else None,
            manager=ProcessManager(), log=lambda _: None, cache=cache,
        )

    results = {}
    with patch("autoclip_studio.smart_detection.CACHE_DIR", root):
        for name, call in (
            ("legacy_local", lambda: local_highlights(transcript, 3, 25, 60)),
            ("smart_transcript_only", lambda: smart(False, False)),
            ("smart_media_uncached", lambda: smart(True, False)),
            ("smart_result_cache_hit", lambda: smart(True, True)),
        ):
            start = perf_counter()
            call()  # Populate the result cache where enabled and warm module and file reads.
            first_ms = round(1000 * (perf_counter() - start), 3)
            samples = []
            for _ in range(trials):
                start = perf_counter()
                selected = call()
                samples.append(round(1000 * (perf_counter() - start), 3))
            tracemalloc.start()
            try:
                call()
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            results[name] = {
                "first_ms": first_ms, "median_ms": median(samples), "samples_ms": samples,
                "python_peak_mib": round(peak / (1024 * 1024), 3), "clips": len(selected),
            }
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=600)
    parser.add_argument("--trials", type=int, default=5)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--transcript", type=Path, help="Existing AutoClip Transcript JSON")
    args = parser.parse_args()
    if bool(args.source) != bool(args.transcript) or args.trials < 1 or args.seconds < 60:
        parser.error("Provide source and transcript together, with at least one trial and 60 fixture seconds.")
    with TemporaryDirectory(prefix="oshorts-smart-benchmark-") as folder:
        root = Path(folder)
        if args.source:
            source = args.source
            transcript = Transcript.from_dict(json.loads(args.transcript.read_text(encoding="utf-8")))
        else:
            source, transcript = fixture(root, args.seconds)
        print(json.dumps({"duration": transcript.duration, "cues": len(transcript.segments),
                          "results": run(root, source, transcript, args.trials)}, indent=2))


if __name__ == "__main__":
    main()
