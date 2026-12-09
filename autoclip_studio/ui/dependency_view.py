"""Consolidated Dependencies & Runtime Manager view inside Settings -> Dependencies."""
from __future__ import annotations

import importlib.metadata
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

from PySide6.QtCore import QEasingCurve, QObject, QPropertyAnimation, QSize, Qt, QThread, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from ..config import SettingsStore
from ..dependencies import (
    CATEGORY_ORDER, DependencyStatus, PackageManagerInfo,
    check_yt_dlp_update, detect_package_manager, download_whisper_model_checked,
    format_bytes, inspect_all_dependencies, inspect_whisper_models,
    remove_owned_whisper_model, repair_component, update_yt_dlp, validate_yt_dlp,
)
from ..diagnostics import redact
from ..models import DEFAULT_TRANSCRIPTION_MODEL
from ..paths import APP_ROOT, LOG_DIR, MODEL_CACHE, RUNTIME_ROOT
from ..platform_utils import subprocess_creation_flags
from ..speech_engine import MODELS, SpeechSettings, gpu_info
from .components import InlineMessage, make_button, sync_button_icon
from .dropdown import configure_rich_combo, set_combo_item_meta
from .icons import lucide_icon
from .motion import AnimatedChevronToggle, BusySpinner, MOTION, animate_collapsible, prefers_reduced_motion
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

_ACTIVE_STATES = {"Checking", "Queued", "Downloading", "Installing", "Verifying"}
_NON_CANCELLABLE_STATES = {"Installing", "Verifying"}


def normalize_dependency_state(
    raw_state: str,
    *,
    update_available: bool = False,
    detail: str = "",
    mandatory: bool = True,
) -> str:
    """Single source of truth mapping backend/stream states to canonical UI dependency states."""
    s = (raw_state or "").strip()
    low = s.lower()
    detail_low = (detail or "").lower()

    if low in {"checking"}:
        return "Checking"
    if low in {"queued"}:
        return "Queued"
    if low in {"downloading"}:
        return "Downloading"
    if low in {"installing", "extracting", "configuring"}:
        return "Installing"
    if low in {"verifying"}:
        return "Verifying"
    if low in {"failed", "corrupted"}:
        return "Failed"
    if low in {"skipped"} or ("skipped" in detail_low) or ("not needed" in detail_low) or (
        low == "optional" and ("cloud" in detail_low or "cpu" in detail_low or "unavailable" in detail_low)
    ):
        return "Skipped"
    if low in {"missing", "not installed"}:
        return "Not Installed"
    if low == "optional":
        return "Not Installed" if not mandatory else "Not Installed"
    if low in {"update available"}:
        return "Update Available"
    if low in {"ready", "reused existing", "reused existing installation"}:
        return "Update Available" if update_available else "Ready"
    return s or "Not Installed"


def _tone_for_state(state: str) -> str:
    if state in {"Ready", "Reused existing", "Reused Existing Installation"}:
        return "success"
    if state in {"Checking", "Queued", "Downloading", "Installing", "Verifying"}:
        return "info"
    if state in {"Not Installed", "Missing", "Update Available", "Optional"}:
        return "warning"
    if state in {"Failed", "Corrupted"}:
        return "danger"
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
    finished = Signal(int, dict)
    failed = Signal(int, str)

    def __init__(
        self,
        run_id: int,
        speech_settings: SpeechSettings,
        *,
        cloud_only: bool,
        check_pypi: bool = False,
    ) -> None:
        super().__init__()
        self.run_id = run_id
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
            self.finished.emit(self.run_id, {
                "system": sys_compat,
                "pkg_mgr": pkg_mgr,
                "statuses": statuses,
                "models": models,
                "update_note": update_note,
            })
        except Exception as exc:
            self.failed.emit(self.run_id, redact(str(exc)))


class _VerifyWorker(QObject):
    """Non-mutating verification worker checking paths, executables, packages, and hardware acceleration."""

    progress = Signal(int, dict)
    log_line = Signal(int, str)
    finished = Signal(int, dict)
    failed = Signal(int, str)

    def __init__(
        self,
        run_id: int,
        speech_settings: SpeechSettings,
        *,
        cloud_only: bool,
    ) -> None:
        super().__init__()
        self.run_id = run_id
        self.speech_settings = speech_settings
        self.cloud_only = cloud_only
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    @Slot()
    def run(self) -> None:
        try:
            started = time.monotonic()
            sys_compat = _probe_system_compatibility_snapshot()
            pkg_mgr = detect_package_manager()
            statuses = inspect_all_dependencies(
                speech_settings=self.speech_settings,
                cloud_only=self.cloud_only,
            )
            total = max(1, len(statuses))
            models = inspect_whisper_models(self.speech_settings)

            self.log_line.emit(self.run_id, "--- Starting Setup Verification (read-only) ---")
            self.log_line.emit(
                self.run_id,
                f"System: {sys_compat['os']} · {sys_compat['cpu']} · {sys_compat['gpu']} ({sys_compat['accel']})",
            )

            verified_statuses: list[DependencyStatus] = []
            counts = {"ready": 0, "skipped": 0, "missing": 0, "failed": 0, "updates": 0}

            for idx, st in enumerate(statuses):
                if self._cancel.is_set():
                    self.finished.emit(self.run_id, {
                        "cancelled": True,
                        "system": sys_compat,
                        "pkg_mgr": pkg_mgr,
                        "statuses": statuses,
                        "models": models,
                    })
                    return

                cid = st.spec.id
                base_pct = (idx / total) * 100.0
                self.progress.emit(self.run_id, {
                    "id": cid,
                    "name": st.spec.name,
                    "state": "Verifying",
                    "detail": f"Verifying {st.spec.name}...",
                    "checked": idx,
                    "total_checks": total,
                    "overall_percent": base_pct,
                })

                # Deep check for critical tools without mutating anything
                updated_st = st
                if cid == "yt_dlp" and st.state in {"Ready", "Reused existing"}:
                    ok, ver_or_err = validate_yt_dlp()
                    if not ok:
                        updated_st = DependencyStatus(
                            st.spec, "Corrupted", st.installed_version, st.resolved_path, st.size_bytes,
                            False, f"YouTube extractor check failed: {ver_or_err}",
                            compatibility="Incompatible", error_detail=ver_or_err, can_repair=True,
                        )
                    else:
                        updated_st = DependencyStatus(
                            st.spec, st.state, ver_or_err, st.resolved_path, st.size_bytes,
                            st.update_available, f"yt-dlp {ver_or_err} CLI & extractor verified",
                            st.reused_existing, st.available_version, st.compatibility,
                            st.can_update, st.can_repair, st.can_install,
                        )
                elif cid == "python_packages" and st.state == "Ready":
                    try:
                        importlib.metadata.version("PySide6")
                    except importlib.metadata.PackageNotFoundError as exc:
                        updated_st = DependencyStatus(
                            st.spec, "Missing", st.installed_version, st.resolved_path, st.size_bytes,
                            False, f"Core package check failed: {exc}",
                            compatibility="Incompatible", error_detail=str(exc), can_repair=True,
                        )

                ui_state = normalize_dependency_state(
                    updated_st.state,
                    update_available=updated_st.update_available,
                    detail=updated_st.detail,
                    mandatory=updated_st.spec.mandatory,
                )
                if ui_state == "Ready":
                    counts["ready"] += 1
                elif ui_state == "Update Available":
                    counts["updates"] += 1
                    counts["ready"] += 1
                elif ui_state == "Skipped":
                    counts["skipped"] += 1
                elif ui_state == "Failed":
                    counts["failed"] += 1
                else:
                    counts["missing"] += 1

                verified_statuses.append(updated_st)
                done_pct = ((idx + 1) / total) * 100.0
                self.log_line.emit(
                    self.run_id,
                    f"[VERIFY] {updated_st.spec.name}: {ui_state}"
                    + (f" ({updated_st.installed_version})" if updated_st.installed_version not in {"", "—"} else "")
                    + f" — {updated_st.detail}",
                )
                self.progress.emit(self.run_id, {
                    "id": cid,
                    "name": updated_st.spec.name,
                    "state": ui_state,
                    "detail": updated_st.detail,
                    "version": updated_st.installed_version,
                    "checked": idx + 1,
                    "total_checks": total,
                    "overall_percent": done_pct,
                })

            duration = round(time.monotonic() - started, 2)
            self.finished.emit(self.run_id, {
                "cancelled": False,
                "duration_seconds": duration,
                "counts": counts,
                "system": sys_compat,
                "pkg_mgr": pkg_mgr,
                "statuses": verified_statuses,
                "models": models,
            })
        except Exception as exc:
            self.failed.emit(self.run_id, redact(str(exc)))


class _ActionWorker(QObject):
    progress = Signal(int, dict)
    finished = Signal(int, str)
    failed = Signal(int, str)

    def __init__(self, run_id: int, fn: Callable[[Callable[[dict[str, Any]], None]], str]) -> None:
        super().__init__()
        self.run_id = run_id
        self.fn = fn

    @Slot()
    def run(self) -> None:
        try:
            res = self.fn(lambda payload: self.progress.emit(self.run_id, payload))
            self.finished.emit(self.run_id, res)
        except Exception as exc:
            self.failed.emit(self.run_id, redact(str(exc)))


class _SetupStreamWorker(QObject):
    """Streams live unbuffered JSON progress events from scripts/setup.py without blocking Qt UI."""

    event_received = Signal(int, dict)
    log_line = Signal(int, str)
    finished = Signal(int, dict)

    def __init__(self, run_id: int, *, cloud_only: bool, repair_only: bool = True) -> None:
        super().__init__()
        self.run_id = run_id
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
            self.finished.emit(self.run_id, {"ok": False, "cancelled": False, "error": "scripts/setup.py was not found."})
            return

        py_exe = Path(sys.executable)
        if os.name == "nt" and py_exe.name.lower() == "pythonw.exe":
            console_py = py_exe.with_name("python.exe")
            if console_py.is_file():
                py_exe = console_py

        args = [str(py_exe), "-u", str(setup_py), "--json-progress", "--no-tests"]
        if self.repair_only:
            args.append("--repair-only")
        if self.cloud_only:
            args.append("--cloud-only")

        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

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
                env=env,
                creationflags=subprocess_creation_flags(),
            )
        except OSError as exc:
            self.finished.emit(self.run_id, {"ok": False, "cancelled": False, "error": redact(str(exc))})
            return

        with self._lock:
            self._proc = proc

        complete_payload: dict[str, Any] | None = None
        last_line = ""
        try:
            assert proc.stdout is not None
            for raw in iter(proc.stdout.readline, ""):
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
                        self.log_line.emit(self.run_id, line)
                    else:
                        if isinstance(payload, dict) and "event" in payload:
                            self.event_received.emit(self.run_id, payload)
                            if payload.get("event") == "complete":
                                complete_payload = payload
                            elif payload.get("event") == "log" and payload.get("message"):
                                self.log_line.emit(self.run_id, f"[{payload.get('level', 'INFO')}] {payload['message']}")
                            continue
                last_line = line
                self.log_line.emit(self.run_id, line)

            if self._cancel.is_set():
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2)
                self.finished.emit(self.run_id, {"ok": False, "cancelled": True, "error": "Operation cancelled by user."})
                return

            rc = proc.wait(timeout=15)
            if complete_payload is not None:
                result = dict(complete_payload)
                result.setdefault("ok", rc == 0)
                result["cancelled"] = False
                self.finished.emit(self.run_id, result)
            elif rc == 0:
                self.finished.emit(self.run_id, {"ok": True, "cancelled": False})
            else:
                self.finished.emit(self.run_id, {
                    "ok": False,
                    "cancelled": False,
                    "error": last_line or f"Setup process exited with code {rc}.",
                })
        except Exception as exc:
            self.finished.emit(self.run_id, {"ok": False, "cancelled": self._cancel.is_set(), "error": redact(str(exc))})
        finally:
            with self._lock:
                if proc.poll() is None:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                self._proc = None


class _DependencyRowWidget(QWidget):
    """Compact separator-friendly dependency row supporting in-place updates without rebuild flicker."""

    action_requested = Signal(str, str)  # component_id, action_kind ("install" | "update" | "repair")

    def __init__(self, status: DependencyStatus, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("depRow")
        self.status = status
        self.component_id = status.spec.id
        self._active = False
        self._current_state = ""
        self._current_tone = ""
        self._current_action_kind = ""
        self._dl_cache: dict[str, Any] = {}

        root = QHBoxLayout(self)
        root.setContentsMargins(SPACING["md"], SPACING["sm"] + 2, SPACING["md"], SPACING["sm"] + 2)
        root.setSpacing(SPACING["ms"])

        self.icon_label = QLabel(self)
        self.icon_label.setFixedSize(18, 18)
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignTop)

        center = QVBoxLayout()
        center.setContentsMargins(0, 0, 0, 0)
        center.setSpacing(2)

        self.name_label = QLabel(status.spec.name, objectName="depRowTitle", parent=self)
        self.name_label.setWordWrap(True)
        self.name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        center.addWidget(self.name_label)

        self.detail_label = QLabel(status.detail or "", objectName="depRowSubtitle", parent=self)
        self.detail_label.setWordWrap(True)
        self.detail_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        center.addWidget(self.detail_label)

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

        self.version_label = QLabel("", objectName="depLightMuted", parent=self)
        right.addWidget(self.version_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.state_badge = QLabel("", objectName="statusChip", parent=self)
        right.addWidget(self.state_badge, 0, Qt.AlignmentFlag.AlignVCenter)

        self.action_btn = make_button("", variant="secondary", parent=self)
        self.action_btn.setObjectName("depRowAction")
        self.action_btn.clicked.connect(self._on_action_clicked)
        self.action_btn.hide()
        right.addWidget(self.action_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        root.addLayout(right, 0)
        self.apply_status(status)

    def _on_action_clicked(self) -> None:
        if self._current_action_kind:
            self.action_requested.emit(self.component_id, self._current_action_kind)

    def _set_badge(self, state: str) -> None:
        tone = _tone_for_state(state)
        if self.state_badge.text() != state:
            self.state_badge.setText(state)
        if self._current_tone != tone:
            self._current_tone = tone
            self.state_badge.setProperty("tone", tone)
            self.state_badge.style().unpolish(self.state_badge)
            self.state_badge.style().polish(self.state_badge)

    def _set_version(self, version: str) -> None:
        ver = version if version and version not in {"—", "Not installed", "Not downloaded"} else ""
        if len(ver) > 22:
            ver = ver[:19] + "…"
        if self.version_label.text() != ver:
            self.version_label.setText(ver)
        self.version_label.setVisible(bool(ver))

    def _sync_action_button(self, status: DependencyStatus, ui_state: str) -> None:
        action_label = ""
        action_kind = ""
        if ui_state == "Failed":
            action_label, action_kind = "Retry", "repair"
        elif status.can_update and ui_state == "Update Available":
            action_label, action_kind = "Update", "update"
        elif status.can_repair and ui_state in {"Not Installed", "Failed"}:
            action_label = "Install" if ui_state == "Not Installed" else "Retry"
            action_kind = "repair"
        elif status.can_install and ui_state in {"Not Installed"}:
            action_label, action_kind = "Install", "install"

        self._current_action_kind = action_kind
        if action_label:
            if self.action_btn.text() != action_label:
                self.action_btn.setText(action_label)
            self.action_btn.setVisible(True)
        else:
            self.action_btn.setVisible(False)

    def apply_status(self, status: DependencyStatus) -> None:
        """Update row widgets in place from a DependencyStatus without destroying the widget."""
        self.status = status
        ui_state = normalize_dependency_state(
            status.state,
            update_available=status.update_available,
            detail=status.detail,
            mandatory=status.spec.mandatory,
        )
        self._current_state = ui_state
        self._active = ui_state in _ACTIVE_STATES
        self._dl_cache.clear()
        if self.name_label.text() != status.spec.name:
            self.name_label.setText(status.spec.name)
        if self.detail_label.text() != (status.detail or ""):
            self.detail_label.setText(status.detail or "")
        self._set_version(status.installed_version)
        self._set_badge(ui_state)
        self._sync_action_button(status, ui_state)
        self.row_bar.hide()
        self.row_bar.setRange(0, 100)
        self.apply_theme()

    def apply_theme(self, _resolved: str = "") -> None:
        tokens = theme_manager().tokens
        icon_name = _CATEGORY_ICONS.get(self.status.spec.category, "layers")
        st = self._current_state
        if self._active:
            color = tokens["semantic_info"]
        elif st == "Failed":
            color = tokens["semantic_danger_fg"]
        elif st in {"Not Installed", "Update Available"}:
            color = tokens["semantic_warning"]
        elif st == "Ready":
            color = tokens["semantic_success"]
        else:
            color = tokens["text_supporting"]
        self.icon_label.setPixmap(
            lucide_icon(icon_name, color, 16).pixmap(QSize(16, 16), self.devicePixelRatioF())
        )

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
        ui_state = normalize_dependency_state(state, detail=detail, mandatory=self.status.spec.mandatory)
        prev_state = self._current_state
        self._current_state = ui_state
        active = ui_state in _ACTIVE_STATES
        self._active = active

        if ui_state != prev_state:
            self._dl_cache.clear()

        self._set_badge(ui_state)
        if version:
            self._set_version(version)

        if ui_state == "Downloading":
            if downloaded is not None and downloaded >= 0:
                self._dl_cache["downloaded"] = downloaded
            if total is not None and total > 0:
                self._dl_cache["total"] = total
            if speed_bps is not None and speed_bps > 0:
                self._dl_cache["speed_bps"] = speed_bps
            if eta_seconds is not None and eta_seconds >= 0:
                self._dl_cache["eta_seconds"] = eta_seconds
            if percent is not None:
                self._dl_cache["percent"] = percent

            d_val = self._dl_cache.get("downloaded")
            t_val = self._dl_cache.get("total")
            s_val = self._dl_cache.get("speed_bps")
            e_val = self._dl_cache.get("eta_seconds")
            p_val = self._dl_cache.get("percent")
            if p_val is None and d_val is not None and t_val:
                p_val = min(100.0, (d_val / t_val) * 100.0)
        else:
            d_val = t_val = s_val = e_val = None
            p_val = percent

        parts: list[str] = []
        if detail:
            parts.append(detail)
        if ui_state == "Downloading":
            if d_val is not None and t_val:
                parts.append(f"{format_bytes(d_val)} / {format_bytes(t_val)}")
            elif d_val is not None and d_val > 0:
                parts.append(f"{format_bytes(d_val)} downloaded")
            if s_val and s_val > 0:
                parts.append(f"{format_bytes(s_val)}/s")
            eta_str = _human_eta(e_val)
            if eta_str:
                parts.append(eta_str)

        new_detail = " · ".join(parts)
        if new_detail and self.detail_label.text() != new_detail:
            self.detail_label.setText(new_detail)

        if active:
            if not self.row_bar.isVisible():
                self.row_bar.show()
            if p_val is None or ui_state in {"Checking", "Queued", "Verifying"}:
                if self.row_bar.maximum() != 0:
                    self.row_bar.setRange(0, 0)
            else:
                if self.row_bar.maximum() != 100:
                    self.row_bar.setRange(0, 100)
                target_v = max(0, min(100, int(round(p_val))))
                if self.row_bar.value() != target_v:
                    self.row_bar.setValue(target_v)
        else:
            if self.row_bar.isVisible():
                self.row_bar.hide()
            if self.row_bar.maximum() != 100:
                self.row_bar.setRange(0, 100)

        if ui_state != prev_state:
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
        self._active_run_id = 0
        self._thread: QThread | None = None
        self._worker: QObject | None = None
        self._setup_worker: _SetupStreamWorker | None = None
        self._verify_worker: _VerifyWorker | None = None
        self._rows: dict[str, _DependencyRowWidget] = {}
        self._row_signature: tuple[tuple[str, str], ...] = ()
        self._statuses: list[DependencyStatus] = []
        self._pkg_mgr: PackageManagerInfo | None = None
        self._last_sys_info: dict[str, str] = {}
        self._last_metrics: dict[str, Any] = {
            "component_id": "",
            "state": "",
            "percent": None,
            "speed_bps": None,
            "downloaded": None,
            "total": None,
            "eta_seconds": None,
            "stage_title": "",
        }
        self._last_ui_paint_ts = 0.0
        self._can_cancel_phase = True
        self._cancel_requested = False
        self._has_missing_required = False
        self._last_error_text = ""
        self._logs: list[str] = []
        self._install_failed = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING["ms"])

        # 1. Compact System Compatibility & Actions Card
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
        self.overall_chip.setProperty("tone", "info")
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

        # Single Cloud-Only Transcription Toggle (global checkbox styling)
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

        # Contextual Action Toolbar
        btn_host = QWidget(summary_card)
        btn_host.setObjectName("depRow")
        btn_row = FlowLayout(btn_host, spacing=SPACING["sm"])
        btn_row.setContentsMargins(0, SPACING["xs"], 0, 0)

        self.repair_btn = make_button(
            "Install Missing",
            variant="primary",
            icon_name="download",
            icon_size=14,
            parent=summary_card,
        )
        self.repair_btn.clicked.connect(self._on_primary_action)

        self.verify_btn = make_button(
            "Verify Setup",
            variant="secondary",
            icon_name="check-circle",
            icon_size=14,
            parent=summary_card,
        )
        self.verify_btn.clicked.connect(self.verify_setup_async)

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

        self.update_ytdlp_btn = make_button(
            "Update yt-dlp",
            variant="primary",
            icon_name="arrow-up",
            icon_size=14,
            parent=summary_card,
        )
        self.update_ytdlp_btn.clicked.connect(self.update_yt_dlp_async)
        self.update_ytdlp_btn.hide()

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
            "Retry Failed",
            variant="secondary",
            icon_name="refresh-cw",
            icon_size=14,
            parent=summary_card,
        )
        self.retry_btn.clicked.connect(self.request_install_missing)
        self.retry_btn.hide()

        btn_row.addWidget(self.repair_btn)
        btn_row.addWidget(self.verify_btn)
        btn_row.addWidget(self.check_btn)
        btn_row.addWidget(self.updates_btn)
        btn_row.addWidget(self.update_ytdlp_btn)
        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.retry_btn)
        summary_layout.addWidget(btn_host)

        # Dynamic Stage & Live Progress Banner (hidden when idle)
        self.stage_card = QFrame(objectName="depStageCard", parent=summary_card)
        stage_layout = QVBoxLayout(self.stage_card)
        stage_layout.setContentsMargins(SPACING["ms"], SPACING["sm"], SPACING["ms"], SPACING["sm"])
        stage_layout.setSpacing(SPACING["xs"])

        stage_top = QHBoxLayout()
        stage_top.setContentsMargins(0, 0, 0, 0)
        stage_top.setSpacing(SPACING["sm"])
        self.stage_spinner = BusySpinner()
        self.stage_spinner.hide()
        self.stage_label = QLabel("Preparing...", objectName="depStageTitle", parent=self.stage_card)
        self.stage_label.setWordWrap(True)
        self.stage_pct_label = QLabel("", objectName="depStageMetrics", parent=self.stage_card)
        stage_top.addWidget(self.stage_spinner, 0, Qt.AlignmentFlag.AlignVCenter)
        stage_top.addWidget(self.stage_label, 1)
        stage_top.addWidget(self.stage_pct_label, 0, Qt.AlignmentFlag.AlignRight)
        stage_layout.addLayout(stage_top)

        self.overall_bar = QProgressBar(objectName="depOverallBar", parent=self.stage_card)
        self.overall_bar.setRange(0, 100)
        self.overall_bar.setTextVisible(False)
        self.overall_bar.setFixedHeight(6)
        self._bar_anim = QPropertyAnimation(self.overall_bar, b"value", self)
        self._bar_anim.setDuration(MOTION.fast_ms)
        self._bar_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        stage_layout.addWidget(self.overall_bar)

        self.metrics_label = QLabel("", objectName="depStageMetrics", parent=self.stage_card)
        self.metrics_label.setWordWrap(True)
        stage_layout.addWidget(self.metrics_label)

        self.stage_card.hide()
        summary_layout.addWidget(self.stage_card)

        # Inline feedback & error banner (no modal spam)
        self.feedback_banner = InlineMessage(parent=summary_card)
        self.feedback_banner.hide()
        self.copy_error_btn = make_button("Copy Error", variant="subtle", icon_name="layers", icon_size=13, parent=self.feedback_banner)
        self.copy_error_btn.setObjectName("depRowAction")
        self.copy_error_btn.clicked.connect(self._copy_last_error)
        self.copy_error_btn.hide()
        if isinstance(self.feedback_banner.layout(), QHBoxLayout):
            self.feedback_banner.layout().addWidget(self.copy_error_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        summary_layout.addWidget(self.feedback_banner)

        # Compatibility attribute alias for existing consumers
        self.feedback_label = self.feedback_banner.title_label

        layout.addWidget(summary_card)

        # Loading indicator (hidden once first scan completes)
        self._loading = QLabel("Inspecting local environment and tools...", objectName="depLightMuted", parent=self)
        self._loading.setWordWrap(True)
        layout.addWidget(self._loading)

        # 2. Compact Separator-Divided Dependency List Surface (Required & Optional)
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
        repair_variant = "primary" if self._has_missing_required else "secondary"
        verify_variant = "secondary" if self._has_missing_required else "primary"
        sync_button_icon(self.repair_btn, "download", repair_variant, 14)
        sync_button_icon(self.verify_btn, "check-circle", verify_variant, 14)
        sync_button_icon(self.check_btn, "refresh-cw", "secondary", 14)
        sync_button_icon(self.updates_btn, "arrow-up", "secondary", 14)
        sync_button_icon(self.update_ytdlp_btn, "arrow-up", "primary", 14)
        sync_button_icon(self.cancel_btn, "x", "destructive", 14)
        sync_button_icon(self.retry_btn, "refresh-cw", "secondary", 14)
        sync_button_icon(self.download_model_btn, "download", "secondary", 14)
        sync_button_icon(self.remove_model_btn, "trash-2", "secondary", 14)
        sync_button_icon(self.copy_path_btn, "layers", "subtle", 13)
        sync_button_icon(self.copy_diag_btn, "check-circle", "subtle", 13)
        sync_button_icon(self.open_log_btn, "external-link", "subtle", 13)
        sync_button_icon(self.copy_error_btn, "layers", "subtle", 13)
        for row in self._rows.values():
            row.apply_theme()

    def ensure_loaded(self) -> None:
        if self.busy:
            return
        current_speech = self._current_speech()
        sig = (
            tuple(sorted(asdict(current_speech).items())),
            self.cloud_only_check.isChecked(),
        )
        if not self._loaded or sig != getattr(self, "_loaded_sig", None):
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

    def _set_overall_chip(self, text: str, tone: str) -> None:
        if self.overall_chip.text() != text:
            self.overall_chip.setText(text)
        if self.overall_chip.property("tone") != tone:
            self.overall_chip.setProperty("tone", tone)
            self.overall_chip.style().unpolish(self.overall_chip)
            self.overall_chip.style().polish(self.overall_chip)

    def _set_overall_progress(self, percent: float | None, *, indeterminate: bool = False) -> None:
        if indeterminate or percent is None:
            self._bar_anim.stop()
            if self.overall_bar.maximum() != 0:
                self.overall_bar.setRange(0, 0)
            if self.stage_pct_label.text() != "":
                self.stage_pct_label.setText("")
            return
        target = max(0, min(100, int(round(float(percent)))))
        if self.overall_bar.maximum() != 100:
            self.overall_bar.setRange(0, 100)
        pct_txt = f"{target}%"
        if self.stage_pct_label.text() != pct_txt:
            self.stage_pct_label.setText(pct_txt)
        if prefers_reduced_motion() or not self.isVisible() or abs(target - self.overall_bar.value()) <= 1:
            self._bar_anim.stop()
            self.overall_bar.setValue(target)
        else:
            self._bar_anim.stop()
            self._bar_anim.setStartValue(self.overall_bar.value())
            self._bar_anim.setEndValue(target)
            self._bar_anim.start()

    def _set_cancel_phase(self, cancellable: bool, *, reason: str = "") -> None:
        self._can_cancel_phase = cancellable
        if self.cancel_btn.isVisible():
            self.cancel_btn.setEnabled(cancellable and not self._cancel_requested)
            self.cancel_btn.setToolTip(reason if not cancellable else "Cancel current operation")

    def _set_busy(self, busy: bool, *, cancellable: bool = False) -> None:
        self.busy = busy
        for btn in (
            self.repair_btn, self.verify_btn, self.check_btn,
            self.updates_btn, self.update_ytdlp_btn, self.download_model_btn, self.remove_model_btn,
        ):
            btn.setEnabled(not busy)
        self.cloud_only_check.setEnabled(not busy)
        self.model_combo.setEnabled(not busy)
        for row in self._rows.values():
            row.set_controls_enabled(not busy)
        self.cancel_btn.setVisible(bool(busy and cancellable))
        if busy and cancellable:
            self._cancel_requested = False
            self._set_cancel_phase(True)
        if not busy:
            self.stage_spinner.hide()
            self._bar_anim.stop()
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

    def _show_feedback(self, message: str, *, is_error: bool = False, tone: str | None = None, detail: str = "") -> None:
        if not message:
            self.feedback_banner.hide()
            self.copy_error_btn.hide()
            self._last_error_text = ""
            return
        resolved_tone = tone or ("danger" if is_error else "info")
        self._last_error_text = f"{message}\n{detail}".strip() if is_error else ""
        self.feedback_banner.set_message(message, detail, tone=resolved_tone)  # type: ignore[arg-type]
        self.copy_error_btn.setVisible(is_error)
        self.feedback_banner.show()

    def _copy_last_error(self) -> None:
        if self._last_error_text:
            QGuiApplication.clipboard().setText(redact(self._last_error_text))

    # ------------------------------------------------------------------
    # Scanning, Verification & Rendering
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
        self._show_feedback("Checking PyPI for latest stable yt-dlp release...", tone="info")
        self._start_scan(check_pypi=True)

    @Slot()
    def verify_setup_async(self) -> None:
        if self.busy:
            return
        self._active_run_id += 1
        run_id = self._active_run_id
        current_speech = self._current_speech()
        self._loaded_sig = (
            tuple(sorted(asdict(current_speech).items())),
            self.cloud_only_check.isChecked(),
        )
        self._loaded = True
        self._install_failed = False
        self._show_feedback("")
        self._set_busy(True, cancellable=True)
        self._set_overall_chip("Verifying", "info")
        self.summary_label.setText("Verifying installed dependencies and hardware acceleration...")
        self.stage_spinner.show()
        self.stage_label.setText("Verifying setup...")
        self.metrics_label.setText("Checking runtime paths, packages, executables, and hardware...")
        self._set_overall_progress(0.0, indeterminate=False)
        self.stage_card.show()

        for row in self._rows.values():
            row.update_live_progress(state="Queued", detail="Queued for verification...")

        worker = _VerifyWorker(
            run_id,
            current_speech,
            cloud_only=self.cloud_only_check.isChecked(),
        )
        thread = QThread(self)
        self._thread = thread
        self._worker = worker
        self._verify_worker = worker
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._on_verify_progress)
        worker.log_line.connect(self._append_log)
        worker.finished.connect(self._on_verify_finished)
        worker.failed.connect(self._on_verify_failed)
        thread.start()

    @Slot(int, dict)
    def _on_verify_progress(self, run_id: int, payload: dict[str, Any]) -> None:
        if run_id != self._active_run_id:
            return
        cid = str(payload.get("id") or "")
        name = str(payload.get("name") or cid)
        state = str(payload.get("state") or "Verifying")
        detail = str(payload.get("detail") or "")
        ver = str(payload.get("version") or "")
        checked = int(payload.get("checked") or 0)
        total = int(payload.get("total_checks") or 1)
        pct = payload.get("overall_percent")

        self.stage_label.setText(f"Verifying {name} ({checked}/{total})")
        self.metrics_label.setText(detail or f"{checked} of {total} checks completed")
        if isinstance(pct, (int, float)):
            self._set_overall_progress(float(pct), indeterminate=False)
        if cid in self._rows:
            self._rows[cid].update_live_progress(
                state=state,
                detail=detail,
                version=ver,
                percent=None if state == "Verifying" else 100.0,
            )

    @Slot(int, dict)
    def _on_verify_finished(self, run_id: int, payload: dict[str, Any]) -> None:
        if run_id != self._active_run_id:
            return
        self._cleanup_thread()
        self._loading.hide()
        self._list_host.show()

        if payload.get("cancelled"):
            self._set_busy(False)
            self.stage_label.setText("Verification cancelled.")
            self.metrics_label.setText("Run Verify Setup again to complete all checks.")
            self._set_overall_chip("Cancelled", "neutral")
            self._show_feedback("Setup verification cancelled.", tone="warning")
            self.idle.emit()
            return

        self._apply_scan_payload(payload)
        counts = dict(payload.get("counts") or {})
        dur = payload.get("duration_seconds", 0)
        ready_n = int(counts.get("ready", 0))
        skipped_n = int(counts.get("skipped", 0))
        missing_n = int(counts.get("missing", 0))
        failed_n = int(counts.get("failed", 0))

        self._set_overall_progress(100.0, indeterminate=False)
        summary_parts = [f"{ready_n} ready", f"{skipped_n} skipped"]
        if missing_n:
            summary_parts.append(f"{missing_n} not installed")
        if failed_n:
            summary_parts.append(f"{failed_n} failed")
        summary_line = " · ".join(summary_parts) + f" ({dur}s)"

        if failed_n or missing_n:
            self._install_failed = bool(failed_n)
            self.stage_label.setText("Verification finished with items needing attention.")
            self.metrics_label.setText(summary_line)
            self._show_feedback(
                "Verification found missing or failed components.",
                is_error=bool(failed_n),
                tone="danger" if failed_n else "warning",
                detail=summary_line,
            )
        else:
            self.stage_label.setText("All required checks verified.")
            self.metrics_label.setText(summary_line)
            self._show_feedback(f"Setup verified: {summary_line}", tone="success")

        self._set_busy(False)
        self.dependencies_changed.emit()
        self.idle.emit()

    @Slot(int, str)
    def _on_verify_failed(self, run_id: int, err: str) -> None:
        if run_id != self._active_run_id:
            return
        self._cleanup_thread()
        self._install_failed = True
        self._set_busy(False)
        self._set_overall_progress(0.0, indeterminate=False)
        self.stage_label.setText("Verification failed.")
        self.metrics_label.setText(err)
        self._show_feedback("Setup verification failed.", is_error=True, detail=err)
        self._append_log(f"[ERROR] Verification failed: {err}")
        self.idle.emit()

    def _start_scan(self, *, check_pypi: bool) -> None:
        self._active_run_id += 1
        run_id = self._active_run_id
        current_speech = self._current_speech()
        self._loaded_sig = (
            tuple(sorted(asdict(current_speech).items())),
            self.cloud_only_check.isChecked(),
        )
        self._loaded = True
        self._set_busy(True, cancellable=False)
        if not self._rows:
            self._list_host.hide()
            self._loading.show()
        self.summary_label.setText("Checking installed runtimes and packages...")
        self._set_overall_chip("Checking", "info")

        worker = _ScanWorker(
            run_id,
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
        self._verify_worker = None

    def _apply_scan_payload(self, payload: dict[str, Any]) -> None:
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

    @Slot(int, dict)
    def _on_scan_finished(self, run_id: int, payload: dict[str, Any]) -> None:
        if run_id != self._active_run_id:
            return
        self._cleanup_thread()
        self._loading.hide()
        self._list_host.show()
        self._install_failed = False

        self._apply_scan_payload(payload)
        update_note = str(payload.get("update_note") or "")
        if update_note:
            is_err = update_note.lower().startswith("update check failed")
            self._show_feedback(update_note, is_error=is_err, tone="danger" if is_err else "info")
        self._set_busy(False)
        self.dependencies_changed.emit()
        self.idle.emit()

    @Slot(int, str)
    def _on_scan_failed(self, run_id: int, err: str) -> None:
        if run_id != self._active_run_id:
            return
        self._cleanup_thread()
        self._loading.hide()
        self._list_host.show()
        self._set_busy(False)
        self._set_overall_chip("Failed", "danger")
        self._show_feedback("Dependency scan failed.", is_error=True, detail=err)
        self._append_log(f"[ERROR] Scan failed: {err}")
        self.idle.emit()

    def _clear_list(self) -> None:
        self._rows.clear()
        self._row_signature = ()
        while self._list_layout.count():
            item = self._list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    @staticmethod
    def _section_for_status(st: DependencyStatus) -> str:
        ui_state = normalize_dependency_state(
            st.state, update_available=st.update_available, detail=st.detail, mandatory=st.spec.mandatory,
        )
        if ui_state == "Skipped" or not st.spec.mandatory:
            return "optional"
        return "required"

    def _render_statuses(self, statuses: list[DependencyStatus]) -> None:
        self._statuses = statuses

        normalized_pairs = [
            (
                st,
                normalize_dependency_state(
                    st.state,
                    update_available=st.update_available,
                    detail=st.detail,
                    mandatory=st.spec.mandatory,
                ),
                self._section_for_status(st),
            )
            for st in statuses
        ]

        missing_req = [st for st, ui_st, sec in normalized_pairs if sec == "required" and ui_st in {"Not Installed", "Failed"}]
        failed_req = [st for st, ui_st, sec in normalized_pairs if sec == "required" and ui_st == "Failed"]
        yt_update_ready = any(
            st.spec.id == "yt_dlp" and ui_st == "Update Available"
            for st, ui_st, _sec in normalized_pairs
        )
        ready_count = sum(1 for _st, ui_st, _sec in normalized_pairs if ui_st in {"Ready", "Update Available"})
        optional_count = sum(1 for _st, _ui, sec in normalized_pairs if sec == "optional")
        skipped_count = sum(1 for _st, ui_st, _sec in normalized_pairs if ui_st == "Skipped")

        self._has_missing_required = bool(missing_req)
        self.update_ytdlp_btn.setVisible(yt_update_ready)
        if missing_req:
            names = ", ".join(s.spec.name for s in missing_req[:3])
            suffix = f" (+{len(missing_req) - 3} more)" if len(missing_req) > 3 else ""
            self.summary_label.setText(
                f"{len(missing_req)} required component(s) need attention: {names}{suffix}"
            )
            if failed_req:
                self._set_overall_chip(f"{len(failed_req)} Failed", "danger")
            else:
                self._set_overall_chip(f"{len(missing_req)} Not Installed", "warning")
            self.repair_btn.setText("Install Missing")
            self.repair_btn.setObjectName("primary")
            self.repair_btn.setVisible(True)
            self.verify_btn.setObjectName("")
        else:
            opt_txt = f"{optional_count} optional"
            if skipped_count:
                opt_txt += f" · {skipped_count} skipped"
            self.summary_label.setText(
                f"All required components are ready ({ready_count} ready · {opt_txt})"
            )
            self._set_overall_chip("Ready", "success")
            self.repair_btn.setObjectName("")
            self.repair_btn.setVisible(False)
            self.verify_btn.setObjectName("primary")
        for btn in (self.repair_btn, self.verify_btn):
            btn.style().unpolish(btn)
            btn.style().polish(btn)
            btn.setEnabled(not self.busy)

        # Sort cleanly into Required and Optional groups preserving CATEGORY_ORDER
        cat_rank = {c: idx for idx, c in enumerate(CATEGORY_ORDER)}
        req_items = sorted(
            [st for st, _ui, sec in normalized_pairs if sec == "required"],
            key=lambda s: cat_rank.get(s.spec.category, 99),
        )
        opt_items = sorted(
            [st for st, _ui, sec in normalized_pairs if sec == "optional"],
            key=lambda s: cat_rank.get(s.spec.category, 99),
        )
        sections: list[tuple[str, str, list[DependencyStatus]]] = []
        if req_items:
            sections.append(("required", f"Required ({len(req_items)})", req_items))
        if opt_items:
            sections.append(("optional", f"Optional ({len(opt_items)})", opt_items))

        new_sig = tuple((sec_key, st.spec.id) for sec_key, _title, items in sections for st in items)
        if new_sig == self._row_signature and all(st.spec.id in self._rows for _, _, items in sections for st in items):
            for _, _, items in sections:
                for st in items:
                    self._rows[st.spec.id].apply_status(st)
            self.apply_theme()
            return

        self._clear_list()
        self._row_signature = new_sig
        first_group = True
        for _sec_key, title, items in sections:
            if not first_group:
                self._list_layout.addWidget(QFrame(objectName="depRowDivider", parent=self._list_host))
            first_group = False

            hdr_wrap = QWidget(self._list_host)
            hdr_layout = QHBoxLayout(hdr_wrap)
            hdr_layout.setContentsMargins(SPACING["md"], SPACING["ms"], SPACING["md"], SPACING["xs"])
            hdr_layout.addWidget(QLabel(title, objectName="depSectionLabel", parent=hdr_wrap))
            self._list_layout.addWidget(hdr_wrap)

            for idx, st in enumerate(items):
                row = _DependencyRowWidget(st, parent=self._list_host)
                row.action_requested.connect(self._on_row_action_requested)
                self._rows[st.spec.id] = row
                self._list_layout.addWidget(row)
                if idx < len(items) - 1:
                    self._list_layout.addWidget(QFrame(objectName="depRowDivider", parent=self._list_host))

        self.apply_theme()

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
    def _on_primary_action(self) -> None:
        if self._has_missing_required:
            self.request_install_missing()
        else:
            self.verify_setup_async()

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

        self._active_run_id += 1
        run_id = self._active_run_id
        self._install_failed = False
        self._last_metrics = {
            "component_id": "",
            "state": "",
            "percent": 0.0,
            "speed_bps": None,
            "downloaded": None,
            "total": None,
            "eta_seconds": None,
            "stage_title": "Preparing dependency installation · Step 1 of 8",
        }
        self._last_ui_paint_ts = 0.0
        self._set_busy(True, cancellable=True)
        self._show_feedback("")
        self._set_overall_chip("Installing", "info")
        self.stage_spinner.show()
        self.stage_label.setText(self._last_metrics["stage_title"])
        self._set_overall_progress(0.0, indeterminate=False)
        self.metrics_label.setText("Starting setup orchestration...")
        self.stage_card.show()
        self._append_log("--- Starting Missing Dependency Installation ---")

        worker = _SetupStreamWorker(
            run_id,
            cloud_only=self.cloud_only_check.isChecked(),
            repair_only=True,
        )
        thread = QThread(self)
        self._thread = thread
        self._worker = worker
        self._setup_worker = worker
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.event_received.connect(self._on_stream_event_for_run)
        worker.log_line.connect(self._on_stream_log_for_run)
        worker.finished.connect(self._on_stream_finished)
        thread.start()

    @Slot(int, str)
    def _on_stream_log_for_run(self, run_id: int, line: str) -> None:
        if run_id != self._active_run_id:
            return
        self._append_log(line)

    @Slot(int, dict)
    def _on_stream_event_for_run(self, run_id: int, payload: dict[str, Any]) -> None:
        if run_id != self._active_run_id:
            return
        self._on_stream_event(payload)

    def _on_stream_event(self, payload: dict[str, Any]) -> None:
        ev = str(payload.get("event") or "")
        if ev == "stage":
            idx = payload.get("stage_index") or 1
            total = payload.get("stage_total") or 8
            name = str(payload.get("name") or payload.get("stage_id") or "Setup")
            detail = str(payload.get("detail") or "")
            raw_state = str(payload.get("state") or "Installing")
            ui_state = normalize_dependency_state(raw_state)
            title = f"{name} · Step {idx} of {total}"
            self._last_metrics["stage_title"] = title
            self.stage_label.setText(f"{title} — {detail}" if detail else title)
            pct = payload.get("overall_percent")
            if isinstance(pct, (int, float)):
                self._set_overall_progress(float(pct), indeterminate=False)
            self._set_cancel_phase(
                ui_state not in _NON_CANCELLABLE_STATES,
                reason="Wait for file extraction or verification to complete before cancelling.",
            )

        elif ev == "progress":
            cid = str(payload.get("id") or "")
            raw_state = str(payload.get("state") or "Installing")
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

            ui_state = normalize_dependency_state(raw_state, detail=detail)
            prev_cid = self._last_metrics.get("component_id", "")
            prev_state = self._last_metrics.get("state", "")
            transitioned = (cid != prev_cid) or (ui_state != prev_state)

            if transitioned:
                self._last_metrics["component_id"] = cid
                self._last_metrics["state"] = ui_state
                # Reset stale transfer metrics when moving to a new component or leaving Downloading
                self._last_metrics["downloaded"] = None
                self._last_metrics["total"] = None
                self._last_metrics["speed_bps"] = None
                self._last_metrics["eta_seconds"] = None

            if ui_state == "Downloading":
                if isinstance(downloaded, (int, float)) and downloaded >= 0:
                    prev_dl = self._last_metrics.get("downloaded")
                    if prev_dl is None or int(downloaded) >= prev_dl:
                        self._last_metrics["downloaded"] = int(downloaded)
                if isinstance(total_b, (int, float)) and total_b > 0:
                    self._last_metrics["total"] = int(total_b)
                if isinstance(speed, (int, float)) and speed > 0:
                    self._last_metrics["speed_bps"] = float(speed)
                if isinstance(eta, (int, float)) and eta >= 0:
                    self._last_metrics["eta_seconds"] = float(eta)

            is_final_tick = (
                transitioned
                or ui_state not in _ACTIVE_STATES
                or (isinstance(comp_pct, (int, float)) and float(comp_pct) >= 100.0)
            )
            now = time.monotonic()
            if not is_final_tick and (now - self._last_ui_paint_ts) < 0.065:
                return
            self._last_ui_paint_ts = now

            self._set_cancel_phase(
                ui_state not in _NON_CANCELLABLE_STATES,
                reason="Wait for file installation or verification to complete before cancelling.",
            )

            if isinstance(overall_pct, (int, float)):
                self._set_overall_progress(float(overall_pct), indeterminate=False)
            elif ui_state == "Downloading" and self._last_metrics["total"] is None:
                self._set_overall_progress(None, indeterminate=True)

            if idx:
                target_label = self._rows[cid].status.spec.name if cid in self._rows else (cid or "dependencies")
                self.stage_label.setText(f"{ui_state} {target_label} · Step {idx} of {total}")

            metric_parts: list[str] = []
            if ui_state == "Downloading":
                d_val = self._last_metrics["downloaded"]
                t_val = self._last_metrics["total"]
                s_val = self._last_metrics["speed_bps"]
                e_val = self._last_metrics["eta_seconds"]
                if d_val is not None and t_val:
                    metric_parts.append(f"{format_bytes(d_val)} / {format_bytes(t_val)}")
                elif d_val is not None and d_val > 0:
                    metric_parts.append(f"{format_bytes(d_val)} downloaded")
                if s_val and s_val > 0:
                    metric_parts.append(f"{format_bytes(s_val)}/s")
                eta_txt = _human_eta(e_val)
                if eta_txt:
                    metric_parts.append(eta_txt)
            if metric_parts:
                self.metrics_label.setText(" · ".join(metric_parts))
            elif detail:
                self.metrics_label.setText(detail)

            if cid in self._rows:
                self._rows[cid].update_live_progress(
                    state=ui_state,
                    detail=detail,
                    percent=float(comp_pct) if isinstance(comp_pct, (int, float)) else None,
                    version=ver,
                    speed_bps=self._last_metrics["speed_bps"] if ui_state == "Downloading" else None,
                    downloaded=self._last_metrics["downloaded"] if ui_state == "Downloading" else None,
                    total=self._last_metrics["total"] if ui_state == "Downloading" else None,
                    eta_seconds=self._last_metrics["eta_seconds"] if ui_state == "Downloading" else None,
                )

    @Slot(int, dict)
    def _on_stream_finished(self, run_id: int, result: dict[str, Any]) -> None:
        if run_id != self._active_run_id:
            return
        self._cleanup_thread()
        ok = bool(result.get("ok"))
        cancelled = bool(result.get("cancelled"))
        err = str(result.get("error") or "")

        if ok:
            self._install_failed = False
            self._set_overall_progress(100.0, indeterminate=False)
            self.stage_label.setText("Dependencies installed and verified.")
            self.metrics_label.setText(
                f"Completed in {result.get('duration_seconds', 0)}s" if "duration_seconds" in result else "Verified"
            )
            self._show_feedback("Missing dependencies installed and verified.", tone="success")
            self._set_busy(False)
            self._start_scan(check_pypi=False)
            return

        self._install_failed = True
        self._set_busy(False)
        self._set_overall_progress(0.0, indeterminate=False)
        if cancelled:
            self._set_overall_chip("Cancelled", "neutral")
            self.stage_label.setText("Installation cancelled.")
            self.metrics_label.setText("Click Retry Failed to resume or install remaining components.")
            self._show_feedback("Installation cancelled.", tone="warning")
        else:
            self._set_overall_chip("Failed", "danger")
            self.stage_label.setText("Installation failed.")
            self.metrics_label.setText(err or "See Diagnostics for full setup log details.")
            self._show_feedback("Dependency installation failed.", is_error=True, detail=err)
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
        self._last_metrics = {
            "component_id": component_id,
            "state": "Installing",
            "percent": None,
            "speed_bps": None,
            "downloaded": None,
            "total": None,
            "eta_seconds": None,
            "stage_title": f"Installing {label}...",
        }
        self._last_ui_paint_ts = 0.0
        self._show_feedback("")
        self._set_busy(True, cancellable=False)
        self._set_overall_chip("Installing", "info")
        self.stage_spinner.show()
        self.stage_label.setText(f"Installing {label}...")
        self._set_overall_progress(None, indeterminate=True)
        self.metrics_label.setText("Working in background...")
        self.stage_card.show()
        if row is not None:
            row.update_live_progress(state="Installing", detail=f"Working on {label}...", percent=None)
        self._start_action(
            lambda emit_cb: repair_component(
                component_id,
                is_job_active=self.is_job_active,
                cloud_only=self.cloud_only_check.isChecked(),
                on_progress=emit_cb,
            )
        )

    @Slot()
    def update_yt_dlp_async(self) -> None:
        if self.busy:
            return
        if self.is_job_active():
            QMessageBox.information(self, "Job In Progress", "Wait for active jobs to finish before updating yt-dlp.")
            return
        self._install_failed = False
        self._show_feedback("")
        self._set_busy(True, cancellable=False)
        self._set_overall_chip("Installing", "info")
        self.stage_spinner.show()
        self.stage_label.setText("Updating yt-dlp...")
        self._set_overall_progress(None, indeterminate=True)
        self.metrics_label.setText("Installing latest stable yt-dlp from PyPI...")
        self.stage_card.show()
        if "yt_dlp" in self._rows:
            self._rows["yt_dlp"].update_live_progress(state="Installing", detail="Updating yt-dlp...", percent=None)

        def _do_update(emit_cb: Callable[[dict[str, Any]], None]) -> str:
            res = update_yt_dlp(is_job_active=self.is_job_active)
            emit_cb({"id": "yt_dlp", "state": "Verifying", "detail": "Verifying yt-dlp & YouTube extractor..."})
            return f"Updated yt-dlp to {res['installed_version']} (verified)."

        self._start_action(_do_update)

    @Slot()
    def download_selected_model(self) -> None:
        if self.busy:
            return
        speech = self._current_speech()
        name = str(self.model_combo.currentData() or DEFAULT_TRANSCRIPTION_MODEL)
        self._install_failed = False
        self._show_feedback("")
        self._set_busy(True, cancellable=False)
        self._set_overall_chip("Downloading", "info")
        self.stage_spinner.show()
        self.stage_label.setText(f"Downloading Whisper {name}...")
        self._set_overall_progress(None, indeterminate=True)
        self.metrics_label.setText("Downloading verified local speech model...")
        self.stage_card.show()

        def _do_dl(_emit_cb: Callable[[dict[str, Any]], None]) -> str:
            path = download_whisper_model_checked(name, speech)
            return f"Whisper {name} ready at {path.name}."

        self._start_action(_do_dl)

    @Slot()
    def remove_selected_model(self) -> None:
        if self.busy:
            return
        name = str(self.model_combo.currentData() or DEFAULT_TRANSCRIPTION_MODEL)
        if remove_owned_whisper_model(name):
            self._show_feedback(f"Removed cached AutoClip model '{name}'.", tone="info")
            self._start_scan(check_pypi=False)
        else:
            QMessageBox.information(
                self,
                "External or Absent Model",
                f"Model '{name}' is either not downloaded or belongs to an external Subtitle Edit folder (preserved safely).",
            )

    def _start_action(self, fn: Callable[[Callable[[dict[str, Any]], None]], str]) -> None:
        self._active_run_id += 1
        run_id = self._active_run_id
        worker = _ActionWorker(run_id, fn)
        thread = QThread(self)
        self._thread = thread
        self._worker = worker
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._on_action_progress)
        worker.finished.connect(self._on_action_finished)
        worker.failed.connect(self._on_action_failed)
        thread.start()

    @Slot(int, dict)
    def _on_action_progress(self, run_id: int, payload: dict[str, Any]) -> None:
        if run_id != self._active_run_id:
            return
        self._on_stream_event({"event": "progress", **payload, "overall_percent": payload.get("percent")})

    @Slot(int, str)
    def _on_action_finished(self, run_id: int, message: str) -> None:
        if run_id != self._active_run_id:
            return
        self._cleanup_thread()
        self._set_overall_progress(100.0, indeterminate=False)
        self.stage_label.setText(message)
        self.metrics_label.setText("Verified")
        self._show_feedback(message, tone="success")
        self._append_log(message)
        self._set_busy(False)
        self._start_scan(check_pypi=False)

    @Slot(int, str)
    def _on_action_failed(self, run_id: int, err: str) -> None:
        if run_id != self._active_run_id:
            return
        self._cleanup_thread()
        self._set_overall_progress(0.0, indeterminate=False)
        self._install_failed = True
        self._set_busy(False)
        self._set_overall_chip("Failed", "danger")
        self.stage_label.setText("Action failed")
        self.metrics_label.setText(err)
        self._show_feedback("Dependency action failed.", is_error=True, detail=err)
        self._append_log(f"[ERROR] {err}")
        self.retry_btn.show()
        self.idle.emit()

    @Slot()
    def request_cancel(self) -> None:
        if self._cancel_requested:
            return
        if self._verify_worker is not None:
            self._cancel_requested = True
            self._verify_worker.cancel()
            self.cancel_btn.setEnabled(False)
            self.stage_label.setText("Cancelling verification...")
            return
        if self._setup_worker is not None:
            if not self._can_cancel_phase:
                self._show_feedback(
                    "Wait for the current installation or verification step to finish before cancelling.",
                    tone="warning",
                )
                return
            self._cancel_requested = True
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
                    "state": normalize_dependency_state(
                        s.state, update_available=s.update_available, detail=s.detail, mandatory=s.spec.mandatory,
                    ),
                    "version": s.installed_version,
                    "detail": s.detail,
                }
                for s in self._statuses
            ],
            "recent_logs": self._logs[-40:],
        }
        QGuiApplication.clipboard().setText(redact(json.dumps(payload, indent=2, ensure_ascii=False)))
        self._show_feedback("Copied redacted dependency diagnostics to clipboard.", tone="info")

    @Slot()
    def _open_setup_log(self) -> None:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        candidates = [LOG_DIR / "setup.log", LOG_DIR / "launcher.log", LOG_DIR / "autoclip.log"]
        target = next((p for p in candidates if p.is_file()), LOG_DIR)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
