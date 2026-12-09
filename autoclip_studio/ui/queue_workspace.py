"""Modern SaaS Processing Queue workspace components for AutoClip Studio."""
from __future__ import annotations

import json
import re
import time
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QButtonGroup, QCheckBox, QComboBox, QDialog, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLayout, QLineEdit, QMenu, QPlainTextEdit, QProgressBar, QPushButton,
    QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from ..diagnostics import redact
from ..download_state import (
    DEFAULT_AUTH_INSTRUCTIONS,
    DownloadState,
    download_coordinator,
    format_cooldown,
    format_preserved_bytes,
)
from ..media import is_youtube_url
from .components import SourceBadge, make_button, sync_button_icon
from .download_view import DownloadView
from .dropdown import configure_rich_combo
from .icons import lucide_icon
from .log_view import LogView
from .motion import BusySpinner
from .speech_view import SpeechProgressView
from .style import FlowLayout, protect_from_wheel
from .theme import RADIUS, SPACING, theme_manager

QUEUE_STATUS_META: dict[str, tuple[str, str, str, str]] = {
    "processing": ("Processing", "semantic_info", "semantic_info_bg", "semantic_info"),
    "queued": ("Queued", "semantic_warning", "semantic_warning_bg", "semantic_warning"),
    "paused": ("Paused", "semantic_warning", "semantic_warning_bg", "semantic_warning"),
    "rate_limited": ("Rate Limited", "semantic_warning", "semantic_warning_bg", "semantic_warning"),
    "auth_required": ("Auth Required", "semantic_danger_fg", "semantic_danger_bg", "semantic_danger_fg"),
    "completed": ("Completed", "semantic_success", "semantic_success_bg", "semantic_success"),
    "failed": ("Failed", "semantic_danger_fg", "semantic_danger_bg", "semantic_danger_fg"),
    "analysis_failed": ("Failed", "semantic_danger_fg", "semantic_danger_bg", "semantic_danger_fg"),
    "cancelled": ("Cancelled", "text_secondary", "bg_elevated", "text_secondary"),
}

_PROVIDER_DISPLAY: dict[str, str] = {
    "gemini": "Google Gemini",
    "openai": "OpenAI",
    "custom": "Custom Provider",
}

_THUMB_CACHE: OrderedDict[tuple[str, int], QImage] = OrderedDict()
_THUMB_CACHE_MAX = 128

# Shared content-sized secondary column widths (Project column absorbs all remaining width)
_COL_STATUS_W = 94
_COL_PROGRESS_W = 122
_COL_OUTPUT_W = 104
_COL_UPDATED_W = 80
_COL_ACTIONS_W = 148

_RETRY_ATTEMPT_RE = re.compile(r"attempt\s+(\d+)\s*/\s*(\d+)", re.IGNORECASE)
_RENDER_CLIP_RE = re.compile(r"rendering\s+clip\s+(\d+)\s*/\s*(\d+)(?:\s*\((\d+)%\s*encoded\))?", re.IGNORECASE)
_RENDER_ENC_RE = re.compile(r"rendering\s+with\s+([A-Za-z0-9._\-\s]+)", re.IGNORECASE)


def _cached_thumbnail(thumb_path: str) -> QImage:
    if not thumb_path:
        return QImage()
    path = Path(thumb_path)
    try:
        st = path.stat()
    except OSError:
        return QImage()
    if not path.is_file():
        return QImage()
    key = (str(path), int(st.st_mtime_ns))
    cached = _THUMB_CACHE.get(key)
    if cached is not None:
        _THUMB_CACHE.move_to_end(key)
        return cached
    img = QImage(str(path))
    if not img.isNull():
        if img.width() > 240 or img.height() > 160:
            img = img.scaled(240, 160, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        _THUMB_CACHE[key] = img
        while len(_THUMB_CACHE) > _THUMB_CACHE_MAX:
            _THUMB_CACHE.popitem(last=False)
    return img


def _status_chip_style(status: str) -> tuple[str, str]:
    """Return (label, tone) for semantic QSS statusChip styling in Light and Dark themes."""
    mapping = {
        "processing": ("Processing", "info"),
        "queued": ("Queued", "warning"),
        "paused": ("Paused", "warning"),
        "rate_limited": ("Rate Limited", "warning"),
        "auth_required": ("Auth Required", "danger"),
        "completed": ("Completed", "success"),
        "failed": ("Failed", "danger"),
        "analysis_failed": ("Failed", "danger"),
        "cancelled": ("Cancelled", ""),
    }
    return mapping.get(status, ("Queued", ""))


def parse_download_state(project: dict[str, Any] | None) -> DownloadState | None:
    if not project:
        return None
    raw = project.get("download_state")
    if isinstance(raw, dict):
        return DownloadState.from_dict(raw)
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return DownloadState.from_dict(parsed) if isinstance(parsed, dict) else None


def _stage_palette(state: str) -> tuple[str, str, str, str]:
    t = theme_manager().tokens
    if state == "completed":
        return (t["semantic_success"], t["semantic_success"], t["semantic_success_bg"], t["border_subtle"])
    if state == "running":
        return (t["brand_primary"], t["brand_selected_fg"], t["brand_selected_bg"], t["brand_primary"])
    if state == "waiting":
        return (t["semantic_warning"], t["semantic_warning"], t["semantic_warning_bg"], t["semantic_warning"])
    if state == "failed":
        return (t["semantic_danger_fg"], t["semantic_danger_fg"], t["semantic_danger_bg"], t["semantic_danger_border"])
    if state == "cancelled":
        return (t["text_secondary"], t["text_secondary"], t["bg_elevated"], t["border_subtle"])
    return (t["text_disabled"], t["text_supporting"], t["bg_elevated"], t["border_subtle"])


def parse_project_options(project: dict[str, Any] | None) -> dict[str, Any]:
    if not project:
        return {}
    raw = project.get("options")
    if isinstance(raw, dict):
        return dict(raw)
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return dict(parsed) if isinstance(parsed, dict) else {}


def _highlight_recovery_actions(project: dict[str, Any]) -> tuple[tuple[str, str, str], ...]:
    mode = parse_project_options(project).get("highlight_mode")
    switch_to_smart = ("switch_smart", "Switch to Smart Detection", "zap")
    if mode == "smart":
        return (("retry_analysis", "Retry Smart Detection", "refresh-cw"),)
    if project.get("stage") == "Replay data unavailable":
        use_ai = ("switch_ai", "Use AI Analysis", "brain")
        return (switch_to_smart, use_ai) if mode == "hybrid" else (switch_to_smart,)
    return (("retry_analysis", "Retry Analysis", "refresh-cw"), switch_to_smart)


def project_display_name(project: dict[str, Any] | None) -> str:
    if not project:
        return "Untitled Project"
    options = parse_project_options(project)
    name = str(options.get("project_name") or "").strip()
    if name:
        return name
    yt_meta = options.get("youtube_metadata")
    if isinstance(yt_meta, dict):
        title = str(yt_meta.get("title") or "").strip()
        if title:
            return title
    source = str(project.get("source") or "").strip()
    if is_youtube_url(source):
        return f"YouTube Video ({source[-11:]})" if len(source) >= 11 else "YouTube Video"
    if source:
        return Path(source).stem or Path(source).name
    return "Untitled Project"


def project_source_info(project: dict[str, Any] | None) -> tuple[str, str]:
    if not project:
        return ("Local File", "")
    source = str(project.get("source") or "").strip()
    if is_youtube_url(source):
        return ("YouTube", source)
    path = Path(source) if source else None
    kind = "Manual Clipping" if parse_project_options(project).get("manual_export") else "Local File"
    return (kind, path.name if path and path.name else source)


def _format_mmss(seconds: float | int | None) -> str:
    if not seconds or seconds <= 0:
        return ""
    total = int(round(float(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def project_media_summary(project: dict[str, Any] | None) -> str:
    if not project:
        return ""
    options = parse_project_options(project)
    parts: list[str] = []
    resolution = str(options.get("resolution") or "").strip()
    aspect = str(options.get("aspect_ratio") or "").strip()
    if resolution:
        parts.append(resolution)
    if aspect:
        parts.append(aspect)
    yt_meta = options.get("youtube_metadata")
    if isinstance(yt_meta, dict):
        duration_text = str(yt_meta.get("duration_text") or "").strip()
        duration_secs = yt_meta.get("duration_seconds")
        if duration_text:
            parts.append(duration_text)
        elif duration_secs:
            formatted = _format_mmss(duration_secs)
            if formatted:
                parts.append(formatted)
    if options.get("srt_path"):
        parts.append("SRT")
    return " · ".join(parts) if parts else "Standard preset"


def _provider_summary_from_options(options: dict[str, Any]) -> str:
    mode = str(options.get("highlight_mode") or "ai")
    if mode not in {"ai", "hybrid"}:
        return ""
    pid = str(options.get("provider") or "").strip()
    model = str(options.get("model") or "").strip()
    label = _PROVIDER_DISPLAY.get(pid, pid.title() if pid else "")
    if label and model:
        return f"{label} · {model}"
    return label or model


def project_thumbnail_path(project: dict[str, Any] | None, clips: list[dict[str, Any]] | None = None) -> str:
    if not project:
        return ""
    pid = str(project.get("id") or "")
    for clip in clips or ():
        if str(clip.get("project_id") or "") == pid:
            for key in ("thumbnail_path", "thumbnail_raw_path"):
                candidate = str(clip.get(key) or "").strip()
                if candidate and Path(candidate).is_file():
                    return candidate
    options = parse_project_options(project)
    yt_meta = options.get("youtube_metadata")
    if isinstance(yt_meta, dict):
        for key in ("thumbnail_path", "local_thumbnail"):
            candidate = str(yt_meta.get(key) or "").strip()
            if candidate and Path(candidate).is_file():
                return candidate
    return ""


def format_timestamp_short(iso_text: str | None) -> str:
    if not iso_text:
        return "—"
    try:
        dt = datetime.fromisoformat(iso_text)
        return dt.strftime("%b %d, %H:%M")
    except ValueError:
        return str(iso_text)[:16]


def format_elapsed(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def estimate_eta_text(started_at: float | None, progress: int, *, status: str = "processing") -> str:
    if status != "processing" or started_at is None or progress < 5 or progress >= 100:
        return "—"
    elapsed = max(0.0, time.monotonic() - started_at)
    if elapsed < 3.0:
        return "—"
    remaining = elapsed * (100.0 - progress) / float(progress)
    return format_elapsed(remaining)


def _manual_pipeline_stages(options: dict[str, Any], status: str, progress: int) -> list[dict[str, str]]:
    snapshot = options.get("manual_export") or {}
    editing = snapshot.get("editing") or {}
    mode = (editing.get("export") or {}).get("mode")
    stages = [(0, "prepare", "Prepare"), (1, "cut", "Cut Ranges")]
    if mode != "individual":
        stages.append((92, "combine", "Combine"))
    stages.extend([(96, "verify", "Verify"), (99, "complete", "Complete")])
    active = max((index for index, item in enumerate(stages) if item[0] <= progress), default=0)
    result = []
    for index, (_, key, title) in enumerate(stages):
        if status == "completed" or (status != "queued" and index < active):
            state, label = "completed", "Done"
        elif status == "queued" or index > active:
            state, label = "pending", "Pending"
        elif status == "failed":
            state, label = "failed", "Failed"
        elif status == "cancelled":
            state, label = "cancelled", "Cancelled"
        else:
            state, label = "running", "Active"
        result.append({"key": key, "title": title, "subtitle": label, "state": state})
    return result


def compute_pipeline_stages(
    options: dict[str, Any],
    status: str,
    progress: int,
    stage_message: str = "",
) -> list[dict[str, str]]:
    """Compute an adaptive stage tracker omitting irrelevant stages for local files / imported SRT."""
    if isinstance(options.get("manual_export"), dict):
        return _manual_pipeline_stages(options, status, progress)
    source = str(options.get("source") or "")
    is_yt = is_youtube_url(source) if source else True
    has_srt = bool(str(options.get("srt_path") or "").strip())
    mode = str(options.get("highlight_mode") or "ai")
    analysis_title = {
        "smart": "Smart Detection",
        "most_replayed": "Most Replayed",
        "hybrid": "Hybrid Analysis",
    }.get(mode, "AI Analysis")

    # Build only applicable stages for this job's workflow
    stage_defs: list[tuple[str, str]] = []
    if is_yt:
        stage_defs.append(("download", "Download"))
    if not has_srt:
        stage_defs.append(("transcription", "Transcription"))
    stage_defs.append(("analysis", analysis_title))
    stage_defs.append(("rendering", "Rendering"))
    stage_defs.append(("complete", "Complete"))

    msg_lower = stage_message.lower()
    is_waiting = (
        status == "processing"
        and any(tok in msg_lower for tok in ("waiting", "gaming mode", "thermal", "cooling", "throttl", "retrying"))
    )

    if status == "completed" or progress >= 100:
        return [{"key": k, "title": title, "subtitle": "Done", "state": "completed"} for k, title in stage_defs]

    # Map current pipeline activity onto a canonical stage key
    if status == "analysis_failed" or (mode == "smart" and progress == 40):
        active_key = "analysis"
    elif "download" in msg_lower and is_yt:
        active_key = "download"
    elif any(tok in msg_lower for tok in ("transcrib", "whisper", "speech", "audio", "initializing")) and not has_srt:
        active_key = "transcription"
    elif any(tok in msg_lower for tok in ("highlight", "scoring", "analyz", "analys", "retrying")):
        active_key = "analysis"
    elif any(tok in msg_lower for tok in ("render", "caption", "refram", "track", "thumbnail", "export", "encod")) or progress >= 48:
        active_key = "rendering"
    elif progress < 12 and is_yt:
        active_key = "download"
    elif progress < 40 and not has_srt:
        active_key = "transcription"
    elif progress < 48:
        active_key = "analysis"
    else:
        active_key = "rendering"

    keys = [k for k, _ in stage_defs]
    active_idx = keys.index(active_key) if active_key in keys else 0

    results: list[dict[str, str]] = []
    for idx, (key, title) in enumerate(stage_defs):
        if status == "queued" or (status == "processing" and progress <= 0 and idx == 0 and not msg_lower):
            state, sub = "pending", "Waiting"
        elif idx < active_idx:
            state, sub = "completed", "Done"
        elif idx == active_idx:
            if status in ("failed", "analysis_failed", "auth_required"):
                state, sub = "failed", "Auth Req." if status == "auth_required" else "Failed"
            elif status == "rate_limited":
                state, sub = "waiting", "Rate Ltd."
            elif status == "paused":
                state, sub = "waiting", "Paused"
            elif status == "cancelled":
                state, sub = "cancelled", "Cancelled"
            elif is_waiting:
                state, sub = "waiting", "Retrying" if "retrying" in msg_lower else "Paused"
            else:
                state, sub = "running", "Active"
        else:
            state, sub = "pending", "Pending"
        results.append({"key": key, "title": title, "subtitle": sub, "state": state})
    return results


class _ElidedLabel(QLabel):
    """Single-line eliding label that never expands table columns horizontally."""

    def __init__(self, text: str = "", *, objectName: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        if objectName:
            self.setObjectName(objectName)
        self._full_text = text
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._refresh_elide()

    def setText(self, text: str) -> None:
        self._full_text = text or ""
        self._refresh_elide()

    def fullText(self) -> str:
        return self._full_text

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._refresh_elide()

    def _refresh_elide(self) -> None:
        avail = max(12, self.width() - 2)
        elided = self.fontMetrics().elidedText(self._full_text, Qt.TextElideMode.ElideRight, avail)
        super().setText(elided)


class _SourceThumbnail(QWidget):
    """Compact rounded 16:9 thumbnail preview backed by the shared thumbnail cache."""

    def __init__(self, width: int = 48, height: int | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        h = height if height is not None else width
        self.setFixedSize(width, h)
        self._thumb_path = ""
        self._image = QImage()
        self._is_youtube = True

    def set_source(self, thumb_path: str, is_youtube: bool) -> None:
        if thumb_path == self._thumb_path and is_youtube == self._is_youtube and (not thumb_path or not self._image.isNull()):
            return
        self._thumb_path = thumb_path
        self._image = _cached_thumbnail(thumb_path)
        self._is_youtube = is_youtube
        self.update()

    def paintEvent(self, _event) -> None:
        t = theme_manager().tokens
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        bounds = QRectF(self.rect())
        r = 6.0
        clip = QPainterPath()
        clip.addRoundedRect(bounds, r, r)
        painter.setClipPath(clip)
        painter.fillRect(bounds, QColor(t["bg_elevated"]))
        if not self._image.isNull():
            iw, ih = self._image.width(), self._image.height()
            if iw > 0 and ih > 0:
                scale = max(bounds.width() / iw, bounds.height() / ih)
                target = QRectF(0.0, 0.0, iw * scale, ih * scale)
                target.moveCenter(bounds.center())
                painter.drawImage(target, self._image)
        else:
            icon_name = "youtube" if self._is_youtube else "film"
            icon_color = t["brand_primary"] if self._is_youtube else t["text_supporting"]
            ico_sz = max(14, min(18, min(self.width(), self.height()) - 12))
            pixmap = lucide_icon(icon_name, icon_color, ico_sz).pixmap(
                QSize(ico_sz, ico_sz), self.devicePixelRatioF()
            )
            px = (bounds.width() - pixmap.deviceIndependentSize().width()) / 2.0
            py = (bounds.height() - pixmap.deviceIndependentSize().height()) / 2.0
            painter.drawPixmap(int(px), int(py), pixmap)
        painter.setClipping(False)
        painter.setPen(QColor(t["border_subtle"]))
        painter.drawRoundedRect(bounds.adjusted(0.5, 0.5, -0.5, -0.5), r, r)


class _MetricCard(QFrame):
    """Layout-driven clickable KPI card immune to QPushButton native padding/height clipping."""

    clicked = Signal()

    def __init__(self, label_text: str, icon_name: str, color_token: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._icon_name = icon_name
        self._color_token = color_token
        self._selected = False

        self.setObjectName("queueMetricCard")
        self.setProperty("selected", "false")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumWidth(0)
        self.setMinimumHeight(82)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.setAccessibleName(f"Filter by {label_text} jobs")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(6)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        self._icon_lbl = QLabel()
        self._icon_lbl.setFixedSize(16, 16)
        self._icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._title_lbl = QLabel(label_text, objectName="queueMetricLabel")
        self._title_lbl.setMinimumWidth(0)
        head.addWidget(self._icon_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(self._title_lbl, 1, Qt.AlignmentFlag.AlignVCenter)

        self.value_label = QLabel("0", objectName="queueMetricValue")
        self.value_label.setMinimumWidth(0)
        self.value_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        lay.addLayout(head)
        lay.addWidget(self.value_label)
        self.apply_theme()

    def set_selected(self, selected: bool) -> None:
        flag = bool(selected)
        if self._selected == flag:
            return
        self._selected = flag
        self.setProperty("selected", "true" if flag else "false")
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def apply_theme(self) -> None:
        t = theme_manager().tokens
        self._icon_lbl.setPixmap(
            lucide_icon(self._icon_name, t[self._color_token], 16).pixmap(
                QSize(16, 16), self._icon_lbl.devicePixelRatioF()
            )
        )

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class QueueOverviewBar(QWidget):
    """Four equal-width interactive KPI metric cards with an inline engine & performance profile bar."""

    pause_toggled = Signal(bool)
    filter_selected = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("queueOverviewHost")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self._paused = False
        self._active_filter = "all"
        self._engine_tone = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(SPACING["sm"])

        cards_grid = QGridLayout()
        cards_grid.setContentsMargins(0, 0, 0, 0)
        cards_grid.setHorizontalSpacing(10)
        cards_grid.setVerticalSpacing(SPACING["sm"])

        self._counters: dict[str, QLabel] = {}
        self._metric_cards: dict[str, _MetricCard] = {}
        specs = (
            ("processing", "Processing", "activity", "semantic_info"),
            ("queued", "Queued", "clock", "semantic_warning"),
            ("completed", "Completed", "check-circle", "semantic_success"),
            ("failed", "Failed", "alert-circle", "semantic_danger_fg"),
        )
        for col, (key, label_text, icon_name, color_token) in enumerate(specs):
            card = _MetricCard(label_text, icon_name, color_token, parent=self)
            card.clicked.connect(lambda k=key: self._on_metric_clicked(k))
            self._counters[key] = card.value_label
            self._metric_cards[key] = card
            cards_grid.addWidget(card, 0, col)
            cards_grid.setColumnStretch(col, 1)
        root.addLayout(cards_grid)

        # Compact inline informational status row aligned with metric cards
        status_row = QHBoxLayout()
        status_row.setContentsMargins(2, 2, 2, 0)
        status_row.setSpacing(6)
        self._engine_dot = QFrame()
        self._engine_dot.setFixedSize(7, 7)
        self.engine_badge = QLabel("Engine idle", objectName="queueEngineStatus")
        self._status_sep = QLabel("·", objectName="queueEngineStatus")
        self.profile_badge = QLabel("Balanced profile", objectName="queueEngineStatus")
        status_row.addWidget(self._engine_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        status_row.addWidget(self.engine_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        status_row.addWidget(self._status_sep, 0, Qt.AlignmentFlag.AlignVCenter)
        status_row.addWidget(self.profile_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        status_row.addStretch(1)
        root.addLayout(status_row)

        # Hidden backward-compatible alias (visible Pause/Resume button lives in page header)
        self.pause_queue_button = QPushButton("Pause Queue", self)
        self.pause_queue_button.clicked.connect(self._toggle_pause)
        self.pause_queue_button.hide()

        self.apply_theme()

    def _on_metric_clicked(self, key: str) -> None:
        target = "all" if self._active_filter == key else key
        self.set_active_filter(target)
        self.filter_selected.emit(target)

    def set_active_filter(self, key: str) -> None:
        self._active_filter = key
        for k, card in self._metric_cards.items():
            card.set_selected(k == key)

    def apply_theme(self, _resolved: str = "") -> None:
        for card in self._metric_cards.values():
            card.apply_theme()
        self._sync_engine_dot()

    def _sync_engine_dot(self) -> None:
        t = theme_manager().tokens
        color = {
            "info": t["semantic_info"],
            "warning": t["semantic_warning"],
        }.get(self._engine_tone, t["text_supporting"])
        self._engine_dot.setStyleSheet(f"background-color: {color}; border: none; border-radius: 3px;")

    def _toggle_pause(self) -> None:
        self._paused = not self._paused
        self._sync_pause_button()
        self.pause_toggled.emit(self._paused)

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)
        self._sync_pause_button()

    def _sync_pause_button(self) -> None:
        self.pause_queue_button.setText("Resume Queue" if self._paused else "Pause Queue")

    def update_summary(
        self,
        projects: list[dict[str, Any]],
        *,
        engine_state: str,
        profile_name: str,
        paused: bool,
    ) -> None:
        counts = {"processing": 0, "queued": 0, "completed": 0, "failed": 0}
        for row in projects:
            st = str(row.get("status") or "")
            if st == "processing":
                counts["processing"] += 1
            elif st in ("queued", "paused"):
                counts["queued"] += 1
            elif st == "completed":
                counts["completed"] += 1
            elif st in ("failed", "analysis_failed", "rate_limited", "auth_required"):
                counts["failed"] += 1
        for key, label in self._counters.items():
            text = str(counts[key])
            if label.text() != text:
                label.setText(text)
        self._paused = paused
        self._sync_pause_button()

        state_label = "Paused" if paused and engine_state == "Idle" else engine_state
        if state_label in ("Processing", "Active"):
            self._engine_tone = "info"
            engine_txt = "Engine processing"
        elif state_label == "Waiting":
            self._engine_tone = "warning"
            engine_txt = "Engine waiting"
        elif state_label == "Paused":
            self._engine_tone = "warning"
            engine_txt = "Queue paused"
        else:
            self._engine_tone = ""
            engine_txt = "Engine idle"
        self._sync_engine_dot()
        if self.engine_badge.text() != engine_txt:
            self.engine_badge.setText(engine_txt)
        nice_profile = (profile_name or "Balanced").replace("_", " ").title()
        profile_txt = f"{nice_profile} profile"
        if self.profile_badge.text() != profile_txt:
            self.profile_badge.setText(profile_txt)


class PipelineStepperWidget(QFrame):
    """Adaptive horizontal stage tracker showing only stages relevant to the job workflow."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("pipelineStepper")
        self._last_stages: list[dict[str, str]] = []
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(6, 6, 6, 6)
        self._grid.setSpacing(6)
        self._chips: list[tuple[QFrame, QLabel, QLabel, QLabel]] = []
        for idx in range(6):
            chip = QFrame()
            chip.setMinimumWidth(0)
            chip.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
            chip_lay = QHBoxLayout(chip)
            chip_lay.setContentsMargins(8, 5, 8, 5)
            chip_lay.setSpacing(6)

            badge = QLabel()
            badge.setFixedSize(14, 14)
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)

            text_col = QVBoxLayout()
            text_col.setContentsMargins(0, 0, 0, 0)
            text_col.setSpacing(1)
            title = QLabel("Stage")
            title.setMinimumWidth(0)
            title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            sub = QLabel("Pending")
            sub.setMinimumWidth(0)
            sub.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            text_col.addWidget(title)
            text_col.addWidget(sub)

            chip_lay.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
            chip_lay.addLayout(text_col, 1)
            self._grid.addWidget(chip, 0, idx)
            self._chips.append((chip, badge, title, sub))
        self.apply_theme()

    def apply_theme(self, _resolved: str = "") -> None:
        if self._last_stages:
            self.set_stages(self._last_stages)

    def set_stages(self, stages: list[dict[str, str]]) -> None:
        self._last_stages = list(stages)
        t = theme_manager().tokens
        count = len(stages)
        for idx, (chip, badge, title, sub) in enumerate(self._chips):
            visible = idx < count
            chip.setVisible(visible)
            self._grid.setColumnStretch(idx, 1 if visible else 0)
            if not visible:
                continue
            item = stages[idx]
            state = item.get("state", "pending")
            accent, fg, bg, border_color = _stage_palette(state)
            chip.setStyleSheet(
                f"QFrame {{ background-color: {bg}; border: 1px solid {border_color}; border-radius: {RADIUS['md']}px; }}"
            )
            badge.setStyleSheet("background: transparent; border: none;")
            if state == "completed":
                badge.setPixmap(lucide_icon("check-circle", accent, 13).pixmap(QSize(13, 13), badge.devicePixelRatioF()))
            elif state == "failed":
                badge.setPixmap(lucide_icon("alert-circle", accent, 13).pixmap(QSize(13, 13), badge.devicePixelRatioF()))
            elif state == "waiting":
                badge.setPixmap(lucide_icon("clock", accent, 13).pixmap(QSize(13, 13), badge.devicePixelRatioF()))
            elif state == "running":
                badge.setPixmap(lucide_icon("play", accent, 12).pixmap(QSize(12, 12), badge.devicePixelRatioF()))
            else:
                badge.setPixmap(lucide_icon("clock", accent, 11).pixmap(QSize(11, 11), badge.devicePixelRatioF()))

            title.setText(item.get("title", ""))
            title_color = t["text_primary"] if state in ("completed", "running", "failed", "waiting") else t["text_secondary"]
            title.setStyleSheet(
                f"font-size: 11px; font-weight: 500; color: {title_color}; border: none; background: transparent;"
            )
            sub.setText(item.get("subtitle", ""))
            sub.setStyleSheet(
                f"font-size: 10px; font-weight: 400; color: {fg}; border: none; background: transparent;"
            )


class ActiveJobCard(QFrame):
    """Compact active processing panel with idle inline bar, adaptive stage tracker, and real-time telemetry."""

    new_project_requested = Signal()

    def __init__(self, on_cancel, on_pause=None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("queueIdlePanel")
        self._started_at: float | None = None
        self._active_stage_eta: float | None = None
        self._stage_has_reliable_progress: bool = False
        self._progress_value: int = 0
        self._status: str = "idle"
        self._stage_mode: str = "generic"
        self._stage_pct_text: str = ""
        self._options: dict[str, Any] = {}
        self._stage_message: str = ""
        self._active_encoder: str = ""
        self._tick = QTimer(self)
        self._tick.setInterval(1000)
        self._tick.timeout.connect(self._refresh_timing)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(0)

        self.stack = QStackedWidget()
        self.stack.setObjectName("queueStack")
        root.addWidget(self.stack)

        # Page 0: Single-surface Compact Idle Bar (no nested rectangular backgrounds)
        idle_widget = QWidget(objectName="queueTransparent")
        idle_lay = QHBoxLayout(idle_widget)
        idle_lay.setContentsMargins(0, 0, 0, 0)
        idle_lay.setSpacing(12)
        self._idle_icon = QLabel()
        self._idle_icon.setFixedSize(32, 32)
        self._idle_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        idle_copy = QVBoxLayout()
        idle_copy.setContentsMargins(0, 0, 0, 0)
        idle_copy.setSpacing(2)
        idle_title = QLabel("No active jobs", objectName="cardTitle")
        idle_sub = QLabel("Start a new project to begin processing.", objectName="muted")
        idle_sub.setMinimumWidth(0)
        idle_sub.setWordWrap(True)
        idle_copy.addWidget(idle_title)
        idle_copy.addWidget(idle_sub)
        idle_lay.addWidget(self._idle_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        idle_lay.addLayout(idle_copy, 1)
        idle_lay.setAlignment(idle_copy, Qt.AlignmentFlag.AlignVCenter)
        self.stack.addWidget(idle_widget)

        # Page 1: Active Job Panel
        active_widget = QWidget(objectName="queueTransparent")
        active_lay = QVBoxLayout(active_widget)
        active_lay.setContentsMargins(0, 0, 0, 0)
        active_lay.setSpacing(10)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(12)
        self.thumbnail = _SourceThumbnail(64, 38)
        header.addWidget(self.thumbnail, 0, Qt.AlignmentFlag.AlignVCenter)

        meta_col = QVBoxLayout()
        meta_col.setContentsMargins(0, 0, 0, 0)
        meta_col.setSpacing(3)
        title_line = QHBoxLayout()
        title_line.setContentsMargins(0, 0, 0, 0)
        title_line.setSpacing(8)
        self.title_label = _ElidedLabel("Active Project", objectName="cardTitle")
        self.source_pill = SourceBadge("YouTube", compact=True, parent=self)
        self.overall_pill = QLabel("0% overall", objectName="queueOverallPill")
        self.overall_pill.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        title_line.addWidget(self.title_label, 1)
        title_line.addWidget(self.source_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        title_line.addWidget(self.overall_pill, 0, Qt.AlignmentFlag.AlignVCenter)

        self.media_label = _ElidedLabel("Waiting for stage updates", objectName="muted")
        meta_col.addLayout(title_line)
        meta_col.addWidget(self.media_label)
        header.addLayout(meta_col, 1)

        header_actions = QHBoxLayout()
        header_actions.setContentsMargins(0, 0, 0, 0)
        header_actions.setSpacing(8)
        self.busy_spinner = BusySpinner()
        self.busy_spinner.hide()
        self.pause_button = make_button("Pause Download", variant="secondary", icon_name="pause", icon_size=14, parent=self)
        self.pause_button.setEnabled(False)
        self.pause_button.setVisible(False)
        if on_pause is not None:
            self.pause_button.clicked.connect(on_pause)
        self.cancel_button = make_button("Cancel Job", variant="destructive", icon_name="x", icon_size=14, parent=self)
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(on_cancel)
        header_actions.addWidget(self.busy_spinner, 0, Qt.AlignmentFlag.AlignVCenter)
        header_actions.addWidget(self.pause_button, 0, Qt.AlignmentFlag.AlignVCenter)
        header_actions.addWidget(self.cancel_button, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addLayout(header_actions)
        active_lay.addLayout(header)

        self.stepper = PipelineStepperWidget()
        active_lay.addWidget(self.stepper)

        self.stage_box = QFrame(objectName="queueStageBox")
        self.stage_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        stage_lay = QVBoxLayout(self.stage_box)
        stage_lay.setContentsMargins(12, 8, 12, 8)
        stage_lay.setSpacing(6)

        self.processing_status_row = QWidget(objectName="queueTransparent")
        status_row_lay = QHBoxLayout(self.processing_status_row)
        status_row_lay.setContentsMargins(0, 0, 0, 0)
        status_row_lay.setSpacing(8)
        self.queue_status = QLabel("Idle", objectName="transferStatus")
        self.queue_status.setWordWrap(True)
        self.queue_status.setTextFormat(Qt.TextFormat.PlainText)
        self.queue_status.setMinimumWidth(0)
        self.stage_detail_label = QLabel("", objectName="muted")
        self.stage_detail_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.stage_detail_label.hide()
        status_row_lay.addWidget(self.queue_status, 1)
        status_row_lay.addWidget(self.stage_detail_label, 0)
        stage_lay.addWidget(self.processing_status_row)

        self.processing_progress_row = QWidget(objectName="queueTransparent")
        progress_row_lay = QHBoxLayout(self.processing_progress_row)
        progress_row_lay.setContentsMargins(0, 0, 0, 0)
        progress_row_lay.setSpacing(10)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setFixedHeight(6)
        self.progress_bar.setAccessibleName("Project progress")
        self.progress_text = QLabel("0%", objectName="transferPercentCompact")
        progress_row_lay.addWidget(self.progress_bar, 1)
        progress_row_lay.addWidget(self.progress_text)
        stage_lay.addWidget(self.processing_progress_row)

        self.download_view = DownloadView(embedded=True)
        self.download_view.cancel_button.clicked.connect(on_cancel)
        self.download_view.hide()
        stage_lay.addWidget(self.download_view)

        self.speech_progress = SpeechProgressView(embedded=True)
        self.speech_progress.cancel_button.clicked.connect(on_cancel)
        self.speech_progress.hide()
        stage_lay.addWidget(self.speech_progress)

        active_lay.addWidget(self.stage_box)

        self._footer_widget = QWidget(objectName="queueTransparent")
        footer = QHBoxLayout(self._footer_widget)
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(14)
        self.elapsed_label = QLabel("Elapsed: 00:00", objectName="muted")
        self.eta_label = QLabel("ETA: —", objectName="muted")
        self.context_label = QLabel("", objectName="muted")
        footer.addWidget(self.elapsed_label)
        footer.addWidget(self.eta_label)
        footer.addWidget(self.context_label)
        footer.addStretch(1)
        active_lay.addWidget(self._footer_widget)

        # Hidden backward-compatible attribute (profile is shown once in QueueOverviewBar)
        self.profile_label = QLabel("", self)
        self.profile_label.hide()

        self.stack.addWidget(active_widget)
        self.apply_theme()
        self._set_active_page(False)

    def set_stage_mode(self, mode: str) -> None:
        self._stage_mode = mode
        labels = {
            "download": "Cancel Download",
            "speech": "Cancel Transcription",
            "generic": "Cancel Job",
        }
        self.cancel_button.setText(labels.get(mode, "Cancel Job"))
        can_pause = mode == "download" and self._status == "processing"
        self.pause_button.setVisible(mode == "download")
        self.pause_button.setEnabled(can_pause)
        # Hide generic footer during Download / Transcription since both panels display Elapsed + Time Remaining.
        self._footer_widget.setVisible(mode not in {"download", "speech"})
        if mode == "download":
            self.download_view.set_elapsed(self.elapsed_seconds())

    def apply_theme(self, _resolved: str = "") -> None:
        t = theme_manager().tokens
        self._idle_icon.setStyleSheet(
            f"background: {t['bg_elevated']}; border: none; border-radius: 8px;"
        )
        self._idle_icon.setPixmap(lucide_icon("clock", t["text_supporting"], 16).pixmap(QSize(16, 16)))
        sync_button_icon(self.pause_button, "pause", "secondary", 14)
        sync_button_icon(self.cancel_button, "x", "destructive", 14)
        self.source_pill.apply_theme(_resolved)
        self.stepper.apply_theme(_resolved)
        self.download_view.apply_theme(_resolved)
        self.speech_progress.apply_theme(_resolved)
        self.thumbnail.update()

    def set_stage_telemetry(self, *, eta_seconds: float | None, reliable: bool) -> None:
        self._stage_has_reliable_progress = bool(reliable)
        self._active_stage_eta = eta_seconds if (eta_seconds is not None and eta_seconds >= 0) else None
        self._refresh_timing()

    def elapsed_seconds(self) -> float | None:
        if self._started_at is None:
            return None
        return max(0.0, time.monotonic() - self._started_at)

    def _set_active_page(self, active: bool) -> None:
        idx = 1 if active else 0
        self.setObjectName("queueActivePanel" if active else "queueIdlePanel")
        self.style().unpolish(self)
        self.style().polish(self)
        self.stack.setCurrentIndex(idx)
        for i in (0, 1):
            w = self.stack.widget(i)
            if w is None:
                continue
            if i == idx:
                w.setSizePolicy(
                    QSizePolicy.Policy.Expanding,
                    QSizePolicy.Policy.Preferred if active else QSizePolicy.Policy.Fixed,
                )
            else:
                w.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        if active:
            self.stack.setMaximumHeight(16777215)
            self.setMinimumHeight(0)
            self.setMaximumHeight(16777215)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        else:
            idle_h = max(36, self.stack.widget(0).sizeHint().height())
            self.stack.setMaximumHeight(idle_h)
            total_h = max(64, min(80, idle_h + 28))
            self.setMinimumHeight(total_h)
            self.setMaximumHeight(total_h)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.stack.updateGeometry()
        self.updateGeometry()

    def _refresh_media_line(self) -> None:
        parts = [project_media_summary({"source": self._options.get("source"), "options": self._options})]
        provider_txt = _provider_summary_from_options(self._options)
        if provider_txt:
            parts.append(provider_txt)
        if self._active_encoder:
            parts.append(self._active_encoder)
        self.media_label.setText(" · ".join(p for p in parts if p))

    def start_job(
        self,
        project: dict[str, Any] | None,
        *,
        options_dict: dict[str, Any],
        profile_name: str,
        initial_progress: int = 0,
        status_message: str = "Starting pipeline",
        thumb_path: str = "",
    ) -> None:
        self._started_at = time.monotonic()
        self._active_stage_eta = None
        self._stage_has_reliable_progress = False
        self._progress_value = max(0, min(100, int(initial_progress)))
        self._status = "processing"
        self._stage_pct_text = ""
        self._options = dict(options_dict)
        self._stage_message = status_message
        self._active_encoder = ""

        title = project_display_name(project) if project else (options_dict.get("project_name") or "Active Project")
        source = str(options_dict.get("source") or (project or {}).get("source") or "")
        is_yt = is_youtube_url(source) if source else True
        self.thumbnail.set_source(thumb_path, is_yt)
        self.title_label.setText(title)
        self.title_label.setToolTip(title)
        self.source_pill.set_source_kind(
            "Manual Clipping" if options_dict.get("manual_export") else ("YouTube" if is_yt else "Local File")
        )
        self.overall_pill.setText(f"{self._progress_value}% overall")
        self._refresh_media_line()
        self.queue_status.setText(status_message)
        self.stage_detail_label.hide()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(self._progress_value)
        self.progress_text.setText(f"{self._progress_value}%")
        self.download_view.set_elapsed(0.0)
        self.context_label.setText("")
        self.pause_button.setEnabled(self._stage_mode == "download")
        self.cancel_button.setEnabled(True)
        self.busy_spinner.hide()
        self.stepper.set_stages(compute_pipeline_stages(self._options, "processing", self._progress_value, status_message))
        self._refresh_timing()
        self._tick.start()
        self._set_active_page(True)

    def sync_overall_progress(self, overall_pct: int, operation: str = "", stage_pct: str = "") -> None:
        """Synchronize overall job progress and stage-level chip detail from shared job state."""
        if self._status != "processing":
            return
        clamped = max(self._progress_value, max(0, min(100, int(overall_pct))))
        self._progress_value = clamped
        if stage_pct != self._stage_pct_text:
            self._stage_pct_text = stage_pct
        if operation:
            self._stage_message = operation
        overall_txt = f"{clamped}% overall"
        if self.overall_pill.text() != overall_txt:
            self.overall_pill.setText(overall_txt)
        if self.progress_bar.maximum() == 100 and self.progress_bar.value() != clamped:
            self.progress_bar.setValue(clamped)
        pct_txt = f"{clamped}%"
        if self.progress_bar.maximum() == 100 and self.progress_text.text() != pct_txt:
            self.progress_text.setText(pct_txt)
        stages = compute_pipeline_stages(self._options, "processing", clamped, self._stage_message)
        if stage_pct:
            for item in stages:
                if item.get("state") == "running":
                    item["subtitle"] = stage_pct
        self.stepper.set_stages(stages)

    def ensure_active_visible(self) -> None:
        if self.stack.currentIndex() != 1:
            self._set_active_page(True)

    def set_retry_status(self, message: str) -> None:
        """Surface real automatic AI retry attempts without marking the job as failed."""
        if self._status != "processing":
            return
        self.ensure_active_visible()
        clean = redact(message)
        m = _RETRY_ATTEMPT_RE.search(clean)
        if m:
            label = f"Retrying analysis · {m.group(1)}/{m.group(2)}"
        else:
            label = clean.rpartition("\n")[2].strip() or "Retrying analysis…"
        provider_txt = _provider_summary_from_options(self._options)
        self._stage_message = label
        self.queue_status.setText(label)
        if provider_txt:
            self.stage_detail_label.setText(provider_txt)
            self.stage_detail_label.show()
        self.busy_spinner.show()
        self.progress_bar.setRange(0, 0)
        self.progress_text.setText("—")
        self.stepper.set_stages(
            compute_pipeline_stages(self._options, "processing", self._progress_value, label)
        )

    def update_stage(self, progress: int, message: str) -> None:
        self.ensure_active_visible()
        clean = redact(message).partition("\n")[0].strip()

        enc_match = _RENDER_ENC_RE.search(clean)
        if enc_match:
            self._active_encoder = enc_match.group(1).strip().rstrip(".")
            self._refresh_media_line()
            self.context_label.setText(f"Encoder: {self._active_encoder}")

        if progress:
            self._progress_value = max(self._progress_value, max(0, min(100, int(progress))))
            if self.progress_bar.maximum() == 0:
                self.progress_bar.setRange(0, 100)
                self.busy_spinner.hide()
            if self.progress_bar.value() != self._progress_value:
                self.progress_bar.setValue(self._progress_value)
            pct = f"{self._progress_value}%"
            if self.progress_text.text() != pct:
                self.progress_text.setText(pct)
            overall_txt = f"{self._progress_value}% overall"
            if self.overall_pill.text() != overall_txt:
                self.overall_pill.setText(overall_txt)

        clip_match = _RENDER_CLIP_RE.search(clean)
        if clip_match:
            cur_clip, total_clips, clip_pct = clip_match.group(1), clip_match.group(2), clip_match.group(3)
            detail_parts = [f"Clip {cur_clip}/{total_clips}"]
            if clip_pct is not None:
                detail_parts.append(f"{clip_pct}% encoded")
            if self._active_encoder:
                detail_parts.append(self._active_encoder)
            self.stage_detail_label.setText(" · ".join(detail_parts))
            self.stage_detail_label.show()
        elif "retrying" not in clean.lower():
            provider_txt = _provider_summary_from_options(self._options)
            if any(tok in clean.lower() for tok in ("analyz", "analys", "highlight")) and provider_txt:
                self.stage_detail_label.setText(provider_txt)
                self.stage_detail_label.show()
            else:
                self.stage_detail_label.hide()

        self._stage_message = clean
        if self.queue_status.text() != clean:
            self.queue_status.setText(clean)
        self.stepper.set_stages(
            compute_pipeline_stages(self._options, "processing", self._progress_value, self._stage_message)
        )
        self._refresh_timing()

    def mark_finished(self, status: str, summary: str) -> None:
        self.busy_spinner.hide()
        self._tick.stop()
        self._status = status
        if status == "completed":
            self._progress_value = 100
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(100)
            self.progress_text.setText("100%")
            self.overall_pill.setText("100% overall")
        else:
            self.progress_bar.setRange(0, 100)
        self.pause_button.setEnabled(False)
        self.pause_button.setVisible(False)
        self.cancel_button.setEnabled(False)
        self.cancel_button.setToolTip("")
        self.stage_detail_label.hide()
        self.queue_status.setText(summary)
        self.stepper.set_stages(
            compute_pipeline_stages(self._options, status, self._progress_value, summary)
        )
        self.eta_label.setText("ETA: —")

    def show_idle(self) -> None:
        self.busy_spinner.hide()
        self._tick.stop()
        self._status = "idle"
        self._started_at = None
        self._active_encoder = ""
        self.pause_button.setEnabled(False)
        self.pause_button.setVisible(False)
        self.cancel_button.setEnabled(False)
        self.cancel_button.setToolTip("")
        self.stage_detail_label.hide()
        self.progress_bar.setRange(0, 100)
        self._set_active_page(False)

    def _refresh_timing(self) -> None:
        if self._started_at is None:
            self.elapsed_label.setText("Elapsed: 00:00")
            self.eta_label.setText("ETA: —")
            return
        elapsed = time.monotonic() - self._started_at
        self.elapsed_label.setText(f"Elapsed: {format_elapsed(elapsed)}")
        in_speech = not self.speech_progress.isHidden()
        in_download = not self.download_view.isHidden()
        if in_download:
            self.download_view.set_elapsed(elapsed)
        if (in_speech or in_download) and not self._stage_has_reliable_progress:
            self.eta_label.setText("ETA: —")
            return
        if in_speech and self._active_stage_eta is not None:
            clip_count = max(1, int(self._options.get("clip_count") or 3))
            post_est = 12.0 + clip_count * 12.0
            self.eta_label.setText(f"ETA: ~{format_elapsed(self._active_stage_eta + post_est)}")
            return
        if in_download and self._active_stage_eta is not None:
            self.eta_label.setText(f"ETA: {format_elapsed(self._active_stage_eta)}")
            return
        eta = estimate_eta_text(self._started_at, self._progress_value, status=self._status)
        self.eta_label.setText(f"ETA: {eta}")


class JobDetailsDialog(QDialog):
    """Modal inspector showing project configuration, pipeline stage state, and full error details."""

    def __init__(self, project: dict[str, Any], clips_count: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Job Details — {project_display_name(project)}")
        self.resize(560, 440)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)

        options = parse_project_options(project)
        src_type, src_detail = project_source_info(project)
        status = str(project.get("status") or "queued")
        label, _tone = _status_chip_style(status)
        t = theme_manager().tokens

        head = QLabel(project_display_name(project), objectName="sectionHeading")
        head.setWordWrap(True)
        layout.addWidget(head)

        provider_txt = _provider_summary_from_options(options) or "Not required"
        meta = QLabel(
            f"Status: {label} ({int(project.get('progress') or 0)}%)  ·  Source: {src_type}\n"
            f"Media: {project_media_summary(project)}  ·  Generated Clips: {clips_count}\n"
            f"Created: {format_timestamp_short(project.get('created_at'))}  ·  Updated: {format_timestamp_short(project.get('updated_at'))}\n"
            f"AI Provider: {provider_txt}"
        )
        meta.setWordWrap(True)
        meta.setObjectName("muted")
        layout.addWidget(meta)

        if src_detail:
            src_box = QLabel(f"Source reference: {src_detail}")
            src_box.setWordWrap(True)
            src_box.setStyleSheet(
                f"background-color: {t['bg_elevated']}; border: 1px solid {t['border_subtle']}; border-radius: 8px; "
                f"padding: 8px 10px; font-size: 12px; color: {t['text_primary']};"
            )
            layout.addWidget(src_box)

        stepper = PipelineStepperWidget()
        stepper.set_stages(
            compute_pipeline_stages(options, status, int(project.get("progress") or 0), str(project.get("stage") or ""))
        )
        layout.addWidget(stepper)

        dl_state = parse_download_state(project)
        if dl_state is not None:
            dl_parts = [f"Download status: {dl_state.status}"]
            if dl_state.downloaded_bytes > 0:
                dl_parts.append(f"Preserved data: {format_preserved_bytes(dl_state.downloaded_bytes)}")
            rem = dl_state.remaining_cooldown()
            if rem > 0:
                dl_parts.append(f"Retry available in: {format_cooldown(rem)}")
            if dl_state.auth_instructions:
                dl_parts.append(dl_state.auth_instructions)
            dl_box = QLabel("\n".join(dl_parts))
            dl_box.setWordWrap(True)
            dl_box.setStyleSheet(
                f"background-color: {t['bg_elevated']}; border: 1px solid {t['border_subtle']}; border-radius: 8px; "
                f"padding: 8px 10px; font-size: 12px; color: {t['text_primary']};"
            )
            layout.addWidget(dl_box)

        err = redact(str(project.get("error") or "")).strip()
        if err:
            err_title = QLabel("Failure Details")
            err_title.setStyleSheet(f"font-size: 12px; font-weight: 500; color: {t['semantic_danger_fg']};")
            layout.addWidget(err_title)
            err_box = QPlainTextEdit()
            err_box.setReadOnly(True)
            err_box.setPlainText(err)
            err_box.setMaximumHeight(160)
            layout.addWidget(err_box)

        layout.addStretch()
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        if err:
            copy_btn = make_button("Copy Diagnostics", variant="secondary", icon_name="copy", icon_size=14, parent=self)
            copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(err))
            btn_row.addWidget(copy_btn)
        btn_row.addStretch()
        close_btn = make_button("Close", variant="primary", parent=self)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)


class ErrorDetailsDialog(QDialog):
    """Actionable failure dialog with concise headline, expandable technical diagnostics, Copy, and Retry."""

    def __init__(
        self,
        title: str,
        message: str,
        *,
        allow_retry: bool = False,
        allow_dependencies: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(520)
        self.chosen_action = "close"

        redacted = redact(message).strip()
        summary, sep, details = redacted.partition("\n\nTechnical details:\n")
        if not sep and "\n" in redacted:
            summary, _, details = redacted.partition("\n")
        self._full_diagnostics = redacted

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)

        headline = QLabel(summary.strip() or "Processing failed.")
        headline.setWordWrap(True)
        headline.setStyleSheet("font-size: 14px; font-weight: 500;")
        layout.addWidget(headline)

        self.details_view = QPlainTextEdit()
        self.details_view.setReadOnly(True)
        self.details_view.setPlainText(details.strip() or redacted)
        self.details_view.setMinimumHeight(140)
        self.details_view.setVisible(False)

        self.toggle_btn = make_button(
            "Show Technical Details", variant="subtle", icon_name="chevron-right", icon_size=14, parent=self,
        )
        self.toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_btn.clicked.connect(self._toggle_details)
        layout.addWidget(self.toggle_btn, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.details_view)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        copy_btn = make_button("Copy Diagnostics", variant="secondary", icon_name="copy", icon_size=14, parent=self)
        copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        copy_btn.clicked.connect(self._copy)
        actions.addWidget(copy_btn)

        if allow_dependencies:
            dep_btn = make_button("Open Dependency Manager", variant="secondary", icon_name="package", icon_size=14, parent=self)
            dep_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            dep_btn.clicked.connect(lambda: self._finish("dependencies"))
            actions.addWidget(dep_btn)

        actions.addStretch()

        if allow_retry:
            retry_btn = make_button("Retry", variant="primary", icon_name="refresh-cw", icon_size=14, parent=self)
            retry_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            retry_btn.clicked.connect(lambda: self._finish("retry"))
            actions.addWidget(retry_btn)

        close_btn = make_button("Close", variant="secondary" if allow_retry else "primary", parent=self)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.accept)
        actions.addWidget(close_btn)
        layout.addLayout(actions)

    def _toggle_details(self) -> None:
        showing = not self.details_view.isVisible()
        self.details_view.setVisible(showing)
        self.toggle_btn.setText("Hide Technical Details" if showing else "Show Technical Details")
        sync_button_icon(self.toggle_btn, "chevron-down" if showing else "chevron-right", "subtle", 14)
        self.adjustSize()

    def _copy(self) -> None:
        QApplication.clipboard().setText(self._full_diagnostics)

    def _finish(self, action: str) -> None:
        self.chosen_action = action
        self.accept()


class JobCompletedDialog(QDialog):
    """Non-disruptive completion notification with direct navigation to Generated Clips."""

    view_clips_requested = Signal(str)

    def __init__(
        self,
        project_id: str,
        project_title: str,
        clip_count: int,
        combined_duration: float,
        processing_seconds: float | None = None,
        parent: QWidget | None = None,
        *,
        requested_count: int | None = None,
    ) -> None:
        super().__init__(parent)
        self.project_id = project_id
        self.setWindowTitle("Clips Ready — AutoClip Studio")
        self.setMinimumWidth(420)
        self.setModal(False)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        t = theme_manager().tokens

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(14)

        top = QHBoxLayout()
        top.setSpacing(12)
        icon_badge = QLabel()
        icon_badge.setFixedSize(40, 40)
        icon_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_badge.setStyleSheet(
            f"background-color: {t['semantic_success_bg']}; border: 1px solid {t['semantic_success_border']}; border-radius: 20px;"
        )
        icon_badge.setPixmap(lucide_icon("check", t["semantic_success"], 20).pixmap(QSize(20, 20)))
        top.addWidget(icon_badge, 0, Qt.AlignmentFlag.AlignTop)

        head_col = QVBoxLayout()
        head_col.setSpacing(3)
        heading = QLabel("Clips ready", objectName="sectionHeading")
        title_lbl = QLabel(project_title or "Completed Project", objectName="cardTitle")
        title_lbl.setWordWrap(True)
        head_col.addWidget(heading)
        head_col.addWidget(title_lbl)
        top.addLayout(head_col, 1)
        layout.addLayout(top)

        stats_card = QFrame(objectName="queueStageBox")
        stats_lay = QGridLayout(stats_card)
        stats_lay.setContentsMargins(14, 10, 14, 10)
        stats_lay.setHorizontalSpacing(16)
        stats_lay.setVerticalSpacing(2)
        metrics: list[tuple[str, str]] = [
            ("Generated clips", f"{clip_count} clip{'s' if clip_count != 1 else ''}"),
            ("Combined length", _format_mmss(combined_duration) or "0:00"),
        ]
        if processing_seconds is not None and processing_seconds >= 0.5:
            metrics.append(("Processing time", format_elapsed(processing_seconds)))
        for col, (lbl_text, val_text) in enumerate(metrics):
            lbl = QLabel(lbl_text, objectName="queueMetricLabel")
            val = QLabel(val_text, objectName="summaryValue")
            stats_lay.addWidget(lbl, 0, col)
            stats_lay.addWidget(val, 1, col)
            stats_lay.setColumnStretch(col, 1)
        layout.addWidget(stats_card)

        if requested_count is not None and clip_count < requested_count:
            notice = QLabel(
                f"Smart Detection found {clip_count} suitable moments out of {requested_count} requested.",
                objectName="muted",
            )
            notice.setWordWrap(True)
            layout.addWidget(notice)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.stay_btn = QPushButton("Stay on Queue", objectName="subtle")
        self.stay_btn.clicked.connect(self.reject)
        self.view_btn = QPushButton("View Generated Clips", objectName="primary")
        self.view_btn.setDefault(True)
        self.view_btn.setIcon(lucide_icon("film", t["text_on_brand"], 15))
        self.view_btn.clicked.connect(self._open_clips)
        buttons.addStretch(1)
        buttons.addWidget(self.stay_btn)
        buttons.addWidget(self.view_btn)
        layout.addLayout(buttons)

    def _open_clips(self) -> None:
        self.view_clips_requested.emit(self.project_id)
        self.accept()


class JobRowCard(QFrame):
    """Compact ~64px Jira-inspired table row with in-place updates and lazy-rendered expandable details."""

    clicked = Signal(str)
    action_triggered = Signal(str, str)  # action_name, project_id
    expanded_changed = Signal(str, bool)

    def __init__(
        self,
        project: dict[str, Any],
        *,
        thumb_path: str = "",
        clip_count: int = 0,
        can_move_up: bool = False,
        can_move_down: bool = False,
        selected: bool = False,
        expanded: bool = False,
        log_provider: Callable[[dict[str, Any]], list[str]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.project: dict[str, Any] = project
        self.project_id = str(project["id"])
        self._clip_count = clip_count
        self._can_move_up = can_move_up
        self._can_move_down = can_move_down
        self._status = str(project.get("status") or "queued")
        self._dl_state = parse_download_state(project)
        self._cancel_enabled = True
        self._cancel_text: str | None = None
        self._cancel_tooltip = ""
        self._expanded = False
        self._log_provider = log_provider
        self._detail_widget: QFrame | None = None
        self._primary_action_key: str = ""
        self._primary_action_variant: str = "secondary"

        self.setObjectName("queueRowCard")
        self.setProperty("selected", "true" if selected else "false")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumHeight(60)
        self.setMinimumWidth(0)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(16, 8, 16, 8)
        self._root.setSpacing(8)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)

        # Col 0: Project (chevron + 48x30 thumb + elided title & source) — absorbs remaining space
        proj_col = QHBoxLayout()
        proj_col.setContentsMargins(0, 0, 0, 0)
        proj_col.setSpacing(8)
        self._expand_btn = QPushButton(objectName="queueExpandBtn")
        self._expand_btn.setFixedSize(22, 22)
        self._expand_btn.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._expand_btn.setToolTip("Expand job details")
        self._expand_btn.setAccessibleName("Toggle job details")
        self._expand_btn.clicked.connect(lambda: self.set_expanded(not self._expanded))
        self._thumb = _SourceThumbnail(48, 30)
        info_col = QVBoxLayout()
        info_col.setContentsMargins(0, 0, 0, 0)
        info_col.setSpacing(2)
        self._title_lbl = _ElidedLabel("", objectName="queueRowTitle")
        src_row = QHBoxLayout()
        src_row.setContentsMargins(0, 0, 0, 0)
        src_row.setSpacing(6)
        self._source_badge = SourceBadge("YouTube", compact=True, parent=self)
        self._preserved_lbl = _ElidedLabel("", objectName="helperText")
        self._preserved_lbl.hide()
        src_row.addWidget(self._source_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        src_row.addWidget(self._preserved_lbl, 1, Qt.AlignmentFlag.AlignVCenter)
        self._source_lbl = self._source_badge
        info_col.addWidget(self._title_lbl)
        info_col.addLayout(src_row)
        proj_col.addWidget(self._expand_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        proj_col.addWidget(self._thumb, 0, Qt.AlignmentFlag.AlignVCenter)
        proj_col.addLayout(info_col, 1)
        proj_host = self._proj_host = QWidget()
        proj_host.setMinimumWidth(0)
        proj_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        proj_host.setLayout(proj_col)
        proj_host.setStyleSheet("background: transparent;")
        row.addWidget(proj_host, 1)

        # Col 1: Status
        status_host = self._status_host = QWidget()
        status_host.setFixedWidth(_COL_STATUS_W)
        status_host.setStyleSheet("background: transparent;")
        status_lay = QHBoxLayout(status_host)
        status_lay.setContentsMargins(0, 0, 0, 0)
        self._status_pill = QLabel("", objectName="statusChip")
        status_lay.addWidget(self._status_pill, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        status_lay.addStretch(1)
        row.addWidget(status_host, 0)

        # Col 2: Progress
        prog_host = self._prog_host = QWidget()
        prog_host.setFixedWidth(_COL_PROGRESS_W)
        prog_host.setStyleSheet("background: transparent;")
        prog_lay = QVBoxLayout(prog_host)
        prog_lay.setContentsMargins(0, 0, 0, 0)
        prog_lay.setSpacing(3)
        self._progress_lbl = _ElidedLabel("", objectName="muted")
        self._mini_bar = QProgressBar(objectName="queueMiniProgress")
        self._mini_bar.setRange(0, 100)
        self._mini_bar.setTextVisible(False)
        self._mini_bar.hide()
        prog_lay.addStretch(1)
        prog_lay.addWidget(self._progress_lbl)
        prog_lay.addWidget(self._mini_bar)
        prog_lay.addStretch(1)
        row.addWidget(prog_host, 0)

        # Col 3: Output
        out_host = self._out_host = QWidget()
        out_host.setFixedWidth(_COL_OUTPUT_W)
        out_host.setStyleSheet("background: transparent;")
        out_lay = QVBoxLayout(out_host)
        out_lay.setContentsMargins(0, 0, 0, 0)
        out_lay.setSpacing(1)
        self._output_top = _ElidedLabel("", objectName="muted")
        self._output_sub = _ElidedLabel("", objectName="helperText")
        out_lay.addStretch(1)
        out_lay.addWidget(self._output_top)
        out_lay.addWidget(self._output_sub)
        out_lay.addStretch(1)
        row.addWidget(out_host, 0)

        # Col 4: Updated
        updated_host = self._updated_host = QWidget()
        updated_host.setFixedWidth(_COL_UPDATED_W)
        updated_host.setStyleSheet("background: transparent;")
        updated_lay = QVBoxLayout(updated_host)
        updated_lay.setContentsMargins(0, 0, 0, 0)
        updated_lay.setSpacing(1)
        self._updated_date_lbl = _ElidedLabel("", objectName="muted")
        self._updated_time_lbl = _ElidedLabel("", objectName="helperText")
        updated_lay.addStretch(1)
        updated_lay.addWidget(self._updated_date_lbl)
        updated_lay.addWidget(self._updated_time_lbl)
        updated_lay.addStretch(1)
        row.addWidget(updated_host, 0)

        # Col 5: Actions
        act_host = self._act_host = QWidget()
        act_host.setFixedWidth(_COL_ACTIONS_W)
        act_host.setStyleSheet("background: transparent;")
        act_lay = QHBoxLayout(act_host)
        act_lay.setContentsMargins(0, 0, 0, 0)
        act_lay.setSpacing(6)
        act_lay.addStretch(1)
        self.primary_action_btn: QPushButton | None = QPushButton(objectName="queueRowAction")
        self.primary_action_btn.setProperty("role", "secondary")
        self.primary_action_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.primary_action_btn.setFixedHeight(28)
        self.primary_action_btn.clicked.connect(self._emit_primary_action)
        self._menu_btn = QPushButton(objectName="queueMenuBtn")
        self._menu_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._menu_btn.setFixedSize(28, 28)
        self._menu_btn.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._menu_btn.setToolTip("More job actions")
        self._menu_btn.setAccessibleName("More job actions")
        self._menu_btn.clicked.connect(self._open_context_menu_from_button)
        act_lay.addWidget(self.primary_action_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        act_lay.addWidget(self._menu_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(act_host, 0)

        self._root.addLayout(row)

        # Inline recovery banner for paused / rate-limited / auth-required states
        self._recovery_banner_lbl = QLabel(objectName="queueRecoveryBanner")
        self._recovery_banner_lbl.setMinimumWidth(0)
        self._recovery_banner_lbl.setWordWrap(True)
        self._recovery_banner_lbl.hide()
        self._root.addWidget(self._recovery_banner_lbl)

        self.update_data(
            project,
            thumb_path=thumb_path,
            clip_count=clip_count,
            can_move_up=can_move_up,
            can_move_down=can_move_down,
            selected=selected,
        )
        self.apply_theme()
        if expanded and self._is_expandable():
            self.set_expanded(True, emit=False)

    def _is_expandable(self) -> bool:
        return self._status != "processing"

    @staticmethod
    def _compact_stage_label(stage_txt: str, progress: int) -> str:
        clean = (stage_txt or "").strip()
        low = clean.lower()
        if not clean or clean in {"Starting", "Starting pipeline"}:
            return "Preparing" if progress < 3 else ("Downloading" if progress < 12 else "Processing")
        if "download" in low and "finaliz" not in low and "prepar" not in low:
            return "Downloading"
        if "finaliz" in low or "merg" in low:
            return "Finalizing"
        if "prepar" in low:
            return "Preparing"
        if "initializ" in low:
            return "Loading model"
        if "transcrib" in low or "speech" in low or "subtitle" in low or "srt" in low:
            return "Transcribing"
        if "highlight" in low or "analy" in low or "detection" in low or "retrying" in low:
            return "Analyzing"
        m = _RENDER_CLIP_RE.search(clean)
        if m:
            return f"Rendering {m.group(1)}/{m.group(2)}"
        if "render" in low or "encod" in low:
            return "Rendering"
        return clean

    def update_live_progress(self, progress: int, stage: str, stage_tooltip: str = "") -> None:
        """Incrementally update active row progress without full table rebuild or layout shifts."""
        if self._status != "processing":
            return
        safe_pct = max(0, min(100, int(progress)))
        clean_stage = (stage or "").strip()
        self.project["progress"] = safe_pct
        if clean_stage:
            self.project["stage"] = clean_stage
        short_stage = self._compact_stage_label(clean_stage, safe_pct)
        text = f"{safe_pct}% · {short_stage}"
        if self._progress_lbl.text() != text:
            self._progress_lbl.setText(text)
        tip = stage_tooltip or (f"Overall job progress: {safe_pct}%\nStage: {clean_stage}" if clean_stage else f"{safe_pct}%")
        if self._progress_lbl.toolTip() != tip:
            self._progress_lbl.setToolTip(tip)
        if self._mini_bar.value() != safe_pct:
            self._mini_bar.setValue(safe_pct)
        self._mini_bar.show()

    def _emit_primary_action(self) -> None:
        if self._primary_action_key:
            self.action_triggered.emit(self._primary_action_key, self.project_id)

    def _open_context_menu_from_button(self) -> None:
        self._open_context_menu(
            self._menu_btn, self._status, self._clip_count, self._can_move_up, self._can_move_down
        )

    def update_data(
        self,
        project: dict[str, Any],
        *,
        thumb_path: str = "",
        clip_count: int = 0,
        can_move_up: bool = False,
        can_move_down: bool = False,
        selected: bool = False,
    ) -> None:
        self.project = project
        self._clip_count = clip_count
        self._can_move_up = can_move_up
        self._can_move_down = can_move_down
        status = str(project.get("status") or "queued")
        self._status = status
        self._dl_state = parse_download_state(project)
        progress = max(0, min(100, int(project.get("progress") or 0)))
        options = parse_project_options(project)
        src_type, src_detail = project_source_info(project)
        is_yt = src_type == "YouTube"

        title = project_display_name(project)
        self._thumb.set_source(thumb_path, is_yt)
        self._title_lbl.setText(title)
        self._title_lbl.setToolTip(f"{title}\n{src_detail}" if src_detail else title)
        self._source_badge.set_source_kind(src_type)
        if self._dl_state and self._dl_state.downloaded_bytes > 0 and status in ("paused", "rate_limited", "auth_required", "failed"):
            self._preserved_lbl.setText(f"· {format_preserved_bytes(self._dl_state.downloaded_bytes)}")
            self._preserved_lbl.show()
        else:
            self._preserved_lbl.setText("")
            self._preserved_lbl.hide()

        # Status chip
        status_label, status_tone = _status_chip_style(status)
        if self._status_pill.text() != status_label:
            self._status_pill.setText(status_label)
        if self._status_pill.property("tone") != status_tone:
            self._status_pill.setProperty("tone", status_tone)
            self._status_pill.style().unpolish(self._status_pill)
            self._status_pill.style().polish(self._status_pill)

        # Progress column
        stage_txt = str(project.get("stage") or "").strip()
        if status == "processing":
            self.update_live_progress(progress, stage_txt)
        elif status == "completed":
            self._progress_lbl.setText("100% · Done")
            self._progress_lbl.setToolTip("Completed")
            self._mini_bar.hide()
        elif status in ("failed", "analysis_failed"):
            fail_label = stage_txt or ("Analysis failed" if status == "analysis_failed" else "Failed")
            self._progress_lbl.setText(fail_label)
            self._progress_lbl.setToolTip(redact(str(project.get("error") or fail_label)))
            self._mini_bar.hide()
        elif status == "queued":
            self._progress_lbl.setText("Waiting")
            self._progress_lbl.setToolTip("Queued for processing")
            self._mini_bar.hide()
        elif status == "paused":
            self._progress_lbl.setText("Paused")
            self._mini_bar.hide()
        elif status == "rate_limited":
            rem = self.remaining_cooldown_seconds()
            self._progress_lbl.setText(f"Wait {format_cooldown(rem)}" if rem > 0.5 else "Ready to resume")
            self._mini_bar.hide()
        elif status == "auth_required":
            self._progress_lbl.setText("Auth required")
            self._mini_bar.hide()
        else:
            self._progress_lbl.setText(stage_txt or "Cancelled")
            self._mini_bar.hide()

        # Output column
        target_clips = clip_count or int(options.get("clip_count") or 0)
        clip_label = f"{target_clips} clip{'s' if target_clips != 1 else ''}" if target_clips else "—"
        aspect = str(options.get("aspect_ratio") or "").strip()
        resolution = str(options.get("resolution") or "").strip()
        self._output_top.setText(clip_label)
        self._output_sub.setText(" · ".join(p for p in (aspect, resolution) if p) or "Standard")

        # Updated column (2 compact lines: date + time)
        ts = project.get("updated_at") or project.get("created_at")
        formatted_ts = format_timestamp_short(ts)
        if ", " in formatted_ts:
            d_part, t_part = formatted_ts.split(", ", 1)
        else:
            d_part, t_part = formatted_ts, ""
        self._updated_date_lbl.setText(d_part)
        self._updated_time_lbl.setText(t_part)
        self._updated_time_lbl.setVisible(bool(t_part))
        self._updated_host.setToolTip(str(ts or ""))

        # Contextual primary action button (never duplicate Active Processing controls)
        btn = self.primary_action_btn
        assert btn is not None
        action_key, action_label, role_name, action_tip = "", "", "secondary", ""
        if status == "completed":
            action_key, action_label, role_name, action_tip = "view_clips", "View Clips", "secondary", "View generated clips"
        elif status == "processing":
            action_key = ""
        elif status == "queued":
            action_key, action_label, role_name, action_tip = "cancel_queued", "Cancel", "danger", "Cancel queued job"
        elif status in ("paused", "rate_limited"):
            action_key, action_label, role_name, action_tip = "resume_download", "Resume", "primary", "Resume download"
        elif status == "auth_required":
            action_key, action_label, role_name, action_tip = "retry_auth", "Retry", "primary", "Retry after verification"
        elif status == "analysis_failed":
            a_key, a_lbl, _ = _highlight_recovery_actions(project)[0]
            action_key, action_label, role_name, action_tip = a_key, a_lbl, "primary", a_lbl
        elif status == "failed":
            has_partial = bool(self._dl_state and self._dl_state.downloaded_bytes > 0)
            action_key = "resume_download" if has_partial else "retry_failed"
            action_label = "Resume" if has_partial else "Retry"
            role_name = "primary"
            action_tip = "Resume download" if has_partial else "Retry failed job"
        elif status == "cancelled":
            action_key, action_label, role_name, action_tip = "retry_failed", "Retry", "primary", "Retry cancelled job"

        self._primary_action_key = action_key
        btn.setVisible(bool(action_key))
        if btn.text() != action_label:
            btn.setText(action_label)
        if btn.property("role") != role_name:
            btn.setProperty("role", role_name)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        btn.setEnabled(True)
        btn.setToolTip(action_tip)

        # Expansion lock & inline detail removal for active processing jobs
        expandable = self._is_expandable()
        self._expand_btn.setEnabled(expandable)
        self._expand_btn.setCursor(Qt.CursorShape.PointingHandCursor if expandable else Qt.CursorShape.ArrowCursor)
        if not expandable:
            self._expanded = False
            if self._detail_widget is not None:
                self._root.removeWidget(self._detail_widget)
                self._detail_widget.hide()
                self._detail_widget.deleteLater()
                self._detail_widget = None
            self._expand_btn.setToolTip("Live details are shown in Active Processing above")
        else:
            self._expand_btn.setToolTip("Collapse job details" if self._expanded else "Expand job details")
        self._sync_expand_icon()

        # Recovery banner
        if status in ("paused", "rate_limited", "auth_required"):
            tone = "danger" if status == "auth_required" else ""
            if self._recovery_banner_lbl.property("tone") != tone:
                self._recovery_banner_lbl.setProperty("tone", tone)
                self._recovery_banner_lbl.style().unpolish(self._recovery_banner_lbl)
                self._recovery_banner_lbl.style().polish(self._recovery_banner_lbl)
            self._recovery_banner_lbl.show()
            self.refresh_cooldown()
        else:
            self._recovery_banner_lbl.hide()

        self.set_selected(selected)
        if self._expanded and expandable and self._detail_widget is not None:
            self._rebuild_detail_drawer()

    def is_expanded(self) -> bool:
        return self._expanded

    def set_expanded(self, expanded: bool, *, emit: bool = True) -> None:
        if expanded and not self._is_expandable():
            expanded = False
        target = bool(expanded)
        if self._expanded == target and (not target or self._detail_widget is not None):
            return
        self._expanded = target
        if target:
            self._rebuild_detail_drawer()
            if self._detail_widget is not None:
                self._detail_widget.show()
            self._expand_btn.setToolTip("Collapse job details")
        else:
            if self._detail_widget is not None:
                self._detail_widget.hide()
            if self._is_expandable():
                self._expand_btn.setToolTip("Expand job details")
        self._sync_expand_icon()
        if emit:
            self.expanded_changed.emit(self.project_id, self._expanded)

    def _rebuild_detail_drawer(self) -> None:
        """Lazily create/refresh the inline expandable detail panel for historical/non-active jobs."""
        if not self._is_expandable():
            if self._detail_widget is not None:
                self._root.removeWidget(self._detail_widget)
                self._detail_widget.deleteLater()
                self._detail_widget = None
            return
        if self._detail_widget is not None:
            self._root.removeWidget(self._detail_widget)
            self._detail_widget.deleteLater()
            self._detail_widget = None

        drawer = QFrame(objectName="queueRowDetail")
        drawer.setMinimumWidth(0)
        drawer.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lay = QVBoxLayout(drawer)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)

        options = parse_project_options(self.project)
        src_type, src_detail = project_source_info(self.project)
        status = self._status
        progress = int(self.project.get("progress") or 0)

        stepper = PipelineStepperWidget(drawer)
        stepper.set_stages(compute_pipeline_stages(options, status, progress, str(self.project.get("stage") or "")))
        lay.addWidget(stepper)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(4)
        provider_txt = _provider_summary_from_options(options) or "Not required"
        hw_enc = options.get("hardware_encoding")
        enc_txt = (
            "Hardware acceleration" if hw_enc is True
            else ("CPU (libx264)" if hw_enc is False else "Auto")
        )
        cfg_parts = [
            f"{options.get('clip_count', '—')} clips",
            f"{options.get('min_duration', 25)}–{options.get('max_duration', 60)}s",
            str(options.get("resolution") or "1080x1920"),
            str(options.get("aspect_ratio") or "9:16"),
        ]
        meta_items = [
            ("Source", f"{src_type} · {src_detail or '—'}"),
            ("Configuration", " · ".join(cfg_parts)),
            ("AI Provider", provider_txt),
            ("Encoder", enc_txt),
            ("Created", format_timestamp_short(self.project.get("created_at"))),
            ("Updated", format_timestamp_short(self.project.get("updated_at") or self.project.get("created_at"))),
        ]
        for idx, (k, v) in enumerate(meta_items):
            r, c = divmod(idx, 2)
            row_h = QHBoxLayout()
            row_h.setContentsMargins(0, 0, 0, 0)
            row_h.setSpacing(6)
            kl = QLabel(f"{k}:", objectName="projectSummaryKey")
            vl = _ElidedLabel(v, objectName="projectSummaryValue")
            vl.setToolTip(v)
            row_h.addWidget(kl, 0)
            row_h.addWidget(vl, 1)
            grid.addLayout(row_h, r, c)
            grid.setColumnStretch(c, 1)
        lay.addLayout(grid)

        err_full = redact(str(self.project.get("error") or "")).strip()
        if err_full and status not in ("paused", "rate_limited"):
            err_hdr = QHBoxLayout()
            err_hdr.setContentsMargins(0, 0, 0, 0)
            err_hdr.setSpacing(8)
            err_lbl = QLabel("Error details", objectName="queueErrorSummary")
            copy_btn = make_button("Copy Error", variant="secondary", icon_name="copy", icon_size=13, parent=drawer)
            copy_btn.setObjectName("queueRowAction")
            copy_btn.setProperty("role", "secondary")
            copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            copy_btn.clicked.connect(lambda _c=False, txt=err_full: QApplication.clipboard().setText(txt))
            full_btn = make_button("Open Error Dialog", variant="secondary", icon_name="alert-circle", icon_size=13, parent=drawer)
            full_btn.setObjectName("queueRowAction")
            full_btn.setProperty("role", "secondary")
            full_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            full_btn.clicked.connect(lambda: self.action_triggered.emit("view_error", self.project_id))
            err_hdr.addWidget(err_lbl)
            err_hdr.addStretch(1)
            err_hdr.addWidget(copy_btn)
            err_hdr.addWidget(full_btn)
            lay.addLayout(err_hdr)

            err_box = QLabel(err_full[:600] + ("…" if len(err_full) > 600 else ""), objectName="queueErrorDetails")
            err_box.setWordWrap(True)
            err_box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            lay.addWidget(err_box)

        if self._log_provider is not None:
            related = self._log_provider(self.project)
            if related:
                log_title = QLabel("Recent related logs", objectName="projectSummaryKey")
                lay.addWidget(log_title)
                log_box = QPlainTextEdit()
                log_box.setObjectName("logView")
                log_box.setReadOnly(True)
                log_box.setMaximumHeight(96)
                log_box.setPlainText("\n".join(redact(line) for line in related[-12:]))
                lay.addWidget(log_box)

        self._detail_widget = drawer
        self._root.addWidget(drawer)

    def _sync_expand_icon(self) -> None:
        t = theme_manager().tokens
        icon_name = "chevron-down" if self._expanded else "chevron-right"
        color = t["text_secondary"] if self._is_expandable() else t["text_disabled"]
        self._expand_btn.setIcon(lucide_icon(icon_name, color, 13))
        self._expand_btn.setIconSize(QSize(13, 13))

    def apply_theme(self, _resolved: str = "") -> None:
        t = theme_manager().tokens
        self._sync_expand_icon()
        self._source_badge.apply_theme(_resolved)
        self._menu_btn.setIcon(lucide_icon("more-horizontal", t["text_secondary"], 15))
        self._menu_btn.setIconSize(QSize(15, 15))
        self._thumb.update()
        if self._expanded and self._is_expandable() and self._detail_widget is not None:
            self._rebuild_detail_drawer()

    def remaining_cooldown_seconds(self) -> float:
        if self._status != "rate_limited":
            return 0.0
        rem = self._dl_state.remaining_cooldown() if self._dl_state else 0.0
        vid = self._dl_state.video_id if self._dl_state else ""
        coord_rem, _ = download_coordinator().cooldown_remaining(vid)
        return max(rem, coord_rem)

    def refresh_cooldown(self) -> bool:
        if self._recovery_banner_lbl.isHidden() and self._status not in ("paused", "rate_limited", "auth_required"):
            return False
        preserved = self._dl_state.downloaded_bytes if self._dl_state else 0
        preserved_txt = f"{format_preserved_bytes(preserved)} preserved on disk" if preserved > 0 else "Partial state saved"
        if self._status == "paused":
            self._recovery_banner_lbl.setText(f"Download paused · {preserved_txt}. Click Resume to continue.")
            return False
        if self._status == "auth_required":
            instructions = (
                self._dl_state.auth_instructions
                if (self._dl_state and self._dl_state.auth_instructions)
                else DEFAULT_AUTH_INSTRUCTIONS
            )
            prefix = f"{preserved_txt} · " if preserved > 0 else ""
            self._recovery_banner_lbl.setText(f"{prefix}{instructions}")
            return False
        if self._status == "rate_limited":
            rem = self.remaining_cooldown_seconds()
            if rem > 0.5:
                cd = format_cooldown(rem)
                self._recovery_banner_lbl.setText(
                    f"YouTube HTTP 429 rate limit active · Retry available in {cd} · {preserved_txt}"
                )
                self._progress_lbl.setText(f"Wait {cd}")
                if self.primary_action_btn is not None:
                    self.primary_action_btn.setEnabled(False)
                    self.primary_action_btn.setText(f"Wait {cd}")
                return True
            self._recovery_banner_lbl.setText(f"Rate limit cooldown finished · {preserved_txt}. Ready to resume.")
            self._progress_lbl.setText("Ready to resume")
            if self.primary_action_btn is not None:
                self.primary_action_btn.setEnabled(True)
                self.primary_action_btn.setText("Resume")
            return False
        return False

    def _open_context_menu(
        self,
        anchor: QPushButton,
        status: str,
        clip_count: int,
        can_move_up: bool,
        can_move_down: bool,
    ) -> None:
        t = theme_manager().tokens
        fg = t["text_primary"]
        danger = t["semantic_danger_fg"]
        menu = QMenu(self)

        if status != "processing":
            act_toggle = menu.addAction(
                lucide_icon("chevron-up" if self._expanded else "chevron-down", fg, 14),
                "Collapse Inline Details" if self._expanded else "Expand Inline Details",
            )
            act_toggle.triggered.connect(lambda: self.set_expanded(not self._expanded))

            act_details = menu.addAction(lucide_icon("external-link", fg, 14), "View Full Details")
            act_details.triggered.connect(lambda: self.action_triggered.emit("view_details", self.project_id))

        act_folder = menu.addAction(lucide_icon("folder-open", fg, 14), "Open Output Folder")
        act_folder.triggered.connect(lambda: self.action_triggered.emit("open_folder", self.project_id))

        if clip_count > 0 or status == "completed":
            act_clips = menu.addAction(lucide_icon("film", fg, 14), "View Generated Clips")
            act_clips.triggered.connect(lambda: self.action_triggered.emit("view_clips", self.project_id))

        if status == "processing":
            menu.addSeparator()
            act_prog = menu.addAction(lucide_icon("activity", fg, 14), "Focus Active Processing")
            act_prog.triggered.connect(lambda: self.action_triggered.emit("view_progress", self.project_id))
        else:
            menu.addSeparator()
        if status == "processing":
            pass
        elif status == "paused":
            act_resume = menu.addAction(lucide_icon("play", t["brand_primary"], 14), "Resume Download")
            act_resume.triggered.connect(lambda: self.action_triggered.emit("resume_download", self.project_id))
            act_cancel_p = menu.addAction(lucide_icon("x", danger, 14), "Cancel & Clean Partials")
            act_cancel_p.triggered.connect(lambda: self.action_triggered.emit("cancel_paused", self.project_id))
        elif status == "rate_limited":
            act_resume = menu.addAction(lucide_icon("play", t["brand_primary"], 14), "Resume Download")
            act_resume.setEnabled(self.remaining_cooldown_seconds() <= 0.5)
            act_resume.triggered.connect(lambda: self.action_triggered.emit("resume_download", self.project_id))
            act_cancel_p = menu.addAction(lucide_icon("x", danger, 14), "Cancel & Clean Partials")
            act_cancel_p.triggered.connect(lambda: self.action_triggered.emit("cancel_paused", self.project_id))
        elif status == "auth_required":
            act_auth = menu.addAction(lucide_icon("refresh-cw", t["brand_primary"], 14), "Retry After Verification")
            act_auth.triggered.connect(lambda: self.action_triggered.emit("retry_auth", self.project_id))
            act_cancel_p = menu.addAction(lucide_icon("x", danger, 14), "Cancel & Clean Partials")
            act_cancel_p.triggered.connect(lambda: self.action_triggered.emit("cancel_paused", self.project_id))
        elif status == "queued":
            if can_move_up:
                act_up = menu.addAction(lucide_icon("arrow-up", fg, 14), "Move Up in Queue")
                act_up.triggered.connect(lambda: self.action_triggered.emit("move_up", self.project_id))
            if can_move_down:
                act_down = menu.addAction(lucide_icon("arrow-down", fg, 14), "Move Down in Queue")
                act_down.triggered.connect(lambda: self.action_triggered.emit("move_down", self.project_id))
            act_cancel_q = menu.addAction(lucide_icon("x", danger, 14), "Cancel Queued Job")
            act_cancel_q.triggered.connect(lambda: self.action_triggered.emit("cancel_queued", self.project_id))
        elif status == "analysis_failed":
            for action, label, icon in _highlight_recovery_actions(self.project):
                entry = menu.addAction(lucide_icon(icon, fg, 14), label)
                entry.triggered.connect(lambda _checked=False, key=action: self.action_triggered.emit(key, self.project_id))
            act_retry_job = menu.addAction(lucide_icon("refresh-cw", fg, 14), "Retry Job")
            act_retry_job.triggered.connect(lambda: self.action_triggered.emit("retry_failed", self.project_id))
            act_err = menu.addAction(lucide_icon("alert-circle", danger, 14), "View Error Details")
            act_err.triggered.connect(lambda: self.action_triggered.emit("view_error", self.project_id))
        elif status == "failed":
            act_retry_stage = menu.addAction(lucide_icon("refresh-cw", fg, 14), "Retry Job")
            act_retry_stage.triggered.connect(lambda: self.action_triggered.emit("retry_failed", self.project_id))
            act_err = menu.addAction(lucide_icon("alert-circle", danger, 14), "View Error Details")
            act_err.triggered.connect(lambda: self.action_triggered.emit("view_error", self.project_id))
        elif status == "cancelled":
            act_retry_stage = menu.addAction(lucide_icon("refresh-cw", fg, 14), "Retry Job")
            act_retry_stage.triggered.connect(lambda: self.action_triggered.emit("retry_failed", self.project_id))

        if status != "processing":
            menu.addSeparator()
            act_remove = menu.addAction(lucide_icon("trash-2", danger, 14), "Remove from History")
            act_remove.triggered.connect(lambda: self.action_triggered.emit("remove_history", self.project_id))

        menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def set_cancel_state(self, enabled: bool, *, text: str | None = None, tooltip: str = "") -> None:
        self._cancel_enabled = bool(enabled)
        self._cancel_text = text
        self._cancel_tooltip = tooltip or ""
        if self._status == "processing" and text == "Cancelling…":
            self._status_pill.setText("Cancelling…")

    def set_selected(self, selected: bool) -> None:
        val = "true" if selected else "false"
        if self.property("selected") != val:
            self.setProperty("selected", val)
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.project_id)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._is_expandable():
            self.set_expanded(not self._expanded)
        super().mouseDoubleClickEvent(event)


class _QueueEmptyState(QWidget):
    """Compact centered empty state distinguishing empty queue from filtered-out results."""

    clear_requested = Signal()

    def __init__(self, *, filtered: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("queueTransparent")
        self._filtered = filtered
        self.setMinimumHeight(136)
        self.setMaximumHeight(160)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 16)
        outer.setSpacing(6)
        outer.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._icon = QLabel()
        self._icon.setFixedSize(36, 36)
        self._icon.setAlignment(Qt.AlignmentFlag.AlignCenter)

        title = QLabel("No matching jobs" if filtered else "No jobs yet", objectName="cardTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)

        sub = QLabel(
            "Try another filter or clear your search." if filtered else "Jobs started from Project will appear here.",
            objectName="muted",
        )
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)

        outer.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignHCenter)
        outer.addWidget(title, 0, Qt.AlignmentFlag.AlignHCenter)
        outer.addWidget(sub, 0, Qt.AlignmentFlag.AlignHCenter)

        if filtered:
            clear_btn = QPushButton("Clear Filters", objectName="compactButton")
            clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            clear_btn.clicked.connect(self.clear_requested.emit)
            outer.addSpacing(2)
            outer.addWidget(clear_btn, 0, Qt.AlignmentFlag.AlignHCenter)

        self.apply_theme()

    def apply_theme(self) -> None:
        t = theme_manager().tokens
        self._icon.setStyleSheet(
            f"background: {t['bg_elevated']}; border: none; border-radius: 10px;"
        )
        icon_name = "search" if self._filtered else "list-video"
        self._icon.setPixmap(lucide_icon(icon_name, t["text_supporting"], 18).pixmap(QSize(18, 18)))


class _QueueToolbar(QWidget):
    """Responsive 1-row/2-row toolbar keeping filters left and search + sort right without clipping."""

    def __init__(self, left_widget: QWidget, right_widget: QWidget, *, breakpoint: int = 820) -> None:
        super().__init__(objectName="queueTransparent")
        self._breakpoint = breakpoint
        self._box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._box.setContentsMargins(0, 0, 0, 0)
        self._box.setSpacing(SPACING["sm"])
        self._box.addWidget(left_widget, 1)
        self._box.addWidget(right_widget, 0)

    def resizeEvent(self, event) -> None:
        wide = event.size().width() >= self._breakpoint
        direction = QBoxLayout.Direction.LeftToRight if wide else QBoxLayout.Direction.TopToBottom
        if self._box.direction() != direction:
            self._box.setDirection(direction)
            self._box.setStretch(0, 1 if wide else 0)
            self._box.setStretch(1, 0)
        super().resizeEvent(event)


class JobQueuePanel(QFrame):
    """Compact Jira-inspired job table with clear heading, responsive toolbar, and content-driven sizing."""

    selection_changed = Signal()
    action_triggered = Signal(str, str)
    filter_changed = Signal(str)

    _MAX_TABLE_VIEWPORT_H = 460

    _FILTER_DEFS: tuple[tuple[str, str], ...] = (
        ("all", "All"),
        ("processing", "Processing"),
        ("queued", "Queued"),
        ("completed", "Completed"),
        ("failed", "Failed"),
        ("cancelled", "Cancelled"),
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("queueTableCard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)
        self._projects: list[dict[str, Any]] = []
        self._clips: list[dict[str, Any]] = []
        self._visible_projects: list[dict[str, Any]] = []
        self._selected_id: str | None = None
        self._expanded_ids: set[str] = set()
        self._cards: dict[str, JobRowCard] = {}
        self._ordered_ids: list[str] = []
        self._empty_widget: _QueueEmptyState | None = None
        self._active_cancel_state: tuple[str | None, bool, str | None, str] = (None, True, None, "")
        self._filter_key = "all"
        self._log_provider: Callable[[dict[str, Any]], list[str]] | None = None

        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.setInterval(160)
        self._search_debounce.timeout.connect(self._sync_rows)

        self._cooldown_timer = QTimer(self)
        self._cooldown_timer.setInterval(1000)
        self._cooldown_timer.timeout.connect(self._tick_cooldowns)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Header + Integrated Responsive Toolbar
        toolbar_host = QWidget(objectName="queueTransparent")
        toolbar_outer = QVBoxLayout(toolbar_host)
        toolbar_outer.setContentsMargins(14, 12, 14, 10)
        toolbar_outer.setSpacing(10)

        section_title = QLabel("Job Queue & History", objectName="sectionTitle")
        toolbar_outer.addWidget(section_title)

        # Hidden backward-compatible alias
        self.retry_analysis_button = QPushButton("Retry AI Analysis", self)
        self.retry_analysis_button.setEnabled(False)
        self.retry_analysis_button.hide()

        tabs_host = QWidget(objectName="queueTransparent")
        tabs_row = FlowLayout(tabs_host, spacing=4)
        tabs_row.setContentsMargins(0, 0, 0, 0)
        self._tab_group = QButtonGroup(self)
        self._tab_group.setExclusive(True)
        self._filter_buttons: dict[str, QPushButton] = {}
        for key, label in self._FILTER_DEFS:
            btn = QPushButton(f"{label} (0)", objectName="filterTab")
            btn.setCheckable(True)
            btn.setChecked(key == "all")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(32)
            btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            btn.clicked.connect(lambda _checked, k=key: self.set_filter(k))
            self._tab_group.addButton(btn)
            self._filter_buttons[key] = btn
            tabs_row.addWidget(btn)

        controls_host = QWidget(objectName="queueTransparent")
        controls_row = QHBoxLayout(controls_host)
        controls_row.setContentsMargins(0, 0, 0, 0)
        controls_row.setSpacing(8)

        self.search_input = QLineEdit()
        self.search_input.setMinimumHeight(34)
        self.search_input.setMaximumHeight(36)
        self.search_input.setPlaceholderText("Search jobs…")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setMinimumWidth(190)
        self.search_input.setMaximumWidth(280)
        self._search_action = self.search_input.addAction(
            lucide_icon("search", theme_manager().tokens["text_supporting"], 14),
            QLineEdit.ActionPosition.LeadingPosition,
        )
        self.search_input.textChanged.connect(lambda _t: self._search_debounce.start())

        self.sort_combo = configure_rich_combo(protect_from_wheel(QComboBox()))
        self.sort_combo.setMinimumHeight(34)
        self.sort_combo.setMaximumHeight(36)
        self.sort_combo.addItems(["Recent Activity", "Queue Order", "Newest First", "Oldest First", "Progress", "Name"])
        self.sort_combo.setMinimumWidth(140)
        self.sort_combo.currentIndexChanged.connect(lambda _idx: self._sync_rows())

        controls_row.addWidget(self.search_input, 1, Qt.AlignmentFlag.AlignVCenter)
        controls_row.addWidget(self.sort_combo, 0, Qt.AlignmentFlag.AlignVCenter)

        self._toolbar = _QueueToolbar(tabs_host, controls_host, breakpoint=860)
        toolbar_outer.addWidget(self._toolbar)
        root.addWidget(toolbar_host)

        # Clean Table Column Header (16px horizontal padding, shared widths with JobRowCard)
        self._table_header = QFrame(objectName="queueTableHeader")
        self._hdr_lay = QHBoxLayout(self._table_header)
        self._hdr_lay.setContentsMargins(16, 7, 16, 7)
        self._hdr_lay.setSpacing(10)
        for text, width, stretch in (
            ("PROJECT", 0, 1),
            ("STATUS", _COL_STATUS_W, 0),
            ("PROGRESS", _COL_PROGRESS_W, 0),
            ("OUTPUT", _COL_OUTPUT_W, 0),
            ("UPDATED", _COL_UPDATED_W, 0),
            ("ACTIONS", _COL_ACTIONS_W, 0),
        ):
            lbl = QLabel(text, objectName="queueColHeader")
            if stretch:
                lbl.setMinimumWidth(0)
                lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            else:
                lbl.setFixedWidth(width)
            if text == "ACTIONS":
                lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self._hdr_lay.addWidget(lbl, stretch)
        root.addWidget(self._table_header)

        # Natural-Height Scrollable Table Body (always reserves vertical scrollbar width for zero shift)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        sb_w = self.scroll.verticalScrollBar().sizeHint().width()
        self._hdr_lay.setContentsMargins(16, 7, 16 + sb_w, 7)
        self.list_container = QWidget(objectName="queueTransparent")
        self.list_container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(0)
        self.list_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(self.list_container)
        root.addWidget(self.scroll)
        self._sync_rows()

    def clear_filters(self) -> None:
        self._search_debounce.stop()
        if self.search_input.text():
            self.search_input.blockSignals(True)
            self.search_input.clear()
            self.search_input.blockSignals(False)
        self.set_filter("all")

    def _sync_table_height(self) -> None:
        vbar = self.scroll.verticalScrollBar()
        saved = vbar.value() if vbar is not None else 0
        if self._empty_widget is not None:
            target = max(136, self._empty_widget.sizeHint().height())
        else:
            total = sum(card.sizeHint().height() for card in self._cards.values())
            target = max(64, min(self._MAX_TABLE_VIEWPORT_H, total + 2))
        self.scroll.setFixedHeight(target)
        self.updateGeometry()
        if vbar is not None:
            vbar.setValue(min(saved, vbar.maximum()))

    def set_log_provider(self, provider: Callable[[dict[str, Any]], list[str]] | None) -> None:
        self._log_provider = provider

    def set_filter(self, key: str) -> None:
        if key not in self._filter_buttons:
            key = "all"
        self._filter_key = key
        btn = self._filter_buttons.get(key)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
        self.filter_changed.emit(key)
        self._sync_rows()

    def _set_filter(self, key: str) -> None:
        self.set_filter(key)

    def update_project_progress(
        self,
        project_id: str | None,
        progress: int,
        stage: str,
        stage_tooltip: str = "",
    ) -> None:
        """Incrementally synchronize the active job row without triggering a full list rebuild."""
        if not project_id:
            return
        pid = str(project_id)
        safe_pct = max(0, min(100, int(progress)))
        clean_stage = (stage or "").strip()
        for coll in (self._projects, self._visible_projects):
            for row in coll:
                if str(row.get("id") or "") == pid and str(row.get("status") or "") == "processing":
                    row["progress"] = safe_pct
                    if clean_stage:
                        row["stage"] = clean_stage
        card = self._cards.get(pid)
        if card is not None and str(card.project.get("status") or "") == "processing":
            card.update_live_progress(safe_pct, clean_stage, stage_tooltip)

    def set_data(self, projects: list[dict[str, Any]], clips: list[dict[str, Any]]) -> None:
        self._projects = list(projects)
        self._clips = list(clips)
        self._update_filter_counts()
        self._sync_rows()

    def _update_filter_counts(self) -> None:
        counts = {"all": len(self._projects), "processing": 0, "queued": 0, "completed": 0, "failed": 0, "cancelled": 0}
        for row in self._projects:
            st = str(row.get("status") or "")
            if st == "processing":
                counts["processing"] += 1
            elif st in ("queued", "paused"):
                counts["queued"] += 1
            elif st == "completed":
                counts["completed"] += 1
            elif st in ("failed", "analysis_failed", "rate_limited", "auth_required"):
                counts["failed"] += 1
            elif st == "cancelled":
                counts["cancelled"] += 1
        for key, base_label in self._FILTER_DEFS:
            btn = self._filter_buttons[key]
            c = counts[key]
            label = f"{base_label} ({c})"
            if btn.text() != label:
                btn.setText(label)
                btn.updateGeometry()

    def _filtered_sorted_projects(self) -> list[dict[str, Any]]:
        query = self.search_input.text().strip().lower()
        items: list[dict[str, Any]] = []
        for row in self._projects:
            status = str(row.get("status") or "")
            if self._filter_key == "failed":
                if status not in ("failed", "analysis_failed", "rate_limited", "auth_required"):
                    continue
            elif self._filter_key == "queued":
                if status not in ("queued", "paused"):
                    continue
            elif self._filter_key != "all" and status != self._filter_key:
                continue
            if query:
                haystack = " ".join((
                    project_display_name(row),
                    str(row.get("source") or ""),
                    status,
                    str(row.get("stage") or ""),
                    str(row.get("error") or ""),
                )).lower()
                if query not in haystack:
                    continue
            items.append(row)

        mode = self.sort_combo.currentText()
        if mode == "Recent Activity":
            active = [r for r in items if str(r.get("status") or "") == "processing"]
            paused = [r for r in items if str(r.get("status") or "") == "paused"]
            queued = sorted(
                (r for r in items if str(r.get("status") or "") == "queued"),
                key=lambda r: (int(r.get("queue_order") or 0), str(r.get("created_at") or "")),
            )
            history = sorted(
                (r for r in items if str(r.get("status") or "") not in ("processing", "paused", "queued")),
                key=lambda r: (
                    str(r.get("updated_at") or r.get("created_at") or ""),
                    1 if str(r.get("status") or "") == "completed" else 0,
                ),
                reverse=True,
            )
            items = active + paused + queued + history
        elif mode == "Queue Order":
            rank = {
                "processing": 0, "paused": 1, "queued": 2, "rate_limited": 3, "auth_required": 4,
                "completed": 5, "analysis_failed": 6, "failed": 7, "cancelled": 8,
            }
            items.sort(
                key=lambda r: (
                    rank.get(str(r.get("status") or ""), 9),
                    int(r.get("queue_order") or 0) if str(r.get("status") or "") == "queued" else 0,
                    str(r.get("created_at") or ""),
                ),
            )
        elif mode == "Newest First":
            items.sort(key=lambda r: str(r.get("updated_at") or r.get("created_at") or ""), reverse=True)
        elif mode == "Oldest First":
            items.sort(key=lambda r: str(r.get("created_at") or ""))
        elif mode == "Progress":
            items.sort(key=lambda r: int(r.get("progress") or 0), reverse=True)
        elif mode == "Name":
            items.sort(key=lambda r: project_display_name(r).lower())
        return items

    def apply_theme(self, _resolved: str = "") -> None:
        self._search_action.setIcon(lucide_icon("search", theme_manager().tokens["text_supporting"], 14))
        for card in self._cards.values():
            card.apply_theme(_resolved)
        if self._empty_widget is not None:
            self._empty_widget.apply_theme()

    def _on_row_expanded_changed(self, project_id: str, expanded: bool) -> None:
        if expanded:
            self._expanded_ids.add(project_id)
        else:
            self._expanded_ids.discard(project_id)
        QTimer.singleShot(0, self._sync_table_height)

    def _clear_empty_widget(self) -> None:
        if self._empty_widget is not None:
            self.list_layout.removeWidget(self._empty_widget)
            self._empty_widget.hide()
            self._empty_widget.deleteLater()
            self._empty_widget = None

    def _rebuild_rows(self) -> None:
        self._sync_rows()

    def _sync_rows(self) -> None:
        """Update table rows in place, preserving scroll position, selection, and expanded rows."""
        vbar = self.scroll.verticalScrollBar()
        saved_scroll = vbar.value()

        clip_counts: dict[str, int] = {}
        for clip in self._clips:
            pid = str(clip.get("project_id") or "")
            clip_counts[pid] = clip_counts.get(pid, 0) + 1

        queued_ids = [
            str(r["id"])
            for r in sorted(
                (p for p in self._projects if p.get("status") == "queued"),
                key=lambda p: (int(p.get("queue_order") or 0), str(p.get("created_at") or "")),
            )
        ]

        visible = self._filtered_sorted_projects()
        self._visible_projects = visible
        new_ids = [str(p["id"]) for p in visible]
        visible_set = set(new_ids)
        if self._selected_id and self._selected_id not in visible_set:
            self._selected_id = None

        self._table_header.setVisible(bool(visible))

        if not visible:
            for card in list(self._cards.values()):
                self.list_layout.removeWidget(card)
                card.hide()
                card.deleteLater()
            self._cards.clear()
            self._ordered_ids.clear()
            self._clear_empty_widget()
            filtering = self._filter_key != "all" or bool(self.search_input.text().strip())
            empty = _QueueEmptyState(filtered=filtering, parent=self.list_container)
            empty.clear_requested.connect(self.clear_filters)
            self._empty_widget = empty
            self.list_layout.addWidget(empty)
            self._sync_table_height()
            self._sync_cooldown_timer()
            self.selection_changed.emit()
            return

        self._clear_empty_widget()

        # Remove rows no longer visible
        for pid in list(self._cards):
            if pid not in visible_set:
                card = self._cards.pop(pid)
                self.list_layout.removeWidget(card)
                card.hide()
                card.deleteLater()

        for pid, row in [(str(p["id"]), p) for p in visible]:
            if str(row.get("status") or "") == "processing":
                self._expanded_ids.discard(pid)

        # Create or update visible rows in place
        needs_reorder = new_ids != self._ordered_ids
        for idx, row in enumerate(visible):
            pid = str(row["id"])
            q_idx = queued_ids.index(pid) if pid in queued_ids else -1
            thumb = project_thumbnail_path(row, self._clips)
            existing = self._cards.get(pid)
            if existing is not None:
                existing.update_data(
                    row,
                    thumb_path=thumb,
                    clip_count=clip_counts.get(pid, 0),
                    can_move_up=q_idx > 0,
                    can_move_down=0 <= q_idx < len(queued_ids) - 1,
                    selected=(pid == self._selected_id),
                )
            else:
                card = JobRowCard(
                    row,
                    thumb_path=thumb,
                    clip_count=clip_counts.get(pid, 0),
                    can_move_up=q_idx > 0,
                    can_move_down=0 <= q_idx < len(queued_ids) - 1,
                    selected=(pid == self._selected_id),
                    expanded=(pid in self._expanded_ids and str(row.get("status") or "") != "processing"),
                    log_provider=self._log_provider,
                )
                card.clicked.connect(self.select_project)
                card.action_triggered.connect(self.action_triggered.emit)
                card.expanded_changed.connect(self._on_row_expanded_changed)
                self._cards[pid] = card
                needs_reorder = True

        if needs_reorder:
            for pid in new_ids:
                self.list_layout.removeWidget(self._cards[pid])
            for idx, pid in enumerate(new_ids):
                self.list_layout.insertWidget(idx, self._cards[pid])
            self._ordered_ids = new_ids

        self._apply_active_cancel_state()
        self._sync_cooldown_timer()
        self._sync_table_height()
        vbar.setValue(min(saved_scroll, vbar.maximum()))
        self.selection_changed.emit()

    def set_active_job_cancel_state(
        self,
        project_id: str | None,
        *,
        enabled: bool,
        text: str | None = None,
        tooltip: str = "",
    ) -> None:
        self._active_cancel_state = (project_id, bool(enabled), text, tooltip or "")
        self._apply_active_cancel_state()

    def _apply_active_cancel_state(self) -> None:
        pid, enabled, text, tooltip = self._active_cancel_state
        if not pid:
            return
        card = self._cards.get(str(pid))
        if card is not None:
            card.set_cancel_state(enabled, text=text, tooltip=tooltip)

    def _sync_cooldown_timer(self) -> None:
        has_active_cooldown = any(card.remaining_cooldown_seconds() > 0.5 for card in self._cards.values())
        if has_active_cooldown:
            if not self._cooldown_timer.isActive():
                self._cooldown_timer.start()
        elif self._cooldown_timer.isActive():
            self._cooldown_timer.stop()

    def _tick_cooldowns(self) -> None:
        any_counting = False
        for card in self._cards.values():
            if card.refresh_cooldown():
                any_counting = True
        if not any_counting:
            self._cooldown_timer.stop()

    def select_project(self, project_id: str | None) -> None:
        self._selected_id = project_id
        for pid, card in self._cards.items():
            card.set_selected(pid == project_id)
        self.selection_changed.emit()

    def select_row(self, index: int) -> None:
        if 0 <= index < len(self._visible_projects):
            self.select_project(str(self._visible_projects[index]["id"]))
        else:
            self.select_project(None)

    def selected_project(self) -> dict[str, Any] | None:
        if not self._selected_id:
            return None
        for row in self._visible_projects:
            if str(row["id"]) == self._selected_id:
                return row
        for row in self._projects:
            if str(row["id"]) == self._selected_id:
                return row
        return None


class CollapsibleLogsPanel(QFrame):
    """Lightweight collapsible Activity & Logs drawer with compact 38–40px collapsed header."""

    def __init__(self, on_export, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("queueLogsPanel")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self._expanded = False

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(160)
        self._search_timer.timeout.connect(self._apply_filter)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 6, 14, 6)
        root.setSpacing(6)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        self.toggle_button = QPushButton("Activity && Logs", objectName="queueLogsToggle")
        self.toggle_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_button.setIcon(lucide_icon("chevron-right", theme_manager().tokens["text_secondary"], 14))
        self.toggle_button.setIconSize(QSize(14, 14))
        self.toggle_button.clicked.connect(self.toggle)

        self.error_badge = QPushButton("", objectName="queueErrorCountBadge")
        self.error_badge.setCursor(Qt.CursorShape.PointingHandCursor)
        self.error_badge.setToolTip("Show error log entries")
        self.error_badge.clicked.connect(self._focus_errors)
        self.error_badge.hide()

        self.count_badge = QLabel("0 entries", objectName="helperText")
        header.addWidget(self.toggle_button, 1, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.error_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.count_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(header)

        self.drawer = QWidget(objectName="queueTransparent")
        drawer_lay = QVBoxLayout(self.drawer)
        drawer_lay.setContentsMargins(0, 4, 0, 4)
        drawer_lay.setSpacing(8)

        filter_row = QHBoxLayout()
        filter_row.setContentsMargins(0, 0, 0, 0)
        filter_row.setSpacing(8)
        self.level_combo = configure_rich_combo(protect_from_wheel(QComboBox()))
        self.level_combo.setFixedHeight(34)
        self.level_combo.addItems(["All", "ERROR", "WARNING", "INFO", "SUCCESS"])
        self.level_combo.currentTextChanged.connect(lambda _t: self._apply_filter())

        self.search_input = QLineEdit()
        self.search_input.setFixedHeight(34)
        self.search_input.setPlaceholderText("Filter logs…")
        self.search_input.setClearButtonEnabled(True)
        self._search_action = self.search_input.addAction(
            lucide_icon("search", theme_manager().tokens["text_supporting"], 14),
            QLineEdit.ActionPosition.LeadingPosition,
        )
        self.search_input.textChanged.connect(lambda _t: self._search_timer.start())

        self.auto_scroll_check = QCheckBox("Auto-scroll")
        self.auto_scroll_check.setChecked(True)
        self.auto_scroll_check.toggled.connect(self._toggle_autoscroll)

        self.copy_button = QPushButton("Copy Logs", objectName="compactButton")
        self.copy_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_button.setFixedHeight(34)
        self.clear_button = QPushButton("Clear", objectName="compactButton")
        self.clear_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_button.setFixedHeight(34)
        self.export_button = QPushButton("Export", objectName="compactButton")
        self.export_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.export_button.setFixedHeight(34)
        self.copy_button.clicked.connect(self._copy_logs)
        self.clear_button.clicked.connect(self._clear_logs)
        self.export_button.clicked.connect(on_export)

        filter_row.addWidget(self.level_combo)
        filter_row.addWidget(self.search_input, 1)
        filter_row.addWidget(self.auto_scroll_check)
        filter_row.addWidget(self.copy_button)
        filter_row.addWidget(self.clear_button)
        filter_row.addWidget(self.export_button)
        drawer_lay.addLayout(filter_row)

        self.live_logs = LogView()
        self.live_logs.setMinimumHeight(140)
        self.live_logs.setMaximumHeight(220)
        self.live_logs.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        drawer_lay.addWidget(self.live_logs)

        self.drawer.setVisible(False)
        root.addWidget(self.drawer)

    def _copy_logs(self) -> None:
        self.live_logs.copy_all()

    def _focus_errors(self) -> None:
        self.set_expanded(True)
        self.level_combo.setCurrentText("ERROR")

    def _apply_filter(self) -> None:
        self.live_logs.set_filter(level=self.level_combo.currentText(), search=self.search_input.text())

    def _toggle_autoscroll(self, enabled: bool) -> None:
        self.live_logs.auto_scroll = bool(enabled)

    def _clear_logs(self) -> None:
        self.live_logs.clear()
        self.refresh_count()

    def refresh_count(self) -> None:
        entries = getattr(self.live_logs, "_entries", ())
        count = len(entries)
        err_count = sum(1 for lvl, _ in entries if lvl == "ERROR")
        self.count_badge.setText(f"{count} entr{'y' if count == 1 else 'ies'}")
        if err_count > 0:
            self.error_badge.setText(f"{err_count} error{'s' if err_count != 1 else ''}")
            self.error_badge.show()
        else:
            self.error_badge.hide()

    def toggle(self) -> None:
        self.set_expanded(not self._expanded)

    def apply_theme(self, _resolved: str = "") -> None:
        t = theme_manager().tokens
        icon_name = "chevron-down" if self._expanded else "chevron-right"
        self.toggle_button.setIcon(lucide_icon(icon_name, t["text_secondary"], 14))
        self._search_action.setIcon(lucide_icon("search", t["text_supporting"], 14))

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        self.drawer.setVisible(self._expanded)
        self.apply_theme()
