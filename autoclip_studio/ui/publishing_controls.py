"""Native controls and dialogs shared across Publishing Studio."""
from __future__ import annotations

from datetime import date
from pathlib import Path

from PySide6.QtCore import QDate, QObject, QSize, QTime, QTimeZone, Qt, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QBoxLayout, QComboBox, QDateEdit, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QProgressBar, QScrollArea, QSizePolicy, QTimeEdit,
    QPushButton, QVBoxLayout, QWidget,
)

from ..config import credential_store_name
from ..facebook_api import FACEBOOK_GRAPH_API_VERSION
from ..paths import ASSETS_DIR
from ..publishing import AccountIdentity, PublishingJobState, PublishingService, PublishingStatus, system_timezone_id
from ..storage import format_storage_bytes
from ..worker import FunctionThread
from .components import StatusBadge, make_button, sync_button_icon
from .dropdown import apply_dropdown_system
from .icons import lucide_icon
from .motion import AnimatedHoverButton
from .style import protect_from_wheel
from .theme import SPACING, theme_manager
from .vector_text import VECTOR_TEXT_ACTIVE, VectorItemDelegate

ALIGN_TOP = Qt.AlignmentFlag.AlignTop
USER_ROLE = Qt.ItemDataRole.UserRole
FACEBOOK_BLUE = "#1877F2"


def label(text: str = "", role: str = "", *, wrap: bool = True) -> QLabel:
    widget = QLabel(text, objectName=role, wordWrap=wrap)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if wrap:
        widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return widget


def column(widget: QWidget, *, margin: int = 0, gap: int = SPACING["ms"]) -> QVBoxLayout:
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(margin, margin, margin, margin)
    layout.setSpacing(gap)
    return layout


def row_layout(widget: QWidget | None = None, *, gap: int = SPACING["sm"]) -> QHBoxLayout:
    layout = QHBoxLayout(widget) if widget is not None else QHBoxLayout()
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(gap)
    return layout


def card() -> tuple[QFrame, QVBoxLayout]:
    widget = QFrame(objectName="card")
    return widget, column(widget, margin=SPACING["md"])


def scroll_column() -> tuple[QScrollArea, QVBoxLayout]:
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    content = QWidget()
    layout = column(content)
    layout.setContentsMargins(0, 0, SPACING["xs"], SPACING["xs"])
    scroll.setWidget(content)
    return scroll, layout


def button(text, callback, *, icon=None, variant="secondary", animated=False):
    widget = (AnimatedHoverButton(text, objectName="sourceTab") if animated
              else make_button(text, variant=variant, icon_name=icon))
    if icon:
        widget.setProperty("publishingIcon", icon)
        widget.setProperty("publishingVariant", variant)
        sync_button_icon(widget, icon, variant)
    if callback is not None:
        widget.clicked.connect(callback)
    return widget


def icon_label(name: str, *, size=20, tone="brand_accent") -> QLabel:
    image = QLabel()
    image.setFixedSize(size, size)
    color = theme_manager().tokens[tone]
    image.setPixmap(lucide_icon(name, color, size).pixmap(QSize(size, size), image.devicePixelRatioF()))
    image.setProperty("publishingGlyph", name)
    image.setProperty("publishingTone", tone)
    return image


def update_icons(root: QWidget) -> None:
    tokens = theme_manager().tokens
    for image in root.findChildren(QLabel):
        if name := image.property("publishingGlyph"):
            size = image.width()
            image.setPixmap(lucide_icon(name, tokens[image.property("publishingTone")], size).pixmap(
                QSize(size, size), image.devicePixelRatioF()
            ))
    for widget in root.findChildren(AnimatedHoverButton):
        widget.set_accent_color(tokens["brand_accent"])
    for widget in root.findChildren(QPushButton):
        if name := widget.property("publishingIcon"):
            sync_button_icon(widget, name, widget.property("publishingVariant"))


def facebook_mark(size=42) -> QLabel:
    mark = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
    mark.setFixedSize(size, size)
    glyph_size = size * 3 // 5
    mark.setPixmap(lucide_icon("facebook", "#FFFFFF", glyph_size).pixmap(
        QSize(glyph_size, glyph_size), mark.devicePixelRatioF()
    ))
    mark.setStyleSheet(f"background: {FACEBOOK_BLUE}; border-radius: {size // 4}px;")
    return mark


def combo(entries=()) -> QComboBox:
    widget = apply_dropdown_system(QComboBox())
    widget.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    for text, value in entries:
        widget.addItem(text, value)
    return widget


def add_field(layout, title: str, control: QWidget):
    heading = label(title, "inputLabel", wrap=False)
    heading.setBuddy(control)
    control.setAccessibleName(title)
    layout.addWidget(heading)
    layout.addWidget(control)
    return control


class _ScheduleInputStyle(QObject):
    def __init__(self, control: QDateEdit | QTimeEdit) -> None:
        super().__init__(control)
        theme_manager().theme_changed.connect(self.apply_theme)
        self.apply_theme()

    def apply_theme(self, *_args) -> None:
        control = self.parent()
        theme = theme_manager()
        t = theme.tokens
        icons = ASSETS_DIR / "icons"
        up = (icons / f"chevron-up-{theme.resolved}.svg").as_posix()
        down = (icons / f"chevron-down-{theme.resolved}.svg").as_posix()
        control.setStyleSheet(f"""
            QDateTimeEdit {{
                background: {t['bg_input']}; color: {t['text_primary']};
                border: 1px solid {t['border_input']}; border-radius: 6px;
                padding: 0 29px 0 12px; min-height: 32px; max-height: 34px;
                selection-background-color: {t['brand_primary']};
                selection-color: {t['text_on_brand']};
            }}
            QDateTimeEdit:hover {{ background: {t['bg_input_hover']}; border-color: {t['border_strong']}; }}
            QDateTimeEdit:focus {{ border: 1px solid {t['focus_ring']}; outline: none; }}
            QDateTimeEdit::drop-down, QDateTimeEdit::up-button, QDateTimeEdit::down-button {{
                subcontrol-origin: border; width: 26px; border: 0;
                border-left: 1px solid {t['border_subtle']}; background: transparent;
            }}
            QDateTimeEdit::drop-down {{ subcontrol-position: top right; top: 1px; bottom: 1px; right: 1px; }}
            QDateTimeEdit::up-button {{ subcontrol-position: top right; top: 1px; right: 1px; height: 16px; }}
            QDateTimeEdit::down-button {{ subcontrol-position: bottom right; bottom: 1px; right: 1px; height: 16px; }}
            QDateTimeEdit::drop-down:hover, QDateTimeEdit::up-button:hover, QDateTimeEdit::down-button:hover {{
                background: {t['bg_hover']};
            }}
            QDateTimeEdit::down-arrow {{ image: url("{down}"); width: 11px; height: 11px; }}
            QDateTimeEdit::up-arrow {{ image: url("{up}"); width: 11px; height: 11px; }}
            QCalendarWidget QAbstractItemView {{
                background: {t['bg_popup']}; selection-background-color: {t['brand_primary_pressed']};
                selection-color: {t['text_on_brand']};
            }}
        """)


def date_edit(day: date) -> QDateEdit:
    control = QDateEdit(QDate(day.year, day.month, day.day))
    control.setDisplayFormat("dd MMM yyyy")
    control.setCalendarPopup(True)
    _ScheduleInputStyle(control)
    return protect_from_wheel(control)


def time_edit(hour=12, minute=0) -> QTimeEdit:
    control = QTimeEdit(QTime(hour, minute))
    control.setDisplayFormat("HH:mm")
    _ScheduleInputStyle(control)
    return protect_from_wheel(control)


def timezone_combo() -> QComboBox:
    system = system_timezone_id()
    zones = sorted({bytes(zone).decode() for zone in QTimeZone.availableTimeZoneIds()} | {system, "UTC"})
    widget = combo([(f"System · {system}", system), *((zone, zone) for zone in zones if zone != system)])
    widget.view().setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
    return widget


def clip_icon(thumb_path: str, glyph="film") -> QIcon:
    image = QPixmap(thumb_path) if thumb_path and Path(thumb_path).is_file() else QPixmap()
    if not image.isNull():
        return QIcon(image)
    return lucide_icon(glyph, theme_manager().tokens["text_supporting"], 24)


class PublishingList(QListWidget):
    def __init__(self, accessible_name: str, *, height: int) -> None:
        super().__init__()
        self.setAccessibleName(accessible_name)
        self.setIconSize(QSize(36, 48))
        self.setSpacing(2)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.setMinimumHeight(height)
        if VECTOR_TEXT_ACTIVE:
            self.setItemDelegate(VectorItemDelegate(self))
        theme_manager().theme_changed.connect(self.apply_theme)
        self.apply_theme()

    def apply_theme(self, *_args) -> None:
        t = theme_manager().tokens
        self.setStyleSheet(f"""
            QListWidget {{ background: {t['bg_surface']}; border: 0; }}
            QListWidget::item {{ padding: 6px 8px; border-radius: 6px; color: {t['text_primary']}; }}
            QListWidget::item:hover {{ background: {t['bg_hover']}; }}
            QListWidget::item:selected {{ background: {t['brand_tint']}; color: {t['text_primary']}; }}
            QListWidget::item:focus {{ outline: none; border: 1px solid {t['focus_ring']}; }}
        """)


class StackedPanes(QWidget):
    """A stable two-column layout that becomes vertically stacked at narrow widths."""

    def __init__(self, left: QWidget, right: QWidget, breakpoint=730, stretches=(2, 3)) -> None:
        super().__init__()
        self.breakpoint = breakpoint
        self.stretches = stretches
        self.layout_box = QBoxLayout(QBoxLayout.Direction.TopToBottom, self)
        self.layout_box.setContentsMargins(0, 0, 0, 0)
        self.layout_box.setSpacing(SPACING["md"])
        self.layout_box.addWidget(left, 0, ALIGN_TOP)
        self.layout_box.addWidget(right, 0, ALIGN_TOP)

    def resizeEvent(self, event) -> None:
        wide = event.size().width() >= self.breakpoint
        direction = QBoxLayout.Direction.LeftToRight if wide else QBoxLayout.Direction.TopToBottom
        if self.layout_box.direction() != direction:
            self.layout_box.setDirection(direction)
            for index, stretch in enumerate(self.stretches):
                self.layout_box.setStretch(index, stretch if wide else 0)
        super().resizeEvent(event)


class AccountConnection(QFrame):
    changed = Signal()

    def __init__(self, service: PublishingService) -> None:
        super().__init__(objectName="card")
        self.service = service
        self.destination: AccountIdentity | None = None
        head = row_layout(self, gap=SPACING["ms"])
        head.setContentsMargins(*(SPACING["ms"],) * 4)
        head.addWidget(icon_label("user-round", size=18, tone="text_secondary"))
        copy = QWidget(objectName="publishingLayout")
        copy_layout = column(copy, gap=SPACING["xs"])
        self.title = label(role="cardTitle")
        self.detail = label(role="helperText")
        copy_layout.addWidget(self.title)
        copy_layout.addWidget(self.detail)
        head.addWidget(copy, 1)
        self.action = button("", self.manage)
        head.addWidget(self.action)
        self.refresh()

    def set_destination(self, destination: AccountIdentity | None) -> None:
        self.destination = destination
        self.refresh()

    def refresh(self) -> None:
        pages = self.service.connection.pages
        connected = bool(pages)
        destination = self.destination if self.destination in pages else (pages[0] if connected else None)
        if self.service.preview_only:
            self.title.setText(destination.name if destination else
                               "Facebook demonstration Pages" if connected else "Connect Facebook Page")
            self.detail.setText(
                "Demo account connected" if connected
                else "Use a demo account to preview publishing and scheduling."
            )
            self.action.setText("Manage Account" if connected else "Connect Account")
            return

        if connected and destination is not None:
            self.title.setText(destination.name)
            if self.service.connection.error:
                self.detail.setText(f"Page ID {destination.id} • {self.service.connection.error}")
            else:
                self.detail.setText(
                    f"Page ID {destination.id} • Verified via Graph API {FACEBOOK_GRAPH_API_VERSION}"
                )
            self.action.setText("Manage Account")
        else:
            self.title.setText("Connect Facebook Page")
            self.detail.setText(
                self.service.connection.error
                or f"Authorize a Facebook Page with a Page Access Token ({credential_store_name()})."
            )
            self.action.setText("Connect Account")

    def manage(self) -> None:
        if self.service.preview_only:
            self._manage_demo()
        else:
            self._manage_facebook()

    def _manage_demo(self) -> None:
        dialog = QDialog(self, windowTitle="Facebook account preview")
        dialog.setMinimumWidth(420)
        layout = column(dialog, margin=SPACING["lg"])
        layout.addWidget(label("Facebook account", "sectionTitle"))
        layout.addWidget(label("Use a built-in demo Page for this preview. No Facebook sign-in or credentials are needed.",
                               "muted"))
        info = label(role="helperText")
        actions = row_layout()
        connect = button("Connect Demo", lambda: change(True), variant="primary")
        test = button("Test Connection", lambda: info.setText(self.service.test_connection()))
        disconnect = button("Disconnect", lambda: change(False))
        done = button("Done", dialog.accept)

        def refresh():
            connected = bool(self.service.connection.pages)
            connect.setEnabled(not connected)
            test.setEnabled(connected)
            disconnect.setEnabled(connected)

        def change(connected):
            if connected:
                self.service.connect_account()
                info.setText("Demo connected. Available Pages are shown in Create.")
            else:
                self.service.disconnect_account()
                info.setText("Demo account disconnected.")
            refresh()
            self.refresh()
            self.changed.emit()

        refresh()
        for action in (connect, test, disconnect):
            actions.addWidget(action)
        layout.addLayout(actions)
        layout.addWidget(info)
        layout.addWidget(done, alignment=Qt.AlignmentFlag.AlignRight)
        dialog.exec()

    def _manage_facebook(self) -> None:
        dialog = QDialog(self, windowTitle="Connect Facebook Page")
        dialog.setMinimumWidth(520)
        layout = column(dialog, margin=SPACING["lg"])
        layout.addWidget(label("Facebook Page connection", "sectionTitle"))
        layout.addWidget(label(
            f"Enter your Facebook Page ID and an authorized Page Access Token. "
            f"Tokens are stored securely in {credential_store_name()} and never saved in plain text.",
            "muted",
        ))

        pages = self.service.connection.pages
        current_page = self.destination if self.destination in pages else (pages[0] if pages else None)

        page_id_input = add_field(
            layout,
            "Facebook Page ID",
            QLineEdit(current_page.id if current_page else "", placeholderText="Numeric Page ID (e.g. 123456789012345)"),
        )
        token_host = QWidget(objectName="publishingLayout")
        token_row = row_layout(token_host, gap=SPACING["xs"])
        token_input = QLineEdit(placeholderText="Paste Page Access Token (stored in secure credential store)")
        token_input.setEchoMode(QLineEdit.EchoMode.Password)
        toggle_vis = button("Show", None, variant="subtle")

        def _toggle_token():
            masked = token_input.echoMode() == QLineEdit.EchoMode.Password
            token_input.setEchoMode(QLineEdit.EchoMode.Normal if masked else QLineEdit.EchoMode.Password)
            toggle_vis.setText("Hide" if masked else "Show")

        toggle_vis.clicked.connect(_toggle_token)
        token_row.addWidget(token_input, 1)
        token_row.addWidget(toggle_vis)
        add_field(layout, "Page Access Token", token_host)

        status_label = label(self.service.connection.status_message or "Not connected", "muted")
        layout.addWidget(status_label)

        diag_toggle = button("Permission & API diagnostics", None, variant="subtle")
        diag_label = label("\n".join(self.service.connection.diagnostics), "helperText")
        diag_label.setVisible(False)

        def _toggle_diag():
            diag_label.setVisible(not diag_label.isVisible())

        diag_toggle.clicked.connect(_toggle_diag)
        layout.addWidget(diag_toggle, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(diag_label)

        actions = row_layout()
        connect_btn = button("Reconnect" if pages else "Connect Account", None, variant="primary")
        test_btn = button("Test Connection", None)
        disconnect_btn = button("Disconnect", None, variant="danger")
        done_btn = button("Done", dialog.accept)
        for act in (connect_btn, test_btn, disconnect_btn):
            actions.addWidget(act)
        actions.addStretch()
        layout.addLayout(actions)
        layout.addWidget(done_btn, alignment=Qt.AlignmentFlag.AlignRight)

        active_threads: list[FunctionThread] = []

        def _sync_buttons(busy: bool = False):
            connected = bool(self.service.connection.pages)
            connect_btn.setText("Reconnect" if connected else "Connect Account")
            connect_btn.setEnabled(not busy)
            test_btn.setEnabled(connected and not busy)
            disconnect_btn.setEnabled(connected and not busy)
            done_btn.setEnabled(not busy)
            diag_text = "\n".join(self.service.connection.diagnostics)
            diag_label.setText(diag_text or "No diagnostics recorded yet.")
            diag_toggle.setVisible(bool(diag_text))

        def _run_async(fn, on_ok, label_text: str):
            _sync_buttons(busy=True)
            status_label.setText(label_text)
            thread = FunctionThread(fn, dialog, operation=label_text)
            active_threads.append(thread)

            def _ok(res):
                on_ok(res)
                self.refresh()
                self.changed.emit()
                _sync_buttons(busy=False)

            def _err(err_msg: str):
                status_label.setText(err_msg)
                _sync_buttons(busy=False)

            def _fin():
                if thread in active_threads:
                    active_threads.remove(thread)

            thread.succeeded.connect(_ok)
            thread.failed.connect(_err)
            thread.finished.connect(_fin)
            thread.start()

        def _do_connect():
            pid = page_id_input.text().strip()
            tok = token_input.text().strip()
            if not pid or not tok:
                status_label.setText("Enter both a numeric Facebook Page ID and a Page Access Token.")
                return

            def _work():
                return self.service.connect_account_credentials(pid, tok)

            def _done(ver):
                token_input.clear()
                status_label.setText(
                    f"Verified {ver.primary_page.name} (ID: {ver.primary_page.id}). "
                    + ("Ready to publish Reels." if ver.primary_page.can_publish else "Publishing permission is missing.")
                )

            _run_async(_work, _done, "Verifying Facebook Page and permissions…")

        def _do_test():
            pid = page_id_input.text().strip() or (self.service.connection.pages[0].id if self.service.connection.pages else None)
            _run_async(
                lambda: self.service.test_connection(pid),
                lambda msg: status_label.setText(str(msg)),
                "Testing Facebook Page connection…",
            )

        def _do_disconnect():
            answer = QMessageBox.question(
                dialog,
                "Disconnect Facebook Page?",
                "Remove the stored Facebook Page Access Token from this device? Published Facebook Reels will not be affected.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            self.service.disconnect_account()
            token_input.clear()
            status_label.setText("Disconnected. Stored access tokens were removed from this device.")
            self.refresh()
            self.changed.emit()
            _sync_buttons(busy=False)

        connect_btn.clicked.connect(_do_connect)
        test_btn.clicked.connect(_do_test)
        disconnect_btn.clicked.connect(_do_disconnect)
        _sync_buttons(busy=False)
        dialog.exec()
        for t in list(active_threads):
            if t.isRunning():
                t.wait(1500)


class JobStatusDetails(QWidget):
    """Status, progress, transfer metrics, remote state, and expandable technical diagnostics."""

    def __init__(self, state: PublishingJobState, *, demonstration=False) -> None:
        super().__init__()
        self.demonstration = demonstration
        layout = column(self, gap=SPACING["sm"])
        self.badge = StatusBadge()
        self.operation = label(role="helperText")
        self.message = label(role="muted")
        self.progress = QProgressBar()
        self.progress.setAccessibleName("Upload progress")
        self.transfer = label(role="helperText")
        self.error = label(role="muted")
        self.remote = label(role="helperText")
        self.retry = label(role="helperText")
        self.diag_toggle = button("Show technical details", self._toggle_diag, variant="subtle")
        self.diag_detail = label(role="helperText")
        self.diag_detail.hide()
        for widget in (
            self.badge, self.operation, self.message, self.progress, self.transfer,
            self.error, self.remote, self.retry, self.diag_toggle, self.diag_detail,
        ):
            layout.addWidget(widget)
        self.display(state)

    def _toggle_diag(self) -> None:
        show = not self.diag_detail.isVisible()
        self.diag_detail.setVisible(show)
        self.diag_toggle.setText("Hide technical details" if show else "Show technical details")

    def display(self, state: PublishingJobState) -> None:
        tone = {
            PublishingStatus.PUBLISHED: "success",
            PublishingStatus.FAILED: "danger",
            PublishingStatus.UNKNOWN: "warning",
            PublishingStatus.CANCELLED: "neutral",
            PublishingStatus.SCHEDULED: "info",
            PublishingStatus.READY: "info",
            PublishingStatus.WAITING: "info",
            PublishingStatus.UPLOADING: "info",
            PublishingStatus.UPLOADED: "info",
            PublishingStatus.PROCESSING: "info",
            PublishingStatus.PUBLISHING: "info",
        }.get(state.status, "neutral")
        suffix = " · Demo" if self.demonstration else ""
        self.badge.set_status(f"{state.status}{suffix}", tone)
        self.progress.setVisible(state.progress is not None)
        self.progress.setValue(state.progress or 0)

        transfer_text = ""
        if state.total_bytes > 0:
            pct = f"{state.progress}%" if state.progress is not None else ""
            transfer_text = f"{format_storage_bytes(state.bytes_uploaded)} / {format_storage_bytes(state.total_bytes)}"
            if pct:
                transfer_text += f" ({pct})"
            if state.speed_bps > 0:
                transfer_text += f" • {format_storage_bytes(int(state.speed_bps))}/s"

        tech = state.error.technical_detail if state.error else ""
        self.diag_detail.setText(tech)
        self.diag_toggle.setVisible(bool(tech))
        if not tech:
            self.diag_detail.hide()

        for widget, value in (
            (self.operation, state.operation),
            (self.message, state.message),
            (self.transfer, transfer_text),
            (self.error, state.error.message if state.error else ""),
            (self.remote, f"Remote status: {state.remote_status}" if state.remote_status else ""),
            (self.retry, "Retry available" if state.error and state.error.retryable else ""),
        ):
            widget.setText(value)
            widget.setVisible(bool(value))


class ClipPicker(QDialog):
    def __init__(self, parent: QWidget, rows: list[dict], excluded: set[str]) -> None:
        super().__init__(parent, windowTitle="Add Generated Clips")
        self.resize(560, 470)
        self.chosen: set[str] = set()
        self.visible_ids: set[str] = set()
        layout = column(self, margin=SPACING["lg"])
        layout.addWidget(label("Add Generated Clips", "sectionTitle"))
        search = QLineEdit(placeholderText="Search clips")
        search.setAccessibleName("Search clips")
        layout.addWidget(search)
        self.items = PublishingList("Available Generated Clips", height=220)
        layout.addWidget(self.items, 1)
        self.empty = label(role="muted")
        layout.addWidget(self.empty)
        actions = row_layout()
        self.count = label(role="muted", wrap=False)
        actions.addWidget(self.count)
        actions.addStretch()
        actions.addWidget(button("Cancel", self.reject))
        self.add = button("Add Selected", self.accept, variant="primary")
        actions.addWidget(self.add)
        layout.addLayout(actions)
        self.rows = [row for row in rows if str(row["id"]) not in excluded
                     and Path(str(row.get("path") or "")).is_file()]
        search.textChanged.connect(self.filter)
        self.items.itemChanged.connect(self._changed)
        self.filter("")

    def filter(self, query: str) -> None:
        self.items.blockSignals(True)
        self.items.clear()
        self.visible_ids.clear()
        for clip in self.rows:
            if query.casefold().strip() not in str(clip["title"]).casefold():
                continue
            cid = str(clip["id"])
            self.visible_ids.add(cid)
            item = QListWidgetItem(clip_icon(clip.get("thumbnail_path", "")), str(clip["title"]))
            item.setData(USER_ROLE, cid)
            item.setCheckState(Qt.CheckState.Checked if cid in self.chosen else Qt.CheckState.Unchecked)
            self.items.addItem(item)
        self.items.blockSignals(False)
        self.empty.setText("No clips match your search." if self.rows else "No additional Generated Clips are available.")
        self.empty.setVisible(not self.visible_ids)
        self._changed()

    def _changed(self, _item=None) -> None:
        self.chosen.difference_update(self.visible_ids)
        self.chosen.update(self.items.item(i).data(USER_ROLE) for i in range(self.items.count())
                           if self.items.item(i).checkState() == Qt.CheckState.Checked)
        self.count.setText(f"{len(self.chosen)} selected")
        self.add.setEnabled(bool(self.chosen))

    def selected_rows(self) -> list[dict]:
        return [clip for clip in self.rows if str(clip["id"]) in self.chosen]
