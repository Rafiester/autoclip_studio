"""Advisory checks on logical caption cues before ASS animation layers.

Adapted from OpenReel Video's caption-qc.ts, revision
b8f00fd2f1aa3b40baaf5730eb34ca7ca1cd396f.
Copyright (c) 2024-2026 Augustus Otu and Contributors, MIT.
The full notice is in docs/THIRD_PARTY_NOTICES.md.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .captions import CaptionCue


CAPTION_QC_LOG_PREFIX = "Caption quality advisory — "
_MARKUP = re.compile(r"<[^>]+>|\{\\[^}]*\}")


@dataclass(frozen=True, slots=True)
class CaptionQcLimits:
    max_chars_per_second: float = 22.0
    max_words_per_minute: float = 240.0
    max_rows: int = 2
    max_row_chars: int = 42
    min_duration: float = 0.35
    max_duration: float = 7.0
    min_gap: float = 0.0  # The shorts renderer intentionally closes small gaps.


@dataclass(frozen=True, slots=True)
class CaptionQcIssue:
    cue_index: int
    start: float | None
    rule: str
    observed: float | None = None
    limit: float | None = None


def _visible_rows(text: str) -> list[str]:
    return [row for line in _MARKUP.sub("", text).splitlines() if (row := line.strip())]


def _estimated_chars(row: str) -> int:
    # Combining marks and joiners do not add an independent visible character.
    return sum(1 for char in row if not unicodedata.category(char).startswith("M") and char != "\u200d")


def check_captions(
    cues: Iterable[CaptionCue], limits: CaptionQcLimits = CaptionQcLimits(),
) -> tuple[CaptionQcIssue, ...]:
    """Report timing and estimated readability without modifying any cue."""
    issues: list[CaptionQcIssue] = []
    latest_end = -math.inf
    epsilon = 1e-9
    for index, cue in enumerate(sorted(cues, key=lambda cue: (cue.start, cue.end)), 1):
        if not (math.isfinite(cue.start) and math.isfinite(cue.end)):
            issues.append(CaptionQcIssue(index, None, "invalid timing"))
            continue
        duration = cue.end - cue.start
        rows = _visible_rows(cue.text)
        if not rows:
            issues.append(CaptionQcIssue(index, cue.start, "empty cue"))
        if duration <= 0:
            issues.append(CaptionQcIssue(index, cue.start, "invalid timing", duration, 0.0))
            continue
        row_sizes = [_estimated_chars(row) for row in rows]
        words = sum(len(row.split()) for row in rows)
        for rule, observed, limit in (
            ("characters per second", sum(row_sizes) / duration, limits.max_chars_per_second),
            ("words per minute", words * 60 / duration, limits.max_words_per_minute),
            ("row count", len(rows), limits.max_rows),
            ("estimated row length", max(row_sizes, default=0), limits.max_row_chars),
            ("long duration", duration, limits.max_duration),
        ):
            if observed > limit + epsilon:
                issues.append(CaptionQcIssue(index, cue.start, rule, observed, limit))
        if duration < limits.min_duration - epsilon:
            issues.append(CaptionQcIssue(index, cue.start, "short duration", duration, limits.min_duration))
        gap = cue.start - latest_end
        if gap < -epsilon:
            issues.append(CaptionQcIssue(index, cue.start, "overlap", -gap, 0.0))
        elif gap < limits.min_gap - epsilon:
            issues.append(CaptionQcIssue(index, cue.start, "short gap", gap, limits.min_gap))
        latest_end = max(latest_end, cue.end)
    return tuple(issues)
