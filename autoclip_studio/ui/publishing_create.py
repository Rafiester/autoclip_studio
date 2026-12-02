"""Generated Clips composition and per-clip editing state."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, time, timedelta
from pathlib import Path
from threading import Event

from PySide6.QtCore import QDate, QSignalBlocker, QThreadPool, QTime, Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QLineEdit, QListWidgetItem, QPlainTextEdit, QWidget,
)

from ..publishing import (
    CaptionData, ClipReference, ProposedSchedule, PublicationRecord, PublishingDraft, PublishingMode,
    PublishingService, PublishingStatus, system_timezone_id,
)
from .clips_view import _format_duration
from .clips_workspace import ClipDetailPlayerPanel, format_file_size, probe_clip_metrics
from .components import EmptyState
from .publishing_controls import (
    USER_ROLE, add_field, button, card, clip_icon, PublishingList, column, combo, date_edit, label,
    row_layout, scroll_column, StackedPanes, time_edit, timezone_combo,
)
from .theme import SPACING


PRIMARY_LABELS = {
    PublishingMode.NOW: "Review && Publish",
    PublishingMode.SCHEDULE: "Review Schedule",
    PublishingMode.DRAFT: "Save Drafts",
}


class CreateTab(QWidget):
    add_clips_requested = Signal()
    review_requested = Signal()
    metrics_ready = Signal(str, str, object)

    def __init__(self, service: PublishingService, resolve_clip) -> None:
        super().__init__()
        self.service = service
        self.resolve_clip = resolve_clip
        self.drafts: dict[str, PublishingDraft] = {}
        self.selected: set[str] = set()
        self.rows: dict[str, dict] = {}
        self.available: set[str] = set()
        self.metrics: dict[str, tuple[int, int, int]] = {}
        self.pending_metrics: set[tuple[str, str]] = set()
        self.stop_metrics = Event()
        self.active_id = ""
        self.destination = None
        self.player: ClipDetailPlayerPanel | None = None
        root = column(self, gap=SPACING["sm"])
        self.scroll, body = scroll_column()
        root.addWidget(self.scroll, 1)
        self.notice = label(role="muted")
        self.notice.hide()
        body.addWidget(self.notice)

        library, library_layout = card()
        library_head = row_layout()
        library_head.addWidget(label("Composition", "sectionTitle"), 1)
        library_head.addWidget(button("Add Clips", self.add_clips_requested.emit, icon="plus"))
        library_layout.addLayout(library_head)
        library_layout.addWidget(label("Check clips for review. Select a row to edit it.", "helperText"))
        self.listing = PublishingList("Composition clips", height=244)
        self.listing.setMaximumHeight(380)
        library_layout.addWidget(self.listing)
        self.library_empty = EmptyState("film", "No clips in this composition",
                                        "Add clips from your Generated Clips library.")
        library_layout.addWidget(self.library_empty)
        self.selection_tools = QWidget(objectName="publishingLayout")
        selection = row_layout(self.selection_tools)
        self.select_all = button("Select All", lambda: self._select_many(True))
        self.clear_selection = button("Clear Selection", lambda: self._select_many(False))
        for control in (self.select_all, self.clear_selection):
            selection.addWidget(control)
        selection.addStretch()
        library_layout.addWidget(self.selection_tools)
        self.remove = button("Remove Active Clip", self.remove_active, icon="x")
        library_layout.addWidget(self.remove)

        composer, composer_layout = card()
        self.clip_title = label("Clip preview", "sectionTitle")
        composer_layout.addWidget(self.clip_title)
        self.preview_host = QWidget(objectName="publishingLayout")
        self.preview_layout = column(self.preview_host, gap=0)
        composer_layout.addWidget(self.preview_host)
        self.composer_empty = EmptyState("clapperboard", "Choose a clip to compose",
                                         "Its preview and caption will appear here.")
        composer_layout.addWidget(self.composer_empty)
        self.editor = QWidget(objectName="publishingLayout")
        editor = column(self.editor, gap=SPACING["sm"])
        self.caption = add_field(editor, "Caption", QPlainTextEdit())
        self.caption.setPlaceholderText("Write a caption for this clip")
        self.caption.setFixedHeight(98)
        self.characters = label(role="helperText", wrap=False)
        self.characters.setAlignment(Qt.AlignmentFlag.AlignRight)
        editor.addWidget(self.characters)
        self.hashtags = add_field(editor, "Hashtags", QLineEdit(placeholderText="#YourTopic"))
        composer_layout.addWidget(self.editor)
        composer_layout.addWidget(QFrame(objectName="divider"))
        composer_layout.addWidget(label("Publishing settings", "cardTitle"))
        self.page = add_field(composer_layout, "Destination Facebook Page", combo())
        self.mode = add_field(composer_layout, "Publishing mode",
                              combo([(str(mode), mode.value) for mode in PublishingMode]))
        self.schedule = QWidget(objectName="publishingLayout")
        schedule_layout = column(self.schedule, gap=SPACING["sm"])
        schedule_layout.addWidget(label("Set a posting time for the active clip. Use Auto Schedule to plan a batch.",
                                        "helperText"))
        when = row_layout(gap=SPACING["md"])
        day_host, time_host = (QWidget(objectName="publishingLayout") for _ in range(2))
        self.day = add_field(column(day_host, gap=SPACING["xs"]), "Date",
                             date_edit(date.today() + timedelta(days=1)))
        self.time = add_field(column(time_host, gap=SPACING["xs"]), "Time", time_edit())
        when.addWidget(day_host, 1)
        when.addWidget(time_host, 1)
        schedule_layout.addLayout(when)
        self.zone = add_field(schedule_layout, "Timezone", timezone_combo())
        composer_layout.addWidget(self.schedule)
        self.schedule.hide()
        body.addWidget(StackedPanes(library, composer))
        body.addStretch()

        footer = QFrame(objectName="card")
        footer_layout = row_layout(footer, gap=SPACING["ms"])
        footer_layout.setContentsMargins(SPACING["ms"], SPACING["sm"], SPACING["ms"], SPACING["sm"])
        summary = QWidget(objectName="publishingLayout")
        summary_layout = column(summary, gap=SPACING["xs"])
        self.footer_count = label(role="cardTitle")
        self.footer_info = label(role="helperText")
        summary_layout.addWidget(self.footer_count)
        summary_layout.addWidget(self.footer_info)
        footer_layout.addWidget(summary, 1)
        self.primary = button("", self.review_requested.emit, icon="send", variant="primary")
        footer_layout.addWidget(self.primary)
        root.addWidget(footer)

        self.listing.currentItemChanged.connect(self._active_changed)
        self.listing.itemChanged.connect(self._checked_changed)
        self.caption.textChanged.connect(self._caption_edited)
        self.hashtags.textChanged.connect(self._caption_edited)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.page.currentIndexChanged.connect(self._destination_changed)
        for signal in (self.day.dateChanged, self.time.timeChanged, self.zone.currentIndexChanged):
            signal.connect(self._schedule_edited)
        self.metrics_ready.connect(self._on_metrics_ready)
        self.refresh_accounts()
        self._rebuild()

    def message(self, text: str) -> None:
        self.notice.setText(text)
        self.notice.setVisible(bool(text))

    def attach_player(self, player: ClipDetailPlayerPanel | None) -> None:
        if player is None and self.player:
            self.preview_layout.removeWidget(self.player)
        self.player = player
        if player is not None:
            self.preview_layout.addWidget(player)
            player.show()
        self._refresh_preview()

    def set_mode(self, mode: PublishingMode) -> None:
        self.mode.setCurrentIndex(self.mode.findData(mode.value))

    def current_mode(self) -> PublishingMode:
        return PublishingMode(self.mode.currentData())

    def refresh_accounts(self, *, select_default=False) -> None:
        with QSignalBlocker(self.page):
            self.page.clear()
            choices = self.service.connection.pages
            empty_prompt = "Connect a demo Page" if self.service.preview_only else "Connect a Facebook Page"
            self.page.addItem("Select a Page" if choices else empty_prompt, "")
            for account in choices:
                self.page.addItem(account.name, account.id)
            self.page.setEnabled(bool(choices))
            index = self.page.findData(self.destination.id) if self.destination else -1
            self.page.setCurrentIndex(max(0, index) if self.destination else (1 if choices and select_default else 0))
        if select_default and self.destination is None:
            self._destination_changed()
        self._footer()

    def _destination_changed(self, *_args) -> None:
        self.destination = next((account for account in self.service.connection.pages
                                 if account.id == self.page.currentData()), None)
        self._footer()

    def add_rows(self, rows: list[dict], *, handoff: bool) -> list[str]:
        missing = []
        added = []
        try:
            stored = {record.draft.clip.id: record.draft for record in self.service.records()
                      if not record.demonstration}
        except (OSError, ValueError):
            stored = {}
        for row in rows:
            clip = ClipReference.from_row(row)
            current = self.resolve_clip(clip.id)
            if not current or not self.file_available(current):
                missing.append(clip.title)
                continue
            self.drafts.setdefault(clip.id, stored.get(clip.id) or PublishingDraft(
                clip, CaptionData(str(current.get("description") or "").strip() or clip.title),
            ))
            added.append(clip.id)
        if handoff:
            self.selected.clear()
        if added:
            if handoff or not self.active_id:
                self.active_id = added[0]
            self.selected.update(added)
        self.refresh_library()
        return missing

    @staticmethod
    def file_available(row):
        location = str(row.get("path") or "")
        return bool(location and Path(location).is_file())

    def refresh_library(self, *, keep_editor=False) -> None:
        previous_row = self.rows.get(self.active_id)
        was_available = self.active_id in self.available
        self.rows = {cid: row for cid in self.drafts if (row := self.resolve_clip(cid))}
        self.available = {cid for cid, row in self.rows.items() if self.file_available(row)}
        self._rebuild(keep_editor=keep_editor)
        if keep_editor and (previous_row != self.rows.get(self.active_id)
                            or was_available != (self.active_id in self.available)):
            if not self.player or not self.player.player.isPlaying() or self.active_id not in self.available:
                self._refresh_preview()
        # Read only metadata and reuse the Generated Clips probe cache.
        pending = [(cid, str(self.rows[cid]["path"])) for cid in self.drafts
                   if cid in self.available and cid not in self.metrics
                   and (cid, str(self.rows[cid]["path"])) not in self.pending_metrics]
        self.pending_metrics.update(pending)
        if pending:
            signals = self.metrics_ready
            stop = self.stop_metrics

            def inspect():
                for cid, path in pending:
                    if stop.is_set():
                        return
                    try:
                        result = probe_clip_metrics(path)
                    except (OSError, RuntimeError):
                        result = (0, 0, 0)
                    try:
                        signals.emit(cid, path, result)
                    except RuntimeError:
                        return

            QThreadPool.globalInstance().start(inspect)

    def _on_metrics_ready(self, cid: str, path: str, metrics: tuple[int, int, int]) -> None:
        self.pending_metrics.discard((cid, path))
        if self.rows.get(cid, {}).get("path") != path:
            return
        self.metrics[cid] = metrics
        for index in range(self.listing.count()):
            item = self.listing.item(index)
            if item.data(USER_ROLE) == cid:
                with QSignalBlocker(self.listing):
                    self._describe_item(item, cid)
                break

    def _describe_item(self, item, cid):
        clip = self.drafts[cid].clip
        row = self.rows.get(cid, {})
        title = str(row.get("title") or clip.title)
        if cid in self.available:
            width, height, size = self.metrics.get(cid, (0, 0, 0))
            duration = _format_duration(float(row.get("duration") or 0))
            resolution = f"{width}×{height}" if width and height else "Resolution unavailable" if cid in self.metrics else "Checking resolution"
            meta = f"{duration}   •   {resolution}   •   {format_file_size(size)}"
        else:
            meta = "Clip file unavailable"
        item.setText(f"{title}\n{meta}")
        item.setToolTip(item.text())

    def _rebuild(self, *, keep_editor=False) -> None:
        with QSignalBlocker(self.listing):
            self.listing.clear()
            self.active_id = self.active_id if self.active_id in self.drafts else next(iter(self.drafts), "")
            for cid in self.drafts:
                row = self.rows.get(cid, {})
                item = QListWidgetItem(clip_icon(row.get("thumbnail_path", "") if cid in self.available else ""), "")
                item.setData(USER_ROLE, cid)
                item.setCheckState(Qt.CheckState.Checked if cid in self.selected else Qt.CheckState.Unchecked)
                self._describe_item(item, cid)
                self.listing.addItem(item)
                if cid == self.active_id:
                    self.listing.setCurrentItem(item)
        has_clips = bool(self.drafts)
        self.listing.setMinimumHeight(min(244, 25 + 63 * len(self.drafts)))
        self.listing.setMaximumHeight(min(354, max(88, 25 + 63 * len(self.drafts))))
        self.listing.setVisible(has_clips)
        self.selection_tools.setVisible(has_clips)
        self.remove.setVisible(has_clips)
        self.library_empty.setVisible(not has_clips)
        if not keep_editor:
            self._load_editor()

    def _active_changed(self, current, _previous) -> None:
        self.active_id = current.data(USER_ROLE) if current else ""
        self._load_editor()

    def _checked_changed(self, item) -> None:
        cid = item.data(USER_ROLE)
        if item.checkState() == Qt.CheckState.Checked:
            self.selected.add(cid)
        else:
            self.selected.discard(cid)
        self._footer()

    def _select_many(self, checked: bool) -> None:
        self.selected = set(self.drafts) if checked else set()
        with QSignalBlocker(self.listing):
            for index in range(self.listing.count()):
                self.listing.item(index).setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self._footer()

    def remove_active(self) -> None:
        if self.active_id:
            self.drafts.pop(self.active_id)
            self.selected.discard(self.active_id)
            self.rows.pop(self.active_id, None)
            self.available.discard(self.active_id)
            self.metrics.pop(self.active_id, None)
            self._rebuild()

    def _load_editor(self) -> None:
        draft = self.drafts.get(self.active_id)
        self.editor.setVisible(draft is not None)
        self.composer_empty.setVisible(draft is None)
        self.remove.setEnabled(draft is not None)
        self.clip_title.setText(self.rows.get(self.active_id, {}).get("title") or
                                (draft.clip.title if draft else "Clip preview"))
        with QSignalBlocker(self.caption), QSignalBlocker(self.hashtags):
            self.caption.setPlainText(draft.caption.text if draft else "")
            self.hashtags.setText(draft.caption.hashtags if draft else "")
        self._count_characters()
        schedule = draft.schedule if draft else None
        slot = schedule or ProposedSchedule(date.today() + timedelta(days=1), time(12), system_timezone_id())
        with QSignalBlocker(self.day), QSignalBlocker(self.time), QSignalBlocker(self.zone):
            self.day.setDate(QDate(slot.day.year, slot.day.month, slot.day.day))
            self.time.setTime(QTime(slot.at.hour, slot.at.minute))
            index = self.zone.findData(slot.timezone_id)
            self.zone.setCurrentIndex(max(0, index))
        self._refresh_preview()
        self._footer()

    def _refresh_preview(self) -> None:
        self.preview_host.setVisible(bool(self.player and self.active_id))
        if not self.player:
            return
        row = self.rows.get(self.active_id)
        self.player.display_clip(row)
        if self.active_id and not row:
            self.player.stage.thumb_preview.set_thumbnail(None, status="Clip unavailable in the library")

    def _count_characters(self):
        count = len(" ".join(filter(None, (self.caption.toPlainText(), self.hashtags.text()))))
        self.characters.setText(f"{count} {'character' if count == 1 else 'characters'}")

    def _caption_edited(self, *_args) -> None:
        if draft := self.drafts.get(self.active_id):
            self.drafts[self.active_id] = replace(draft, caption=CaptionData(self.caption.toPlainText(), self.hashtags.text()))
        self._count_characters()

    def _scheduling_slot(self) -> ProposedSchedule:
        return ProposedSchedule(self.day.date().toPython(), self.time.time().toPython(), self.zone.currentData())

    def _schedule_edited(self, *_args) -> None:
        if draft := self.drafts.get(self.active_id):
            self.drafts[self.active_id] = replace(draft, schedule=self._scheduling_slot())

    def _mode_changed(self, *_args) -> None:
        scheduling = self.current_mode() == PublishingMode.SCHEDULE
        if scheduling:
            self._schedule_edited()
        self.schedule.setVisible(scheduling)
        self._footer()

    def _footer(self) -> None:
        mode = self.current_mode()
        count = len(self.selected)
        ready = self.page.currentData() and self.destination
        self.footer_count.setText(f"{count} {'clip' if count == 1 else 'clips'} selected")
        self.footer_info.setText(f"{mode} • {self.destination.name if ready else 'No destination selected'}")
        self.primary.setText(PRIMARY_LABELS[mode])
        self.primary.setEnabled(bool(count))
        self.select_all.setEnabled(count < len(self.drafts))
        self.clear_selection.setEnabled(bool(count))

    def proposals(self, mode: PublishingMode, *, include_all=False) -> list[PublishingDraft]:
        proposals = []
        for cid, draft in self.drafts.items():
            if cid not in self.selected and not include_all:
                continue
            row = self.rows.get(cid)
            clip = ClipReference.from_row(row) if row else draft.clip
            account = self.destination if self.page.currentData() or mode == PublishingMode.DRAFT else None
            fallback = (self._scheduling_slot() if cid == self.active_id else
                        ProposedSchedule(date.today() + timedelta(days=1), time(12), system_timezone_id()))
            schedule = (draft.schedule or fallback) if mode == PublishingMode.SCHEDULE else None
            if mode == PublishingMode.DRAFT:
                schedule = draft.schedule
            proposals.append(replace(draft, clip=clip, account=account, schedule=schedule))
        return proposals

    def open_record(self, record: PublicationRecord) -> None:
        draft = record.draft
        cid = draft.clip.id
        self.drafts[cid] = draft
        self.selected = {cid}
        self.active_id = cid
        self.destination = draft.account
        self.refresh_accounts()
        self.refresh_library()
        self.set_mode(PublishingMode.SCHEDULE if record.job.status == PublishingStatus.SCHEDULED else PublishingMode.DRAFT)
        if not self.file_available(self.rows.get(cid, {})):
            self.message("This clip is unavailable in Generated Clips. You can edit its draft or remove the local record.")
        else:
            self.message("")
        self.scroll.verticalScrollBar().setValue(0)
