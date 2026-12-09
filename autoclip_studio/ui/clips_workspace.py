from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QRect, QRectF, QSignalBlocker, QSize, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QColor, QImage, QKeySequence, QPainter, QPainterPath, QResizeEvent, QShortcut
from PySide6.QtMultimedia import QAudioDevice, QAudioOutput, QMediaDevices, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QMenu, QProgressBar, QPushButton, QRadioButton, QScrollArea,
    QSizePolicy, QSlider, QStackedWidget, QVBoxLayout, QWidget,
)

from ..clip_cleanup import resolve_clip_path
from ..diagnostics import LOG
from .clips_view import ClipThumbnailPreview, _format_duration
from .components import EmptyState
from .icons import lucide_icon
from .style import protect_from_wheel
from .theme import DARK_TOKENS, theme_manager
from .vector_text import draw_vector_text, unhinted_font_metrics


_PROBE_CACHE: dict[tuple[str, int], tuple[int, int, int]] = {}


def probe_clip_metrics(path_str: str) -> tuple[int, int, int]:
    """Return (width, height, file_bytes) for a clip file with mtime caching."""
    path = Path(path_str)
    try:
        stat = path.stat()
    except OSError:
        return (0, 0, 0)
    key = (str(path), stat.st_mtime_ns)
    if key in _PROBE_CACHE:
        return _PROBE_CACHE[key]
    width = height = 0
    try:
        import cv2
    except ImportError:
        return (0, 0, int(stat.st_size))
    cap = cv2.VideoCapture(str(path))
    try:
        if cap.isOpened():
            width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
            height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    finally:
        cap.release()
    result = (width, height, int(stat.st_size))
    if len(_PROBE_CACHE) > 512:
        _PROBE_CACHE.clear()
    _PROBE_CACHE[key] = result
    return result


def format_aspect_ratio(width: int, height: int) -> str:
    if width <= 0 or height <= 0:
        return "9:16"
    divisor = math.gcd(width, height)
    rw, rh = width // divisor, height // divisor
    if rw > 20 or rh > 20:
        ratio = width / height
        for label, target in (("9:16", 9 / 16), ("4:5", 4 / 5), ("1:1", 1.0), ("16:9", 16 / 9)):
            if abs(ratio - target) < 0.04:
                return label
        return f"{ratio:.2f}:1"
    return f"{rw}:{rh}"


def format_file_size(num_bytes: int) -> str:
    if num_bytes <= 0:
        return "—"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.0f} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


class _CroppedThumb(QWidget):
    """Lightweight cropped 9:16 thumbnail image with optional duration badge and missing-file placeholder."""

    def __init__(self, width: int, height: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(width, height)
        self._image = QImage()
        self._loading = False
        self._missing = False
        self._duration = ""

    def set_data(self, thumb_path: str, duration: float, *, loading: bool = False, missing: bool = False) -> None:
        self._loading = loading
        self._missing = missing
        self._duration = _format_duration(duration) if duration > 0 else ""
        if missing:
            self._image = QImage()
        else:
            path = Path(thumb_path) if thumb_path else None
            self._image = QImage(str(path)) if path and path.is_file() else QImage()
        self.update()

    def paintEvent(self, _event) -> None:
        t = theme_manager().tokens
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        bounds = QRectF(self.rect())
        clip = QPainterPath()
        clip.addRoundedRect(bounds, 8, 8)
        painter.setClipPath(clip)
        bg_hex = t["bg_elevated"] if self._image.isNull() else t["bg_player"]
        painter.fillRect(bounds, QColor(bg_hex))

        if self._missing:
            font = painter.font()
            font.setPixelSize(10 if bounds.width() < 90 else 12)
            font.setBold(True)
            painter.setFont(font)
            draw_vector_text(
                painter,
                bounds,
                Qt.AlignmentFlag.AlignCenter,
                "Missing\nfile",
                color=QColor(t["semantic_danger_fg"]),
                word_wrap=True,
            )
        elif not self._image.isNull():
            scale = max(bounds.width() / self._image.width(), bounds.height() / self._image.height())
            fitted = QRectF(0, 0, self._image.width() * scale, self._image.height() * scale)
            fitted.moveCenter(bounds.center())
            painter.drawImage(fitted, self._image)
        else:
            size = min(18, int(bounds.width() / 2))
            icon = lucide_icon("clock" if self._loading else "film", t["text_secondary"], size)
            target = QRect(0, 0, size, size)
            target.moveCenter(self.rect().center())
            icon.paint(painter, target)

        if self._duration:
            font = painter.font()
            font.setPixelSize(10)
            font.setBold(True)
            painter.setFont(font)
            tw = int(round(unhinted_font_metrics(font).horizontalAdvance(self._duration))) + 8
            badge = QRectF(bounds.width() - tw - 4, bounds.height() - 20, tw, 16)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(16, 17, 22, 220))
            painter.drawRoundedRect(badge, 4, 4)
            draw_vector_text(painter, badge, Qt.AlignmentFlag.AlignCenter, self._duration, color=QColor("#F5F5F7"))


class ClipLibraryCard(QFrame):
    """Dynamic-height SaaS clip card supporting List View, Grid View, Selection Mode, and Overflow Menu."""

    clicked = Signal(str)
    checked_toggled = Signal(str, bool)
    open_file_requested = Signal(str)
    open_folder_requested = Signal(str)
    delete_requested = Signal(str)
    publish_requested = Signal(str)

    def __init__(
        self,
        clip: dict,
        mode: str,
        status_text: str,
        *,
        loading: bool = False,
        selected: bool = False,
        selection_mode: bool = False,
        checked: bool = False,
        file_exists: bool | None = None,
        folder_exists: bool | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("clipLibraryCard")
        self.clip_id = str(clip["id"])
        resolved_path = resolve_clip_path(clip)
        clip_path = resolved_path or Path(str(clip.get("path") or ""))
        self._file_exists = bool(resolved_path and resolved_path.is_file()) if file_exists is None else bool(file_exists)
        self._folder_exists = bool(resolved_path and resolved_path.parent.is_dir()) if folder_exists is None else bool(folder_exists)
        self._missing = not self._file_exists
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"{clip['title']}\nFile: {clip_path.name if resolved_path else 'Missing path'}")
        self.setProperty("selected", "true" if selected else "false")
        self.setProperty("checked", "true" if (selection_mode and checked) else "false")

        t = theme_manager().tokens
        fg = t["text_primary"]
        muted_ico = t["text_secondary"]
        danger = t["semantic_danger_fg"]
        thumb_path = str(clip.get("thumbnail_path") or "")
        duration = float(clip.get("duration") or 0.0)
        score = int(clip.get("score") or 0)
        title = str(clip.get("title") or "Untitled clip")
        desc = str(clip.get("description") or "").strip()
        status_tone = "success" if status_text == "Ready" else ("danger" if status_text == "File missing" else "warning")

        self.select_checkbox = QCheckBox(self)
        self.select_checkbox.setAccessibleName(f"Select {title}")
        self.select_checkbox.setChecked(checked)
        self.select_checkbox.setVisible(selection_mode)
        self.select_checkbox.toggled.connect(self._on_checkbox_toggled)

        self.delete_btn = QPushButton(objectName="clipDeleteButton")
        self.delete_btn.setFixedSize(24, 24)
        self.delete_btn.setIcon(lucide_icon("trash-2", muted_ico, 14))
        self.delete_btn.setIconSize(QSize(14, 14))
        self.delete_btn.setToolTip("Delete clip")
        self.delete_btn.setAccessibleName(f"Delete {title}")
        self.delete_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.delete_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.delete_btn.clicked.connect(lambda: self.delete_requested.emit(self.clip_id))
        self.delete_btn.installEventFilter(self)

        # Keep QActions for compatibility with existing clip-card tests
        self.card_menu = QMenu(self)
        self.action_card_open = self.card_menu.addAction(
            lucide_icon("external-link", fg, 14), "Open File",
            lambda: self.open_file_requested.emit(self.clip_id),
        )
        self.action_card_folder = self.card_menu.addAction(
            lucide_icon("folder-open", fg, 14), "Open Folder",
            lambda: self.open_folder_requested.emit(self.clip_id),
        )
        self.action_card_delete = self.card_menu.addAction(
            lucide_icon("trash-2", danger, 14), "Delete Clip…",
            lambda: self.delete_requested.emit(self.clip_id),
        )
        self.action_card_open.setEnabled(self._file_exists)
        self.action_card_folder.setEnabled(self._folder_exists)
        self.overflow_btn = self.delete_btn

        if mode == "grid":
            self.setMinimumWidth(156)
            self.setMaximumWidth(230)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            root = QVBoxLayout(self)
            root.setContentsMargins(10, 10, 10, 10)
            root.setSpacing(6)

            top_ctrl = QHBoxLayout()
            top_ctrl.setContentsMargins(0, 0, 0, 0)
            top_ctrl.setSpacing(4)
            top_ctrl.addWidget(self.select_checkbox)
            top_ctrl.addStretch()
            top_ctrl.addWidget(self.delete_btn)
            root.addLayout(top_ctrl)

            thumb = _CroppedThumb(136, 188, self)
            thumb.set_data(thumb_path, duration, loading=loading, missing=self._missing)
            root.addWidget(thumb, alignment=Qt.AlignmentFlag.AlignCenter)

            title_lbl = QLabel(title, objectName="clipCardTitle")
            title_lbl.setWordWrap(True)
            title_lbl.setMinimumWidth(0)
            title_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            root.addWidget(title_lbl)

            badges = QHBoxLayout()
            badges.setSpacing(8)
            score_lbl = QLabel("Manual" if score < 0 else f"★ {score}", objectName="clipScoreBadge")
            status_lbl = QLabel(status_text, objectName="clipStatusBadge")
            status_lbl.setProperty("tone", status_tone)
            badges.addWidget(score_lbl)
            badges.addStretch()
            badges.addWidget(status_lbl)
            root.addLayout(badges)
            self.setMinimumHeight(root.sizeHint().height())
        else:
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            self.setMinimumWidth(0)
            root = QHBoxLayout(self)
            root.setContentsMargins(12, 11, 10, 11)
            root.setSpacing(10)

            root.addWidget(self.select_checkbox, 0, Qt.AlignmentFlag.AlignTop)
            thumb = _CroppedThumb(56, 100, self)
            thumb.set_data(thumb_path, duration, loading=loading, missing=self._missing)
            root.addWidget(thumb, 0, Qt.AlignmentFlag.AlignTop)

            info = QVBoxLayout()
            info.setContentsMargins(0, 0, 0, 0)
            info.setSpacing(5)

            top_row = QHBoxLayout()
            top_row.setContentsMargins(0, 0, 0, 0)
            top_row.setSpacing(8)
            title_lbl = QLabel(title, objectName="clipCardTitleList")
            title_lbl.setWordWrap(True)
            title_lbl.setMinimumWidth(0)
            title_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

            meta_row = QHBoxLayout()
            meta_row.setContentsMargins(0, 0, 0, 0)
            meta_row.setSpacing(8)
            score_lbl = QLabel("Manual" if score < 0 else f"★ {score}", objectName="clipScoreBadge")
            dur_lbl = QLabel(_format_duration(duration), objectName="clipDurationBadge")
            badge_text = "Pending" if status_text == "Thumbnail pending" else status_text
            status_lbl = QLabel(badge_text, objectName="clipStatusBadge")
            status_lbl.setProperty("tone", status_tone)
            if badge_text != status_text:
                status_lbl.setToolTip(status_text)

            for pill in (score_lbl, dur_lbl, status_lbl):
                pill.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
                meta_row.addWidget(pill, 0, Qt.AlignmentFlag.AlignVCenter)
            meta_row.addWidget(self.delete_btn, 0, Qt.AlignmentFlag.AlignVCenter)

            top_row.addWidget(title_lbl, 1)
            top_row.addLayout(meta_row)
            top_row.setAlignment(meta_row, Qt.AlignmentFlag.AlignTop)
            info.addLayout(top_row)

            if desc:
                preview_desc = desc if len(desc) <= 200 else (desc[:197].rstrip() + "…")
                desc_lbl = QLabel(preview_desc, objectName="muted")
                desc_lbl.setWordWrap(True)
                desc_lbl.setMinimumWidth(0)
                desc_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
                info.addWidget(desc_lbl)

            root.addLayout(info, 1)

    def _on_checkbox_toggled(self, checked: bool) -> None:
        self.set_checked(checked)
        self.checked_toggled.emit(self.clip_id, checked)

    def eventFilter(self, watched, event) -> bool:
        if watched is self.delete_btn:
            etype = event.type()
            if etype == event.Type.Enter:
                self.delete_btn.setIcon(lucide_icon("trash-2", theme_manager().tokens["semantic_danger_fg"], 14))
            elif etype == event.Type.Leave:
                self.delete_btn.setIcon(lucide_icon("trash-2", theme_manager().tokens["text_secondary"], 14))
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            child = self.childAt(event.position().toPoint())
            if child is self.select_checkbox or child is self.delete_btn:
                super().mousePressEvent(event)
                return
            self.clicked.emit(self.clip_id)
        super().mousePressEvent(event)

    def set_selection_mode(self, enabled: bool) -> None:
        self.select_checkbox.setVisible(enabled)
        self.set_checked(self.select_checkbox.isChecked() if enabled else False)

    def set_checked(self, checked: bool) -> None:
        show_checked = bool(checked and self.select_checkbox.isVisible())
        if self.select_checkbox.isChecked() != bool(checked):
            with QSignalBlocker(self.select_checkbox):
                self.select_checkbox.setChecked(bool(checked))
        val = "true" if show_checked else "false"
        if self.property("checked") != val:
            self.setProperty("checked", val)
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()

    def set_selected(self, selected: bool) -> None:
        val = "true" if selected else "false"
        if self.property("selected") != val:
            self.setProperty("selected", val)
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()


class ClipDeleteDialog(QDialog):
    """Safety-first confirmation dialog separating Record-Only Removal from OS Trash Deletion."""

    def __init__(self, clips: list[dict], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setModal(True)
        self.delete_files = False
        self.clips = clips

        existing_count = sum(1 for c in clips if Path(str(c.get("path") or "")).is_file())
        missing_count = len(clips) - existing_count
        plural = "clip" if len(clips) == 1 else "clips"
        self.setWindowTitle(f"Remove {len(clips)} {plural}?")
        self.setMinimumWidth(420)
        self.setMaximumWidth(520)

        t = theme_manager().tokens
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        heading = QLabel(
            f"Confirm removal of {len(clips)} selected {plural}",
            objectName="sectionTitle",
        )
        heading.setWordWrap(True)
        layout.addWidget(heading)

        stats_box = QFrame(objectName="summaryPill")
        stats_lay = QVBoxLayout(stats_box)
        stats_lay.setContentsMargins(12, 10, 12, 10)
        stats_lay.setSpacing(4)
        stats_lay.addWidget(QLabel(f"Selected clips: {len(clips)}"))
        stats_lay.addWidget(QLabel(f"Existing exported media files: {existing_count}"))
        stats_lay.addWidget(QLabel(f"Missing-file records: {missing_count}"))
        layout.addWidget(stats_box)

        if existing_count > 0:
            group = QButtonGroup(self)
            self.radio_library_only = QRadioButton("Remove from Library only (keep .mp4 files on disk)")
            self.radio_delete_files = QRadioButton("Delete Clip Files (move generated .mp4 & clip thumbnails to Trash / Recycle Bin)")
            self.radio_library_only.setChecked(True)
            group.addButton(self.radio_library_only)
            group.addButton(self.radio_delete_files)
            layout.addWidget(self.radio_library_only)
            layout.addWidget(self.radio_delete_files)
            self.radio_library_only.toggled.connect(self._sync_confirm_style)
        else:
            self.radio_library_only = None
            self.radio_delete_files = None
            clean_note = QLabel(
                "All selected entries are missing on disk. Confirm to remove their stale records "
                "and any unused clip-specific thumbnails from your library.",
                objectName="muted",
            )
            clean_note.setWordWrap(True)
            layout.addWidget(clean_note)

        guard_note = QLabel(
            "Protected files never deleted: original source videos, shared downloads, "
            "shared transcripts, other clips, and project folders.",
            objectName="clipGuardNote",
        )
        guard_note.setWordWrap(True)
        layout.addWidget(guard_note)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self.reject)
        self.confirm_btn = QPushButton(
            "Clean Up Records" if existing_count == 0 else "Remove from Library",
            objectName="primary" if existing_count == 0 else "dangerSolid",
        )
        self.confirm_btn.clicked.connect(self._on_confirm)
        buttons.addWidget(self.cancel_btn)
        buttons.addWidget(self.confirm_btn)
        layout.addLayout(buttons)

        if existing_count > 0:
            self._sync_confirm_style()

    def _sync_confirm_style(self) -> None:
        deleting_files = bool(self.radio_delete_files and self.radio_delete_files.isChecked())
        self.confirm_btn.setText("Delete Clip Files" if deleting_files else "Remove from Library")
        self.confirm_btn.setObjectName("dangerSolid" if deleting_files else "primary")
        self.confirm_btn.style().unpolish(self.confirm_btn)
        self.confirm_btn.style().polish(self.confirm_btn)

    def _on_confirm(self) -> None:
        self.delete_files = True if self.radio_delete_files is None else self.radio_delete_files.isChecked()
        self.accept()


class ClipLibraryPanel(QWidget):
    """Master pane with summary metrics, search/sort/view toolbar, bulk selection mode, and vertical-only clip cards."""

    clip_selected = Signal(dict)
    export_all_requested = Signal()
    open_clip_requested = Signal(dict)
    open_clip_folder_requested = Signal(dict)
    delete_clips_requested = Signal(list)
    publish_clips_requested = Signal(list)
    translate_clips_requested = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumWidth(280)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._all_clips: list[dict] = []
        self._filtered_clips: list[dict] = []
        self._busy_ids: set[str] = set()
        self._checked_ids: set[str] = set()
        self._selection_mode = False
        self._selected_id: str | None = None
        self._project_filter_id: str | None = None
        self._project_filter_title: str = ""
        self._view_mode = "list"
        self._cards: dict[str, ClipLibraryCard] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        # Compact summary strip
        summary_row = QHBoxLayout()
        summary_row.setSpacing(8)
        self.summary_count = self._summary_pill("Total clips", "0")
        self.summary_duration = self._summary_pill("Duration", "00:00")
        self.summary_score = self._summary_pill("Avg score", "—")
        for pill in (self.summary_count, self.summary_duration, self.summary_score):
            summary_row.addWidget(pill, 1)
        root.addLayout(summary_row)

        # Optional active project filter chip (triggered from Job Completed popup / queue row)
        self.project_filter_bar = QFrame(objectName="summaryPill")
        pf_lay = QHBoxLayout(self.project_filter_bar)
        pf_lay.setContentsMargins(10, 6, 10, 6)
        pf_lay.setSpacing(8)
        self.project_filter_label = QLabel("", objectName="muted")
        self.project_filter_label.setWordWrap(True)
        self.project_filter_clear_btn = QPushButton("Show All Clips")
        self.project_filter_clear_btn.clicked.connect(self.clear_project_filter)
        pf_lay.addWidget(self.project_filter_label, 1)
        pf_lay.addWidget(self.project_filter_clear_btn)
        self.project_filter_bar.hide()
        root.addWidget(self.project_filter_bar)

        # Functional toolbar
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search clips…")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setAccessibleName("Search generated clips")
        self._search_action = self.search_input.addAction(
            lucide_icon("search", theme_manager().tokens["text_secondary"], 14),
            QLineEdit.ActionPosition.LeadingPosition,
        )
        self.search_input.textChanged.connect(self._rebuild_cards)

        self.sort_combo = protect_from_wheel(QComboBox())
        self.sort_combo.addItems(["Newest first", "Highest score", "Longest duration", "Title (A–Z)"])
        self.sort_combo.setAccessibleName("Sort generated clips")
        self.sort_combo.currentIndexChanged.connect(self._rebuild_cards)

        self.list_view_btn = QPushButton(objectName="viewToggle")
        self.list_view_btn.setFixedSize(30, 32)
        self.list_view_btn.setIconSize(QSize(14, 14))
        self.list_view_btn.setToolTip("List View")
        self.list_view_btn.setAccessibleName("List View")
        self.list_view_btn.setCheckable(True)
        self.list_view_btn.setChecked(True)
        self.list_view_btn.clicked.connect(lambda: self.set_view_mode("list"))

        self.grid_view_btn = QPushButton(objectName="viewToggle")
        self.grid_view_btn.setFixedSize(30, 32)
        self.grid_view_btn.setIconSize(QSize(14, 14))
        self.grid_view_btn.setToolTip("Grid View")
        self.grid_view_btn.setAccessibleName("Grid View")
        self.grid_view_btn.setCheckable(True)
        self.grid_view_btn.clicked.connect(lambda: self.set_view_mode("grid"))

        self.select_clips_btn = QPushButton("Select Clips", objectName="compactButton")
        self.select_clips_btn.setIconSize(QSize(13, 13))
        self.select_clips_btn.setCheckable(True)
        self.select_clips_btn.setAccessibleName("Toggle clip selection mode")
        self.select_clips_btn.toggled.connect(self.set_selection_mode)
        self.select_clips_btn.setEnabled(False)

        self.export_all_btn = QPushButton("Export All", objectName="compactButton")
        self.export_all_btn.setIconSize(QSize(13, 13))
        self.export_all_btn.clicked.connect(self.export_all_requested.emit)
        self.export_all_btn.setEnabled(False)

        toolbar.addWidget(self.search_input, 2)
        toolbar.addWidget(self.sort_combo, 1)
        root.addLayout(toolbar)

        controls_row = QHBoxLayout()
        controls_row.setSpacing(5)
        controls_row.addWidget(self.list_view_btn)
        controls_row.addWidget(self.grid_view_btn)
        controls_row.addStretch()
        controls_row.addWidget(self.select_clips_btn)
        controls_row.addWidget(self.export_all_btn)
        root.addLayout(controls_row)

        # Compact bulk selection action bar (shown only while selection mode is active)
        self.selection_bar = QFrame(objectName="selectionToolbar")
        sel_outer = QVBoxLayout(self.selection_bar)
        sel_outer.setContentsMargins(10, 8, 10, 8)
        sel_outer.setSpacing(6)

        sel_top = QHBoxLayout()
        sel_top.setSpacing(6)
        self.selection_count_label = QLabel("0 selected")
        self.selection_count_label.setStyleSheet("font-weight: 500;")
        self.clear_selection_btn = QPushButton("Clear Selection")
        self.clear_selection_btn.clicked.connect(self.clear_checked)
        self.done_selection_btn = QPushButton("Done", objectName="primary")
        self.done_selection_btn.clicked.connect(lambda: self.set_selection_mode(False))
        sel_top.addWidget(self.selection_count_label)
        sel_top.addStretch()
        sel_top.addWidget(self.clear_selection_btn)
        sel_top.addWidget(self.done_selection_btn)
        sel_outer.addLayout(sel_top)

        sel_bot = QHBoxLayout()
        sel_bot.setSpacing(6)
        self.select_all_btn = QPushButton("Select All")
        self.select_all_btn.clicked.connect(self.select_all_visible)
        self.bulk_more_btn = QPushButton(objectName="iconButton")
        self.bulk_more_btn.setFixedSize(30, 28)
        self.bulk_more_btn.setToolTip("Bulk actions")
        self.bulk_more_btn.setAccessibleName("Bulk clip actions")

        self.bulk_menu = QMenu(self.bulk_more_btn)
        self.action_select_missing = self.bulk_menu.addAction("Select Missing Files", self.select_missing_files)
        self.action_select_entire = self.bulk_menu.addAction("Select All in Entire Library", self.select_all_in_library)
        self.action_bulk_translate = self.bulk_menu.addAction(
            "Translate Metadata to Indonesian", self._emit_bulk_translate,
        )
        self.bulk_menu.addSeparator()
        self.action_bulk_delete = self.bulk_menu.addAction("Delete Selected Clips…", self._emit_bulk_delete)
        self.action_bulk_clear = self.bulk_menu.addAction("Clear Selection", self.clear_checked)
        self.bulk_more_btn.setMenu(self.bulk_menu)

        sel_bot.addWidget(self.select_all_btn)
        sel_bot.addStretch()
        self.publish_selected_btn = QPushButton("Publish Selected")
        self.publish_selected_btn.clicked.connect(self._emit_bulk_publish)
        sel_bot.addWidget(self.publish_selected_btn)
        sel_bot.addWidget(self.bulk_more_btn)
        sel_outer.addLayout(sel_bot)

        self.selection_bar.hide()
        root.addWidget(self.selection_bar)

        self.apply_theme()

        # Independently scrollable vertical-only library (ZERO horizontal scrollbar!)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._container = QWidget()
        self._container.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        self._container_layout = QVBoxLayout(self._container)
        self._container_layout.setContentsMargins(0, 0, 4, 0)
        self._container_layout.setSpacing(8)
        self.scroll.setWidget(self._container)
        root.addWidget(self.scroll, 1)

    @staticmethod
    def _summary_pill(label: str, value: str) -> QFrame:
        pill = QFrame(objectName="summaryPill")
        lay = QVBoxLayout(pill)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(2)
        lay.addWidget(QLabel(label, objectName="muted"))
        val = QLabel(value, objectName="summaryValue")
        lay.addWidget(val)
        return pill

    def apply_theme(self, _resolved: str = "") -> None:
        t = theme_manager().tokens
        fg = t["text_primary"]
        danger = t["semantic_danger_fg"]
        self.list_view_btn.setIcon(lucide_icon("list", fg, 15))
        self.grid_view_btn.setIcon(lucide_icon("grid", fg, 15))
        self.select_clips_btn.setIcon(lucide_icon("check", fg, 14))
        self.export_all_btn.setIcon(lucide_icon("download", fg, 15))
        self.bulk_more_btn.setIcon(lucide_icon("more-horizontal", fg, 15))
        self.publish_selected_btn.setIcon(lucide_icon("send", fg, 14))
        self.action_select_missing.setIcon(lucide_icon("alert-circle", fg, 14))
        self.action_select_entire.setIcon(lucide_icon("check", fg, 14))
        self.action_bulk_translate.setIcon(lucide_icon("globe", fg, 14))
        self.action_bulk_delete.setIcon(lucide_icon("trash-2", danger, 14))
        self.action_bulk_clear.setIcon(lucide_icon("x", fg, 14))
        if hasattr(self, "_search_action"):
            self._search_action.setIcon(lucide_icon("search", t["text_secondary"], 14))
        if self._all_clips:
            self._rebuild_cards(emit_selected=False)

    def filter_by_project(self, project_id: str, project_title: str = "") -> None:
        self._project_filter_id = str(project_id) if project_id else None
        self._project_filter_title = project_title or project_id
        if self._project_filter_id:
            self.project_filter_label.setText(f"Showing clips from: {self._project_filter_title}")
            self.project_filter_bar.show()
        else:
            self.project_filter_bar.hide()
        self._rebuild_cards()

    def clear_project_filter(self) -> None:
        self._project_filter_id = None
        self._project_filter_title = ""
        self.project_filter_bar.hide()
        self._rebuild_cards()

    def set_view_mode(self, mode: str) -> None:
        normalized = "grid" if mode == "grid" else "list"
        self.list_view_btn.setChecked(normalized == "list")
        self.grid_view_btn.setChecked(normalized == "grid")
        if self._view_mode != normalized:
            self._view_mode = normalized
            self._rebuild_cards(emit_selected=False)

    def set_selection_mode(self, enabled: bool) -> None:
        flag = bool(enabled)
        if self._selection_mode == flag:
            return
        self._selection_mode = flag
        if not flag:
            self._checked_ids.clear()
        with QSignalBlocker(self.select_clips_btn):
            self.select_clips_btn.setChecked(flag)
        self.selection_bar.setVisible(flag)
        for cid, card in self._cards.items():
            card.set_selection_mode(flag)
            card.set_checked(flag and cid in self._checked_ids)
        self._sync_selection_controls()

    def set_clips(self, clips: list[dict], *, busy_ids: set[str] | None = None) -> None:
        self._all_clips = list(clips)
        valid = {str(c["id"]) for c in self._all_clips}
        self._checked_ids &= valid
        if busy_ids is not None:
            self._busy_ids = set(busy_ids)
        self._update_summary()
        self._rebuild_cards()

    def refresh_file_availability(self) -> None:
        """Re-check actual filesystem state for clips and thumbnails without altering DB rows."""
        _PROBE_CACHE.clear()
        self._rebuild_cards(emit_selected=False)

    def set_clip_busy(self, clip_id: str, busy: bool) -> None:
        if busy:
            self._busy_ids.add(clip_id)
        else:
            self._busy_ids.discard(clip_id)
        self._rebuild_cards(emit_selected=False)

    def _update_summary(self) -> None:
        source = [
            c for c in self._all_clips
            if not self._project_filter_id or str(c.get("project_id") or "") == self._project_filter_id
        ]
        total = len(source)
        total_dur = sum(float(c.get("duration") or 0.0) for c in source)
        scores = [int(c.get("score") or 0) for c in source if int(c.get("score") or 0) >= 0]
        avg_score = round(sum(scores) / len(scores)) if scores else 0
        self.summary_count.findChild(QLabel, "summaryValue").setText(str(total))
        self.summary_duration.findChild(QLabel, "summaryValue").setText(_format_duration(total_dur))
        self.summary_score.findChild(QLabel, "summaryValue").setText(f"{avg_score}/100" if scores else "—")
        has_any = len(self._all_clips) > 0
        self.export_all_btn.setEnabled(has_any)
        self.select_clips_btn.setEnabled(has_any)
        if not has_any and self._selection_mode:
            self.set_selection_mode(False)

    def _sorted_filtered(self) -> list[dict]:
        query = self.search_input.text().strip().lower()
        items = [
            c for c in self._all_clips
            if (not self._project_filter_id or str(c.get("project_id") or "") == self._project_filter_id)
            and (
                not query
                or query in str(c.get("title", "")).lower()
                or query in str(c.get("description", "")).lower()
            )
        ]
        sort_idx = self.sort_combo.currentIndex()
        if sort_idx == 1:
            items.sort(key=lambda c: int(c.get("score") or 0), reverse=True)
        elif sort_idx == 2:
            items.sort(key=lambda c: float(c.get("duration") or 0.0), reverse=True)
        elif sort_idx == 3:
            items.sort(key=lambda c: str(c.get("title") or "").lower())
        else:
            items.sort(key=lambda c: str(c.get("created_at") or ""), reverse=True)
        return items

    def _clip_status(self, clip: dict) -> tuple[str, bool, bool, bool]:
        clip_path = resolve_clip_path(clip)
        file_exists = bool(clip_path and clip_path.is_file())
        folder_exists = bool(clip_path and clip_path.parent.is_dir())
        if not file_exists:
            return "File missing", False, False, folder_exists
        if clip["id"] in self._busy_ids:
            return "Generating…", True, True, folder_exists
        thumb_path = Path(clip.get("thumbnail_path") or "")
        if thumb_path.is_file():
            return "Ready", False, True, folder_exists
        return "Thumbnail pending", True, True, folder_exists

    def _clear_container(self) -> None:
        self._cards.clear()
        while self._container_layout.count():
            item = self._container_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
            elif item.layout():
                self._clear_sublayout(item.layout())

    @staticmethod
    def _clear_sublayout(lay) -> None:
        while lay.count():
            child = lay.takeAt(0)
            widget = child.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
            elif child.layout():
                ClipLibraryPanel._clear_sublayout(child.layout())

    def _rebuild_cards(self, *, emit_selected: bool = True) -> None:
        self._clear_container()
        self._container.setMinimumHeight(0)
        self._update_summary()
        self._filtered_clips = self._sorted_filtered()

        if not self._filtered_clips:
            filtering = bool(self._all_clips)
            empty = EmptyState(
                "search" if filtering else "film",
                "No clips match your filter" if filtering else "No generated clips yet",
                "Clear the search or change the project filter."
                if filtering else "Generate shorts from a video in Project.",
            )
            self._container_layout.addWidget(empty)
            self._container_layout.addStretch()
            self._selected_id = None
            self._sync_selection_controls()
            self.clip_selected.emit({})
            return

        valid_ids = {str(c["id"]) for c in self._filtered_clips}
        if self._selected_id not in valid_ids:
            self._selected_id = str(self._filtered_clips[0]["id"])
            emit_selected = True

        def _wire_card(card: ClipLibraryCard) -> None:
            card.clicked.connect(self.select_clip_by_id)
            card.checked_toggled.connect(self._on_card_checked)
            card.open_file_requested.connect(self._on_card_open_file)
            card.open_folder_requested.connect(self._on_card_open_folder)
            card.delete_requested.connect(self._on_card_delete)
            card.publish_requested.connect(self._on_card_publish)

        if self._view_mode == "grid":
            grid_host = QWidget()
            grid_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            grid = QGridLayout(grid_host)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setSpacing(10)
            cols = max(1, (self.scroll.viewport().width() - 8) // 170)
            for idx, clip in enumerate(self._filtered_clips):
                cid = str(clip["id"])
                status, loading, f_exists, d_exists = self._clip_status(clip)
                card = ClipLibraryCard(
                    clip, "grid", status, loading=loading,
                    selected=(cid == self._selected_id),
                    selection_mode=self._selection_mode,
                    checked=(cid in self._checked_ids),
                    file_exists=f_exists,
                    folder_exists=d_exists,
                )
                _wire_card(card)
                self._cards[cid] = card
                r, c = divmod(idx, cols)
                grid.addWidget(card, r, c)
            for col_i in range(cols):
                grid.setColumnStretch(col_i, 1)
            grid.activate()
            grid_min_h = max(0, grid.minimumSize().height())
            if grid_min_h > 0:
                grid_host.setMinimumHeight(grid_min_h)
            self._container_layout.addWidget(grid_host)
        else:
            for clip in self._filtered_clips:
                cid = str(clip["id"])
                status, loading, f_exists, d_exists = self._clip_status(clip)
                card = ClipLibraryCard(
                    clip, "list", status, loading=loading,
                    selected=(cid == self._selected_id),
                    selection_mode=self._selection_mode,
                    checked=(cid in self._checked_ids),
                    file_exists=f_exists,
                    folder_exists=d_exists,
                )
                _wire_card(card)
                self._cards[cid] = card
                self._container_layout.addWidget(card)

        self._container_layout.addStretch(1)
        self._container_layout.activate()
        target_h = max(0, self._container_layout.minimumSize().height())
        if target_h > 0:
            self._container.setMinimumHeight(target_h)
        self._container.resize(
            max(1, self.scroll.viewport().width()),
            max(self.scroll.viewport().height(), target_h),
        )
        self._container.adjustSize()
        self._container.updateGeometry()
        self._sync_selection_controls()
        if emit_selected:
            current = self.selected_clip()
            if current:
                self.clip_selected.emit(current)

    def _on_card_checked(self, clip_id: str, checked: bool) -> None:
        if checked:
            self._checked_ids.add(clip_id)
        else:
            self._checked_ids.discard(clip_id)
        self._sync_selection_controls()

    def _clip_by_id(self, clip_id: str) -> dict | None:
        return next((c for c in self._all_clips if str(c.get("id")) == clip_id), None)

    def _on_card_open_file(self, clip_id: str) -> None:
        clip = self._clip_by_id(clip_id)
        if clip:
            self.open_clip_requested.emit(clip)

    def _on_card_open_folder(self, clip_id: str) -> None:
        clip = self._clip_by_id(clip_id)
        if clip:
            self.open_clip_folder_requested.emit(clip)

    def _on_card_delete(self, clip_id: str) -> None:
        clip = self._clip_by_id(clip_id)
        if clip:
            self.delete_clips_requested.emit([clip])

    def _on_card_publish(self, clip_id: str) -> None:
        if clip := self._clip_by_id(clip_id):
            self.publish_clips_requested.emit([clip])

    def _emit_bulk_publish(self) -> None:
        if selected := self.checked_clips():
            self.publish_clips_requested.emit(selected)

    def _emit_bulk_translate(self) -> None:
        if selected := self.checked_clips():
            self.translate_clips_requested.emit(selected)

    def _emit_bulk_delete(self) -> None:
        selected = self.checked_clips()
        if selected:
            self.delete_clips_requested.emit(selected)

    def _sync_selection_controls(self) -> None:
        visible_count = len(self._filtered_clips)
        all_count = len(self._all_clips)
        filtered_active = bool(self.search_input.text().strip() or self._project_filter_id) and (visible_count != all_count)
        checked_count = len(self._checked_ids)
        missing_visible = sum(
            1 for c in self._filtered_clips
            if not ((rp := resolve_clip_path(c)) is not None and rp.is_file())
        )
        self.selection_count_label.setText(f"{checked_count} selected")
        self.select_all_btn.setText(f"Select Visible ({visible_count})" if filtered_active else "Select All")
        self.select_all_btn.setToolTip(
            "Select only clips matching the active search/project filter." if filtered_active
            else "Select every clip in the library."
        )
        self.select_all_btn.setEnabled(visible_count > 0)
        self.clear_selection_btn.setEnabled(checked_count > 0)
        self.action_select_missing.setText(
            f"Select Missing Files ({missing_visible})" if missing_visible else "Select Missing Files"
        )
        self.action_select_missing.setEnabled(missing_visible > 0)
        self.action_select_entire.setVisible(filtered_active)
        self.action_select_entire.setText(f"Select All in Library ({all_count})")
        self.publish_selected_btn.setEnabled(checked_count > 0)
        self.action_bulk_translate.setEnabled(checked_count > 0)
        self.action_bulk_delete.setEnabled(checked_count > 0)
        self.action_bulk_clear.setEnabled(checked_count > 0)

    def select_all_visible(self) -> None:
        if not self._selection_mode:
            self.set_selection_mode(True)
        for clip in self._filtered_clips:
            cid = str(clip["id"])
            self._checked_ids.add(cid)
            if cid in self._cards:
                self._cards[cid].set_checked(True)
        self._sync_selection_controls()

    def select_all_in_library(self) -> None:
        if not self._selection_mode:
            self.set_selection_mode(True)
        for clip in self._all_clips:
            cid = str(clip["id"])
            self._checked_ids.add(cid)
            if cid in self._cards:
                self._cards[cid].set_checked(True)
        self._sync_selection_controls()

    def select_missing_files(self) -> None:
        if not self._selection_mode:
            self.set_selection_mode(True)
        for clip in self._filtered_clips:
            cid = str(clip["id"])
            rp = resolve_clip_path(clip)
            if not (rp is not None and rp.is_file()):
                self._checked_ids.add(cid)
                if cid in self._cards:
                    self._cards[cid].set_checked(True)
        self._sync_selection_controls()

    def clear_checked(self) -> None:
        self._checked_ids.clear()
        for card in self._cards.values():
            card.set_checked(False)
        self._sync_selection_controls()

    def checked_clip_ids(self) -> list[str]:
        return [str(c["id"]) for c in self._all_clips if str(c["id"]) in self._checked_ids]

    def checked_clips(self) -> list[dict]:
        return [c for c in self._all_clips if str(c["id"]) in self._checked_ids]

    def sync_after_deletion(self, deleted_ids: set[str]) -> None:
        self._checked_ids -= deleted_ids
        if self._selected_id in deleted_ids:
            self._selected_id = None
        if not self._checked_ids and not self._all_clips:
            self.set_selection_mode(False)
        self._sync_selection_controls()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if self._view_mode == "grid" and self._filtered_clips:
            self._rebuild_cards(emit_selected=False)

    def select_clip(self, clip_id: str) -> None:
        self.select_clip_by_id(clip_id)

    def select_clip_by_id(self, clip_id: str) -> None:
        self._selected_id = clip_id
        for cid, card in self._cards.items():
            card.set_selected(cid == clip_id)
        clip = self.selected_clip()
        if clip:
            self.clip_selected.emit(clip)

    def select_relative(self, delta: int) -> None:
        if not self._filtered_clips:
            return
        ids = [str(c["id"]) for c in self._filtered_clips]
        try:
            idx = ids.index(self._selected_id or "")
        except ValueError:
            idx = 0
        target = (idx + delta) % len(ids)
        self.select_clip_by_id(ids[target])

    def select_row(self, index: int) -> None:
        if 0 <= index < len(self._filtered_clips):
            self.select_clip_by_id(str(self._filtered_clips[index]["id"]))

    def selected_clip(self) -> dict | None:
        if not self._selected_id:
            return None
        return next((c for c in self._filtered_clips if str(c["id"]) == self._selected_id), None)

    def card_count(self) -> int:
        return len(self._filtered_clips)


class _SelectableDescriptionLabel(QLabel):
    """Word-wrapped plain-text label with mouse/keyboard selection, Ctrl/Cmd+C, and full context menu."""

    def __init__(self, text: str = "", *, full_text_provider: Callable[[], str] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._full_text_provider = full_text_provider
        self.setObjectName("muted")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setMinimumWidth(0)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setCursor(Qt.CursorShape.IBeamCursor)
        self.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )

    def _copy_selection(self) -> None:
        selected = self.selectedText().replace("\u2029", "\n")
        if selected:
            QApplication.clipboard().setText(selected)

    def _select_all(self) -> None:
        content = self.text()
        if content:
            self.setSelection(0, len(content))

    def _copy_full(self) -> None:
        full = (self._full_text_provider() if self._full_text_provider else "") or self.text()
        if full:
            QApplication.clipboard().setText(full.replace("\u2029", "\n"))

    def keyPressEvent(self, event) -> None:
        if event.matches(QKeySequence.StandardKey.Copy):
            self._copy_selection()
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.SelectAll):
            self._select_all()
            event.accept()
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event) -> None:
        t = theme_manager().tokens
        fg = t["text_primary"]
        menu = QMenu(self)
        act_copy = menu.addAction(lucide_icon("copy", fg, 14), "Copy")
        act_copy.setEnabled(self.hasSelectedText())
        act_copy.triggered.connect(self._copy_selection)

        full_text = (self._full_text_provider() if self._full_text_provider else "").strip()
        if full_text:
            act_copy_all = menu.addAction(lucide_icon("copy", fg, 14), "Copy Full Description")
            act_copy_all.triggered.connect(self._copy_full)

        menu.addSeparator()
        act_sel_all = menu.addAction("Select All")
        act_sel_all.setEnabled(bool(self.text()))
        act_sel_all.triggered.connect(self._select_all)
        menu.exec(event.globalPos())


class AspectVideoStage(QFrame):
    """Centered 9:16 video/thumbnail stage with intentional dark viewport and zero distortion."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("playerStage")
        self.setMinimumSize(200, 240)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._aspect = 9.0 / 16.0

        self.stack = QStackedWidget(self)
        self.thumb_preview = ClipThumbnailPreview()
        self.video_widget = QVideoWidget()
        self.video_widget.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
        self.stack.addWidget(self.thumb_preview)
        self.stack.addWidget(self.video_widget)

    def set_aspect_ratio(self, width: int, height: int) -> None:
        if width > 0 and height > 0:
            self._aspect = width / float(height)
        else:
            self._aspect = 9.0 / 16.0
        self._layout_stage()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._layout_stage()

    def _layout_stage(self) -> None:
        pad = 6
        avail_w = max(80, self.width() - pad * 2)
        avail_h = max(80, self.height() - pad * 2)
        if avail_w / avail_h > self._aspect:
            h = avail_h
            w = int(round(h * self._aspect))
        else:
            w = avail_w
            h = int(round(w / max(0.1, self._aspect)))
        x = (self.width() - w) // 2
        y = (self.height() - h) // 2
        self.stack.setGeometry(x, y, w, h)


class _FullscreenPlayerWindow(QWidget):
    """Dedicated native fullscreen Qt Multimedia window sharing the single QMediaPlayer cleanly."""

    exited = Signal()

    def __init__(
        self,
        player: QMediaPlayer,
        audio_output: QAudioOutput,
        on_toggle_play: Callable[[], None],
        on_toggle_mute: Callable[[], None],
        on_volume: Callable[[int], None],
        on_seek: Callable[[int], None],
    ) -> None:
        super().__init__(None, Qt.WindowType.Window)
        dt = DARK_TOKENS
        self.setWindowTitle("AutoClip Studio — Fullscreen Preview")
        self.setStyleSheet(f"background-color: {dt['bg_player']}; color: {dt['text_primary']};")
        self._player = player
        self._audio = audio_output
        self._on_toggle_play = on_toggle_play
        self._on_seek = on_seek
        self._seeking = False
        self._closed = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.video_widget = QVideoWidget(self)
        self.video_widget.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
        self.video_widget.setStyleSheet(f"background-color: {dt['bg_player']};")
        layout.addWidget(self.video_widget, 1)

        # Clean bottom control bar (never overlapping video frames!)
        bar = QFrame()
        bar.setStyleSheet(f"background-color: {dt['bg_canvas']}; border-top: 1px solid {dt['border_subtle']};")
        bar_lay = QVBoxLayout(bar)
        bar_lay.setContentsMargins(18, 10, 18, 12)
        bar_lay.setSpacing(8)

        tl = QHBoxLayout()
        tl.setSpacing(10)
        self.time_current = QLabel("00:00")
        self.time_current.setStyleSheet(f"color: {dt['text_secondary']}; font-size: 12px;")
        self.seek_slider = protect_from_wheel(QSlider(Qt.Orientation.Horizontal))
        self.seek_slider.setRange(0, max(0, player.duration()))
        self.seek_slider.setValue(max(0, player.position()))
        self.seek_slider.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.seek_slider.sliderReleased.connect(self._finish_seek)
        self.seek_slider.sliderMoved.connect(lambda pos: self.time_current.setText(_format_duration(pos / 1000.0)))
        self.time_total = QLabel(_format_duration(player.duration() / 1000.0))
        self.time_total.setStyleSheet(f"color: {dt['text_secondary']}; font-size: 12px;")
        tl.addWidget(self.time_current)
        tl.addWidget(self.seek_slider, 1)
        tl.addWidget(self.time_total)
        bar_lay.addLayout(tl)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(10)
        self.play_btn = QPushButton()
        self.play_btn.setFixedSize(36, 32)
        self.play_btn.clicked.connect(on_toggle_play)
        self.mute_btn = QPushButton()
        self.mute_btn.setFixedSize(36, 32)
        self.mute_btn.clicked.connect(on_toggle_mute)
        self.vol_slider = protect_from_wheel(QSlider(Qt.Orientation.Horizontal))
        self.vol_slider.setRange(0, 100)
        self.vol_slider.setValue(int(round(audio_output.volume() * 100)))
        self.vol_slider.setFixedWidth(96)
        self.vol_slider.valueChanged.connect(on_volume)
        self.exit_btn = QPushButton("Exit Fullscreen")
        self.exit_btn.setIcon(lucide_icon("minimize", dt["text_primary"], 15))
        self.exit_btn.clicked.connect(self.close)
        ctrl.addWidget(self.play_btn)
        ctrl.addStretch()
        ctrl.addWidget(self.mute_btn)
        ctrl.addWidget(self.vol_slider)
        ctrl.addWidget(self.exit_btn)
        bar_lay.addLayout(ctrl)
        layout.addWidget(bar)

        self.sync_icons()

        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, activated=self.close)
        QShortcut(QKeySequence(Qt.Key.Key_F), self, activated=self.close)
        QShortcut(QKeySequence(Qt.Key.Key_Space), self, activated=on_toggle_play)

    def sync_icons(self) -> None:
        fg = DARK_TOKENS["text_primary"]
        playing = self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        self.play_btn.setIcon(lucide_icon("pause" if playing else "play", fg, 16))
        muted = self._audio.isMuted() or self._audio.volume() <= 0.001
        self.mute_btn.setIcon(lucide_icon("volume-x" if muted else "volume-2", fg, 15))

    def sync_volume(self, volume_pct: int) -> None:
        clamped = max(0, min(100, int(volume_pct)))
        if self.vol_slider.value() != clamped:
            with QSignalBlocker(self.vol_slider):
                self.vol_slider.setValue(clamped)
        self.sync_icons()

    def sync_position(self, pos_ms: int) -> None:
        if not self._seeking:
            self.seek_slider.setValue(pos_ms)
            self.time_current.setText(_format_duration(pos_ms / 1000.0))

    def sync_duration(self, dur_ms: int) -> None:
        self.seek_slider.setRange(0, max(0, dur_ms))
        self.time_total.setText(_format_duration(dur_ms / 1000.0))

    def _finish_seek(self) -> None:
        self._seeking = False
        self._on_seek(self.seek_slider.value())

    def closeEvent(self, event) -> None:
        if not self._closed:
            self._closed = True
            self.exited.emit()
        super().closeEvent(event)


class ClipDetailPlayerPanel(QFrame):
    """Right-side native 9:16 video player, theme-safe transport, structured details, and sticky footer."""

    open_file_requested = Signal()
    open_folder_requested = Signal()
    regenerate_thumb_requested = Signal()
    select_frame_requested = Signal()
    export_thumb_requested = Signal()
    rename_clip_requested = Signal()
    delete_clip_requested = Signal()
    publish_clip_requested = Signal()
    translate_clip_requested = Signal()
    prev_clip_requested = Signal()
    next_clip_requested = Signal()
    audio_settings_changed = Signal(int, bool)  # volume_pct (0-100), muted

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self.setMinimumWidth(320)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._current_clip: dict | None = None
        self._full_description: str = ""
        self._seeking = False
        self._duration_ms = 0
        self._fullscreen_win: _FullscreenPlayerWindow | None = None
        self._last_nonzero_volume = 80
        self._applying_audio_prefs = False
        self._copy_feedback_timer = QTimer(self)
        self._copy_feedback_timer.setSingleShot(True)
        self._copy_feedback_timer.setInterval(1200)
        self._copy_feedback_timer.timeout.connect(self._restore_copy_desc_icon)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # 1. Video preview (centered 9:16 dark viewport, cleanly separated from controls)
        self.stage = AspectVideoStage(self)
        root.addWidget(self.stage, 3)

        # Single shared Qt Multimedia player with explicit default audio device tracking
        self.media_devices = QMediaDevices(self)
        self.media_devices.audioOutputsChanged.connect(self._on_audio_outputs_changed)
        default_device = self._resolve_default_audio_device()
        self.audio_output = QAudioOutput(default_device, self) if not default_device.isNull() else QAudioOutput(self)
        self.audio_output.setMuted(False)
        self.audio_output.setVolume(0.8)
        self.audio_output.volumeChanged.connect(self._on_audio_output_volume_changed)
        self.audio_output.mutedChanged.connect(self._on_audio_output_muted_changed)
        self.audio_output.deviceChanged.connect(self._on_audio_output_device_changed)

        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio_output)
        self.player.setVideoOutput(self.stage.video_widget)
        self.player.positionChanged.connect(self._on_position)
        self.player.durationChanged.connect(self._on_duration)
        self.player.playbackStateChanged.connect(self._on_state_changed)
        self.player.mediaStatusChanged.connect(self._on_media_status)
        self.player.tracksChanged.connect(self._ensure_active_audio_track)
        self.player.hasAudioChanged.connect(self._on_has_audio_changed)
        self.player.errorOccurred.connect(self._on_error)

        # 2. Playback controls (below viewport, never overlapping captions)
        controls_frame = QFrame(objectName="summaryPill")
        ctrl_lay = QVBoxLayout(controls_frame)
        ctrl_lay.setContentsMargins(10, 8, 10, 8)
        ctrl_lay.setSpacing(8)

        timeline = QHBoxLayout()
        timeline.setSpacing(8)
        self.time_current = QLabel("00:00", objectName="muted")
        self.seek_slider = protect_from_wheel(QSlider(Qt.Orientation.Horizontal))
        self.seek_slider.setRange(0, 0)
        self.seek_slider.setAccessibleName("Playback timeline")
        self.seek_slider.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.seek_slider.sliderReleased.connect(self._finish_seek)
        self.seek_slider.sliderMoved.connect(lambda pos: self.time_current.setText(_format_duration(pos / 1000.0)))
        self.time_total = QLabel("00:00", objectName="muted")
        timeline.addWidget(self.time_current)
        timeline.addWidget(self.seek_slider, 1)
        timeline.addWidget(self.time_total)
        ctrl_lay.addLayout(timeline)

        transport = QHBoxLayout()
        transport.setSpacing(4)
        self.prev_clip_btn = QPushButton(objectName="iconButton")
        self.prev_clip_btn.setToolTip("Previous clip")
        self.prev_clip_btn.setAccessibleName("Previous clip")
        self.prev_clip_btn.clicked.connect(self.prev_clip_requested.emit)

        self.skip_back_btn = QPushButton(objectName="iconButton")
        self.skip_back_btn.setToolTip("Back 5s (Left / J)")
        self.skip_back_btn.setAccessibleName("Seek back 5 seconds")
        self.skip_back_btn.clicked.connect(lambda: self.seek_relative(-5000))

        self.play_btn = QPushButton(objectName="iconButton")
        self.play_btn.setToolTip("Play / Pause (Space / K)")
        self.play_btn.setAccessibleName("Play or pause")
        self.play_btn.clicked.connect(self.toggle_play)

        self.skip_fwd_btn = QPushButton(objectName="iconButton")
        self.skip_fwd_btn.setToolTip("Forward 5s (Right / L)")
        self.skip_fwd_btn.setAccessibleName("Seek forward 5 seconds")
        self.skip_fwd_btn.clicked.connect(lambda: self.seek_relative(5000))

        self.next_clip_btn = QPushButton(objectName="iconButton")
        self.next_clip_btn.setToolTip("Next clip")
        self.next_clip_btn.setAccessibleName("Next clip")
        self.next_clip_btn.clicked.connect(self.next_clip_requested.emit)

        self.mute_btn = QPushButton(objectName="iconButton")
        self.mute_btn.setToolTip("Mute / Unmute (M)")
        self.mute_btn.setAccessibleName("Mute or unmute")
        self.mute_btn.clicked.connect(self.toggle_mute)

        self.volume_slider = protect_from_wheel(QSlider(Qt.Orientation.Horizontal))
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(80)
        self.volume_slider.setMinimumWidth(44)
        self.volume_slider.setMaximumWidth(74)
        self.volume_slider.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.volume_slider.setAccessibleName("Volume")
        self.volume_slider.valueChanged.connect(self._on_volume_changed)

        self.fullscreen_btn = QPushButton(objectName="iconButton")
        self.fullscreen_btn.setToolTip("Fullscreen (F)")
        self.fullscreen_btn.setAccessibleName("Fullscreen playback")
        self.fullscreen_btn.clicked.connect(self.toggle_fullscreen)

        for b in (
            self.prev_clip_btn, self.skip_back_btn, self.play_btn, self.skip_fwd_btn,
            self.next_clip_btn, self.mute_btn, self.fullscreen_btn,
        ):
            b.setFixedSize(28, 28)
            b.setEnabled(False)

        transport.addWidget(self.prev_clip_btn)
        transport.addWidget(self.skip_back_btn)
        transport.addWidget(self.play_btn)
        transport.addWidget(self.skip_fwd_btn)
        transport.addWidget(self.next_clip_btn)
        transport.addStretch()
        transport.addWidget(self.mute_btn)
        transport.addWidget(self.volume_slider)
        transport.addWidget(self.fullscreen_btn)
        ctrl_lay.addLayout(transport)
        root.addWidget(controls_frame)

        # 3-6. Vertically scrollable details section (full-width title, score breakdown, description, reason)
        self.detail_scroll = QScrollArea()
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.detail_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        detail_host = QWidget()
        info_box = QVBoxLayout(detail_host)
        info_box.setContentsMargins(0, 2, 4, 2)
        info_box.setSpacing(10)

        # 3. Clip title & metadata (full width, natural wrap — NO oversized badge beside title!)
        self.title_label = QLabel("Select a clip", objectName="sectionTitle")
        self.title_label.setWordWrap(True)
        self.title_label.setMinimumWidth(0)
        self.specs_label = QLabel("—", objectName="muted")
        self.specs_label.setWordWrap(True)
        self.specs_label.setMinimumWidth(0)
        info_box.addWidget(self.title_label)
        info_box.addWidget(self.specs_label)

        # 4. Dedicated compact Score Breakdown section
        score_card = QFrame(objectName="summaryPill")
        sc_lay = QVBoxLayout(score_card)
        sc_lay.setContentsMargins(10, 8, 10, 8)
        sc_lay.setSpacing(6)

        sc_head = QHBoxLayout()
        sc_head.setSpacing(8)
        sc_head.addWidget(QLabel("Score Breakdown", objectName="muted"))
        sc_head.addStretch()
        self.score_badge = QLabel("—", objectName="scorePill")
        sc_head.addWidget(self.score_badge)
        sc_lay.addLayout(sc_head)

        self.score_bar = QProgressBar()
        self.score_bar.setRange(0, 100)
        self.score_bar.setValue(0)
        self.score_bar.setFixedHeight(5)
        self.score_bar.setTextVisible(False)
        sc_lay.addWidget(self.score_bar)

        score_breakdown = QHBoxLayout()
        score_breakdown.setSpacing(6)
        self.ai_score_chip = QLabel("AI: —", objectName="statusChip")
        self.replay_score_chip = QLabel("Replay: —", objectName="statusChip")
        self.mode_chip = QLabel("Mode: —", objectName="statusChip")
        for chip in (self.ai_score_chip, self.replay_score_chip, self.mode_chip):
            score_breakdown.addWidget(chip)
        score_breakdown.addStretch()
        sc_lay.addLayout(score_breakdown)
        info_box.addWidget(score_card)

        # 5. Description
        desc_hdr_row = QHBoxLayout()
        desc_hdr_row.setContentsMargins(0, 0, 0, 0)
        desc_hdr_row.setSpacing(6)
        desc_hdr = QLabel("Description", objectName="clipSectionHeader")
        self.copy_desc_btn = QPushButton(objectName="clipCopyButton")
        self.copy_desc_btn.setFixedSize(22, 22)
        self.copy_desc_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_desc_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.copy_desc_btn.setToolTip("Copy full description")
        self.copy_desc_btn.setAccessibleName("Copy description")
        self.copy_desc_btn.clicked.connect(self._copy_full_description)
        self.copy_desc_btn.setEnabled(False)
        desc_hdr_row.addWidget(desc_hdr)
        desc_hdr_row.addStretch()
        desc_hdr_row.addWidget(self.copy_desc_btn)

        self.desc_label = _SelectableDescriptionLabel(
            "Select a clip from the library to inspect and play.",
            full_text_provider=self.full_description_text,
            parent=detail_host,
        )
        info_box.addLayout(desc_hdr_row)
        info_box.addWidget(self.desc_label)

        # 6. Why this clip was selected
        self.reason_hdr = QLabel("Why this clip was selected", objectName="clipSectionHeader")
        self.reason_label = QLabel("", objectName="muted")
        self.reason_label.setWordWrap(True)
        self.reason_label.setMinimumWidth(0)
        self.reason_hdr.hide()
        self.reason_label.hide()
        info_box.addWidget(self.reason_hdr)
        info_box.addWidget(self.reason_label)
        info_box.addStretch()

        self.detail_scroll.setWidget(detail_host)
        root.addWidget(self.detail_scroll, 2)

        # 7. Separated sticky footer quick actions
        self.footer_divider = QFrame(objectName="divider")
        root.addWidget(self.footer_divider)

        self.footer_host = QWidget(objectName="clipFooterRow")
        actions_row = QHBoxLayout(self.footer_host)
        actions_row.setContentsMargins(0, 0, 0, 0)
        actions_row.setSpacing(6)
        self.primary_btn = QPushButton("Open File", objectName="primary")
        self.primary_btn.setMinimumWidth(0)
        self.primary_btn.clicked.connect(self.open_file_requested.emit)
        self.primary_btn.setEnabled(False)

        self.open_folder_btn = QPushButton("Open Folder")
        self.open_folder_btn.setMinimumWidth(0)
        self.open_folder_btn.clicked.connect(self.open_folder_requested.emit)
        self.open_folder_btn.setEnabled(False)

        self.more_btn = QPushButton(objectName="iconButton")
        self.more_btn.setFixedSize(36, 34)
        self.more_btn.setToolTip("More actions")
        self.more_btn.setAccessibleName("Clip actions menu")
        self.more_btn.setEnabled(False)

        self.actions_menu = QMenu(self)
        self.action_regen_thumb = self.actions_menu.addAction("Regenerate Thumbnail", self.regenerate_thumb_requested.emit)
        self.action_pick_frame = self.actions_menu.addAction("Select Thumbnail Frame…", self.select_frame_requested.emit)
        self.action_export_thumb = self.actions_menu.addAction("Export Thumbnail…", self.export_thumb_requested.emit)
        self.action_publish_clip = self.actions_menu.addAction("Publish…", self.publish_clip_requested.emit)
        self.action_translate_clip = self.actions_menu.addAction("Translate Metadata to Indonesian", self.translate_clip_requested.emit)
        self.action_rename_clip = self.actions_menu.addAction("Rename Clip…", self.rename_clip_requested.emit)
        self.actions_menu.addSeparator()
        self.action_delete_clip = self.actions_menu.addAction("Delete Clip…", self.delete_clip_requested.emit)
        self.more_btn.setMenu(self.actions_menu)

        actions_row.addWidget(self.primary_btn, 1)
        actions_row.addWidget(self.open_folder_btn, 1)
        actions_row.addWidget(self.more_btn)
        root.addWidget(self.footer_host)

        self.apply_theme()

        # Keyboard shortcuts scoped to this panel
        for key, fn in (
            (Qt.Key.Key_Space, self.toggle_play),
            (Qt.Key.Key_K, self.toggle_play),
            (Qt.Key.Key_Left, lambda: self.seek_relative(-5000)),
            (Qt.Key.Key_J, lambda: self.seek_relative(-5000)),
            (Qt.Key.Key_Right, lambda: self.seek_relative(5000)),
            (Qt.Key.Key_L, lambda: self.seek_relative(5000)),
            (Qt.Key.Key_M, self.toggle_mute),
            (Qt.Key.Key_F, self.toggle_fullscreen),
        ):
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)

    def set_composition_preview(self, enabled: bool) -> None:
        """Show only the media surface and transport while mounted in the composer."""
        self.setObjectName("" if enabled else "card")
        self.setMinimumWidth(260 if enabled else 320)
        self.setMinimumHeight(0)
        self.setMaximumHeight(296 if enabled else 16777215)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Fixed if enabled else QSizePolicy.Policy.Expanding)
        for widget in (self.detail_scroll, self.footer_divider, self.footer_host,
                       self.prev_clip_btn, self.next_clip_btn):
            widget.setVisible(not enabled)
        margins = (0, 0, 0, 0) if enabled else (16, 14, 16, 14)
        self.layout().setContentsMargins(*margins)
        if enabled:
            self.stage.setFixedHeight(200)
        else:
            self.stage.setMaximumHeight(16777215)
            self.stage.setMinimumHeight(240)
        self.style().unpolish(self)
        self.style().polish(self)

    @staticmethod
    def _resolve_default_audio_device() -> QAudioDevice:
        device = QMediaDevices.defaultAudioOutput()
        if not device.isNull():
            return device
        outputs = QMediaDevices.audioOutputs()
        if outputs:
            return outputs[0]
        return QAudioDevice()

    def set_audio_preferences(self, volume_pct: int, muted: bool = False) -> None:
        """Apply persisted volume (0-100) and mute state without emitting redundant save loops."""
        clamped = max(0, min(100, int(volume_pct)))
        if clamped > 0:
            self._last_nonzero_volume = clamped
        self._applying_audio_prefs = True
        try:
            with QSignalBlocker(self.volume_slider):
                self.volume_slider.setValue(clamped)
            self.audio_output.setVolume(clamped / 100.0)
            self.audio_output.setMuted(bool(muted))
            if self._fullscreen_win is not None:
                self._fullscreen_win.sync_volume(clamped)
            self._sync_mute_icon()
        finally:
            self._applying_audio_prefs = False

    def audio_diagnostics(self) -> dict[str, object]:
        dev = self.audio_output.device()
        return {
            "backend": os.environ.get("QT_MEDIA_BACKEND") or "default",
            "audio_attached": self.player.audioOutput() is self.audio_output,
            "device": dev.description() if not dev.isNull() else "none",
            "device_valid": not dev.isNull(),
            "volume": round(float(self.audio_output.volume()), 3),
            "muted": bool(self.audio_output.isMuted()),
            "has_audio": bool(self.player.hasAudio()),
            "audio_tracks": len(self.player.audioTracks()),
            "active_audio_track": int(self.player.activeAudioTrack()),
        }

    def _ensure_audio_ready(self) -> None:
        """Guarantee QAudioOutput is attached to QMediaPlayer on a valid output device."""
        if self.player.audioOutput() is not self.audio_output:
            self.player.setAudioOutput(self.audio_output)
        current_dev = self.audio_output.device()
        default_dev = self._resolve_default_audio_device()
        if current_dev.isNull() and not default_dev.isNull():
            self.audio_output.setDevice(default_dev)
        elif default_dev.isNull():
            LOG.warning("Embedded video player: no system audio output device is available.")
        self._ensure_active_audio_track()

    @Slot()
    def _ensure_active_audio_track(self) -> None:
        tracks = self.player.audioTracks()
        if tracks and self.player.activeAudioTrack() < 0:
            self.player.setActiveAudioTrack(0)
            LOG.debug("Embedded video player selected audio track 0 of %d.", len(tracks))

    @Slot(bool)
    def _on_has_audio_changed(self, has_audio: bool) -> None:
        if has_audio:
            self._ensure_active_audio_track()

    @Slot()
    def _on_audio_outputs_changed(self) -> None:
        default_dev = self._resolve_default_audio_device()
        if default_dev.isNull():
            LOG.warning("System audio outputs changed: no default audio output device available.")
            return
        current_dev = self.audio_output.device()
        if current_dev.isNull() or bytes(current_dev.id()) != bytes(default_dev.id()):
            vol = self.audio_output.volume()
            muted = self.audio_output.isMuted()
            LOG.info(
                "Embedded video player switching audio output device: %s -> %s",
                current_dev.description() if not current_dev.isNull() else "none",
                default_dev.description(),
            )
            self.audio_output.setDevice(default_dev)
            self.audio_output.setVolume(vol)
            self.audio_output.setMuted(muted)
            if self.player.audioOutput() is not self.audio_output:
                self.player.setAudioOutput(self.audio_output)

    @Slot(float)
    def _on_audio_output_volume_changed(self, volume: float) -> None:
        pct = max(0, min(100, int(round(volume * 100.0))))
        if pct > 0:
            self._last_nonzero_volume = pct
        if self.volume_slider.value() != pct:
            with QSignalBlocker(self.volume_slider):
                self.volume_slider.setValue(pct)
        if self._fullscreen_win is not None:
            self._fullscreen_win.sync_volume(pct)
        self._sync_mute_icon()

    @Slot(bool)
    def _on_audio_output_muted_changed(self, _muted: bool) -> None:
        self._sync_mute_icon()

    @Slot()
    def _on_audio_output_device_changed(self) -> None:
        dev = self.audio_output.device()
        LOG.debug("Embedded video player active audio device: %s", dev.description() if not dev.isNull() else "none")

    def _icon_fg(self) -> str:
        return theme_manager().tokens["text_primary"]

    def _sync_play_icon(self) -> None:
        playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        self.play_btn.setIcon(lucide_icon("pause" if playing else "play", self._icon_fg(), 15))
        if self._fullscreen_win is not None:
            self._fullscreen_win.sync_icons()

    def _sync_mute_icon(self) -> None:
        muted = self.audio_output.isMuted() or self.audio_output.volume() <= 0.001
        self.mute_btn.setIcon(lucide_icon("volume-x" if muted else "volume-2", self._icon_fg(), 15))
        if self._fullscreen_win is not None:
            self._fullscreen_win.sync_icons()

    def current_clip(self) -> dict | None:
        return self._current_clip

    def full_description_text(self) -> str:
        return self._full_description

    def _copy_full_description(self) -> None:
        text = (self._full_description or "").strip()
        if not text:
            return
        QApplication.clipboard().setText(text)
        t = theme_manager().tokens
        self.copy_desc_btn.setIcon(lucide_icon("check", t["semantic_success"], 13))
        self.copy_desc_btn.setToolTip("Copied description")
        self._copy_feedback_timer.start()

    def _restore_copy_desc_icon(self) -> None:
        t = theme_manager().tokens
        self.copy_desc_btn.setIcon(lucide_icon("copy", t["text_secondary"], 13))
        self.copy_desc_btn.setToolTip("Copy full description")

    def display_clip(self, clip: dict | None, *, busy: bool = False) -> None:
        self.stop_playback()
        self._current_clip = clip if clip and clip.get("id") else None
        if not self._current_clip:
            self._full_description = ""
            self.copy_desc_btn.setEnabled(False)
            self.player.setSource(QUrl())
            self.stage.set_aspect_ratio(9, 16)
            self.stage.stack.setCurrentIndex(0)
            self.stage.thumb_preview.set_thumbnail(None, 0.0, status="Select a clip to preview")
            self.title_label.setText("Select a clip")
            self.score_badge.setText("—")
            self.score_bar.setValue(0)
            self.ai_score_chip.setText("AI: —")
            self.replay_score_chip.hide()
            self.mode_chip.setText("Mode: —")
            self.specs_label.setText("—")
            self.desc_label.setText("Select a clip from the library to inspect and play.")
            self.reason_hdr.hide()
            self.reason_label.hide()
            self.time_current.setText("00:00")
            self.time_total.setText("00:00")
            self.seek_slider.setRange(0, 0)
            self._set_controls_enabled(False, file_exists=False)
            return

        resolved_path = resolve_clip_path(self._current_clip)
        clip_path = resolved_path or Path(str(self._current_clip.get("path") or ""))
        exists = bool(resolved_path and resolved_path.is_file())
        folder_exists = bool(resolved_path and resolved_path.parent.is_dir())
        duration = float(self._current_clip.get("duration") or 0.0)
        score = int(self._current_clip.get("score") or 0)
        raw_desc = str(self._current_clip.get("description") or "").strip()
        self._full_description = raw_desc
        self.copy_desc_btn.setEnabled(bool(raw_desc))

        self.title_label.setText(str(self._current_clip["title"]))
        ai_score = self._current_clip.get("ai_score")
        replay_score = self._current_clip.get("replay_score")
        mode_raw = str(self._current_clip.get("detection_mode") or "ai")
        mode_names = {"hybrid": "Hybrid", "most_replayed": "Most Replayed", "ai": "AI Analysis", "smart": "Smart Detection", "manual": "Manual Clipping"}
        score_label = "Highlight Score" if mode_raw == "smart" else ("Combined" if replay_score is not None else "Score")
        self.score_badge.setText("Not scored" if mode_raw == "manual" else f"{score_label} {score}/100")
        self.score_bar.setVisible(mode_raw != "manual")
        self.score_bar.setValue(max(0, min(100, score)))
        self.ai_score_chip.setText(f"AI: {int(ai_score)}/100" if ai_score is not None else f"AI: {score}/100")
        self.ai_score_chip.setVisible(mode_raw not in {"smart", "manual"})
        if replay_score is not None:
            self.replay_score_chip.setText(f"Replay: {int(replay_score)}/100")
            self.replay_score_chip.show()
        else:
            self.replay_score_chip.hide()
        self.mode_chip.setText(f"Mode: {mode_names.get(mode_raw, mode_raw)}")
        reason_text = str(self._current_clip.get("reason") or "").strip()
        if reason_text:
            self.reason_label.setText(reason_text)
            self.reason_hdr.show()
            self.reason_label.show()
        else:
            self.reason_hdr.hide()
            self.reason_label.hide()
        self.time_current.setText("00:00")
        self.time_total.setText(_format_duration(duration))

        if not exists:
            self.player.setSource(QUrl())
            self.stage.stack.setCurrentIndex(0)
            self.stage.thumb_preview.set_thumbnail(None, duration, status="Clip file missing")
            missing_name = clip_path.name if resolved_path else "unknown file"
            self.specs_label.setText(f"Duration {_format_duration(duration)} • Missing file ({missing_name})")
            self.desc_label.setText(raw_desc or "The exported clip file could not be found on disk.")
            self._set_controls_enabled(True, file_exists=False, folder_exists=folder_exists)
            return

        width, height, size_bytes = probe_clip_metrics(str(clip_path))
        self.stage.set_aspect_ratio(width, height)
        aspect = format_aspect_ratio(width, height)
        res_text = f"{width}×{height}" if width and height else "Unknown"
        thumb_path = Path(self._current_clip.get("thumbnail_path") or "")
        if thumb_path.is_file() and not busy:
            self.stage.thumb_preview.set_thumbnail(QImage(str(thumb_path)), duration)
            thumb_status = "Thumbnail ready"
        else:
            self.stage.thumb_preview.set_thumbnail(None, duration, loading=True)
            thumb_status = "Generating thumbnail…" if busy else "Thumbnail pending"

        self.specs_label.setText(
            f"{_format_duration(duration)} • {res_text} ({aspect}) • {format_file_size(size_bytes)} • {thumb_status}"
        )
        self.desc_label.setText(raw_desc or clip_path.name)
        self.copy_desc_btn.setEnabled(bool(self._full_description))
        self.stage.stack.setCurrentIndex(0)

        source = QUrl.fromLocalFile(str(clip_path))
        self._ensure_audio_ready()
        if source != self.player.source():
            self.player.setSource(source)
        self._set_controls_enabled(True, file_exists=True, folder_exists=folder_exists)

    def _set_controls_enabled(self, has_clip: bool, *, file_exists: bool, folder_exists: bool = False) -> None:
        for b in (
            self.skip_back_btn, self.play_btn, self.skip_fwd_btn,
            self.mute_btn, self.fullscreen_btn, self.primary_btn,
        ):
            b.setEnabled(has_clip and file_exists)
        self.open_folder_btn.setEnabled(has_clip and (file_exists or folder_exists))
        self.prev_clip_btn.setEnabled(has_clip)
        self.next_clip_btn.setEnabled(has_clip)
        self.more_btn.setEnabled(has_clip)
        for act in (self.action_regen_thumb, self.action_pick_frame, self.action_export_thumb):
            act.setEnabled(has_clip and file_exists)
        self.action_publish_clip.setEnabled(has_clip)
        self.action_translate_clip.setEnabled(has_clip)
        self.action_rename_clip.setEnabled(has_clip)
        self.action_delete_clip.setEnabled(has_clip)

    def apply_theme(self, _resolved: str = "") -> None:
        t = theme_manager().tokens
        fg = t["text_primary"]
        danger = t["semantic_danger_fg"]
        self.prev_clip_btn.setIcon(lucide_icon("chevron-left", fg, 15))
        self.skip_back_btn.setIcon(lucide_icon("skip-back", fg, 14))
        self._sync_play_icon()
        self.skip_fwd_btn.setIcon(lucide_icon("skip-forward", fg, 14))
        self.next_clip_btn.setIcon(lucide_icon("chevron-right", fg, 15))
        self._sync_mute_icon()
        self.fullscreen_btn.setIcon(lucide_icon("maximize", fg, 14))
        self.primary_btn.setIcon(lucide_icon("external-link", t["text_on_brand"], 15))
        self.open_folder_btn.setIcon(lucide_icon("folder-open", fg, 15))
        self.more_btn.setIcon(lucide_icon("more-horizontal", fg, 16))
        if not self._copy_feedback_timer.isActive():
            self.copy_desc_btn.setIcon(lucide_icon("copy", t["text_secondary"], 13))
            self.copy_desc_btn.setIconSize(QSize(13, 13))
        # Menu action icons (theme-aware!)
        self.action_regen_thumb.setIcon(lucide_icon("refresh-cw", fg, 14))
        self.action_pick_frame.setIcon(lucide_icon("image", fg, 14))
        self.action_export_thumb.setIcon(lucide_icon("download", fg, 14))
        self.action_publish_clip.setIcon(lucide_icon("send", fg, 14))
        self.action_translate_clip.setIcon(lucide_icon("globe", fg, 14))
        self.action_rename_clip.setIcon(lucide_icon("edit-3", fg, 14))
        self.action_delete_clip.setIcon(lucide_icon("trash-2", danger, 14))

    def stop_playback(self) -> None:
        if self._fullscreen_win is not None:
            self._exit_fullscreen()
        if self.player.playbackState() != QMediaPlayer.PlaybackState.StoppedState:
            self.player.stop()
        self.stage.stack.setCurrentIndex(0)
        self._sync_play_icon()

    def release_media(self) -> None:
        """Stop playback, close any fullscreen window, and release active media resources cleanly."""
        self.stop_playback()
        self.player.setSource(QUrl())

    def toggle_play(self) -> None:
        if not self.play_btn.isEnabled():
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self._ensure_audio_ready()
            if self.player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia:
                self.player.setPosition(0)
            if self._fullscreen_win is None:
                self.stage.stack.setCurrentIndex(1)
            self.player.play()
        self._sync_play_icon()

    def seek_relative(self, delta_ms: int) -> None:
        if not self.play_btn.isEnabled():
            return
        target = max(0, min(self._duration_ms or self.player.duration(), self.player.position() + delta_ms))
        self.player.setPosition(target)

    def _finish_seek(self) -> None:
        self._seeking = False
        self.player.setPosition(self.seek_slider.value())

    @Slot(int)
    def _on_position(self, pos_ms: int) -> None:
        if not self._seeking:
            self.seek_slider.setValue(pos_ms)
            self.time_current.setText(_format_duration(pos_ms / 1000.0))
        if self._fullscreen_win is not None:
            self._fullscreen_win.sync_position(pos_ms)

    @Slot(int)
    def _on_duration(self, dur_ms: int) -> None:
        self._duration_ms = max(0, dur_ms)
        self.seek_slider.setRange(0, self._duration_ms)
        if dur_ms > 0:
            self.time_total.setText(_format_duration(dur_ms / 1000.0))
        if self._fullscreen_win is not None:
            self._fullscreen_win.sync_duration(self._duration_ms)

    @Slot(QMediaPlayer.PlaybackState)
    def _on_state_changed(self, state: QMediaPlayer.PlaybackState) -> None:
        if state == QMediaPlayer.PlaybackState.PlayingState:
            if self._fullscreen_win is None:
                self.stage.stack.setCurrentIndex(1)
        elif state == QMediaPlayer.PlaybackState.StoppedState and self._fullscreen_win is None:
            self.stage.stack.setCurrentIndex(0)
        self._sync_play_icon()

    @Slot(QMediaPlayer.MediaStatus)
    def _on_media_status(self, status: QMediaPlayer.MediaStatus) -> None:
        if status in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia):
            self._ensure_audio_ready()
            LOG.debug("Embedded video player media ready: %s", self.audio_diagnostics())
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            LOG.error("Embedded video player invalid media (%s): %s", self.player.source().toLocalFile(), self.audio_diagnostics())
        elif status == QMediaPlayer.MediaStatus.EndOfMedia:
            self._sync_play_icon()

    def toggle_mute(self) -> None:
        currently_silent = self.audio_output.isMuted() or self.audio_output.volume() <= 0.001
        if currently_silent:
            if self.audio_output.volume() <= 0.001:
                restored = max(10, self._last_nonzero_volume)
                with QSignalBlocker(self.volume_slider):
                    self.volume_slider.setValue(restored)
                self.audio_output.setVolume(restored / 100.0)
            self.audio_output.setMuted(False)
        else:
            self.audio_output.setMuted(True)
        self._sync_mute_icon()
        if self._fullscreen_win is not None:
            self._fullscreen_win.sync_volume(self.volume_slider.value())
        if not self._applying_audio_prefs:
            self.audio_settings_changed.emit(self.volume_slider.value(), self.audio_output.isMuted())

    def _on_volume_changed(self, value: int) -> None:
        clamped = max(0, min(100, int(value)))
        if clamped > 0:
            self._last_nonzero_volume = clamped
        self.audio_output.setVolume(clamped / 100.0)
        if clamped > 0 and self.audio_output.isMuted():
            self.audio_output.setMuted(False)
        if self._fullscreen_win is not None:
            self._fullscreen_win.sync_volume(clamped)
        self._sync_mute_icon()
        if not self._applying_audio_prefs:
            self.audio_settings_changed.emit(clamped, self.audio_output.isMuted())

    def toggle_fullscreen(self) -> None:
        if not self.fullscreen_btn.isEnabled():
            return
        if self._fullscreen_win is not None:
            self._exit_fullscreen()
            return
        # Seamless video output handoff to dedicated fullscreen QVideoWidget (preserves position, state, volume, mute!)
        was_playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        pos = self.player.position()
        self._ensure_audio_ready()
        fs = _FullscreenPlayerWindow(
            self.player,
            self.audio_output,
            self.toggle_play,
            self.toggle_mute,
            lambda val: self.volume_slider.setValue(val),
            lambda pos_ms: self.player.setPosition(pos_ms),
        )
        fs.exited.connect(self._exit_fullscreen)
        self._fullscreen_win = fs
        self.player.setVideoOutput(fs.video_widget)
        self._ensure_audio_ready()
        fs.sync_volume(self.volume_slider.value())
        fs.showFullScreen()
        fs.raise_()
        fs.activateWindow()
        if pos > 0:
            self.player.setPosition(pos)
        if was_playing and self.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
            self.player.play()
        fs.sync_icons()

    def _exit_fullscreen(self) -> None:
        fs = self._fullscreen_win
        if fs is None:
            return
        self._fullscreen_win = None
        was_playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        pos = self.player.position()
        self.player.setVideoOutput(self.stage.video_widget)
        self._ensure_audio_ready()
        if not fs._closed:
            fs._closed = True
            fs.close()
        fs.deleteLater()
        self.stage.stack.setCurrentIndex(1 if (was_playing or pos > 0) else 0)
        self.stage._layout_stage()
        if was_playing and self.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
            self.player.play()
        self._sync_play_icon()
        self._sync_mute_icon()

    def _on_error(self, error: QMediaPlayer.Error, message: str) -> None:
        diag = self.audio_diagnostics()
        LOG.error(
            "Embedded video player error (%s): %s | source=%s | audio=%s",
            error, message, self.player.source().toLocalFile(), diag,
        )
        self.desc_label.setText(f"Playback error: {message}")
