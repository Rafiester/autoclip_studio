"""Publishing Studio calendar, batch planner and review dialog."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

from PySide6.QtCore import QDate, QSignalBlocker, QTime, QTimer, Qt
from PySide6.QtGui import QColor, QTextCharFormat
from PySide6.QtWidgets import (
    QCalendarWidget, QDialog, QFrame, QListWidgetItem, QSpinBox, QWidget,
)

from ..publishing import (
    ProposedSchedule, PublicationRecord, PublishingDraft, PublishingMode, PublishingService,
    PublishingStatus, distribute_schedule, system_timezone_id,
)
from .publishing_controls import (
    USER_ROLE, add_field, button, card, PublishingList, column, combo, date_edit, label,
    row_layout, scroll_column, StackedPanes, time_edit, timezone_combo,
)
from .style import protect_from_wheel
from .theme import SPACING, theme_manager


class ReviewPublishingDialog(QDialog):
    def __init__(
        self,
        parent,
        drafts: list[PublishingDraft],
        mode: PublishingMode,
        *,
        preview_only: bool,
        warnings: list[str] | None = None,
    ) -> None:
        title = {
            PublishingMode.NOW: "Review publishing preview" if preview_only else "Confirm Facebook publication",
            PublishingMode.SCHEDULE: "Review schedule" if preview_only else "Confirm remote Facebook schedule",
            PublishingMode.DRAFT: "Review drafts",
        }[mode]
        super().__init__(parent, windowTitle=title)
        self.resize(610, 495)
        layout = column(self, margin=SPACING["lg"])
        layout.addWidget(label(title, "sectionTitle"))
        count = len(drafts)
        layout.addWidget(label(f"{mode} • {count} {'clip' if count == 1 else 'clips'}", "muted"))
        if preview_only:
            detail = {
                PublishingMode.NOW: "This preview runs locally. No videos will be uploaded or published.",
                PublishingMode.SCHEDULE: "This plan is saved locally for preview. Facebook will receive no schedule.",
                PublishingMode.DRAFT: "Drafts are saved on this device and can be reopened in Manage Content.",
            }[mode]
            layout.addWidget(label(detail, "helperText"))
        else:
            detail = {
                PublishingMode.NOW: "Selected Reels will be uploaded and published immediately to your authorized Facebook Page.",
                PublishingMode.SCHEDULE: "Selected Reels will be uploaded and registered with Facebook's server-side scheduler (10 minutes to 29 days ahead).",
                PublishingMode.DRAFT: "Drafts are saved locally on this device and will not be uploaded until you confirm publication.",
            }[mode]
            layout.addWidget(label(detail, "helperText"))
        if warnings:
            layout.addWidget(label("Warnings:\n• " + "\n• ".join(warnings), "muted"))
        scroll, body = scroll_column()
        for draft in drafts:
            panel, summary = card()
            summary.addWidget(label(draft.clip.title, "cardTitle"))
            summary.addWidget(label(draft.account.name if draft.account else "No destination selected", "muted"))
            if draft.schedule:
                summary.addWidget(label(draft.schedule.label(), "muted"))
            summary.addWidget(label(draft.caption.text or "No caption"))
            if draft.caption.hashtags:
                summary.addWidget(label(draft.caption.hashtags, "muted"))
            body.addWidget(panel)
        body.addStretch()
        layout.addWidget(scroll, 1)
        actions = row_layout()
        actions.addStretch()
        actions.addWidget(button("Back", self.reject))
        action = {
            PublishingMode.NOW: "Run Publishing Preview" if preview_only else "Upload & Publish",
            PublishingMode.SCHEDULE: "Save Local Schedule" if preview_only else "Upload & Schedule",
            PublishingMode.DRAFT: "Save Drafts",
        }[mode]
        actions.addWidget(button(action, self.accept, variant="primary"))
        layout.addLayout(actions)


class ScheduleTab(QWidget):
    def __init__(self, auto_schedule, *, preview_only: bool = True) -> None:
        super().__init__()
        self.preview_only = preview_only
        self.records: list[PublicationRecord] = []
        self.marked: set[QDate] = set()
        self.zone = system_timezone_id()
        scroll, body = scroll_column()
        column(self).addWidget(scroll, 1)
        top = row_layout()
        top.addWidget(label("Content calendar", "sectionTitle"), 1)
        top.addWidget(button("Auto Schedule", auto_schedule, icon="calendar", variant="primary"))
        body.addLayout(top)
        subtitle = (
            f"Calendar timezone: {self.zone}. Local plans and labelled demo posts appear here."
            if preview_only
            else f"Calendar timezone: {self.zone}. Local schedule drafts, pending uploads, confirmed Facebook schedules, and failed items appear here."
        )
        body.addWidget(label(subtitle, "muted"))

        calendar_card, calendar_layout = card()
        self.calendar = QCalendarWidget()
        self.calendar.setNavigationBarVisible(False)
        self.calendar.setVerticalHeaderFormat(QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader)
        self.calendar.setGridVisible(False)
        self.calendar.clicked.connect(self.refresh)
        self.calendar.selectionChanged.connect(self.refresh)
        self.calendar.currentPageChanged.connect(self._month_changed)
        nav = row_layout()
        nav.addWidget(self._month_button("Previous month", "chevron-left", self.calendar.showPreviousMonth))
        self.month = label(role="cardTitle")
        self.month.setAlignment(Qt.AlignmentFlag.AlignCenter)
        nav.addWidget(self.month, 1)
        nav.addWidget(self._month_button("Next month", "chevron-right", self.calendar.showNextMonth))
        nav.addWidget(button("Today", self._today))
        calendar_layout.addLayout(nav)
        calendar_layout.addWidget(self.calendar)
        detail_card, details = card()
        self.selected_day = label(role="cardTitle")
        details.addWidget(self.selected_day)
        self.day_scroll, self.day_entries = scroll_column()
        self.day_scroll.setMinimumHeight(132)
        details.addWidget(self.day_scroll, 1)
        details.addWidget(QFrame(objectName="divider"))
        details.addWidget(label("Upcoming posts", "cardTitle"))
        self.upcoming = PublishingList("Upcoming posts", height=155)
        self.upcoming.setIconSize(self.upcoming.iconSize() / 2)
        self.upcoming.itemActivated.connect(self._jump_to_post)
        details.addWidget(self.upcoming, 1)
        body.addWidget(StackedPanes(calendar_card, detail_card, breakpoint=790, stretches=(3, 2)))
        body.addStretch()
        self._today()

    @staticmethod
    def _month_button(title, icon, callback):
        control = button("", callback, icon=icon)
        control.setAccessibleName(title)
        control.setToolTip(title)
        return control

    def _today(self):
        self.calendar.setSelectedDate(QDate.currentDate())
        self.calendar.showSelectedDate()
        self._month_changed(self.calendar.yearShown(), self.calendar.monthShown())

    def _month_changed(self, year: int, month: int) -> None:
        self.month.setText(QDate(year, month, 1).toString("MMMM yyyy"))
        self.refresh()

    def set_records(self, records: list[PublicationRecord]) -> None:
        self.records = [
            record for record in records
            if record.draft.schedule is not None
            and record.job.status in {
                PublishingStatus.SCHEDULED,
                PublishingStatus.DRAFT,
                PublishingStatus.WAITING,
                PublishingStatus.UPLOADING,
                PublishingStatus.UPLOADED,
                PublishingStatus.PROCESSING,
                PublishingStatus.PUBLISHING,
                PublishingStatus.PUBLISHED,
                PublishingStatus.FAILED,
                PublishingStatus.UNKNOWN,
            }
        ]
        self.records.sort(key=lambda record: record.draft.schedule.instant())
        self.refresh()

    def refresh(self, *_args) -> None:
        for day in self.marked:
            self.calendar.setDateTextFormat(day, QTextCharFormat())
        self.marked.clear()
        tokens = theme_manager().tokens
        weekend = QTextCharFormat()
        weekend.setForeground(QColor(tokens["text_secondary"]))
        for day in (Qt.DayOfWeek.Saturday, Qt.DayOfWeek.Sunday):
            self.calendar.setWeekdayTextFormat(day, weekend)
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(tokens["brand_accent"]))
        fmt.setBackground(QColor(tokens["brand_tint"]))
        fmt.setFontWeight(600)
        grouped = {}
        for record in self.records:
            day = record.draft.schedule.calendar_day(self.zone)
            key = QDate(day.year, day.month, day.day)
            grouped.setdefault(key, []).append(record)
        for day in grouped:
            self.calendar.setDateTextFormat(day, fmt)
            self.marked.add(day)

        selected = self.calendar.selectedDate()
        self.selected_day.setText(selected.toString("dddd, d MMMM"))
        while self.day_entries.count():
            item = self.day_entries.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        records = grouped.get(selected, [])
        if not records:
            self.day_entries.addWidget(label("No posts planned for this date.", "muted"))
        for record in records:
            self.day_entries.addWidget(label(record.draft.clip.title, "cardTitle"))
            self.day_entries.addWidget(label(self._record_info(record), "helperText"))
        self.day_entries.addStretch()
        self.upcoming.clear()
        now = datetime.now(timezone.utc)
        for record in self.records:
            day = record.draft.schedule.calendar_day(self.zone)
            qday = QDate(day.year, day.month, day.day)
            if record.draft.schedule.instant() <= now:
                continue
            item = QListWidgetItem(f"{record.draft.clip.title}\n{self._record_info(record)}")
            item.setData(USER_ROLE, qday)
            item.setToolTip(item.text())
            self.upcoming.addItem(item)
        if not self.upcoming.count():
            item = QListWidgetItem("No upcoming posts")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.upcoming.addItem(item)

    @staticmethod
    def _record_info(record: PublicationRecord):
        if record.demonstration:
            kind = "Demo example"
        elif record.job.status == PublishingStatus.SCHEDULED and record.remote_scheduled:
            kind = "Confirmed on Facebook"
        elif record.job.status == PublishingStatus.PUBLISHED:
            kind = "Published"
        elif record.job.status in {
            PublishingStatus.WAITING, PublishingStatus.UPLOADING, PublishingStatus.UPLOADED,
            PublishingStatus.PROCESSING, PublishingStatus.PUBLISHING,
        }:
            kind = str(record.job.status)
        elif record.job.status in {PublishingStatus.FAILED, PublishingStatus.UNKNOWN}:
            kind = str(record.job.status)
        else:
            kind = "Local draft schedule"
        return f"{record.draft.schedule.label()} • {kind}"

    def _jump_to_post(self, item):
        if day := item.data(USER_ROLE):
            self.calendar.setSelectedDate(day)
            self.calendar.showSelectedDate()


class AutoScheduleDialog(QDialog):
    def __init__(self, parent, service: PublishingService, drafts: list[PublishingDraft], selected: set[str]) -> None:
        super().__init__(parent, windowTitle="Auto Schedule preview" if service.preview_only else "Auto Schedule")
        self.resize(710, 720)
        self.service = service
        self.drafts = drafts
        self.proposals: list[PublishingDraft] = []
        root = column(self, margin=SPACING["lg"])
        root.addWidget(label("Auto Schedule", "sectionTitle"))
        root.addWidget(label(
            "Distribute clips across a local schedule. Review and adjust individual times before saving."
            if service.preview_only
            else "Generate a proposed posting schedule locally. Review and confirm before uploading to Facebook.",
            "muted",
        ))
        self.scroll, layout = scroll_column()
        root.addWidget(self.scroll, 1)
        self.clips = PublishingList("Clips to schedule", height=108)
        self.clips.setIconSize(self.clips.iconSize() / 2)
        self.clips.setMaximumHeight(150)
        for draft in drafts:
            item = QListWidgetItem(draft.clip.title)
            item.setData(USER_ROLE, draft.clip.id)
            item.setCheckState(Qt.CheckState.Checked if draft.clip.id in selected else Qt.CheckState.Unchecked)
            self.clips.addItem(item)
        layout.addWidget(self.clips)
        columns = row_layout(gap=SPACING["md"])
        left = FieldColumn()
        right = FieldColumn()
        columns.addWidget(left, 1)
        columns.addWidget(right, 1)
        layout.addLayout(columns)
        self.start = add_field(left.fields, "Start date", date_edit(date.today() + timedelta(days=1)))
        self.frequency = add_field(right.fields, "Posts per day", protect_from_wheel(QSpinBox()))
        self.frequency.setRange(1, 8)
        self.frequency.setValue(2)
        self.zone = add_field(left.fields, "Timezone", timezone_combo())
        self.order = add_field(right.fields, "Clip ordering", combo([
            ("Composition order", "composition"), ("Title A–Z", "title"), ("Reverse composition order", "reverse"),
        ]))
        self.times = []
        self.time_rows = []
        layout.addWidget(label("Preferred posting times", "cardTitle"))
        time_grid = FieldColumn()
        for start in range(0, 8, 4):
            host = QWidget()
            cells = row_layout(host)
            time_grid.fields.addWidget(host)
            for index in range(start, start + 4):
                control = time_edit((12 + 6 * index) % 24 if index < 2 else index + 6)
                control.setAccessibleName(f"Posting time {index + 1}")
                control.timeChanged.connect(self._invalidate)
                cells.addWidget(control, 1)
                self.times.append(control)
            self.time_rows.append(host)
        layout.addWidget(time_grid)
        layout.addWidget(button("Generate Preview", self.generate, icon="calendar"))
        self.summary = label("Choose clips and generate a schedule preview.", "muted")
        layout.addWidget(self.summary)
        self.preview = PublishingList("Proposed schedule", height=150)
        self.preview.setIconSize(self.preview.iconSize() / 2)
        self.preview.setMaximumHeight(175)
        layout.addWidget(self.preview)
        self.editor = QWidget()
        editor_layout = row_layout(self.editor)
        edit_day = FieldColumn()
        edit_time = FieldColumn()
        editor_layout.addWidget(edit_day, 1)
        editor_layout.addWidget(edit_time, 1)
        self.edit_day = add_field(edit_day.fields, "Selected post date", date_edit(date.today()))
        self.edit_time = add_field(edit_time.fields, "Selected post time", time_edit())
        self.editor.hide()
        layout.addWidget(self.editor)
        self.feedback = label(role="muted")
        layout.addWidget(self.feedback)
        layout.addStretch()
        actions = row_layout()
        actions.addStretch()
        actions.addWidget(button("Cancel", self.reject))
        self.review = button("Review Schedule", self.accept, variant="primary")
        self.review.setEnabled(False)
        actions.addWidget(self.review)
        root.addLayout(actions)
        self.preview.currentRowChanged.connect(self._select_row)
        self.edit_day.dateChanged.connect(self._edit_row)
        self.edit_time.timeChanged.connect(self._edit_row)
        self.frequency.valueChanged.connect(self._frequency_changed)
        for signal in (self.clips.itemChanged, self.start.dateChanged, self.zone.currentIndexChanged,
                       self.order.currentIndexChanged):
            signal.connect(self._invalidate)
        self._frequency_changed(self.frequency.value())

    def _frequency_changed(self, count):
        for index, control in enumerate(self.times):
            control.setVisible(index < count)
        for index, host in enumerate(self.time_rows):
            host.setVisible(index * 4 < count)
        self._invalidate()

    def _invalidate(self, *_args):
        self.proposals = []
        self.preview.clear()
        self.feedback.clear()
        self.summary.setText("Generate a preview to see your proposed schedule.")
        self.review.setEnabled(False)

    def generate(self):
        selected = {self.clips.item(i).data(USER_ROLE) for i in range(self.clips.count())
                    if self.clips.item(i).checkState() == Qt.CheckState.Checked}
        drafts = [draft for draft in self.drafts if draft.clip.id in selected]
        order = self.order.currentData()
        if order == "title":
            drafts.sort(key=lambda draft: draft.clip.title.casefold())
        elif order == "reverse":
            drafts.reverse()
        self.proposals = distribute_schedule(drafts, self.start.date().toPython(),
                                             [widget.time().toPython() for widget in self.times[:self.frequency.value()]],
                                             self.zone.currentData())
        self.preview.clear()
        for draft in self.proposals:
            self.preview.addItem(self._entry(draft))
        if self.proposals:
            self.preview.setCurrentRow(0)
            self.preview.setFocus()
        self._validate()
        if self.proposals:
            QTimer.singleShot(0, self, self._reveal_preview)

    def _reveal_preview(self) -> None:
        self.scroll.ensureWidgetVisible(self.feedback, ymargin=SPACING["sm"])

    @staticmethod
    def _entry(draft):
        return f"{draft.clip.title}\n{draft.schedule.label()}"

    def _select_row(self, index):
        self.editor.setVisible(0 <= index < len(self.proposals))
        if 0 <= index < len(self.proposals):
            slot = self.proposals[index].schedule
            with QSignalBlocker(self.edit_day), QSignalBlocker(self.edit_time):
                self.edit_day.setDate(QDate(slot.day.year, slot.day.month, slot.day.day))
                self.edit_time.setTime(QTime(slot.at.hour, slot.at.minute))

    def _edit_row(self, *_args):
        index = self.preview.currentRow()
        if 0 <= index < len(self.proposals):
            self.proposals[index] = replace(self.proposals[index], schedule=ProposedSchedule(
                self.edit_day.date().toPython(), self.edit_time.time().toPython(), self.zone.currentData(),
            ))
            self._validate()

    def _validate(self):
        try:
            errors = self.service.validate(self.proposals, PublishingMode.SCHEDULE)
        except (OSError, ValueError) as error:
            errors = [str(error)]
        days = {draft.schedule.day for draft in self.proposals}
        selected = sum(self.clips.item(i).checkState() == Qt.CheckState.Checked for i in range(self.clips.count()))
        pages = {draft.account.name for draft in self.proposals if draft.account}
        destination = next(iter(pages)) if len(pages) == 1 else "Destination varies"
        self.summary.setText(f"{len(self.proposals)} of {selected} selected clips across {len(days)} days • {destination}")
        self.feedback.setText("\n".join(errors) if errors else "Schedule ready for review.")
        self.review.setEnabled(not errors)
        for index, draft in enumerate(self.proposals):
            item = self.preview.item(index)
            issues = [issue for issue in errors if issue.startswith(f"{draft.clip.title}:")]
            item.setText(self._entry(draft) + (" • Check time" if issues else ""))
            item.setToolTip("\n".join(issues) or self._entry(draft))


class FieldColumn(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.fields = column(self, gap=SPACING["xs"])
