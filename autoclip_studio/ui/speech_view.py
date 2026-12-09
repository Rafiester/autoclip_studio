from __future__ import annotations

import os
import platform
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QElapsedTimer, QSize, QThread, QTimer, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QBoxLayout, QButtonGroup, QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QProgressBar, QPushButton, QSizePolicy,
    QSpinBox, QVBoxLayout, QWidget,
)

from ..config import SettingsStore
from ..models import DEFAULT_TRANSCRIPTION_MODEL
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
from .motion import AnimatedChevronToggle, AnimatedHoverButton, AnimatedProfileCard, animate_collapsible
from .style import FlowLayout, configure_form_layout, configure_input
from .theme import RADIUS, SPACING, theme_manager


def _clock(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    hours, remaining = divmod(int(seconds), 3600)
    minutes, seconds = divmod(remaining, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes:02}:{seconds:02}"


class SpeechProgressView(QWidget):
    def __init__(self, *, embedded: bool = False, show_diagnostics: bool = True) -> None:
        super().__init__(objectName="downloadView")
        self._embedded = embedded
        self._show_diagnostics = show_diagnostics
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
        if not show_diagnostics:
            self.labels["GPU / VRAM"].parentWidget().hide()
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
        if not self._show_diagnostics:
            self.stage.setText("Transcribing audio")
            self.engine.hide()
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

    def diagnostics_summary(self) -> str:
        parts = [self.engine.text().strip()]
        for key in ("Audio through", "Elapsed", "Speed / RTF", "GPU / VRAM"):
            value = self.values[key].text()
            if value and value != "—":
                parts.append(f"{self.labels[key].text()} {value}")
        return " · ".join(part for part in parts if part)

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

@dataclass(frozen=True)
class _TranscriptionProfile:
    title: str
    model: str
    icon: str
    status: str
    description: str
    speed: tuple[str, int]
    accuracy: tuple[str, int]
    memory: str


TRANSCRIPTION_PROFILES = {
    "fast": _TranscriptionProfile(
        "Fast", "small", "zap", "Lightweight",
        "Quick clips and lightweight processing.", ("Faster", 3), ("General", 2), "Lower",
    ),
    "balanced": _TranscriptionProfile(
        "Balanced", DEFAULT_TRANSCRIPTION_MODEL, "scale", "Recommended",
        "Everyday clipping and conversations.", ("Slower", 2), ("High", 3), "Higher",
    ),
    "high_quality": _TranscriptionProfile(
        "High Quality", "large-v3", "audio-lines", "Accuracy-focused",
        "Alternative for challenging audio.", ("Slower", 2), ("High", 3), "Higher",
    ),
}


class _TranscriptionProfileCard(AnimatedProfileCard):
    def __init__(self, profile: _TranscriptionProfile) -> None:
        super().__init__()
        self.profile = profile
        model = f"Whisper {_MODEL_LABELS[profile.model]}"
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setAccessibleName(profile.title)
        self.setAccessibleDescription(
            f"{profile.status}. {model}. {profile.description} "
            f"Speed {profile.speed[0]}. Accuracy {profile.accuracy[0]}. Memory {profile.memory}."
        )
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.body = QBoxLayout(QBoxLayout.Direction.TopToBottom, self)
        self.body.setContentsMargins(*(SPACING["md"],) * 4)
        self.body.setSpacing(SPACING["ms"])
        self.body.setAlignment(Qt.AlignmentFlag.AlignTop)
        content = QVBoxLayout()
        content.setSpacing(SPACING["sm"])
        header = QHBoxLayout()
        header.setSpacing(SPACING["sm"])
        self.profile_icon = self._icon_label()
        self.selection_icon = self._icon_label()
        header.addWidget(self.profile_icon, alignment=Qt.AlignmentFlag.AlignTop)
        heading = QVBoxLayout()
        heading.setSpacing(SPACING["xs"])
        heading.addWidget(QLabel(profile.title, objectName="cardTitle"))
        heading.addWidget(QLabel(profile.status, objectName="profileStatus"))
        header.addLayout(heading, 1)
        header.addWidget(self.selection_icon, alignment=Qt.AlignmentFlag.AlignTop)
        content.addLayout(header)
        details = QVBoxLayout()
        details.setSpacing(SPACING["xs"])
        details.addWidget(QLabel(model, objectName="profileModel"))
        self.description = QLabel(profile.description, objectName="muted", wordWrap=True)
        self.description.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        details.addWidget(self.description)
        content.addLayout(details)
        self.body.addLayout(content)
        metrics = QHBoxLayout()
        metrics.setSpacing(SPACING["sm"])
        for name, value, level in (
            ("Speed", *profile.speed), ("Accuracy", *profile.accuracy), ("Memory", profile.memory, 0),
        ):
            metric = QVBoxLayout()
            metric.setSpacing(SPACING["xs"])
            metric.setAlignment(Qt.AlignmentFlag.AlignTop)
            metric.addWidget(QLabel(name, objectName="helperText"))
            metric.addWidget(QLabel(value, objectName="profileModel"))
            if level:
                segments = QHBoxLayout()
                segments.setSpacing(SPACING["xs"])
                for index in range(3):
                    bar = QFrame(objectName="profileSegment")
                    bar.setProperty("filled", index < level)
                    bar.setFixedHeight(SPACING["xs"])
                    bar.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                    segments.addWidget(bar, 1)
                metric.addLayout(segments)
            metrics.addLayout(metric, 1)
        self.body.addLayout(metrics)
        for label in self.findChildren(QLabel):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.toggled.connect(self._update_icons)
        theme_manager().theme_changed.connect(self.apply_theme)
        self.apply_theme()

    def resizeEvent(self, event) -> None:
        direction = (QBoxLayout.Direction.LeftToRight if event.size().width() >= 400
                     else QBoxLayout.Direction.TopToBottom)
        if direction != self.body.direction():
            self.body.setDirection(direction)
            for index in range(self.body.count()):
                self.body.setStretch(index, int(direction == QBoxLayout.Direction.LeftToRight))
            self.updateGeometry()
        super().resizeEvent(event)

    @staticmethod
    def _icon_label() -> QLabel:
        label = QLabel()
        label.setFixedSize(18, 18)
        return label

    def _update_icons(self) -> None:
        tokens = theme_manager().tokens
        active = self.isChecked()
        for label, icon in ((self.profile_icon, self.profile.icon), (self.selection_icon, "check-circle")):
            if label is self.selection_icon and not active:
                label.clear()
                continue
            tone = tokens["brand_accent" if active else "text_secondary"]
            label.setPixmap(lucide_icon(icon, tone, 18).pixmap(QSize(18, 18), label.devicePixelRatioF()))

    def apply_theme(self, _resolved: str = "") -> None:
        t = theme_manager().tokens
        self.set_accent_color(t["brand_primary"])
        status_tone = t["brand_selected_fg"] if self.profile.model == DEFAULT_TRANSCRIPTION_MODEL else t["text_secondary"]
        self.setStyleSheet(f"""
            QPushButton#transcriptionProfileCard {{
                background: {t['bg_surface']}; border: 1px solid {t['border_subtle']};
                border-radius: {RADIUS['lg']}px; min-height: 0; padding: 0;
            }}
            QPushButton#transcriptionProfileCard:hover {{ background: {t['bg_nav_hover']}; border-color: {t['border_strong']}; }}
            QPushButton#transcriptionProfileCard:checked {{
                background: {t['brand_selected_bg']}; border: 1px solid {t['border_subtle']};
            }}
            QPushButton#transcriptionProfileCard:focus {{ border: 1px solid {t['focus_ring']}; outline: none; }}
            QLabel#profileStatus {{ color: {status_tone}; font-weight: 500; }}
            QLabel#profileModel {{ color: {t['text_primary']}; font-weight: 500; }}
            QFrame#profileSegment {{ background: {t['border_subtle']}; border-radius: 2px; }}
            QFrame#profileSegment[filled="true"] {{ background: {t['text_supporting']}; }}
        """)
        self._update_icons()


class _TranscriptionProfileRow(QWidget):
    def __init__(self, cards: list[_TranscriptionProfileCard]) -> None:
        super().__init__(objectName="transcriptionProfileRow")
        self.setStyleSheet("QWidget#transcriptionProfileRow { background: transparent; }")
        self.cards = cards
        self.row = QBoxLayout(QBoxLayout.Direction.TopToBottom, self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(SPACING["ms"])
        for card in cards:
            self.row.addWidget(card)

    def resizeEvent(self, event) -> None:
        count = len(self.cards)
        available = event.size().width() - SPACING["ms"] * (count - 1)
        column_width = available // count
        wide = column_width >= 220
        self.row.setDirection(QBoxLayout.Direction.LeftToRight if wide else QBoxLayout.Direction.TopToBottom)
        description_height = 0
        if wide:
            inner_width = column_width - 2 * SPACING["md"]
            for card in self.cards:
                label = card.description
                metrics = label.fontMetrics()
                height = (metrics.height() if metrics.horizontalAdvance(label.text()) <= inner_width
                          else label.heightForWidth(inner_width))
                description_height = max(description_height, height)
        for index, card in enumerate(self.cards):
            self.row.setStretch(index, int(wide))
            card.description.setMinimumHeight(description_height)
        super().resizeEvent(event)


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


def _shorten_hardware_name(name: str) -> str:
    """Shorten verbose GPU/CPU marketing strings for clean card display without changing actual detection."""
    cleaned = re.sub(r"\s+Laptop GPU\b", "", name.strip(), flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+\d+\s*GB\b", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned or name.strip()


def _format_vram_gb(mib: int) -> str:
    gb = mib / 1024.0
    return f"{round(gb)} GB" if abs(gb - round(gb)) < 0.25 else f"{gb:.1f} GB"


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
        full_hw = platform.processor() or machine
        hw_title = "Apple Silicon" if "arm" in machine.lower() else _shorten_hardware_name(full_hw)
        hw_sub = "MLX acceleration · Unified memory" if mlx_ok else "CPU inference"
        hw_icon = "cpu"
        hw_tooltip = f"{full_hw} ({machine})"
        if current.engine in {"auto", "mlx"} and mlx_ok:
            eng_title = "MLX Whisper"
            eng_sub = "Apple Silicon · Local engine"
            eng_tooltip = "Apple Silicon MLX Whisper local transcription engine"
        else:
            eng_title = "Python Faster-Whisper"
            eng_sub = "Built-in engine"
            eng_tooltip = "Built-in Python Faster-Whisper (CTranslate2)"
    else:
        if gpu is not None:
            hw_title = _shorten_hardware_name(gpu.name)
            accel_str = "CUDA acceleration" if cuda_ok else "CPU fallback"
            hw_sub = f"{_format_vram_gb(gpu.total_mib)} VRAM · {accel_str}"
            hw_icon = "gpu"
            hw_tooltip = f"{gpu.name} · {gpu.free_mib:,}/{gpu.total_mib:,} MiB VRAM free"
        else:
            full_cpu = platform.processor() or platform.machine() or "CPU"
            hw_title = _shorten_hardware_name(full_cpu)
            hw_sub = "CPU inference · No GPU acceleration detected"
            hw_icon = "cpu"
            hw_tooltip = full_cpu

        if executable is not None and current.engine in {"auto", "purfview"}:
            ver_match = re.search(r"\b(\d+(?:\.\d+)+)\b", purfview_info.version or "") if purfview_info else None
            ver = f"v{ver_match.group(1)} · " if ver_match else ""
            eng_title = "Purfview Faster-Whisper XXL"
            eng_sub = f"{ver}Local engine"
            eng_tooltip = f"Executable: {executable}"
        else:
            eng_title = "Python Faster-Whisper"
            eng_sub = ("CUDA acceleration · Built-in engine" if py_cuda else "CPU inference · Built-in engine")
            eng_tooltip = "Built-in Python Faster-Whisper (CTranslate2)"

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

    word_ts_supported = True
    if purfview_info is not None and current.engine in {"auto", "purfview"} and purfview_info.flags:
        word_ts_supported = "--word_timestamps" in purfview_info.flags

    return {
        "hw_title": hw_title,
        "hw_sub": hw_sub,
        "hw_icon": hw_icon,
        "hw_tooltip": hw_tooltip,
        "eng_title": eng_title,
        "eng_sub": eng_sub,
        "eng_tooltip": eng_tooltip,
        "status_text": status_text,
        "status_tone": status_tone,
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


def _default_deferred_hardware_status() -> dict[str, object]:
    """Non-blocking placeholder hardware status returned when deferring subprocess probes at startup."""
    return {
        "hw_title": "Detecting hardware…",
        "hw_sub": "GPU and processor capabilities",
        "hw_icon": "cpu" if sys.platform == "darwin" else "gpu",
        "hw_tooltip": "Hardware detection runs asynchronously when Transcription settings open.",
        "eng_title": "Detecting speech engine…",
        "eng_sub": "Local & built-in engines",
        "eng_tooltip": "",
        "status_text": "Checking…",
        "status_tone": "muted",
        "cuda_ok": sys.platform != "darwin",
        "mlx_ok": sys.platform == "darwin",
        "executable": None,
        "word_ts_supported": True,
        "gpu": None,
        "deferred": True,
    }


class SpeechSettingsView(QWidget):
    probe_finished = Signal()

    def __init__(self, settings: SettingsStore, update_project: Callable[[], None],
                 start_task: Callable[[Callable, Callable], bool], *, defer_probes: bool = False) -> None:
        super().__init__()
        self.settings = settings
        self.update_project = update_project
        self.start_task = start_task
        self._hydrating = True
        self._probes_loaded = not defer_probes
        self._probe_thread: QThread | None = None
        current = settings.speech()
        hw = _default_deferred_hardware_status() if defer_probes else _detect_hardware_status(current)
        self._hw_status = hw

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)

        # 1. Compact Hardware & Engine Status Card (vertical two-row stack)
        hw_card = QFrame(objectName="card")
        hw_lay = QVBoxLayout(hw_card)
        hw_lay.setContentsMargins(16, 14, 16, 14)
        hw_lay.setSpacing(10)

        hw_header = QHBoxLayout()
        hw_header.setSpacing(8)
        hw_title = QLabel("Hardware & Engine", objectName="cardTitle")
        hw_header.addWidget(hw_title, 1)
        tone_name = {
            "success": "speechBadgeSuccess",
            "warning": "speechBadgeWarning",
        }.get(str(hw["status_tone"]), "speechBadgeMuted")
        self.hw_badge = QLabel(str(hw["status_text"]), objectName=tone_name)
        hw_header.addWidget(self.hw_badge)
        hw_lay.addLayout(hw_header)

        self._hw_row1, self._hw_row1_ico, self._hw_row1_title, self._hw_row1_sub = self._hw_info_row(
            icon_name=str(hw["hw_icon"]),
            title=str(hw["hw_title"]),
            subtitle=str(hw["hw_sub"]),
            tooltip=str(hw["hw_tooltip"]),
        )
        self._hw_row2, self._hw_row2_ico, self._hw_row2_title, self._hw_row2_sub = self._hw_info_row(
            icon_name="cpu",
            title=str(hw["eng_title"]),
            subtitle=str(hw["eng_sub"]),
            tooltip=str(hw["eng_tooltip"]),
        )
        hw_lay.addWidget(self._hw_row1)
        hw_lay.addWidget(self._hw_row2)
        root.addWidget(hw_card)

        # 2. Compact Transcription Profiles
        prof_card = QFrame(objectName="card")
        prof_lay = QVBoxLayout(prof_card)
        prof_lay.setContentsMargins(16, 14, 16, 14)
        prof_lay.setSpacing(10)

        prof_header = QHBoxLayout()
        prof_header.setSpacing(8)
        prof_title_col = QVBoxLayout()
        prof_title_col.setSpacing(2)
        prof_title_col.addWidget(QLabel("Transcription Profile", objectName="cardTitle"))
        prof_sub = QLabel("Speed, accuracy and memory are qualitative. Results depend on your setup and audio.",
                          objectName="muted")
        prof_sub.setWordWrap(True)
        prof_title_col.addWidget(prof_sub)
        prof_header.addLayout(prof_title_col, 1)

        self.custom_profile_badge = QLabel("Custom Configuration", objectName="speechBadgeWarning")
        self.custom_profile_badge.setVisible(False)
        prof_header.addWidget(self.custom_profile_badge, 0, Qt.AlignmentFlag.AlignTop)
        prof_lay.addLayout(prof_header)

        self._profile_group = QButtonGroup(self)
        self.profile_buttons: dict[str, _TranscriptionProfileCard] = {}
        for key, profile in TRANSCRIPTION_PROFILES.items():
            card = _TranscriptionProfileCard(profile)
            card.clicked.connect(lambda _checked=False, k=key: self._apply_profile(k))
            self._profile_group.addButton(card)
            self.profile_buttons[key] = card
        prof_lay.addWidget(_TranscriptionProfileRow(list(self.profile_buttons.values())))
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
        self.advanced_toggle, self.advanced_body, adv_content = self._build_collapsible("Advanced Settings")
        adv_lay = QVBoxLayout(adv_content)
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
            "large-v2": ("audio-lines", "Balanced profile · Conversations and everyday audio"),
            "large-v3": ("audio-lines", "Alternative for challenging audio · Higher memory use"),
            "large-v3-turbo": ("scale", "Faster alternative in the Large family"),
            "large-v3-turbo-q4": ("scale", "Quantized Turbo · Compact memory"),
        }
        for idx_m, m_name in enumerate(MODELS):
            ico_m, desc_m = _model_descs.get(m_name, ("audio-lines", ""))
            set_combo_item_meta(self.model, idx_m, description=desc_m, icon_name=ico_m)
        self.model.setToolTip("Whisper model. Speed, accuracy and memory use depend on the source and processing setup.")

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

        # 5. Collapsible Models & Storage (collapsed by default, consistent nested collapsibles)
        self.storage_toggle, self.storage_body, st_content = self._build_collapsible("Models && Storage")
        st_lay = QVBoxLayout(st_content)
        st_lay.setContentsMargins(14, 12, 14, 12)
        st_lay.setSpacing(8)
        t_icons = theme_manager().tokens

        # 5a. Manage Whisper Models (collapsible sub-section)
        self.models_sub_toggle, self.models_sub_body, models_sub_content = self._build_collapsible("Manage Whisper Models", expanded=True)
        models_sub_lay = QVBoxLayout(models_sub_content)
        models_sub_lay.setContentsMargins(14, 12, 14, 12)
        models_sub_lay.setSpacing(8)
        self.model_availability_label = QLabel("", objectName="muted")
        self.model_availability_label.setWordWrap(True)
        models_sub_lay.addWidget(self.model_availability_label)
        model_btns = FlowLayout(spacing=8)
        self.download_btn = AnimatedHoverButton("Download Selected Model", objectName="subtle", accent_color=t_icons["brand_primary"])
        self.download_btn.setIcon(lucide_icon("download", t_icons["text_secondary"], 15))
        self.download_btn.clicked.connect(self.download)
        self.open_models_btn = AnimatedHoverButton("Open Model Cache", objectName="subtle", accent_color=t_icons["brand_primary"])
        self.open_models_btn.setIcon(lucide_icon("folder-open", t_icons["text_secondary"], 15))
        self.open_models_btn.clicked.connect(self.open_model_cache)
        model_btns.addWidget(self.download_btn)
        model_btns.addWidget(self.open_models_btn)
        models_sub_lay.addLayout(model_btns)
        st_lay.addWidget(self.models_sub_toggle)
        st_lay.addWidget(self.models_sub_body)

        # 5b. Engine Installation (collapsible sub-section)
        self.engine_sub_toggle, self.engine_sub_body, eng_sub_content = self._build_collapsible("Engine Installation")
        eng_lay = QVBoxLayout(eng_sub_content)
        eng_lay.setContentsMargins(14, 12, 14, 12)
        eng_lay.setSpacing(8)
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
            self.engine_sub_toggle.setVisible(False)
            self.engine_sub_body.setVisible(False)
        st_lay.addWidget(self.engine_sub_toggle)
        st_lay.addWidget(self.engine_sub_body)

        # 5c. Cache Management (collapsible sub-section)
        self.cache_sub_toggle, self.cache_sub_body, cache_sub_content = self._build_collapsible("Cache Management")
        cache_lay = QVBoxLayout(cache_sub_content)
        cache_lay.setContentsMargins(14, 12, 14, 12)
        cache_lay.setSpacing(8)
        cache_btns = FlowLayout(spacing=8)
        self.open_cache_btn = AnimatedHoverButton("Open Transcript Cache", objectName="subtle", accent_color=t_icons["brand_primary"])
        self.open_cache_btn.setIcon(lucide_icon("database", t_icons["text_secondary"], 15))
        self.open_cache_btn.clicked.connect(self.open_transcript_cache)
        self.manage_cache_btn = AnimatedHoverButton("Manage Storage && Cache", objectName="subtle", accent_color=t_icons["brand_primary"])
        self.manage_cache_btn.setIcon(lucide_icon("hard-drive", t_icons["text_secondary"], 15))
        cache_btns.addWidget(self.open_cache_btn)
        cache_btns.addWidget(self.manage_cache_btn)
        cache_lay.addLayout(cache_btns)
        st_lay.addWidget(self.cache_sub_toggle)
        st_lay.addWidget(self.cache_sub_body)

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
        if not defer_probes:
            self._refresh_storage_summary()

    def ensure_loaded(self) -> None:
        """Run deferred hardware & model storage detection in background when first opened."""
        if self._probes_loaded or self._probe_thread is not None:
            return
        from ..worker import FunctionThread

        current = self.settings.speech()
        thread = FunctionThread(lambda: _detect_hardware_status(current), self, operation="Detect transcription hardware")
        self._probe_thread = thread

        thread.succeeded.connect(self._on_probe_result)
        thread.finished.connect(self._on_probe_finished)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    @property
    def probe_running(self) -> bool:
        return self._probe_thread is not None

    @Slot(object)
    def _on_probe_result(self, hw: dict[str, object]) -> None:
        self._apply_hardware_status(hw)
        self._refresh_storage_summary()

    @Slot()
    def _on_probe_finished(self) -> None:
        self._probe_thread = None
        self._probes_loaded = True
        self.probe_finished.emit()

    def _apply_hardware_status(self, hw: dict[str, object]) -> None:
        self._hw_status = hw
        t = theme_manager().tokens
        tone_name = {
            "success": "speechBadgeSuccess",
            "warning": "speechBadgeWarning",
        }.get(str(hw["status_tone"]), "speechBadgeMuted")
        self.hw_badge.setObjectName(tone_name)
        self.hw_badge.setText(str(hw["status_text"]))
        self.hw_badge.style().unpolish(self.hw_badge)
        self.hw_badge.style().polish(self.hw_badge)
        self._hw_row1.setToolTip(str(hw["hw_tooltip"]))
        self._hw_row1.setAccessibleDescription(str(hw["hw_tooltip"]))
        self._hw_row1_ico.setPixmap(lucide_icon(str(hw["hw_icon"]), t["text_secondary"], 18).pixmap(18, 18))
        self._hw_row1_title.setText(str(hw["hw_title"]))
        self._hw_row1_sub.setText(str(hw["hw_sub"]))
        self._hw_row2.setToolTip(str(hw["eng_tooltip"]))
        self._hw_row2.setAccessibleDescription(str(hw["eng_tooltip"]))
        self._hw_row2_title.setText(str(hw["eng_title"]))
        self._hw_row2_sub.setText(str(hw["eng_sub"]))
        detected = hw.get("executable")
        if detected and hasattr(self, "exe_path") and not self.exe_path.text():
            self.exe_path.setPlaceholderText(str(detected))
        self._sync_dynamic_visibility()

    @staticmethod
    def _hw_info_row(*, icon_name: str, title: str, subtitle: str, tooltip: str = "") -> tuple[QWidget, QLabel, QLabel, QLabel]:
        t = theme_manager().tokens
        row = QWidget()
        row.setStyleSheet("background: transparent;")
        if tooltip:
            row.setToolTip(tooltip)
            row.setAccessibleDescription(tooltip)
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 2, 0, 2)
        h.setSpacing(10)
        ico = QLabel()
        ico.setFixedSize(20, 20)
        ico.setPixmap(lucide_icon(icon_name, t["text_secondary"], 18).pixmap(18, 18))
        h.addWidget(ico, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(1)
        t_lbl = QLabel(title)
        t_lbl.setWordWrap(True)
        s_lbl = QLabel(subtitle, objectName="muted")
        s_lbl.setWordWrap(True)
        col.addWidget(t_lbl)
        col.addWidget(s_lbl)
        h.addLayout(col, 1)
        return row, ico, t_lbl, s_lbl

    def _build_collapsible(self, title: str, *, expanded: bool = False) -> tuple[QPushButton, QFrame, QWidget]:
        t = theme_manager().tokens
        toggle = AnimatedChevronToggle(title, chevron_color=t["text_secondary"])
        toggle.setChecked(expanded)
        toggle.setCursor(Qt.CursorShape.PointingHandCursor)

        body = QFrame(objectName="collapsibleBody")
        body_wrap = QVBoxLayout(body)
        body_wrap.setContentsMargins(0, 0, 0, 0)
        body_wrap.setSpacing(0)
        content = QWidget()
        content.setStyleSheet("background: transparent;")
        body_wrap.addWidget(content, 0, Qt.AlignmentFlag.AlignTop)
        body.setVisible(expanded)

        def on_toggled(checked: bool) -> None:
            animate_collapsible(body, checked, content=content)
            if checked and toggle is self.storage_toggle:
                self._refresh_storage_summary()

        toggle.toggled.connect(on_toggled)
        return toggle, body, content

    def _apply_profile(self, profile_key: str) -> None:
        profile = TRANSCRIPTION_PROFILES[profile_key]
        self._hydrating = True
        try:
            self._set_profile_controls(profile.model, "auto", SpeechSettings())
        finally:
            self._hydrating = False
        self._on_manual_control_changed()
        self.status.setText(f"Selected {profile.title}. Click Save Changes to apply.")

    def _set_profile_controls(self, model: str, device: str, settings: SpeechSettings) -> None:
        self.model.setCurrentText(model)
        self.engine.setCurrentIndex(max(0, self.engine.findData(settings.engine)))
        self.device.setCurrentText(device)
        self.compute.setCurrentText(settings.compute_type)
        self.batch.setValue(settings.batch_size)
        self.vad.setChecked(settings.vad)
        self.words.setChecked(settings.word_timestamps)
        self.fallback.setChecked(settings.cpu_fallback)

    def reload_settings(self) -> None:
        settings = self.settings.speech()
        self._hydrating = True
        try:
            self._set_profile_controls(self.settings.data["whisper_model"], self.settings.data["whisper_device"], settings)
            self.language.setText(settings.language)
            self.srt.setChecked(settings.export_srt)
            self.model_path.setText(settings.model_directory)
            self.exe_path.setText(settings.executable)
        finally:
            self._hydrating = False
        self._on_manual_control_changed()
        self.status.setText("Transcription settings restored.")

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
        for key, profile in TRANSCRIPTION_PROFILES.items():
            if cur_model == profile.model:
                return key
        return "custom"

    def _sync_profile_selection(self) -> None:
        active = self._detect_active_profile()
        self._profile_group.setExclusive(False)
        for key, card in self.profile_buttons.items():
            card.setChecked(key == active)
        self._profile_group.setExclusive(True)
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

    def _open(self, path: Path) -> None:
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            self.status.setText(str(error))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))
