from __future__ import annotations

import re
from dataclasses import asdict
import os
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QElapsedTimer, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QMessageBox, QProgressBar, QPushButton, QSizePolicy, QSpinBox, QVBoxLayout, QWidget,
)

from ..config import SettingsStore
from ..paths import CACHE_DIR
from ..performance import detect_acceleration_backends
from ..speech_engine import (
    MODELS, XXL_RELEASES, SpeechSettings, download_speech_model, find_executable, inspect_speech,
    install_standalone, model_cache_root,
)
from ..transcription import SpeechProgress
from .components import MetricGrid, StageProgressHeader, make_button, sync_button_icon
from .download_view import cancel_icon
from .style import configure_form_layout, configure_input
from .theme import SPACING


def _clock(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    hours, remaining = divmod(int(seconds), 3600)
    minutes, seconds = divmod(remaining, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes:02}:{seconds:02}"


class SpeechProgressView(QWidget):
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
            "Preparing transcription…",
            accessible_bar_name="Transcription progress",
            parent=self,
        )
        self.stage = self.progress_header.title_label
        self.engine = self.progress_header.subtitle_label
        self.bar = self.progress_header.bar
        self.percent = self.progress_header.percent_label

        self.cancel_button = make_button(
            "Cancel Transcription",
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

        res_label_text = "Apple Silicon Memory" if os.name != "nt" else "GPU / VRAM"
        self.metrics_grid = MetricGrid(
            (
                ("Audio through", "Audio processed"),
                ("Elapsed", "Elapsed"),
                ("Time left", "Time left"),
                ("Speed / RTF", "Speed / RTF"),
                ("GPU / VRAM", res_label_text),
            ),
            full_width_keys=("GPU / VRAM",),
            parent=self,
        )
        self.labels = self.metrics_grid.labels
        self.values = self.metrics_grid.values
        layout.addWidget(self.metrics_grid)

        self.clock = QElapsedTimer()
        self.elapsed = 0.0
        self.timer = QTimer(self, interval=500)
        self.timer.timeout.connect(self._tick)

    def apply_theme(self, _resolved: str = "") -> None:
        sync_button_icon(self.cancel_button, "x", "destructive", 14)

    def begin(self) -> None:
        self.stage.setText("Preparing audio…")
        self.progress_header.set_subtitle("")
        self.progress_header.set_indeterminate(True)
        self.percent.setText("—")
        self.metrics_grid.reset()
        self.cancel_button.setEnabled(True)
        self.elapsed = 0.0
        self.clock.start()
        self.timer.start()

    def update_transcription(self, progress: SpeechProgress) -> None:
        has_measurable = progress.processed is not None and bool(progress.duration) and progress.reliable_percentage
        if has_measurable and progress.duration:
            percent = min(100.0, 100.0 * float(progress.processed or 0.0) / float(progress.duration))
            self.stage.setText(
                f"{progress.stage} — Transcribed {int(round(progress.processed or 0))}s / {int(round(progress.duration))}s"
            )
            self.progress_header.set_indeterminate(False)
            self.percent.setText(f"{percent:.1f}%")
            self.bar.setValue(round(percent * 10))
        else:
            self.stage.setText(progress.stage)
            self.progress_header.set_indeterminate(bool(progress.indeterminate))
            if not progress.indeterminate:
                self.bar.setValue(0)
            self.percent.setText("—")

        sub_parts = [
            value for value in (progress.engine, progress.model, progress.device.upper(), progress.compute) if value
        ]
        if progress.fallback_reason:
            sub_parts.append(progress.fallback_reason)
        self.progress_header.set_subtitle(" · ".join(sub_parts))
        self.bar.setAccessibleDescription("Percentage unavailable" if self.percent.text() == "—" else self.percent.text())
        self.elapsed = progress.elapsed
        self.clock.restart()
        self._tick()

        self.metrics_grid.set_value("Audio through", f"{_clock(progress.processed)} / {_clock(progress.duration)}")
        if progress.eta is not None:
            self.metrics_grid.set_value("Time left", _clock(progress.eta))
        elif has_measurable and (progress.processed or 0.0) > 0:
            self.metrics_grid.set_value("Time left", "Estimating…")
        else:
            self.metrics_grid.set_value("Time left", "—")

        if progress.speed and progress.speed > 0:
            rtf = progress.rtf if progress.rtf is not None else (1.0 / progress.speed)
            self.metrics_grid.set_value("Speed / RTF", f"{progress.speed:.1f}× / {rtf:.2f}")
        else:
            self.metrics_grid.set_value("Speed / RTF", "—")

        apple = progress.apple_telemetry
        gpu = progress.gpu
        if apple is not None or progress.device == "mlx":
            self.metrics_grid.set_label("GPU / VRAM", "Apple Silicon Memory")
            if apple:
                parts: list[str] = []
                if "mlx_active_mib" in apple:
                    peak = f" (peak {apple['mlx_peak_mib']:.0f} MiB)" if "mlx_peak_mib" in apple else ""
                    parts.append(f"MLX {apple['mlx_active_mib']:.0f} MiB{peak}")
                if "mlx_cache_mib" in apple:
                    parts.append(f"Cache {apple['mlx_cache_mib']:.0f} MiB")
                if "app_mib" in apple:
                    parts.append(f"App {apple['app_mib']:.0f} MiB")
                if "unified_used_gb" in apple and "unified_total_gb" in apple:
                    parts.append(f"Unified {apple['unified_used_gb']:.1f}/{apple['unified_total_gb']:.0f} GB")
                if apple.get("memory_pressure"):
                    parts.append(f"Pressure: {apple['memory_pressure']}")
                if apple.get("thermal_state"):
                    parts.append(f"Thermal: {apple['thermal_state']}")
                self.metrics_grid.set_value("GPU / VRAM", " · ".join(parts) if parts else "N/A")
            else:
                self.metrics_grid.set_value("GPU / VRAM", "N/A")
        elif progress.device == "cpu":
            self.metrics_grid.set_label("GPU / VRAM", "CPU / RAM")
            cpu_parts: list[str] = []
            if progress.cpu_percent is not None:
                cpu_parts.append(f"CPU {progress.cpu_percent:.0f}%")
            if progress.ram_used_mib is not None and progress.ram_total_mib is not None:
                cpu_parts.append(f"RAM {progress.ram_used_mib / 1024:.1f}/{progress.ram_total_mib / 1024:.1f} GB")
            self.metrics_grid.set_value("GPU / VRAM", " · ".join(cpu_parts) if cpu_parts else "CPU inference active")
        else:
            self.metrics_grid.set_label("GPU / VRAM", "GPU / VRAM")
            if gpu:
                utilization = f"{gpu.utilization}% · " if gpu.utilization is not None else ""
                app_txt = (
                    f"App {gpu.app_used_mib:,} MiB"
                    if gpu.app_used_mib is not None
                    else ("App Active (WDDM)" if gpu.app_active else "App Idle")
                )
                self.metrics_grid.set_value(
                    "GPU / VRAM",
                    f"{utilization}System {gpu.used_mib:,}/{gpu.total_mib:,} MiB · {app_txt}",
                )
            else:
                self.metrics_grid.set_value("GPU / VRAM", "CUDA active (GPU telemetry unavailable)" if progress.device == "cuda" else "—")

    def _tick(self) -> None:
        self.metrics_grid.set_value("Elapsed", _clock(self.elapsed + self.clock.elapsed() / 1000))


class SpeechSettingsView(QWidget):
    def __init__(self, settings: SettingsStore, update_project: Callable[[], None],
                 start_task: Callable[[Callable, Callable], bool]) -> None:
        super().__init__()
        self.settings = settings
        self.update_project = update_project
        self.start_task = start_task
        current = settings.speech()
        form = configure_form_layout(QFormLayout(self))
        self.engine = configure_input(QComboBox())
        engines = [("Auto (Purfview CUDA preferred)", "auto"), ("Purfview Faster-Whisper-XXL", "purfview"),
                   ("Python Faster-Whisper", "python"), ("MLX Whisper (Apple Silicon)", "mlx")]
        for name, value in engines:
            self.engine.addItem(name, value)
        self.engine.setCurrentIndex(max(0, self.engine.findData(current.engine)))
        self.model = self._combo(MODELS, settings.data["whisper_model"])
        self.device = self._combo(("auto", "cuda", "cpu"), settings.data["whisper_device"])
        self.compute = self._combo(("auto", "float16", "int8_float16", "int8", "float32"), current.compute_type)
        self.batch = configure_input(QSpinBox())
        self.batch.setRange(0, 16)
        self.batch.setSpecialValueText("Auto")
        self.batch.setToolTip("Auto uses validated sequential inference. Manual batch sizes are capped by free VRAM.")
        self.batch.setValue(current.batch_size)
        self.language = configure_input(QLineEdit(current.language))
        self.language.setPlaceholderText("Auto when empty, or a manual code such as en or id")
        self.vad = QCheckBox("Filter non-speech with VAD")
        self.vad.setChecked(current.vad)
        self.words = QCheckBox("Generate word-level timestamps")
        self.words.setChecked(current.word_timestamps)
        self.fallback = QCheckBox("Allow CPU fallback")
        self.fallback.setChecked(current.cpu_fallback)
        self.srt = QCheckBox("Export transcript JSON and SRT beside the clips")
        self.srt.setChecked(current.export_srt)
        for name, widget in (("Engine", self.engine), ("Model", self.model), ("Device", self.device),
                             ("Compute type", self.compute), ("Batch size", self.batch), ("Language", self.language)):
            form.addRow(name, widget)
        self.exe_path = self._path(form, "Executable", current.executable, directory=False)
        self.model_path = self._path(form, "Model directory", current.model_directory, directory=True)
        detected = find_executable(current.executable)
        if detected:
            self.exe_path.setPlaceholderText(str(detected))
        for checkbox in (self.vad, self.words, self.fallback, self.srt):
            form.addRow(checkbox)
        actions = QGridLayout()
        actions.setHorizontalSpacing(10)
        actions.setVerticalSpacing(8)
        actions.setColumnStretch(0, 1)
        actions.setColumnStretch(1, 1)
        for index, (name, callback) in enumerate((
            ("Save Speech Settings", self.save), ("Test Engine", self.test),
            ("Download Model", self.download), ("Open Model Cache", self.open_model_cache),
            ("Get Standalone Engine", self.get_engine), ("Import Standalone Folder", self.import_engine),
            ("Open Transcript Cache", self.open_transcript_cache), ("Clear Transcript Cache", self.clear_cache),
        )):
            button = QPushButton(name, objectName="primary" if index == 0 else "")
            button.clicked.connect(callback)
            actions.addWidget(button, index // 2, index % 2)
        form.addRow(actions)
        default_status = (
            "Purfview detected. Test the engine to check CUDA and local models." if detected
            else ("MLX Whisper (Apple Silicon) and Python Faster-Whisper are available." if os.name != "nt"
                  else "Python Faster-Whisper is available. A separate Purfview installation is optional.")
        )
        self.status = QLabel(default_status)
        self.status.setWordWrap(True)
        self.status.setMinimumWidth(0)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow(self.status)

    @staticmethod
    def _combo(items: tuple[str, ...], current: str) -> QComboBox:
        field = configure_input(QComboBox())
        field.addItems(items)
        field.setCurrentText(current)
        return field

    def _path(self, layout: QFormLayout, label: str, value: str, *, directory: bool) -> QLineEdit:
        field = configure_input(QLineEdit(value))
        field.setAccessibleName(label)
        browse = QPushButton("Browse")

        def choose() -> None:
            exe_filter = "Windows executable (*.exe)" if os.name == "nt" else "All files (*)"
            path = (QFileDialog.getExistingDirectory(self, label, field.text()) if directory else
                    QFileDialog.getOpenFileName(self, label, field.text(), exe_filter)[0])
            if path:
                field.setText(path)

        browse.clicked.connect(choose)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(field, 1)
        row.addWidget(browse)
        layout.addRow(label, row)
        return field

    def _values(self) -> SpeechSettings:
        language = self.language.text().strip().lower()
        if language and re.fullmatch(r"[a-z]{2,3}", language) is None:
            raise ValueError("Enter a Whisper language code such as en or id, or leave Language empty for Auto.")
        return SpeechSettings(
            engine=self.engine.currentData(), compute_type=self.compute.currentText(), batch_size=self.batch.value(),
            language=language, vad=self.vad.isChecked(), word_timestamps=self.words.isChecked(),
            cpu_fallback=self.fallback.isChecked(), export_srt=self.srt.isChecked(),
            model_directory=self.model_path.text().strip(), executable=self.exe_path.text().strip(),
        )

    def save(self) -> None:
        try:
            values = self._values()
            self.settings.data.update(speech=asdict(values), whisper_model=self.model.currentText(),
                                      whisper_device=self.device.currentText())
            self.settings.save()
        except (OSError, ValueError) as error:
            self.status.setText(str(error))
            return
        self.update_project()
        detect_acceleration_backends.cache_clear()
        self.status.setText("Speech-to-Text settings saved.")

    def _start(self, work: Callable, done: Callable, label: str) -> None:
        if self.start_task(work, done):
            self.status.setText(label)

    def test(self) -> None:
        try:
            values = self._values()
        except ValueError as error:
            self.status.setText(str(error))
            return
        model = self.model.currentText()
        self._start(lambda: inspect_speech(values, model), self.status.setText, "Checking engine, models and GPU…")

    def download(self) -> None:
        try:
            values = self._values()
        except ValueError as error:
            self.status.setText(str(error))
            return
        model = self.model.currentText()
        self._start(lambda: download_speech_model(model, values),
                    lambda path: self.status.setText(f"{model} is ready at {path}"), f"Preparing {model} weights…")

    def get_engine(self) -> None:
        QDesktopServices.openUrl(QUrl(XXL_RELEASES))

    def import_engine(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Import the extracted standalone Purfview folder")
        if not folder:
            return
        source = Path(folder)

        def done(executable: Path) -> None:
            self.exe_path.setText(str(executable))
            if not self.model_path.text() and (source / "_models").is_dir():
                self.model_path.setText(str(source / "_models"))
            detect_acceleration_backends.cache_clear()
            self.status.setText("Standalone engine imported. Save Speech Settings to use it for projects.")

        self._start(lambda: install_standalone(source), done, "Importing standalone engine…")

    def open_model_cache(self) -> None:
        self._open(model_cache_root())

    def open_transcript_cache(self) -> None:
        self._open(CACHE_DIR / "transcripts")

    def clear_cache(self) -> None:
        answer = QMessageBox.question(
            self, "Clear Transcript Cache", "Remove reusable transcript cache files? Failed-project checkpoints and exports are kept.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        def clear() -> int:
            paths = [p for p in (CACHE_DIR / "transcripts").glob("*.json")
                     if re.fullmatch(r"[a-f0-9]{20}|[a-f0-9]{32}", p.stem)]
            for path in paths:
                path.unlink(missing_ok=True)
            return len(paths)

        self._start(clear, lambda count: self.status.setText(f"Removed {count} cached transcripts."), "Clearing cache…")

    def _open(self, path: Path) -> None:
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            self.status.setText(str(error))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))
