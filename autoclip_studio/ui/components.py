"""Centralized shared UI components for AutoClip Studio.

Provides theme-aware, consistently sized widgets adhering to the 4px spacing scale
and unified 36px control height across macOS (Apple Silicon) and Windows:
- Button factory (`make_button`, `sync_button_icon`) with 5 semantic variants
- Compact semantic `StatusBadge` (`pending`, `processing`, `queued`, `completed`, `failed`, `cancelled`, `ready`)
- Reusable `MetricGrid` and `StageProgressWidget` for downloads, transcription, export, and dependencies
"""
from __future__ import annotations

from typing import Literal

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QFontMetrics, QResizeEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .icons import lucide_icon
from .style import WheelScrollGuard, configure_form_layout, configure_input, install_global_wheel_protection, protect_from_wheel
from .theme import SPACING, theme_manager

ButtonVariant = Literal["primary", "secondary", "ghost", "destructive", "destructive_solid", "subtle"]
BadgeStatus = Literal[
    "neutral", "pending", "processing", "queued", "completed", "failed", "cancelled", "ready", "info", "warning", "danger", "success"
]

CONTROL_HEIGHT = 36

_VARIANT_OBJECT_NAME: dict[str, str] = {
    "primary": "primary",
    "secondary": "",
    "ghost": "ghost",
    "destructive": "danger",
    "destructive_solid": "dangerSolid",
    "subtle": "subtle",
}

_STATUS_TO_TONE: dict[str, str] = {
    "neutral": "",
    "pending": "warning",
    "processing": "info",
    "queued": "warning",
    "completed": "success",
    "ready": "success",
    "success": "success",
    "failed": "danger",
    "analysis_failed": "danger",
    "danger": "danger",
    "cancelled": "",
    "info": "info",
    "warning": "warning",
}


def button_icon_color(variant: str) -> str:
    t = theme_manager().tokens
    if variant == "primary":
        return t["text_on_brand"]
    if variant == "destructive_solid":
        return t["text_on_danger"]
    if variant == "destructive":
        return t["semantic_danger_fg"]
    if variant in ("ghost", "subtle"):
        return t["text_secondary"]
    return t["text_primary"]


def set_validation_state(widget: QWidget, invalid: bool) -> None:
    """Apply or clear the standardized validation-error border state on an input control."""
    val = "true" if invalid else "false"
    if widget.property("invalid") != val:
        widget.setProperty("invalid", val)
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()


def sync_button_icon(button: QPushButton, icon_name: str, variant: str = "secondary", size: int = 15) -> None:
    """Update a button's Lucide icon color cleanly for the active theme."""
    button.setIcon(lucide_icon(icon_name, button_icon_color(variant), size))
    button.setIconSize(QSize(size, size))


def make_button(
    text: str = "",
    *,
    variant: ButtonVariant = "secondary",
    icon_name: str | None = None,
    icon_size: int = 15,
    tooltip: str = "",
    accessible_name: str = "",
    parent: QWidget | None = None,
) -> QPushButton:
    """Create a standardized button following global height, padding, icon alignment, and theme tokens."""
    install_global_wheel_protection()
    btn = QPushButton(text, parent)
    obj_name = _VARIANT_OBJECT_NAME.get(variant, "")
    if obj_name:
        btn.setObjectName(obj_name)
    btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    if icon_name:
        sync_button_icon(btn, icon_name, variant, icon_size)
    if tooltip:
        btn.setToolTip(tooltip)
    if accessible_name:
        btn.setAccessibleName(accessible_name)
    return btn


class StatusBadge(QLabel):
    """Compact informational status badge (never styled as an oversized action button)."""

    def __init__(
        self,
        text: str = "",
        *,
        status: BadgeStatus = "neutral",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(text, parent)
        self.setObjectName("statusChip")
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._status = status
        self.set_status(text, status)

    def set_status(self, text: str, status: str = "neutral") -> None:
        self._status = status
        if self.text() != text:
            self.setText(text)
        tone = _STATUS_TO_TONE.get(status, "")
        if self.property("tone") != tone:
            self.setProperty("tone", tone)
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()


class SourceBadge(QFrame):
    """Shared compact source platform indicator (neutral surface, icon + label, non-interactive)."""

    _SOURCE_META: dict[str, tuple[str, str]] = {
        "YouTube": ("youtube", "brand_primary"),
        "Manual Clipping": ("scissors", "text_secondary"),
        "Local File": ("film", "text_supporting"),
    }

    def __init__(
        self,
        kind: str = "YouTube",
        *,
        compact: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("sourceBadgeCompact" if compact else "sourceBadge")
        self._compact = compact
        self._kind = kind
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6 if compact else 8, 1 if compact else 3, 6 if compact else 8, 1 if compact else 3)
        lay.setSpacing(5)
        icon_px = 12 if compact else 14
        self._icon = QLabel(self)
        self._icon.setFixedSize(icon_px, icon_px)
        self._icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._label = QLabel(kind, self)
        self._label.setObjectName("sourceBadgeText")
        lay.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self._label, 0, Qt.AlignmentFlag.AlignVCenter)
        theme_manager().theme_changed.connect(self.apply_theme)
        self.set_source_kind(kind)

    def text(self) -> str:
        return self._kind

    def setText(self, kind: str) -> None:
        self.set_source_kind(kind)

    def set_source_kind(self, kind: str) -> None:
        clean = (kind or "Local File").strip()
        if self._kind == clean and self._label.text() == clean and self._icon.pixmap() is not None:
            return
        self._kind = clean
        self._label.setText(clean)
        self.apply_theme()

    def apply_theme(self, _resolved: str = "") -> None:
        t = theme_manager().tokens
        icon_name, color_key = self._SOURCE_META.get(self._kind, ("film", "text_supporting"))
        icon_px = 12 if self._compact else 14
        self._icon.setPixmap(
            lucide_icon(icon_name, t[color_key], icon_px).pixmap(QSize(icon_px, icon_px), self._icon.devicePixelRatioF())
        )


class InlineMessage(QFrame):
    """ADS-inspired inline semantic message banner with icon, concise title, and optional detail."""

    _TONE_META: dict[str, tuple[str, str]] = {
        "info": ("info", "semantic_info"),
        "success": ("check-circle", "semantic_success"),
        "warning": ("alert-circle", "semantic_warning"),
        "danger": ("alert-triangle", "semantic_danger_fg"),
    }

    def __init__(
        self,
        title: str = "",
        detail: str = "",
        *,
        tone: Literal["info", "success", "warning", "danger"] = "info",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent, objectName="inlineBanner")
        self._tone = tone
        layout = QHBoxLayout(self)
        layout.setContentsMargins(SPACING["ms"], SPACING["sm"], SPACING["ms"], SPACING["sm"])
        layout.setSpacing(SPACING["sm"])

        self._icon = QLabel(self)
        self._icon.setFixedSize(16, 16)
        layout.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignTop)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(SPACING["2xs"])
        self.title_label = QLabel(title, self, objectName="missingDepsTitle")
        self.title_label.setWordWrap(True)
        self.detail_label = QLabel(detail, self, objectName="missingDepsDetail")
        self.detail_label.setWordWrap(True)
        self.detail_label.setVisible(bool(detail))
        text_col.addWidget(self.title_label)
        text_col.addWidget(self.detail_label)
        layout.addLayout(text_col, 1)

        theme_manager().theme_changed.connect(self._sync_visuals)
        self.set_message(title, detail, tone=tone)

    def set_message(
        self,
        title: str,
        detail: str = "",
        *,
        tone: Literal["info", "success", "warning", "danger"] | None = None,
    ) -> None:
        self.title_label.setText(title)
        self.detail_label.setText(detail)
        self.detail_label.setVisible(bool(detail))
        if tone is not None:
            self._tone = tone
        if self.property("tone") != self._tone:
            self.setProperty("tone", self._tone)
            self.style().unpolish(self)
            self.style().polish(self)
        self._sync_visuals()

    def _sync_visuals(self, _resolved: str = "") -> None:
        icon_name, color_key = self._TONE_META.get(self._tone, ("info", "semantic_info"))
        color = theme_manager().tokens[color_key]
        self._icon.setPixmap(lucide_icon(icon_name, color, 16).pixmap(QSize(16, 16), self.devicePixelRatioF()))


class EmptyState(QWidget):
    """Compact status message for empty collections and filter results."""

    def __init__(self, icon: str, title: str, detail: str) -> None:
        super().__init__()
        self._icon_name = icon
        layout = QHBoxLayout(self)
        layout.setContentsMargins(*(SPACING["md"],) * 4)
        layout.setSpacing(SPACING["ms"])
        self._icon = QLabel()
        self._icon.setFixedSize(22, 22)
        layout.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignTop)
        labels = QVBoxLayout()
        labels.setSpacing(SPACING["xs"])
        for text, name in ((title, "cardTitle"), (detail, "muted")):
            label = QLabel(text, objectName=name, wordWrap=True)
            labels.addWidget(label)
        layout.addLayout(labels, 1)
        theme_manager().theme_changed.connect(self._sync_icon)
        self._sync_icon()

    def _sync_icon(self, _resolved: str = "") -> None:
        self._icon.setPixmap(lucide_icon(self._icon_name, theme_manager().tokens["text_secondary"], 22)
                             .pixmap(QSize(22, 22), self.devicePixelRatioF()))


class ResponsivePanes(QWidget):
    """Keep wide panes together and offer a native pane selector at narrow widths."""

    def __init__(self, content: QWidget, left: QWidget, right: QWidget,
                 labels: tuple[str, str], breakpoint: int) -> None:
        super().__init__()
        self.panes = left, right
        self.breakpoint = breakpoint
        self._narrow = False
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING["sm"])
        self.selector = QWidget()
        row = QHBoxLayout(self.selector)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SPACING["xs"])
        self.group = QButtonGroup(self)
        for index, label in enumerate(labels):
            button = QPushButton(label, objectName="sourceTab", checkable=True)
            self.group.addButton(button, index)
            row.addWidget(button)
        row.addStretch()
        self.group.button(0).setChecked(True)
        self.group.idClicked.connect(self._sync_panes)
        layout.addWidget(self.selector)
        layout.addWidget(content, 1)
        self.selector.hide()

    def resizeEvent(self, event) -> None:
        narrow = event.size().width() < self.breakpoint
        if narrow != self._narrow:
            self._narrow = narrow
            self._sync_panes()
        super().resizeEvent(event)

    def _sync_panes(self) -> None:
        self.selector.setVisible(self._narrow)
        current = self.group.checkedId()
        for pane_index, pane in enumerate(self.panes):
            pane.setVisible(not self._narrow or pane_index == current)


class MetricGrid(QWidget):
    """Responsive, collision-free label/value metric grid for download, speech, export, and dependency progress."""

    def __init__(
        self,
        specs: tuple[tuple[str, str], ...],
        *,
        full_width_keys: tuple[str, ...] = (),
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._keys: list[str] = [k for k, _ in specs]
        self._full_width: set[str] = set(full_width_keys)
        self._regular_keys: list[str] = [k for k in self._keys if k not in self._full_width]
        self._full_keys: list[str] = [k for k in self._keys if k in self._full_width]
        self._columns: int = 0

        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 2, 0, 0)
        self.grid.setHorizontalSpacing(SPACING["ms"])
        self.grid.setVerticalSpacing(SPACING["xs"] + 2)

        self.labels: dict[str, QLabel] = {}
        self.values: dict[str, QLabel] = {}
        self._cells: dict[str, QWidget] = {}

        for key, display_label in specs:
            cell = QWidget(self)
            cell.setObjectName("metricCell")
            cell.setMinimumWidth(0)
            cell.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            cl = QVBoxLayout(cell)
            cl.setContentsMargins(0, 0, 0, 0)
            cl.setSpacing(1)

            lbl = QLabel(display_label, cell)
            lbl.setObjectName("transferMetricLabel")
            lbl.setMinimumWidth(0)

            val = QLabel("—", cell)
            val.setObjectName("transferMetric")
            val.setAccessibleName(display_label)
            val.setMinimumWidth(0)
            val.setWordWrap(key in self._full_width)

            cl.addWidget(lbl)
            cl.addWidget(val)
            self.labels[key] = lbl
            self.values[key] = val
            self._cells[key] = cell

        self._arrange(min(4, max(2, len(self._regular_keys))))

    def set_label(self, key: str, text: str) -> None:
        if key in self.labels:
            self.labels[key].setText(text)
            if key in self.values:
                self.values[key].setAccessibleName(text)

    def set_value(self, key: str, text: str) -> None:
        if key in self.values:
            rendered = text or "—"
            lbl = self.values[key]
            if lbl.text() != rendered:
                lbl.setText(rendered)

    def reset(self) -> None:
        for val in self.values.values():
            val.setText("—")

    def _arrange(self, columns: int) -> None:
        columns = max(1, min(4, columns))
        if self._columns == columns:
            return
        self._columns = columns
        while self.grid.count():
            self.grid.takeAt(0)
        for idx, key in enumerate(self._regular_keys):
            row, col = divmod(idx, columns)
            self.grid.addWidget(self._cells[key], row, col)
        next_row = (len(self._regular_keys) + columns - 1) // columns
        for offset, key in enumerate(self._full_keys):
            self.grid.addWidget(self._cells[key], next_row + offset, 0, 1, columns)
        for c in range(4):
            self.grid.setColumnStretch(c, 1 if c < columns else 0)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        w = event.size().width()
        n = len(self._regular_keys)
        if n >= 4:
            cols = 4 if w >= 500 else 2
        elif n == 3:
            cols = 3 if w >= 420 else 2
        else:
            cols = max(1, min(2, n))
        self._arrange(cols)


class StageProgressHeader(QWidget):
    """Shared stage progress header: indicator dot, wrapping title, percentage, subtitle, and progress bar."""

    def __init__(
        self,
        initial_title: str = "Preparing…",
        *,
        accessible_bar_name: str = "Progress",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(SPACING["xs"] + 2)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(SPACING["sm"])

        self.indicator = QFrame(self)
        self.indicator.setObjectName("transferIndicator")
        self.indicator.setFixedSize(8, 8)

        self.title_label = QLabel(initial_title, self)
        self.title_label.setObjectName("transferStatus")
        self.title_label.setWordWrap(True)
        self.title_label.setMinimumWidth(0)
        self.title_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        self.percent_label = QLabel("—", self)
        self.percent_label.setObjectName("transferPercentCompact")
        self.percent_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.percent_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.percent_label.setMinimumWidth(QFontMetrics(self.percent_label.font()).horizontalAdvance("100.0%") + 4)

        top.addWidget(self.indicator, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(self.title_label, 1)
        top.addWidget(self.percent_label, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(top)

        self.subtitle_label = QLabel("", self)
        self.subtitle_label.setObjectName("transferSummary")
        self.subtitle_label.setWordWrap(True)
        self.subtitle_label.setTextFormat(Qt.TextFormat.PlainText)
        self.subtitle_label.setMinimumWidth(0)
        self.subtitle_label.hide()
        root.addWidget(self.subtitle_label)

        self.bar = QProgressBar(self)
        self.bar.setObjectName("downloadTransfer")
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        self.bar.setAccessibleName(accessible_bar_name)
        root.addWidget(self.bar)

    def set_subtitle(self, text: str) -> None:
        cleaned = (text or "").strip()
        self.subtitle_label.setText(cleaned)
        self.subtitle_label.setVisible(bool(cleaned))

    def set_indeterminate(self, indeterminate: bool) -> None:
        if indeterminate:
            if self.bar.maximum() != 0:
                self.bar.setRange(0, 0)
        elif self.bar.maximum() != 1000:
            self.bar.setRange(0, 1000)
