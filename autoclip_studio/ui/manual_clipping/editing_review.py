"""Focused Editing Review workspace & Local Asset Library browser for Manual Clipping Phase 3.

Provides a lightweight event-based editing review interface (NOT a bloated NLE):
  - Visual composition overview bar with clip blocks, transition markers, and event ticks.
  - Real short FFmpeg-rendered effect/overlay/transition preview playback (cancellable, cached).
  - Per-boundary transition selector & preview.
  - Filterable event list (visual effects, overlays, sound effects) with enable & lock toggles.
  - Schema-driven event inspector (reads directly from EFFECT_REGISTRY).
  - Local Asset Library dialog (bundled CC0-1.0 graphics & SFX + user imports, thumbnails, relink).
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QRectF, QSignalBlocker, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QAbstractItemView, QBoxLayout, QCheckBox, QComboBox, QDialog, QDoubleSpinBox,
    QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QInputDialog,
    QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QScrollArea,
    QSizePolicy, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ...manual_ai_director import (
    AIComedyDirectorService,
    LiveDirectorProvider,
    approve_candidate_plan,
    is_snapshot_stale,
    reject_candidate_plan,
)
from ...manual_assets import ASSET_CATEGORIES, AssetLibrary, AssetRecord
from ...manual_editing_plan import (
    AudioEffectEvent,
    EFFECT_REGISTRY,
    EditingPlanHistory,
    INTENSITY_LEVELS,
    OVERLAY_MODES,
    OverlayEvent,
    TRANSITION_REGISTRY,
    VisualEffectEvent,
    build_composition_timeline,
    create_effect_event,
    set_boundary_transition,
    validate_editing_plan,
)
from ...manual_export import validate_export
from ...manual_ffmpeg_compiler import (
    discover_ffmpeg_capabilities,
    render_clip_event_preview,
    render_transition_preview,
)
from ...manual_project import ManualProject, timestamp
from ..components import make_button
from ..dropdown import configure_rich_combo
from ..style import FlowLayout, configure_form_layout, configure_input, protect_from_wheel
from ..theme import SPACING, SectionCard, theme_manager
from ..vector_text import VectorLabel
from .tasks import MediaTask


class CompositionOverviewWidget(QWidget):
    """Lightweight read-only overview of ordered clips, transitions, and scheduled event markers."""

    clip_clicked = Signal(str)

    def __init__(self, project: ManualProject) -> None:
        super().__init__()
        self.project = project
        self._clip_rects: list[tuple[QRectF, str]] = []
        self.setMinimumHeight(58)
        self.setMaximumHeight(68)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def mousePressEvent(self, event) -> None:
        pos = event.position()
        for rect, cid in self._clip_rects:
            if rect.contains(pos):
                self.clip_clicked.emit(cid)
                break
        super().mousePressEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        t = theme_manager().tokens
        w, h = self.width(), self.height()
        painter.fillRect(self.rect(), QColor(t["bg_surface"]))
        painter.setPen(QPen(QColor(t["border_subtle"]), 1))
        painter.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 6, 6)

        timeline = build_composition_timeline(self.project, include_subtitles=False)
        self._clip_rects.clear()
        total = max(1, timeline.total_duration_ms)
        pad_x = 10
        usable_w = max(20, w - 2 * pad_x)
        bar_y, bar_h = 10, 26

        font = QFont(self.font())
        font.setPixelSize(11)
        painter.setFont(font)

        for idx, span in enumerate(timeline.clips):
            x0 = pad_x + (span.comp_start_ms / total) * usable_w
            x1 = pad_x + (span.comp_end_ms / total) * usable_w
            rect = QRectF(x0, bar_y, max(8.0, x1 - x0), bar_h)
            self._clip_rects.append((rect, span.clip_id))
            fill = QColor("#2563EB" if idx % 2 == 0 else "#0D9488")
            fill.setAlpha(155)
            painter.setBrush(fill)
            painter.setPen(QPen(QColor(t["border_strong"]), 1))
            painter.drawRoundedRect(rect, 4, 4)
            painter.setPen(QColor("#FFFFFF"))
            left_pad = 6.0
            if span.incoming_overlap_ms > 0:
                left_pad += max(4.0, (span.incoming_overlap_ms / total) * usable_w) + 4.0
            painter.drawText(rect.adjusted(left_pad, 0, -4, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, span.clip_name)

        # Draw transition overlap badges
        for b in timeline.boundaries:
            if b.effective_duration_ms > 0:
                tx = pad_x + (b.comp_start_ms / total) * usable_w
                tw = max(4.0, (b.effective_duration_ms / total) * usable_w)
                painter.setBrush(QColor("#F59E0B"))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRect(QRectF(tx, bar_y + 2, tw, bar_h - 4))

        # Draw event markers along bottom strip (blue=FX, purple=Overlay, amber=SFX)
        plan = self.project.editing_plan
        span_map = {s.clip_id: s for s in timeline.clips}
        marker_y = bar_y + bar_h + 7
        for color_hex, events in (
            ("#38BDF8", plan.effects),
            ("#C084FC", plan.overlays),
            ("#FBBF24", plan.audio_events),
        ):
            painter.setBrush(QColor(color_hex))
            painter.setPen(Qt.PenStyle.NoPen)
            for ev in events:
                if not ev.enabled:
                    continue
                if ev.scope == "composition":
                    ms = ev.start_ms
                else:
                    sp = span_map.get(ev.clip_id or "")
                    if sp is None:
                        continue
                    ms = sp.comp_start_ms + ev.start_ms
                mx = pad_x + (ms / total) * usable_w
                painter.drawRoundedRect(QRectF(mx - 2, marker_y, 5, 10), 2, 2)
        painter.end()


class AssetLibraryDialog(QDialog):
    """Lightweight Local Asset Library browser (bundled CC0-1.0 + user-imported assets)."""

    def __init__(self, library: AssetLibrary, project: ManualProject, parent=None) -> None:
        super().__init__(parent)
        self.library = library
        self.project = project
        self.chosen_asset: AssetRecord | None = None
        self.chosen_action: str = ""  # "overlay" | "sfx"
        self._audio_player: QMediaPlayer | None = None
        self._audio_out: QAudioOutput | None = None

        self.setWindowTitle("Local Asset Library")
        self.resize(740, 520)
        root = QVBoxLayout(self)
        root.setSpacing(SPACING["sm"])

        top = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search assets by name, category, or tags…")
        self.search_input.textChanged.connect(self._refresh_list)
        self.kind_filter = configure_rich_combo(QComboBox())
        self.kind_filter.addItem("All Types", "")
        self.kind_filter.addItem("Graphic Overlays", "graphic")
        self.kind_filter.addItem("Images / Memes", "image")
        self.kind_filter.addItem("Video Overlays / PiP", "video")
        self.kind_filter.addItem("Sound Effects", "audio")
        self.kind_filter.currentIndexChanged.connect(self._refresh_list)
        self.import_btn = make_button("Import Local Asset…", variant="primary")
        self.import_btn.clicked.connect(self._import_local)
        top.addWidget(self.search_input, 1)
        top.addWidget(configure_input(self.kind_filter))
        top.addWidget(self.import_btn)
        root.addLayout(top)

        mid = QHBoxLayout()
        self.list_widget = QListWidget()
        self.list_widget.currentRowChanged.connect(self._on_selected)
        mid.addWidget(self.list_widget, 2)

        detail_col = QVBoxLayout()
        self.thumb_label = VectorLabel("Select an asset", objectName="muted")
        self.thumb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumb_label.setFixedSize(180, 140)
        self.meta_label = VectorLabel("", objectName="muted", wordWrap=True)
        self.preview_audio_btn = make_button("Play SFX Preview")
        self.preview_audio_btn.clicked.connect(self._play_audio)
        self.relink_btn = make_button("Relink Missing File…")
        self.relink_btn.clicked.connect(self._relink)
        self.remove_btn = make_button("Remove from Library")
        self.remove_btn.clicked.connect(self._remove)
        detail_col.addWidget(self.thumb_label, alignment=Qt.AlignmentFlag.AlignHCenter)
        detail_col.addWidget(self.meta_label, 1)
        detail_col.addWidget(self.preview_audio_btn)
        detail_col.addWidget(self.relink_btn)
        detail_col.addWidget(self.remove_btn)
        mid.addLayout(detail_col, 1)
        root.addLayout(mid, 1)

        footer = QHBoxLayout()
        self.add_overlay_btn = make_button("Add as Overlay to Clip", variant="primary")
        self.add_overlay_btn.clicked.connect(lambda: self._accept_action("overlay"))
        self.add_sfx_btn = make_button("Add as Sound Effect to Clip", variant="primary")
        self.add_sfx_btn.clicked.connect(lambda: self._accept_action("sfx"))
        close_btn = make_button("Close")
        close_btn.clicked.connect(self.reject)
        footer.addWidget(self.add_overlay_btn)
        footer.addWidget(self.add_sfx_btn)
        footer.addStretch(1)
        footer.addWidget(close_btn)
        root.addLayout(footer)

        self._refresh_list()

    def _selected(self) -> AssetRecord | None:
        item = self.list_widget.currentItem()
        if item is None:
            return None
        return self.library.get(item.data(Qt.ItemDataRole.UserRole))

    def _refresh_list(self) -> None:
        kind = self.kind_filter.currentData() or None
        query = self.search_input.text()
        assets = self.library.list_assets(kind=kind, query=query)
        with QSignalBlocker(self.list_widget):
            self.list_widget.clear()
            for a in assets:
                status = "" if a.available else " [MISSING]"
                dur = f" · {a.duration_ms}ms" if a.duration_ms else (f" · {a.width}×{a.height}" if a.width else "")
                item = QListWidgetItem(f"[{a.kind.upper()}] {a.name} ({a.category}{dur}){status}")
                item.setData(Qt.ItemDataRole.UserRole, a.id)
                self.list_widget.addItem(item)
            if assets:
                self.list_widget.setCurrentRow(0)
        self._on_selected(self.list_widget.currentRow())

    def _on_selected(self, _row: int) -> None:
        asset = self._selected()
        if asset is None:
            self.meta_label.setText("No asset selected.")
            self.thumb_label.setText("—")
            for b in (self.preview_audio_btn, self.relink_btn, self.remove_btn, self.add_overlay_btn, self.add_sfx_btn):
                b.setEnabled(False)
            return
        tags = ", ".join(asset.tags) or "none"
        avail = "Available" if asset.available else "MISSING FILE"
        self.meta_label.setText(
            f"{asset.name}\nID: {asset.id}\nType: {asset.kind} · {asset.file_format}\n"
            f"Category: {asset.category}\nTags: {tags}\nStatus: {avail}\nLicense: {asset.license}"
        )
        thumb = self.library.thumbnail_path(asset.id)
        if thumb is not None and thumb.is_file():
            pm = QPixmap(str(thumb)).scaled(170, 130, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            self.thumb_label.setPixmap(pm)
        else:
            self.thumb_label.setPixmap(QPixmap())
            self.thumb_label.setText("Audio SFX" if asset.kind == "audio" else "No thumbnail")

        self.preview_audio_btn.setVisible(asset.kind == "audio")
        self.preview_audio_btn.setEnabled(asset.kind == "audio" and asset.available)
        self.relink_btn.setVisible(asset.origin == "user" and not asset.available)
        self.relink_btn.setEnabled(asset.origin == "user" and not asset.available)
        self.remove_btn.setEnabled(asset.origin == "user")
        self.add_overlay_btn.setEnabled(asset.kind in {"graphic", "image", "video"} and asset.available)
        self.add_sfx_btn.setEnabled(asset.kind == "audio" and asset.available)

    def _import_local(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(
            self,
            "Import Local Media Asset",
            "",
            "Supported Media (*.png *.jpg *.jpeg *.webp *.mp4 *.mov *.mkv *.webm *.wav *.mp3 *.ogg *.m4a *.flac)",
        )
        if not filename:
            return
        cat, ok = QInputDialog.getItem(self, "Asset Category", "Choose category:", list(ASSET_CATEGORIES), 0, False)
        if not ok:
            return
        tags_raw, ok = QInputDialog.getText(self, "Asset Tags", "Optional comma-separated tags:")
        if not ok:
            return
        tags = [t.strip() for t in tags_raw.split(",") if t.strip()]
        try:
            self.library.import_asset(Path(filename), category=cat, tags=tags)
        except Exception as err:
            QMessageBox.warning(self, "Asset import failed", str(err))
            return
        self._refresh_list()

    def _play_audio(self) -> None:
        asset = self._selected()
        if asset is None or not asset.available:
            return
        if self._audio_player is None:
            self._audio_player = QMediaPlayer(self)
            self._audio_out = QAudioOutput(self)
            self._audio_out.setVolume(0.75)
            self._audio_player.setAudioOutput(self._audio_out)
        self._audio_player.setSource(QUrl.fromLocalFile(str(asset.path)))
        self._audio_player.play()

    def _relink(self) -> None:
        asset = self._selected()
        if asset is None:
            return
        filename, _ = QFileDialog.getOpenFileName(self, f"Relink {asset.name}", "", "All files (*)")
        if not filename:
            return
        try:
            self.library.relink_asset(asset.id, Path(filename))
        except Exception as err:
            QMessageBox.warning(self, "Relink failed", str(err))
            return
        self._refresh_list()

    def _remove(self) -> None:
        asset = self._selected()
        if asset is None or asset.origin != "user":
            return
        used = any(o.asset_id == asset.id for o in self.project.editing_plan.overlays) or any(
            a.asset_id == asset.id for a in self.project.editing_plan.audio_events
        )
        msg = (
            f"'{asset.name}' is referenced by events in this project. Remove its library entry? "
            "(Your original file on disk will NOT be deleted.)"
            if used else
            f"Remove '{asset.name}' from the asset library? (Your original file on disk will NOT be deleted.)"
        )
        if QMessageBox.question(self, "Remove asset reference?", msg) != QMessageBox.StandardButton.Yes:
            return
        self.library.remove_asset(asset.id)
        self._refresh_list()

    def _accept_action(self, action: str) -> None:
        self.chosen_asset = self._selected()
        self.chosen_action = action
        if self.chosen_asset is not None:
            self.accept()

    def closeEvent(self, event) -> None:
        if self._audio_player:
            self._audio_player.stop()
        super().closeEvent(event)


class EditingReviewWorkspace(QWidget):
    """Internal Editing Review step for Phase 3 transitions, visual effects, overlays, and SFX."""

    back_requested = Signal()
    export_requested = Signal()
    tasks_idle = Signal()

    def __init__(
        self,
        project: ManualProject,
        *,
        asset_library: AssetLibrary | None = None,
        settings_provider=None,
        director_provider_override=None,
    ) -> None:
        super().__init__()
        self.project = project
        self.assets = asset_library or AssetLibrary()
        self._settings_provider = settings_provider
        self._director_provider_override = director_provider_override
        self.history = EditingPlanHistory(limit=100)
        self.preview_task = MediaTask(self)
        self.preview_task.idle.connect(self.tasks_idle)
        self.director_task = MediaTask(self)
        self.director_task.idle.connect(self.tasks_idle)
        self._director_running = False
        self._selected_ref: tuple[str, str] | None = None  # ("fx"|"ov"|"au", event_id)
        self._player: QMediaPlayer | None = None
        self._audio_out: QAudioOutput | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, SPACING["ms"], 0, 0)
        root.setSpacing(SPACING["sm"])

        # Top action bar
        top_card = SectionCard(vector_text=True)
        top_wrap = self._transparent_wrap()
        top_flow = FlowLayout(top_wrap, spacing=SPACING["xs"])
        top_flow.setContentsMargins(0, 0, 0, 0)
        self.back_btn = make_button("Back to Editing Setup")
        self.back_btn.clicked.connect(self._go_back)
        self.add_fx_btn = make_button("Add Visual Effect…")
        self.add_fx_btn.clicked.connect(self._add_visual_effect_dialog)
        self.assets_btn = make_button("Asset Library (Overlays & SFX)…")
        self.assets_btn.clicked.connect(self._open_asset_library)
        self.undo_btn = make_button("Undo")
        self.undo_btn.clicked.connect(self._undo)
        self.redo_btn = make_button("Redo")
        self.redo_btn.clicked.connect(self._redo)
        self.queue_btn = make_button("Queue Export", variant="primary")
        self.queue_btn.clicked.connect(self._request_export)
        for btn in (self.back_btn, self.add_fx_btn, self.assets_btn, self.undo_btn, self.redo_btn, self.queue_btn):
            top_flow.addWidget(btn)
        top_card.body_layout().addWidget(top_wrap)

        status_row = QHBoxLayout()
        self.status_label = VectorLabel("Ready to review effects, transitions, overlays, and sound effects.", objectName="muted", wordWrap=True)
        self.validation_label = VectorLabel("Validated", objectName="muted")
        status_row.addWidget(self.status_label, 1)
        status_row.addWidget(self.validation_label)
        top_card.body_layout().addLayout(status_row)
        root.addWidget(top_card)

        # Phase 4 AI Comedy Director Review & Approval Card (visible when AI Director enabled or state present)
        self.ai_banner = SectionCard("AI Comedy Director Review", vector_text=True)
        self.ai_summary_label = VectorLabel("", objectName="muted", wordWrap=True)
        self.ai_banner.body_layout().addWidget(self.ai_summary_label)
        ai_wrap = self._transparent_wrap()
        ai_flow = FlowLayout(ai_wrap, spacing=SPACING["xs"])
        ai_flow.setContentsMargins(0, 0, 0, 0)
        self.run_ai_btn = make_button("Generate AI Plan", variant="secondary")
        self.run_ai_btn.clicked.connect(lambda: self.start_ai_director())
        self.approve_ai_btn = make_button("Approve AI Plan", variant="primary")
        self.approve_ai_btn.clicked.connect(self._approve_ai_candidate)
        self.reject_ai_btn = make_button("Reject Candidate")
        self.reject_ai_btn.clicked.connect(self._reject_ai_candidate)
        self.regen_clip_btn = make_button("Regenerate Selected Clip")
        self.regen_clip_btn.clicked.connect(self._regenerate_selected_clip)
        self.cancel_ai_btn = make_button("Cancel AI Analysis")
        self.cancel_ai_btn.setVisible(False)
        self.cancel_ai_btn.clicked.connect(self.cancel_director)
        for btn in (self.run_ai_btn, self.approve_ai_btn, self.reject_ai_btn, self.regen_clip_btn, self.cancel_ai_btn):
            ai_flow.addWidget(btn)
        self.ai_banner.body_layout().addWidget(ai_wrap)
        root.addWidget(self.ai_banner)

        # Lightweight composition overview strip
        self.overview = CompositionOverviewWidget(project)
        self.overview.clip_clicked.connect(self._filter_by_clip)
        root.addWidget(self.overview)

        # Scrollable responsive body
        self.scroll = QScrollArea()
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidgetResizable(True)
        body = QWidget()
        self.board = QBoxLayout(QBoxLayout.Direction.LeftToRight, body)
        self.board.setContentsMargins(0, 0, SPACING["xs"], SPACING["sm"])
        self.board.setSpacing(SPACING["sm"])

        # Left Column: Preview Player + Transition Boundaries
        left_col = QWidget()
        left_layout = QVBoxLayout(left_col)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(SPACING["sm"])

        prev_card = SectionCard("Short Effect & Transition Preview", vector_text=True)
        self.video_surface = QVideoWidget()
        self.video_surface.setMinimumHeight(190)
        self.video_surface.setStyleSheet(f"background: {theme_manager().tokens['bg_player']}; border-radius: 6px;")
        prev_card.body_layout().addWidget(self.video_surface, 1)
        self.preview_info = VectorLabel(
            "Renders only a short surrounding segment via the exact FFmpeg effect compiler (<=720p).",
            objectName="muted", wordWrap=True,
        )
        prev_card.body_layout().addWidget(self.preview_info)
        prev_ctrl = self._transparent_wrap()
        prev_flow = FlowLayout(prev_ctrl, spacing=SPACING["xs"])
        prev_flow.setContentsMargins(0, 0, 0, 0)
        self.play_prev_btn = make_button("Play / Pause")
        self.play_prev_btn.clicked.connect(self._toggle_preview_play)
        self.render_ev_prev_btn = make_button("Preview Selected Event")
        self.render_ev_prev_btn.clicked.connect(self._preview_selected_event)
        self.cancel_prev_btn = make_button("Cancel Preview")
        self.cancel_prev_btn.setVisible(False)
        self.cancel_prev_btn.clicked.connect(self.cancel_preview)
        for btn in (self.play_prev_btn, self.render_ev_prev_btn, self.cancel_prev_btn):
            prev_flow.addWidget(btn)
        prev_card.body_layout().addWidget(prev_ctrl)
        left_layout.addWidget(prev_card)

        # Per-boundary transition configuration card
        tr_card = SectionCard("Clip Transition Boundaries", vector_text=True)
        self.boundary_list = QListWidget()
        self.boundary_list.setMaximumHeight(120)
        self.boundary_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.boundary_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.boundary_list.currentRowChanged.connect(self._on_boundary_selected)
        tr_card.body_layout().addWidget(self.boundary_list)

        tr_ctrl = self._transparent_wrap()
        tr_flow = FlowLayout(tr_ctrl, spacing=SPACING["xs"])
        tr_flow.setContentsMargins(0, 0, 0, 0)
        self.boundary_type_combo = configure_rich_combo(QComboBox())
        for tid, spec in TRANSITION_REGISTRY.items():
            self.boundary_type_combo.addItem(spec.name, tid)
        self.boundary_dur_spin = QSpinBox()
        self.boundary_dur_spin.setRange(0, 2000)
        self.boundary_dur_spin.setSingleStep(50)
        self.boundary_dur_spin.setSuffix(" ms")
        protect_from_wheel(self.boundary_dur_spin)
        self.apply_boundary_btn = make_button("Apply Boundary")
        self.apply_boundary_btn.clicked.connect(self._apply_boundary)
        self.preview_boundary_btn = make_button("Preview Transition")
        self.preview_boundary_btn.clicked.connect(self._preview_selected_boundary)
        for w in (self.boundary_type_combo, self.boundary_dur_spin, self.apply_boundary_btn, self.preview_boundary_btn):
            tr_flow.addWidget(w)
        tr_card.body_layout().addWidget(tr_ctrl)
        left_layout.addWidget(tr_card)

        # Right Column: Event List + Schema-Driven Inspector
        right_col = QWidget()
        right_layout = QVBoxLayout(right_col)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(SPACING["sm"])

        list_card = SectionCard("Scheduled Editing Events", vector_text=True)
        flt_wrap = self._transparent_wrap()
        flt_flow = FlowLayout(flt_wrap, spacing=SPACING["xs"])
        flt_flow.setContentsMargins(0, 0, 0, 0)
        self.clip_filter_combo = configure_rich_combo(QComboBox())
        self.clip_filter_combo.currentIndexChanged.connect(self._refresh_table)
        self.cat_filter_combo = configure_rich_combo(QComboBox())
        self.cat_filter_combo.addItem("All Events", "all")
        self.cat_filter_combo.addItem("Visual Effects", "fx")
        self.cat_filter_combo.addItem("Overlays & PiP", "ov")
        self.cat_filter_combo.addItem("Sound Effects", "au")
        self.cat_filter_combo.currentIndexChanged.connect(self._refresh_table)
        flt_flow.addWidget(VectorLabel("Filter:", objectName="muted"))
        flt_flow.addWidget(self.clip_filter_combo)
        flt_flow.addWidget(self.cat_filter_combo)
        list_card.body_layout().addWidget(flt_wrap)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["On", "Event", "Clip · Time", "Detail", "Lock"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setMinimumHeight(210)
        self.table.itemSelectionChanged.connect(self._on_table_selection_changed)
        self.table.itemChanged.connect(self._on_table_item_changed)
        list_card.body_layout().addWidget(self.table, 1)
        right_layout.addWidget(list_card, 2)

        # Schema-driven Inspector Card
        insp_card = SectionCard("Event Inspector", vector_text=True)
        self.inspector_form_widget = self._transparent_wrap()
        self.inspector_form = configure_form_layout(QFormLayout(self.inspector_form_widget), vertical_spacing=SPACING["xs"])
        insp_card.body_layout().addWidget(self.inspector_form_widget)

        insp_actions = self._transparent_wrap()
        insp_flow = FlowLayout(insp_actions, spacing=SPACING["xs"])
        insp_flow.setContentsMargins(0, 0, 0, 0)
        self.apply_insp_btn = make_button("Apply Changes")
        self.apply_insp_btn.clicked.connect(self._apply_inspector)
        self.dup_ev_btn = make_button("Duplicate")
        self.dup_ev_btn.clicked.connect(self._duplicate_selected)
        self.del_ev_btn = make_button("Remove Event")
        self.del_ev_btn.clicked.connect(self._delete_selected)
        for btn in (self.apply_insp_btn, self.dup_ev_btn, self.del_ev_btn):
            insp_flow.addWidget(btn)
        insp_card.body_layout().addWidget(insp_actions)
        right_layout.addWidget(insp_card)

        self._inspector_widgets: dict[str, QWidget] = {}

        self.board.addWidget(left_col, 2)
        self.board.addWidget(right_col, 3)
        self.scroll.setWidget(body)
        root.addWidget(self.scroll, 1)

        self.refresh()

    @staticmethod
    def _transparent_wrap() -> QWidget:
        w = QWidget()
        w.setObjectName("manualActions")
        w.setStyleSheet("QWidget#manualActions { background: transparent; }")
        return w

    @property
    def busy(self) -> bool:
        return self.preview_task.busy or self.director_task.busy

    def cancel_preview(self) -> None:
        self.preview_task.cancel()
        self.cancel_prev_btn.setVisible(False)
        if self._player:
            self._player.stop()

    def cancel_director(self) -> None:
        self._director_running = False
        self.director_task.cancel()
        self.cancel_ai_btn.setVisible(False)
        self.run_ai_btn.setEnabled(bool(self.project.clips))
        self.regen_clip_btn.setEnabled(bool(self.project.clips))

    def cancel_all(self) -> None:
        self.cancel_preview()
        self.cancel_director()

    def _active_plan(self):
        st = self.project.director_state
        return st.candidate_plan if st.has_candidate() and st.candidate_plan is not None else self.project.editing_plan

    def _active_explanations(self):
        st = self.project.director_state
        return st.candidate_explanations if st.has_candidate() else st.explanations

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "board"):
            direction = QBoxLayout.Direction.LeftToRight if self.width() >= 1020 else QBoxLayout.Direction.TopToBottom
            if self.board.direction() != direction:
                self.board.setDirection(direction)

    def _go_back(self) -> None:
        self.cancel_preview()
        self.back_requested.emit()

    # ------------------------------------------------------------------
    # Refresh UI
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        self._refresh_ai_banner()
        self._refresh_clip_filter()
        self._refresh_boundaries()
        self._refresh_table()
        self._rebuild_inspector()
        self._refresh_validation()
        self.overview.update()
        self.undo_btn.setEnabled(self.history.can_undo())
        self.redo_btn.setEnabled(self.history.can_redo())

    def _refresh_ai_banner(self) -> None:
        d = self.project.editing.director
        st = self.project.director_state
        show = bool(d.enabled or st.status != "idle" or st.has_candidate() or st.explanations)
        self.ai_banner.setVisible(show)
        if not show:
            return
        stale = (
            st.status in {"approved", "awaiting_review", "no_edits"}
            and is_snapshot_stale(self.project, st.snapshot, self.assets)
        )
        status_label = "Stale (clips/transcript changed)" if stale else st.status.replace("_", " ").title()
        plan = self._active_plan()
        ai_n = (
            sum(1 for e in plan.effects if e.origin == "ai")
            + sum(1 for o in plan.overlays if o.origin == "ai")
            + sum(1 for a in plan.audio_events if a.origin == "ai")
        )
        locked_n = (
            sum(1 for e in plan.effects if e.locked)
            + sum(1 for o in plan.overlays if o.locked)
            + sum(1 for a in plan.audio_events if a.locked)
        )
        tok_txt = (
            f"{st.usage.total_tokens} tokens"
            if st.usage.total_tokens is not None
            else (f"~{st.usage.estimated_input_tokens} est. in tokens" if st.usage.estimated_input_tokens else "No requests yet")
        )
        prov_txt = f"{st.snapshot.provider}/{st.snapshot.model}" if st.snapshot.provider else "Unrun"
        warn_txt = f"\nNotice: {st.warnings[0]}" if st.warnings else (f"\nError: {st.last_error}" if st.last_error else "")
        self.ai_summary_label.setText(
            f"Status: {status_label} · Provider: {prov_txt} ({st.snapshot.mode}) · "
            f"Moments: {st.moment_count} · AI events: {ai_n} · Locked: {locked_n} · "
            f"Skipped invalid: {len(st.skipped_decisions)} · Usage: {tok_txt}{warn_txt}"
        )
        has_cand = st.has_candidate()
        running = self._director_running
        self.approve_ai_btn.setVisible(has_cand and not running)
        self.reject_ai_btn.setVisible(has_cand and not running)
        self.run_ai_btn.setEnabled(not running and bool(self.project.clips))
        self.regen_clip_btn.setEnabled(not running and bool(self.project.clips))
        self.cancel_ai_btn.setVisible(running)

    def start_ai_director(self, *, target_clip_id: str | None = None, regen_category: str = "all") -> None:
        if self._director_running or self.director_task.busy or not self.project.clips:
            return
        d = self.project.editing.director
        if d.mode == "manual":
            self.status_label.setText("AI Comedy Director is set to Manual Editing mode.")
            return
        provider = self._director_provider_override
        if provider is None:
            settings = self._settings_provider() if callable(self._settings_provider) else None
            if settings is None:
                self.status_label.setText("Configure an AI provider in Settings before running AI Comedy Director.")
                return
            try:
                provider = LiveDirectorProvider(settings, provider_override=d.provider, model_override=d.model)
            except Exception as err:
                self.status_label.setText(f"AI provider configuration error: {err}")
                return

        self.cancel_preview()
        self._director_running = True
        self.status_label.setText("Running AI Comedy Director analysis…")
        self.cancel_ai_btn.setVisible(True)
        self.run_ai_btn.setEnabled(False)
        self.regen_clip_btn.setEnabled(False)

        def _work(mgr):
            svc = AIComedyDirectorService(asset_library=self.assets)
            return svc.generate_plan(
                self.project,
                provider,
                mgr,
                target_clip_id=target_clip_id,
                regen_category=regen_category,
                auto_apply=bool(d.auto_apply and not d.review),
            )

        self.director_task.start(
            "AI Comedy Director analysis",
            _work,
            self._on_director_done,
            self._on_director_failed,
        )

    def _on_director_done(self, state) -> None:
        self._director_running = False
        self.cancel_ai_btn.setVisible(False)
        if state.status == "awaiting_review":
            self.status_label.setText(
                f"Candidate AI editing plan ready ({state.accepted_decisions} decision(s)). Review and click Approve AI Plan."
            )
        elif state.status == "approved":
            self.status_label.setText(f"AI editing plan applied ({state.accepted_decisions} decision(s)).")
        elif state.status == "no_edits":
            self.status_label.setText("AI Comedy Director completed: no additional effects needed for these clips.")
        else:
            self.status_label.setText(f"AI Comedy Director finished with status: {state.status}.")
        self.refresh()

    def _on_director_failed(self, msg: str) -> None:
        self._director_running = False
        self.cancel_ai_btn.setVisible(False)
        self.project.director_state.status = "failed"
        self.project.director_state.last_error = msg
        self.status_label.setText(f"AI Director fallback: {msg} (Manual editing and subtitles remain usable.)")
        self.refresh()

    def _approve_ai_candidate(self) -> None:
        self.history.push(self.project.editing_plan)
        if approve_candidate_plan(self.project):
            self.status_label.setText("Approved AI editing plan committed to project.")
            self.refresh()

    def _reject_ai_candidate(self) -> None:
        if reject_candidate_plan(self.project):
            self.status_label.setText("Candidate AI plan discarded; previous editing plan preserved.")
            self.refresh()

    def _regenerate_selected_clip(self) -> None:
        cid = self.clip_filter_combo.currentData() or (self.project.clips[0].id if self.project.clips else None)
        if cid:
            self.start_ai_director(target_clip_id=cid, regen_category="all")

    def _refresh_clip_filter(self) -> None:
        prev = self.clip_filter_combo.currentData()
        with QSignalBlocker(self.clip_filter_combo):
            self.clip_filter_combo.clear()
            self.clip_filter_combo.addItem("All Clips", "")
            for idx, clip in enumerate(self.project.clips, start=1):
                self.clip_filter_combo.addItem(f"{idx}. {clip.name}", clip.id)
            idx = self.clip_filter_combo.findData(prev)
            self.clip_filter_combo.setCurrentIndex(max(0, idx))

    def _filter_by_clip(self, clip_id: str) -> None:
        idx = self.clip_filter_combo.findData(clip_id)
        if idx >= 0:
            self.clip_filter_combo.setCurrentIndex(idx)

    def _refresh_boundaries(self) -> None:
        timeline = build_composition_timeline(self.project, include_subtitles=False)
        prev_row = self.boundary_list.currentRow()
        with QSignalBlocker(self.boundary_list):
            self.boundary_list.clear()
            for b in timeline.boundaries:
                spec = TRANSITION_REGISTRY.get(b.transition_type, TRANSITION_REGISTRY["hard_cut"])
                dur_txt = f" · {b.effective_duration_ms} ms" if b.effective_duration_ms else ""
                self.boundary_list.addItem(f"{b.index + 1}. {b.from_clip_name} → {b.to_clip_name}   ({spec.name}{dur_txt})")
            if 0 <= prev_row < self.boundary_list.count():
                self.boundary_list.setCurrentRow(prev_row)
            elif self.boundary_list.count() > 0:
                self.boundary_list.setCurrentRow(0)
        self._on_boundary_selected(self.boundary_list.currentRow())

    def _on_boundary_selected(self, row: int) -> None:
        timeline = build_composition_timeline(self.project, include_subtitles=False)
        valid = 0 <= row < len(timeline.boundaries)
        for w in (self.boundary_type_combo, self.boundary_dur_spin, self.apply_boundary_btn, self.preview_boundary_btn):
            w.setEnabled(valid)
        if not valid:
            return
        b = timeline.boundaries[row]
        with QSignalBlocker(self.boundary_type_combo):
            self.boundary_type_combo.setCurrentIndex(max(0, self.boundary_type_combo.findData(b.transition_type)))
        with QSignalBlocker(self.boundary_dur_spin):
            self.boundary_dur_spin.setValue(b.requested_duration_ms)

    def _apply_boundary(self) -> None:
        row = self.boundary_list.currentRow()
        timeline = build_composition_timeline(self.project, include_subtitles=False)
        if not (0 <= row < len(timeline.boundaries)):
            return
        b = timeline.boundaries[row]
        t_type = self.boundary_type_combo.currentData() or "hard_cut"
        spec = TRANSITION_REGISTRY[t_type]
        dur = 0 if not spec.overlaps else max(spec.min_duration_ms, min(spec.max_duration_ms, self.boundary_dur_spin.value() or spec.default_duration_ms))
        self.history.push(self.project.editing_plan)
        set_boundary_transition(self.project.editing_plan, b.from_clip_id, b.to_clip_id, t_type, dur)
        self.refresh()

    def _refresh_table(self) -> None:
        clip_flt = self.clip_filter_combo.currentData() or ""
        cat_flt = self.cat_filter_combo.currentData() or "all"
        clips_by_id = {c.id: c.name for c in self.project.clips}
        plan = self._active_plan()

        rows: list[tuple[str, str, bool, bool, str, str, str]] = []
        if cat_flt in {"all", "fx"}:
            for e in plan.effects:
                if clip_flt and e.clip_id != clip_flt:
                    continue
                spec = EFFECT_REGISTRY.get(e.effect_type)
                cname = clips_by_id.get(e.clip_id or "", "Composition")
                tag = "[AI] " if e.origin == "ai" else ""
                rows.append(("fx", e.id, e.enabled, e.locked, f"{tag}{spec.name if spec else e.effect_type}",
                             f"{cname} · {e.start_ms / 1000:.2f}s ({e.duration_ms}ms)",
                             f"{e.intensity} · {e.target_layer} · {e.origin}"))
        if cat_flt in {"all", "ov"}:
            for o in plan.overlays:
                if clip_flt and o.clip_id != clip_flt:
                    continue
                asset = self.assets.get(o.asset_id)
                aname = asset.name if asset else f"Missing ({o.asset_id})"
                cname = clips_by_id.get(o.clip_id or "", "Composition")
                tag = "[AI] " if o.origin == "ai" else ""
                rows.append(("ov", o.id, o.enabled, o.locked, f"{tag}Overlay ({o.mode})",
                             f"{cname} · {o.start_ms / 1000:.2f}s ({o.duration_ms}ms)",
                             f"{aname} · scale {o.scale:.2f}"))
        if cat_flt in {"all", "au"}:
            for a in plan.audio_events:
                if clip_flt and a.clip_id != clip_flt:
                    continue
                asset = self.assets.get(a.asset_id)
                aname = asset.name if asset else f"Missing ({a.asset_id})"
                cname = clips_by_id.get(a.clip_id or "", "Composition")
                tag = "[AI] " if a.origin == "ai" else ""
                rows.append(("au", a.id, a.enabled, a.locked, f"{tag}Sound Effect",
                             f"{cname} · {a.start_ms / 1000:.2f}s",
                             f"{aname} · {a.gain_db:+.1f} dB" + (" · duck" if a.ducking_enabled else "")))

        sel_row = -1
        with QSignalBlocker(self.table):
            self.table.setRowCount(len(rows))
            for idx, (kind, eid, enabled, locked, title, timing, detail) in enumerate(rows):
                on_item = QTableWidgetItem("")
                on_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
                on_item.setCheckState(Qt.CheckState.Checked if enabled else Qt.CheckState.Unchecked)
                on_item.setData(Qt.ItemDataRole.UserRole, (kind, eid))

                lock_item = QTableWidgetItem("")
                lock_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
                lock_item.setCheckState(Qt.CheckState.Checked if locked else Qt.CheckState.Unchecked)
                lock_item.setData(Qt.ItemDataRole.UserRole, (kind, eid))

                self.table.setItem(idx, 0, on_item)
                self.table.setItem(idx, 1, QTableWidgetItem(title))
                self.table.setItem(idx, 2, QTableWidgetItem(timing))
                self.table.setItem(idx, 3, QTableWidgetItem(detail))
                self.table.setItem(idx, 4, lock_item)
                if self._selected_ref == (kind, eid):
                    sel_row = idx
            if sel_row >= 0:
                self.table.selectRow(sel_row)
            elif rows:
                self._selected_ref = (rows[0][0], rows[0][1])
                self.table.selectRow(0)
            else:
                self._selected_ref = None

    def _on_table_selection_changed(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        item = self.table.item(row, 0)
        ref = item.data(Qt.ItemDataRole.UserRole) if item else None
        if ref != self._selected_ref:
            self._selected_ref = ref
            self._rebuild_inspector()

    def _on_table_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() not in (0, 4):
            return
        ref = item.data(Qt.ItemDataRole.UserRole)
        if not ref:
            return
        kind, eid = ref
        checked = item.checkState() == Qt.CheckState.Checked
        attr = "enabled" if item.column() == 0 else "locked"
        plan = self._active_plan()
        if plan is self.project.editing_plan:
            self.history.push(self.project.editing_plan)
        if kind == "fx":
            plan.effects = tuple(replace(e, **{attr: checked}) if e.id == eid else e for e in plan.effects)
        elif kind == "ov":
            plan.overlays = tuple(replace(o, **{attr: checked}) if o.id == eid else o for o in plan.overlays)
        elif kind == "au":
            plan.audio_events = tuple(replace(a, **{attr: checked}) if a.id == eid else a for a in plan.audio_events)
        plan.bump_revision()
        self._refresh_validation()
        self.overview.update()

    def _find_selected_event(self):
        if not self._selected_ref:
            return None, None
        kind, eid = self._selected_ref
        plan = self._active_plan()
        if kind == "fx":
            return kind, next((e for e in plan.effects if e.id == eid), None)
        if kind == "ov":
            return kind, next((o for o in plan.overlays if o.id == eid), None)
        if kind == "au":
            return kind, next((a for a in plan.audio_events if a.id == eid), None)
        return None, None

    def _rebuild_inspector(self) -> None:
        while self.inspector_form.rowCount():
            self.inspector_form.removeRow(0)
        self._inspector_widgets.clear()
        kind, ev = self._find_selected_event()
        has = ev is not None
        for b in (self.apply_insp_btn, self.dup_ev_btn, self.del_ev_btn, self.render_ev_prev_btn):
            b.setEnabled(has)
        if not has:
            self.inspector_form.addRow(VectorLabel("Select an event to inspect and adjust parameters.", objectName="muted"))
            return

        expl = self._active_explanations().get(ev.id)
        if expl is not None:
            badge = " (Uncertain — review recommended)" if expl.uncertain else ""
            ev_quote = f'\nEvidence: "{expl.evidence_quote}"' if expl.evidence_quote else ""
            expl_lbl = VectorLabel(
                f"{expl.category.replace('_', ' ').title()}{badge}: {expl.reason}{ev_quote}",
                objectName="muted",
                wordWrap=True,
            )
            self.inspector_form.addRow("AI Rationale", expl_lbl)

        start_spin = QSpinBox()
        start_spin.setRange(0, 3_600_000)
        start_spin.setSingleStep(100)
        start_spin.setSuffix(" ms")
        start_spin.setValue(ev.start_ms)
        protect_from_wheel(start_spin)
        self.inspector_form.addRow("Start (clip-local)", start_spin)
        self._inspector_widgets["start_ms"] = start_spin

        if kind in {"fx", "ov"}:
            dur_spin = QSpinBox()
            dur_spin.setRange(80, 15_000)
            dur_spin.setSingleStep(50)
            dur_spin.setSuffix(" ms")
            dur_spin.setValue(ev.duration_ms)
            protect_from_wheel(dur_spin)
            self.inspector_form.addRow("Duration", dur_spin)
            self._inspector_widgets["duration_ms"] = dur_spin

        if kind == "fx":
            spec = EFFECT_REGISTRY.get(ev.effect_type)
            if spec:
                for pspec in spec.params:
                    val = ev.params.get(pspec.name, pspec.default)
                    if pspec.kind == "float":
                        w = QDoubleSpinBox()
                        w.setDecimals(3)
                        w.setSingleStep(0.05)
                        w.setRange(float(pspec.minimum or 0.0), float(pspec.maximum or 10.0))
                        w.setValue(float(val))
                        protect_from_wheel(w)
                    elif pspec.kind == "int":
                        w = QSpinBox()
                        w.setRange(int(pspec.minimum or 0), int(pspec.maximum or 10000))
                        w.setSingleStep(20)
                        w.setValue(int(val))
                        protect_from_wheel(w)
                    elif pspec.kind == "bool":
                        w = QCheckBox()
                        w.setChecked(bool(val))
                    elif pspec.kind == "enum":
                        w = configure_rich_combo(QComboBox())
                        for ch in pspec.choices:
                            w.addItem(ch, ch)
                        w.setCurrentIndex(max(0, w.findData(str(val))))
                    else:
                        w = QLineEdit(str(val))
                    self.inspector_form.addRow(pspec.label or pspec.name, w)
                    self._inspector_widgets[f"param:{pspec.name}"] = w

        elif kind == "ov":
            mode_cb = configure_rich_combo(QComboBox())
            for m in OVERLAY_MODES:
                mode_cb.addItem(m, m)
            mode_cb.setCurrentIndex(max(0, mode_cb.findData(ev.mode)))
            self.inspector_form.addRow("Presentation", mode_cb)
            self._inspector_widgets["mode"] = mode_cb
            for attr, label, lo, hi, step in (
                ("x_norm", "Position X (0–1)", 0.0, 1.0, 0.05),
                ("y_norm", "Position Y (0–1)", 0.0, 1.0, 0.05),
                ("scale", "Scale (0.05–2.0)", 0.05, 2.0, 0.05),
                ("opacity", "Opacity (0.05–1.0)", 0.05, 1.0, 0.05),
            ):
                sp = QDoubleSpinBox()
                sp.setDecimals(2)
                sp.setSingleStep(step)
                sp.setRange(lo, hi)
                sp.setValue(float(getattr(ev, attr)))
                protect_from_wheel(sp)
                self.inspector_form.addRow(label, sp)
                self._inspector_widgets[attr] = sp
            border_sp = QSpinBox()
            border_sp.setRange(0, 20)
            border_sp.setSuffix(" px")
            border_sp.setValue(ev.border_px)
            protect_from_wheel(border_sp)
            self.inspector_form.addRow("Border", border_sp)
            self._inspector_widgets["border_px"] = border_sp

        elif kind == "au":
            gain_sp = QDoubleSpinBox()
            gain_sp.setRange(-40.0, 12.0)
            gain_sp.setSingleStep(1.0)
            gain_sp.setSuffix(" dB")
            gain_sp.setValue(ev.gain_db)
            protect_from_wheel(gain_sp)
            self.inspector_form.addRow("SFX Gain", gain_sp)
            self._inspector_widgets["gain_db"] = gain_sp
            duck_cb = QCheckBox("Duck base audio during SFX (affects mixed track)")
            duck_cb.setChecked(ev.ducking_enabled)
            self.inspector_form.addRow("", duck_cb)
            self._inspector_widgets["ducking_enabled"] = duck_cb

    def _apply_inspector(self) -> None:
        kind, ev = self._find_selected_event()
        if ev is None:
            return
        plan = self._active_plan()
        if plan is self.project.editing_plan:
            self.history.push(self.project.editing_plan)
        start_ms = self._inspector_widgets["start_ms"].value()

        if kind == "fx":
            dur_ms = self._inspector_widgets["duration_ms"].value()
            new_params = dict(ev.params)
            for k, w in self._inspector_widgets.items():
                if not k.startswith("param:"):
                    continue
                pname = k.split(":", 1)[1]
                if isinstance(w, (QSpinBox, QDoubleSpinBox)):
                    new_params[pname] = w.value()
                elif isinstance(w, QCheckBox):
                    new_params[pname] = w.isChecked()
                elif isinstance(w, QComboBox):
                    new_params[pname] = w.currentData()
                elif isinstance(w, QLineEdit):
                    new_params[pname] = w.text().strip()
            updated = replace(ev, start_ms=start_ms, duration_ms=dur_ms, params=new_params)
            plan.effects = tuple(updated if e.id == ev.id else e for e in plan.effects)
        elif kind == "ov":
            updated = replace(
                ev,
                start_ms=start_ms,
                duration_ms=self._inspector_widgets["duration_ms"].value(),
                mode=self._inspector_widgets["mode"].currentData() or ev.mode,
                x_norm=self._inspector_widgets["x_norm"].value(),
                y_norm=self._inspector_widgets["y_norm"].value(),
                scale=self._inspector_widgets["scale"].value(),
                opacity=self._inspector_widgets["opacity"].value(),
                border_px=self._inspector_widgets["border_px"].value(),
            )
            plan.overlays = tuple(updated if o.id == ev.id else o for o in plan.overlays)
        elif kind == "au":
            updated = replace(
                ev,
                start_ms=start_ms,
                gain_db=self._inspector_widgets["gain_db"].value(),
                ducking_enabled=self._inspector_widgets["ducking_enabled"].isChecked(),
            )
            plan.audio_events = tuple(updated if a.id == ev.id else a for a in plan.audio_events)
        plan.bump_revision()
        self.refresh()

    # ------------------------------------------------------------------
    # Add / Duplicate / Delete / Undo / Redo
    # ------------------------------------------------------------------

    def _choose_target_clip(self):
        if not self.project.clips:
            return None
        if len(self.project.clips) == 1:
            return self.project.clips[0]
        names = [f"{i + 1}. {c.name} ({timestamp(c.duration_ms)})" for i, c in enumerate(self.project.clips)]
        chosen, ok = QInputDialog.getItem(self, "Target Clip", "Place event on clip:", names, 0, False)
        if not ok:
            return None
        return self.project.clips[names.index(chosen)]

    def _add_visual_effect_dialog(self) -> None:
        clip = self._choose_target_clip()
        if clip is None:
            return
        specs = list(EFFECT_REGISTRY.values())
        labels = [f"{s.name}  [{s.category}]" for s in specs]
        chosen, ok = QInputDialog.getItem(self, "Add Visual Effect", "Choose effect:", labels, 0, False)
        if not ok:
            return
        spec = specs[labels.index(chosen)]
        dur = min(spec.default_duration_ms, max(spec.min_duration_ms, clip.duration_ms - 100))
        start = min(max(0, clip.duration_ms // 4), max(0, clip.duration_ms - dur))
        self.history.push(self.project.editing_plan)
        ev = create_effect_event(
            spec.id, clip.id, start, duration_ms=dur, intensity=self.project.editing_plan.intensity,
        )
        self.project.editing_plan.effects = (*self.project.editing_plan.effects, ev)
        self.project.editing_plan.bump_revision()
        self._selected_ref = ("fx", ev.id)
        self.refresh()

    def _open_asset_library(self) -> None:
        dlg = AssetLibraryDialog(self.assets, self.project, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.chosen_asset is None:
            return
        clip = self._choose_target_clip()
        if clip is None:
            return
        asset = dlg.chosen_asset
        self.history.push(self.project.editing_plan)
        if dlg.chosen_action == "overlay":
            dur = min(1500, max(200, asset.duration_ms or 1500), clip.duration_ms)
            mode = "pip" if asset.kind == "video" else ("annotation" if asset.kind == "graphic" else "reaction")
            ov = OverlayEvent(
                id=f"ov_{uuid4().hex[:12]}",
                asset_id=asset.id,
                clip_id=clip.id,
                start_ms=min(300, max(0, clip.duration_ms - dur)),
                duration_ms=dur,
                mode=mode,
                scale=0.32 if mode == "pip" else 0.24,
                border_px=4 if mode == "pip" else 0,
            )
            self.project.editing_plan.overlays = (*self.project.editing_plan.overlays, ov)
            self._selected_ref = ("ov", ov.id)
        elif dlg.chosen_action == "sfx":
            ae = AudioEffectEvent(
                id=f"au_{uuid4().hex[:12]}",
                asset_id=asset.id,
                clip_id=clip.id,
                start_ms=min(300, max(0, clip.duration_ms - 100)),
                duration_ms=asset.duration_ms or None,
                gain_db=-6.0,
            )
            self.project.editing_plan.audio_events = (*self.project.editing_plan.audio_events, ae)
            self._selected_ref = ("au", ae.id)
        self.project.editing_plan.bump_revision()
        self.refresh()

    def _duplicate_selected(self) -> None:
        kind, ev = self._find_selected_event()
        if ev is None:
            return
        self.history.push(self.project.editing_plan)
        plan = self.project.editing_plan
        if kind == "fx":
            copy_ev = replace(ev, id=f"fx_{uuid4().hex[:12]}", start_ms=ev.start_ms + 200)
            plan.effects = (*plan.effects, copy_ev)
            self._selected_ref = ("fx", copy_ev.id)
        elif kind == "ov":
            copy_ev = replace(ev, id=f"ov_{uuid4().hex[:12]}", start_ms=ev.start_ms + 200)
            plan.overlays = (*plan.overlays, copy_ev)
            self._selected_ref = ("ov", copy_ev.id)
        elif kind == "au":
            copy_ev = replace(ev, id=f"au_{uuid4().hex[:12]}", start_ms=ev.start_ms + 200)
            plan.audio_events = (*plan.audio_events, copy_ev)
            self._selected_ref = ("au", copy_ev.id)
        plan.bump_revision()
        self.refresh()

    def _delete_selected(self) -> None:
        kind, ev = self._find_selected_event()
        if ev is None:
            return
        self.history.push(self.project.editing_plan)
        plan = self.project.editing_plan
        if kind == "fx":
            plan.effects = tuple(e for e in plan.effects if e.id != ev.id)
        elif kind == "ov":
            plan.overlays = tuple(o for o in plan.overlays if o.id != ev.id)
        elif kind == "au":
            plan.audio_events = tuple(a for a in plan.audio_events if a.id != ev.id)
        plan.bump_revision()
        self._selected_ref = None
        self.refresh()

    def _undo(self) -> None:
        if self.history.undo(self.project.editing_plan):
            self.refresh()

    def _redo(self) -> None:
        if self.history.redo(self.project.editing_plan):
            self.refresh()

    def _refresh_validation(self) -> None:
        report = validate_editing_plan(self.project, asset_library=self.assets)
        if report.errors:
            self.validation_label.setText(f"{len(report.errors)} error(s), {len(report.warnings)} warning(s)")
            self.validation_label.setToolTip("\n".join(i.message for i in report.issues[:10]))
        elif report.warnings:
            self.validation_label.setText(f"Valid · {len(report.warnings)} warning(s)")
            self.validation_label.setToolTip("\n".join(i.message for i in report.warnings[:10]))
        else:
            self.validation_label.setText("Validated")
            self.validation_label.setToolTip("Editing plan passed all checks.")

    # ------------------------------------------------------------------
    # Short Rendered Previews (Effect / Overlay / SFX / Transition)
    # ------------------------------------------------------------------

    def _play_preview_file(self, mp4_path: Path) -> None:
        self.cancel_prev_btn.setVisible(False)
        if self._player is None:
            self._player = QMediaPlayer(self)
            self._audio_out = QAudioOutput(self)
            self._audio_out.setVolume(0.8)
            self._player.setAudioOutput(self._audio_out)
            self._player.setVideoOutput(self.video_surface)
        self._player.setSource(QUrl.fromLocalFile(str(mp4_path)))
        self._player.play()
        self.status_label.setText(f"Playing short rendered preview ({mp4_path.name}).")

    def _toggle_preview_play(self) -> None:
        if self._player is None:
            return
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
        else:
            self._player.play()

    def _preview_selected_event(self) -> None:
        kind, ev = self._find_selected_event()
        if ev is None or not ev.clip_id:
            return
        win_s = max(0, ev.start_ms - 600)
        ev_dur = (ev.duration_ms if hasattr(ev, "duration_ms") and ev.duration_ms else 800)
        win_d = ev_dur + 1200
        self.cancel_preview()
        self.cancel_prev_btn.setVisible(True)
        self.status_label.setText("Rendering short effect preview…")
        self.preview_task.start(
            "Manual short effect preview",
            lambda mgr: render_clip_event_preview(self.project, ev.clip_id, win_s, win_d, self.assets, mgr),
            self._play_preview_file,
            self._on_preview_failed,
        )

    def _preview_selected_boundary(self) -> None:
        row = self.boundary_list.currentRow()
        if row < 0:
            return
        self.cancel_preview()
        self.cancel_prev_btn.setVisible(True)
        self.status_label.setText("Rendering short transition preview…")
        self.preview_task.start(
            "Manual short transition preview",
            lambda mgr: render_transition_preview(self.project, row, mgr),
            self._play_preview_file,
            self._on_preview_failed,
        )

    def _on_preview_failed(self, msg: str) -> None:
        self.cancel_prev_btn.setVisible(False)
        self.status_label.setText(f"Preview failed: {msg}")

    def _request_export(self) -> None:
        self.cancel_preview()
        try:
            validate_export(self.project, asset_library=self.assets)
        except ValueError as err:
            QMessageBox.warning(self, "Cannot queue export", str(err))
            return
        self.export_requested.emit()
