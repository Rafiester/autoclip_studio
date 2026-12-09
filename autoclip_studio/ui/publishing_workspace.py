"""The single Publishing Studio route and its Facebook workspace."""
from __future__ import annotations

from collections import Counter
from functools import partial

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QButtonGroup, QComboBox, QDialog, QFrame, QGridLayout, QLineEdit, QListWidgetItem, QMenu, QMessageBox,
    QSizePolicy, QStackedWidget, QWidget,
)

from ..facebook_api import FACEBOOK_GRAPH_API_VERSION
from ..publishing import PublicationRecord, PublishingMode, PublishingService, PublishingStatus
from .components import EmptyState
from .motion import AnimatedHoverButton
from .publishing_controls import (
    ALIGN_TOP, USER_ROLE, AccountConnection, ClipPicker, JobStatusDetails, button, card, clip_icon,
    PublishingList, column, combo, facebook_mark, icon_label, label, row_layout, scroll_column, update_icons,
)
from .publishing_create import CreateTab
from .publishing_schedule import AutoScheduleDialog, ReviewPublishingDialog, ScheduleTab
from .theme import SPACING, theme_manager


TABS = (
    ("Create", "edit-3", "Prepare your Reels and captions."),
    ("Schedule", "calendar", "Plan dates for upcoming clips."),
    ("Manage Content", "list", "Review drafts and publishing status."),
)
FILTERS = (
    ("Drafts", PublishingStatus.DRAFT), ("Scheduled", PublishingStatus.SCHEDULED),
    ("Published", PublishingStatus.PUBLISHED), ("Failed", PublishingStatus.FAILED),
)


class ManageContentTab(QWidget):
    edit_requested = Signal(object)
    changed = Signal()

    def __init__(self, service: PublishingService, resolve_clip) -> None:
        super().__init__()
        self.service = service
        self.resolve_clip = resolve_clip
        self.records: dict[str, PublicationRecord] = {}
        scroll, body = scroll_column()
        column(self).addWidget(scroll, 1)
        body.addWidget(label("Publishing library", "sectionTitle"))
        subtitle = (
            "Review your local drafts and schedules. Sample history is labelled Demo."
            if service.preview_only
            else "Track local drafts, active uploads, confirmed Facebook schedules, and publishing history."
        )
        body.addWidget(label(subtitle, "muted"))
        metrics = QGridLayout()
        metrics.setHorizontalSpacing(SPACING["sm"])
        self.metrics = {}
        for index, (title, status) in enumerate(FILTERS):
            panel, metric_layout = card()
            metric_layout.setSpacing(SPACING["xs"])
            name = label(title, "helperText")
            value = label("0", "sectionTitle")
            value.setAccessibleName(title)
            metric_layout.addWidget(name)
            metric_layout.addWidget(value)
            provenance = label(role="helperText", wrap=False)
            metric_layout.addWidget(provenance)
            metric_layout.addStretch()
            self.metrics[status] = (value, provenance)
            metrics.addWidget(panel, 0, index)
            metrics.setColumnStretch(index, 1)
        body.addLayout(metrics)
        filters = row_layout()
        self.search = QLineEdit(placeholderText="Search title, caption, or Page")
        self.search.setAccessibleName("Search publishing records")
        self.search.setClearButtonEnabled(True)
        filter_choices = [
            ("All", ""),
            *((title, str(status)) for title, status in FILTERS),
        ]
        if not service.preview_only:
            filter_choices.extend([
                ("Queued / Active", "__active__"),
                ("Status Unknown", str(PublishingStatus.UNKNOWN)),
            ])
        self.filter = combo(filter_choices)
        self.filter.setAccessibleName("Filter by publishing status")
        self.filter.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        filters.addWidget(self.search, 1)
        filters.addWidget(self.filter)
        body.addLayout(filters)
        self.items = PublishingList("Publishing records", height=235)
        self.items.itemActivated.connect(self.view_details)
        self.items.currentItemChanged.connect(self._sync_actions)
        self.items.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.items.customContextMenuRequested.connect(self._show_context)
        body.addWidget(self.items)
        self.empty = EmptyState("search", "No matching records", "Change the status filter or search text.")
        body.addWidget(self.empty)
        actions = row_layout()
        self.details = button("View Details", self.view_details, icon="list")
        self.edit = button("Edit Draft", self._edit, icon="edit-3")
        self.more = button("More Actions", None)
        self.menu = QMenu(self.more)
        self.refresh_action = self.menu.addAction("Refresh Status", self._reconcile)
        self.retry_action = self.menu.addAction("Retry Preview" if service.preview_only else "Retry", self._retry)
        self.cancel_action = self.menu.addAction("Cancel Upload", self._cancel)
        self.open_action = self.menu.addAction("Open Published Post", self._open)
        self.remove_action = self.menu.addAction("Remove Local Record", self._remove)
        self.more.setMenu(self.menu)
        for control in (self.details, self.edit, self.more):
            actions.addWidget(control)
        actions.addStretch()
        body.addLayout(actions)
        body.addStretch()
        self.filter.currentIndexChanged.connect(self.refresh)
        self.search.textChanged.connect(self.refresh)
        self.set_records([])

    def set_records(self, records: list[PublicationRecord]) -> None:
        self.records = {record.id: record for record in reversed(records)}
        counts = Counter(record.job.status for record in records)
        demos = Counter(record.job.status for record in records if record.demonstration)
        for status, (value, provenance) in self.metrics.items():
            value.setText(str(counts[status]))
            provenance.setText(f"{demos[status]} demo" if demos[status] else "")
            provenance.setVisible(bool(demos[status]))
        self.refresh()

    def refresh(self, *_args) -> None:
        current = self.items.currentItem()
        selected = current.data(USER_ROLE) if current else ""
        self.items.clear()
        query = self.search.text().strip().casefold()
        status = self.filter.currentData()
        active_set = {
            PublishingStatus.WAITING, PublishingStatus.UPLOADING, PublishingStatus.UPLOADED,
            PublishingStatus.PROCESSING, PublishingStatus.PUBLISHING,
        }
        for record in self.records.values():
            if status == "__active__":
                if record.job.status not in active_set:
                    continue
            elif status and record.job.status != status:
                continue
            draft = record.draft
            clip = self.resolve_clip(draft.clip.id) if not record.demonstration else None
            title = str(clip["title"]) if clip else draft.clip.title
            destination = draft.account.name if draft.account else "No destination"
            search_text = f"{title} {destination} {draft.caption.text} {draft.caption.hashtags}".casefold()
            if query not in search_text:
                continue
            timing = draft.schedule.label() if draft.schedule else record.published_at
            status_label = str(record.job.status)
            if record.job.status == PublishingStatus.UPLOADING and record.job.progress is not None:
                status_label = f"Uploading ({record.job.progress}%)"
            if record.demonstration:
                kind = " • Demo"
            elif record.job.status == PublishingStatus.SCHEDULED and record.remote_scheduled:
                kind = " • Confirmed on Facebook"
            elif record.job.status == PublishingStatus.SCHEDULED and draft.schedule:
                kind = " • Local preview" if self.service.preview_only else " • Local draft"
            else:
                kind = ""
            available = bool(clip and CreateTab.file_available(clip))
            needs_local = record.job.status not in {PublishingStatus.PUBLISHED} and not record.remote_scheduled
            if not available and not record.demonstration and needs_local:
                kind += " • Clip unavailable"
            metadata = "  •  ".join((status_label + kind, destination))
            if timing:
                metadata += f"\n{timing}"
            item = QListWidgetItem(clip_icon(clip.get("thumbnail_path", "") if available else ""),
                                   f"{title}\n{metadata}")
            item.setToolTip(item.text())
            item.setData(USER_ROLE, record.id)
            self.items.addItem(item)
            if record.id == selected:
                self.items.setCurrentItem(item)
        count = self.items.count()
        self.items.setMinimumHeight(min(235, 24 + 76 * count))
        self.items.setMaximumHeight(min(360, max(100, 24 + 76 * count)))
        self.items.setVisible(bool(count))
        self.empty.setVisible(not count)
        if not self.items.currentItem() and count:
            self.items.setCurrentRow(0)
        self._sync_actions()

    def _current(self) -> PublicationRecord | None:
        item = self.items.currentItem()
        return self.records.get(item.data(USER_ROLE)) if item else None

    def _sync_actions(self, *_args) -> None:
        record = self._current()
        self.details.setEnabled(record is not None)
        can_edit = bool(
            record
            and not record.demonstration
            and (
                record.job.status == PublishingStatus.DRAFT
                or (record.job.status == PublishingStatus.SCHEDULED and not record.remote_scheduled)
                or (record.job.status in {PublishingStatus.FAILED, PublishingStatus.CANCELLED} and not record.remote_video_id)
            )
        )
        self.edit.setVisible(can_edit)
        self.edit.setText("Reschedule" if record and record.job.status == PublishingStatus.SCHEDULED else "Edit Draft")
        self.refresh_action.setVisible(bool(
            record and not record.demonstration and not self.service.preview_only and record.remote_video_id
            and hasattr(self.service, "reconcile_record")
        ))
        self.cancel_action.setVisible(bool(
            record and not record.demonstration and not self.service.preview_only
            and record.job.status in {PublishingStatus.WAITING, PublishingStatus.UPLOADING}
            and hasattr(self.service, "cancel_record")
        ))
        self.remove_action.setVisible(bool(
            record and not record.demonstration
            and record.job.status not in {PublishingStatus.UPLOADING, PublishingStatus.PUBLISHING}
        ))
        can_retry = bool(
            record and (
                (record.job.error and record.job.error.retryable)
                or (not record.demonstration and record.job.status in {PublishingStatus.CANCELLED, PublishingStatus.UNKNOWN})
            )
            and record.job.status != PublishingStatus.PUBLISHED
        )
        self.retry_action.setVisible(can_retry)
        self.open_action.setVisible(bool(self._public_url(record)))
        self.more.setVisible(any(action.isVisible() for action in self.menu.actions()))

    def _show_context(self, point) -> None:
        item = self.items.itemAt(point)
        if item:
            self.items.setCurrentItem(item)
            menu = QMenu(self)
            menu.addAction("View Details", self.view_details)
            if not self.edit.isHidden():
                menu.addAction(self.edit.text(), self._edit)
            for action in self.menu.actions():
                if action.isVisible():
                    menu.addAction(action)
            menu.exec(self.items.viewport().mapToGlobal(point))
            menu.deleteLater()

    def _edit(self) -> None:
        if record := self._current():
            self.edit_requested.emit(record)

    def _remove(self) -> None:
        record = self._current()
        if not record or record.demonstration:
            return
        answer = QMessageBox.question(self, "Remove local record?",
                                      "Remove this publishing record? The original Generated Clip will stay in your library.",
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                      QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.service.remove(record.id)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Publishing records", str(error))
            return
        self.changed.emit()

    @staticmethod
    def _public_url(record: PublicationRecord | None) -> QUrl | None:
        if record and not record.demonstration and record.job.status == PublishingStatus.PUBLISHED:
            url = QUrl(record.public_url)
            if url.isValid() and url.scheme() == "https" and url.host():
                return url
        return None

    def _open(self) -> None:
        if url := self._public_url(self._current()):
            QDesktopServices.openUrl(url)

    def view_details(self, *_args) -> None:
        self._details_dialog()

    def _reconcile(self) -> None:
        record = self._current()
        if not record or not hasattr(self.service, "reconcile_record"):
            return
        try:
            self.service.reconcile_record(record.id)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Refresh status", str(error))

    def _cancel(self) -> None:
        record = self._current()
        if not record or not hasattr(self.service, "cancel_record"):
            return
        self.service.cancel_record(record.id)

    def _retry(self) -> None:
        if self.service.preview_only:
            self._details_dialog(start_retry=True)
            return
        record = self._current()
        if not record or not hasattr(self.service, "retry_record"):
            return
        try:
            self.service.retry_record(record.id)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Retry publishing", str(error))

    def _details_dialog(self, *, start_retry=False) -> None:
        if not (record := self._current()):
            return
        draft = record.draft
        dialog = QDialog(self, windowTitle="Publishing record")
        dialog.resize(510, 440)
        layout = column(dialog, margin=SPACING["lg"])
        layout.addWidget(label(draft.clip.title, "sectionTitle"))
        scroll, detail = scroll_column()
        layout.addWidget(scroll, 1)
        detail.addWidget(label(draft.account.name if draft.account else "No destination selected", "muted"))
        if draft.schedule:
            sched_note = "Confirmed on Facebook" if record.remote_scheduled else "Local draft schedule"
            detail.addWidget(label(f"{draft.schedule.label()} ({sched_note})", "muted"))
        if record.published_at:
            detail.addWidget(label(f"Publication date: {record.published_at}", "muted"))
        if record.remote_video_id:
            detail.addWidget(label(f"Facebook Video ID: {record.remote_video_id}", "helperText"))
        if record.remote_post_id:
            detail.addWidget(label(f"Facebook Post ID: {record.remote_post_id}", "helperText"))
        if draft.caption.text or draft.caption.hashtags:
            detail.addWidget(label(draft.caption.text or "No caption"))
            if draft.caption.hashtags:
                detail.addWidget(label(draft.caption.hashtags, "muted"))
        status = JobStatusDetails(record.job, demonstration=record.demonstration)
        detail.addWidget(status)
        if record.demonstration:
            detail.addWidget(label("This example is provided to preview a publishing state.", "helperText"))
        detail.addStretch()
        actions = row_layout()
        actions.addStretch()

        if record.remote_video_id and not record.demonstration and hasattr(self.service, "reconcile_record"):
            def _do_refresh():
                try:
                    self.service.reconcile_record(record.id)
                    QMessageBox.information(dialog, "Refresh status", "Status check started. Manage Content will update shortly.")
                except (OSError, ValueError) as error:
                    QMessageBox.warning(dialog, "Refresh status", str(error))
            actions.addWidget(button("Refresh Status", _do_refresh))

        def retry():
            try:
                if self.service.preview_only:
                    status.display(self.service.retry_preview(record))
                elif hasattr(self.service, "retry_record"):
                    updated = self.service.retry_record(record.id)
                    status.display(updated.job)
                retry_btn.setEnabled(False)
            except (OSError, ValueError) as error:
                QMessageBox.warning(dialog, "Retry", str(error))

        retry_btn = button("Retry Preview" if self.service.preview_only else "Retry", retry)
        can_retry = bool(
            (record.job.error and record.job.error.retryable)
            or (not record.demonstration and record.job.status in {PublishingStatus.CANCELLED, PublishingStatus.UNKNOWN})
        ) and record.job.status != PublishingStatus.PUBLISHED
        if can_retry:
            actions.addWidget(retry_btn)
        else:
            retry_btn.setParent(dialog)
            retry_btn.hide()
        if url := self._public_url(record):
            actions.addWidget(button("Open Published Post", lambda u=url: QDesktopServices.openUrl(u)))
        actions.addWidget(button("Done", dialog.accept, variant="primary"))
        layout.addLayout(actions)
        if start_retry:
            retry()
        dialog.exec()


class PublishingStudio(QWidget):
    """Owns internal routes, the service and the pending Generated Clips composition."""

    preview_requested = Signal(bool)

    def __init__(self, service: PublishingService, list_clips, resolve_clip) -> None:
        super().__init__(objectName="publishingStudio")
        self.service = service
        self.list_clips = list_clips
        self.resolve_clip = resolve_clip
        self.notice = ""
        root = column(self)
        root.setContentsMargins(SPACING["lg"], SPACING["md"], SPACING["lg"], SPACING["ms"])
        self.routes = QStackedWidget()
        self.routes.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        root.addWidget(self.routes, 1)
        self.landing = self._landing()
        self.workspace = self._workspace()
        self.routes.addWidget(self.landing)
        self.routes.addWidget(self.workspace)
        theme_manager().theme_changed.connect(self.apply_theme)
        if hasattr(self.service, "records_changed"):
            self.service.records_changed.connect(self.refresh_records)
        if hasattr(self.service, "connection_changed"):
            self.service.connection_changed.connect(self._account_changed)
        self.apply_theme()
        self._connection_changed()

    def _landing(self):
        scroll, layout = scroll_column()
        layout.setSpacing(SPACING["md"])
        layout.addWidget(label("Publishing Studio", "pageTitle"))
        layout.addWidget(label("From your generated clips to your audience.", "muted"))
        platform = AnimatedHoverButton(objectName="publishingPlatform")
        platform.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        platform.setFixedHeight(144)
        platform.setAccessibleName("Open Facebook workspace")
        platform.setAccessibleDescription("Publish Reels, schedule content, and manage your Facebook Pages")
        platform.clicked.connect(self.open_facebook)
        self.platform_card = platform
        platform_layout = row_layout(platform, gap=SPACING["md"])
        platform_layout.setContentsMargins(*(SPACING["lg"],) * 4)
        content = QWidget(objectName="publishingLayout")
        content.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        inner = row_layout(content, gap=SPACING["md"])
        inner.addWidget(facebook_mark(54), 0, ALIGN_TOP)
        platform_text = QWidget(objectName="publishingLayout")
        texts = column(platform_text, gap=SPACING["xs"])
        texts.addWidget(label(self.service.capabilities.name, "sectionTitle"))
        texts.addWidget(label("Publish Reels, schedule content, and manage your Facebook Pages.", "muted"))
        texts.addWidget(label("  •  ".join(self.service.capabilities.workflows), "helperText"))
        self.platform_status = label(role="helperText")
        texts.addWidget(self.platform_status)
        texts.addStretch()
        inner.addWidget(platform_text, 1)
        inner.addWidget(icon_label("arrow-right", tone="text_secondary"), 0, ALIGN_TOP)
        platform_layout.addWidget(content)
        layout.addWidget(platform)
        self.landing_notice = label(role="muted")
        self.landing_notice.hide()
        layout.addWidget(self.landing_notice)
        layout.addWidget(label("Future platforms", "cardTitle"))
        planned = row_layout()
        for title, icon in (("Instagram", "instagram"), ("YouTube", "youtube"), ("TikTok", "music")):
            panel, info = card()
            info.setSpacing(SPACING["xs"])
            center = Qt.AlignmentFlag.AlignHCenter
            info.addWidget(icon_label(icon, tone="text_supporting"), 0, center)
            info.addWidget(label(title, "cardTitle", wrap=False), 0, center)
            info.addWidget(label("Planned", "helperText", wrap=False), 0, center)
            planned.addWidget(panel, 1)
        layout.addLayout(planned)
        layout.addWidget(QFrame(objectName="divider"))
        layout.addWidget(label("Facebook workspace", "cardTitle"))
        features = row_layout()
        for title, icon, detail in TABS:
            panel, info = card()
            info.addWidget(icon_label(icon))
            info.addWidget(label(title, "cardTitle"))
            info.addWidget(label(detail, "muted"))
            features.addWidget(panel, 1)
        layout.addLayout(features)
        layout.addStretch()
        return scroll

    def _workspace(self):
        widget = QWidget()
        layout = column(widget)
        top = row_layout()
        back = button("Back", self.show_landing, icon="chevron-left")
        back.setAccessibleName("Back to platform selection")
        top.addWidget(back)
        top.addWidget(label("Publishing Studio / Facebook", "helperText"), 1)
        layout.addLayout(top)
        heading = row_layout(gap=SPACING["ms"])
        heading.addWidget(facebook_mark(36))
        heading.addWidget(label("Facebook workspace", "pageTitle"), 1)
        badge_text = "Publishing preview" if self.service.preview_only else f"Facebook Reels · API {FACEBOOK_GRAPH_API_VERSION}"
        heading.addWidget(label(badge_text, "helperText", wrap=False))
        layout.addLayout(heading)
        self.account = AccountConnection(self.service)
        self.account.changed.connect(self._account_changed)
        layout.addWidget(self.account)
        self.tab_group = QButtonGroup(self)
        tabs = row_layout()
        for index, (title, icon, _detail) in enumerate(TABS):
            tab = button(title, partial(self.show_tab, index), icon=icon, animated=True)
            tab.setCheckable(True)
            self.tab_group.addButton(tab, index)
            tabs.addWidget(tab)
        tabs.addStretch()
        layout.addLayout(tabs)
        self.tab_group.button(0).setChecked(True)
        self.pages = QStackedWidget()
        self.pages.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.create = CreateTab(self.service, self.resolve_clip)
        self.create.add_clips_requested.connect(self._add_clips)
        self.create.review_requested.connect(self.review_create)
        self.create.page.currentIndexChanged.connect(self._sync_account_destination)
        self.schedule = ScheduleTab(self._auto_schedule, preview_only=self.service.preview_only)
        self.manage = ManageContentTab(self.service, self.resolve_clip)
        self.manage.edit_requested.connect(self._edit_record)
        self.manage.changed.connect(self.refresh_records)
        for page in (self.create, self.schedule, self.manage):
            self.pages.addWidget(page)
        layout.addWidget(self.pages, 1)
        return widget

    def leave(self) -> None:
        self.preview_requested.emit(False)

    def show_landing(self) -> None:
        self.leave()
        self.routes.setCurrentWidget(self.landing)
        self._connection_changed()
        count = len(self.create.selected)
        message = f"{count} {'clip' if count == 1 else 'clips'} ready to prepare." if count else ""
        self.landing_notice.setText(" ".join(filter(None, (message, self.notice))))
        self.landing_notice.setVisible(bool(message or self.notice))

    def handoff(self, clips: list[dict]) -> None:
        missing = self.create.add_rows(clips, handoff=True)
        self.notice = self._missing_message(missing)
        self.show_landing()

    def open_facebook(self) -> None:
        self.routes.setCurrentWidget(self.workspace)
        self.create.refresh_library()
        self.create.message(self.notice)
        self.notice = ""
        self.show_tab(0)
        self.account.action.setFocus()

    def show_tab(self, index: int) -> None:
        self.pages.setCurrentIndex(index)
        self.tab_group.button(index).setChecked(True)
        self.preview_requested.emit(index == 0)
        if index != 0:
            self.refresh_records()

    def _account_changed(self) -> None:
        self._connection_changed(select_default=True)

    def _connection_changed(self, *, select_default=False) -> None:
        pages = self.service.connection.pages
        if self.service.preview_only:
            self.platform_status.setText("Demo account connected" if pages else "Demo account disconnected")
            self.platform_card.setAccessibleDescription(
                f"{'Demo account connected.' if pages else 'Demo account disconnected.'} Reels, scheduling, and batch publishing."
            )
        else:
            status_text = f"Connected: {pages[0].name}" if pages else "Not connected"
            self.platform_status.setText(status_text)
            self.platform_card.setAccessibleDescription(
                f"{status_text}. Reels, scheduling, and batch publishing."
            )
        self.account.refresh()
        self.create.refresh_accounts(select_default=select_default)
        self._sync_account_destination()

    def _sync_account_destination(self, *_args) -> None:
        self.account.set_destination(self.create.destination)

    def _edit_record(self, record: PublicationRecord) -> None:
        self.create.open_record(record)
        self._sync_account_destination()
        self.show_tab(0)

    def _add_clips(self) -> None:
        picker = ClipPicker(self, self.list_clips(), set(self.create.drafts))
        if picker.exec():
            missing = self.create.add_rows(picker.selected_rows(), handoff=False)
            self.create.message(self._missing_message(missing))

    @staticmethod
    def _missing_message(missing: list[str]) -> str:
        if not missing:
            return ""
        if len(missing) == 1:
            return f"Clip file unavailable: {missing[0]}"
        return f"{len(missing)} clip files are unavailable."

    def review_create(self) -> None:
        mode = self.create.current_mode()
        self._review(self.create.proposals(mode), mode)

    def _validate(self, drafts, mode):
        if mode != PublishingMode.DRAFT:
            unavailable = [draft.clip.title for draft in drafts
                           if not self.create.file_available(self.resolve_clip(draft.clip.id) or {})]
            if unavailable:
                return [self._missing_message(unavailable)]
        try:
            return self.service.validate(drafts, mode)
        except (OSError, ValueError) as error:
            return [str(error)]

    def _review(self, drafts, mode) -> None:
        if errors := self._validate(drafts, mode):
            QMessageBox.warning(self, "Check publishing details", "\n".join(errors))
            return
        warnings: list[str] = []
        if not self.service.preview_only and mode != PublishingMode.DRAFT and hasattr(self.service, "validate_media"):
            for draft in drafts:
                res = self.service.validate_media(draft.clip.id)
                for w in res.warnings:
                    warnings.append(f"{draft.clip.title}: {w}")
        dialog = ReviewPublishingDialog(
            self, drafts, mode, preview_only=self.service.preview_only, warnings=warnings,
        )
        if not dialog.exec():
            return
        try:
            if errors := self._validate(drafts, mode):
                raise ValueError("\n".join(errors))
            message = self.service.submit(drafts, mode)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Publishing Studio", str(error))
            return
        self.refresh_records()
        if self.pages.currentWidget() == self.create:
            self.create.message(message)
            self.create.scroll.ensureWidgetVisible(self.create.notice)
        else:
            QMessageBox.information(self, "Publishing Studio", message)

    def _auto_schedule(self) -> None:
        if not self.service.connection.pages or not self.create.page.currentData():
            self.account.manage()
            if not self.create.page.currentData():
                return
        self.create.refresh_library()
        available = self.create.available
        if not available:
            self._add_clips()
            available = self.create.available
        if not available:
            return
        drafts = [draft for draft in self.create.proposals(PublishingMode.SCHEDULE, include_all=True)
                  if draft.clip.id in available]
        planner = AutoScheduleDialog(self, self.service, drafts, self.create.selected & available or set(available))
        if planner.exec():
            self._review(planner.proposals, PublishingMode.SCHEDULE)

    def refresh_records(self) -> None:
        try:
            records = self.service.records()
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Publishing Studio", str(error))
            return
        self.schedule.set_records(records)
        self.manage.set_records(records)

    def apply_theme(self, *_args) -> None:
        tokens = theme_manager().tokens
        self.setStyleSheet("QWidget#publishingLayout { background: transparent; }")
        self.platform_card.setStyleSheet(
            f"QPushButton#publishingPlatform {{ background: {tokens['bg_surface']}; "
            f"border: 1px solid {tokens['border_strong']}; border-radius: 12px; }}"
            f"QPushButton#publishingPlatform:hover {{ background: {tokens['bg_elevated']}; }}"
            f"QPushButton#publishingPlatform:focus {{ border: 1px solid {tokens['focus_ring']}; outline: none; }}"
            "QPushButton#publishingPlatform QLabel, QWidget#publishingLayout { background: transparent; }"
        )
        self.schedule.calendar.setStyleSheet(
            f"QCalendarWidget QAbstractItemView {{ background: {tokens['bg_surface']}; "
            f"selection-background-color: {tokens['brand_primary_pressed']}; selection-color: white; }}"
        )
        self.schedule.refresh()
        self.manage.refresh()
        update_icons(self)
