"""Internal Subtitle Review workspace for Manual Clipping (Phase 2).

Provides:
  - Video preview canvas with instant interactive subtitle overlay + debounced
    pixel-exact single-frame FFmpeg/libass render verification.
  - Structured caption event table (Clip-Local & Composition time domains).
  - Non-destructive caption editing (text, timing, speaker, lane, animation,
    emphasis spans, split, merge, add, remove, restore original, undo/redo).
  - Compact speaker management (add, rename, color, default lane, merge, unknown).
  - Real selected-range transcription with progress, cancellation, and manual-edit
    protection.
  - SRT/ASS export and explicit-domain SRT import.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QRectF, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPixmap, QTransform
from PySide6.QtWidgets import (
    QAbstractItemView, QBoxLayout, QCheckBox, QColorDialog, QComboBox, QFileDialog,
    QFormLayout, QFrame, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QProgressBar, QScrollArea, QSizePolicy,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ...config import SettingsStore
from ...manual_export import validate_export
from ...manual_media import decode_frame
from ...manual_project import ManualProject, parse_timestamp, timestamp
from ...manual_subtitle_renderer import (
    PlacedCaption,
    available_subtitle_fonts,
    layout_subtitle_events,
    render_accurate_subtitle_frame,
    resolve_subtitle_style,
)
from ...manual_subtitles import (
    CAPTION_LANES,
    EmphasisSpan,
    LANE_LABELS,
    SUBTITLE_ANIMATIONS,
    SUBTITLE_PRESETS,
    SubtitleHistory,
    SubtitlePositionOverride,
    UNKNOWN_SPEAKER_ID,
    add_manual_event,
    clip_to_composition_ms,
    create_speaker,
    edit_event_text,
    edit_event_timing,
    ensure_unknown_speaker,
    import_srt_to_manual,
    merge_events,
    merge_speakers,
    normalize_hex_color,
    reassign_event_speaker,
    remove_event,
    rename_speaker,
    restore_event_original_text,
    set_event_enabled,
    split_event,
    update_speaker_style,
    validate_subtitle_events,
    write_composed_srt,
)
from ...manual_subtitle_renderer import write_composed_ass
from ...manual_transcription import transcribe_selected_clips
from ...paths import make_temp_dir
from ..components import make_button
from ..dropdown import configure_rich_combo
from ..style import FlowLayout, configure_form_layout, configure_input
from ..theme import SPACING, SectionCard, theme_manager
from ..vector_text import VectorLabel
from .tasks import MediaTask


class SubtitlePreviewCanvas(QWidget):
    """Draws either a decoded frame + shared interactive caption overlay or an exact FFmpeg/libass render."""

    def __init__(self) -> None:
        super().__init__()
        self._pixmap: QPixmap | None = None
        self._exact_pixmap: QPixmap | None = None
        self._active_captions: tuple[PlacedCaption, ...] = ()
        self._video_size: tuple[int, int] = (1280, 720)
        self._font_family: str = "Arial Black"
        self._bold: bool = True
        self._mode_label: str = "Interactive Preview"
        self.setMinimumHeight(210)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_decoded_frame(self, pixmap: QPixmap | None, video_size: tuple[int, int]) -> None:
        self._pixmap = pixmap
        self._exact_pixmap = None
        self._video_size = (max(1, video_size[0]), max(1, video_size[1]))
        self._mode_label = "Interactive Approximation"
        self.update()

    def set_exact_frame(self, pixmap: QPixmap) -> None:
        self._exact_pixmap = pixmap
        self._mode_label = "Exact FFmpeg/libass Render"
        self.update()

    def set_overlay(self, captions: tuple[PlacedCaption, ...], font_family: str, bold: bool) -> None:
        self._active_captions = captions
        self._font_family = font_family
        self._bold = bold
        self._exact_pixmap = None
        self._mode_label = "Interactive Approximation"
        self.update()

    def clear(self) -> None:
        self._pixmap = None
        self._exact_pixmap = None
        self._active_captions = ()
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        t = theme_manager().tokens
        painter.fillRect(self.rect(), QColor(t["bg_player"]))

        active_pm = self._exact_pixmap or self._pixmap
        draw_rect = QRectF(self.rect().adjusted(6, 6, -6, -6))
        if active_pm is not None and not active_pm.isNull():
            scaled = active_pm.scaled(
                int(draw_rect.width()), int(draw_rect.height()),
                Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation,
            )
            x = draw_rect.x() + (draw_rect.width() - scaled.width()) / 2
            y = draw_rect.y() + (draw_rect.height() - scaled.height()) / 2
            target = QRectF(x, y, scaled.width(), scaled.height())
            painter.drawPixmap(target.topLeft(), scaled)
        else:
            # Aspect-correct dark placeholder when frame hasn't loaded yet
            vw, vh = self._video_size
            ratio = vw / max(1, vh)
            if draw_rect.width() / max(1.0, draw_rect.height()) > ratio:
                th = draw_rect.height()
                tw = th * ratio
            else:
                tw = draw_rect.width()
                th = tw / max(0.1, ratio)
            target = QRectF(
                draw_rect.x() + (draw_rect.width() - tw) / 2,
                draw_rect.y() + (draw_rect.height() - th) / 2,
                tw, th,
            )
            t = theme_manager().tokens
            painter.fillRect(target, QColor(t["bg_player"]))
            painter.setPen(QColor(t["text_supporting"]))
            painter.drawText(target, Qt.AlignmentFlag.AlignCenter, "Select a caption to preview")

        # Draw interactive approximation overlay when exact FFmpeg frame is not displayed
        if self._exact_pixmap is None and self._active_captions:
            self._paint_captions(painter, target)
        painter.end()

    def _paint_captions(self, painter: QPainter, target: QRectF) -> None:
        vw, vh = self._video_size
        scale_x = target.width() / max(1, vw)
        scale_y = target.height() / max(1, vh)
        scale = min(scale_x, scale_y)

        for cap in self._active_captions:
            # Local QFont strictly for painting video subtitle preview; never modifies app UI font.
            font = QFont(self._font_family)
            font.setBold(self._bold)
            font.setPixelSize(max(10, round(cap.font_px * scale)))
            painter.setFont(font)
            fm = painter.fontMetrics()
            line_h = fm.height() * 1.12
            total_h = line_h * len(cap.wrapped_lines)
            anchor_x = target.x() + cap.x_norm * target.width()
            anchor_y = target.y() + cap.y_norm * target.height()

            row = (cap.alignment - 1) // 3  # 0=bottom, 1=middle, 2=top
            col = (cap.alignment - 1) % 3   # 0=left, 1=center, 2=right
            if row == 0:
                top_y = anchor_y - total_h
            elif row == 2:
                top_y = anchor_y
            else:
                top_y = anchor_y - total_h / 2

            outline_w = max(1.0, cap.outline_px * scale * 2.0)
            shadow_off = cap.shadow_px * scale

            for idx, line in enumerate(cap.wrapped_lines):
                line_w = fm.horizontalAdvance(line)
                if col == 0:
                    lx = anchor_x
                elif col == 2:
                    lx = anchor_x - line_w
                else:
                    lx = anchor_x - line_w / 2
                baseline_y = top_y + (idx + 1) * line_h - fm.descent()

                path = QPainterPath()
                path.addText(lx, baseline_y, font, line)

                # Soft glow halo approximation
                if cap.glow_intensity > 0.05:
                    glow_col = QColor(cap.glow_color)
                    glow_col.setAlpha(round(55 + 90 * cap.glow_intensity))
                    glow_pen = QPen(glow_col, outline_w + max(4.0, 12.0 * scale * cap.glow_intensity))
                    glow_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                    painter.strokePath(path, glow_pen)

                # Drop shadow
                if cap.shadow_opacity > 0.05 and shadow_off > 0.2:
                    sh_path = path.translated(shadow_off, shadow_off)
                    sh_col = QColor(0, 0, 0, round(cap.shadow_opacity * 200))
                    painter.fillPath(sh_path, sh_col)

                # Thick speaker-colored outline
                if cap.outline_px > 0.1:
                    out_pen = QPen(QColor(cap.outline_color), outline_w)
                    out_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                    painter.strokePath(path, out_pen)

                # Primary fill
                painter.fillPath(path, QColor(cap.text_color))


class SubtitleReviewWorkspace(QWidget):
    back_requested = Signal()
    export_requested = Signal()
    play_source_range_requested = Signal(int, int)
    tasks_idle = Signal()
    _progress_signal = Signal(int, str)

    def __init__(self, project: ManualProject, *, settings_provider=None) -> None:
        super().__init__()
        self.project = project
        self._settings_provider = settings_provider
        self.history = SubtitleHistory(limit=100)
        self._selected_event_id: str | None = None
        self._time_domain: str = "clip_local"  # "clip_local" | "composition"
        self._preview_tmp_dir = make_temp_dir(prefix="autoclip-sub-review-")

        self.asr_task = MediaTask(self)
        self.frame_task = MediaTask(self)
        self.exact_task = MediaTask(self)
        for task in (self.asr_task, self.frame_task, self.exact_task):
            task.idle.connect(self.tasks_idle)
        self._progress_signal.connect(self._apply_asr_progress)

        self._exact_debounce = QTimer(self)
        self._exact_debounce.setSingleShot(True)
        self._exact_debounce.setInterval(400)
        self._exact_debounce.timeout.connect(self._render_exact_preview)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, SPACING["ms"], 0, 0)
        root.setSpacing(SPACING["sm"])

        # Top bar
        top_card = SectionCard(vector_text=True)
        top_row = QWidget()
        top_row.setObjectName("manualActions")
        top_row.setStyleSheet("QWidget#manualActions { background: transparent; }")
        top_flow = FlowLayout(top_row, spacing=SPACING["xs"])
        top_flow.setContentsMargins(0, 0, 0, 0)
        self.back_btn = make_button("Back to Editing Setup")
        self.back_btn.clicked.connect(self.back_requested)
        self.generate_btn = make_button("Generate Subtitles")
        self.generate_btn.clicked.connect(lambda: self.start_transcription(confirm_overwrite=True))
        self.cancel_asr_btn = make_button("Cancel Transcription")
        self.cancel_asr_btn.setVisible(False)
        self.cancel_asr_btn.clicked.connect(self.cancel_transcription)
        self.import_srt_btn = make_button("Import SRT")
        self.import_srt_btn.clicked.connect(self._import_srt)
        self.export_srt_btn = make_button("Export SRT")
        self.export_srt_btn.clicked.connect(self._export_srt)
        self.export_ass_btn = make_button("Export ASS")
        self.export_ass_btn.clicked.connect(self._export_ass)
        self.undo_btn = make_button("Undo")
        self.undo_btn.clicked.connect(self._undo)
        self.redo_btn = make_button("Redo")
        self.redo_btn.clicked.connect(self._redo)
        self.queue_export_btn = make_button("Queue Export", variant="primary")
        self.queue_export_btn.clicked.connect(self._request_export)
        for btn in (
            self.back_btn, self.generate_btn, self.cancel_asr_btn,
            self.import_srt_btn, self.export_srt_btn, self.export_ass_btn,
            self.undo_btn, self.redo_btn, self.queue_export_btn,
        ):
            top_flow.addWidget(btn)
        top_card.body_layout().addWidget(top_row)

        # Progress & validation strip
        status_row = QHBoxLayout()
        self.status_label = VectorLabel("Ready for subtitle review.", objectName="muted", wordWrap=True)
        self.asr_progress = QProgressBar()
        self.asr_progress.setRange(0, 100)
        self.asr_progress.setVisible(False)
        self.asr_progress.setFixedWidth(180)
        self.validation_label = VectorLabel("", objectName="muted")
        status_row.addWidget(self.status_label, 1)
        status_row.addWidget(self.asr_progress)
        status_row.addWidget(self.validation_label)
        top_card.body_layout().addLayout(status_row)
        root.addWidget(top_card)

        # Main scrollable body
        self.scroll = QScrollArea()
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidgetResizable(True)
        body = QWidget()
        self.board = QBoxLayout(QBoxLayout.Direction.LeftToRight, body)
        self.board.setContentsMargins(0, 0, SPACING["xs"], SPACING["sm"])
        self.board.setSpacing(SPACING["sm"])

        # Left pane: Preview + Quick Style + Speaker Manager
        left_col = QWidget()
        left_layout = QVBoxLayout(left_col)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(SPACING["sm"])

        preview_card = SectionCard("Subtitle Preview", vector_text=True)
        self.canvas = SubtitlePreviewCanvas()
        preview_card.body_layout().addWidget(self.canvas, 1)
        self.preview_mode_label = VectorLabel("Preview mode: Interactive Approximation", objectName="muted")
        preview_card.body_layout().addWidget(self.preview_mode_label)
        self.timecode_label = VectorLabel("Clip: — · Source: — · Composition: —", objectName="muted", wordWrap=True)
        preview_card.body_layout().addWidget(self.timecode_label)
        prev_ctrl = QWidget()
        prev_ctrl.setObjectName("manualActions")
        prev_ctrl.setStyleSheet("QWidget#manualActions { background: transparent; }")
        prev_flow = FlowLayout(prev_ctrl, spacing=SPACING["xs"])
        prev_flow.setContentsMargins(0, 0, 0, 0)
        self.exact_btn = make_button("Render Exact Frame", tooltip="Render current frame via bundled FFmpeg/libass")
        self.exact_btn.clicked.connect(self._render_exact_preview)
        self.auto_exact_cb = QCheckBox("Auto exact frame")
        self.auto_exact_cb.setToolTip("Debounced single-frame FFmpeg/libass verification after selection or style changes")
        self.play_caption_btn = make_button("Play Caption Context")
        self.play_caption_btn.clicked.connect(self._play_selected_caption)
        for w in (self.exact_btn, self.auto_exact_cb, self.play_caption_btn):
            prev_flow.addWidget(w)
        preview_card.body_layout().addWidget(prev_ctrl)
        left_layout.addWidget(preview_card)

        # Quick style card (updates preview immediately without rerunning Whisper!)
        style_card = SectionCard("Quick Style Preview", vector_text=True)
        style_form = configure_form_layout(QFormLayout(), vertical_spacing=SPACING["xs"])
        self.quick_preset = configure_rich_combo(QComboBox())
        for name in SUBTITLE_PRESETS:
            self.quick_preset.addItem(name, name)
        self.quick_preset.currentIndexChanged.connect(self._on_quick_style_changed)
        style_form.addRow("Preset", configure_input(self.quick_preset))

        self.quick_font = configure_rich_combo(QComboBox())
        self.quick_font.addItem("Preset Default", "")
        for fam in available_subtitle_fonts():
            self.quick_font.addItem(fam, fam)
        self.quick_font.currentIndexChanged.connect(self._on_quick_style_changed)
        style_form.addRow("Font", configure_input(self.quick_font))

        self.quick_anim = configure_rich_combo(QComboBox())
        for anim in SUBTITLE_ANIMATIONS:
            self.quick_anim.addItem(anim, anim)
        self.quick_anim.currentIndexChanged.connect(self._on_quick_style_changed)
        style_form.addRow("Animation", configure_input(self.quick_anim))

        quick_wrap = QWidget()
        quick_wrap.setObjectName("manualActions")
        quick_wrap.setStyleSheet("QWidget#manualActions { background: transparent; }")
        quick_row = FlowLayout(quick_wrap, spacing=SPACING["xs"])
        quick_row.setContentsMargins(0, 0, 0, 0)
        self.quick_spk_colors = QCheckBox("Speaker colors")
        self.quick_spk_colors.toggled.connect(self._on_quick_style_changed)
        self.quick_lanes = QCheckBox("Multi-speaker lanes")
        self.quick_lanes.toggled.connect(self._on_quick_style_changed)
        quick_row.addWidget(self.quick_spk_colors)
        quick_row.addWidget(self.quick_lanes)
        style_form.addRow("", quick_wrap)
        style_card.body_layout().addLayout(style_form)
        left_layout.addWidget(style_card)

        # Speaker management card
        spk_card = SectionCard("Speaker Management", vector_text=True)
        self.speaker_list = QListWidget()
        self.speaker_list.setMaximumHeight(130)
        self.speaker_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.speaker_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.speaker_list.currentRowChanged.connect(self._on_speaker_selected)
        spk_card.body_layout().addWidget(self.speaker_list)

        spk_actions = QWidget()
        spk_actions.setObjectName("manualActions")
        spk_actions.setStyleSheet("QWidget#manualActions { background: transparent; }")
        spk_flow = FlowLayout(spk_actions, spacing=SPACING["xs"])
        spk_flow.setContentsMargins(0, 0, 0, 0)
        self.add_spk_btn = make_button("Add Speaker")
        self.add_spk_btn.clicked.connect(self._add_speaker)
        self.rename_spk_btn = make_button("Rename")
        self.rename_spk_btn.clicked.connect(self._rename_speaker)
        self.color_spk_btn = make_button("Color")
        self.color_spk_btn.clicked.connect(self._recolor_speaker)
        self.merge_spk_btn = make_button("Merge Into…")
        self.merge_spk_btn.clicked.connect(self._merge_speaker)
        self.spk_lane_combo = configure_rich_combo(QComboBox())
        for ln in CAPTION_LANES:
            self.spk_lane_combo.addItem(LANE_LABELS[ln], ln)
        self.spk_lane_combo.currentIndexChanged.connect(self._on_speaker_lane_changed)
        for w in (self.add_spk_btn, self.rename_spk_btn, self.color_spk_btn, self.merge_spk_btn, self.spk_lane_combo):
            spk_flow.addWidget(w)
        spk_card.body_layout().addWidget(spk_actions)
        left_layout.addWidget(spk_card)

        # Right pane: Caption Event List + Event Inspector
        right_col = QWidget()
        right_layout = QVBoxLayout(right_col)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(SPACING["sm"])

        events_card = SectionCard("Caption Events", vector_text=True)
        ev_head_wrap = QWidget()
        ev_head_wrap.setObjectName("manualActions")
        ev_head_wrap.setStyleSheet("QWidget#manualActions { background: transparent; }")
        ev_head = FlowLayout(ev_head_wrap, spacing=SPACING["xs"])
        ev_head.setContentsMargins(0, 0, 0, 0)
        self.domain_combo = configure_rich_combo(QComboBox())
        self.domain_combo.addItem("Clip-Local Time", "clip_local")
        self.domain_combo.addItem("Composition Time", "composition")
        self.domain_combo.currentIndexChanged.connect(self._on_domain_changed)
        ev_head.addWidget(VectorLabel("Display timing:", objectName="muted"))
        ev_head.addWidget(configure_input(self.domain_combo))
        self.add_ev_btn = make_button("Add Caption")
        self.add_ev_btn.clicked.connect(self._add_manual_caption)
        ev_head.addWidget(self.add_ev_btn)
        events_card.body_layout().addWidget(ev_head_wrap)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["#", "On", "Clip / Time", "Speaker", "Caption Text", "Style"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setMinimumHeight(240)
        self.table.itemSelectionChanged.connect(self._on_table_selection_changed)
        self.table.itemChanged.connect(self._on_table_item_changed)
        events_card.body_layout().addWidget(self.table, 1)
        right_layout.addWidget(events_card, 2)

        # Selected Caption Inspector
        insp_card = SectionCard("Edit Selected Caption", vector_text=True)
        insp_form = configure_form_layout(QFormLayout(), vertical_spacing=SPACING["xs"])

        text_wrap = QWidget()
        text_wrap.setObjectName("manualActions")
        text_wrap.setStyleSheet("QWidget#manualActions { background: transparent; }")
        text_row = FlowLayout(text_wrap, spacing=SPACING["xs"])
        text_row.setContentsMargins(0, 0, 0, 0)
        self.ev_text_input = QLineEdit()
        self.ev_text_input.setMinimumWidth(180)
        self.ev_text_input.setPlaceholderText("Select a caption row to edit text…")
        self.ev_text_input.editingFinished.connect(self._apply_text_edit)
        self.apply_text_btn = make_button("Apply Text")
        self.apply_text_btn.clicked.connect(self._apply_text_edit)
        self.restore_text_btn = make_button("Restore Original")
        self.restore_text_btn.clicked.connect(self._restore_original_text)
        for w in (self.ev_text_input, self.apply_text_btn, self.restore_text_btn):
            text_row.addWidget(w)
        insp_form.addRow("Text", text_wrap)

        time_wrap = QWidget()
        time_wrap.setObjectName("manualActions")
        time_wrap.setStyleSheet("QWidget#manualActions { background: transparent; }")
        time_row = FlowLayout(time_wrap, spacing=SPACING["xs"])
        time_row.setContentsMargins(0, 0, 0, 0)
        self.ev_start_input = QLineEdit()
        self.ev_start_input.setFixedWidth(104)
        self.ev_start_input.setPlaceholderText("00:00:00.000")
        self.ev_end_input = QLineEdit()
        self.ev_end_input.setFixedWidth(104)
        self.ev_end_input.setPlaceholderText("00:00:01.000")
        self.apply_time_btn = make_button("Apply Timing")
        self.apply_time_btn.clicked.connect(self._apply_timing_edit)
        for w in (
            VectorLabel("Start:", objectName="muted"), self.ev_start_input,
            VectorLabel("End:", objectName="muted"), self.ev_end_input,
            self.apply_time_btn,
        ):
            time_row.addWidget(w)
        insp_form.addRow("Timing", time_wrap)

        meta_wrap = QWidget()
        meta_wrap.setObjectName("manualActions")
        meta_wrap.setStyleSheet("QWidget#manualActions { background: transparent; }")
        meta_row = FlowLayout(meta_wrap, spacing=SPACING["xs"])
        meta_row.setContentsMargins(0, 0, 0, 0)
        self.ev_speaker_combo = configure_rich_combo(QComboBox())
        self.ev_speaker_combo.currentIndexChanged.connect(self._apply_event_speaker)
        self.ev_lane_combo = configure_rich_combo(QComboBox())
        self.ev_lane_combo.addItem("Auto Lane", "")
        for ln in CAPTION_LANES:
            self.ev_lane_combo.addItem(LANE_LABELS[ln], ln)
        self.ev_lane_combo.currentIndexChanged.connect(self._apply_event_lane)
        self.ev_anim_combo = configure_rich_combo(QComboBox())
        self.ev_anim_combo.addItem("Preset Default", "")
        for anim in SUBTITLE_ANIMATIONS:
            self.ev_anim_combo.addItem(anim, anim)
        self.ev_anim_combo.currentIndexChanged.connect(self._apply_event_animation)
        for cb in (self.ev_speaker_combo, self.ev_lane_combo, self.ev_anim_combo):
            cb.setMinimumWidth(120)
            cb.setMaximumWidth(180)
            meta_row.addWidget(cb)
        insp_form.addRow("Speaker / Lane / Anim", meta_wrap)

        ev_actions = QWidget()
        ev_actions.setObjectName("manualActions")
        ev_actions.setStyleSheet("QWidget#manualActions { background: transparent; }")
        ev_act_flow = FlowLayout(ev_actions, spacing=SPACING["xs"])
        ev_act_flow.setContentsMargins(0, 0, 0, 0)
        self.emphasize_btn = make_button("Emphasize Word(s)")
        self.emphasize_btn.clicked.connect(self._edit_emphasis)
        self.split_btn = make_button("Split Caption")
        self.split_btn.clicked.connect(self._split_selected)
        self.merge_btn = make_button("Merge Next")
        self.merge_btn.clicked.connect(self._merge_next)
        self.delete_btn = make_button("Delete Caption")
        self.delete_btn.clicked.connect(self._delete_selected)
        for btn in (self.emphasize_btn, self.split_btn, self.merge_btn, self.delete_btn):
            ev_act_flow.addWidget(btn)
        insp_form.addRow("Actions", ev_actions)

        insp_card.body_layout().addLayout(insp_form)
        right_layout.addWidget(insp_card)

        self.board.addWidget(left_col, 2)
        self.board.addWidget(right_col, 3)
        self.scroll.setWidget(body)
        root.addWidget(self.scroll, 1)

        self.refresh()

    @property
    def busy(self) -> bool:
        return self.asr_task.busy or self.frame_task.busy or self.exact_task.busy

    def cancel_all(self) -> None:
        self._exact_debounce.stop()
        self.asr_task.cancel()
        self.frame_task.cancel()
        self.exact_task.cancel()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "board"):
            direction = QBoxLayout.Direction.LeftToRight if self.width() >= 1020 else QBoxLayout.Direction.TopToBottom
            if self.board.direction() != direction:
                self.board.setDirection(direction)

    # ------------------------------------------------------------------
    # Transcription lifecycle
    # ------------------------------------------------------------------

    def start_transcription(self, *, confirm_overwrite: bool = True) -> None:
        if self.asr_task.busy:
            return
        if self.project.source is None or not self.project.clips:
            self.status_label.setText("Open a video and select at least one clip first.")
            return
        preserve_edits = False
        if confirm_overwrite and self.project.subtitles.has_manual_edits():
            box = QMessageBox(self)
            box.setWindowTitle("Regenerate subtitles?")
            box.setText("This project has manually edited captions. How should regeneration proceed?")
            keep_btn = box.addButton("Keep Manual Edits", QMessageBox.ButtonRole.AcceptRole)
            replace_btn = box.addButton("Replace All Captions", QMessageBox.ButtonRole.DestructiveRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.exec()
            clicked = box.clickedButton()
            if clicked is keep_btn:
                preserve_edits = True
            elif clicked is replace_btn:
                preserve_edits = False
            else:
                return

        self.history.push(self.project.subtitles)
        settings_store = self._settings_provider() if callable(self._settings_provider) else SettingsStore()
        speech = settings_store.speech()
        default_model = str(settings_store.data.get("whisper_model") or "large-v2")
        device = str(settings_store.data.get("whisper_device") or "auto")
        cache_enabled = settings_store.cache_enabled()

        self.asr_progress.setValue(0)
        self.asr_progress.setVisible(True)
        self.generate_btn.setEnabled(False)
        self.cancel_asr_btn.setVisible(True)
        self.status_label.setText("Preparing selected audio…")

        def _work(manager):
            return transcribe_selected_clips(
                self.project,
                manager,
                speech_settings=speech,
                default_model=default_model,
                device_preference=device,
                cache_enabled=cache_enabled,
                progress=lambda pct, msg: self._progress_signal.emit(pct, msg),
                preserve_manual_edits=preserve_edits,
            )

        self.asr_task.start("Manual selected-range transcription", _work, self._on_asr_succeeded, self._on_asr_failed)

    def cancel_transcription(self) -> None:
        self.asr_task.cancel()
        self.asr_progress.setVisible(False)
        self.cancel_asr_btn.setVisible(False)
        self.generate_btn.setEnabled(True)
        self.status_label.setText("Transcription cancelled. Existing edits and selections preserved.")

    def _apply_asr_progress(self, pct: int, stage: str) -> None:
        self.asr_progress.setValue(max(0, min(100, pct)))
        self.status_label.setText(stage)

    def _on_asr_succeeded(self, summary) -> None:
        self.asr_progress.setVisible(False)
        self.cancel_asr_btn.setVisible(False)
        self.generate_btn.setEnabled(True)
        self.project.subtitles.reviewed = True
        note = (
            f"Generated {len(summary.events)} caption(s) from "
            f"{summary.selected_duration_ms / 1000:.1f} s selected footage "
            f"(model: {summary.model}, cache hits: {summary.cache_hits})."
        )
        if summary.warnings:
            note += " " + " ".join(summary.warnings[:2])
        self.status_label.setText(note)
        self._selected_event_id = summary.events[0].id if summary.events else None
        self.refresh()

    def _on_asr_failed(self, message: str) -> None:
        self.asr_progress.setVisible(False)
        self.cancel_asr_btn.setVisible(False)
        self.generate_btn.setEnabled(True)
        self.status_label.setText(f"Transcription failed: {message}")
        QMessageBox.warning(self, "Subtitle generation failed", message)

    # ------------------------------------------------------------------
    # Refresh & synchronization
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        ensure_unknown_speaker(self.project.subtitles)
        self._sync_quick_style()
        self._refresh_speakers()
        self._refresh_table()
        self._refresh_inspector()
        self._refresh_validation()
        self._update_preview_overlay()
        self.undo_btn.setEnabled(self.history.can_undo())
        self.redo_btn.setEnabled(self.history.can_redo())

    def _sync_quick_style(self) -> None:
        sub = self.project.editing.subtitles
        with QSignalBlocker(self.quick_preset):
            self.quick_preset.setCurrentIndex(max(0, self.quick_preset.findData(sub.style)))
        with QSignalBlocker(self.quick_font):
            self.quick_font.setCurrentIndex(max(0, self.quick_font.findData(sub.font_family)))
        with QSignalBlocker(self.quick_anim):
            self.quick_anim.setCurrentIndex(max(0, self.quick_anim.findData(sub.animation)))
        with QSignalBlocker(self.quick_spk_colors):
            self.quick_spk_colors.setChecked(sub.speaker_colors)
        with QSignalBlocker(self.quick_lanes):
            self.quick_lanes.setChecked(sub.dynamic_position)

    def _on_quick_style_changed(self) -> None:
        sub = self.project.editing.subtitles
        sub.style = self.quick_preset.currentData() or sub.style
        sub.font_family = self.quick_font.currentData() or ""
        sub.animation = self.quick_anim.currentData() or sub.animation
        sub.speaker_colors = self.quick_spk_colors.isChecked()
        sub.dynamic_position = self.quick_lanes.isChecked()
        self._update_preview_overlay()
        self._refresh_validation()
        if self.auto_exact_cb.isChecked():
            self._exact_debounce.start()

    def _refresh_speakers(self) -> None:
        prev_row = self.speaker_list.currentRow()
        with QSignalBlocker(self.speaker_list):
            self.speaker_list.clear()
            for spk in self.project.subtitles.speakers:
                count = sum(1 for ev in self.project.subtitles.events if ev.speaker_id == spk.id)
                item = QListWidgetItem(
                    f"● {spk.name}   [{spk.origin}] · {LANE_LABELS.get(spk.default_lane, spk.default_lane)} · {count} cue(s)"
                )
                item.setData(Qt.ItemDataRole.UserRole, spk.id)
                item.setForeground(QColor(spk.color))
                self.speaker_list.addItem(item)
            if 0 <= prev_row < self.speaker_list.count():
                self.speaker_list.setCurrentRow(prev_row)
            elif self.speaker_list.count() > 0:
                self.speaker_list.setCurrentRow(0)

        with QSignalBlocker(self.ev_speaker_combo):
            self.ev_speaker_combo.clear()
            for spk in self.project.subtitles.speakers:
                self.ev_speaker_combo.addItem(spk.name, spk.id)
        self._on_speaker_selected(self.speaker_list.currentRow())

    def _selected_speaker_id(self) -> str | None:
        item = self.speaker_list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _on_speaker_selected(self, _row: int) -> None:
        spk = self.project.subtitles.speaker(self._selected_speaker_id())
        editable = spk is not None and spk.id != UNKNOWN_SPEAKER_ID
        self.rename_spk_btn.setEnabled(editable)
        self.color_spk_btn.setEnabled(spk is not None)
        self.merge_spk_btn.setEnabled(editable and len(self.project.subtitles.speakers) > 1)
        self.spk_lane_combo.setEnabled(spk is not None)
        if spk is not None:
            with QSignalBlocker(self.spk_lane_combo):
                self.spk_lane_combo.setCurrentIndex(max(0, self.spk_lane_combo.findData(spk.default_lane)))

    def _ordered_events(self):
        comp = self.project.composition()
        clip_order = {clip.id: idx for idx, (clip, _, _) in enumerate(comp)}
        return sorted(
            self.project.subtitles.events,
            key=lambda ev: (clip_order.get(ev.clip_id, 9999), ev.start_ms, ev.end_ms, ev.id),
        )

    def _refresh_table(self) -> None:
        events = self._ordered_events()
        clips_by_id = {c.id: c for c in self.project.clips}
        speakers_by_id = {s.id: s for s in self.project.subtitles.speakers}
        comp = self.project.composition()
        domain_tag = "Comp" if self._time_domain == "composition" else "Local"
        self.table.setHorizontalHeaderLabels([
            "#", "On", f"Clip · Time ({domain_tag})", "Speaker", "Caption Text", "Anim",
        ])

        def _short_tc(ms: int) -> str:
            s, m = divmod(max(0, ms), 1000)
            mins, secs = divmod(s, 60)
            return f"{mins:02d}:{secs:02d}.{m // 100}"

        selected_row = -1
        with QSignalBlocker(self.table):
            self.table.setRowCount(len(events))
            for row, ev in enumerate(events):
                clip = clips_by_id.get(ev.clip_id)
                clip_name = clip.name if clip else "?"
                spk = speakers_by_id.get(ev.speaker_id)
                spk_name = spk.name if spk else "Unknown"
                if self._time_domain == "composition":
                    s_ms = clip_to_composition_ms(ev.start_ms, ev.clip_id, comp)
                    e_ms = clip_to_composition_ms(ev.end_ms, ev.clip_id, comp)
                    span_txt = f"{_short_tc(s_ms)}–{_short_tc(e_ms)}" if (s_ms is not None and e_ms is not None) else "—"
                else:
                    span_txt = f"{_short_tc(ev.start_ms)}–{_short_tc(ev.end_ms)}"

                num_item = QTableWidgetItem(str(row + 1))
                num_item.setData(Qt.ItemDataRole.UserRole, ev.id)
                on_item = QTableWidgetItem("")
                on_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
                on_item.setCheckState(Qt.CheckState.Checked if ev.enabled else Qt.CheckState.Unchecked)
                on_item.setData(Qt.ItemDataRole.UserRole, ev.id)
                spk_item = QTableWidgetItem(spk_name)
                if spk is not None:
                    spk_item.setForeground(QColor(spk.color))
                text_prefix = "✎ " if ev.edited else ""
                anim_info = ev.animation or self.project.editing.subtitles.animation

                self.table.setItem(row, 0, num_item)
                self.table.setItem(row, 1, on_item)
                self.table.setItem(row, 2, QTableWidgetItem(f"{clip_name} · {span_txt}"))
                self.table.setItem(row, 3, spk_item)
                self.table.setItem(row, 4, QTableWidgetItem(text_prefix + ev.text))
                self.table.setItem(row, 5, QTableWidgetItem(anim_info))
                if ev.id == self._selected_event_id:
                    selected_row = row

            if selected_row >= 0:
                self.table.selectRow(selected_row)
            elif events:
                self._selected_event_id = events[0].id
                self.table.selectRow(0)
            else:
                self._selected_event_id = None

    def _on_table_selection_changed(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        item = self.table.item(row, 0)
        ev_id = item.data(Qt.ItemDataRole.UserRole) if item else None
        if ev_id != self._selected_event_id:
            self._selected_event_id = ev_id
            self._refresh_inspector()
            self._seek_preview_to_selected()

    def _on_table_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 1:
            return
        ev_id = item.data(Qt.ItemDataRole.UserRole)
        if not ev_id:
            return
        self.history.push(self.project.subtitles)
        set_event_enabled(self.project.subtitles, ev_id, item.checkState() == Qt.CheckState.Checked)
        self._update_preview_overlay()
        self._refresh_validation()

    def _refresh_inspector(self) -> None:
        ev = self.project.subtitles.event(self._selected_event_id)
        has_ev = ev is not None
        for w in (
            self.ev_text_input, self.apply_text_btn, self.ev_start_input, self.ev_end_input,
            self.apply_time_btn, self.ev_speaker_combo, self.ev_lane_combo, self.ev_anim_combo,
            self.emphasize_btn, self.split_btn, self.merge_btn, self.delete_btn,
            self.exact_btn, self.play_caption_btn,
        ):
            w.setEnabled(has_ev)
        if not ev:
            self.ev_text_input.clear()
            self.ev_start_input.clear()
            self.ev_end_input.clear()
            self.restore_text_btn.setEnabled(False)
            self.timecode_label.setText("Clip: — · Source: — · Composition: —")
            return

        with QSignalBlocker(self.ev_text_input):
            self.ev_text_input.setText(ev.text)
        with QSignalBlocker(self.ev_start_input):
            self.ev_start_input.setText(timestamp(ev.start_ms))
        with QSignalBlocker(self.ev_end_input):
            self.ev_end_input.setText(timestamp(ev.end_ms))
        self.restore_text_btn.setEnabled(bool(ev.edited and ev.original_text and ev.original_text != ev.text))
        with QSignalBlocker(self.ev_speaker_combo):
            self.ev_speaker_combo.setCurrentIndex(max(0, self.ev_speaker_combo.findData(ev.speaker_id)))
        with QSignalBlocker(self.ev_lane_combo):
            lane = ev.position.lane if ev.position else ""
            self.ev_lane_combo.setCurrentIndex(max(0, self.ev_lane_combo.findData(lane)))
        with QSignalBlocker(self.ev_anim_combo):
            self.ev_anim_combo.setCurrentIndex(max(0, self.ev_anim_combo.findData(ev.animation)))

        clip = next((c for c in self.project.clips if c.id == ev.clip_id), None)
        comp_start = clip_to_composition_ms(ev.start_ms, ev.clip_id, self.project.composition())
        src_start = (clip.start_ms + ev.start_ms) if clip else ev.source_start_ms
        self.timecode_label.setText(
            f"Clip-Local: {timestamp(ev.start_ms)}–{timestamp(ev.end_ms)}   ·   "
            f"Source: {timestamp(src_start)}   ·   "
            f"Composition: {timestamp(comp_start) if comp_start is not None else '—'}"
        )

    def _refresh_validation(self) -> None:
        style = resolve_subtitle_style(self.project.editing.subtitles)
        report = validate_subtitle_events(self.project, resolved_font_fallback=style.font.fallback_reason)
        if report.errors:
            self.validation_label.setText(f"{len(report.errors)} error(s), {len(report.warnings)} warning(s)")
            self.validation_label.setToolTip("\n".join(i.message for i in report.issues[:10]))
        elif report.warnings:
            self.validation_label.setText(f"Valid · {len(report.warnings)} warning(s)")
            self.validation_label.setToolTip("\n".join(i.message for i in report.warnings[:10]))
        else:
            self.validation_label.setText("Validated")
            self.validation_label.setToolTip("All subtitle events passed validation.")

    # ------------------------------------------------------------------
    # Preview frame decoding & exact FFmpeg/libass rendering
    # ------------------------------------------------------------------

    def _seek_preview_to_selected(self) -> None:
        ev = self.project.subtitles.event(self._selected_event_id)
        source = self.project.source
        if ev is None or source is None:
            self.canvas.clear()
            return
        clip = next((c for c in self.project.clips if c.id == ev.clip_id), None)
        if clip is None:
            return
        mid_local = ev.start_ms + ev.duration_ms // 2
        target_us = (clip.start_ms + mid_local) * 1000
        self._update_preview_overlay()
        self.frame_task.cancel()
        self.frame_task.start(
            "Subtitle review frame decode",
            lambda manager: decode_frame(source, target_us, 0, manager, width=720),
            self._on_frame_decoded,
            lambda _msg: None,
        )
        if self.auto_exact_cb.isChecked():
            self._exact_debounce.start()

    def _on_frame_decoded(self, frame) -> None:
        if frame is None or self.project.source is None:
            return
        rgb = frame.rgb
        h, w = rgb.shape[:2]
        img = QImage(rgb.data, w, h, rgb.strides[0], QImage.Format.Format_RGB888).copy()
        if self.project.source.rotation:
            img = img.transformed(QTransform().rotate(-self.project.source.rotation))
        src = self.project.source
        vw, vh = (src.height, src.width) if src.rotation % 180 else (src.width, src.height)
        self.canvas.set_decoded_frame(QPixmap.fromImage(img), (vw or w, vh or h))

    def _update_preview_overlay(self) -> None:
        ev = self.project.subtitles.event(self._selected_event_id)
        src = self.project.source
        if ev is None or src is None:
            self.canvas.set_overlay((), "Arial Black", True)
            return
        vw, vh = (src.height, src.width) if src.rotation % 180 else (src.width, src.height)
        vw, vh = max(64, vw or 1280), max(64, vh or 720)
        clip_events = self.project.subtitles.events_for_clip(ev.clip_id, enabled_only=True)
        placed = layout_subtitle_events(clip_events, self.project.subtitles.speakers, self.project.editing.subtitles, vw, vh)
        mid = ev.start_ms + max(1, ev.duration_ms // 2)
        active = tuple(p for p in placed if p.start_ms <= mid < p.end_ms)
        style = resolve_subtitle_style(self.project.editing.subtitles)
        self.canvas.set_overlay(active, style.font.resolved, style.bold)
        self.preview_mode_label.setText("Preview mode: Interactive Approximation")

    def _render_exact_preview(self) -> None:
        ev = self.project.subtitles.event(self._selected_event_id)
        source = self.project.source
        if ev is None or source is None:
            return
        mid_local = ev.start_ms + max(1, ev.duration_ms // 2)
        out_png = self._preview_tmp_dir / f"exact-{ev.id[:8]}.png"
        self.exact_task.cancel()
        self.status_label.setText("Rendering exact FFmpeg/libass preview frame…")
        self.exact_task.start(
            "Exact subtitle preview frame",
            lambda manager: render_accurate_subtitle_frame(source, self.project, ev.clip_id, mid_local, out_png, manager),
            self._on_exact_frame_ready,
            lambda msg: self.status_label.setText(f"Exact preview unavailable: {msg}"),
        )

    def _on_exact_frame_ready(self, png_path: Path) -> None:
        pm = QPixmap(str(png_path))
        if not pm.isNull():
            self.canvas.set_exact_frame(pm)
            self.preview_mode_label.setText("Preview mode: Exact FFmpeg/libass Render")
            self.status_label.setText("Exact FFmpeg/libass frame rendered.")

    def _play_selected_caption(self) -> None:
        ev = self.project.subtitles.event(self._selected_event_id)
        if ev is None:
            return
        clip = next((c for c in self.project.clips if c.id == ev.clip_id), None)
        if clip is None:
            return
        s = max(clip.start_ms, clip.start_ms + ev.start_ms - 300)
        e = min(clip.end_ms, clip.start_ms + ev.end_ms + 300)
        self.play_source_range_requested.emit(s, e)

    # ------------------------------------------------------------------
    # Caption & Speaker editing actions
    # ------------------------------------------------------------------

    def _on_domain_changed(self) -> None:
        self._time_domain = self.domain_combo.currentData() or "clip_local"
        self._refresh_table()

    def _apply_text_edit(self) -> None:
        if not self._selected_event_id:
            return
        new_text = self.ev_text_input.text().strip()
        ev = self.project.subtitles.event(self._selected_event_id)
        if ev is None or not new_text or new_text == ev.text:
            return
        self.history.push(self.project.subtitles)
        if edit_event_text(self.project.subtitles, self._selected_event_id, new_text):
            self.refresh()

    def _restore_original_text(self) -> None:
        if not self._selected_event_id:
            return
        self.history.push(self.project.subtitles)
        if restore_event_original_text(self.project.subtitles, self._selected_event_id):
            self.refresh()

    def _apply_timing_edit(self) -> None:
        ev = self.project.subtitles.event(self._selected_event_id)
        if ev is None:
            return
        clip = next((c for c in self.project.clips if c.id == ev.clip_id), None)
        if clip is None:
            return
        try:
            s = parse_timestamp(self.ev_start_input.text())
            e = parse_timestamp(self.ev_end_input.text())
        except ValueError as err:
            QMessageBox.warning(self, "Invalid timing", str(err))
            return
        self.history.push(self.project.subtitles)
        if not edit_event_timing(self.project.subtitles, ev.id, s, e, clip_start_ms=clip.start_ms, clip_duration_ms=clip.duration_ms):
            QMessageBox.warning(self, "Invalid timing", "Start must be before End and within the clip duration.")
            return
        self.refresh()

    def _apply_event_speaker(self) -> None:
        if not self._selected_event_id:
            return
        spk_id = self.ev_speaker_combo.currentData()
        ev = self.project.subtitles.event(self._selected_event_id)
        if not spk_id or ev is None or ev.speaker_id == spk_id:
            return
        self.history.push(self.project.subtitles)
        reassign_event_speaker(self.project.subtitles, ev.id, spk_id)
        self.refresh()

    def _apply_event_lane(self) -> None:
        ev = self.project.subtitles.event(self._selected_event_id)
        if ev is None:
            return
        lane = self.ev_lane_combo.currentData() or ""
        cur_lane = ev.position.lane if ev.position else ""
        if lane == cur_lane:
            return
        self.history.push(self.project.subtitles)
        pos = SubtitlePositionOverride(lane=lane) if lane else None
        self.project.subtitles.events = tuple(
            replace(item, position=pos) if item.id == ev.id else item
            for item in self.project.subtitles.events
        )
        self.refresh()

    def _apply_event_animation(self) -> None:
        ev = self.project.subtitles.event(self._selected_event_id)
        if ev is None:
            return
        anim = self.ev_anim_combo.currentData() or ""
        if anim == ev.animation:
            return
        self.history.push(self.project.subtitles)
        self.project.subtitles.events = tuple(
            replace(item, animation=anim) if item.id == ev.id else item
            for item in self.project.subtitles.events
        )
        self.refresh()

    def _edit_emphasis(self) -> None:
        ev = self.project.subtitles.event(self._selected_event_id)
        if ev is None:
            return
        tokens = ev.text.split()
        if not tokens:
            return
        numbered = " ".join(f"[{i + 1}]{w}" for i, w in enumerate(tokens))
        val, ok = QInputDialog.getText(
            self,
            "Emphasize words",
            f"Enter word range (e.g. 1-{len(tokens)} or 2-3), or leave blank to clear:\n{numbered}",
            text=f"{ev.emphasis[0].start_word + 1}-{ev.emphasis[0].end_word}" if ev.emphasis else "",
        )
        if not ok:
            return
        self.history.push(self.project.subtitles)
        clean = val.strip()
        if not clean:
            spans: tuple[EmphasisSpan, ...] = ()
        else:
            parts = clean.split("-", 1)
            try:
                start_i = max(0, int(parts[0]) - 1)
                end_i = min(len(tokens), int(parts[-1]))
                if end_i <= start_i:
                    raise ValueError
            except ValueError:
                QMessageBox.warning(self, "Invalid word range", "Enter a valid 1-based range like 2-3.")
                return
            spans = (EmphasisSpan(start_i, end_i, color="#FFD60A", scale=1.22, bold=True, glow=True),)
        self.project.subtitles.events = tuple(
            replace(item, emphasis=spans, edited=True) if item.id == ev.id else item
            for item in self.project.subtitles.events
        )
        self.refresh()

    def _add_manual_caption(self) -> None:
        if not self.project.clips:
            return
        clip_names = [f"{i + 1}. {c.name}" for i, c in enumerate(self.project.clips)]
        chosen, ok = QInputDialog.getItem(self, "Choose clip", "Add caption to clip:", clip_names, 0, False)
        if not ok:
            return
        clip = self.project.clips[clip_names.index(chosen)]
        text, ok = QInputDialog.getText(self, "New caption", "Caption text:")
        if not ok or not text.strip():
            return
        self.history.push(self.project.subtitles)
        ev = add_manual_event(
            self.project.subtitles,
            clip,
            text.strip(),
            0,
            min(clip.duration_ms, 1500),
            speaker_id=self._selected_speaker_id() or UNKNOWN_SPEAKER_ID,
        )
        self._selected_event_id = ev.id
        self.refresh()

    def _split_selected(self) -> None:
        if not self._selected_event_id:
            return
        self.history.push(self.project.subtitles)
        res = split_event(self.project.subtitles, self._selected_event_id)
        if res is None:
            QMessageBox.information(self, "Cannot split", "Caption needs at least two words and 100 ms duration.")
            return
        self._selected_event_id = res[0].id
        self.refresh()

    def _merge_next(self) -> None:
        events = self._ordered_events()
        idx = next((i for i, e in enumerate(events) if e.id == self._selected_event_id), -1)
        if idx < 0 or idx + 1 >= len(events):
            return
        first, second = events[idx], events[idx + 1]
        allow_diff = False
        if first.speaker_id != second.speaker_id:
            ans = QMessageBox.question(
                self,
                "Merge different speakers?",
                "These adjacent captions belong to different speakers. Merge them anyway?",
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
            allow_diff = True
        self.history.push(self.project.subtitles)
        try:
            merged = merge_events(self.project.subtitles, first.id, second.id, allow_different_speakers=allow_diff)
        except ValueError as err:
            QMessageBox.warning(self, "Cannot merge", str(err))
            return
        if merged is not None:
            self._selected_event_id = merged.id
            self.refresh()

    def _delete_selected(self) -> None:
        if not self._selected_event_id:
            return
        self.history.push(self.project.subtitles)
        remove_event(self.project.subtitles, self._selected_event_id)
        self._selected_event_id = None
        self.refresh()

    def _add_speaker(self) -> None:
        name, ok = QInputDialog.getText(self, "Add Speaker", "Speaker name:")
        if not ok:
            return
        self.history.push(self.project.subtitles)
        create_speaker(self.project.subtitles, name=name)
        self.refresh()

    def _rename_speaker(self) -> None:
        spk = self.project.subtitles.speaker(self._selected_speaker_id())
        if spk is None or spk.id == UNKNOWN_SPEAKER_ID:
            return
        name, ok = QInputDialog.getText(self, "Rename Speaker", "New speaker name:", text=spk.name)
        if not ok or not name.strip():
            return
        self.history.push(self.project.subtitles)
        rename_speaker(self.project.subtitles, spk.id, name)
        self.refresh()

    def _recolor_speaker(self) -> None:
        spk = self.project.subtitles.speaker(self._selected_speaker_id())
        if spk is None:
            return
        chosen = QColorDialog.getColor(QColor(spk.color), self, f"Color for {spk.name}")
        if not chosen.isValid():
            return
        self.history.push(self.project.subtitles)
        update_speaker_style(self.project.subtitles, spk.id, color=normalize_hex_color(chosen.name()))
        self.refresh()

    def _on_speaker_lane_changed(self) -> None:
        spk = self.project.subtitles.speaker(self._selected_speaker_id())
        lane = self.spk_lane_combo.currentData()
        if spk is None or not lane or lane == spk.default_lane:
            return
        self.history.push(self.project.subtitles)
        update_speaker_style(self.project.subtitles, spk.id, default_lane=lane)
        self.refresh()

    def _merge_speaker(self) -> None:
        src = self.project.subtitles.speaker(self._selected_speaker_id())
        if src is None or src.id == UNKNOWN_SPEAKER_ID:
            return
        targets = [s for s in self.project.subtitles.speakers if s.id != src.id]
        if not targets:
            return
        labels = [s.name for s in targets]
        chosen, ok = QInputDialog.getItem(
            self, "Merge Speaker", f"Reassign all captions from '{src.name}' to:", labels, 0, False,
        )
        if not ok:
            return
        dst = targets[labels.index(chosen)]
        self.history.push(self.project.subtitles)
        moved = merge_speakers(self.project.subtitles, src.id, dst.id)
        self.status_label.setText(f"Merged '{src.name}' into '{dst.name}' ({moved} caption(s) preserved).")
        self.refresh()

    def _undo(self) -> None:
        if self.history.undo(self.project.subtitles):
            self.refresh()

    def _redo(self) -> None:
        if self.history.redo(self.project.subtitles):
            self.refresh()

    # ------------------------------------------------------------------
    # Import / Export & Queue handoff
    # ------------------------------------------------------------------

    def _import_srt(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "Import SRT Subtitles", "", "SubRip (*.srt)")
        if not filename:
            return
        domain_label, ok = QInputDialog.getItem(
            self,
            "SRT Time Domain",
            "How are timestamps in this SRT file timed?",
            ["Source Video Time", "Clip-Local Time (single clip)"],
            0,
            False,
        )
        if not ok:
            return
        clip_id = None
        if domain_label.startswith("Clip-Local"):
            clip_names = [f"{i + 1}. {c.name}" for i, c in enumerate(self.project.clips)]
            chosen, ok = QInputDialog.getItem(self, "Target Clip", "Apply clip-local SRT to:", clip_names, 0, False)
            if not ok:
                return
            clip_id = self.project.clips[clip_names.index(chosen)].id
            domain = "clip_local"
        else:
            domain = "source"
        self.history.push(self.project.subtitles)
        try:
            added = import_srt_to_manual(Path(filename), self.project, time_domain=domain, clip_id=clip_id)
        except Exception as err:
            QMessageBox.warning(self, "SRT import failed", str(err))
            return
        self.status_label.setText(f"Imported {len(added)} caption(s) from {Path(filename).name}.")
        self.refresh()

    def _export_srt(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(self, "Export Composition SRT", "subtitles.srt", "SubRip (*.srt)")
        if not filename:
            return
        count = write_composed_srt(self.project, Path(filename))
        self.status_label.setText(
            f"Exported {count} caption(s) to {Path(filename).name}. "
            "Note: SRT preserves text and timing only (not expressive colors/glow/animations)."
        )

    def _export_ass(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(self, "Export Styled ASS", "subtitles.ass", "ASS Subtitles (*.ass)")
        if not filename:
            return
        src = self.project.source
        res = (src.width or 1920, src.height or 1080) if src else (1920, 1080)
        placed, _font = write_composed_ass(self.project, res, Path(filename))
        self.status_label.setText(f"Exported {len(placed)} styled caption(s) to {Path(filename).name}.")

    def _request_export(self) -> None:
        self.project.subtitles.reviewed = True
        try:
            validate_export(self.project)
        except ValueError as err:
            QMessageBox.warning(self, "Cannot queue export", str(err))
            return
        self.export_requested.emit()
