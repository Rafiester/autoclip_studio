from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QSize, QThread, Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
    QVBoxLayout, QWidget,
)

from ..performance import (
    PROFILES,
    HardwareCapabilities,
    HardwareMonitor,
    HardwareSnapshot,
    PerformanceSettings,
    resolve_profile_limits,
)
from .icons import lucide_icon
from .style import SectionCard
from .theme import theme_manager


_PROFILE_CARDS: tuple[tuple[str, str, str, str, str, bool], ...] = (
    (
        "eco",
        "Eco",
        "leaf",
        "Lower resource usage and power consumption.",
        "Background work · Battery friendly",
        False,
    ),
    (
        "balanced",
        "Balanced",
        "scale",
        "Adaptive performance for everyday processing.",
        "Automatic resource allocation",
        True,
    ),
    (
        "turbo",
        "Turbo",
        "zap",
        "Prioritize faster video processing.",
        "Higher resource usage",
        False,
    ),
)


class _HardwareProbeWorker(QThread):
    """One-shot background worker to detect static hardware capabilities off the UI thread."""

    capabilities_ready = Signal(object)

    def __init__(self, monitor: HardwareMonitor, *, force_refresh: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._monitor = monitor
        self._force_refresh = force_refresh

    def run(self) -> None:
        caps = self._monitor.capabilities(force_refresh=self._force_refresh)
        self.capabilities_ready.emit(caps)


class _ProfileOptionCard(QPushButton):
    """Compact horizontal selection card for Eco, Balanced, or Turbo performance profiles."""

    def __init__(
        self,
        profile_key: str,
        title: str,
        icon_name: str,
        description: str,
        supporting: str,
        *,
        recommended: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.profile_key = profile_key
        self._icon_name = icon_name
        self._recommended = recommended

        self.setObjectName("perfProfileCard")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.setAccessibleName(f"{title} performance profile")
        self.setAccessibleDescription(f"{description} {supporting}")

        root = QHBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(14)

        # Left rounded icon container
        self._icon_tile = QFrame(self)
        self._icon_tile.setFixedSize(36, 36)
        self._icon_tile.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        icon_lay = QVBoxLayout(self._icon_tile)
        icon_lay.setContentsMargins(0, 0, 0, 0)
        icon_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._icon_label = QLabel(self._icon_tile)
        self._icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._icon_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        icon_lay.addWidget(self._icon_label)
        root.addWidget(self._icon_tile, 0, Qt.AlignmentFlag.AlignVCenter)

        # Center text block
        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)

        self._title_label = QLabel(title, self)
        self._title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        text_col.addWidget(self._title_label)

        self._rec_label: QLabel | None = None
        if recommended:
            self._rec_label = QLabel("Recommended", self)
            self._rec_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            text_col.addWidget(self._rec_label)

        self._desc_label = QLabel(description, self)
        self._desc_label.setWordWrap(True)
        self._desc_label.setMinimumWidth(0)
        self._desc_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        text_col.addWidget(self._desc_label)

        self._support_label = QLabel(supporting, self)
        self._support_label.setWordWrap(True)
        self._support_label.setMinimumWidth(0)
        self._support_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        text_col.addWidget(self._support_label)

        root.addLayout(text_col, 1)

        # Right selection indicator
        self._indicator = QLabel(self)
        self._indicator.setFixedSize(20, 20)
        self._indicator.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._indicator.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        root.addWidget(self._indicator, 0, Qt.AlignmentFlag.AlignVCenter)

        self.toggled.connect(self._sync_visuals)
        self._sync_visuals(self.isChecked())

    def apply_theme(self) -> None:
        self._sync_visuals(self.isChecked())

    def _sync_visuals(self, checked: bool) -> None:
        t = theme_manager().tokens
        bg = t["brand_tint"] if checked else t["bg_elevated"]
        border = t["brand_accent"] if checked else t["border_subtle"]
        hover_bg = t["brand_tint"] if checked else t["bg_nav_hover"]
        hover_border = t["brand_accent"] if checked else t["border_strong"]
        self.setStyleSheet(
            f"QPushButton#perfProfileCard {{"
            f"  background: {bg};"
            f"  border: 1px solid {border};"
            f"  border-radius: 10px;"
            f"  text-align: left;"
            f"}}"
            f"QPushButton#perfProfileCard:hover {{"
            f"  background: {hover_bg};"
            f"  border-color: {hover_border};"
            f"}}"
            f"QPushButton#perfProfileCard:focus {{"
            f"  border: 1px solid {t['brand_accent']};"
            f"}}"
        )

        tile_bg = t["brand_tint_hover"] if checked else t["bg_surface"]
        tile_border = t["brand_border_soft"] if checked else t["border_subtle"]
        self._icon_tile.setStyleSheet(
            f"background: {tile_bg}; border: 1px solid {tile_border}; border-radius: 8px;"
        )
        icon_color = t["brand_accent"] if checked else t["text_secondary"]
        self._icon_label.setPixmap(lucide_icon(self._icon_name, icon_color, 18).pixmap(QSize(18, 18)))

        self._title_label.setStyleSheet(
            f"color: {t['text_primary']}; font-size: 14px; font-weight: 600; background: transparent; border: none;"
        )
        if self._rec_label is not None:
            self._rec_label.setStyleSheet(
                f"color: {t['brand_accent']}; font-size: 12px; font-weight: 500; background: transparent; border: none;"
            )
        self._desc_label.setStyleSheet(
            f"color: {t['text_secondary']}; font-size: 13px; font-weight: 400; background: transparent; border: none;"
        )
        self._support_label.setStyleSheet(
            f"color: {t['text_supporting']}; font-size: 12px; font-weight: 400; background: transparent; border: none;"
        )

        if checked:
            self._indicator.setStyleSheet("background: transparent; border: none;")
            self._indicator.setPixmap(lucide_icon("check-circle", t["brand_accent"], 18).pixmap(QSize(18, 18)))
        else:
            self._indicator.setPixmap(lucide_icon("check-circle", "transparent", 1).pixmap(QSize(1, 1)))
            self._indicator.setStyleSheet(
                f"background: {t['border_strong']}; border: none; border-radius: 7px;"
                f"min-width: 14px; max-width: 14px; min-height: 14px; max-height: 14px;"
            )


class PerformanceView(QWidget):
    """Simplified Performance Settings: profile cards, static hardware overview, and resource management."""

    def __init__(
        self,
        monitor: HardwareMonitor,
        settings: PerformanceSettings,
        on_save: Callable[[PerformanceSettings], None],
        *,
        defer_initial_refresh: bool = False,
    ) -> None:
        super().__init__()
        self.monitor = monitor
        self._on_save = on_save
        self._loaded_once = False
        self._capabilities: HardwareCapabilities | None = None
        self._probe_worker: _HardwareProbeWorker | None = None
        self._details_expanded = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        # ── 1. Performance profile ──────────────────────────────────────────────
        profile_group = SectionCard("Performance profile")
        profile_body = profile_group.body_layout()
        profile_body.setSpacing(10)

        profile_sub = QLabel("Choose how AutoClip Studio uses your hardware.")
        profile_sub.setObjectName("muted")
        profile_sub.setWordWrap(True)
        profile_body.addWidget(profile_sub)

        self.profile_buttons: dict[str, _ProfileOptionCard] = {}
        self._profile_group = QButtonGroup(self)
        self._profile_group.setExclusive(True)

        selected_profile = settings.profile if settings.profile in PROFILES else "balanced"
        for key, title, icon_name, desc, supporting, is_rec in _PROFILE_CARDS:
            card = _ProfileOptionCard(
                key, title, icon_name, desc, supporting,
                recommended=is_rec, parent=profile_group,
            )
            self._profile_group.addButton(card)
            self.profile_buttons[key] = card
            if key == selected_profile:
                card.setChecked(True)
            card.toggled.connect(self._on_profile_toggled)
            profile_body.addWidget(card)

        layout.addWidget(profile_group)

        # ── 2. Hardware acceleration ────────────────────────────────────────────
        hw_group = SectionCard()
        hw_body = hw_group.body_layout()
        hw_body.setSpacing(12)

        # Custom header row: title on left, status badge on right
        hw_header = QHBoxLayout()
        hw_header.setContentsMargins(0, 0, 0, 0)
        hw_header.setSpacing(8)
        hw_title = QLabel("Hardware acceleration", hw_group)
        hw_title.setObjectName("cardTitle")
        hw_header.addWidget(hw_title, 1)

        self._hw_status_badge = QWidget(hw_group)
        badge_lay = QHBoxLayout(self._hw_status_badge)
        badge_lay.setContentsMargins(0, 0, 0, 0)
        badge_lay.setSpacing(5)
        self._hw_status_icon = QLabel(self._hw_status_badge)
        self._hw_status_text = QLabel("Detecting…", self._hw_status_badge)
        badge_lay.addWidget(self._hw_status_icon)
        badge_lay.addWidget(self._hw_status_text)
        hw_header.addWidget(self._hw_status_badge, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        hw_body.addLayout(hw_header)

        # Device identity row
        device_row = QHBoxLayout()
        device_row.setContentsMargins(0, 0, 0, 0)
        device_row.setSpacing(12)

        self._device_icon_tile = QFrame(hw_group)
        self._device_icon_tile.setFixedSize(36, 36)
        dev_ico_lay = QVBoxLayout(self._device_icon_tile)
        dev_ico_lay.setContentsMargins(0, 0, 0, 0)
        dev_ico_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._device_icon_label = QLabel(self._device_icon_tile)
        dev_ico_lay.addWidget(self._device_icon_label)
        device_row.addWidget(self._device_icon_tile, 0, Qt.AlignmentFlag.AlignVCenter)

        dev_text = QVBoxLayout()
        dev_text.setContentsMargins(0, 0, 0, 0)
        dev_text.setSpacing(2)
        self.device_name_label = QLabel("Detecting hardware…", hw_group)
        self.device_name_label.setWordWrap(True)
        self.device_specs_label = QLabel("Checking processor, memory, and acceleration support.", hw_group)
        self.device_specs_label.setObjectName("muted")
        self.device_specs_label.setWordWrap(True)
        dev_text.addWidget(self.device_name_label)
        dev_text.addWidget(self.device_specs_label)
        device_row.addLayout(dev_text, 1)
        hw_body.addLayout(device_row)

        self._hw_divider = QFrame(hw_group)
        self._hw_divider.setFixedHeight(1)
        hw_body.addWidget(self._hw_divider)

        # Key/value capability rows
        kv_col = QVBoxLayout()
        kv_col.setContentsMargins(0, 0, 0, 0)
        kv_col.setSpacing(8)
        self.transcription_accel_value = self._add_kv_row(kv_col, "Transcription acceleration", "—")
        self.video_encoding_value = self._add_kv_row(kv_col, "Video encoding", "—")
        hw_body.addLayout(kv_col)

        # Collapsed-by-default Technical details toggle
        self.details_toggle = QPushButton("Technical details", hw_group)
        self.details_toggle.setObjectName("perfDetailsToggle")
        self.details_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.details_toggle.setCheckable(True)
        self.details_toggle.setChecked(False)
        self.details_toggle.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.details_toggle.toggled.connect(self._toggle_technical_details)
        hw_body.addWidget(self.details_toggle, 0, Qt.AlignmentFlag.AlignLeft)

        self.details_panel = QFrame(hw_group)
        self.details_panel.setObjectName("perfDetailsPanel")
        self.details_panel.setVisible(False)
        details_lay = QVBoxLayout(self.details_panel)
        details_lay.setContentsMargins(14, 12, 14, 12)
        details_lay.setSpacing(8)
        self._detail_allocation = self._add_kv_row(details_lay, "Resource allocation", "Automatic")
        self._detail_monitoring = self._add_kv_row(details_lay, "Hardware monitoring", "During processing")
        self._detail_thermal = self._add_kv_row(details_lay, "Thermal management", "Automatic")
        self._detail_encoding = self._add_kv_row(details_lay, "Encoding preference", "H.264")
        hw_body.addWidget(self.details_panel)

        layout.addWidget(hw_group)

        # ── 3. Resource management ──────────────────────────────────────────────
        rm_group = SectionCard("Resource management")
        rm_body = rm_group.body_layout()
        rm_body.setSpacing(12)

        self._rm_icons: list[tuple[QLabel, str]] = []
        self._rm_titles: list[QLabel] = []
        self._add_info_row(
            rm_body,
            "shield-check",
            "Automatic resource protection",
            "Adapts processing to available memory and supported thermal conditions.",
        )
        self._add_info_row(
            rm_body,
            "activity",
            "Lightweight background operation",
            "Hardware monitoring runs only when needed.",
        )
        layout.addWidget(rm_group)

        # Standalone save controls (hidden when hosted inside SettingsDialog)
        actions = QHBoxLayout()
        self.save_button = QPushButton("Save Changes", objectName="primary")
        self.save_button.clicked.connect(self._save)
        self.status_label = QLabel("", objectName="muted")
        actions.addWidget(self.status_label, 1)
        actions.addWidget(self.save_button)
        layout.addLayout(actions)
        layout.addStretch()

        theme_manager().theme_changed.connect(self._apply_theme)
        self._apply_theme()

        if not defer_initial_refresh:
            self._loaded_once = True
            self._apply_capabilities(self.monitor.capabilities())

    @staticmethod
    def _add_kv_row(parent_layout: QVBoxLayout, label: str, value: str) -> QLabel:
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        key_lbl = QLabel(label)
        key_lbl.setObjectName("muted")
        val_lbl = QLabel(value)
        val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        val_lbl.setWordWrap(True)
        row.addWidget(key_lbl, 0)
        row.addWidget(val_lbl, 1)
        parent_layout.addLayout(row)
        return val_lbl

    def _add_info_row(self, parent_layout: QVBoxLayout, icon_name: str, title: str, description: str) -> None:
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        ico = QLabel()
        ico.setFixedSize(20, 20)
        ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._rm_icons.append((ico, icon_name))
        row.addWidget(ico, 0, Qt.AlignmentFlag.AlignTop)

        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)
        title_lbl = QLabel(title)
        self._rm_titles.append(title_lbl)
        desc_lbl = QLabel(description)
        desc_lbl.setObjectName("muted")
        desc_lbl.setWordWrap(True)
        col.addWidget(title_lbl)
        col.addWidget(desc_lbl)
        row.addLayout(col, 1)
        parent_layout.addLayout(row)

    def ensure_loaded(self, *, force_refresh: bool = False) -> None:
        """Load cached static hardware capabilities once (off the UI thread)."""
        if self._loaded_once and not force_refresh:
            return
        self._loaded_once = True
        if self._probe_worker is not None and self._probe_worker.isRunning():
            return
        worker = _HardwareProbeWorker(self.monitor, force_refresh=force_refresh, parent=self)
        worker.capabilities_ready.connect(self._apply_capabilities)
        worker.finished.connect(self._on_probe_finished)
        self._probe_worker = worker
        worker.start()

    def _on_probe_finished(self) -> None:
        worker = self._probe_worker
        self._probe_worker = None
        if worker is not None:
            worker.deleteLater()

    def _apply_capabilities(self, caps: HardwareCapabilities) -> None:
        self._capabilities = caps
        self.device_name_label.setText(caps.device_name)
        self.device_specs_label.setText(caps.specs_summary)
        self.transcription_accel_value.setText(caps.transcription_accel)
        self.video_encoding_value.setText(caps.video_encoding_accel)
        self._sync_hw_badge()
        if self._details_expanded:
            self._refresh_technical_details()

    def _sync_hw_badge(self) -> None:
        t = theme_manager().tokens
        if self._capabilities is None:
            self._hw_status_icon.clear()
            self._hw_status_text.setText("Detecting…")
            self._hw_status_text.setStyleSheet(f"color: {t['text_supporting']}; font-size: 12px; font-weight: 500;")
            return
        if self._capabilities.has_hardware_accel:
            ok_color = t["semantic_success"]
            self._hw_status_icon.setPixmap(lucide_icon("check-circle", ok_color, 14).pixmap(QSize(14, 14)))
            self._hw_status_text.setText("Available")
            self._hw_status_text.setStyleSheet(f"color: {ok_color}; font-size: 12px; font-weight: 500;")
        else:
            self._hw_status_icon.setPixmap(lucide_icon("cpu", t["text_supporting"], 14).pixmap(QSize(14, 14)))
            self._hw_status_text.setText("CPU Mode")
            self._hw_status_text.setStyleSheet(f"color: {t['text_supporting']}; font-size: 12px; font-weight: 500;")

    def _toggle_technical_details(self, expanded: bool) -> None:
        self._details_expanded = bool(expanded)
        self.details_panel.setVisible(self._details_expanded)
        self._sync_details_toggle_icon()
        if self._details_expanded:
            self._refresh_technical_details()

    def _sync_details_toggle_icon(self) -> None:
        t = theme_manager().tokens
        icon_name = "chevron-down" if self._details_expanded else "chevron-right"
        self.details_toggle.setIcon(lucide_icon(icon_name, t["text_secondary"], 14))
        self.details_toggle.setIconSize(QSize(14, 14))

    def _refresh_technical_details(self) -> None:
        """Compute resolved technical details on demand (only when the drawer is open)."""
        caps = self._capabilities
        if caps is None:
            return
        snap = HardwareSnapshot(
            cpu_physical=caps.cpu_physical,
            cpu_logical=caps.cpu_logical,
            ram_total_mib=caps.ram_total_mib,
            ram_available_mib=(caps.ram_total_mib // 2) if caps.ram_total_mib else None,
            vram_total_mib=caps.vram_total_mib,
            vram_free_mib=caps.vram_total_mib,
            unified_memory=caps.is_apple_silicon,
            cpu_perf_cores=caps.cpu_perf_cores,
            cpu_eff_cores=caps.cpu_eff_cores,
            gpu_cores=caps.gpu_cores,
            accel_backends=caps.accel_backends,
        )
        limits = resolve_profile_limits(self.selected_profile(), snap)
        self._detail_allocation.setText(
            f"Automatic ({limits.cpu_threads} CPU · {limits.ffmpeg_threads} FFmpeg threads · batch {limits.whisper_batch_size})"
        )
        self._detail_monitoring.setText("During processing")
        self._detail_thermal.setText("Automatic")
        self._detail_encoding.setText(caps.encoding_preference)

    def selected_profile(self) -> str:
        for key, btn in self.profile_buttons.items():
            if btn.isChecked():
                return key
        return "balanced"

    def set_profile(self, profile: str) -> None:
        target = profile if profile in self.profile_buttons else "balanced"
        self.profile_buttons[target].setChecked(True)

    def current_settings(self) -> PerformanceSettings:
        return PerformanceSettings(profile=self.selected_profile())

    def _on_profile_toggled(self, checked: bool) -> None:
        if checked and self._details_expanded:
            self._refresh_technical_details()

    def _save(self) -> None:
        settings = self.current_settings()
        self._on_save(settings)
        self.status_label.setText("Performance settings saved. Changes apply to new processing jobs.")

    def _apply_theme(self, _mode: str = "") -> None:
        t = theme_manager().tokens
        for card in self.profile_buttons.values():
            card.apply_theme()

        self._device_icon_tile.setStyleSheet(
            f"background: {t['bg_elevated']}; border: 1px solid {t['border_subtle']}; border-radius: 8px;"
        )
        self._device_icon_label.setPixmap(lucide_icon("cpu", t["text_secondary"], 18).pixmap(QSize(18, 18)))
        self.device_name_label.setStyleSheet(
            f"color: {t['text_primary']}; font-size: 14px; font-weight: 600;"
        )
        self._hw_divider.setStyleSheet(f"background: {t['border_subtle']}; border: none;")
        self._sync_hw_badge()

        self.details_toggle.setStyleSheet(
            f"QPushButton#perfDetailsToggle {{"
            f"  background: transparent; border: none; padding: 2px 0;"
            f"  color: {t['text_secondary']}; font-size: 13px; font-weight: 500;"
            f"}}"
            f"QPushButton#perfDetailsToggle:hover {{ color: {t['text_primary']}; }}"
        )
        self._sync_details_toggle_icon()

        self.details_panel.setStyleSheet(
            f"QFrame#perfDetailsPanel {{"
            f"  background: {t['bg_elevated']};"
            f"  border: 1px solid {t['border_subtle']};"
            f"  border-radius: 8px;"
            f"}}"
        )

        for ico_lbl, icon_name in self._rm_icons:
            ico_lbl.setPixmap(lucide_icon(icon_name, t["text_secondary"], 16).pixmap(QSize(16, 16)))
        for title_lbl in self._rm_titles:
            title_lbl.setStyleSheet(f"color: {t['text_primary']}; font-size: 13px; font-weight: 600;")
