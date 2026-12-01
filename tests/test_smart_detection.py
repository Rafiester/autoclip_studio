from dataclasses import asdict, replace
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Event
from time import time

import pytest
import requests

from autoclip_studio.config import SettingsStore
from autoclip_studio.database import Database
from autoclip_studio.download_state import DownloadCoordinator
from autoclip_studio.heatmap import HeatmapPoint
from autoclip_studio.highlights import select_highlights
from autoclip_studio.models import ProjectOptions, Segment, Transcript, Word
from autoclip_studio.pipeline import Pipeline
from autoclip_studio.process import CancelledError, ProcessManager, find_media_tool
from autoclip_studio.providers import ProviderError
from autoclip_studio.smart_detection import active_weights, smart_highlights, weighted_score
from autoclip_studio.youtube_metadata import YouTubeMetadata, YouTubeMetadataError
from autoclip_studio.youtube_subtitles import parse_vtt_text


ENGLISH = "Here's why you should check your work."
INDONESIAN = "Yang paling penting adalah memeriksa pekerjaan kita."
VIDEO_ID = "jNQXAC9IVRw"
REPLAY = ({"start_time": 0, "end_time": 8, "value": 0.9},)


def select(transcript, points=(), **options):
    args = dict(points=list(points), source=None, manager=None, log=lambda _msg: None, cache=False)
    return smart_highlights(transcript, 3, 3, 6, **(args | options))


def test_redistribution_and_normalization():
    features = dict(replay=None, speech=.7, audio=.3, phrase=.5, sentence=.6, scene=.8)
    assert active_weights(features) == pytest.approx({
        "speech": 20 / 70, "audio": 15 / 70, "phrase": 15 / 70, "sentence": 15 / 70, "scene": 5 / 70,
    })
    assert weighted_score(features) == pytest.approx((14 + 4.5 + 7.5 + 9 + 4) / 70)
    assert active_weights(dict(replay=float("nan"), speech=0, phrase=None)) == {"speech": 1}
    assert weighted_score({"audio": 2}, .1) == pytest.approx(.9)
    assert weighted_score({"audio": -1}) == 0
    assert weighted_score({}) == 0


def test_cue_boundaries_replay_ranking_and_diversity():
    transcript = Transcript(36, "id", [
        Segment(1, 5, INDONESIAN), Segment(2, 4, "A duplicate overlapping cue would clip."),
        Segment(11, 16, ENGLISH), Segment(18, 22, INDONESIAN),
        Segment(27, 28, "Too short."), Segment(33, 34, "Also too short."),
    ])
    # A replay point outside a window supplies no evidence for that window.
    points = [HeatmapPoint(10, 16, .99)]
    clips = select(transcript, points)
    assert clips == select(transcript, points)
    assert [(c.start, c.end) for c in clips] == [(11, 16), (18, 22)]
    assert clips[0].replay_score == 99
    assert clips[1].replay_score is None
    assert clips[1].title == INDONESIAN.rstrip(".")
    assert all(c.ai_score is None and c.detection_mode == "smart" for c in clips)
    assert all(3 <= c.end - c.start <= 6 for c in clips)
    assert all(c.replay_score is None for c in select(transcript))


def test_word_boundaries_and_insufficient_speech():
    left = "It turns out the plants adapted."
    right = "The leaves started collecting rain water."
    words = [Word(i * .6, i * .6 + .55, word) for i, word in enumerate((left + " " + right).split())]
    transcript = Transcript(18, "en", [Segment(0, 8, left + " " + right, words)])
    clips = select(transcript)
    assert {(c.start, c.end) for c in clips} == {(words[0].start, words[5].end), (words[6].start, words[-1].end)}
    assert select(Transcript(18, "en", [])) == []
    assert select(Transcript(18, "en", [Segment(0, 6, "well well well well well well")])) == []
    assert select(Transcript(18, "en", [Segment(0, 8, left + " " + right)])) == []
    assert select(Transcript(18, "en", [Segment(0, 1, left), Segment(4, 5, right)])) == []
    auto = Transcript(18, "id", [
        Segment(0, 1, "[Musik]"),
        Segment(1, 5, "Dalam wawancara kita harus mencari pertanyaan yang"),
        Segment(5, 7, "tepat untuk setiap narasumber."),
    ])
    clip, = select(auto)
    assert (clip.start, clip.end) == (1, 7)
    assert clip.description == "Dalam wawancara kita harus mencari pertanyaan yang tepat untuk setiap narasumber."
    auto.segments[1:] = [
        Segment(1, 5, "Dalam wawancara ada pewawancara dan narasumber"),
        Segment(5, 7, "yang bisa membantu kita belajar."),
    ]
    clip, = select(auto)
    assert (clip.start, clip.end) == (1, 7)


def test_audio_scoring_excludes_flat_and_discounts_noise():
    from autoclip_studio.smart_detection import Candidate, SpeechCue, _score_audio

    candidate = Candidate(0, 12, ENGLISH, {"audio": None}, 0., frozenset())
    cues = [SpeechCue(0, 6, ENGLISH, ((0, 6),))]
    _score_audio([candidate], [(t, -22.) for t in range(0, 12, 2)], cues, 2)
    assert candidate.features["audio"] is None
    bins = list(zip(range(0, 12, 2), [-36., -38., -40., -16., -14., -15.]))
    _score_audio([candidate], bins, cues, 2)
    assert candidate.features["audio"] < .4
    assert candidate.penalty > 0


def test_cache_invalidation(tmp_path, monkeypatch):
    monkeypatch.setattr("autoclip_studio.smart_detection.CACHE_DIR", tmp_path)
    path = tmp_path / "source.mp4"
    path.write_bytes(b"first")
    transcript = Transcript(8, "en", [Segment(1, 5, ENGLISH)])
    messages = []
    options = dict(source=path, cache=True, log=messages.append)
    expected = select(transcript, **options)
    assert expected and select(transcript, **options) == expected
    assert any(m.startswith("Using cached") for m in messages)
    select(transcript, [HeatmapPoint(0, 6, 1)], **options)
    select(Transcript(8, "id", [Segment(1, 5, INDONESIAN)]), **options)
    smart_highlights(transcript, 1, 3, 6, points=[], source=path, manager=None, log=messages.append, cache=True)
    smart_highlights(transcript, 3, 4, 7, points=[], source=path, manager=None, log=messages.append, cache=True)
    path.write_bytes(b"different source")
    select(transcript, **options)
    assert len(list((tmp_path / "highlights").glob("smart-*.json"))) == 6
    assert not list((tmp_path / "highlights").glob("*.tmp"))


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    source = tmp_path_factory.mktemp("native_media") / "fixture.mp4"
    ProcessManager().run([
        find_media_tool("ffmpeg"), "-hide_banner", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=15:duration=8",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=8",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", source,
    ])
    return source


@pytest.mark.parametrize("case", ["local-srt", "youtube-replay", "youtube-empty", "youtube-invalid",
                                  "youtube-expired", "youtube-metadata-error", "provider-recovery"])
def test_real_render_and_job_contract(case, media, tmp_path, monkeypatch):
    monkeypatch.setattr("autoclip_studio.pipeline.CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr("autoclip_studio.smart_detection.CACHE_DIR", tmp_path / "cache")
    db = Database(tmp_path / "jobs.db")
    settings = SettingsStore(tmp_path / "settings.json")
    settings.data["hardware_encoding"] = False
    settings.api_key = lambda _provider: pytest.fail("Smart accessed AI credentials")
    monkeypatch.setattr(requests.sessions.Session, "request", lambda *_a, **_kw: pytest.fail("Network request"))
    youtube = case.startswith("youtube-")
    source = f"https://www.youtube.com/watch?v={VIDEO_ID}" if youtube else str(media)
    srt = tmp_path / "source.srt"
    srt.write_text(f"1\n00:00:01,000 --> 00:00:06,000\n{INDONESIAN}\n", encoding="utf-8")
    extracted = []
    transcripts = []

    def extract(video_id, *_args, **_kwargs):
        extracted.append(video_id)
        if case == "youtube-metadata-error":
            raise YouTubeMetadataError("temporary failure", temporary=True)
        heatmap = {"youtube-replay": REPLAY, "youtube-invalid": ({"value": "x"},),
                   "youtube-expired": REPLAY}.get(case, ())
        return YouTubeMetadata(video_id, "Source", "", 8, "", None, None, heatmap=heatmap,
                               subtitle_languages=("en",), fetched_at=time() - 90000 if case.endswith("expired") else time()), b""

    def youtube_sub(_id, *_args, **_kwargs):
        cues = parse_vtt_text(f"WEBVTT\n\n00:00:01.000 --> 00:00:06.000\n{ENGLISH}\n")
        assert cues and not cues[0].words
        transcripts.append("youtube")
        return Transcript(8, "en", cues), "YouTube subtitles"

    def transcribe(*_args, **_kwargs):
        assert case == "youtube-metadata-error"
        transcripts.append("whisper")
        return Transcript(8, "en", [Segment(1, 6, ENGLISH)])

    monkeypatch.setattr("autoclip_studio.pipeline.fetch_youtube_metadata", extract)
    monkeypatch.setattr("autoclip_studio.pipeline.fetch_youtube_transcript", youtube_sub)
    monkeypatch.setattr("autoclip_studio.pipeline.transcribe", transcribe)
    if youtube:
        monkeypatch.setattr("autoclip_studio.pipeline.acquire_source", lambda *_a, **_kw: media)
    options = ProjectOptions(source, clip_count=2, min_duration=3, max_duration=6,
                             resolution="180x320", face_tracking=False, caption_template="Clean",
                             highlight_mode="smart", use_youtube_subtitles=youtube,
                             srt_path="" if youtube else str(srt), output_dir=str(tmp_path / "outputs"))
    pipeline = Pipeline(db, settings)
    if case == "provider-recovery":
        ai = replace(options, highlight_mode="ai")
        pid = db.create_project(source, asdict(ai))
        monkeypatch.setattr(pipeline, "_provider", lambda *_a: None)
        with pytest.raises(ProviderError, match="switch to Smart Detection"):
            pipeline.run(pid, ai, lambda *_: None)
        assert db.get_project(pid)["status"] == "analysis_failed"
        monkeypatch.setattr("autoclip_studio.pipeline.acquire_source",
                            lambda *_a, **_kw: pytest.fail("Recovery reacquired source"))
    else:
        pid = db.create_project(source, asdict(options))
    messages = []
    clips = pipeline.run(pid, options, lambda p, msg: messages.append((p, msg)),
                         resume_analysis=case == "provider-recovery")
    assert len(clips) == 1 and clips[0].path.is_file()
    assert clips[0].highlight.ai_score is None
    assert clips[0].highlight.replay_score == (90 if case == "youtube-replay" else None)
    assert (40, "Smart Detection") in messages
    assert (40, "Smart Detection found 1 suitable moments. Requested 2.") in messages
    assert ((40, "Replay data unavailable. Using local analysis instead.") in messages) == (youtube and case != "youtube-replay")
    assert extracted == ([VIDEO_ID] if youtube else [])
    assert transcripts == (["whisper"] if case.endswith("error") else ["youtube"] if youtube else [])
    assert json.loads(db.get_project(pid)["options"]) == asdict(options)
    assert db.get_project(pid)["status"] == "completed"
    clip_row = db.clips()[0]
    assert clip_row["detection_mode"] == "smart"
    assert clip_row["thumbnail_path"]
    manifest = json.loads((clips[0].path.parent / "project.json").read_text(encoding="utf-8"))
    assert manifest["clips"][0]["highlight"] == asdict(clips[0].highlight)
    probe = ProcessManager().run([
        find_media_tool("ffprobe"), "-v", "error", "-show_streams", "-of", "json", clips[0].path,
    ])
    video, audio = json.loads(probe.stdout)["streams"]
    assert (video["width"], video["height"], video["codec_name"], audio["codec_type"]) == (180, 320, "h264", "audio")
    assert abs(clips[0].duration - 5) < .15
    assert not (tmp_path / "cache" / "jobs" / pid).exists()


def test_cancel_during_audio_analysis(media, monkeypatch, tmp_path):
    manager = ProcessManager()
    transcript = Transcript(8, "en", [Segment(1, 6, ENGLISH)])
    monkeypatch.setattr("autoclip_studio.smart_detection.CACHE_DIR", tmp_path)

    def cancel_audio(command, *, on_output, **kwargs):
        def consume(line):
            on_output(line)
            if "pts_time:" in line:
                manager.cancel()
        return original(command, on_output=consume, **kwargs)

    original = manager.run
    monkeypatch.setattr(manager, "run", cancel_audio)
    with pytest.raises(CancelledError):
        select(transcript, source=media, manager=manager, cache=True)
    assert not list(tmp_path.rglob("smart-*.json"))
    with pytest.raises(CancelledError):
        original(["unused"])


def test_cancel_waiting_for_shared_metadata():
    coordinator = DownloadCoordinator()
    started, release = Event(), Event()
    manager = ProcessManager()

    def extract():
        started.set()
        assert release.wait(3)
        return "metadata"

    with ThreadPoolExecutor(2) as pool:
        owner = pool.submit(coordinator.deduplicate_extraction, "same-video", extract)
        try:
            assert started.wait(2)
            waiting = pool.submit(
                coordinator.deduplicate_extraction,
                "same-video", lambda: pytest.fail("Duplicate lookup"), check_cancelled=manager.check_cancelled,
            )
            manager.cancel()
            with pytest.raises(CancelledError):
                waiting.result(timeout=2)
        finally:
            release.set()
        assert owner.result(timeout=2) == "metadata"


@pytest.mark.parametrize("mode", ["hybrid", "most_replayed"])
def test_explicit_replay_modes_require_data(mode):
    with pytest.raises(ProviderError) as error:
        select_highlights(Transcript(8, "en", [Segment(1, 6, ENGLISH)]), 1, 3, 6, None, print, mode=mode)
    assert error.value.category == "heatmap"


def test_new_project_queues_without_provider_configuration(media, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QApplication

    from autoclip_studio.gui import MainWindow
    from autoclip_studio.ui.queue_workspace import JobRowCard

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    db = Database(tmp_path / "queue.db")
    monkeypatch.setattr("autoclip_studio.gui.Database", lambda: db)
    monkeypatch.setattr("autoclip_studio.gui.SettingsStore", lambda: SettingsStore(tmp_path / "settings.json"))
    monkeypatch.setattr(SettingsStore, "api_key", lambda *_a: "")
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        assert window.highlight_mode_combo.currentData() == "smart"
        window.set_source_tab(1)
        window.local_source_input.setText(str(media))
        window.queue_paused = True
        window.settings.resolve_provider_config = lambda *_a: pytest.fail("Resolved an AI provider")
        window.generate()
        row, = db.projects()
        snapshot = json.loads(row["options"])
        assert row["status"] == "queued"
        assert (snapshot["highlight_mode"], snapshot["model"], snapshot["multimodal"]) == ("smart", "", False)
        assert snapshot["source"] == str(media)
        cancelled = JobRowCard({**row, "status": "analysis_failed", "stage": "Replay data unavailable"}, parent=window)
        actions = []
        cancelled.action_triggered.connect(lambda action, project_id: actions.append((action, project_id)))
        assert cancelled.primary_action_btn.text() == "Retry Smart Detection"
        cancelled.primary_action_btn.click()
        assert actions == [("retry_analysis", row["id"])]
    finally:
        window.close()
        app.processEvents()
        window.deleteLater()
