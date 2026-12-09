from __future__ import annotations

from math import ceil, isfinite
from time import monotonic

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from ..media import DownloadProgress
from .components import MetricGrid, StageProgressHeader, make_button, sync_button_icon
from .icons import lucide_icon
from .theme import SPACING, theme_manager


def format_bytes(value: int | float | None, *, rate: bool = False) -> str:
    if value is None:
        return "—"
    units = ("KB", "MB") if rate else ("KB", "MB", "GB")
    amount = value / 1000
    for unit in units[:-1]:
        if amount < 1000:
            break
        amount /= 1000
    else:
        unit = units[-1]
    return f"{amount:.2f} {unit}{'/s' if rate else ''}"


def format_time(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    minutes, seconds = divmod(ceil(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days} d {hours} hr"
    if hours:
        return f"{hours} hr {minutes} min"
    if minutes:
        return f"{minutes} min {seconds} sec"
    return f"{seconds} sec"


def cancel_icon() -> QIcon:
    return lucide_icon("x", theme_manager().tokens["semantic_danger_fg"], 14)


class DownloadView(QWidget):
    """Shared transfer progress and metrics panel built on StageProgressHeader + MetricGrid."""

    def __init__(self, *, embedded: bool = False) -> None:
        super().__init__(objectName="downloadView")
        self._embedded = embedded
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING["sm"])

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(SPACING["sm"])

        self.progress_header = StageProgressHeader(
            "Preparing download…",
            accessible_bar_name="Download progress",
            parent=self,
        )
        self.indicator = self.progress_header.indicator
        self.status = self.progress_header.title_label
        self.percent = self.progress_header.percent_label
        self.summary = self.progress_header.subtitle_label
        self.bar = self.progress_header.bar

        self.cancel_button = make_button(
            "Cancel Download",
            variant="destructive",
            icon_name="x",
            icon_size=14,
            parent=self,
        )
        self.cancel_button.setObjectName("cancelDownload")
        top_row.addWidget(self.progress_header, 1)
        top_row.addWidget(self.cancel_button, 0, Qt.AlignmentFlag.AlignTop)
        if self._embedded:
            self.cancel_button.hide()
        layout.addLayout(top_row)

        if self._embedded:
            specs = (
                ("size", "Downloaded / Total"),
                ("rate", "Transfer Speed"),
                ("eta", "Time Remaining"),
                ("elapsed", "Elapsed"),
            )
            key_order = ("size", "rate", "eta", "elapsed")
        else:
            specs = (
                ("rate", "Transfer Rate"),
                ("downloaded", "Downloaded Size"),
                ("total", "Total File Size"),
                ("eta", "Time Left"),
            )
            key_order = ("rate", "downloaded", "total", "eta")
        self.metrics_grid = MetricGrid(specs, parent=self)
        self.metrics = self.metrics_grid.grid
        self.metric_labels = [self.metrics_grid.labels[k] for k in key_order]
        self.metric_values = [self.metrics_grid.values[k] for k in key_order]
        layout.addWidget(self.metrics_grid)

        self.stale_timer = QTimer(self, interval=3000, singleShot=True)
        self.stale_timer.timeout.connect(self._show_stale)
        self.reset()

    def _show_stale(self) -> None:
        if self.snapshot and self.snapshot.stage == "transfer" and not self.snapshot.finished:
            self.status.setText(f"Downloading {self._stream or 'file'} · waiting for progress")

    def hideEvent(self, event) -> None:
        self.stale_timer.stop()
        super().hideEvent(event)

    def apply_theme(self, _resolved: str = "") -> None:
        sync_button_icon(self.cancel_button, "x", "destructive", 14)

    def set_elapsed(self, seconds: float | None) -> None:
        if not self._embedded:
            return
        if seconds is None or seconds < 0:
            self.metrics_grid.set_value("elapsed", "—")
            return
        total = max(0, int(seconds))
        hours, rem = divmod(total, 3600)
        minutes, secs = divmod(rem, 60)
        text = f"{hours}:{minutes:02d}:{secs:02d}" if hours > 0 else f"{minutes:02d}:{secs:02d}"
        self.metrics_grid.set_value("elapsed", text)

    def reset(self) -> None:
        self._stream = ""
        self.snapshot = None
        self.last_valid_update = None
        self.stale_timer.stop()
        self.status.setText("Preparing download…")
        self.cancel_button.setEnabled(True)
        self.percent.setText("—")
        self.progress_header.set_subtitle("" if self._embedded else "— downloaded")
        self.progress_header.set_indeterminate(False)
        self.bar.setAccessibleDescription("Waiting for download progress")
        self.bar.setValue(0)
        self.metrics_grid.reset()

    def update_transfer(self, progress: DownloadProgress) -> DownloadProgress:
        previous = self.snapshot
        fresh = (not previous or progress.attempt != previous.attempt or
                 (progress.stream and self._stream and progress.stream != self._stream) or
                 (previous.finished and not progress.finished and progress.stage == "transfer") or
                 (previous.stage == "finalizing" and progress.stage == "transfer"))
        if fresh:
            self.reset()
            previous = None
        self._stream = progress.stream or self._stream

        def valid(value):
            return type(value) in (float, int) and isfinite(value) and value >= 0

        def merge(field):
            value = getattr(progress, field)
            return value if valid(value) else getattr(previous, field, None)

        total_valid = valid(progress.total) and progress.total > 0
        if progress.stage == "transfer" and any(valid(getattr(progress, field)) for field in
               ("downloaded", "total", "bytes_per_second", "eta_seconds")):
            self.last_valid_update = monotonic()
            self.stale_timer.start()
        progress = DownloadProgress(
            merge("downloaded"), progress.total if total_valid else getattr(previous, "total", None),
            progress.estimated if total_valid else bool(previous and previous.estimated),
            merge("bytes_per_second"), merge("eta_seconds"), self._stream, progress.finished,
            progress.attempt, progress.stage,
        )
        if progress.stage == "preparing":
            self.snapshot = progress
            return progress
        if progress.stage == "finalizing":
            self.stale_timer.stop()
            self.status.setText("Merging or finalizing media…")
            self.percent.setText("—")
            self.progress_header.set_indeterminate(True)
            self.metrics_grid.set_value("rate", "—")
            self.metrics_grid.set_value("eta", "—")
            finalized = DownloadProgress(
                progress.downloaded, progress.total, progress.estimated,
                None, None, self._stream, False, progress.attempt, progress.stage,
            )
            self.snapshot = finalized
            return finalized
        self.snapshot = progress
        status_text = (
            f"{progress.stream.title() or 'File'} downloaded"
            if progress.finished
            else f"Downloading {progress.stream or 'file'}"
        )
        if self.status.text() != status_text:
            self.status.setText(status_text)

        downloaded = format_bytes(progress.downloaded)
        total = format_bytes(progress.total)
        if progress.estimated and progress.total is not None:
            total = f"≈ {total}"
        if self._embedded:
            self.progress_header.set_subtitle("")
        else:
            subtitle_text = (
                "— downloaded"
                if progress.downloaded is None
                else (f"{downloaded} of {total}" if progress.total else f"{downloaded} downloaded")
            )
            if self.summary.text() != subtitle_text:
                self.progress_header.set_subtitle(subtitle_text)

        percent = None
        if progress.finished:
            percent = 100.0
        elif progress.total and progress.downloaded is not None:
            ceiling = 99.9 if progress.estimated else 100
            percent = min(ceiling, 100 * progress.downloaded / progress.total)
        pct_text = f"{percent:.1f}%" if percent is not None else "—"
        if self.percent.text() != pct_text:
            self.percent.setText(pct_text)
        description = "Total size is unknown" if percent is None else f"{pct_text} downloaded"
        if progress.estimated:
            description += " (estimated)"
        if self.bar.accessibleDescription() != description:
            self.bar.setAccessibleDescription(description)

        self.progress_header.set_indeterminate(percent is None)
        target = round(percent * 10) if percent is not None else 0
        if percent is not None and self.bar.value() != target:
            self.bar.setValue(target)

        self.metrics_grid.set_value("rate", format_bytes(progress.bytes_per_second, rate=True))
        if self._embedded:
            if progress.downloaded is None:
                size_text = "—"
            elif progress.total:
                size_text = f"{downloaded} / {total}"
            else:
                size_text = downloaded
            self.metrics_grid.set_value("size", size_text)
        else:
            self.metrics_grid.set_value("downloaded", downloaded)
            self.metrics_grid.set_value("total", total)
        self.metrics_grid.set_value("eta", format_time(0 if progress.finished else progress.eta_seconds))
        return progress
