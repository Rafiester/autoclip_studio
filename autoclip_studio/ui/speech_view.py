from __future__ import annotations

import os
import platform
import re
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QElapsedTimer, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton, QSizePolicy,
    QSpinBox, QVBoxLayout, QWidget,
)

from ..config import SettingsStore
from ..paths import CACHE_DIR
from ..performance import detect_acceleration_backends
from ..speech_engine import (
    MODELS, XXL_RELEASES, SpeechSettings, download_speech_model, find_executable, find_model,
    gpu_info, inspect_purfview, inspect_speech, install_standalone, mlx_whisper_available,
    model_cache_root, python_cuda, subtitle_edit_engine,
)
from ..transcription import SpeechProgress
from .components import MetricGrid, StageProgressHeader, make_button, sync_button_icon
from .download_view import cancel_icon
from .dropdown import configure_rich_combo, set_combo_item_meta
from .icons import lucide_icon
from .motion import AnimatedHoverButton, AnimatedProfileCard, animate_collapsible
from .style import FlowLayout, configure_form_layout, configure_input
from .theme import SPACING, theme_manager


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


_MODEL_LABELS = {
    "tiny": "Tiny",
    "base": "Base",
    "small": "Small",
    "small-q4": "Small Q4",
    "medium": "Medium",
    "large-v2": "Large V2",
    "large-v3": "Large V3",
    "large-v3-turbo": "Large V3 Turbo",
    "large-v3-turbo-q4": "Large V3 Turbo Q4",
}

TRANSCRIPTION_PROFILES: tuple[tuple[str, str, str, str], ...] = (
    ("fast", "Fast", "Prioritizes speed & low memory", "small"),
    ("balanced", "Balanced", "Best speed-to-accuracy ratio", "large-v3-turbo"),
    ("high_quality", "High Quality", "Maximum speech accuracy", "large-v3"),
)

_LANGUAGE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("Auto-detect (Recommended)", ""),
    ("English (en)", "en"),
    ("Indonesian (id)", "id"),
    ("Spanish (es)", "es"),
    ("French (fr)", "fr"),
    ("German (de)", "de"),
    ("Japanese (ja)", "ja"),
    ("Korean (ko)", "ko"),
    ("Chinese (zh)", "zh"),
    ("Portuguese (pt)", "pt"),
    ("Arabic (ar)", "ar"),
    ("Hindi (hi)", "hi"),
    ("Italian (it)", "it"),
    ("Russian (ru)", "ru"),
    ("Dutch (nl)", "nl"),
    ("Turkish (tr)", "tr"),
    ("Vietnamese (vi)", "vi"),
    ("Thai (th)", "th"),
)


def _format_bytes(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 ** 2:
        return f"{num_bytes / 1024:.1f} KB"
    if num_bytes < 1024 ** 3:
        return f"{num_bytes / (1024 ** 2):.1f} MB"
    return f"{num_bytes / (1024 ** 3):.2f} GB"


def _detect_hardware_status(current: SpeechSettings) -> dict[str, object]:
    """Gather actual hardware, acceleration, and engine readiness without fabricating capabilities."""
    gpu = gpu_info()
    is_macos = sys.platform == "darwin"
    executable = find_executable(current.executable)
    purfview_info = None
    if executable is not None:
        try:
            purfview_info = inspect_purfview(executable)
        except Exception:
            purfview_info = None

    py_cuda = False if is_macos else python_cuda()
    mlx_ok = mlx_whisper_available() if is_macos else False
    purfview_cuda = bool(purfview_info and purfview_info.cuda)
    cuda_ok = purfview_cuda or py_cuda

    if is_macos:
        machine = platform.machine() or "Apple Silicon"
        processor = f"Apple Silicon ({machine})" if "arm" in machine.lower() else (platform.processor() or machine)
        acceleration = "MLX (Apple Silicon) · CPU" if mlx_ok else "CPU only"
        if current.engine in {"auto", "mlx"} and mlx_ok:
            engine_label = "MLX Whisper (Apple Silicon)"
        else:
            engine_label = "Python Faster-Whisper"
    else:
        if gpu is not None:
            processor = f"{gpu.name} ({gpu.total_mib / 1024:.1f} GB VRAM)"
        else:
            processor = platform.processor() or platform.machine() or "CPU"
        acceleration = "CUDA (NVIDIA GPU) · CPU" if cuda_ok else "CPU only"
        if executable is not None and current.engine in {"auto", "purfview"}:
            ver = f" {purfview_info.version}" if purfview_info and purfview_info.version else ""
            engine_label = f"Purfview Faster-Whisper-XXL{ver}"
        else:
            engine_label = "Python Faster-Whisper"

    if current.engine == "purfview" and executable is None:
        status_text, status_tone = "Purfview not found", "warning"
    elif current.engine == "mlx" and not mlx_ok:
        status_text, status_tone = "MLX unavailable", "warning"
    elif is_macos and mlx_ok:
        status_text, status_tone = "MLX Ready", "success"
    elif not is_macos and cuda_ok:
        status_text, status_tone = "CUDA Ready", "success"
    else:
        status_text, status_tone = "CPU Ready", "muted"

    if is_macos:
        recommended_profile = "balanced" if mlx_ok else "fast"
    elif gpu is not None and cuda_ok:
        recommended_profile = "balanced" if gpu.total_mib >= 3500 else "fast"
    else:
        recommended_profile = "fast"

    word_ts_supported = True
    if purfview_info is not None and current.engine in {"auto", "purfview"} and purfview_info.flags:
        word_ts_supported = "--word_timestamps" in purfview_info.flags

    return {
        "processor": processor,
        "acceleration": acceleration,
        "engine": engine_label,
        "status_text": status_text,
        "status_tone": status_tone,
        "recommended_profile": recommended_profile,
        "cuda_ok": cuda_ok,
        "mlx_ok": mlx_ok,
        "executable": executable,
        "word_ts_supported": word_ts_supported,
        "gpu": gpu,
    }


class _LanguageComboBox(QComboBox):
    """Human-readable language selector preserving .text() / .setText() compatibility."""

    def __init__(self, initial_code: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setEditable(True)
        for label, code in _LANGUAGE_OPTIONS:
            self.addItem(label, code)
        self.setText(initial_code)
        if self.lineEdit() is not None:
            self.lineEdit().setPlaceholderText("Auto-detect, or enter a 2-3 letter code (e.g. en, id)")

    def setText(self, value: str) -> None:
        clean = (value or "").strip().lower()
        idx = self.findData(clean)
        if idx >= 0:
            self.setCurrentIndex(idx)
        else:
            self.setCurrentText(clean)

    def text(self) -> str:
        idx = self.currentIndex()
        current_text = self.currentText().strip()
        if idx >= 0 and self.itemText(idx) == current_text:
            return str(self.itemData(idx) or "")
        match = re.search(r"\(([a-z]{2,3})\)$", current_text.lower())
        if match:
            return match.group(1)
        if current_text.lower().startswith("auto"):
            return ""
        return current_text


class SpeechSettingsView(QWidget):
    def __init__(self, settings: SettingsStore, update_project: Callable[[], None],
                 start_task: Callable[[Callable, Callable], bool]) -> None:
        super().__init__()
        self.settings = settings
        self.update_project = update_project
        self.start_task = start_task
        self._hydrating = True
        current = settings.speech()
        hw = _detect_hardware_status(current)
        self._hw_status = hw

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)

        # 1. Compact Hardware & Engine Status Card
        hw_card = QFrame(objectName="card")
        hw_lay = QVBoxLayout(hw_card)
        hw_lay.setContentsMargins(16, 14, 16, 14)
        hw_lay.setSpacing(10)

        hw_header = QHBoxLayout()
        hw_header.setSpacing(8)
        hw_title = QLabel("Hardware & Engine Status", objectName="cardTitle")
        hw_header.addWidget(hw_title, 1)
        tone_name = {
            "success": "speechBadgeSuccess",
            "warning": "speechBadgeWarning",
        }.get(str(hw["status_tone"]), "speechBadgeMuted")
        self.hw_badge = QLabel(str(hw["status_text"]), objectName=tone_name)
        hw_header.addWidget(self.hw_badge)
        hw_lay.addLayout(hw_header)

        hw_grid = QGridLayout()
        hw_grid.setHorizontalSpacing(16)
        hw_grid.setVerticalSpacing(6)
        hw_grid.setColumnStretch(0, 1)
        hw_grid.setColumnStretch(1, 1)
        self._hw_processor_val = self._status_kv(hw_grid, 0, 0, "Processor / GPU", str(hw["processor"]))
        self._hw_accel_val = self._status_kv(hw_grid, 0, 1, "Acceleration", str(hw["acceleration"]))
        self._hw_engine_val = self._status_kv(hw_grid, 1, 0, "Detected Engine", str(hw["engine"]))
        hw_lay.addLayout(hw_grid)
        root.addWidget(hw_card)

        # 2. Transcription Profiles
        prof_card = QFrame(objectName="card")
        prof_lay = QVBoxLayout(prof_card)
        prof_lay.setContentsMargins(16, 14, 16, 14)
        prof_lay.setSpacing(10)

        prof_header = QHBoxLayout()
        prof_header.setSpacing(8)
        prof_title_col = QVBoxLayout()
        prof_title_col.setSpacing(2)
        prof_title_col.addWidget(QLabel("Transcription Profile", objectName="cardTitle"))
        prof_sub = QLabel(
            "Choose a preset tuned for your workflow. Selecting a profile updates model and automatic hardware defaults.",
            objectName="muted",
        )
        prof_sub.setWordWrap(True)
        prof_title_col.addWidget(prof_sub)
        prof_header.addLayout(prof_title_col, 1)

        self.custom_profile_badge = QLabel("Custom Configuration", objectName="speechBadgeWarning")
        self.custom_profile_badge.setVisible(False)
        prof_header.addWidget(self.custom_profile_badge, 0, Qt.AlignmentFlag.AlignTop)
        prof_lay.addLayout(prof_header)

        prof_row = QHBoxLayout()
        prof_row.setSpacing(10)
        self._profile_group = QButtonGroup(self)
        self._profile_group.setExclusive(False)
        self.profile_buttons: dict[str, QPushButton] = {}
        recommended_key = str(hw["recommended_profile"])
        for key, title, desc, model_id in TRANSCRIPTION_PROFILES:
            card_btn = self._build_profile_card(
                key=key,
                title=title,
                description=desc,
                model_label=_MODEL_LABELS.get(model_id, model_id),
                recommended=(key == recommended_key),
            )
            card_btn.clicked.connect(lambda _c=False, k=key: self._apply_profile(k))
            self._profile_group.addButton(card_btn)
            self.profile_buttons[key] = card_btn
            prof_row.addWidget(card_btn, 1)
        prof_lay.addLayout(prof_row)
        root.addWidget(prof_card)

        # 3. Default Creator Preferences (Language, Export, Built-in Speech Optimization)
        prefs_card = QFrame(objectName="card")
        prefs_lay = QVBoxLayout(prefs_card)
        prefs_lay.setContentsMargins(16, 14, 16, 14)
        prefs_lay.setSpacing(10)
        prefs_lay.addWidget(QLabel("Preferences", objectName="cardTitle"))

        prefs_form = configure_form_layout(QFormLayout())
        self.language = configure_input(_LanguageComboBox(current.language))
        self.language.setToolTip("Spoken language in your source video. Auto-detect works well for most videos.")
        prefs_form.addRow("Spoken language", self.language)

        self.srt = QCheckBox("Export transcript JSON and SRT beside the clips")
        self.srt.setChecked(current.export_srt)
        self.srt.setToolTip("Save .json and .srt transcript files alongside exported video clips.")
        prefs_form.addRow("Export transcript", self.srt)
        prefs_lay.addLayout(prefs_form)

        self.optimization_summary = QLabel("", objectName="muted")
        self.optimization_summary.setWordWrap(True)
        prefs_lay.addWidget(self.optimization_summary)
        root.addWidget(prefs_card)

        # 4. Collapsible Advanced Settings (collapsed by default)
        self.advanced_toggle, self.advanced_body = self._build_collapsible("Advanced Settings", icon_name="sliders-horizontal")
        adv_lay = QVBoxLayout(self.advanced_body)
        adv_lay.setContentsMargins(16, 14, 16, 14)
        adv_lay.setSpacing(10)

        self.advanced_hint = QLabel("", objectName="muted")
        self.advanced_hint.setWordWrap(True)
        adv_lay.addWidget(self.advanced_hint)

        adv_form = configure_form_layout(QFormLayout())
        self._adv_form = adv_form

        self.engine = configure_rich_combo(configure_input(QComboBox()))
        engines: list[tuple[str, str, str, bool]] = [
            ("Auto (Recommended)", "auto", "Selects the fastest verified backend for your hardware", True),
        ]
        if sys.platform != "darwin" or current.engine == "purfview":
            engines.append(("Purfview Faster-Whisper-XXL", "purfview", "Standalone CUDA-accelerated Windows engine", False))
        engines.append(("Python Faster-Whisper", "python", "Built-in CTranslate2 speech engine", False))
        if sys.platform == "darwin" or current.engine == "mlx":
            engines.append(("MLX Whisper (Apple Silicon)", "mlx", "Apple Silicon unified-memory Metal inference", False))
        for idx_e, (name, value, desc, rec) in enumerate(engines):
            self.engine.addItem(name, value)
            set_combo_item_meta(self.engine, idx_e, description=desc, recommended=rec, icon_name="cpu")
        self.engine.setCurrentIndex(max(0, self.engine.findData(current.engine)))
        self.engine.setToolTip(
            "Auto chooses the fastest verified engine (Purfview CUDA on Windows, MLX on Apple Silicon, or Python Faster-Whisper)."
        )

        self.model = configure_rich_combo(self._combo(MODELS, settings.data["whisper_model"]))
        _model_descs = {
            "tiny": ("zap", "Fastest, lowest accuracy"),
            "base": ("zap", "Very fast draft transcription"),
            "small": ("zap", "Fast · Good balance for clean audio"),
            "small-q4": ("zap", "Quantized Small · Minimal memory"),
            "medium": ("scale", "Balanced mid-size model"),
            "large-v2": ("audio-lines", "High accuracy · Older Large release"),
            "large-v3": ("audio-lines", "Highest accuracy · More VRAM/RAM"),
            "large-v3-turbo": ("scale", "Fast + High accuracy (Recommended)"),
            "large-v3-turbo-q4": ("scale", "Quantized Turbo · Compact memory"),
        }
        for idx_m, m_name in enumerate(MODELS):
            ico_m, desc_m = _model_descs.get(m_name, ("audio-lines", ""))
            set_combo_item_meta(self.model, idx_m, description=desc_m, recommended=(m_name == "large-v3-turbo"), icon_name=ico_m)
        self.model.setToolTip("Whisper model size. Larger models improve accuracy but require more memory and time.")

        devices = ("auto", "cpu") if sys.platform == "darwin" else ("auto", "cuda", "cpu")
        cur_dev = settings.data["whisper_device"]
        if sys.platform == "darwin" and cur_dev == "cuda":
            cur_dev = "auto"
        self.device = configure_rich_combo(self._combo(devices, cur_dev))
        _dev_descs = {
            "auto": ("cpu", "Automatically use GPU/MLX when available", True),
            "cuda": ("cpu", "NVIDIA GPU acceleration", False),
            "cpu": ("cpu", "Processor-based transcription", False),
        }
        for idx_d, d_name in enumerate(devices):
            ico_d, desc_d, rec_d = _dev_descs.get(d_name, ("cpu", "", False))
            set_combo_item_meta(self.device, idx_d, description=desc_d, recommended=rec_d, icon_name=ico_d)
        self.device.setToolTip(
            "CUDA: NVIDIA GPU acceleration · MLX: Apple Silicon optimized computation · CPU: processor-based transcription."
        )

        computes = ("auto", "float16", "int8_float16", "int8", "float32")
        self.compute = configure_rich_combo(self._combo(computes, current.compute_type))
        _comp_descs = {
            "auto": ("Automatic precision for your device", True),
            "float16": ("16-bit floating-point GPU computation", False),
            "int8_float16": ("Quantized weights with FP16 compute", False),
            "int8": ("Quantized representation for reduced memory", False),
            "float32": ("Full 32-bit precision (slowest)", False),
        }
        for idx_c, c_name in enumerate(computes):
            desc_c, rec_c = _comp_descs.get(c_name, ("", False))
            set_combo_item_meta(self.compute, idx_c, description=desc_c, recommended=rec_c, icon_name="sliders-horizontal")
        self.compute.setToolTip(
            "FP16: 16-bit floating-point computation · INT8: quantized model representation for reduced memory usage · "
            "INT8 + FP16: quantized weights combined with FP16 computation."
        )

        self.batch = configure_input(QSpinBox())
        self.batch.setRange(0, 16)
        self.batch.setSpecialValueText("Auto")
        self.batch.setToolTip(
            "Batch size: number of audio chunks processed together. Auto uses validated sequential or safe VRAM limits."
        )
        self.batch.setValue(current.batch_size)

        self.fallback = QCheckBox("Allow CPU fallback")
        self.fallback.setChecked(current.cpu_fallback)
        self.fallback.setToolTip("CPU fallback: continue using CPU when GPU processing fails.")

        self.vad = QCheckBox("Filter non-speech with VAD")
        self.vad.setChecked(current.vad)
        self.vad.setToolTip("VAD: speech detection and non-speech filtering to prevent silence hallucinations.")

        self.words = QCheckBox("Generate word-level timestamps")
        self.words.setChecked(current.word_timestamps)
        self.words.setToolTip("Enable word-level timing for animated captions where supported by the engine.")

        for name, widget in (
            ("Engine", self.engine),
            ("Model", self.model),
            ("Processing device", self.device),
            ("Compute precision", self.compute),
            ("Batch size", self.batch),
        ):
            adv_form.addRow(name, widget)
        for checkbox in (self.fallback, self.vad, self.words):
            adv_form.addRow(checkbox)
        adv_lay.addLayout(adv_form)

        root.addWidget(self.advanced_toggle)
        root.addWidget(self.advanced_body)

        # 5. Collapsible Models & Storage (collapsed by default)
        self.storage_toggle, self.storage_body = self._build_collapsible("Models && Storage", icon_name="hard-drive")
        st_lay = QVBoxLayout(self.storage_body)
        st_lay.setContentsMargins(16, 14, 16, 14)
        st_lay.setSpacing(14)

        # 5a. Manage Whisper Models
        st_lay.addWidget(QLabel("Manage Whisper Models", objectName="cardTitle"))
        self.model_availability_label = QLabel("", objectName="muted")
        self.model_availability_label.setWordWrap(True)
        st_lay.addWidget(self.model_availability_label)
        t_icons = theme_manager().tokens
        model_btns = FlowLayout(spacing=8)
        self.download_btn = AnimatedHoverButton("Download Selected Model", objectName="subtle", accent_color=t_icons["brand_primary"])
        self.download_btn.setIcon(lucide_icon("download", t_icons["text_secondary"], 15))
        self.download_btn.clicked.connect(self.download)
        self.open_models_btn = AnimatedHoverButton("Open Model Cache", objectName="subtle", accent_color=t_icons["brand_primary"])
        self.open_models_btn.setIcon(lucide_icon("folder-open", t_icons["text_secondary"], 15))
        self.open_models_btn.clicked.connect(self.open_model_cache)
        model_btns.addWidget(self.download_btn)
        model_btns.addWidget(self.open_models_btn)
        st_lay.addLayout(model_btns)

        # 5b. Engine Installation
        self._engine_install_group = QWidget()
        self._engine_install_group.setStyleSheet("background: transparent;")
        eng_lay = QVBoxLayout(self._engine_install_group)
        eng_lay.setContentsMargins(0, 0, 0, 0)
        eng_lay.setSpacing(8)
        eng_lay.addWidget(QFrame(objectName="divider"))
        eng_lay.addWidget(QLabel("Engine Installation", objectName="cardTitle"))
        self.engine_detect_label = QLabel("", objectName="muted")
        self.engine_detect_label.setWordWrap(True)
        eng_lay.addWidget(self.engine_detect_label)
        eng_form = configure_form_layout(QFormLayout())
        self.exe_path = self._path(eng_form, "Executable", current.executable, directory=False)
        self.model_path = self._path(eng_form, "Model directory", current.model_directory, directory=True)
        detected = hw["executable"]
        if detected:
            self.exe_path.setPlaceholderText(str(detected))
        eng_lay.addLayout(eng_form)
        eng_btns = FlowLayout(spacing=8)
        self.get_engine_btn = AnimatedHoverButton("Get Standalone Engine", objectName="subtle", accent_color=t_icons["brand_primary"])
        self.get_engine_btn.setIcon(lucide_icon("external-link", t_icons["text_secondary"], 15))
        self.get_engine_btn.clicked.connect(self.get_engine)
        self.import_engine_btn = AnimatedHoverButton("Import Standalone Folder", objectName="subtle", accent_color=t_icons["brand_primary"])
        self.import_engine_btn.setIcon(lucide_icon("folder-open", t_icons["text_secondary"], 15))
        self.import_engine_btn.clicked.connect(self.import_engine)
        eng_btns.addWidget(self.get_engine_btn)
        eng_btns.addWidget(self.import_engine_btn)
        eng_lay.addLayout(eng_btns)
        # Purfview standalone controls are Windows-oriented; hide on macOS unless user already has a path set
        if sys.platform == "darwin" and not current.executable and not current.model_directory:
            self._engine_install_group.setVisible(False)
        st_lay.addWidget(self._engine_install_group)

        # 5c. Cache Management
        st_lay.addWidget(QFrame(objectName="divider"))
        st_lay.addWidget(QLabel("Cache Management", objectName="cardTitle"))
        self.cache_size_label = QLabel("", objectName="muted")
        self.cache_size_label.setWordWrap(True)
        st_lay.addWidget(self.cache_size_label)
        cache_btns = FlowLayout(spacing=8)
        self.open_cache_btn = AnimatedHoverButton("Open Transcript Cache", objectName="subtle", accent_color=t_icons["brand_primary"])
        self.open_cache_btn.setIcon(lucide_icon("database", t_icons["text_secondary"], 15))
        self.open_cache_btn.clicked.connect(self.open_transcript_cache)
        self.clear_cache_btn = AnimatedHoverButton("Clear Transcript Cache", objectName="subtle", accent_color=t_icons["brand_primary"])
        self.clear_cache_btn.setIcon(lucide_icon("trash-2", t_icons["text_secondary"], 15))
        self.clear_cache_btn.clicked.connect(self.clear_cache)
        cache_btns.addWidget(self.open_cache_btn)
        cache_btns.addWidget(self.clear_cache_btn)
        st_lay.addLayout(cache_btns)

        root.addWidget(self.storage_toggle)
        root.addWidget(self.storage_body)

        # 6. Inline status banner
        default_status = (
            "Purfview detected. Use Test Engine below to verify CUDA and local models." if detected
            else ("MLX Whisper (Apple Silicon) and Python Faster-Whisper are available." if os.name != "nt"
                  else "Python Faster-Whisper is ready. Use Test Engine to inspect hardware and cached models.")
        )
        self.status = QLabel(default_status, objectName="muted")
        self.status.setWordWrap(True)
        self.status.setMinimumWidth(0)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.status)

        # Wire live sync for profile detection, incompatible option hiding & optimization summary
        self.engine.currentIndexChanged.connect(self._on_manual_control_changed)
        self.model.currentIndexChanged.connect(self._on_manual_control_changed)
        self.device.currentIndexChanged.connect(self._on_manual_control_changed)
        self.compute.currentIndexChanged.connect(self._on_manual_control_changed)
        self.batch.valueChanged.connect(self._on_manual_control_changed)
        self.fallback.toggled.connect(self._on_manual_control_changed)
        self.vad.toggled.connect(self._on_manual_control_changed)
        self.words.toggled.connect(self._on_manual_control_changed)

        self._hydrating = False
        self._sync_profile_selection()
        self._sync_dynamic_visibility()
        self._refresh_storage_summary()

    @staticmethod
    def _status_kv(grid: QGridLayout, row: int, col: int, label: str, value: str) -> QLabel:
        box = QVBoxLayout()
        box.setSpacing(2)
        k_lbl = QLabel(label, objectName="muted")
        v_lbl = QLabel(value)
        v_lbl.setWordWrap(True)
        box.addWidget(k_lbl)
        box.addWidget(v_lbl)
        grid.addLayout(box, row, col)
        return v_lbl

    @staticmethod
    def _build_profile_card(*, key: str, title: str, description: str, model_label: str, recommended: bool) -> QPushButton:
        t = theme_manager().tokens
        icon_map = {"fast": "zap", "balanced": "scale", "high_quality": "audio-lines"}
        icon_name = icon_map.get(key, "zap")

        btn = AnimatedProfileCard(accent_color=t["brand_primary"])
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setProperty("profileKey", key)
        btn.setProperty("profileIconName", icon_name)
        btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        lay = QVBoxLayout(btn)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(6)

        head_row = QHBoxLayout()
        head_row.setContentsMargins(0, 0, 0, 0)
        head_row.setSpacing(6)
        ico_lbl = QLabel()
        ico_lbl.setObjectName("profileCardIcon")
        ico_lbl.setPixmap(lucide_icon(icon_name, t["text_secondary"], 16).pixmap(16, 16))
        head_row.addWidget(ico_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        t_lbl = QLabel(title, objectName="cardTitle")
        t_lbl.setWordWrap(True)
        t_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        head_row.addWidget(t_lbl, 1)
        lay.addLayout(head_row)

        if recommended:
            rec = QLabel("Recommended", objectName="speechBadgeAccent")
            rec.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            rec.setMinimumWidth(rec.sizeHint().width() + 8)
            lay.addWidget(rec, 0, Qt.AlignmentFlag.AlignLeft)

        d_lbl = QLabel(description, objectName="muted")
        d_lbl.setWordWrap(True)
        d_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lay.addWidget(d_lbl)

        lay.addStretch(1)

        m_lbl = QLabel(f"Model: {model_label}", objectName="speechBadgeMuted")
        m_lbl.setWordWrap(True)
        m_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lay.addWidget(m_lbl)
        return btn

    def _build_collapsible(self, title: str, *, icon_name: str = "") -> tuple[QPushButton, QFrame]:
        t = theme_manager().tokens
        toggle = QPushButton(title, objectName="collapsibleHeader")
        toggle.setCheckable(True)
        toggle.setChecked(False)
        toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        toggle.setIcon(lucide_icon("chevron-right", t["text_secondary"], 16))

        body = QFrame(objectName="collapsibleBody")
        body.setVisible(False)

        def on_toggled(checked: bool) -> None:
            tokens = theme_manager().tokens
            toggle.setIcon(lucide_icon("chevron-down" if checked else "chevron-right", tokens["text_secondary"], 16))
            animate_collapsible(body, checked)
            if checked and toggle is self.storage_toggle:
                self._refresh_storage_summary()

        toggle.toggled.connect(on_toggled)
        return toggle, body

    def _apply_profile(self, profile_key: str) -> None:
        mapping = {k: m for k, _t, _d, m in TRANSCRIPTION_PROFILES}
        model_id = mapping.get(profile_key)
        if not model_id:
            return
        self._hydrating = True
        try:
            self.model.setCurrentText(model_id)
            idx_eng = self.engine.findData("auto")
            if idx_eng >= 0:
                self.engine.setCurrentIndex(idx_eng)
            self.device.setCurrentText("auto")
            self.compute.setCurrentText("auto")
            self.batch.setValue(0)
            self.vad.setChecked(True)
            self.words.setChecked(True)
            self.fallback.setChecked(True)
        finally:
            self._hydrating = False
        self._sync_profile_selection()
        self._sync_dynamic_visibility()
        self._refresh_storage_summary()
        label = _MODEL_LABELS.get(model_id, model_id)
        self.status.setText(
            f"Selected {profile_key.replace('_', ' ').title()} profile ({label} · Auto engine & device). "
            "Click Save Changes to apply."
        )

    def _detect_active_profile(self) -> str:
        is_preset_defaults = (
            self.engine.currentData() == "auto"
            and self.device.currentText() == "auto"
            and self.compute.currentText() == "auto"
            and self.batch.value() == 0
            and self.vad.isChecked()
            and self.words.isChecked()
            and self.fallback.isChecked()
        )
        if not is_preset_defaults:
            return "custom"
        cur_model = self.model.currentText()
        for key, _t, _d, model_id in TRANSCRIPTION_PROFILES:
            if cur_model == model_id:
                return key
        return "custom"

    def _sync_profile_selection(self) -> None:
        active = self._detect_active_profile()
        t = theme_manager().tokens
        for key, btn in self.profile_buttons.items():
            is_active = key == active
            btn.setChecked(is_active)
            ico_lbl = btn.findChild(QLabel, "profileCardIcon")
            icon_name = str(btn.property("profileIconName") or "zap")
            if ico_lbl is not None:
                ico_lbl.setPixmap(
                    lucide_icon(icon_name, t["brand_primary"] if is_active else t["text_secondary"], 16).pixmap(16, 16)
                )
        self.custom_profile_badge.setVisible(active == "custom")
        if active == "custom":
            self.custom_profile_badge.setText(f"Custom · {_MODEL_LABELS.get(self.model.currentText(), self.model.currentText())}")

    def _sync_dynamic_visibility(self) -> None:
        eng = str(self.engine.currentData() or "auto")
        is_mlx = sys.platform == "darwin" and eng in {"auto", "mlx"} and bool(self._hw_status.get("mlx_ok"))
        self._adv_form.setRowVisible(self.compute, not is_mlx)
        self._adv_form.setRowVisible(self.batch, not is_mlx)

        vad_state = "Active" if self.vad.isChecked() else "Disabled in Advanced"
        if not self._hw_status.get("word_ts_supported", True):
            word_state = "Unavailable on active Purfview build"
        elif self.words.isChecked():
            word_state = "Active (supported)"
        else:
            word_state = "Disabled in Advanced"
        self.optimization_summary.setText(
            f"Built-in Speech Optimization: Voice Activity Detection (VAD): {vad_state}  ·  "
            f"Word-level timestamps: {word_state}"
        )

        if is_mlx:
            self.advanced_hint.setText(
                "Apple Silicon MLX handles compute precision and batching automatically."
            )
        elif self._hw_status.get("cuda_ok"):
            self.advanced_hint.setText(
                "Hardware recommendation: Auto uses CUDA with automatic FP16/INT8 selection for your NVIDIA GPU."
            )
        else:
            self.advanced_hint.setText(
                "Hardware recommendation: No CUDA/MLX GPU detected — Auto uses CPU with INT8 efficiency."
            )

    def _on_manual_control_changed(self, *_args: object) -> None:
        if self._hydrating:
            return
        self._sync_profile_selection()
        self._sync_dynamic_visibility()
        self._refresh_storage_summary()

    def _refresh_storage_summary(self) -> None:
        try:
            values = self._values()
        except ValueError:
            values = self.settings.speech()
        exe = find_executable(values.executable)
        sel_model = self.model.currentText()
        sel_path = find_model(sel_model, values, exe)
        other_settings = values
        if values.model_directory and (Path(values.model_directory).expanduser()).is_dir():
            from dataclasses import replace as _replace
            other_settings = _replace(values, model_directory="")
        installed = [m for m in MODELS if (sel_path if m == sel_model else find_model(m, other_settings, exe))]
        sel_state = "Installed" if sel_path else "Not downloaded"
        installed_txt = ", ".join(installed) if installed else "None detected locally"
        self.model_availability_label.setText(
            f"Selected model ({_MODEL_LABELS.get(sel_model, sel_model)}): {sel_state}  ·  Local models: {installed_txt}"
        )

        if exe is not None:
            sub = subtitle_edit_engine()
            if sub and sub == exe:
                self.engine_detect_label.setText("Detected: Purfview Faster-Whisper-XXL (via existing Subtitle Edit installation)")
            else:
                self.engine_detect_label.setText(f"Detected: Purfview Faster-Whisper-XXL ({exe.name})")
        else:
            self.engine_detect_label.setText("Purfview Faster-Whisper-XXL not detected (optional on Windows; Python Faster-Whisper is built-in).")

        cache_dir = CACHE_DIR / "transcripts"
        try:
            if cache_dir.is_dir():
                files = [p for p in cache_dir.glob("*.json") if re.fullmatch(r"[a-f0-9]{20}|[a-f0-9]{32}", p.stem)]
                total_bytes = sum(p.stat().st_size for p in files)
                self.cache_size_label.setText(f"Cached transcripts: {len(files)} files ({_format_bytes(total_bytes)})")
            else:
                self.cache_size_label.setText("Cached transcripts: 0 files (0 B)")
        except OSError:
            self.cache_size_label.setText("Cached transcripts: size unavailable")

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
            raise ValueError("Enter a Whisper language code such as en or id, or select Auto-detect.")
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
        self._refresh_storage_summary()
        self.status.setText("Transcription settings saved.")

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
                    lambda path: (self._refresh_storage_summary(), self.status.setText(f"{model} is ready at {path}")),
                    f"Preparing {model} weights…")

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
            self._refresh_storage_summary()
            self.status.setText("Standalone engine imported. Click Save Changes to persist.")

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

        self._start(clear, lambda count: (self._refresh_storage_summary(), self.status.setText(f"Removed {count} cached transcripts.")), "Clearing cache…")

    def _open(self, path: Path) -> None:
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            self.status.setText(str(error))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))
