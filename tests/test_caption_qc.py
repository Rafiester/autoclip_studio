from autoclip_studio.caption_qc import CaptionQcLimits, check_captions
from autoclip_studio.captions import CaptionCue, TEMPLATES, write_ass
from autoclip_studio.models import Highlight, Segment, Transcript, Word


def test_caption_qc_reports_nested_overlap_and_estimated_readability():
    cues = [
        CaptionCue(2, 2.2, (), "<i> </i>", False),
        CaptionCue(0, 4, (), "Cafe\u0301", False),
        CaptionCue(1, 1.1, (), "Many consecutive words\nsecond row\nthird row", False),
        CaptionCue(5, 5, (), "Invalid timing", False),
    ]
    issues = check_captions(cues, CaptionQcLimits(max_row_chars=4))
    assert {issue.rule for issue in issues if issue.cue_index == 2} == {
        "characters per second", "words per minute", "row count",
        "estimated row length", "short duration", "overlap",
    }
    assert {issue.rule for issue in issues if issue.cue_index == 3} == {"empty cue", "short duration", "overlap"}
    assert not any(issue.cue_index == 1 for issue in issues)
    assert any(issue.cue_index == 4 and issue.rule == "invalid timing" for issue in issues)
    assert cues[1].text == "Cafe\u0301"


def test_caption_qc_short_gap_check_is_configurable():
    cues = [CaptionCue(0, 1, (), "One", False), CaptionCue(1.03, 2, (), "Two", False)]
    assert check_captions(cues) == ()
    [issue] = check_captions(cues, CaptionQcLimits(min_gap=0.05))
    assert issue.rule == "short gap" and issue.start == 1.03


def test_caption_qc_leaves_every_template_output_unchanged(tmp_path):
    words = [Word(1, 1.15, "Tanya"), Word(1.15, 1.3, "jawab"), Word(1.3, 1.5, "cafe\u0301.")]
    transcript = Transcript(4, "id", [
        Segment(0, 0.4, "Rapid caption " * 10, []),
        Segment(1, 1.5, "Tanya jawab cafe\u0301.", words),
    ])
    highlight = Highlight(0, 4, "Title", "", "", 80)
    before, after = tmp_path / "before.ass", tmp_path / "after.ass"
    for name in TEMPLATES:
        write_ass(transcript, highlight, before, (1080, 1920), name, fps=29.97)
        reports = []
        write_ass(transcript, highlight, after, (1080, 1920), name, fps=29.97, on_qc=reports.append)
        assert reports and reports[0]
        assert before.read_bytes() == after.read_bytes()
