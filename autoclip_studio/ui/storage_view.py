"""Native Settings controls for the storage inventory and explicit cleanup."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF, Qt, Signal, Slot
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QCheckBox, QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from ..storage import CATEGORIES, CleanupResult, StorageSnapshot, format_storage_bytes
from ..worker import FunctionThread
from .style import FlowLayout
from .theme import SPACING, SectionCard, theme_manager


class StorageBar(QWidget):
    keys = ("brand_primary", "text_secondary", "border_strong")

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(10)
        self.values = (0, 0, 0)
        theme_manager().theme_changed.connect(lambda _theme: self.update())

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bounds = QRectF(self.rect())
        track = QPainterPath()
        track.addRoundedRect(bounds, 5, 5)
        painter.setClipPath(track)
        tokens = theme_manager().tokens
        painter.fillRect(bounds, QColor(tokens["bg_elevated"]))
        total = sum(self.values)
        if not total:
            return
        x = 0.
        for amount, key in zip(self.values, self.keys):
            width = bounds.width() * amount / total
            painter.fillRect(QRectF(x, 0, width, bounds.height()), QColor(tokens[key]))
            x += width


def _text(value: str = "", role: str = "muted") -> QLabel:
    label = QLabel(value, objectName=role, wordWrap=True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def _count(value: int, noun: str) -> str:
    return f"{value:,} {noun}{'s' if value != 1 else ''}"


class StorageView(QWidget):
    cleanup_finished = Signal(object)
    idle = Signal()
    cache_reuse_changed = Signal(bool)

    def __init__(
        self,
        service,
        options,
        prepare_cleanup,
        open_output,
        *,
        cache_enabled: bool = True,
    ) -> None:
        super().__init__()
        self.service = service
        self.options = options
        self.prepare_cleanup = prepare_cleanup
        self.snapshot: StorageSnapshot | None = None
        self.thread: FunctionThread | None = None
        self.cleaning = False
        self._refresh_pending = False
        self._cleanup_report: CleanupResult | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(SPACING["ms"])
        overview = SectionCard("Storage overview")
        overview_body = overview.body_layout()
        self.total = _text("Usage has not been calculated", "sectionHeading")
        overview_body.addWidget(self.total)
        self.bar = StorageBar()
        overview_body.addWidget(self.bar)
        self.legend = [_text() for _ in self.bar.keys]
        legend_row = FlowLayout(spacing=SPACING["md"])
        for label in self.legend:
            label.setWordWrap(False)
            label.setTextFormat(Qt.TextFormat.RichText)
            legend_row.addWidget(label)
        overview_body.addLayout(legend_row)
        theme_manager().theme_changed.connect(self._sync_legend)
        self.disk = _text()
        overview_body.addWidget(self.disk)
        self.scan_time = _text()
        self.refresh_button = QPushButton("Refresh Usage", objectName="subtle")
        self.refresh_button.clicked.connect(self.refresh)
        overview_actions = QHBoxLayout()
        overview_actions.addWidget(self.scan_time, 1)
        overview_actions.addWidget(self.refresh_button)
        overview_body.addLayout(overview_actions)
        root.addWidget(overview)

        cache = SectionCard("Cache management")
        cache_body = cache.body_layout()

        # Compact global cache reuse preference row
        pref_row = QFrame(objectName="cacheItemRow")
        pref_lay = QVBoxLayout(pref_row)
        pref_lay.setContentsMargins(14, 12, 14, 12)
        pref_lay.setSpacing(3)
        self.reuse_cache_check = QCheckBox("Reuse processing cache")
        self.reuse_cache_check.setStyleSheet("font-weight: 400;")
        self.reuse_cache_check.setChecked(bool(cache_enabled))
        self.reuse_cache_check.setAccessibleDescription(
            "Reuse downloaded videos and transcripts to speed up future projects."
        )
        self.reuse_cache_check.toggled.connect(self.cache_reuse_changed.emit)
        pref_desc = _text(
            "Reuse downloaded videos and transcripts to speed up future projects.",
            "helperText",
        )
        pref_desc.setContentsMargins(24, 0, 0, 0)
        pref_lay.addWidget(self.reuse_cache_check)
        pref_lay.addWidget(pref_desc)
        cache_body.addWidget(pref_row)

        cache_list = QVBoxLayout()
        cache_list.setContentsMargins(0, 0, 0, 0)
        cache_list.setSpacing(SPACING["sm"])
        self.checks = {}
        for key, (title, detail) in CATEGORIES.items():
            row_card = QFrame(objectName="cacheItemRow")
            row_lay = QHBoxLayout(row_card)
            row_lay.setContentsMargins(14, 12, 14, 12)
            row_lay.setSpacing(SPACING["md"])

            left_col = QVBoxLayout()
            left_col.setContentsMargins(0, 0, 0, 0)
            left_col.setSpacing(3)

            check = QCheckBox(title)
            check.setStyleSheet("font-weight: 400;")
            check.setAccessibleDescription(detail)
            check.setToolTip(detail)
            check.toggled.connect(self._sync_actions)

            description = _text(detail, "helperText")
            description.setContentsMargins(24, 0, 0, 0)

            left_col.addWidget(check)
            left_col.addWidget(description)

            size = _text("—", "cardTitle")
            size.setWordWrap(False)
            size.setMinimumWidth(84)
            size.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
            size.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            row_lay.addLayout(left_col, 1)
            row_lay.addWidget(size, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            cache_list.addWidget(row_card)
            self.checks[key] = check, size
        cache_body.addLayout(cache_list)

        self.selected = _text("0 B selected", "muted")
        self.selected.setWordWrap(False)
        self.selected.setStyleSheet("font-weight: 400;")
        self.select_all = QPushButton("Select All Cache", objectName="subtle")
        self.select_all.clicked.connect(lambda: self._select(True))
        self.deselect_all = QPushButton("Deselect All", objectName="subtle")
        self.deselect_all.clicked.connect(lambda: self._select(False))
        self.clear_selected = QPushButton("Clear Selected", objectName="primary")
        self.clear_selected.clicked.connect(self._confirm_cache)

        actions_row = QHBoxLayout()
        actions_row.setContentsMargins(0, SPACING["xs"], 0, 0)
        actions_row.setSpacing(SPACING["sm"])
        actions_row.addWidget(self.select_all)
        actions_row.addWidget(self.deselect_all)
        actions_row.addStretch(1)
        actions_row.addWidget(self.selected, 0, Qt.AlignmentFlag.AlignVCenter)
        actions_row.addWidget(self.clear_selected)
        cache_body.addLayout(actions_row)

        self.protection = _text("", "helperText")
        self.protection.setContentsMargins(0, SPACING["xs"], 0, 0)
        cache_body.addWidget(self.protection)
        self.cache_result = _text()
        self.cache_result.hide()
        cache_body.addWidget(self.cache_result)
        root.addWidget(cache)

        generated = SectionCard("Generated content")
        content = generated.body_layout()
        self.generated_usage = _text("Usage has not been calculated")
        content.addWidget(self.generated_usage)
        self.open_folder = QPushButton("Open Output Folder", objectName="subtle")
        self.open_folder.clicked.connect(open_output)
        self.clear_generated = QPushButton("Clear Generated Clips", objectName="primary")
        self.clear_generated.clicked.connect(self._confirm_generated)
        actions = FlowLayout(spacing=SPACING["sm"])
        actions.addWidget(self.open_folder)
        actions.addWidget(self.clear_generated)
        content.addLayout(actions)
        self.generated_result = _text()
        self.generated_result.hide()
        content.addWidget(self.generated_result)
        root.addWidget(generated)
        self.result = self.cache_result
        root.addStretch()
        self._sync_actions()

    def set_cache_reuse(self, enabled: bool) -> None:
        self.reuse_cache_check.blockSignals(True)
        self.reuse_cache_check.setChecked(bool(enabled))
        self.reuse_cache_check.blockSignals(False)

    def _select(self, checked: bool) -> None:
        for check, _ in self.checks.values():
            if check.isEnabled() or not checked:
                check.setChecked(checked)

    def _selection(self) -> set[str]:
        return {key for key, (check, _) in self.checks.items()
                if check.isChecked() and self.snapshot is not None and self.snapshot.candidates[key]}

    def _sync_actions(self) -> None:
        ready = self.thread is None and self.snapshot is not None
        snapshot = self.snapshot
        can_clear = ready and not snapshot.active_project
        for key, (check, _) in self.checks.items():
            check.setEnabled(bool(can_clear and snapshot.candidates[key]))
        selected = self._selection()
        size = sum(entry.size for key in selected for entry in snapshot.candidates[key]) if snapshot else 0
        self.selected.setText(f"{format_storage_bytes(size)} selected")
        self.refresh_button.setEnabled(self.thread is None)
        self.select_all.setEnabled(bool(can_clear and any(snapshot.candidates.values())))
        self.deselect_all.setEnabled(bool(ready and selected))
        self.clear_selected.setEnabled(bool(can_clear and selected))
        self.clear_generated.setEnabled(bool(can_clear and snapshot.generated))

    @Slot()
    def refresh(self) -> None:
        if self.thread:
            self._refresh_pending = True
            return
        options = self.options()
        self.scan_time.setText("Calculating storage usage…")
        self._start(lambda: self.service.scan(**options), self._show_snapshot, "Storage scan")

    def _show_snapshot(self, snapshot: StorageSnapshot) -> None:
        if self._refresh_pending:
            return
        self.snapshot = snapshot
        self.total.setText(f"{format_storage_bytes(snapshot.total)} managed storage")
        self.bar.values = snapshot.cache_size, snapshot.generated_size, snapshot.protected.size
        self.bar.update()
        self._sync_legend()
        self.disk.setText("Available disk space\n" + "\n".join(
            f"{label} · {format_storage_bytes(size)} free" for label, size in snapshot.available
        ) if snapshot.available else "Available disk space could not be measured.")
        self.scan_time.setText(f"Scanned {snapshot.scanned_at:%d %b, %H:%M:%S}")
        for key, (check, label) in self.checks.items():
            usage = snapshot.cache[key]
            label.setText(format_storage_bytes(usage.size))
            label.setToolTip(_count(usage.count, "file"))
            check.setAccessibleDescription(f"{CATEGORIES[key][1]} {_count(usage.count, 'file')}. {label.text()}.")
        self.generated_usage.setText(
            f"{_count(snapshot.library_count, 'existing library video')} · {format_storage_bytes(snapshot.videos.size)} managed video\n"
            f"{format_storage_bytes(snapshot.assets.size)} in generated thumbnails and project metadata"
        )
        status = ["Models, settings, source originals and retry data are protected."]
        if snapshot.active_project:
            status.insert(0, "Cleanup is unavailable while a project is processing.")
        if snapshot.publishing_protected_clips:
            status.append(
                f"Some clips are required by pending publishing jobs ({_count(snapshot.publishing_protected_clips, 'clip')} protected)."
            )
        if snapshot.excluded_clips:
            status.append(f"Protected or unverified: {_count(snapshot.excluded_clips, 'library record')}.")
        if snapshot.missing or snapshot.inaccessible:
            status.append(f"Scan found {snapshot.missing:,} missing library files and {snapshot.inaccessible:,} inaccessible or linked paths.")
        self.protection.setText(" ".join(status))

    def _sync_legend(self, _theme: str = "") -> None:
        tokens = theme_manager().tokens
        for label, title, size, key in zip(
                self.legend, ("Cache", "Generated", "Protected"), self.bar.values, self.bar.keys):
            text = title if self.snapshot is None else f"{title} · {format_storage_bytes(size)}"
            label.setText(f'<span style="color:{tokens[key]}">●</span> &nbsp;{text}')
            label.setAccessibleName(text)

    def _confirm(self, title: str, body: str, button: str) -> bool:
        box = QMessageBox(QMessageBox.Icon.Warning, title, body, parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        accept = box.addButton(button, QMessageBox.ButtonRole.DestructiveRole)
        accept.setObjectName("primary")
        accept.style().unpolish(accept)
        accept.style().polish(accept)
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        return box.clickedButton() is accept

    def _confirm_cache(self) -> None:
        snapshot, keys = self.snapshot, self._selection()
        if snapshot is None or not keys or self.thread:
            return
        total = sum(entry.size for key in keys for entry in snapshot.candidates[key])
        held = sum(snapshot.cache[key].count - len(snapshot.candidates[key]) for key in keys)
        protection = f"\n\nExcluded: {_count(held, 'protected or in-use file')}." if held else ""
        names = ", ".join(title for key, (title, _) in CATEGORIES.items() if key in keys)
        if self._confirm("Clear selected cache?", f"{names}\n\nApproximately {format_storage_bytes(total)} "
                         "will be permanently removed. Future projects may need to download, transcribe, "
                         f"or analyze their sources again.{protection}",
                         "Clear Selected"):
            self._cleanup(lambda **options: self.service.clear_cache(snapshot, keys, **options), False)

    def _confirm_generated(self) -> None:
        snapshot = self.snapshot
        if snapshot is None or not snapshot.generated or self.thread:
            return
        existing = sum(Path(row["path"]).absolute() in snapshot.generated_files for row in snapshot.generated.values())
        estimated = sum(entry.size for entry in snapshot.generated_files.values())
        missing = len(snapshot.generated) - existing
        missing_note = f"Missing library records to remove: {missing:,}. " if missing else ""
        if self._confirm("Clear generated clips?", f"{_count(existing, 'verified video')} and eligible thumbnails "
                         f"({format_storage_bytes(estimated)}) will be moved to the Trash or Recycle Bin. "
                         "Disk space may remain in use until it is emptied.\n\n"
                         f"{missing_note}Protected clips, project history, "
                         "and transcript exports will be kept.", "Move to Trash"):
            self._cleanup(lambda **options: self.service.clear_generated(snapshot, **options), True)

    def _cleanup(self, operation, generated: bool) -> None:
        reason = self.prepare_cleanup(generated)
        self.result = self.generated_result if generated else self.cache_result
        self.result.show()
        if reason:
            self.result.setText(reason)
            self.refresh()
            return
        self.cleaning = True
        options = self.options()
        self.result.setText("Moving eligible files to Trash…" if generated else "Removing selected cache files…")
        self._start(lambda: operation(**options), self._show_result, "Storage cleanup")

    def _show_result(self, report: CleanupResult) -> None:
        state = "moved to Trash" if report.in_trash else "cleared"
        if report.files:
            parts = [f"{format_storage_bytes(report.bytes)} {state} from managed storage ({_count(report.files, 'file')})."]
        else:
            parts = ["No files were removed."]
        if report.in_trash:
            parts.append(f"Removed {_count(len(report.deleted_ids), 'library record')}.")
            if report.missing_records:
                parts.append(f"Includes {_count(report.missing_records, 'missing clip')}.")
        if report.skipped:
            parts.append(f"{report.skipped:,} skipped because they changed or are protected.")
        if report.failed:
            parts.append(f"{report.failed:,} could not be removed. Files may be locked or access may be restricted.")
        self.result.setText(" ".join(parts))
        self._cleanup_report = report

    def _start(self, operation, on_result, name: str) -> None:
        self.thread = thread = FunctionThread(operation, self, operation=name)
        thread.succeeded.connect(on_result)
        thread.failed.connect(self._failed)
        thread.finished.connect(self._finished)
        self._sync_actions()
        thread.start()

    @Slot(str)
    def _failed(self, _message: str) -> None:
        self.result.setText("Storage operation could not finish. Refresh usage to check the remaining files.")
        self.result.show()
        self.scan_time.setText("Usage unavailable")
        if self.cleaning:
            self._cleanup_report = CleanupResult(failed=1)
        else:
            self.snapshot = None

    @Slot()
    def _finished(self) -> None:
        self.thread.deleteLater()
        self.thread = None
        refresh = self.cleaning or self._refresh_pending
        self.cleaning = self._refresh_pending = False
        if self._cleanup_report is not None:
            report, self._cleanup_report = self._cleanup_report, None
            self.cleanup_finished.emit(report)
        if refresh:
            self.refresh()
        self._sync_actions()
        if not self.thread:
            self.idle.emit()
