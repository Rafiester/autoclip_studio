"""Consolidated Dependencies & Runtime Manager view inside Settings -> Dependencies."""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, QSize, Qt, QThread, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from ..config import SettingsStore
from ..dependencies import (
    CATEGORY_LABELS, CATEGORY_ORDER, DependencyStatus, PackageManagerInfo,
    check_yt_dlp_update, detect_package_manager, download_whisper_model_checked,
    format_bytes, inspect_all_dependencies, inspect_whisper_models,
    remove_owned_whisper_model, repair_component, update_yt_dlp,
)
from ..diagnostics import redact
from ..models import DEFAULT_TRANSCRIPTION_MODEL
from ..paths import APP_ROOT, DATA_ROOT, LOG_DIR, MODEL_CACHE, RUNTIME_ROOT
from ..platform_utils import subprocess_creation_flags
from ..speech_engine import MODELS, SpeechSettings, gpu_info
from .components import make_button, sync_button_icon
from .dropdown import configure_rich_combo, set_combo_item_meta
from .icons import lucide_icon
from .motion import AnimatedChevronToggle, animate_collapsible
from .style import FlowLayout
from .theme import SPACING, theme_manager


_CATEGORY_ICONS: dict[str, str] = {
    "core_runtime": "cpu",
    "media_tools": "film",
    "youtube_downloader": "youtube",
    "local_transcription": "audio-lines",
    "face_tracking": "crop",
    "advanced_asd": "sparkles",
    "platform_acceleration": "zap",
}


def _tone_for_state(state: str) -> str:
    if state in {"Ready", "Reused existing", "Reused Existing Installation"}:
        return "success"
    if state in {"Downloading", "Extracting", "Installing", "Configuring", "Verifying", "Checking"}:
        return "info"
    if state in {"Optional", "Skipped"}:
        return "info" if "Skipped" not in state else "neutral"
    if state in {"Corrupted", "Failed"}:
        return "danger"
    if state == "Missing":
        return "warning"
    return "neutral"


def _human_eta(eta_seconds: float | None) -> str:
    if eta_seconds is None or eta_seconds < 0:
        return ""
    secs = max(0, int(round(eta_seconds)))
    if secs < 60:
        return f"ETA {secs}s"
    mins, rem = divmod(secs, 60)
    return f"ETA {mins}m {rem:02d}s"


def _probe_system_compatibility_snapshot() -> dict[str, str]:
    """Collect lightweight hardware & OS compatibility summary off the UI thread."""
    sys_name = platform.system()
    if sys_name == "Windows":
        os_text = f"Windows {platform.release()} ({platform.machine()})"
    elif sys_name == "Darwin":
        os_text = f"macOS {platform.mac_ver()[0] or platform.release()} ({platform.machine()})"
    else:
        os_text = f"{sys_name} {platform.release()} ({platform.machine()})"

    cpu_count = os.cpu_count() or 1
    cpu_text = f"{cpu_count} logical cores"
    ram_text = "—"
    try:
        import psutil
        ram_text = f"{psutil.virtual_memory().total / (1024 ** 3):.1f} GB RAM"
    except Exception:
        pass

    gpu = gpu_info()
    if gpu is not None:
        gpu_text = f"{gpu.name} ({gpu.total_mib / 1024:.1f} GB VRAM)"
        accel_text = "CUDA / NVENC ready" if sys_name == "Windows" else "Hardware acceleration"
    elif sys_name == "Darwin" and platform.machine() == "arm64":
        gpu_text = "Apple Silicon Unified Memory"
        accel_text = "MLX / VideoToolbox"
    else:
        gpu_text = "CPU fallback"
        accel_text = "CPU encoding"

    try:
        RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)
        free_bytes = shutil.disk_usage(RUNTIME_ROOT).free
    except OSError:
        free_bytes = shutil.disk_usage(APP_ROOT).free
    disk_text = f"{format_bytes(free_bytes)} free"

    return {
        "os": os_text,
        "cpu": cpu_text,
        "ram": ram_text,
        "gpu": gpu_text,
        "accel": accel_text,
        "disk": disk_text,
        "runtime_root": str(RUNTIME_ROOT),
        "models_dir": str(MODEL_CACHE),
    }


class _ScanWorker(QObject):
    finished = Signal(dict)
    failed = Signal(str)

    def __init__(self, speech_settings: SpeechSettings, *, cloud_only: bool, check_pypi: bool = False) -> None:
        super().__init__()
        self.speech_settings = speech_settings
        self.cloud_only = cloud_only
        self.check_pypi = check_pypi

    @Slot()
    def run(self) -> None:
        try:
            sys_compat = _probe_system_compatibility_snapshot()
            pkg_mgr = detect_package_manager()
            avail: dict[str, str] = {}
            update_note = ""
            if self.check_pypi:
                yt_info = check_yt_dlp_update()
                if yt_info.get("latest"):
                    avail["yt_dlp"] = str(yt_info["latest"])
                if yt_info.get("error"):
                    update_note = f"Update check failed: {yt_info['error']}"
                elif yt_info.get("update_available"):
                    update_note = f"yt-dlp {yt_info['latest']} is available (installed: {yt_info['installed']})."
                else:
                    update_note = f"yt-dlp {yt_info['installed']} is already up to date."
            statuses = inspect_all_dependencies(
                speech_settings=self.speech_settings,
                cloud_only=self.cloud_only,
                available_versions=avail,
            )
            models = inspect_whisper_models(self.speech_settings)
            self.finished.emit({
                "system": sys_compat,
                "pkg_mgr": pkg_mgr,
                "statuses": statuses,
                "models": models,
                "update_note": update_note,
            })
        except Exception as exc:
            self.failed.emit(redact(str(exc)))


class _ActionWorker(QObject):
    finished = Signal(str)
    failed = Signal(str)

    def __init__(self, fn: Callable[[], str]) -> None:
        super().__init__()
        self.fn = fn

    @Slot()
    def run(self) -> None:
        try:
            self.finished.emit(self.fn())
        except Exception as exc:
            self.failed.emit(redact(str(exc)))


class _SetupStreamWorker(QObject):
    """Streams live JSON progress events from scripts/setup.py without blocking Qt UI."""

    event_received = Signal(dict)
    log_line = Signal(str)
    finished = Signal(dict)

    def __init__(self, *, cloud_only: bool, repair_only: bool = True) -> None:
        super().__init__()
        self.cloud_only = cloud_only
        self.repair_only = repair_only
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None

    def cancel(self) -> None:
        self._cancel.set()
        with self._lock:
            proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    @Slot()
    def run(self) -> None:
        setup_py = APP_ROOT / "scripts" / "setup.py"
        if not setup_py.is_file():
            self.finished.emit({"ok": False, "cancelled": False, "error": "scripts/setup.py was not found."})
            return

        py_exe = Path(sys.executable)
        if os.name == "nt" and py_exe.name.lower() == "pythonw.exe":
            console_py = py_exe.with_name("python.exe")
            if console_py.is_file():
                py_exe = console_py

        args = [str(py_exe), str(setup_py), "--json-progress", "--no-tests"]
        if self.repair_only:
            args.append("--repair-only")
        if self.cloud_only:
            args.append("--cloud-only")

        try:
            proc = subprocess.Popen(
                args,
                cwd=APP_ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=subprocess_creation_flags(),
            )
        except OSError as exc:
            self.finished.emit({"ok": False, "cancelled": False, "error": redact(str(exc))})
            return

        with self._lock:
            self._proc = proc

        complete_payload: dict[str, Any] | None = None
        last_line = ""
        try:
            assert proc.stdout is not None
            for raw in proc.stdout:
                if self._cancel.is_set():
                    break
                line = redact(raw.rstrip())
                if not line:
                    continue
                if line.startswith("{"):
                    try:
                        payload = json.loads(line)
                    except ValueError:
                        last_line = line
                        self.log_line.emit(line)
                    else:
                        if isinstance(payload, dict) and "event" in payload:
                            self.event_received.emit(payload)
                            if payload.get("event") == "complete":
                                complete_payload = payload
                            elif payload.get("event") == "log" and payload.get("message"):
                                self.log_line.emit(f"[{payload.get('level', 'INFO')}] {payload['message']}")
                            continue
                last_line = line
                self.log_line.emit(line)

            if self._cancel.is_set():
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2)
                self.finished.emit({"ok": False, "cancelled": True, "error": "Installation cancelled by user."})
                return

            rc = proc.wait(timeout=15)
            if complete_payload is not None:
                result = dict(complete_payload)
                result.setdefault("ok", rc == 0)
                result["cancelled"] = False
                self.finished.emit(result)
            elif rc == 0:
                self.finished.emit({"ok": True, "cancelled": False})
            else:
                self.finished.emit({
                    "ok": False,
                    "cancelled": False,
                    "error": last_line or f"Setup process exited with code {rc}.",
                })
        except Exception as exc:
            self.finished.emit({"ok": False, "cancelled": self._cancel.is_set(), "error": redact(str(exc))})
        finally:
            with self._lock:
                if proc.poll() is None:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                self._proc = None


class _DependencyRowWidget(QWidget):
    """Compact separator-friendly row (~48-64px) with lazy inline progress bar."""

    action_requested = Signal(str, str)  # component_id, action_kind ("install" | "update" | "repair")

    def __init__(self, status: DependencyStatus, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("depRow")
        self.status = status
        self.component_id = status.spec.id
        self._active = False

        root = QHBoxLayout(self)
        root.setContentsMargins(SPACING["md"], SPACING["ms"], SPACING["md"], SPACING["ms"])
        root.setSpacing(SPACING["ms"])

        self.icon_label = QLabel(self)
        self.icon_label.setFixedSize(18, 18)
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignTop)

        center = QVBoxLayout()
        center.setContentsMargins(0, 0, 0, 0)
        center.setSpacing(3)

        self.name_label = QLabel(status.spec.name, objectName="depRowTitle", parent=self)
        self.name_label.setWordWrap(True)
        self.name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        center.addWidget(self.name_label)

        sub_row = QHBoxLayout()
        sub_row.setContentsMargins(0, 0, 0, 0)
        sub_row.setSpacing(SPACING["sm"])

        kind_text = "Required" if status.spec.mandatory else "Optional"
        self.kind_badge = QLabel(kind_text, objectName="depKindBadge", parent=self)
        sub_row.addWidget(self.kind_badge, 0, Qt.AlignmentFlag.AlignTop)

        detail_text = status.detail or ""
        self.detail_label = QLabel(detail_text, objectName="depRowSubtitle", parent=self)
        self.detail_label.setWordWrap(True)
        self.detail_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        sub_row.addWidget(self.detail_label, 1)
        center.addLayout(sub_row)

        self.row_bar = QProgressBar(objectName="depRowBar", parent=self)
        self.row_bar.setRange(0, 100)
        self.row_bar.setTextVisible(False)
        self.row_bar.setFixedHeight(4)
        self.row_bar.hide()
        center.addWidget(self.row_bar)

        root.addLayout(center, 1)

        right = QHBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(SPACING["sm"])

        ver = status.installed_version if status.installed_version and status.installed_version != "—" else ""
        if len(ver) > 22:
            ver = ver[:19] + "…"
        self.version_label = QLabel(ver, objectName="depLightMuted", parent=self)
        self.version_label.setVisible(bool(ver))
        right.addWidget(self.version_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.state_badge = QLabel(status.state, objectName="statusChip", parent=self)
        self.state_badge.setProperty("tone", _tone_for_state(status.state))
        right.addWidget(self.state_badge, 0, Qt.AlignmentFlag.AlignVCenter)

        self.action_btn: QPushButton | None = None
        action_label = ""
        action_kind = ""
        if status.can_update:
            action_label, action_kind = "Update", "update"
        elif status.can_repair and status.state in {"Missing", "Corrupted"}:
            action_label = "Repair" if status.state == "Corrupted" else "Install"
            action_kind = "repair"
        elif status.can_install and status.state in {"Missing", "Optional"}:
            action_label, action_kind = "Install", "install"

        if action_label:
            btn = make_button(action_label, variant="secondary", parent=self)
            btn.setObjectName("depRowAction")
            btn.clicked.connect(lambda _=False, cid=self.component_id, k=action_kind: self.action_requested.emit(cid, k))
            right.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
            self.action_btn = btn

        root.addLayout(right, 0)
        self.apply_theme()

    def apply_theme(self, _resolved: str = "") -> None:
        tokens = theme_manager().tokens
        icon_name = _CATEGORY_ICONS.get(self.status.spec.category, "layers")
        if self._active:
            color = tokens["brand_accent"]
        elif self.status.state in {"Corrupted", "Failed"}:
            color = tokens["semantic_danger_fg"]
        elif self.status.state == "Missing":
            color = tokens["semantic_warning"]
        elif self.status.state in {"Ready", "Reused existing", "Reused Existing Installation"}:
            color = tokens["text_secondary"]
        else:
            color = tokens["text_supporting"]
        self.icon_label.setPixmap(lucide_icon(icon_name, color, 16).pixmap(QSize(16, 16)))

    def set_controls_enabled(self, enabled: bool) -> None:
        if self.action_btn is not None:
            self.action_btn.setEnabled(enabled)

    def update_live_progress(
        self,
        *,
        state: str,
        detail: str = "",
        percent: float | None = None,
        version: str = "",
        speed_bps: float | None = None,
        downloaded: int | None = None,
        total: int | None = None,
        eta_seconds: float | None = None,
    ) -> None:
        active = state in {"Downloading", "Extracting", "Installing", "Configuring", "Verifying", "Checking"}
        self._active = active
        self.state_badge.setText(state)
        self.state_badge.setProperty("tone", _tone_for_state(state))
        self.state_badge.style().unpolish(self.state_badge)
        self.state_badge.style().polish(self.state_badge)

        if version:
            vtxt = version if len(version) <= 22 else version[:19] + "…"
            self.version_label.setText(vtxt)
            self.version_label.setVisible(True)

        parts: list[str] = []
        if detail:
            parts.append(detail)
        if downloaded is not None and total and total > 0:
            parts.append(f"{format_bytes(downloaded)} / {format_bytes(total)}")
        if speed_bps and speed_bps > 0:
            parts.append(f"{format_bytes(speed_bps)}/s")
        eta_str = _human_eta(eta_seconds)
        if eta_str:
            parts.append(eta_str)
        if parts:
            self.detail_label.setText(" · ".join(parts))

        if active:
            self.row_bar.show()
            if percent is None:
                self.row_bar.setRange(0, 0)
            else:
                self.row_bar.setRange(0, 100)
                self.row_bar.setValue(max(0, min(100, int(round(percent)))))
        else:
            self.row_bar.hide()
            self.row_bar.setRange(0, 100)

        self.apply_theme()


class DependencyManagerView(QWidget):
    """Single centralized Dependency Management interface inside Settings -> Dependencies."""

    idle = Signal()
    dependencies_changed = Signal()

    def __init__(
        self,
        speech_settings: SpeechSettings,
        *,
        is_job_active: Callable[[], bool] | None = None,
        settings_store: SettingsStore | None = None,
        on_cloud_only_changed: Callable[[bool], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.speech_settings = speech_settings
        self.is_job_active = is_job_active or (lambda: False)
        self.settings_store = settings_store
        self.on_cloud_only_changed = on_cloud_only_changed

        self.busy = False
        self._loaded = False
        self._thread: QThread | None = None
        self._worker: QObject | None = None
        self._setup_worker: _SetupStreamWorker | None = None
        self._rows: dict[str, _DependencyRowWidget] = {}
        self._statuses: list[DependencyStatus] = []
        self._pkg_mgr: PackageManagerInfo | None = None
        self._last_sys_info: dict[str, str] = {}
        self._last_metrics: dict[str, Any] = {
            "percent": None,
            "speed_bps": None,
            "downloaded": None,
            "total": None,
            "eta_seconds": None,
            "stage_title": "",
        }
        self._logs: list[str] = []
        self._install_failed = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING["md"])

        # 1. Compact System Compatibility & Actions Bar
        summary_card = QFrame(objectName="card", parent=self)
        summary_layout = QVBoxLayout(summary_card)
        summary_layout.setContentsMargins(SPACING["md"], SPACING["ms"], SPACING["md"], SPACING["ms"])
        summary_layout.setSpacing(SPACING["sm"])

        top_status_row = QHBoxLayout()
        top_status_row.setContentsMargins(0, 0, 0, 0)
        top_status_row.setSpacing(SPACING["sm"])

        self.summary_label = QLabel("Checking dependencies...", objectName="depLightValue", parent=summary_card)
        self.summary_label.setWordWrap(True)
        self.summary_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        top_status_row.addWidget(self.summary_label, 1)

        self.overall_chip = QLabel("Checking", objectName="statusChip", parent=summary_card)
        self.overall_chip.setProperty("tone", "neutral")
        top_status_row.addWidget(self.overall_chip, 0, Qt.AlignmentFlag.AlignRight)
        summary_layout.addLayout(top_status_row)

        self.compat_label = QLabel(
            "System compatibility will appear after scan.",
            objectName="depLightMuted",
            parent=summary_card,
        )
        self.compat_label.setWordWrap(True)
        self.compat_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        summary_layout.addWidget(self.compat_label)

        self.pkg_mgr_label = QLabel("", objectName="depLightMuted", parent=summary_card)
        self.pkg_mgr_label.setWordWrap(True)
        self.pkg_mgr_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.pkg_mgr_label.hide()
        summary_layout.addWidget(self.pkg_mgr_label)

        # Single Cloud-Only Transcription Toggle
        self.cloud_only_check = QCheckBox("Use Cloud Transcription Only", summary_card)
        initial_cloud = self.settings_store.cloud_only() if self.settings_store is not None else False
        self.cloud_only_check.setChecked(initial_cloud)
        self.cloud_only_check.toggled.connect(self._on_cloud_only_toggled)
        summary_layout.addWidget(self.cloud_only_check)

        cloud_note = QLabel(
            "Skip local Whisper engines and 1.5 GB model downloads; rely on cloud transcription or YouTube subtitles.",
            objectName="depRowSubtitle",
            parent=summary_card,
        )
        cloud_note.setWordWrap(True)
        cloud_note.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        summary_layout.addWidget(cloud_note)

        # Primary & secondary toolbar actions (wrapping flow layout prevents right-edge clipping)
        btn_host = QWidget(summary_card)
        btn_host.setObjectName("depRow")
        btn_row = FlowLayout(btn_host, spacing=SPACING["sm"])
        btn_row.setContentsMargins(0, SPACING["xs"], 0, 0)

        self.repair_btn = make_button(
            "Install Missing Dependencies",
            variant="primary",
            icon_name="download",
            icon_size=14,
            parent=summary_card,
        )
        self.repair_btn.clicked.connect(self.repair_missing)

        self.check_btn = make_button(
            "Check Dependencies",
            variant="secondary",
            icon_name="refresh-cw",
            icon_size=14,
            parent=summary_card,
        )
        self.check_btn.clicked.connect(self.refresh_async)

        self.updates_btn = make_button(
            "Check yt-dlp Updates",
            variant="secondary",
            icon_name="arrow-up",
            icon_size=14,
            parent=summary_card,
        )
        self.updates_btn.clicked.connect(self.check_updates_async)

        self.cancel_btn = make_button(
            "Cancel",
            variant="destructive",
            icon_name="x",
            icon_size=14,
            parent=summary_card,
        )
        self.cancel_btn.clicked.connect(self.request_cancel)
        self.cancel_btn.hide()

        self.retry_btn = make_button(
            "Retry",
            variant="secondary",
            icon_name="refresh-cw",
            icon_size=14,
            parent=summary_card,
        )
        self.retry_btn.clicked.connect(self.repair_missing)
        self.retry_btn.hide()

        btn_row.addWidget(self.repair_btn)
        btn_row.addWidget(self.check_btn)
        btn_row.addWidget(self.updates_btn)
        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.retry_btn)
        summary_layout.addWidget(btn_host)

        # Dynamic stage & progress banner (hidden when idle)
        self.stage_card = QFrame(objectName="depStageCard", parent=summary_card)
        stage_layout = QVBoxLayout(self.stage_card)
        stage_layout.setContentsMargins(SPACING["ms"], SPACING["sm"], SPACING["ms"], SPACING["sm"])
        stage_layout.setSpacing(SPACING["xs"])

        stage_top = QHBoxLayout()
        stage_top.setContentsMargins(0, 0, 0, 0)
        stage_top.setSpacing(SPACING["sm"])
        self.stage_label = QLabel("Preparing installation...", objectName="depStageTitle", parent=self.stage_card)
        self.stage_label.setWordWrap(True)
        self.stage_pct_label = QLabel("", objectName="depStageMetrics", parent=self.stage_card)
        stage_top.addWidget(self.stage_label, 1)
        stage_top.addWidget(self.stage_pct_label, 0, Qt.AlignmentFlag.AlignRight)
        stage_layout.addLayout(stage_top)

        self.overall_bar = QProgressBar(objectName="depOverallBar", parent=self.stage_card)
        self.overall_bar.setRange(0, 100)
        self.overall_bar.setTextVisible(False)
        self.overall_bar.setFixedHeight(6)
        stage_layout.addWidget(self.overall_bar)

        self.metrics_label = QLabel("", objectName="depStageMetrics", parent=self.stage_card)
        self.metrics_label.setWordWrap(True)
        stage_layout.addWidget(self.metrics_label)

        self.stage_card.hide()
        summary_layout.addWidget(self.stage_card)

        self.feedback_label = QLabel("", objectName="depLightMuted", parent=summary_card)
        self.feedback_label.setWordWrap(True)
        self.feedback_label.hide()
        summary_layout.addWidget(self.feedback_label)

        layout.addWidget(summary_card)

        # Loading indicator (hidden once first scan completes)
        self._loading = QLabel("Inspecting local environment and tools...", objectName="depLightMuted", parent=self)
        self._loading.setWordWrap(True)
        layout.addWidget(self._loading)

        # 2. Compact Separator-Divided Dependency List Surface
        list_surface = QFrame(objectName="depListSurface", parent=self)
        surface_layout = QVBoxLayout(list_surface)
        surface_layout.setContentsMargins(0, 0, 0, 0)
        surface_layout.setSpacing(0)

        self._list_host = QWidget(list_surface)
        self._list_host.setObjectName("depListHost")
        self._list_layout = QVBoxLayout(self._list_host)
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(0)
        surface_layout.addWidget(self._list_host)
        layout.addWidget(list_surface)

        # 3. Compact Whisper Model Manager Strip
        models_card = QFrame(objectName="card", parent=self)
        models_layout = QVBoxLayout(models_card)
        models_layout.setContentsMargins(SPACING["md"], SPACING["ms"], SPACING["md"], SPACING["ms"])
        models_layout.setSpacing(SPACING["sm"])

        model_header = QHBoxLayout()
        model_header.setContentsMargins(0, 0, 0, 0)
        model_header.setSpacing(SPACING["sm"])
        model_title = QLabel("Offline Whisper Models", objectName="depRowTitle", parent=models_card)
        model_hint = QLabel(
            "Managed locally or reused from Subtitle Edit caches",
            objectName="depRowSubtitle",
            parent=models_card,
        )
        model_header.addWidget(model_title)
        model_header.addSpacing(SPACING["sm"])
        model_header.addWidget(model_hint, 1)
        models_layout.addLayout(model_header)

        model_ctrl = QHBoxLayout()
        model_ctrl.setContentsMargins(0, 0, 0, 0)
        model_ctrl.setSpacing(SPACING["sm"])

        self.model_combo = configure_rich_combo(QComboBox(models_card))
        self.model_combo.setMaxVisibleItems(8)
        self.model_combo.setMinimumWidth(180)
        for idx, name in enumerate(MODELS):
            self.model_combo.addItem(name, name)
            set_combo_item_meta(self.model_combo, idx, description=f"Whisper {name} speech model")

        self.download_model_btn = make_button(
            "Download Model",
            variant="secondary",
            icon_name="download",
            icon_size=14,
            parent=models_card,
        )
        self.download_model_btn.clicked.connect(self.download_selected_model)

        self.remove_model_btn = make_button(
            "Remove Cached",
            variant="secondary",
            icon_name="trash-2",
            icon_size=14,
            parent=models_card,
        )
        self.remove_model_btn.clicked.connect(self.remove_selected_model)

        model_ctrl.addWidget(self.model_combo, 1)
        model_ctrl.addWidget(self.download_model_btn)
        model_ctrl.addWidget(self.remove_model_btn)
        models_layout.addLayout(model_ctrl)

        self.model_status_label = QLabel("", objectName="depLightMuted", parent=models_card)
        self.model_status_label.setWordWrap(True)
        self.model_status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        models_layout.addWidget(self.model_status_label)
        layout.addWidget(models_card)

        # 4. Collapsible Diagnostics Drawer (collapsed by default)
        diag_container = QWidget(self)
        diag_wrap = QVBoxLayout(diag_container)
        diag_wrap.setContentsMargins(0, 0, 0, 0)
        diag_wrap.setSpacing(0)

        self.diag_toggle = AnimatedChevronToggle(
            "Diagnostics & Installation Logs",
            diag_container,
            chevron_color=theme_manager().tokens["text_supporting"],
        )
        diag_wrap.addWidget(self.diag_toggle)

        self.diag_body = QFrame(objectName="collapsibleBody", parent=diag_container)
        diag_layout = QVBoxLayout(self.diag_body)
        diag_layout.setContentsMargins(SPACING["md"], SPACING["ms"], SPACING["md"], SPACING["md"])
        diag_layout.setSpacing(SPACING["sm"])

        path_row = QHBoxLayout()
        path_row.setContentsMargins(0, 0, 0, 0)
        path_row.setSpacing(SPACING["sm"])
        path_lbl = QLabel("Runtime Folder", objectName="depRowSubtitle", parent=self.diag_body)
        self.runtime_path_edit = QLineEdit(str(RUNTIME_ROOT), self.diag_body)
        self.runtime_path_edit.setReadOnly(True)
        self.copy_path_btn = make_button("Copy Path", variant="subtle", icon_name="layers", icon_size=13, parent=self.diag_body)
        self.copy_path_btn.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.runtime_path_edit.text()))
        path_row.addWidget(path_lbl)
        path_row.addWidget(self.runtime_path_edit, 1)
        path_row.addWidget(self.copy_path_btn)
        diag_layout.addLayout(path_row)

        diag_btn_row = QHBoxLayout()
        diag_btn_row.setContentsMargins(0, 0, 0, 0)
        diag_btn_row.setSpacing(SPACING["sm"])
        self.copy_diag_btn = make_button("Copy Diagnostics", variant="subtle", icon_name="check-circle", icon_size=13, parent=self.diag_body)
        self.copy_diag_btn.clicked.connect(self._copy_diagnostics)
        self.open_log_btn = make_button("Open Log", variant="subtle", icon_name="external-link", icon_size=13, parent=self.diag_body)
        self.open_log_btn.clicked.connect(self._open_setup_log)
        diag_btn_row.addWidget(self.copy_diag_btn)
        diag_btn_row.addWidget(self.open_log_btn)
        diag_btn_row.addStretch(1)
        diag_layout.addLayout(diag_btn_row)

        self.log_viewer = QPlainTextEdit(objectName="logView", parent=self.diag_body)
        self.log_viewer.setReadOnly(True)
        self.log_viewer.setMinimumHeight(140)
        self.log_viewer.setMaximumHeight(220)
        self.log_viewer.setPlaceholderText("Diagnostic checks and live installation output appear here.")
        diag_layout.addWidget(self.log_viewer)

        self.diag_body.setVisible(False)
        diag_wrap.addWidget(self.diag_body)
        self.diag_toggle.toggled.connect(self._on_diag_toggled)
        layout.addWidget(diag_container)

        layout.addStretch(1)
        self.apply_theme()

    # ------------------------------------------------------------------
    # Lifecycle & Theme
    # ------------------------------------------------------------------

    def _on_diag_toggled(self, expanded: bool) -> None:
        animate_collapsible(self.diag_body, expanded)

    def apply_theme(self, resolved: str = "") -> None:
        del resolved
        tokens = theme_manager().tokens
        self.diag_toggle.set_chevron_color(tokens["text_supporting"])
        sync_button_icon(self.repair_btn, "download", "primary", 14)
        sync_button_icon(self.check_btn, "refresh-cw", "secondary", 14)
        sync_button_icon(self.updates_btn, "arrow-up", "secondary", 14)
        sync_button_icon(self.cancel_btn, "x", "destructive", 14)
        sync_button_icon(self.retry_btn, "refresh-cw", "secondary", 14)
        sync_button_icon(self.download_model_btn, "download", "secondary", 14)
        sync_button_icon(self.remove_model_btn, "trash-2", "secondary", 14)
        sync_button_icon(self.copy_path_btn, "layers", "subtle", 13)
        sync_button_icon(self.copy_diag_btn, "check-circle", "subtle", 13)
        sync_button_icon(self.open_log_btn, "external-link", "subtle", 13)
        for row in self._rows.values():
            row.apply_theme()

    def ensure_loaded(self) -> None:
        current_speech = self._current_speech()
        sig = (
            tuple(sorted(asdict(current_speech).items())),
            self.cloud_only_check.isChecked(),
        )
        if (not self._loaded or sig != getattr(self, "_loaded_sig", None)) and not self.busy:
            self._loaded_sig = sig
            self._loaded = True
            self._start_scan(check_pypi=False)

    def _current_speech(self) -> SpeechSettings:
        return self.speech_settings() if callable(self.speech_settings) else self.speech_settings

    def _on_cloud_only_toggled(self, checked: bool) -> None:
        if self.settings_store is not None:
            self.settings_store.set_cloud_only(bool(checked), debounced=False)
        if self.on_cloud_only_changed is not None:
            self.on_cloud_only_changed(bool(checked))
        self.dependencies_changed.emit()
        if not self.busy:
            self._start_scan(check_pypi=False)

    def _set_busy(self, busy: bool, *, is_stream_install: bool = False) -> None:
        self.busy = busy
        for btn in (self.repair_btn, self.check_btn, self.updates_btn, self.download_model_btn, self.remove_model_btn):
            btn.setEnabled(not busy)
        self.cloud_only_check.setEnabled(not busy)
        self.model_combo.setEnabled(not busy)
        for row in self._rows.values():
            row.set_controls_enabled(not busy)
        self.cancel_btn.setVisible(bool(busy and is_stream_install))
        self.cancel_btn.setEnabled(bool(busy and is_stream_install))
        if busy:
            self.retry_btn.hide()
        elif self._install_failed:
            self.retry_btn.show()
        else:
            self.retry_btn.hide()

    def _append_log(self, text: str) -> None:
        cleaned = redact(text.rstrip())
        if not cleaned:
            return
        self._logs.append(cleaned)
        if len(self._logs) > 800:
            self._logs = self._logs[-600:]
        self.log_viewer.appendPlainText(cleaned)

    def _show_feedback(self, message: str, *, is_error: bool = False) -> None:
        if not message:
            self.feedback_label.hide()
            return
        tokens = theme_manager().tokens
        color = tokens["semantic_danger_fg"] if is_error else tokens["text_secondary"]
        self.feedback_label.setStyleSheet(f"color: {color}; font-weight: 300;")
        self.feedback_label.setText(message)
        self.feedback_label.show()

    # ------------------------------------------------------------------
    # Scanning & Rendering
    # ------------------------------------------------------------------

    @Slot()
    def refresh_async(self) -> None:
        if self.busy:
            return
        self._show_feedback("")
        self._start_scan(check_pypi=False)

    @Slot()
    def check_updates_async(self) -> None:
        if self.busy:
            return
        self._show_feedback("Checking PyPI for latest stable yt-dlp release...")
        self._start_scan(check_pypi=True)

    def _start_scan(self, *, check_pypi: bool) -> None:
        current_speech = self._current_speech()
        self._loaded_sig = (
            tuple(sorted(asdict(current_speech).items())),
            self.cloud_only_check.isChecked(),
        )
        self._loaded = True
        self._set_busy(True)
        self._list_host.hide()
        self._loading.show()
        self.summary_label.setText("Checking installed runtimes and packages...")
        self.overall_chip.setText("Checking")
        self.overall_chip.setProperty("tone", "neutral")
        self.overall_chip.style().unpolish(self.overall_chip)
        self.overall_chip.style().polish(self.overall_chip)

        worker = _ScanWorker(
            current_speech,
            cloud_only=self.cloud_only_check.isChecked(),
            check_pypi=check_pypi,
        )
        thread = QThread(self)
        self._thread = thread
        self._worker = worker
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_scan_finished)
        worker.failed.connect(self._on_scan_failed)
        thread.start()

    def _cleanup_thread(self) -> None:
        if self._thread is not None:
            self._thread.quit()
            self._thread.wait(5000)
            self._thread.deleteLater()
            self._thread = None
        if self._worker is not None:
            self._worker.deleteLater()
            self._worker = None
        self._setup_worker = None

    @Slot(dict)
    def _on_scan_finished(self, payload: dict[str, Any]) -> None:
        self._cleanup_thread()
        self._loading.hide()
        self._list_host.show()
        self._install_failed = False

        sys_info = dict(payload.get("system") or {})
        self._last_sys_info = sys_info
        if sys_info:
            self.compat_label.setText(
                f"{sys_info.get('os', '')}  ·  {sys_info.get('cpu', '')}  ·  "
                f"{sys_info.get('ram', '')}  ·  {sys_info.get('gpu', '')} "
                f"({sys_info.get('accel', '')})  ·  {sys_info.get('disk', '')}"
            )
            if sys_info.get("runtime_root"):
                self.runtime_path_edit.setText(str(sys_info["runtime_root"]))

        pkg_mgr = payload.get("pkg_mgr")
        self._pkg_mgr = pkg_mgr
        if isinstance(pkg_mgr, PackageManagerInfo):
            self.pkg_mgr_label.setText(f"Package installer: {pkg_mgr.summary}")
            self.pkg_mgr_label.show()

        statuses: list[DependencyStatus] = list(payload.get("statuses") or [])
        models: list[dict[str, Any]] = list(payload.get("models") or [])
        self._render_statuses(statuses)
        self._render_models(models)

        update_note = str(payload.get("update_note") or "")
        if update_note:
            self._show_feedback(update_note)
        self._set_busy(False)
        self.dependencies_changed.emit()
        self.idle.emit()

    @Slot(str)
    def _on_scan_failed(self, err: str) -> None:
        self._cleanup_thread()
        self._loading.hide()
        self._list_host.show()
        self._set_busy(False)
        self._show_feedback(f"Dependency scan failed: {err}", is_error=True)
        self._append_log(f"[ERROR] Scan failed: {err}")
        self.idle.emit()

    def _clear_list(self) -> None:
        self._rows.clear()
        while self._list_layout.count():
            item = self._list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _render_statuses(self, statuses: list[DependencyStatus]) -> None:
        self._statuses = statuses
        self._clear_list()

        missing_req = [
            s for s in statuses
            if s.spec.mandatory and s.state in {"Missing", "Corrupted"}
        ]
        installable_missing = [
            s for s in statuses
            if (s.spec.mandatory or s.can_repair) and s.state in {"Missing", "Corrupted"}
        ]
        ready_count = sum(1 for s in statuses if s.state in {"Ready", "Reused existing"})
        optional_count = sum(1 for s in statuses if s.state == "Optional")

        if missing_req:
            names = ", ".join(s.spec.name for s in missing_req[:3])
            suffix = f" (+{len(missing_req) - 3} more)" if len(missing_req) > 3 else ""
            self.summary_label.setText(
                f"{len(missing_req)} required component(s) need attention: {names}{suffix}"
            )
            self.overall_chip.setText(f"{len(missing_req)} Missing")
            self.overall_chip.setProperty("tone", "warning")
            self.repair_btn.setText("Install Missing Dependencies")
            self.repair_btn.setEnabled(True)
        else:
            self.summary_label.setText(
                f"All required components are ready ({ready_count} active · {optional_count} optional)"
            )
            self.overall_chip.setText("Ready")
            self.overall_chip.setProperty("tone", "success")
            self.repair_btn.setText("Verify Setup" if not installable_missing else "Install Missing Dependencies")
        self.overall_chip.style().unpolish(self.overall_chip)
        self.overall_chip.style().polish(self.overall_chip)

        grouped: dict[str, list[DependencyStatus]] = {}
        for status in statuses:
            grouped.setdefault(status.spec.category, []).append(status)

        order = list(CATEGORY_ORDER) + [c for c in grouped if c not in CATEGORY_ORDER]
        first_group = True
        for cat in order:
            items = grouped.get(cat)
            if not items:
                continue
            if not first_group:
                sep = QFrame(objectName="depRowDivider", parent=self._list_host)
                self._list_layout.addWidget(sep)
            first_group = False

            hdr_wrap = QWidget(self._list_host)
            hdr_layout = QHBoxLayout(hdr_wrap)
            hdr_layout.setContentsMargins(SPACING["md"], SPACING["ms"], SPACING["md"], SPACING["xs"])
            hdr_layout.addWidget(
                QLabel(CATEGORY_LABELS.get(cat, cat.replace("_", " ").title()), objectName="depSectionLabel", parent=hdr_wrap)
            )
            self._list_layout.addWidget(hdr_wrap)

            for idx, st in enumerate(items):
                row = _DependencyRowWidget(st, parent=self._list_host)
                row.action_requested.connect(self._on_row_action_requested)
                self._rows[st.spec.id] = row
                self._list_layout.addWidget(row)
                if idx < len(items) - 1:
                    row_div = QFrame(objectName="depRowDivider", parent=self._list_host)
                    self._list_layout.addWidget(row_div)

    def _render_models(self, models: list[dict[str, Any]]) -> None:
        current = self.model_combo.currentData() or DEFAULT_TRANSCRIPTION_MODEL
        installed_models = [m for m in models if m.get("installed")]
        owned_models = [m for m in installed_models if m.get("owned")]

        for idx in range(self.model_combo.count()):
            mid = self.model_combo.itemData(idx)
            row = next((m for m in models if m["id"] == mid), None)
            if row is None:
                continue
            size_txt = format_bytes(int(row.get("size_bytes") or 0))
            if row.get("installed"):
                self.model_combo.setItemText(idx, f"{mid}  ({size_txt} · Ready)")
                set_combo_item_meta(self.model_combo, idx, description=str(row.get("source") or "Installed"))
            else:
                self.model_combo.setItemText(idx, f"{mid}  (~{size_txt})")
                set_combo_item_meta(self.model_combo, idx, description="Click Download Model to install locally")

        if current:
            pos = self.model_combo.findData(current)
            if pos >= 0:
                self.model_combo.setCurrentIndex(pos)

        if self.cloud_only_check.isChecked():
            self.model_status_label.setText(
                f"Cloud-only mode enabled ({len(installed_models)} local model(s) currently cached)."
            )
        elif installed_models:
            names = ", ".join(m["id"] for m in installed_models)
            self.model_status_label.setText(
                f"Ready local models: {names}. {len(owned_models)} stored in AutoClip cache."
            )
        else:
            self.model_status_label.setText(
                "No offline Whisper model cached yet. Download a model above or use Cloud-only mode."
            )

    # ------------------------------------------------------------------
    # Actions: Streaming Install Missing, Single Component, Model Mgmt
    # ------------------------------------------------------------------

    @Slot()
    def repair_missing(self) -> None:
        self.request_install_missing()

    def request_install_missing(self) -> None:
        if self.busy:
            return
        if self.is_job_active():
            QMessageBox.information(
                self,
                "Job In Progress",
                "Finish or cancel active video processing jobs before modifying runtime dependencies.",
            )
            return
        self._install_failed = False
        self._last_metrics = {
            "percent": 0.0,
            "speed_bps": None,
            "downloaded": None,
            "total": None,
            "eta_seconds": None,
            "stage_title": "Preparing dependency installation · Step 1 of 8",
        }
        self._set_busy(True, is_stream_install=True)
        self._show_feedback("")
        self.stage_label.setText(self._last_metrics["stage_title"])
        self.stage_pct_label.setText("0%")
        self.overall_bar.setRange(0, 100)
        self.overall_bar.setValue(0)
        self.metrics_label.setText("Starting setup orchestration...")
        self.stage_card.show()
        self._append_log("--- Starting Missing Dependency Installation ---")

        worker = _SetupStreamWorker(
            cloud_only=self.cloud_only_check.isChecked(),
            repair_only=True,
        )
        thread = QThread(self)
        self._thread = thread
        self._worker = worker
        self._setup_worker = worker
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.event_received.connect(self._on_stream_event)
        worker.log_line.connect(self._append_log)
        worker.finished.connect(self._on_stream_finished)
        thread.start()

    @Slot(dict)
    def _on_stream_event(self, payload: dict[str, Any]) -> None:
        ev = str(payload.get("event") or "")
        if ev == "stage":
            idx = payload.get("stage_index") or 1
            total = payload.get("stage_total") or 8
            name = str(payload.get("name") or payload.get("stage_id") or "Setup")
            detail = str(payload.get("detail") or "")
            title = f"Installing {name} · Step {idx} of {total}"
            self._last_metrics["stage_title"] = title
            self.stage_label.setText(f"{title} — {detail}" if detail else title)
            pct = payload.get("overall_percent")
            if isinstance(pct, (int, float)):
                self.overall_bar.setRange(0, 100)
                self.overall_bar.setValue(max(0, min(100, int(round(float(pct))))))
                self.stage_pct_label.setText(f"{float(pct):.0f}%")

        elif ev == "progress":
            cid = str(payload.get("id") or "")
            state = str(payload.get("state") or "Installing")
            detail = str(payload.get("detail") or "")
            ver = str(payload.get("version") or "")
            idx = payload.get("stage_index")
            total = payload.get("stage_total") or 8
            comp_pct = payload.get("component_percent")
            if comp_pct is None:
                comp_pct = payload.get("percent")
            overall_pct = payload.get("overall_percent")
            downloaded = payload.get("downloaded")
            total_b = payload.get("total")
            speed = payload.get("speed_bps")
            eta = payload.get("eta_seconds")

            if isinstance(overall_pct, (int, float)):
                self.overall_bar.setRange(0, 100)
                self.overall_bar.setValue(max(0, min(100, int(round(float(overall_pct))))))
                self.stage_pct_label.setText(f"{float(overall_pct):.0f}%")

            if isinstance(speed, (int, float)) and speed > 0:
                self._last_metrics["speed_bps"] = float(speed)
            if isinstance(downloaded, (int, float)) and downloaded >= 0:
                self._last_metrics["downloaded"] = int(downloaded)
            if isinstance(total_b, (int, float)) and total_b > 0:
                self._last_metrics["total"] = int(total_b)
            if isinstance(eta, (int, float)) and eta >= 0:
                self._last_metrics["eta_seconds"] = float(eta)

            if idx:
                target_label = self._rows[cid].status.spec.name if cid in self._rows else (cid or "dependencies")
                self.stage_label.setText(f"{state} {target_label} · Step {idx} of {total}")

            metric_parts: list[str] = []
            if self._last_metrics["downloaded"] is not None and self._last_metrics["total"]:
                metric_parts.append(
                    f"{format_bytes(self._last_metrics['downloaded'])} / {format_bytes(self._last_metrics['total'])}"
                )
            if self._last_metrics["speed_bps"]:
                metric_parts.append(f"{format_bytes(self._last_metrics['speed_bps'])}/s")
            eta_txt = _human_eta(self._last_metrics["eta_seconds"])
            if eta_txt:
                metric_parts.append(eta_txt)
            if metric_parts:
                self.metrics_label.setText(" · ".join(metric_parts))
            elif detail:
                self.metrics_label.setText(detail)

            if cid in self._rows:
                self._rows[cid].update_live_progress(
                    state=state,
                    detail=detail,
                    percent=float(comp_pct) if isinstance(comp_pct, (int, float)) else None,
                    version=ver,
                    speed_bps=float(speed) if isinstance(speed, (int, float)) else None,
                    downloaded=int(downloaded) if isinstance(downloaded, (int, float)) else None,
                    total=int(total_b) if isinstance(total_b, (int, float)) else None,
                    eta_seconds=float(eta) if isinstance(eta, (int, float)) else None,
                )

    @Slot(dict)
    def _on_stream_finished(self, result: dict[str, Any]) -> None:
        self._cleanup_thread()
        ok = bool(result.get("ok"))
        cancelled = bool(result.get("cancelled"))
        err = str(result.get("error") or "")

        if ok:
            self._install_failed = False
            self.overall_bar.setRange(0, 100)
            self.overall_bar.setValue(100)
            self.stage_pct_label.setText("100%")
            self.stage_label.setText("Dependencies installed and verified.")
            self.metrics_label.setText(
                f"Completed in {result.get('duration_seconds', 0)}s" if "duration_seconds" in result else "Complete"
            )
            self._show_feedback("Missing dependencies installed successfully.")
            self._set_busy(False)
            self._start_scan(check_pypi=False)
            return

        self._install_failed = True
        self._set_busy(False)
        if cancelled:
            self.stage_label.setText("Installation cancelled.")
            self.metrics_label.setText("Click Retry to resume or install remaining components.")
            self._show_feedback("Installation cancelled.", is_error=False)
        else:
            self.stage_label.setText("Installation failed.")
            self.metrics_label.setText(err or "See Diagnostics for full setup log details.")
            self._show_feedback(err or "Dependency installation failed.", is_error=True)
            self._append_log(f"[ERROR] {err}")
        self.retry_btn.show()
        self.dependencies_changed.emit()
        self.idle.emit()

    @Slot(str, str)
    def _on_row_action_requested(self, component_id: str, action_kind: str) -> None:
        if action_kind == "update" and component_id == "yt_dlp":
            self.update_yt_dlp_async()
            return
        self._run_component_action(component_id)

    def _run_component_action(self, component_id: str) -> None:
        if self.busy:
            return
        if self.is_job_active():
            QMessageBox.information(self, "Job In Progress", "Cancel or wait for active video jobs before repairing components.")
            return
        row = self._rows.get(component_id)
        label = row.status.spec.name if row is not None else component_id
        self._install_failed = False
        self._set_busy(True)
        self.stage_label.setText(f"Installing {label}...")
        self.stage_pct_label.setText("")
        self.overall_bar.setRange(0, 0)
        self.metrics_label.setText("Working in background...")
        self.stage_card.show()
        if row is not None:
            row.update_live_progress(state="Installing", detail=f"Working on {label}...", percent=None)
        self._start_action(
            lambda: repair_component(
                component_id,
                is_job_active=self.is_job_active,
                cloud_only=self.cloud_only_check.isChecked(),
            )
        )

    @Slot()
    def update_yt_dlp_async(self) -> None:
        if self.busy:
            return
        if self.is_job_active():
            QMessageBox.information(self, "Job In Progress", "Wait for active jobs to finish before updating yt-dlp.")
            return
        self._set_busy(True)
        self.stage_label.setText("Updating yt-dlp...")
        self.stage_pct_label.setText("")
        self.overall_bar.setRange(0, 0)
        self.metrics_label.setText("Installing latest stable yt-dlp from PyPI...")
        self.stage_card.show()
        if "yt_dlp" in self._rows:
            self._rows["yt_dlp"].update_live_progress(state="Installing", detail="Updating yt-dlp...", percent=None)

        def _do_update() -> str:
            res = update_yt_dlp(is_job_active=self.is_job_active)
            return f"Updated yt-dlp to {res['installed_version']} (verified)."

        self._start_action(_do_update)

    @Slot()
    def download_selected_model(self) -> None:
        if self.busy:
            return
        speech = self._current_speech()
        name = str(self.model_combo.currentData() or DEFAULT_TRANSCRIPTION_MODEL)
        self._set_busy(True)
        self.stage_label.setText(f"Downloading Whisper {name}...")
        self.stage_pct_label.setText("")
        self.overall_bar.setRange(0, 0)
        self.metrics_label.setText("Downloading verified local speech model...")
        self.stage_card.show()

        def _do_dl() -> str:
            path = download_whisper_model_checked(name, speech)
            return f"Whisper {name} ready at {path.name}."

        self._start_action(_do_dl)

    @Slot()
    def remove_selected_model(self) -> None:
        if self.busy:
            return
        name = str(self.model_combo.currentData() or DEFAULT_TRANSCRIPTION_MODEL)
        if remove_owned_whisper_model(name):
            self._show_feedback(f"Removed cached AutoClip model '{name}'.")
            self._start_scan(check_pypi=False)
        else:
            QMessageBox.information(
                self,
                "External or Absent Model",
                f"Model '{name}' is either not downloaded or belongs to an external Subtitle Edit folder (preserved safely).",
            )

    def _start_action(self, fn: Callable[[], str]) -> None:
        worker = _ActionWorker(fn)
        thread = QThread(self)
        self._thread = thread
        self._worker = worker
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_action_finished)
        worker.failed.connect(self._on_action_failed)
        thread.start()

    @Slot(str)
    def _on_action_finished(self, message: str) -> None:
        self._cleanup_thread()
        self.overall_bar.setRange(0, 100)
        self.overall_bar.setValue(100)
        self.stage_pct_label.setText("100%")
        self.stage_label.setText(message)
        self.metrics_label.setText("Completed")
        self._show_feedback(message)
        self._append_log(message)
        self._set_busy(False)
        self._start_scan(check_pypi=False)

    @Slot(str)
    def _on_action_failed(self, err: str) -> None:
        self._cleanup_thread()
        self.overall_bar.setRange(0, 100)
        self._install_failed = True
        self._set_busy(False)
        self.stage_label.setText("Action failed")
        self.metrics_label.setText(err)
        self._show_feedback(err, is_error=True)
        self._append_log(f"[ERROR] {err}")
        self.retry_btn.show()
        self.idle.emit()

    @Slot()
    def request_cancel(self) -> None:
        if self._setup_worker is not None:
            self._setup_worker.cancel()
            self.cancel_btn.setEnabled(False)
            self.stage_label.setText("Cancelling installation...")

    # ------------------------------------------------------------------
    # Diagnostics Helpers
    # ------------------------------------------------------------------

    @Slot()
    def _copy_diagnostics(self) -> None:
        payload = {
            "system": self._last_sys_info,
            "cloud_only": self.cloud_only_check.isChecked(),
            "package_manager": self._pkg_mgr.summary if self._pkg_mgr else "unknown",
            "statuses": [
                {
                    "id": s.spec.id,
                    "state": s.state,
                    "version": s.installed_version,
                    "detail": s.detail,
                }
                for s in self._statuses
            ],
            "recent_logs": self._logs[-40:],
        }
        QGuiApplication.clipboard().setText(redact(json.dumps(payload, indent=2, ensure_ascii=False)))
        self._show_feedback("Copied redacted dependency diagnostics to clipboard.")

    @Slot()
    def _open_setup_log(self) -> None:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        candidates = [LOG_DIR / "setup.log", LOG_DIR / "launcher.log", LOG_DIR / "autoclip.log"]
        target = next((p for p in candidates if p.is_file()), LOG_DIR)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
