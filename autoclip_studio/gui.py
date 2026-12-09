from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import asdict
from pathlib import Path
from threading import Event
from typing import Callable

if sys.platform == "darwin":
    os.environ.setdefault("QT_MEDIA_BACKEND", "darwin")

from PySide6.QtCore import QLockFile, QPoint, QSignalBlocker, QSize, QThread, QTimer, Qt, QUrl, Slot
from PySide6.QtGui import QCloseEvent, QDesktopServices, QIcon, QImage, QPixmap
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QCompleter, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QGridLayout,
    QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSlider, QSpinBox,
    QSplitter, QStackedWidget, QTabBar, QTextEdit, QVBoxLayout, QWidget,
)

from .caption_qc import CAPTION_QC_LOG_PREFIX
from .captions import (
    CAPTION_Y_MAX, CAPTION_Y_MIN, DEFAULT_CAPTION_Y_RATIO, PLATFORM_SAFE_AREAS,
    TEMPLATE_DEFAULT, TEMPLATES,
)
from .clip_cleanup import (
    delete_clips_transaction,
    open_clip_file,
    open_clip_file_checked,
    resolve_clip_path,
    reveal_in_file_manager,
    reveal_in_file_manager_checked,
)
from .config import SettingsStore, credential_store_name
from .database import Database
from .dependencies import check_feature_dependencies, has_missing_dependencies
from .diagnostics import LOG, SUCCESS, log_error, redact
from .download_state import cleanup_workspace, download_coordinator, format_cooldown
from .highlights import clip_needs_indonesian_translation, translate_clips_metadata_to_indonesian
from .media import DownloadProgress, is_youtube_url, youtube_id, youtube_source_error
from .models import DEFAULT_TRANSCRIPTION_MODEL, ProjectOptions
from .paths import APP_ROOT, CACHE_DIR, LOG_DIR, OUTPUT_DIR, asset_path, ensure_directories
from .pipeline import Pipeline, map_download_overall_progress, map_speech_overall_progress
from .project_naming import derive_project_name, resolve_existing_project_output_dir
from .providers import AIProvider, ProviderError
from .publishing import FacebookPublishingService
from .smart_reframe import REFRAME_MODES, REFRAME_STYLES
from .speech_engine import MODELS
from .storage import CleanupResult, StorageService
from .subtitles import SrtValidationError, SrtValidationResult, parse_srt_file
from .thumbnails import export_thumbnail
from .transcription import SpeechProgress
from .ui.caption_library import CaptionLibrary
from .ui.clips_view import ExportThumbnailDialog, FramePickerDialog, ThumbnailTaskRunner
from .ui.clips_workspace import ClipDeleteDialog, ClipDetailPlayerPanel, ClipLibraryPanel
from .ui.components import InlineMessage, ResponsivePanes, make_button, set_validation_state
from .ui.dependency_view import DependencyManagerView
from .ui.dropdown import configure_rich_combo, set_combo_item_meta
from .ui.download_view import DownloadView
from .ui.heatmap_view import AudienceHeatmapWidget
from .ui.icons import lucide_icon, provider_icon
from .ui.local_preview import LocalVideoDropZone, LocalVideoMetadata, LocalVideoPreview
from .ui.log_view import LogView
from .ui.motion import AnimatedChevronToggle, BusySpinner, MOTION, animate_collapsible
from .ui.performance_view import PerformanceView
from .ui.project_workspace import (
    OutputComposition, OutputSummaryPanel, ProjectActionBar, ProjectChoices,
    ResponsiveProjectPair, ResponsiveProjectWorkspace, ResponsiveSubtitleRow, SourceHeroPreview,
)
from .ui.publishing_workspace import PublishingStudio
from .ui.settings_dialog import SettingsCategorySpec, SettingsDialog
from .ui.queue_workspace import (
    ActiveJobCard, CollapsibleLogsPanel, ErrorDetailsDialog, JobCompletedDialog, JobDetailsDialog,
    JobQueuePanel, QueueOverviewBar, parse_download_state, parse_project_options, project_display_name, project_thumbnail_path,
)
from .ui.sidebar import (
    ALL_ROUTES_BY_INDEX, ALL_ROUTES_BY_KEY, LEGACY_ROUTE_ALIASES, FloatingSidebar, ThemePreviewCard,
)
from .ui.speech_view import SpeechProgressView, SpeechSettingsView
from .ui.storage_view import StorageView
from .ui.style import (
    SectionCard, configure_form_layout, configure_input,
    install_global_wheel_protection, protect_from_wheel, theme_manager,
)
from .ui.theme import SPACING
from .ui.vector_text import VectorLabel
from .ui.youtube_auth_view import YouTubeAuthCard
from .ui.youtube_preview import YouTubePreview
from .worker import FunctionThread, PipelineWorker
from .youtube_metadata import YouTubeMetadata


_PROVIDER_DROPDOWN_SPECS: tuple[tuple[str, str, str], ...] = (
    ("gemini", "Google Gemini", "Google's native Gemini API."),
    ("openai", "OpenAI", "Official OpenAI API."),
    ("custom", "Custom Provider", "OpenAI-compatible APIs and third-party gateways."),
)


class _ProviderComboBox(QComboBox):
    """Provider selector displaying brand names while accepting internal provider IDs."""

    def setCurrentText(self, text: str) -> None:
        idx = self.findData(text)
        if idx >= 0:
            self.setCurrentIndex(idx)
            return
        super().setCurrentText(text)


class MainWindow(QMainWindow):
    PAGE_PROJECT = 0
    PAGE_QUEUE = 1
    PAGE_CLIPS = 2
    PAGE_TEMPLATES = 3
    PAGE_AI_PROVIDERS = 4
    PAGE_TRANSCRIPTION = 5
    PAGE_PERFORMANCE = 6
    PAGE_DEPENDENCIES = 7
    PAGE_GENERAL = 8
    PAGE_APPEARANCE = 9
    PAGE_STORAGE = 10
    PAGE_PUBLISHING = 11

    NAV_ITEMS = [
        "Project", "Processing Queue", "Generated Clips", "Publishing Studio", "Caption Templates",
    ]

    def __init__(self, *, on_startup_stage: Callable[[str, float], None] | None = None) -> None:
        super().__init__()
        if on_startup_stage is not None:
            on_startup_stage("Restoring preferences…", 0.35)
        ensure_directories()
        self.settings = SettingsStore()
        if on_startup_stage is not None:
            on_startup_stage("Restoring workspace…", 0.52)
        self.database = Database()
        self._storage_lock = QLockFile(str(self.database.path.with_suffix(".storage.lock").absolute()))
        self._storage_lock.setStaleLockTime(0)
        if self._storage_lock.tryLock(0):
            try:
                self.database.recover_interrupted_projects()
            finally:
                self._storage_lock.unlock()
        if on_startup_stage is not None:
            on_startup_stage("Preparing media engines…", 0.68)
        self.pipeline = Pipeline(self.database, self.settings)
        self.worker_thread: QThread | None = None
        self.worker: PipelineWorker | None = None
        self.utility_threads: list[FunctionThread] = []
        self.utility_cancel = Event()
        self.utility_done: Callable[[object], None] | None = None
        self.speech_utility_active = False
        self.project_rows: list[dict] | None = None
        self.clip_rows: list[dict] | None = None
        self.queue_paused = False
        self._active_project_id: str | None = None
        self._active_job_progress: int = 0
        self._active_job_stage: str = ""
        self._active_job_stage_detail: str = ""
        self._completed_popups_shown: set[str] = set()
        self._active_completion_dialog: JobCompletedDialog | None = None
        self.closing = False
        self._hydrating_ui = True
        self._loading_provider_form = False
        self._settings_dirty_wired = False
        self._provider_drafts: dict[str, dict[str, object]] = {}
        self._active_form_provider: str = ""
        self._model_load_seq = 0
        self._deps_banner_dismissed = False
        self._deps_check_thread: FunctionThread | None = None
        self._metadata_translate_thread: FunctionThread | None = None
        self._translated_attempt_ids: set[str] = set()
        self.thumb_runner = ThumbnailTaskRunner(self.settings.performance().profile, self)
        self.thumb_runner.completed.connect(self._on_thumbnail_ready)
        self.thumb_runner.failed.connect(self._on_thumbnail_failed)
        self.setWindowTitle("AutoClip Studio")
        if (app := QApplication.instance()) is not None and not app.windowIcon().isNull():
            self.setWindowIcon(app.windowIcon())
        elif (icon_path := asset_path("autoclip.ico")).is_file():
            self.setWindowIcon(QIcon(str(icon_path)))
        ui_state = self.settings.ui_state()
        win_w = max(760, min(2560, int(ui_state.get("window_width") or 1280)))
        win_h = max(560, min(1600, int(ui_state.get("window_height") or 820)))
        self.resize(win_w, win_h)
        self.setMinimumSize(760, 560)
        self._theme = theme_manager()
        self._theme.apply(str(self.settings.data.get("appearance") or "light"))
        install_global_wheel_protection()
        if on_startup_stage is not None:
            on_startup_stage("Building studio workspace…", 0.84)
        self._build_ui()
        self._hydrating_ui = False
        self._wire_settings_dirty_tracking()
        self.settings_dialog.mark_all_clean()
        self._theme.theme_changed.connect(self._on_theme_changed)
        self._on_theme_changed(self._theme.resolved)

    def _build_ui(self) -> None:
        root = QWidget()
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        ui_state = self.settings.ui_state()
        self.sidebar = FloatingSidebar(
            collapsed=bool(ui_state.get("sidebar_collapsed", False)),
            settings_expanded=False,
        )
        self.sidebar.route_selected.connect(self.show_route)
        self.sidebar.settings_requested.connect(self.open_settings)
        self.sidebar.collapsed_changed.connect(self._on_sidebar_collapsed_changed)
        self.brand_label = self.sidebar.brand_label
        self.nav_buttons: list[QPushButton] = self.sidebar.ordered_nav_buttons_by_page_index()
        self.appearance_buttons: dict[str, QPushButton] = {}

        # Inset gutter giving the floating sidebar crisp outer breathing room against the app canvas
        sidebar_gutter = QWidget()
        sidebar_gutter.setStyleSheet("background: transparent;")
        gutter_layout = QVBoxLayout(sidebar_gutter)
        gutter_layout.setContentsMargins(12, 12, 4, 12)
        gutter_layout.setSpacing(0)
        gutter_layout.addWidget(self.sidebar)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._project_page())                             # 0: project
        self.stack.addWidget(self._queue_page())                               # 1: queue
        self.stack.addWidget(self._clips_page())                               # 2: clips
        self.stack.addWidget(self._templates_page())                           # 3: templates
        self.publishing = PublishingStudio(
            FacebookPublishingService(
                self.database.path.with_suffix(".publishing.json"),
                resolve_clip=self.database.get_clip,
            ),
            self.database.clips, self.database.get_clip,
        )
        self.publishing.preview_requested.connect(self._mount_publishing_preview)
        self.stack.addWidget(self.publishing)

        # Mount all Settings categories inside the dedicated modal dialog (preserving every widget & handler)
        general_page = self._general_settings_page()
        appearance_page = self._appearance_settings_page()
        ai_providers_page = self._settings_page()
        transcription_page = self._speech_settings_page()
        performance_page = self._performance_page()
        storage_page = self._storage_page()
        dependencies_page = self._dependencies_page()

        self.settings_dialog = SettingsDialog(
            [
                (
                    SettingsCategorySpec(
                        "settings.general", "General", "settings",
                        "Default export paths, hardware encoding, and cache preferences",
                        explicit_save=True,
                        footer_note="Click Save Changes to store General settings.",
                    ),
                    general_page,
                    self.save_local_settings,
                ),
                (
                    SettingsCategorySpec(
                        "settings.appearance", "Appearance", "sun",
                        "Light, Dark, or System theme and sidebar layout",
                        explicit_save=False,
                        footer_note="Theme and sidebar preferences apply immediately.",
                    ),
                    appearance_page,
                    None,
                ),
                (
                    SettingsCategorySpec(
                        "settings.ai_providers", "AI Providers", "globe",
                        "Connect and manage the AI models used for clip analysis.",
                        explicit_save=True,
                        footer_note="Click Save Changes to store provider configuration securely.",
                    ),
                    ai_providers_page,
                    self.save_provider,
                ),
                (
                    SettingsCategorySpec(
                        "settings.transcription", "Transcription", "captions",
                        "Speech engines, local Whisper models, and language options",
                        explicit_save=True,
                        footer_note="Click Save Changes to persist Transcription preferences.",
                        secondary_action_label="Test Engine",
                        secondary_action=self.speech_settings.test,
                    ),
                    transcription_page,
                    self.speech_settings.save,
                ),
                (
                    SettingsCategorySpec(
                        "settings.performance", "Performance", "clock",
                        "Optimize processing for your device",
                        explicit_save=True,
                        footer_note="Changes apply to new processing jobs.",
                    ),
                    performance_page,
                    self.performance_view._save,
                ),
                (
                    SettingsCategorySpec(
                        "settings.storage", "Storage & Cache", "hard-drive",
                        "Inspect storage, clear cache, and manage generated files",
                        explicit_save=False,
                        footer_note="Cleanup requires confirmation and applies immediately.",
                    ),
                    storage_page,
                    None,
                ),
                (
                    SettingsCategorySpec(
                        "settings.dependencies", "Dependencies", "download",
                        "Inspect, repair, and manage runtimes and Whisper models",
                        explicit_save=False,
                        footer_note="Dependency installations, repairs, and model updates apply directly.",
                    ),
                    dependencies_page,
                    None,
                ),
            ],
            on_category_activated=self._on_settings_category_activated,
            on_discard=self._discard_unsaved_settings,
            parent=self,
        )
        self.settings_dialog.finished.connect(self._on_settings_closed)

        content_host = QWidget()
        content_layout = QVBoxLayout(content_host)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        self.missing_deps_banner = self._build_missing_deps_banner()
        self.missing_deps_banner.hide()
        content_layout.addWidget(self.missing_deps_banner)
        content_layout.addWidget(self.stack, 1)

        layout.addWidget(sidebar_gutter)
        layout.addWidget(content_host, 1)
        self.setCentralWidget(root)
        self.show_page(self.PAGE_PROJECT)

    def _build_missing_deps_banner(self) -> QWidget:
        wrapper = QWidget()
        outer = QVBoxLayout(wrapper)
        outer.setContentsMargins(SPACING["lg"], SPACING["ms"], SPACING["lg"], 0)
        outer.setSpacing(0)

        card = QFrame(objectName="missingDepsBanner", parent=wrapper)
        row = QHBoxLayout(card)
        row.setContentsMargins(SPACING["md"], SPACING["sm"], SPACING["md"], SPACING["sm"])
        row.setSpacing(SPACING["ms"])

        self.missing_deps_icon = QLabel(card)
        self.missing_deps_icon.setFixedSize(18, 18)
        self.missing_deps_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self.missing_deps_icon, 0, Qt.AlignmentFlag.AlignVCenter)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)
        self.missing_deps_title = QLabel(
            "Some required components are missing. Install dependencies to start processing videos.",
            objectName="missingDepsTitle",
            parent=card,
        )
        self.missing_deps_title.setWordWrap(True)
        self.missing_deps_detail = QLabel("", objectName="missingDepsDetail", parent=card)
        self.missing_deps_detail.setWordWrap(True)
        text_col.addWidget(self.missing_deps_title)
        text_col.addWidget(self.missing_deps_detail)
        row.addLayout(text_col, 1)

        self.missing_deps_open_btn = make_button("Open Dependencies", variant="primary", parent=card)
        self.missing_deps_open_btn.setObjectName("depRowAction")
        self.missing_deps_open_btn.clicked.connect(lambda: self.open_settings("settings.dependencies"))

        self.missing_deps_dismiss_btn = make_button("Dismiss", variant="ghost", parent=card)
        self.missing_deps_dismiss_btn.setObjectName("depRowAction")
        self.missing_deps_dismiss_btn.clicked.connect(self._dismiss_missing_deps_banner)

        row.addWidget(self.missing_deps_open_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.missing_deps_dismiss_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        outer.addWidget(card)
        return wrapper

    @Slot()
    def _dismiss_missing_deps_banner(self) -> None:
        self._deps_banner_dismissed = True
        self.missing_deps_banner.hide()

    def _check_missing_dependencies_async(self) -> None:
        if self.closing or self._deps_check_thread is not None:
            return
        cloud_only = self.settings.cloud_only()
        speech = self.settings.speech()
        whisper_model = str(self.settings.data.get("whisper_model") or DEFAULT_TRANSCRIPTION_MODEL)
        thread = FunctionThread(
            lambda: has_missing_dependencies(cloud_only=cloud_only, speech_settings=speech, whisper_model=whisper_model),
            self,
        )
        self._deps_check_thread = thread
        thread.succeeded.connect(self._on_missing_deps_checked)
        thread.finished.connect(self._cleanup_deps_check_thread)
        thread.start()

    @Slot(object)
    def _on_missing_deps_checked(self, payload: object) -> None:
        if self.closing or not isinstance(payload, tuple) or len(payload) != 2:
            return
        any_missing, missing_items = payload
        if not any_missing:
            self.missing_deps_banner.hide()
            return
        if self._deps_banner_dismissed:
            return
        preview = ", ".join(str(item) for item in list(missing_items)[:4])
        if len(missing_items) > 4:
            preview += f" (+{len(missing_items) - 4} more)"
        self.missing_deps_detail.setText(f"Missing: {preview}" if preview else "")
        self.missing_deps_banner.show()

    @Slot()
    def _cleanup_deps_check_thread(self) -> None:
        thread = self._deps_check_thread
        self._deps_check_thread = None
        if thread is not None:
            thread.deleteLater()

    @Slot()
    def _on_dependencies_changed(self) -> None:
        self._check_missing_dependencies_async()

    def _require_feature_dependencies(self, feature: str) -> bool:
        ok, message, _ = check_feature_dependencies(
            feature,
            cloud_only=self.settings.cloud_only(),
            speech_settings=self.settings.speech(),
        )
        if ok:
            return True
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Missing Dependencies")
        box.setText(message)
        open_btn = box.addButton("Open Dependencies", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        if box.clickedButton() is open_btn:
            self.open_settings("settings.dependencies")
        return False

    def _on_sidebar_collapsed_changed(self, collapsed: bool) -> None:
        if hasattr(self, "sidebar_compact_check"):
            with QSignalBlocker(self.sidebar_compact_check):
                self.sidebar_compact_check.setChecked(bool(collapsed))
        if not self._hydrating_ui:
            self.settings.update_ui_state({"sidebar_collapsed": bool(collapsed)}, debounced=False)

    def _on_settings_expanded_changed(self, expanded: bool) -> None:
        if not self._hydrating_ui:
            self.settings.update_ui_state({"settings_expanded": bool(expanded)}, debounced=False)

    def set_appearance(self, mode: str) -> None:
        normalized = mode if mode in {"light", "dark", "system"} else "light"
        self.settings.data["appearance"] = normalized
        self.settings.save()
        for mode_id, btn in self.appearance_buttons.items():
            with QSignalBlocker(btn):
                btn.setChecked(mode_id == normalized)
            if isinstance(btn, ThemePreviewCard):
                btn.apply_theme(self._theme.resolved)
        self._theme.apply(normalized)

    def _on_theme_changed(self, resolved: str) -> None:
        if hasattr(self, "sidebar"):
            self.sidebar.apply_theme(resolved)
        if hasattr(self, "settings_dialog"):
            self.settings_dialog.apply_theme(resolved)
        for btn in self.appearance_buttons.values():
            if isinstance(btn, ThemePreviewCard):
                btn.apply_theme(resolved)
        if hasattr(self, "live_logs"):
            self.live_logs.apply_theme(resolved)
        if hasattr(self, "resolution"):
            self._populate_resolution_combo(str(self.resolution.currentData() or "1080x1920"))
        if hasattr(self, "heatmap_widget"):
            self.heatmap_widget.apply_theme(resolved)
        if hasattr(self, "_source_tab_track"):
            self._style_project_actions()
        if hasattr(self, "dependency_view"):
            self.dependency_view.apply_theme(resolved)
        if hasattr(self, "settings_provider"):
            self._refresh_provider_combo_icons(resolved)
        if hasattr(self, "missing_deps_icon"):
            t_banner = self._theme.tokens
            self.missing_deps_icon.setPixmap(
                lucide_icon("alert-circle", t_banner["semantic_warning"], 16).pixmap(QSize(16, 16))
            )
        if hasattr(self, "queue_overview"):
            self.queue_overview.apply_theme(resolved)
        if hasattr(self, "queue_pause_header_btn"):
            self._sync_queue_header_buttons()
        if hasattr(self, "active_job_card"):
            self.active_job_card.apply_theme(resolved)
        if hasattr(self, "queue_panel"):
            self.queue_panel.apply_theme(resolved)
        if hasattr(self, "logs_panel"):
            self.logs_panel.apply_theme(resolved)
        if hasattr(self, "clips_library"):
            self.clips_library.apply_theme(resolved)
        if hasattr(self, "clip_detail"):
            self.clip_detail.apply_theme(resolved)
        if hasattr(self, "source_hero"):
            self._sync_source_hero()

    def _page(self, title: str, subtitle: str) -> tuple[QWidget, QVBoxLayout]:
        outer = QWidget()
        page = QVBoxLayout(outer)
        page.setContentsMargins(24, 20, 24, 20)
        page.setSpacing(14)
        header = QVBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(4)
        header.addWidget(self._wrapping_label(title, object_name="pageTitle"))
        header.addWidget(self._wrapping_label(subtitle, object_name="muted"))
        page.addLayout(header)
        return outer, page

    @staticmethod
    def _wrapping_label(text: str, *, object_name: str = "") -> QLabel:
        label = QLabel(text, objectName=object_name)
        label.setWordWrap(True)
        label.setMinimumWidth(0)
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        return label

    @staticmethod
    def _scroll_page(content: QWidget) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(content)
        return scroll

    @staticmethod
    def _project_wrapping_label(text: str, *, object_name: str = "") -> QLabel:
        label = VectorLabel(text, objectName=object_name, wordWrap=True)
        label.setMinimumWidth(0)
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        return label

    @staticmethod
    def _project_section_card(title: str = "") -> tuple[QFrame, QVBoxLayout]:
        card = QFrame(objectName="projectSectionCard")
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        if title:
            layout.addWidget(VectorLabel(title, objectName="projectSectionTitle"))
        return card, layout

    def _project_page(self) -> QWidget:
        outer = QWidget()
        page = QVBoxLayout(outer)
        page.setContentsMargins(SPACING["lg"], SPACING["ms"], SPACING["lg"], SPACING["ms"])
        page.setSpacing(0)

        header = QVBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(4)
        header.addWidget(self._project_wrapping_label("Project", object_name="pageTitle"))

        self.project_tabs = QTabBar(objectName="projectWorkflows")
        self.project_tabs.setExpanding(False)
        self.project_tabs.addTab("AI Auto Clipping")
        self.project_tabs.addTab("Manual Clipping")
        header.addWidget(self.project_tabs, alignment=Qt.AlignmentFlag.AlignLeft)
        header.addWidget(QFrame(objectName="projectTabDivider"))
        page.addLayout(header)

        self.project_workflows = QStackedWidget()
        self.project_workflows.addWidget(self._auto_clipping_page())
        self.manual_tab = QWidget()
        self.manual_clipping = None
        self.project_workflows.addWidget(self.manual_tab)
        self.project_tabs.currentChanged.connect(self._mount_manual_clipping)
        self.project_tabs.currentChanged.connect(self.project_workflows.setCurrentIndex)
        page.addWidget(self.project_workflows, 1)
        return outer

    def _mount_manual_clipping(self, index: int) -> None:
        if self.project_workflows.widget(index) is self.manual_tab and self.manual_clipping is None:
            from .ui.manual_clipping.workspace import ManualClippingWorkspace

            self.manual_clipping = ManualClippingWorkspace(settings_provider=lambda: self.settings)
            self.manual_clipping.tasks_idle.connect(self._finish_close)
            self.manual_clipping.export_requested.connect(self._queue_manual_export)
            layout = QVBoxLayout(self.manual_tab)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(self.manual_clipping)

    def _auto_clipping_page(self) -> QWidget:
        outer = QWidget()
        page = QVBoxLayout(outer)
        page.setContentsMargins(0, SPACING["ms"], 0, 0)
        page.setSpacing(SPACING["sm"])

        scroll = QScrollArea()
        self.project_scroll = scroll
        self._project_scroll_anchor: tuple[int, int] | None = None
        self._project_scroll_settle = QTimer(scroll, interval=50, singleShot=True)
        self._project_scroll_settle.timeout.connect(self._finish_project_source_scroll)
        scroll.verticalScrollBar().rangeChanged.connect(self._queue_project_source_scroll)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        content = QWidget()
        form = QVBoxLayout(content)
        form.setContentsMargins(0, 0, 4, SPACING["md"])
        form.setSpacing(SPACING["ms"])

        # ── 1. Source Video Card ──────────────────────────────────────────────
        source_group, source_layout = self._project_section_card()
        source_header = QHBoxLayout()
        source_header.setContentsMargins(0, 0, 0, 0)
        source_header.setSpacing(SPACING["sm"])
        source_header.addWidget(VectorLabel("Source video", objectName="projectSectionTitle"))
        source_header.addStretch(1)

        # Compact inline segmented control in section header
        self._source_tab_track = QFrame(objectName="sourceSegmentedTrack")
        tab_bar = QHBoxLayout(self._source_tab_track)
        tab_bar.setContentsMargins(3, 3, 3, 3)
        tab_bar.setSpacing(2)
        self.youtube_tab_btn = QPushButton("YouTube Link", objectName="sourceSegment")
        self.youtube_tab_btn.setCheckable(True)
        self.youtube_tab_btn.setChecked(True)
        self.youtube_tab_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.youtube_tab_btn.setFixedHeight(28)
        self.local_tab_btn = QPushButton("Local File", objectName="sourceSegment")
        self.local_tab_btn.setCheckable(True)
        self.local_tab_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.local_tab_btn.setFixedHeight(28)
        sources = QButtonGroup(source_group)
        sources.addButton(self.youtube_tab_btn)
        sources.addButton(self.local_tab_btn)
        self.youtube_tab_btn.clicked.connect(lambda: self.set_source_tab(0))
        self.local_tab_btn.clicked.connect(lambda: self.set_source_tab(1))
        tab_bar.addWidget(self.youtube_tab_btn)
        tab_bar.addWidget(self.local_tab_btn)
        source_header.addWidget(self._source_tab_track, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        source_layout.addLayout(source_header)

        # Compact horizontal preview thumbnail + inline metadata
        media_row = QHBoxLayout()
        media_row.setContentsMargins(0, 0, 0, 0)
        media_row.setSpacing(SPACING["ms"])
        self.source_hero = SourceHeroPreview()
        media_row.addWidget(self.source_hero, 0, Qt.AlignmentFlag.AlignTop)

        meta_block = QVBoxLayout()
        meta_block.setContentsMargins(0, 2, 0, 2)
        meta_block.setSpacing(3)
        self.source_meta_title = self._project_wrapping_label("No video selected", object_name="cardTitle")
        self.source_meta_channel = self._project_wrapping_label("", object_name="muted")
        self.source_meta_channel.hide()
        self.source_meta_stats = self._project_wrapping_label(
            "Paste a YouTube link or choose a local file to inspect duration and resolution.",
            object_name="helperText",
        )
        meta_block.addWidget(self.source_meta_title)
        meta_block.addWidget(self.source_meta_channel)
        meta_block.addWidget(self.source_meta_stats)
        meta_block.addStretch(1)
        media_row.addLayout(meta_block, 1)
        source_layout.addLayout(media_row)

        # Input URL or local file row
        self.source_stack = QStackedWidget()
        yt_pane = QWidget()
        yt_layout = QVBoxLayout(yt_pane)
        yt_layout.setContentsMargins(0, 0, 0, 0)
        yt_layout.setSpacing(SPACING["xs"])
        self.source_input = QLineEdit()
        self.source_input.setFixedHeight(34)
        self.source_input.setAccessibleName("YouTube video URL")
        self.source_input.setPlaceholderText("Paste a YouTube video or Shorts URL…")
        self.youtube_preview = YouTubePreview()
        self.youtube_preview.setParent(yt_pane)
        self.youtube_preview.hide()
        yt_input_row = QHBoxLayout()
        yt_input_row.setContentsMargins(0, 0, 0, 0)
        yt_input_row.setSpacing(SPACING["sm"])
        yt_input_row.addWidget(self.source_input, 1)
        self.youtube_load = self.youtube_preview.retry
        self.youtube_load.setText("Load preview")
        self.youtube_load.setObjectName("")
        self.youtube_load.setFixedHeight(34)
        self.youtube_load.setMinimumWidth(112)
        self.youtube_load.setEnabled(False)
        self.youtube_remove = QPushButton("Remove", objectName="subtle")
        self.youtube_remove.setFixedHeight(34)
        self.youtube_remove.setAccessibleName("Remove YouTube source")
        self.youtube_remove.clicked.connect(self.source_input.clear)
        self.youtube_remove.hide()
        yt_input_row.addWidget(self.youtube_load)
        yt_input_row.addWidget(self.youtube_remove)
        yt_layout.addLayout(yt_input_row)
        self.youtube_preview.presentation_changing.connect(self._anchor_project_source_scroll)
        self.youtube_preview.progressive_changed.connect(self._sync_source_hero)
        self.youtube_preview.metadata_changed.connect(self._update_project_name)
        self.youtube_preview.idle.connect(self._finish_close)
        self.youtube_preview.state_changed.connect(self._on_youtube_preview_state)
        self.source_input.textChanged.connect(self.youtube_preview.set_source)
        self.source_stack.addWidget(yt_pane)

        local_pane = QWidget()
        local_layout = QVBoxLayout(local_pane)
        local_layout.setContentsMargins(0, 0, 0, 0)
        local_layout.setSpacing(SPACING["xs"])
        self.local_drop_zone = LocalVideoDropZone()
        self.local_drop_zone.browse_btn.setFixedHeight(34)
        self.local_drop_zone.browse_requested.connect(self.browse_source)
        self.local_drop_zone.file_dropped.connect(self._set_local_source)
        local_layout.addWidget(self.local_drop_zone)
        self.local_source_input = QLineEdit()
        self.local_source_input.setFixedHeight(34)
        self.local_source_input.setAccessibleName("Local video file path")
        self.local_source_input.setAcceptDrops(False)
        self.local_source_input.setPlaceholderText("Choose or drop a local video…")
        self.local_source_input.textChanged.connect(self._on_local_text_changed)
        local_row = self.local_drop_zone.row
        local_row.insertWidget(0, self.local_source_input, 1)
        self.local_remove = QPushButton("Remove", objectName="subtle")
        self.local_remove.setFixedHeight(34)
        self.local_remove.setAccessibleName("Remove local video")
        self.local_remove.clicked.connect(lambda: self._set_local_source(""))
        self.local_remove.hide()
        local_row.addWidget(self.local_remove)
        self.local_preview = LocalVideoPreview()
        self.local_preview.setParent(local_pane)
        self.local_preview.hide()
        self.local_preview.presentation_changing.connect(self._anchor_project_source_scroll)
        self.local_preview.state_changed.connect(self._on_local_preview_state)
        self.local_preview.idle.connect(self._finish_close)
        self.source_stack.addWidget(local_pane)
        source_layout.addWidget(self.source_stack)

        # Compact contextual Audience Replay strip (expands when heatmap data is available)
        self.heatmap_widget = AudienceHeatmapWidget()
        source_layout.addWidget(self.heatmap_widget)

        # Compact Transcription & Subtitle options row
        source_layout.addWidget(QFrame(objectName="divider"))
        self.use_yt_subtitles_check = QCheckBox("Use YouTube subtitles")
        self.use_yt_subtitles_check.setChecked(bool(self.settings.project_defaults().get("use_youtube_subtitles", False)))
        self.use_yt_subtitles_check.toggled.connect(self._persist_project_preferences)
        self.use_yt_subtitles_check.setToolTip(
            "Uses YouTube subtitles when available; otherwise falls back to Whisper."
        )
        self.import_srt_check = QCheckBox("Import existing SRT")
        self.import_srt_check.setToolTip(
            "Import an external .srt subtitle file instead of running automatic transcription."
        )
        self.import_srt_check.toggled.connect(self._toggle_srt_panel)
        self.subtitle_options_row = ResponsiveSubtitleRow(
            self.use_yt_subtitles_check, self.import_srt_check,
        )
        source_layout.addWidget(self.subtitle_options_row)

        self.srt_panel = QWidget(objectName="projectSrtFields")
        srt_layout = QVBoxLayout(self.srt_panel)
        srt_layout.setContentsMargins(0, 2, 0, 0)
        srt_layout.setSpacing(SPACING["xs"])
        srt_row = QHBoxLayout()
        srt_row.setContentsMargins(0, 0, 0, 0)
        srt_row.setSpacing(SPACING["sm"])
        self.srt_input = QLineEdit()
        self.srt_input.setFixedHeight(34)
        self.srt_input.setAccessibleName("Subtitle .srt file path")
        self.srt_input.setPlaceholderText("Choose an .srt file…")
        self.srt_input.textChanged.connect(self._validate_srt_inputs)
        srt_browse = QPushButton("Browse")
        srt_browse.setFixedHeight(34)
        srt_browse.clicked.connect(self.browse_srt)
        self.srt_offset = protect_from_wheel(QDoubleSpinBox())
        self.srt_offset.setFixedHeight(34)
        self.srt_offset.setRange(-60.0, 60.0)
        self.srt_offset.setSingleStep(0.25)
        self.srt_offset.setDecimals(2)
        self.srt_offset.setSuffix(" s")
        self.srt_offset.setToolTip("Optional subtitle timing offset in seconds")
        self.srt_offset.valueChanged.connect(self._validate_srt_inputs)
        srt_row.addWidget(self.srt_input, 1)
        srt_row.addWidget(srt_browse)
        offset_label = VectorLabel("Offset", objectName="projectFieldLabel")
        offset_label.setBuddy(self.srt_offset)
        self.srt_offset.setAccessibleName("Subtitle offset")
        srt_row.addWidget(offset_label)
        srt_row.addWidget(self.srt_offset)
        srt_layout.addLayout(srt_row)
        self.srt_status = VectorLabel("Select an .srt file to validate cues and language.", objectName="muted", wordWrap=True)
        srt_layout.addWidget(self.srt_status)
        self._srt_result: SrtValidationResult | None = None
        self._srt_error: str = ""
        self.srt_panel.hide()
        source_layout.addWidget(self.srt_panel)
        self.set_source_tab(0)
        form.addWidget(source_group)

        # ── 2. Clip Settings Card ─────────────────────────────────────────────
        proj_defaults = self.settings.project_defaults()
        settings_group, settings_layout = self._project_section_card("Clip settings")
        self.clip_count = configure_input(self._spin(1, 10, int(proj_defaults.get("clip_count", 3))))
        self.min_duration = configure_input(self._spin(10, 120, int(proj_defaults.get("min_duration", 25)), " sec"))
        self.max_duration = configure_input(self._spin(15, 180, int(proj_defaults.get("max_duration", 60)), " sec"))
        self.min_duration.setFixedHeight(34)
        self.max_duration.setFixedHeight(34)
        self.resolution = configure_rich_combo(configure_input(QComboBox(), min_contents_length=28))
        self.resolution.setParent(settings_group)
        self.resolution.hide()
        self.resolution.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.output_format = self.resolution
        initial_res = self._resolve_initial_resolution(
            str(proj_defaults.get("resolution", "")),
            str(proj_defaults.get("aspect_ratio", "9:16")),
        )
        self._populate_resolution_combo(initial_res)
        self.clip_count.valueChanged.connect(self._persist_project_preferences)
        self.min_duration.valueChanged.connect(self._persist_project_preferences)
        self.max_duration.valueChanged.connect(self._persist_project_preferences)
        self.resolution.currentIndexChanged.connect(self._persist_project_preferences)

        # Coordinated row: Number of clips (left) + Clip duration range (right)
        count_pane = QWidget(objectName="projectCountPane")
        count_fields = QVBoxLayout(count_pane)
        count_fields.setContentsMargins(0, 0, 0, 0)
        count_fields.setSpacing(6)
        count_fields.addWidget(VectorLabel("Number of clips", objectName="projectFieldLabel"))
        counts = QHBoxLayout()
        counts.setContentsMargins(0, 0, 0, 0)
        counts.setSpacing(6)
        self.clip_count.setObjectName("centeredSpin")
        self.clip_count.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if self.clip_count.lineEdit() is not None:
            self.clip_count.lineEdit().setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.clip_count.setAccessibleName("Custom number of clips")
        self.clip_count.setFixedSize(82, 34)
        preset_group = QButtonGroup(settings_group)
        presets = {}
        for count in (3, 4, 6, 10):
            button = QPushButton(str(count), objectName="clipCountPreset", checkable=True)
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setAccessibleName(f"{count} clips")
            button.clicked.connect(lambda _checked=False, value=count: self.clip_count.setValue(value))
            preset_group.addButton(button)
            presets[count] = button
            counts.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        counts.addSpacing(2)
        custom_label = VectorLabel("Custom", objectName="helperText")
        custom_label.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        custom_label.setBuddy(self.clip_count)
        counts.addWidget(custom_label, 0, Qt.AlignmentFlag.AlignVCenter)
        counts.addWidget(self.clip_count, 0, Qt.AlignmentFlag.AlignVCenter)
        counts.addStretch(1)

        def sync_count(count: int) -> None:
            preset_group.setExclusive(False)
            for value, button in presets.items():
                button.setChecked(value == count)
            preset_group.setExclusive(True)

        self.clip_count.valueChanged.connect(sync_count)
        sync_count(self.clip_count.value())
        count_fields.addLayout(counts)

        duration_pane = QWidget(objectName="projectDurationPane")
        duration_fields = QVBoxLayout(duration_pane)
        duration_fields.setContentsMargins(0, 0, 0, 0)
        duration_fields.setSpacing(6)
        duration_fields.addWidget(VectorLabel("Clip duration (min – max)", objectName="projectFieldLabel"))
        duration_row = QHBoxLayout()
        duration_row.setContentsMargins(0, 0, 0, 0)
        duration_row.setSpacing(8)
        self.min_duration.setAccessibleName("Minimum duration")
        self.max_duration.setAccessibleName("Maximum duration")
        duration_row.addWidget(self.min_duration, 1)
        dash_lbl = VectorLabel("–", objectName="muted")
        dash_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        duration_row.addWidget(dash_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        duration_row.addWidget(self.max_duration, 1)
        duration_fields.addLayout(duration_row)

        self.project_settings_pair = ResponsiveProjectPair(
            count_pane, duration_pane, breakpoint=500, stretches=(1, 1),
        )
        settings_layout.addWidget(self.project_settings_pair)

        format_fields = QVBoxLayout()
        format_fields.setContentsMargins(0, 2, 0, 0)
        format_fields.setSpacing(6)
        format_fields.addWidget(VectorLabel("Output format", objectName="projectFieldLabel"))
        choices = [(value, title.split(" (", 1)[0],
                    f"{value.replace('x', ' × ')} · {ratio}\n{description}", ratio)
                   for value, ratio, title, description, _recommended in self._OUTPUT_FORMATS]
        self.project_formats = ProjectChoices(self.resolution, choices, self._aspect_ratio_tile_icon, formats=True)
        format_fields.addWidget(self.project_formats)
        settings_layout.addLayout(format_fields)
        form.addWidget(settings_group)

        # ── 3. Framing and Captions Card ──────────────────────────────────────
        automation, auto_layout = self._project_section_card("Framing and captions")
        auto_layout.addWidget(VectorLabel("Caption styling", objectName="projectSubheading"))
        creative_panes = []
        for name in ("projectFramingFields", "projectCaptionFields"):
            pane = QWidget(objectName=name)
            layout = configure_form_layout(QFormLayout(pane), vertical_spacing=8)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
            creative_panes.append((pane, layout))
        (framing_fields, self._project_framing_form), (caption_fields, self._project_caption_form) = creative_panes
        self.project_creative_pair = ResponsiveProjectPair(
            framing_fields, caption_fields, breakpoint=520, stretches=(1, 1),
        )
        auto_layout.addWidget(self.project_creative_pair)

        self.reframe_combo = configure_rich_combo(configure_input(QComboBox()))
        self.reframe_combo.setFixedHeight(34)
        _reframe_descs = {
            "auto": ("crop", "Single-speaker 9:16 portrait tracking (Recommended)", True),
            "active_speaker": ("audio-lines", "Focus on the currently speaking host", False),
            "split_screen": ("grid", "Stacked two-host podcast layout", False),
            "fit_original": ("monitor", "Keep full original frame without cropping", False),
            "off": ("square", "Disable smart reframing", False),
        }
        for idx_r, (code, label) in enumerate(REFRAME_MODES):
            self.reframe_combo.addItem(label, code)
            ico, desc, rec = _reframe_descs.get(code, ("crop", "", False))
            set_combo_item_meta(self.reframe_combo, idx_r, description=desc, recommended=rec, icon_name=ico)
        self.reframe_combo.setToolTip(
            "Auto Smart Reframe keeps single-speaker 9:16 portrait framing by default.\n"
            "Select Podcast Split Screen manually if you want a stacked two-host layout."
        )
        saved_reframe = str(proj_defaults.get("reframe_mode", "auto"))
        reframe_idx = self.reframe_combo.findData(saved_reframe)
        self.reframe_combo.setCurrentIndex(reframe_idx if reframe_idx >= 0 else 0)

        self.reframe_style_combo = configure_rich_combo(configure_input(QComboBox()))
        self.reframe_style_combo.setFixedHeight(34)
        _style_descs = {
            "natural": ("scale", "Balanced editorial switching", True),
            "stable": ("sliders-horizontal", "Longer holds, fewer camera cuts", False),
            "dynamic": ("zap", "Faster turns between speakers", False),
        }
        for idx_s, (code, label) in enumerate(REFRAME_STYLES):
            self.reframe_style_combo.addItem(label, code)
            ico_s, desc_s, rec_s = _style_descs.get(code, ("sliders-horizontal", "", False))
            set_combo_item_meta(self.reframe_style_combo, idx_s, description=desc_s, recommended=rec_s, icon_name=ico_s)
        saved_style = str(proj_defaults.get("reframe_style", "natural"))
        style_idx = self.reframe_style_combo.findData(saved_style)
        self.reframe_style_combo.setCurrentIndex(style_idx if style_idx >= 0 else 0)
        self.reframe_style_combo.setToolTip(
            "Natural: balanced editorial switching · Stable: longer holds, fewer cuts · Dynamic: faster turns"
        )
        self.reframe_style_combo.setEnabled((self.reframe_combo.currentData() or "auto") not in ("off", "fit_original"))
        self.reframe_style_combo.currentIndexChanged.connect(self._persist_project_preferences)

        self.face_tracking = QCheckBox("Auto face tracking")
        self.face_tracking.setChecked((self.reframe_combo.currentData() or "auto") != "off")
        self.face_tracking.hide()
        self.reframe_combo.currentIndexChanged.connect(self._on_reframe_mode_changed)

        self.captions = QCheckBox("Animated word captions")
        self.captions.setChecked(bool(proj_defaults.get("captions", True)))
        self.captions.toggled.connect(self._on_project_captions_toggled)
        self._caption_anim_box = QFrame(objectName="captionAnimationRow")
        self._caption_anim_box.setFixedHeight(34)
        caption_anim_lay = QHBoxLayout(self._caption_anim_box)
        caption_anim_lay.setContentsMargins(10, 0, 10, 0)
        caption_anim_lay.setSpacing(0)
        caption_anim_lay.addWidget(self.captions)
        caption_anim_lay.addStretch(1)

        self.template_combo = configure_input(QComboBox())
        self.template_combo.setFixedHeight(34)
        self.template_combo.addItems(TEMPLATES.keys())
        self.template_combo.setCurrentText(self.default_template())
        self.template_combo.currentTextChanged.connect(self._on_project_template_changed)

        reframe_lbl = VectorLabel("Smart reframing", objectName="projectFieldLabel")
        reframe_lbl.setBuddy(self.reframe_combo)
        reframe_style_lbl = VectorLabel("Reframing style", objectName="projectFieldLabel")
        reframe_style_lbl.setBuddy(self.reframe_style_combo)
        template_lbl = VectorLabel("Caption template", objectName="projectFieldLabel")
        template_lbl.setBuddy(self.template_combo)
        anim_lbl = VectorLabel("Caption animation", objectName="projectFieldLabel")
        self._project_framing_form.addRow(reframe_lbl, self.reframe_combo)
        self._project_framing_form.addRow(reframe_style_lbl, self.reframe_style_combo)
        self._project_caption_form.addRow(template_lbl, self.template_combo)
        self._project_caption_form.addRow(anim_lbl, self._caption_anim_box)

        auto_layout.addWidget(QFrame(objectName="divider"))

        # Bottom section — Caption Positioning
        pos_header = QHBoxLayout()
        pos_header.setContentsMargins(0, 0, 0, 0)
        pos_header.setSpacing(SPACING["sm"])
        pos_header.addWidget(VectorLabel("Caption positioning", objectName="projectSubheading"), 0, Qt.AlignmentFlag.AlignVCenter)
        pos_header.addStretch(1)
        self.reset_caption_position_btn = QPushButton("Reset to Default", objectName="compactButton")
        self.reset_caption_position_btn.setFixedHeight(26)
        self.reset_caption_position_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_caption_position_btn.setAccessibleName("Reset caption position to default")
        self.reset_caption_position_btn.setToolTip("Restore default 73% chest height, face avoidance, and safe area guide.")
        self.reset_caption_position_btn.clicked.connect(self.reset_project_caption_positioning)
        pos_header.addWidget(self.reset_caption_position_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        auto_layout.addLayout(pos_header)

        pos_left = QWidget(objectName="projectPosSliderPane")
        pos_left_lay = QVBoxLayout(pos_left)
        pos_left_lay.setContentsMargins(0, 0, 0, 0)
        pos_left_lay.setSpacing(6)
        slider_hdr = QHBoxLayout()
        slider_hdr.setContentsMargins(0, 0, 0, 0)
        slider_hdr.setSpacing(8)
        slider_field_lbl = VectorLabel("Vertical position", objectName="projectFieldLabel")
        self.caption_y_value_label = VectorLabel("73%", objectName="projectSummaryValue")
        self.caption_y_value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        slider_hdr.addWidget(slider_field_lbl)
        slider_hdr.addStretch(1)
        slider_hdr.addWidget(self.caption_y_value_label)
        pos_left_lay.addLayout(slider_hdr)
        self.caption_y_slider = protect_from_wheel(QSlider(Qt.Orientation.Horizontal))
        self.caption_y_slider.setRange(round(CAPTION_Y_MIN * 100), round(CAPTION_Y_MAX * 100))
        self.caption_y_slider.setSingleStep(1)
        self.caption_y_slider.setPageStep(5)
        self.caption_y_slider.setFixedHeight(32)
        self.caption_y_slider.setAccessibleName("Caption vertical position slider")
        self.caption_y_slider.setToolTip("Adjust vertical caption placement (default 73% sits below speaker faces).")
        slider_field_lbl.setBuddy(self.caption_y_slider)
        pos_left_lay.addWidget(self.caption_y_slider)

        pos_right = QWidget(objectName="projectPosPlatformPane")
        pos_right_lay = QVBoxLayout(pos_right)
        pos_right_lay.setContentsMargins(0, 0, 0, 0)
        pos_right_lay.setSpacing(6)
        platform_lbl = VectorLabel("Platform guide", objectName="projectFieldLabel")
        self.caption_safe_platform_combo = configure_input(QComboBox())
        self.caption_safe_platform_combo.setFixedHeight(34)
        self.caption_safe_platform_combo.setAccessibleName("Platform safe area preset")
        self.caption_safe_platform_combo.setToolTip("Select target platform UI safe-area bounds for placement and preview.")
        for key, safe in PLATFORM_SAFE_AREAS.items():
            self.caption_safe_platform_combo.addItem(safe.label, key)
        platform_lbl.setBuddy(self.caption_safe_platform_combo)
        pos_right_lay.addWidget(platform_lbl)
        pos_right_lay.addWidget(self.caption_safe_platform_combo)

        self.project_pos_pair = ResponsiveProjectPair(
            pos_left, pos_right, breakpoint=520, stretches=(1, 1),
        )
        auto_layout.addWidget(self.project_pos_pair)

        self.caption_avoid_faces_check = QCheckBox("Avoid Covering Faces")
        self.caption_avoid_faces_check.setToolTip(
            "Uses detected face tracking zones to keep subtitles clear of visible speakers."
        )
        self.caption_safe_area_check = QCheckBox("Show Platform Safe Area")
        self.caption_safe_area_check.setToolTip(
            "Overlays platform UI bounds in the composition preview (never burned into export)."
        )
        self.caption_pos_toggles_row = ResponsiveSubtitleRow(
            self.caption_avoid_faces_check, self.caption_safe_area_check,
        )
        auto_layout.addWidget(self.caption_pos_toggles_row)

        self.set_project_caption_positioning(*self.settings.caption_positioning())
        self.caption_y_slider.valueChanged.connect(self._on_project_caption_positioning_changed)
        self.caption_avoid_faces_check.toggled.connect(self._on_project_caption_positioning_changed)
        self.caption_safe_area_check.toggled.connect(self._on_project_caption_positioning_changed)
        self.caption_safe_platform_combo.currentIndexChanged.connect(self._on_project_caption_positioning_changed)

        self.caption_status_note = self._project_wrapping_label("", object_name="helperText")
        auto_layout.addWidget(self.caption_status_note)
        self._sync_caption_controls_state(self.captions.isChecked())
        form.addWidget(automation)

        # ── 4. Highlight Detection Card ───────────────────────────────────────
        hl_group, hl_layout = self._project_section_card("Highlight detection")
        self._highlight_form = configure_form_layout(QFormLayout(), vertical_spacing=8)
        self.highlight_mode_combo = configure_input(QComboBox(hl_group))
        self.highlight_mode_combo.hide()
        modes = [
            ("smart", "Smart Detection", "Local analysis · No API key", "zap"),
            ("ai", "AI Analysis", "Context-aware AI selection", "brain"),
            ("most_replayed", "Most Replayed", "YouTube audience peaks", "chart-no-axes-column"),
            ("hybrid", "Hybrid Analysis", "AI + replay signals", "layers"),
        ]
        for mode, label, _description, _icon in modes:
            self.highlight_mode_combo.addItem(label, mode)
        saved_hl_mode = str(proj_defaults.get("highlight_mode") or "")
        hl_idx = self.highlight_mode_combo.findData(saved_hl_mode)
        if hl_idx < 0:
            provider = str(self.settings.data.get("active_provider") or "gemini")
            hl_idx = self.highlight_mode_combo.findData("ai" if self.settings.api_key(provider) else "smart")
        self.highlight_mode_combo.setCurrentIndex(hl_idx)
        self.highlight_mode_combo.currentIndexChanged.connect(self._on_highlight_mode_changed)
        self.project_modes = ProjectChoices(self.highlight_mode_combo, modes, lucide_icon)
        hl_layout.addWidget(self.project_modes)

        # Compact inline contextual guidance bar with action buttons right beside message
        self.highlight_notice_box = QFrame(objectName="projectInlineNotice")
        notice_row = QHBoxLayout(self.highlight_notice_box)
        notice_row.setContentsMargins(10, 7, 10, 7)
        notice_row.setSpacing(SPACING["sm"])
        self.highlight_mode_note = self._project_wrapping_label("", object_name="muted")
        self.highlight_recovery = QWidget(objectName="projectReplayActions")
        recovery_actions = QHBoxLayout(self.highlight_recovery)
        recovery_actions.setContentsMargins(0, 0, 0, 0)
        recovery_actions.setSpacing(6)
        self.highlight_switch_smart = QPushButton("Switch to Smart Detection", objectName="compactButton")
        self.highlight_switch_smart.setCursor(Qt.CursorShape.PointingHandCursor)
        self.highlight_switch_smart.clicked.connect(lambda: self._select_highlight_mode("smart"))
        self.highlight_switch_ai = QPushButton("Use AI Analysis", objectName="compactButton")
        self.highlight_switch_ai.setCursor(Qt.CursorShape.PointingHandCursor)
        self.highlight_switch_ai.clicked.connect(lambda: self._select_highlight_mode("ai"))
        recovery_actions.addWidget(self.highlight_switch_smart)
        recovery_actions.addWidget(self.highlight_switch_ai)
        notice_row.addWidget(self.highlight_mode_note, 1)
        notice_row.addWidget(self.highlight_recovery, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        hl_layout.addWidget(self.highlight_notice_box)

        saved_ai_weight = max(0, min(100, int(proj_defaults.get("ai_weight_pct", 60))))
        self.hybrid_weight_spin = configure_input(self._spin(0, 100, saved_ai_weight, "% AI"))
        self.hybrid_weight_spin.setFixedSize(112, 34)
        self.hybrid_weight_row = QWidget(objectName="projectHybridWeight")
        weights = QHBoxLayout(self.hybrid_weight_row)
        weights.setContentsMargins(0, 0, 0, 0)
        weights.setSpacing(SPACING["sm"])
        self.hybrid_replay_weight = VectorLabel(f"{100 - saved_ai_weight}% replay", objectName="helperText")
        weights.addWidget(self.hybrid_weight_spin)
        weights.addWidget(self.hybrid_replay_weight)
        weights.addStretch()
        self.hybrid_weight_spin.setAccessibleName("Hybrid weighting")
        self.hybrid_weight_spin.setToolTip("Adjust Hybrid ranking weight between AI content score and audience replay score")
        self.hybrid_weight_spin.valueChanged.connect(self._on_hybrid_weight_changed)
        weighting_label = VectorLabel("Hybrid weighting", objectName="projectFieldLabel")
        weighting_label.setBuddy(self.hybrid_weight_spin)
        self._highlight_form.addRow(weighting_label, self.hybrid_weight_row)
        hl_layout.addLayout(self._highlight_form)
        self._on_highlight_mode_changed()
        form.addWidget(hl_group)

        # Fallback slot at bottom of left column for narrow windows (< 860px)
        self._preview_fallback_layout = QVBoxLayout()
        self._preview_fallback_layout.setContentsMargins(0, 0, 0, 0)
        self._preview_fallback_layout.setSpacing(0)
        form.addLayout(self._preview_fallback_layout)
        form.addStretch(1)
        scroll.setWidget(content)

        # ── Docked Full-Height Right Inspector (Output & Generation) ──────────
        self.generate_button = QPushButton("Generate Shorts", objectName="primary")
        self.generate_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.generate_button.clicked.connect(self.generate)

        self.project_output_panel = OutputSummaryPanel(
            generate_button=self.generate_button,
        )
        self.project_output_spec = self.project_output_panel.spec_label
        self.project_composition = self.project_output_panel.composition
        self.project_composition.caption_y_picked.connect(self._on_preview_caption_y_picked)
        self.project_output_note = self.project_output_panel.note_label
        self.project_readiness = self.project_output_panel.status_label
        self.project_footer = self.project_output_panel

        self.project_workspace = ResponsiveProjectWorkspace(
            scroll,
            self.project_output_panel,
            self._preview_fallback_layout,
            breakpoint=920,
            min_right_width=360,
            max_right_width=420,
            right_ratio=0.29,
        )
        page.addWidget(self.project_workspace, 1)

        for field in (self.source_input, self.local_source_input, self.srt_input):
            field.textChanged.connect(self._refresh_project_footer)
        self.source_stack.currentChanged.connect(self._refresh_project_footer)
        self.import_srt_check.toggled.connect(self._refresh_project_footer)
        for field in (self.min_duration, self.max_duration):
            field.valueChanged.connect(lambda: self._sync_highlight_mode_availability(refresh_replay=True))
        self._refresh_project_config_summary()
        self._style_project_actions()
        self._refresh_project_footer()
        return outer

    def _style_project_actions(self) -> None:
        t = theme_manager().tokens
        if hasattr(self, "project_config_shortcut"):
            self.project_config_shortcut.setIcon(lucide_icon("settings", t["text_secondary"], 15))
        if hasattr(self, "_source_tab_track"):
            yt_active = self.youtube_tab_btn.isChecked()
            self.youtube_tab_btn.setIcon(
                lucide_icon("youtube", t["brand_selected_fg"] if yt_active else t["text_secondary"], 14)
            )
            self.local_tab_btn.setIcon(
                lucide_icon("folder-open", t["brand_selected_fg"] if not yt_active else t["text_secondary"], 14)
            )

    def _queue_page(self) -> QWidget:
        outer = QWidget()
        page = QVBoxLayout(outer)
        page.setContentsMargins(SPACING["lg"], SPACING["md"], SPACING["lg"], SPACING["lg"])
        page.setSpacing(SPACING["md"])

        # Compact horizontal page header
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(SPACING["md"])
        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(2)
        title_col.addWidget(self._wrapping_label("Processing Queue", object_name="pageTitle"))
        title_col.addWidget(self._wrapping_label("Track processing progress and manage your jobs.", object_name="muted"))
        header.addLayout(title_col, 1)

        header_actions = QHBoxLayout()
        header_actions.setContentsMargins(0, 0, 0, 0)
        header_actions.setSpacing(SPACING["sm"])
        self.queue_pause_header_btn = QPushButton("Pause Queue", objectName="subtle")
        self.queue_pause_header_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.queue_pause_header_btn.setFixedHeight(34)
        self.queue_pause_header_btn.setMinimumWidth(134)
        self.queue_pause_header_btn.clicked.connect(lambda: self.toggle_queue_paused(not self.queue_paused))
        self.queue_new_project_btn = QPushButton("New Project", objectName="primary")
        self.queue_new_project_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.queue_new_project_btn.setFixedHeight(34)
        self.queue_new_project_btn.clicked.connect(lambda: self.show_page(self.PAGE_PROJECT))
        header_actions.addWidget(self.queue_pause_header_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        header_actions.addWidget(self.queue_new_project_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addLayout(header_actions, 0)
        header.setAlignment(header_actions, Qt.AlignmentFlag.AlignVCenter)
        page.addLayout(header)

        self.queue_overview = QueueOverviewBar()
        self.queue_overview.pause_toggled.connect(self.toggle_queue_paused)
        page.addWidget(self.queue_overview)

        self.active_job_card = ActiveJobCard(self.cancel_processing, self.pause_processing)
        self.active_job_card.new_project_requested.connect(lambda: self.show_page(self.PAGE_PROJECT))
        page.addWidget(self.active_job_card)

        self.processing_status_row = self.active_job_card.processing_status_row
        self.processing_progress_row = self.active_job_card.processing_progress_row
        self.queue_status = self.active_job_card.queue_status
        self.pause_button = self.active_job_card.pause_button
        self.cancel_button = self.active_job_card.cancel_button
        self.progress_bar = self.active_job_card.progress_bar
        self.progress_text = self.active_job_card.progress_text
        self.download_view = self.active_job_card.download_view
        self.speech_progress = self.active_job_card.speech_progress

        self.queue_panel = JobQueuePanel()
        self.queue_panel.selection_changed.connect(self._update_retry_button)
        self.queue_panel.action_triggered.connect(self._handle_queue_action)
        self.queue_overview.filter_selected.connect(self.queue_panel.set_filter)
        self.queue_panel.filter_changed.connect(self.queue_overview.set_active_filter)
        self.queue_panel.set_log_provider(self._related_logs_for_project)
        self.retry_analysis_button = self.queue_panel.retry_analysis_button
        self.retry_analysis_button.clicked.connect(self.retry_analysis)
        page.addWidget(self.queue_panel, 0)

        self.logs_panel = CollapsibleLogsPanel(self.export_logs)
        self.live_logs = self.logs_panel.live_logs
        page.addWidget(self.logs_panel, 0)
        page.addStretch(1)

        self._sync_queue_header_buttons()
        self.queue_scroll = self._scroll_page(outer)
        self.queue_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.queue_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        return self.queue_scroll

    def _sync_queue_header_buttons(self) -> None:
        if not hasattr(self, "queue_pause_header_btn"):
            return
        t = theme_manager().tokens
        if self.queue_paused:
            self.queue_pause_header_btn.setText("Resume Queue")
            self.queue_pause_header_btn.setIcon(lucide_icon("play", t["text_primary"], 14))
        else:
            self.queue_pause_header_btn.setText("Pause Queue")
            self.queue_pause_header_btn.setIcon(lucide_icon("pause", t["text_primary"], 14))
        self.queue_pause_header_btn.setIconSize(QSize(14, 14))
        if hasattr(self, "queue_new_project_btn"):
            self.queue_new_project_btn.setIcon(lucide_icon("plus", t["text_on_brand"], 14))
            self.queue_new_project_btn.setIconSize(QSize(14, 14))

    def _related_logs_for_project(self, project: dict) -> list[str]:
        if not hasattr(self, "live_logs"):
            return []
        pid = str(project.get("id") or "").lower()
        title = project_display_name(project).lower()
        entries = list(getattr(self.live_logs, "_entries", ()))
        matched = [
            line for _lvl, line in entries
            if (pid and pid in line.lower()) or (title and len(title) >= 4 and title in line.lower())
        ]
        return matched[-15:]

    def export_logs(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(self, "Export logs", "autoclip-logs.txt", "Text files (*.txt)")
        if not filename:
            return
        path = Path(filename)
        if not path.suffix:
            path = path.with_suffix(".txt")
        try:
            path.write_text(self.live_logs.log_text(), encoding="utf-8")
        except OSError as error:
            QMessageBox.warning(self, "Log export failed", redact(str(error)))

    def _clips_page(self) -> QWidget:
        outer, page = self._page("Generated Clips", "Inspect, preview, and manage your exported shorts")
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(8)
        self.clips_library = ClipLibraryPanel()
        self.clips_library.clip_selected.connect(self._on_clip_selected)
        self.clips_library.export_all_requested.connect(self.export_all_clips)
        self.clips_library.open_clip_requested.connect(self._open_clip_item)
        self.clips_library.open_clip_folder_requested.connect(self._open_clip_folder_item)
        self.clips_library.delete_clips_requested.connect(self._confirm_and_delete_clips)
        self.clips_library.publish_clips_requested.connect(self._publish_clips)
        self.clips_library.translate_clips_requested.connect(lambda items: self._translate_clips_metadata(items, manual=True))
        splitter.addWidget(self.clips_library)

        self.clip_detail = ClipDetailPlayerPanel()
        self.player = self.clip_detail.player
        ui_state = self.settings.ui_state()
        saved_vol = int(ui_state.get("player_volume", 80))
        saved_muted = bool(ui_state.get("player_muted", False))
        self.clip_detail.set_audio_preferences(saved_vol, saved_muted)
        self.clip_detail.audio_settings_changed.connect(self._on_player_audio_settings_changed)
        self.clip_detail.open_file_requested.connect(self.open_selected_clip)
        self.clip_detail.open_folder_requested.connect(self.open_selected_clip_folder)
        self.clip_detail.regenerate_thumb_requested.connect(self.regenerate_thumbnail)
        self.clip_detail.select_frame_requested.connect(self.select_thumbnail_frame)
        self.clip_detail.export_thumb_requested.connect(self.export_selected_thumbnail)
        self.clip_detail.rename_clip_requested.connect(self.rename_selected_clip)
        self.clip_detail.delete_clip_requested.connect(self.delete_selected_clip)
        self.clip_detail.publish_clip_requested.connect(self._publish_selected_clip)
        self.clip_detail.translate_clip_requested.connect(self._translate_selected_clip_metadata)
        self.clip_detail.prev_clip_requested.connect(lambda: self.clips_library.select_relative(-1))
        self.clip_detail.next_clip_requested.connect(lambda: self.clips_library.select_relative(1))
        self.clip_detail_host = QWidget()
        detail_layout = QVBoxLayout(self.clip_detail_host)
        detail_layout.setContentsMargins(0, 0, 0, 0)
        detail_layout.addWidget(self.clip_detail)
        splitter.addWidget(self.clip_detail_host)
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 4)
        self.clip_panes = ResponsivePanes(splitter, self.clips_library, self.clip_detail_host,
                                          ("Library", "Preview"), 660)
        page.addWidget(self.clip_panes, 1)
        return outer

    def _publish_selected_clip(self) -> None:
        if clip := self._selected_clip():
            self._publish_clips([clip])

    @Slot(list)
    def _publish_clips(self, clips: list[dict]) -> None:
        self.show_page(self.PAGE_PUBLISHING)
        self.publishing.handoff(clips)

    @Slot(bool)
    def _mount_publishing_preview(self, enabled: bool) -> None:
        composer = self.publishing.create
        if enabled == (composer.player is not None):
            return
        self.clip_detail.release_media()
        if enabled:
            self.clip_detail.set_composition_preview(True)
            composer.attach_player(self.clip_detail)
        else:
            composer.attach_player(None)
            self.clip_detail_host.layout().addWidget(self.clip_detail)
            self.clip_detail.set_composition_preview(False)
            self.clip_detail.show()

    def _templates_page(self) -> QWidget:
        outer, page = self._page("Caption Templates", "Preview animated captions and choose a default for new projects.")
        sync_mode, offset_ms = self.settings.caption_timing()
        self.caption_library = CaptionLibrary(
            self.default_template(),
            self.choose_template,
            lambda: self.show_page(self.PAGE_PROJECT),
            sync_mode=sync_mode,
            offset_ms=offset_ms,
            on_timing_changed=self._on_caption_timing_changed,
            caption_y_provider=lambda: self.settings.caption_positioning()[0],
        )
        self.caption_library.idle.connect(self._finish_close)
        page.addWidget(self.caption_library, 1)
        return outer

    def _settings_page(self) -> QWidget:
        outer, page = self._page(
            "AI Providers",
            "Connect and manage the AI models used for clip analysis.",
        )
        group = self.provider_group = SectionCard("Provider configuration")
        form = self._provider_form = configure_form_layout(QFormLayout())
        group.body_layout().addLayout(form)

        self.settings_provider = configure_rich_combo(configure_input(_ProviderComboBox()))
        self.settings_provider.setIconSize(QSize(20, 20))
        resolved_theme = self._theme.resolved
        for idx_p, (pid, display_title, pdesc) in enumerate(_PROVIDER_DROPDOWN_SPECS):
            self.settings_provider.addItem(provider_icon(pid, resolved_theme), display_title, pid)
            set_combo_item_meta(self.settings_provider, idx_p, description=pdesc)
        active_id = str(self.settings.data.get("active_provider") or "gemini")
        idx_active = self.settings_provider.findData(active_id)
        self.settings_provider.setCurrentIndex(idx_active if idx_active >= 0 else 0)

        self.provider_name_input = configure_input(QLineEdit())
        self.provider_name_input.setPlaceholderText("e.g. OpenRouter, Local vLLM")
        self.api_key_input = configure_input(QLineEdit())
        self.api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_input.setPlaceholderText(f"Stored securely in {credential_store_name()}")
        self.base_url_input = configure_input(QLineEdit())
        self.base_url_input.setPlaceholderText("https://api.example.com/v1")

        self.model_input = configure_input(QComboBox(), min_contents_length=24)
        self.model_input.setEditable(True)
        self.model_input.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        model_completer = QCompleter(self.model_input.model(), self.model_input)
        model_completer.setFilterMode(Qt.MatchFlag.MatchContains)
        model_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        model_completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.model_input.setCompleter(model_completer)
        if (edit := self.model_input.lineEdit()) is not None:
            edit.setPlaceholderText("Select, search, or type model ID")
            edit.editingFinished.connect(self._on_settings_model_committed)
        self.model_input.activated.connect(lambda _idx: self._on_settings_model_committed())

        self.multimodal_check = QCheckBox("Optional Gemini video analysis (uploads source media)")
        self.multimodal_check.setToolTip(
            "Explicit opt-in: uploads the source video to Gemini when analyzing highlights."
        )
        self.multimodal_check.setChecked(
            bool(self.settings.project_defaults().get("multimodal", False))
            and self._selected_provider_id() == "gemini"
        )

        self.settings_provider.currentIndexChanged.connect(
            lambda _idx: self.load_provider_form(self._selected_provider_id())
        )

        form.addRow("Provider", self.settings_provider)
        form.addRow("Display name", self.provider_name_input)
        form.addRow("API key", self.api_key_input)
        form.addRow("API endpoint", self.base_url_input)
        form.addRow("Model", self.model_input)
        form.addRow(self.multimodal_check)

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        self.test_provider_btn = QPushButton("Test Connection", objectName="subtle")
        self.test_provider_btn.clicked.connect(self.test_provider)
        self.refresh_models_btn = QPushButton("Refresh Models", objectName="subtle")
        self.refresh_models_btn.clicked.connect(self.load_models)
        self.provider_spinner = BusySpinner()
        self.provider_spinner.hide()
        buttons.addWidget(self.test_provider_btn)
        buttons.addWidget(self.refresh_models_btn)
        buttons.addWidget(self.provider_spinner)
        buttons.addStretch()
        form.addRow(buttons)
        page.addWidget(group)

        self.provider_feedback = InlineMessage("", "", tone="info", parent=outer)
        self.provider_feedback.hide()
        self.connection_status = self.provider_feedback.title_label
        page.addWidget(self.provider_feedback)
        page.addStretch()
        self.load_provider_form(self._selected_provider_id(), save_current_draft=False)
        return outer

    def _general_settings_page(self) -> QWidget:
        outer, page = self._page(
            "General",
            "Export, cache, and YouTube authentication preferences",
        )
        local = SectionCard("Storage & encoding")
        local_form = configure_form_layout(QFormLayout())
        local.body_layout().addLayout(local_form)
        self.output_input = configure_input(QLineEdit(self.settings.data.get("output_dir", "")))
        self.output_input.setPlaceholderText(str(OUTPUT_DIR))
        self.output_input.setAccessibleName("Output folder")
        output_row = QHBoxLayout(); output_row.setSpacing(8); output_row.addWidget(self.output_input, 1)
        output_browse = QPushButton("Browse", objectName="subtle"); output_browse.clicked.connect(self.browse_output); output_row.addWidget(output_browse)
        hw_label = "Use Apple VideoToolbox when available" if sys.platform == "darwin" else "Use NVENC hardware encoding when available"
        self.hardware_check = QCheckBox(hw_label)
        self.hardware_check.setChecked(bool(self.settings.data.get("hardware_encoding", True)))
        local_form.addRow("Output folder", output_row)
        local_form.addRow(self.hardware_check)
        page.addWidget(local)

        cache_card = SectionCard("Defaults & cache")
        cache_form = configure_form_layout(QFormLayout())
        cache_card.body_layout().addLayout(cache_form)
        self.general_cache_check = QCheckBox("Reuse cached downloads, transcripts, and tracking data")
        self.general_cache_check.setChecked(bool(self.settings.project_defaults().get("cache_enabled", True)))
        cache_form.addRow(self.general_cache_check)

        cache_row = QHBoxLayout(); cache_row.setSpacing(10)
        manage_storage = QPushButton("Manage Storage && Cache", objectName="subtle")
        manage_storage.clicked.connect(lambda: self.settings_dialog.select_category("settings.storage"))
        reset_settings = QPushButton("Reset to defaults", objectName="subtle")
        reset_settings.clicked.connect(self.reset_all_settings)
        cache_row.addWidget(manage_storage)
        cache_row.addWidget(reset_settings)
        cache_row.addStretch()
        cache_form.addRow(cache_row)
        page.addWidget(cache_card)

        self.youtube_auth_card = YouTubeAuthCard(self.settings.youtube_auth())
        self.youtube_auth_card.changed.connect(self._sync_general_dirty)
        self.youtube_auth_card.idle.connect(self._finish_close)
        page.addWidget(self.youtube_auth_card)

        self.general_status = self._wrapping_label("", object_name="muted")
        self.general_status.setTextFormat(Qt.TextFormat.PlainText)
        page.addWidget(self.general_status)
        page.addStretch()
        return outer

    def _appearance_settings_page(self) -> QWidget:
        outer, page = self._page(
            "Appearance",
            "Customize application theme and sidebar layout — changes apply immediately",
        )
        theme_card = SectionCard("Theme")
        theme_lay = theme_card.body_layout()
        theme_lay.addWidget(self._wrapping_label(
            "Choose a light, dark, or OS-synchronized appearance across the entire workspace.",
            object_name="muted",
        ))
        grid = QGridLayout()
        grid.setContentsMargins(0, 4, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(12)
        current_appearance = str(self.settings.data.get("appearance") or "light")
        specs = (
            ("light", "Light", "Bright canvas & crisp contrast"),
            ("dark", "Dark", "Low-glare studio workspace"),
            ("system", "System", "Match operating system"),
        )
        for col, (mode_id, title, sub) in enumerate(specs):
            card = ThemePreviewCard(mode_id, title, sub)
            card.setChecked(current_appearance == mode_id)
            card.clicked.connect(lambda _c=False, m=mode_id: self.set_appearance(m))
            self.appearance_buttons[mode_id] = card
            grid.addWidget(card, 0, col)
            grid.setColumnStretch(col, 1)
        theme_lay.addLayout(grid)
        page.addWidget(theme_card)

        nav_card = SectionCard("Navigation")
        nav_form = configure_form_layout(QFormLayout())
        nav_card.body_layout().addLayout(nav_form)
        self.sidebar_compact_check = QCheckBox("Use collapsed icon-only floating sidebar")
        self.sidebar_compact_check.setChecked(self.sidebar.collapsed)
        self.sidebar_compact_check.toggled.connect(lambda checked: self.sidebar.set_collapsed(checked))
        nav_form.addRow("Sidebar mode", self.sidebar_compact_check)
        page.addWidget(nav_card)
        page.addStretch()
        return outer

    @staticmethod
    def _spin(minimum: int, maximum: int, value: int, suffix: str = "") -> QSpinBox:
        widget = QSpinBox(); widget.setRange(minimum, maximum); widget.setValue(value); widget.setSuffix(suffix)
        return protect_from_wheel(widget)

    def _performance_page(self) -> QWidget:
        outer, page = self._page("Performance", "Optimize processing for your device.")
        self.performance_view = PerformanceView(
            self.pipeline.monitor,
            self.settings.performance(),
            self._save_performance_settings,
            defer_initial_refresh=True,
        )
        self.performance_view.save_button.hide()
        self.performance_view.status_label.hide()
        page.addWidget(self.performance_view, 1)
        return outer

    def _dependencies_page(self) -> QWidget:
        outer, page = self._page("Dependency Manager", "System compatibility, runtimes, tools, and offline Whisper models")
        self.dependency_view = DependencyManagerView(
            self.settings.speech,
            is_job_active=lambda: self.worker_thread is not None,
            settings_store=self.settings,
            on_cloud_only_changed=lambda _enabled: self._check_missing_dependencies_async(),
        )
        self.dependency_view.idle.connect(self._finish_close)
        self.dependency_view.dependencies_changed.connect(self._on_dependencies_changed)
        page.addWidget(self.dependency_view, 1)
        return outer

    def _storage_page(self) -> QWidget:
        outer, page = self._page("Storage & Cache", "Inspect local usage and manage cached and generated files")
        self.storage_view = StorageView(
            StorageService(self.database),
            self._storage_scan_options,
            self._prepare_storage_cleanup,
            self.open_output_folder,
            cache_enabled=self.settings.cache_enabled(),
        )
        self.storage_view.cache_reuse_changed.connect(self._on_global_cache_reuse_changed)
        self.storage_view.cleanup_finished.connect(self._storage_cleanup_finished)
        self.storage_view.idle.connect(self._finish_close)
        page.addWidget(self.storage_view)
        return outer

    def _on_global_cache_reuse_changed(self, enabled: bool) -> None:
        if self._hydrating_ui:
            return
        self.settings.set_cache_enabled(enabled, debounced=False)
        if hasattr(self, "general_cache_check"):
            with QSignalBlocker(self.general_cache_check):
                self.general_cache_check.setChecked(bool(enabled))

    def _storage_scan_options(self) -> dict:
        playing_path = (self.player.source().toLocalFile()
                        if self.player.playbackState() != QMediaPlayer.PlaybackState.StoppedState else "")
        publishing_ids = (
            self.publishing.service.protected_clip_ids()
            if hasattr(self, "publishing") else frozenset()
        )
        return {
            "output": str(self.settings.data.get("output_dir") or ""),
            "in_use": (self.local_source_input.text().strip(), self.srt_input.text().strip(),
                       playing_path, self.caption_library.player.source().toLocalFile()),
            "busy_ids": self.thumb_runner.busy_ids(),
            "publishing_protected_ids": publishing_ids,
        }

    def _prepare_storage_cleanup(self, generated: bool) -> str:
        if self.closing or self.worker_thread or self.utility_threads or self.caption_library.busy:
            return "Cleanup is unavailable while media tasks are running. Try again when they finish."
        if generated and hasattr(self, "publishing") and hasattr(self.publishing.service, "has_active_uploads"):
            if self.publishing.service.has_active_uploads():
                return "Some clips are required by pending publishing jobs. Wait for active uploads to finish."
        if self.youtube_preview.busy or self.youtube_preview.debounce.isActive() or self.local_preview.busy:
            return "A source preview is updating. Try again when it finishes."
        if not self._storage_lock.tryLock(0):
            return "Another AutoClip Studio window is processing or cleaning storage."
        if generated and self.player.playbackState() == QMediaPlayer.PlaybackState.StoppedState:
            self.clip_detail.release_media()
        self.stack.setEnabled(False)
        return ""

    @Slot(object)
    def _storage_cleanup_finished(self, report: CleanupResult) -> None:
        self._storage_lock.unlock()
        self.stack.setEnabled(not self.closing)
        if report.in_trash or report.failed:
            self.clips_library.sync_after_deletion(set(report.deleted_ids))
            self.clip_rows = None
            if not self.closing:
                self.refresh_all(preserve_playback=self.player.playbackState() != QMediaPlayer.PlaybackState.StoppedState)
        if not self.closing:
            QTimer.singleShot(0, self.dispatch_next_queued_job)

    def _save_performance_settings(self, perf) -> None:
        self.settings.data["performance"] = asdict(perf)
        self.settings.save()

    def _on_player_audio_settings_changed(self, volume_pct: int, muted: bool) -> None:
        if self._hydrating_ui:
            return
        self.settings.update_ui_state({
            "player_volume": max(0, min(100, int(volume_pct))),
            "player_muted": bool(muted),
        }, debounced=True)

    def _on_settings_category_activated(self, key: str) -> None:
        if key == "settings.performance" and hasattr(self, "performance_view"):
            self.performance_view.ensure_loaded()
        elif key == "settings.storage":
            self.storage_view.refresh()
        elif key == "settings.transcription" and hasattr(self, "speech_settings"):
            self.speech_settings.ensure_loaded()
        elif key == "settings.dependencies" and hasattr(self, "dependency_view"):
            self.dependency_view.ensure_loaded()

    def _on_settings_closed(self) -> None:
        self.sidebar.set_settings_open(False)
        if not self.closing:
            self._refresh_project_config_summary()

    def open_settings(self, route_key: str = "", *, modal: bool = True) -> SettingsDialog:
        """Open the dedicated modal Settings dialog on General by default (or the requested category)."""
        target = route_key if route_key in ALL_ROUTES_BY_KEY and route_key.startswith("settings.") else "settings.general"
        if not self.settings_dialog.isVisible():
            self._reload_settings_from_store()
            self.settings_dialog.mark_all_clean()
        self.settings_dialog.select_category(target)
        self.sidebar.set_settings_open(True)
        if modal:
            self.settings_dialog.exec()
        else:
            self.settings_dialog.show()
        return self.settings_dialog

    def show_route(self, route: str) -> None:
        """Navigate by canonical route key or legacy page name (opening modal for Settings categories)."""
        normalized = str(route or "").strip()
        key = normalized if normalized in ALL_ROUTES_BY_KEY else LEGACY_ROUTE_ALIASES.get(normalized.lower(), "")
        spec = ALL_ROUTES_BY_KEY.get(key)
        if spec is None:
            return
        if spec.key.startswith("settings."):
            self.open_settings(spec.key)
            return
        self.show_page(spec.page_index)

    def show_page(self, index: int | str) -> None:
        if isinstance(index, str):
            self.show_route(index)
            return
        spec = ALL_ROUTES_BY_INDEX.get(index)
        if spec is not None and spec.key.startswith("settings."):
            self.open_settings(spec.key, modal=False)
            return
        if self.stack.currentIndex() == self.PAGE_CLIPS and index != self.PAGE_CLIPS and hasattr(self, "clip_detail"):
            self.clip_detail.release_media()
        if self.stack.currentIndex() == self.PAGE_TEMPLATES and index != self.PAGE_TEMPLATES:
            self.caption_library.stop()
        if self.stack.currentWidget() == self.publishing:
            self.publishing.leave()
        if index == self.PAGE_PUBLISHING:
            self.publishing.show_landing()
            self.stack.setCurrentWidget(self.publishing)
        else:
            self.stack.setCurrentIndex(index)
        if spec is not None and hasattr(self, "sidebar"):
            self.sidebar.set_active_route(spec.key)
        else:
            for button_index, button in enumerate(self.nav_buttons):
                button.setChecked(button_index == index)
        if index in {self.PAGE_PROJECT, self.PAGE_QUEUE, self.PAGE_CLIPS}:
            self.refresh_all()
            if index == self.PAGE_CLIPS and hasattr(self, "clips_library"):
                self.clips_library.refresh_file_availability()
                self.preview_selected()
                self._maybe_translate_legacy_clips()

    def _configured_translation_provider(self) -> AIProvider | None:
        provider_id = str(self.settings.data.get("active_provider") or "").strip()
        if not provider_id:
            return None
        resolved = self.settings.resolve_provider_config(provider_id)
        api_key = str(resolved.get("api_key") or "").strip()
        model = str(resolved.get("model") or "").strip()
        if not api_key or not model:
            return None
        return AIProvider(
            resolved["provider"], api_key, resolved["base_url"], model,
            cancel_event=self.utility_cancel,
        )

    def _maybe_translate_legacy_clips(self) -> None:
        if self.closing or self._metadata_translate_thread is not None:
            return
        clips = self.clip_rows if self.clip_rows is not None else self.database.clips()
        pending = [
            c for c in clips
            if str(c.get("id") or "") not in self._translated_attempt_ids
            and clip_needs_indonesian_translation(c)
        ]
        if not pending:
            return
        self._translate_clips_metadata(pending, manual=False)

    def _translate_selected_clip_metadata(self) -> None:
        clip = self._active_detail_or_selected_clip()
        if clip:
            self._translate_clips_metadata([clip], manual=True)

    def _translate_clips_metadata(self, clips: list[dict], *, manual: bool = False) -> None:
        if self.closing or not clips:
            return
        if self._metadata_translate_thread is not None and self._metadata_translate_thread.isRunning():
            if manual:
                QMessageBox.information(self, "Translation in progress", "Clip metadata translation is already running.")
            return
        provider = self._configured_translation_provider()
        if provider is None:
            if manual:
                QMessageBox.information(
                    self,
                    "AI provider required",
                    "Configure and save an AI provider API key and model in Settings > AI Providers to translate clip metadata.",
                )
            return
        for clip in clips:
            if cid := str(clip.get("id") or ""):
                self._translated_attempt_ids.add(cid)

        thread = FunctionThread(
            lambda: translate_clips_metadata_to_indonesian(clips, provider, force=manual),
            self,
            operation="Clip metadata translation",
        )
        self._metadata_translate_thread = thread

        def on_done(result: object) -> None:
            self._metadata_translate_thread = None
            if not isinstance(result, dict) or not result:
                if manual:
                    QMessageBox.information(self, "Translation complete", "No clip metadata changes were needed.")
                self._finish_close()
                return
            updated = 0
            for cid, fields in result.items():
                if self.database.update_clip_metadata(
                    cid,
                    title=fields.get("title"),
                    hook=fields.get("hook"),
                    description=fields.get("description"),
                    reason=fields.get("reason"),
                ):
                    updated += 1
            if updated:
                self._log("INFO", f"Translated {updated} clip metadata item(s) to Indonesian.")
                self.clip_rows = None
                self.refresh_all(preserve_playback=True)
                if hasattr(self, "stack") and self.stack.currentIndex() == self.PAGE_CLIPS:
                    self.preview_selected()
            self._finish_close()

        def on_failed(message: str) -> None:
            self._metadata_translate_thread = None
            if manual and not self.closing:
                QMessageBox.warning(self, "Translation failed", redact(message))
            else:
                LOG.warning("Background clip metadata translation failed: %s", redact(message))
            self._finish_close()

        thread.succeeded.connect(on_done)
        thread.failed.connect(on_failed)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def _sync_source_hero(self) -> None:
        if not hasattr(self, "source_hero"):
            return
        using_local = self.source_stack.currentIndex() == 1
        preview = self.local_preview if using_local else self.youtube_preview
        state = preview.state
        t = theme_manager().tokens

        if state == "ready":
            self.source_hero.set_preview(preview.thumbnail.image)
            title = preview._full_title or "Video selected"
            channel = preview.channel.text().strip()
            stats_parts = [p for p in (preview.stats.text().strip(), preview.additional.text().strip()) if p]
            self.source_meta_title.setText(title)
            self.source_meta_title.setStyleSheet("")
            self.source_meta_channel.setText(channel)
            self.source_meta_channel.setVisible(bool(channel))
            self.source_meta_stats.setText("  ·  ".join(stats_parts) or "Ready to clip")
            self.source_meta_stats.setStyleSheet("")
        elif state in {"validating", "fetching"}:
            partial_img = getattr(preview, "partial_image", None)
            has_img = partial_img is not None and not partial_img.isNull()
            partial_title = getattr(preview, "partial_title", "") if not using_local else ""
            partial_channel = getattr(preview, "partial_channel", "") if not using_local else ""
            self.source_hero.set_preview(
                partial_img if has_img else None,
                status=preview.status.text() or "Fetching video information...",
                loading=not has_img,
            )
            if partial_title:
                self.source_meta_title.setText(partial_title)
                self.source_meta_title.setStyleSheet("")
                self.source_meta_channel.setText(partial_channel)
                self.source_meta_channel.setVisible(bool(partial_channel))
                self.source_meta_stats.setText("Fetching duration, resolution & replay data...")
                self.source_meta_stats.setStyleSheet("")
            else:
                skel = f"background-color: {t['bg_elevated']}; border-radius: 4px; padding: 2px 8px; color: {t['text_supporting']};"
                self.source_meta_title.setText("Fetching video information...")
                self.source_meta_title.setStyleSheet(skel)
                self.source_meta_channel.hide()
                self.source_meta_stats.setText("Loading title, channel, duration & resolution...")
                self.source_meta_stats.setStyleSheet(skel)
        elif state in {"invalid", "failed", "unavailable"}:
            err = preview.status.text() or "Could not load video preview."
            self.source_hero.set_preview(None, status=err, loading=False)
            self.source_meta_title.setText("Video unavailable" if state == "unavailable" else "Check source video")
            self.source_meta_title.setStyleSheet(f"color: {t['semantic_danger_fg']};")
            self.source_meta_channel.hide()
            self.source_meta_stats.setText(err)
            self.source_meta_stats.setStyleSheet(f"color: {t['semantic_danger_fg']};")
        else:
            self.source_hero.set_preview(None, status="No preview", loading=False)
            self.source_meta_title.setText("No video selected")
            self.source_meta_title.setStyleSheet("")
            self.source_meta_channel.hide()
            self.source_meta_stats.setText("Paste a YouTube link or choose a local file to inspect duration and resolution.")
            self.source_meta_stats.setStyleSheet("")
        target_input = self.local_source_input if using_local else self.source_input
        set_validation_state(target_input, state in {"invalid", "failed"})

    def set_source_tab(self, index: int) -> None:
        tab = 1 if index == 1 else 0
        self.youtube_tab_btn.setChecked(tab == 0)
        self.local_tab_btn.setChecked(tab == 1)
        self.source_stack.setCurrentIndex(tab)
        for i in range(self.source_stack.count()):
            page = self.source_stack.widget(i)
            policy = QSizePolicy.Policy.Preferred if i == tab else QSizePolicy.Policy.Ignored
            page.setSizePolicy(QSizePolicy.Policy.Expanding, policy)
        self.source_stack.adjustSize()
        if hasattr(self, "subtitle_options_row"):
            self.subtitle_options_row.set_left_visible(tab == 0)
        if hasattr(self, "_source_tab_track"):
            self._style_project_actions()
        self._sync_source_hero()
        if hasattr(self, "highlight_mode_combo"):
            self._sync_highlight_mode_availability()
            self._refresh_project_footer()

    def browse_source(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose source video", "",
            "Videos (*.mp4 *.mkv *.mov *.webm *.avi *.m4v);;All files (*)",
        )
        if path:
            self.set_source_tab(1)
            self._set_local_source(path)

    def _set_local_source(self, path: str) -> None:
        self.local_source_input.setText(path)

    @Slot(str)
    def _on_local_text_changed(self, text: str) -> None:
        self.local_remove.setVisible(bool(text.strip()))
        self.local_preview.set_file(text)

    @Slot(str)
    def _on_local_preview_state(self, _state: str) -> None:
        self._sync_source_hero()
        if self.source_stack.currentIndex() == 1 and hasattr(self, "project_settings_pair"):
            self._sync_highlight_mode_availability()

    @Slot(str)
    def _on_youtube_preview_state(self, state: str) -> None:
        self.youtube_load.setEnabled(bool(self.youtube_preview.video_id) and state in {"validating", "unavailable", "failed"})
        self.youtube_load.setText("Retry preview" if state in {"unavailable", "failed"} else "Load preview")
        self.youtube_remove.setVisible(state != "empty")
        self._sync_source_hero()
        if hasattr(self, "highlight_mode_combo") and state in {"validating", "fetching"}:
            self._sync_highlight_mode_availability()
        self._refresh_project_footer()

    def _toggle_srt_panel(self, checked: bool) -> None:
        self.srt_panel.setVisible(checked)
        if checked:
            self._validate_srt_inputs()
        else:
            self._srt_result = None
            self._srt_error = ""
        self._refresh_project_footer()

    def browse_srt(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose subtitle file", "", "SubRip Subtitles (*.srt);;All files (*)",
        )
        if path:
            self.srt_input.setText(path)

    def _validate_srt_inputs(self) -> None:
        if not self.import_srt_check.isChecked():
            self._srt_result = None
            self._srt_error = ""
            set_validation_state(self.srt_input, False)
            return
        raw_path = self.srt_input.text().strip()
        t = theme_manager().tokens
        if not raw_path:
            self._srt_result = None
            self._srt_error = "Choose an .srt file or uncheck 'Import existing subtitle (.srt)'."
            set_validation_state(self.srt_input, False)
            self.srt_status.setStyleSheet(f"color: {t['text_secondary']};")
            self.srt_status.setText("Select an .srt file to validate cues and language.")
            self._refresh_project_footer()
            return
        try:
            result = parse_srt_file(Path(raw_path), offset_seconds=self.srt_offset.value())
            self._srt_result = result
            self._srt_error = ""
            set_validation_state(self.srt_input, False)
            self.srt_status.setStyleSheet(f"color: {t['semantic_success']};")
            self.srt_status.setText(
                f"✓ Valid SRT: {Path(raw_path).name}  •  {result.cue_count} cues  •  "
                f"{result.language_label}  •  {result.encoding}"
            )
        except SrtValidationError as error:
            self._srt_result = None
            self._srt_error = str(error)
            set_validation_state(self.srt_input, True)
            self.srt_status.setStyleSheet(f"color: {t['semantic_danger_fg']};")
            self.srt_status.setText(f"Invalid SRT: {error}")
        self._refresh_project_footer()

    def browse_output(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Choose output folder", self.output_input.text() or str(OUTPUT_DIR))
        if path: self.output_input.setText(path)

    def _on_hybrid_weight_changed(self, ai_pct: int) -> None:
        replay_pct = max(0, 100 - int(ai_pct))
        self.hybrid_replay_weight.setText(f"{replay_pct}% replay")
        self._persist_project_preferences()

    def _set_hybrid_weight_visible(self, visible: bool) -> None:
        self._highlight_form.setRowVisible(self.hybrid_weight_row, visible)
        self.hybrid_weight_spin.setEnabled(visible)

    def _on_highlight_mode_changed(self) -> None:
        mode = self.highlight_mode_combo.currentData() or "smart"
        self._set_hybrid_weight_visible(mode == "hybrid")
        self._refresh_project_config_summary()
        self._persist_project_preferences()

    def _select_highlight_mode(self, mode: str) -> None:
        self.highlight_mode_combo.setCurrentIndex(self.highlight_mode_combo.findData(mode))

    def _sync_highlight_mode_availability(self, *, refresh_replay: bool = False) -> None:
        using_local = self.source_stack.currentIndex() == 1
        metadata = (getattr(self, "_latest_youtube_metadata", None) or self.youtube_preview.result) if not using_local else None
        replay_unavailable = self._project_replay_unavailable()
        mode = self.highlight_mode_combo.currentData() or "smart"
        missing_replay = replay_unavailable and mode in {"hybrid", "most_replayed"}
        missing_ai = mode in {"ai", "hybrid"} and not self._project_ai_ready
        message = ""
        if mode == "smart" and replay_unavailable and not using_local:
            message = "Smart Detection will use local analysis."
        elif missing_replay:
            message = "Replay data unavailable for this source."
        elif missing_ai:
            message = "Configure an AI provider in Settings or choose Smart Detection."
        self.highlight_mode_note.setText(message)
        self.highlight_mode_note.setVisible(bool(message))
        self.highlight_recovery.setVisible(missing_replay or missing_ai)
        self.highlight_switch_ai.setVisible(missing_replay and mode == "hybrid")
        if hasattr(self, "highlight_notice_box"):
            self.highlight_notice_box.setVisible(bool(message) or missing_replay or missing_ai)
        self._sync_replay_panel(metadata, using_local, refresh=refresh_replay)
        self._refresh_project_footer()

    def _project_replay_unavailable(self) -> bool:
        metadata = getattr(self, "_latest_youtube_metadata", None) or self.youtube_preview.result
        return self.source_stack.currentIndex() == 1 or self.youtube_preview.state in {"failed", "unavailable"} or (
            metadata is not None and not metadata.has_heatmap
        )

    def _sync_replay_panel(self, metadata: YouTubeMetadata | None, using_local: bool,
                           *, refresh: bool) -> None:
        self._anchor_project_source_scroll()
        if refresh:
            self._refresh_replay_data()
        state = self.youtube_preview.state
        if using_local:
            self.heatmap_widget.hide()
        elif metadata and metadata.has_heatmap and self.heatmap_widget.graph.has_data:
            self.heatmap_widget.show()
        elif state in {"validating", "fetching"}:
            self.heatmap_widget.show_loading("Fetching audience replay data...")
        elif metadata is None and state in {"empty", "invalid"}:
            self.heatmap_widget.show_placeholder("Load a video to view replay activity")
        else:
            self.heatmap_widget.show_state("Audience replay data is unavailable for this video.")
    @Slot()
    def _anchor_project_source_scroll(self) -> None:
        if self._project_scroll_anchor is not None or not hasattr(self, "project_settings_pair"):
            return
        scroll = self.project_scroll
        content = scroll.widget()
        if content is None:
            return
        top = self.project_settings_pair.mapTo(content, QPoint()).y()
        value = scroll.verticalScrollBar().value()
        if value and value >= top:
            self._project_scroll_anchor = top - value, value
            self._queue_project_source_scroll()

    def _queue_project_source_scroll(self, *_args) -> None:
        if self._project_scroll_anchor is not None:
            self._project_scroll_settle.start()
            QTimer.singleShot(0, self.project_scroll, self._restore_project_source_scroll)

    def _restore_project_source_scroll(self) -> None:
        if self._project_scroll_anchor is None:
            return
        offset, value = self._project_scroll_anchor
        scroll = self.project_scroll
        bar = scroll.verticalScrollBar()
        if bar.isSliderDown() or bar.value() != min(value, bar.maximum()):
            self._project_scroll_anchor = None
            return
        top = self.project_settings_pair.mapTo(scroll.widget(), QPoint()).y()
        bar.setValue(top - offset)
        self._project_scroll_anchor = offset, bar.value()

    def _finish_project_source_scroll(self) -> None:
        self._restore_project_source_scroll()
        self._project_scroll_anchor = None

    def _refresh_replay_data(self) -> None:
        metadata = getattr(self, "_latest_youtube_metadata", None)
        if metadata and metadata.has_heatmap:
            self.heatmap_widget.set_heatmap(
                metadata.heatmap, duration=metadata.duration,
                min_duration=self.min_duration.value(), max_duration=self.max_duration.value(),
            )
        else:
            self.heatmap_widget.clear()

    def _project_source(self) -> tuple[str, bool, str]:
        using_local = self.source_stack.currentIndex() == 1
        source = (self.local_source_input.text() if using_local else self.source_input.text()).strip()
        youtube = not using_local and is_youtube_url(source)
        if not source:
            return source, youtube, "Choose a local video." if using_local else "Paste a YouTube video link."
        if youtube:
            return source, youtube, youtube_source_error(source) or ""
        try:
            if Path(source).is_file():
                return source, youtube, ""
        except OSError:
            pass
        return source, youtube, ("Choose an existing local video." if using_local
                                 else "Enter a complete YouTube video link.")

    def _refresh_project_footer(self) -> None:
        if not hasattr(self, "generate_button"):
            return
        _source, _youtube, error = self._project_source()
        minimum, maximum = self.min_duration.value(), self.max_duration.value()
        ratio, resolution = self._resolved_output_format()
        self.project_output_spec.setText(f"{resolution.replace('x', ' × ')} px")
        mode_key = self.highlight_mode_combo.currentData()
        if minimum > maximum:
            error = "Set the minimum duration at or below the maximum."
        if self.import_srt_check.isChecked() and (self._srt_error or self._srt_result is None):
            error = error or "Choose a valid subtitle file or turn off SRT import."
        preview = self.local_preview if self.source_stack.currentIndex() == 1 else self.youtube_preview
        y_ratio, avoid_faces, show_safe, safe_platform = self.project_caption_positioning()
        captions_enabled = self.captions.isChecked()
        resolved_y, shifted = self.project_composition.configure(
            preview.thumbnail.image, tuple(map(int, resolution.split("x"))),
            self.template_combo.currentText(),
            str(self.reframe_combo.currentData() or "auto"),
            y_ratio,
            captions_enabled=captions_enabled,
            avoid_faces=avoid_faces,
            show_safe_area=show_safe,
            safe_platform=safe_platform,
        )
        if hasattr(self, "caption_y_value_label"):
            self.caption_y_value_label.setText(f"{round(y_ratio * 100)}%")
        platform_label = PLATFORM_SAFE_AREAS.get(safe_platform, PLATFORM_SAFE_AREAS["all"]).label
        if not captions_enabled:
            guide_text = "Captions off"
        elif shifted:
            guide_text = f"Auto {round(resolved_y * 100)}% · Face-safe"
        elif avoid_faces:
            guide_text = f"{platform_label} · {round(resolved_y * 100)}% · Face-safe"
        else:
            guide_text = f"{platform_label} · {round(resolved_y * 100)}% · Manual Y"
        self.project_output_note.setText(guide_text)
        if hasattr(self, "caption_status_note"):
            if captions_enabled:
                if shifted:
                    self.caption_status_note.setText(
                        f"Auto-adjusted to {round(resolved_y * 100)}% to keep speaker faces clear ({platform_label})."
                    )
                else:
                    self.caption_status_note.setText(
                        f"{self.template_combo.currentText()} · {round(resolved_y * 100)}% · "
                        f"{'Face-safe' if avoid_faces else 'Manual Y'} ({platform_label})."
                    )
            else:
                self.caption_status_note.setText(
                    "Captions disabled for export. Template and positioning preferences are preserved."
                )
        if preview is self.local_preview and preview.state == "failed":
            error = error or "Choose a readable local video."
        if mode_key in {"most_replayed", "hybrid"} and (_source and not _youtube or self._project_replay_unavailable()):
            error = error or "Replay data required. Choose another detection mode."
        if mode_key in {"ai", "hybrid"} and not getattr(self, "_project_ai_ready", False):
            error = error or "Configure an AI provider or choose Smart Detection."
        if self.speech_utility_active:
            error = error or "Wait for the current speech task to finish."
        state_text = {
            "validating": "Checking source…",
            "fetching": "Fetching source details…",
            "unavailable": "Source added · Preview unavailable",
            "failed": "Source added · Preview failed",
        }
        status = ("Add a source video to continue." if not _source else error
                  or state_text.get(preview.state, "Source ready"))
        if not error and preview.state == "ready":
            status = f"{status} · {self._project_config_status}"
        self.project_readiness.setToolTip(self._project_config_detail)
        self.generate_button.setEnabled(not error)
        self.generate_button.setToolTip(error if error else "Start generating clips with the current configuration")
        if hasattr(self, "project_output_panel"):
            self.project_output_panel.update_summary(
                ratio=ratio,
                resolution_label=f"{resolution.replace('x', ' × ')} px",
                guide_text=guide_text,
                status_text=status,
                ready=bool(_source and not error and preview.state == "ready"),
                has_error=bool(error and _source),
            )

    @Slot(object)
    def _update_project_name(self, metadata: YouTubeMetadata | None) -> None:
        self._anchor_project_source_scroll()
        self._latest_youtube_metadata = metadata
        if metadata is None:
            tip = "Uses YouTube subtitles when available; otherwise falls back to Whisper."
        elif metadata.has_subtitles:
            parts = []
            if metadata.subtitle_languages:
                parts.append(f"Manual: {', '.join(metadata.subtitle_languages[:6])}")
            if metadata.auto_caption_languages:
                parts.append(f"Auto: {', '.join(metadata.auto_caption_languages[:6])}")
            tip = "Available YouTube tracks · " + " · ".join(parts)
        else:
            tip = "No YouTube subtitles detected. Uses Whisper as a fallback."
        self.use_yt_subtitles_check.setToolTip(tip)
        self._sync_source_hero()
        self._sync_highlight_mode_availability(refresh_replay=True)

    def generate(self) -> None:
        if self.storage_view.cleaning:
            return
        if self.speech_utility_active:
            QMessageBox.information(self, "Speech task active", "Wait for the current speech task to finish first.")
            return
        using_local = self.source_stack.currentIndex() == 1
        source, youtube, error = self._project_source()
        if error:
            QMessageBox.warning(self, "Invalid source", error)
            return
        if self.min_duration.value() > self.max_duration.value():
            QMessageBox.warning(self, "Invalid duration", "Minimum duration cannot exceed maximum duration.")
            return
        if youtube and not self._require_feature_dependencies("youtube_download"):
            return
        if not self._require_feature_dependencies("video_processing"):
            return

        srt_path = ""
        srt_offset = 0.0
        if self.import_srt_check.isChecked():
            self._validate_srt_inputs()
            if self._srt_error or self._srt_result is None:
                QMessageBox.warning(self, "Invalid subtitle file", self._srt_error or "Choose a valid .srt file.")
                return
            srt_path = str(Path(self.srt_input.text().strip()).resolve())
            srt_offset = float(self.srt_offset.value())

        metadata = self.youtube_preview.result if not using_local else None
        if metadata and (not youtube or metadata.video_id != youtube_id(source)):
            metadata = None
        local_meta = self.local_preview.result if using_local else None
        auto_project_name = derive_project_name(
            source,
            youtube_title=metadata.title if metadata else "",
            local_name=local_meta.path.stem if local_meta else "",
        )
        reframe_mode = str(self.reframe_combo.currentData() or "auto")
        reframe_style = str(self.reframe_style_combo.currentData() or "natural")
        provider_name = str(self.settings.data.get("active_provider") or "gemini")
        mode = str(self.highlight_mode_combo.currentData() or "smart")
        needs_ai = mode in {"ai", "hybrid"}
        resolved_cfg = self.settings.resolve_provider_config(provider_name) if needs_ai else {}
        if needs_ai and not (resolved_cfg.get("api_key") and resolved_cfg.get("model")):
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle("AI provider required")
            box.setText(f"Configure an API key and model for '{provider_name}' or switch to Smart Detection.")
            switch_btn = box.addButton("Switch to Smart Detection", QMessageBox.ButtonRole.AcceptRole)
            open_btn = box.addButton("Open Settings", QMessageBox.ButtonRole.ActionRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.exec()
            if box.clickedButton() is open_btn:
                self.open_settings("settings.ai_providers")
            elif box.clickedButton() is switch_btn:
                self._select_highlight_mode("smart")
                self.generate()
            return
        needs_local_asr = (
            not srt_path
            and not self.settings.cloud_only()
            and not self.use_yt_subtitles_check.isChecked()
        )
        if needs_local_asr and not self._require_feature_dependencies("local_transcription"):
            return
        self.settings.flush()
        whisper_model = str(self.settings.data.get("whisper_model") or DEFAULT_TRANSCRIPTION_MODEL)
        whisper_device = str(self.settings.data.get("whisper_device") or "auto")
        multimodal_enabled = needs_ai and bool(self.settings.project_defaults().get("multimodal", False)) and provider_name == "gemini"
        caption_sync_mode, caption_offset_ms = self.settings.caption_timing()
        caption_y_ratio, caption_avoid_faces, _, caption_safe_platform = self.settings.caption_positioning()
        aspect_ratio, resolution = self._resolved_output_format()
        options = ProjectOptions(
            source=source, clip_count=self.clip_count.value(), min_duration=self.min_duration.value(),
            max_duration=self.max_duration.value(), aspect_ratio=aspect_ratio,
            resolution=resolution, face_tracking=(reframe_mode != "off"),
            reframe_mode=reframe_mode,
            reframe_style=reframe_style,
            captions=self.captions.isChecked(), caption_template=self.template_combo.currentText(),
            caption_sync_mode=caption_sync_mode, caption_offset_ms=caption_offset_ms,
            caption_y_ratio=caption_y_ratio, caption_avoid_faces=caption_avoid_faces,
            caption_safe_area_platform=caption_safe_platform,
            provider=provider_name, model=resolved_cfg.get("model", ""),
            multimodal=multimodal_enabled,
            cache_enabled=self.settings.cache_enabled(), whisper_model=whisper_model,
            whisper_device=whisper_device, language=self.settings.speech().language or None,
            output_dir=self.settings.data.get("output_dir", ""),
            project_name=auto_project_name,
            youtube_metadata=asdict(metadata) if metadata else None,
            srt_path=srt_path,
            srt_offset_seconds=srt_offset,
            highlight_mode=mode,
            ai_weight=round(self.hybrid_weight_spin.value() / 100.0, 2),
            use_youtube_subtitles=(not using_local and self.use_yt_subtitles_check.isChecked()),
            youtube_subtitle_language=self.settings.speech().language or "",
            youtube_preview_failed=bool(youtube and self.youtube_preview.video_id == youtube_id(source)
                                        and self.youtube_preview.metadata_unavailable),
        )
        snapshot = asdict(options)
        if self._has_duplicate_project(snapshot):
            self.project_readiness.setText("This configuration is already in the queue.")
            return
        project_id = self.database.create_project(source, snapshot)
        self.template_combo.setCurrentText(self.default_template())
        if self.worker_thread or self.queue_paused:
            reason = "queue paused" if self.queue_paused else "added to queue"
            self._log("INFO", f"Queued project {options.project_name or project_id} ({reason}).")
            self.refresh_all()
            self.show_page(self.PAGE_QUEUE)
            return
        if not self._start_worker(project_id, options):
            self.refresh_all()
            self.show_page(self.PAGE_QUEUE)

    def _has_duplicate_project(self, snapshot: dict) -> bool:
        def signature(data: dict) -> dict:
            result = {key: value for key, value in data.items()
                      if key not in {"project_name", "youtube_metadata", "youtube_preview_failed"}}
            source = result.get("source", "")
            result["source"] = youtube_id(source) if is_youtube_url(source) else Path(source).resolve()
            return result

        submitted = signature(snapshot)
        for row in self.database.projects():
            if row["status"] not in {"queued", "processing"} and row["id"] != self._active_project_id:
                continue
            try:
                existing = asdict(ProjectOptions(**parse_project_options(row)))
                if signature(existing) == submitted:
                    return True
            except (TypeError, ValueError, OSError):
                continue
        return False

    @Slot(object)
    def _queue_manual_export(self, project) -> None:
        if not self._require_feature_dependencies("manual_export"):
            return
        from .manual_export import LOSSLESS, output_dimensions, validate_export
        from .ui.clips_workspace import format_aspect_ratio
        from .manual_files import project_record

        try:
            validate_export(project)
            snapshot = project_record(project)
            export = project.editing.export
            output_dir = Path(export.folder).expanduser().resolve()
            width, height = output_dimensions(project.source, export.precision == LOSSLESS)
            aspect = project.source.display_aspect or format_aspect_ratio(width, height)
            if project.source.display_aspect and project.source.rotation % 180:
                aspect = ":".join(reversed(aspect.split(":")))
            options = ProjectOptions(
                source=str(project.source.path), clip_count=len(project.clips),
                captions=bool(project.editing.subtitles.enabled),
                caption_template=project.editing.subtitles.style,
                resolution=f"{width}x{height}", aspect_ratio=aspect,
                face_tracking=False, output_dir=str(output_dir),
                project_name=export.name.strip() or project.source.path.stem, highlight_mode="manual",
                whisper_model=project.editing.subtitles.model or str(self.settings.data.get("whisper_model") or "large-v2"),
                whisper_device=str(self.settings.data.get("whisper_device") or "auto"),
                cache_enabled=self.settings.cache_enabled(),
                manual_export=snapshot,
            )
            self.database.create_project(options.source, asdict(options))
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, "Cannot queue manual export", str(error))
            return
        self.show_page(self.PAGE_QUEUE)
        self.refresh_all()
        self.dispatch_next_queued_job()

    def _start_worker(
        self,
        project_id: str,
        options: ProjectOptions,
        *,
        resume_analysis: bool = False,
        explicit_retry: bool = False,
    ) -> bool:
        if self.worker_thread is not None or self.storage_view.cleaning or self.closing:
            self._log("WARNING", f"Skipped duplicate start for {project_id}: another job is already running.")
            return False
        if is_youtube_url(options.source) and not self._require_feature_dependencies("youtube_download"):
            return False
        if not self._require_feature_dependencies("video_processing"):
            return False
        vid = youtube_id(options.source) if is_youtube_url(options.source) else ""
        if download_coordinator().is_download_active(project_id=project_id, video_id=vid or ""):
            self._log("WARNING", f"Download for {project_id} is already in progress.")
            return False
        if not self._storage_lock.tryLock(0):
            self._log("INFO", "Another AutoClip Studio window is processing or cleaning storage. The project can be started from the queue.")
            return False
        self.pipeline.manager.reset()
        self._model_initializing = False
        self._active_project_id = project_id
        initial_stage = (
            "Preparing manual export" if options.manual_export
            else ("Retrying AI analysis" if resume_analysis
                  else ("Preparing download" if is_youtube_url(options.source) else "Preparing local video"))
        )
        progress = 40 if resume_analysis else (3 if is_youtube_url(options.source) and not options.manual_export else 1)
        self._active_job_progress = progress
        self._active_job_stage = initial_stage
        self._active_job_stage_detail = ""
        self.database.update_project(project_id, status="processing", progress=progress, error="", stage=initial_stage)
        self.worker_thread = QThread(self)
        self.worker = PipelineWorker(
            self.pipeline, project_id, options, resume_analysis=resume_analysis, explicit_retry=explicit_retry,
        )
        self.worker.moveToThread(self.worker_thread)
        self.worker_thread.started.connect(self.worker.run)
        self.worker.progress.connect(self.on_progress)
        self.worker.download_progress.connect(self.on_download_progress)
        self.worker.download_log.connect(self.on_download_log)
        self.worker.speech_progress.connect(self.on_speech_progress)
        self.worker.speech_log.connect(self.on_download_log)
        self.worker.initialization_changed.connect(self._on_model_initialization)
        self.worker.warning.connect(self._provider_warning)
        self.worker.completed.connect(self.on_completed)
        self.worker.paused.connect(self.on_paused)
        self.worker.failed.connect(self.on_failed)
        self.worker.finished.connect(self.worker_thread.quit)
        self.worker.finished.connect(self.worker.deleteLater)
        self.worker_thread.finished.connect(self._worker_finished)
        self.cancel_button.setEnabled(True)
        self.retry_analysis_button.setEnabled(False)
        project_row = next((p for p in self.database.projects() if p["id"] == project_id), None)
        thumb_path = project_thumbnail_path(project_row, self.clip_rows or self.database.clips())
        self.active_job_card.start_job(
            project_row,
            options_dict=asdict(options),
            profile_name=self.settings.performance().profile,
            initial_progress=progress,
            status_message=initial_stage,
            thumb_path=thumb_path,
        )
        self.show_speech(False)
        self.show_download(not resume_analysis and is_youtube_url(options.source))
        self.refresh_all()
        self.worker_thread.start(); self.show_page(self.PAGE_QUEUE)
        return True

    def _selected_project(self) -> dict | None:
        return self.queue_panel.selected_project()

    def _update_retry_button(self) -> None:
        project = self._selected_project()
        self.retry_analysis_button.setEnabled(
            bool(project and project["status"] == "analysis_failed" and not self.worker_thread
                 and not self.speech_utility_active and not self.closing)
        )

    def retry_analysis(self) -> None:
        self._resume_highlights()

    def _resume_highlights(self, mode: str | None = None) -> None:
        project = self._selected_project()
        if not project or self.worker_thread or self.speech_utility_active or project["status"] != "analysis_failed":
            return
        try:
            options = ProjectOptions(**json.loads(project["options"]))
        except (ValueError, TypeError):
            QMessageBox.warning(self, "Cannot retry highlights", "This project's saved settings could not be read.")
            return
        if mode is not None:
            options.highlight_mode = mode
        if options.highlight_mode == "smart":
            options.multimodal = False
            self._start_worker(project["id"], options, resume_analysis=True)
            return
        options.provider = self.settings.data["active_provider"]
        resolved_cfg = self.settings.resolve_provider_config(options.provider)
        if resolved_cfg["api_key"] and not resolved_cfg["model"]:
            QMessageBox.warning(
                self, "AI model required",
                f"No model ID is selected for the '{options.provider}' provider.\n\n"
                "Open AI Provider Settings, select or type a model ID, and save before retrying.",
            )
            return
        options.model = resolved_cfg["model"]
        options.multimodal = options.multimodal and options.provider == "gemini"
        self._start_worker(project["id"], options, resume_analysis=True)

    def toggle_queue_paused(self, paused: bool) -> None:
        self.queue_paused = bool(paused)
        self.queue_overview.set_paused(self.queue_paused)
        self._sync_queue_header_buttons()
        self._log("INFO", "Queue paused by user." if self.queue_paused else "Queue resumed by user.")
        self._refresh_queue_overview()
        if not self.queue_paused and not self.worker_thread and not self.speech_utility_active and not self.closing:
            self.dispatch_next_queued_job()

    def dispatch_next_queued_job(self) -> bool:
        if self.queue_paused or self.worker_thread or self.speech_utility_active or self.closing or self.storage_view.cleaning:
            return False
        queued = self.database.next_queued_project()
        if not queued:
            return False
        try:
            options = ProjectOptions(**json.loads(queued["options"]))
        except (ValueError, TypeError):
            self.database.update_project(queued["id"], status="failed", error="Saved project options could not be read.")
            self.refresh_all()
            return False
        return self._start_worker(queued["id"], options)

    def _project_output_folder(self, project: dict) -> Path:
        try:
            options = json.loads(project.get("options") or "{}")
        except (TypeError, ValueError):
            options = {}
        custom_root = str(options.get("output_dir") or "").strip() if isinstance(options, dict) else ""
        root = Path(custom_root) if custom_root else OUTPUT_DIR
        project_id = str(project["id"])
        clip_paths = [
            c.get("path", "") for c in (self.clip_rows or self.database.clips())
            if str(c.get("project_id") or "") == project_id
        ]
        found = resolve_existing_project_output_dir(root, project_id, clip_paths=clip_paths)
        if found is not None:
            return found
        source = str(project.get("source") or "").strip()
        if source and not is_youtube_url(source):
            src_parent = Path(source).parent
            if src_parent.exists():
                return src_parent
        return root if root.exists() else OUTPUT_DIR

    @Slot(str, str)
    def _handle_queue_action(self, action: str, project_id: str) -> None:
        if self.storage_view.cleaning:
            return
        projects = self.project_rows or self.database.projects()
        project = next((p for p in projects if str(p["id"]) == project_id), None)
        if not project:
            return
        if action == "view_details":
            clips = [c for c in (self.clip_rows or self.database.clips()) if str(c.get("project_id") or "") == project_id]
            JobDetailsDialog(project, len(clips), self).exec()
        elif action == "view_progress":
            if hasattr(self, "queue_scroll"):
                self.queue_scroll.verticalScrollBar().setValue(0)
        elif action == "view_error":
            err_msg = redact(str(project.get("error") or "Processing failed.")).strip()
            st = str(project.get("status") or "failed")
            dlg = ErrorDetailsDialog(
                f"Error Details — {project_display_name(project)}",
                err_msg,
                allow_retry=st in ("failed", "analysis_failed", "cancelled"),
                allow_dependencies=any(tok in err_msg.lower() for tok in ("yt-dlp", "ffmpeg", "ffprobe", "dependency")),
                parent=self,
            )
            dlg.exec()
            if dlg.chosen_action == "dependencies":
                self.show_route("settings.dependencies")
            elif dlg.chosen_action == "retry":
                self._handle_queue_action("retry_analysis" if st == "analysis_failed" else "retry_failed", project_id)
        elif action == "open_folder":
            folder = self._project_output_folder(project)
            if folder.exists():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
        elif action == "view_clips":
            clips = [c for c in (self.clip_rows or self.database.clips()) if str(c.get("project_id") or "") == project_id]
            self.show_page(self.PAGE_CLIPS)
            if hasattr(self, "clips_library"):
                self.clips_library.filter_by_project(project_id, project_display_name(project))
                if clips:
                    self.clips_library.select_clip(str(clips[0]["id"]))
        elif action == "pause_active":
            self.pause_processing()
        elif action == "cancel_active":
            self.cancel_processing()
        elif action == "move_up":
            if self.database.reorder_queued_project(project_id, -1):
                self.refresh_all()
        elif action == "move_down":
            if self.database.reorder_queued_project(project_id, 1):
                self.refresh_all()
        elif action == "cancel_queued":
            if project.get("status") == "queued":
                self.database.update_project(project_id, status="cancelled", error="Cancelled by user", stage="Cancelled")
                self._log("WARNING", f"Cancelled queued job {project_id}.")
                self.refresh_all()
        elif action == "cancel_paused":
            dl_state = parse_download_state(project)
            if dl_state and dl_state.workspace_dir:
                cleanup_workspace(dl_state.workspace_dir)
            shutil.rmtree(CACHE_DIR / "jobs" / project_id, ignore_errors=True)
            self.database.update_project(
                project_id, status="cancelled", error="Cancelled by user", stage="Cancelled", download_state="",
            )
            self._log("WARNING", f"Cancelled job {project_id} and cleaned partial files.")
            self.refresh_all()
        elif action in {"retry_analysis", "switch_smart", "switch_ai"}:
            self.queue_panel.select_project(project_id)
            if action == "retry_analysis":
                self.retry_analysis()
            else:
                self._resume_highlights("smart" if action == "switch_smart" else "ai")
        elif action in ("resume_download", "retry_auth", "retry_failed"):
            if parse_project_options(project).get("manual_export") is not None:
                if project.get("status") in ("failed", "cancelled"):
                    self.database.update_project(project_id, status="queued", progress=0, error="", stage="Queued")
                    self.refresh_all()
                    self.dispatch_next_queued_job()
                return
            try:
                options = ProjectOptions(**json.loads(project["options"]))
            except (ValueError, TypeError):
                QMessageBox.warning(self, "Cannot retry job", "This project's saved settings could not be read.")
                return
            vid = youtube_id(options.source) if is_youtube_url(options.source) else ""
            coordinator = download_coordinator()
            if coordinator.is_download_active(project_id=project_id, video_id=vid or ""):
                self._log("WARNING", f"Job {project_id} is already actively downloading.")
                return
            dl_state = parse_download_state(project)
            rem_state = dl_state.remaining_cooldown() if dl_state else 0.0
            rem_coord, _ = coordinator.cooldown_remaining(vid or "")
            remaining = max(rem_state, rem_coord)
            if remaining > 0.5:
                self._log("WARNING", f"Rate limit cooldown active: retry available in {format_cooldown(remaining)}.")
                return
            explicit = action == "retry_auth"
            if explicit:
                coordinator.clear_auth_suspension(vid or "")
            if self.worker_thread or self.queue_paused or self.speech_utility_active:
                self.database.update_project(project_id, status="queued", error="", stage="Queued")
                self._log("INFO", f"Queued {project_id} to resume when the current task finishes.")
                self.refresh_all()
                return
            self.database.update_project(project_id, status="queued", error="", stage="Resuming")
            self.refresh_all()
            self._start_worker(project_id, options, explicit_retry=explicit)
        elif action == "remove_history":
            if project.get("status") == "processing":
                return
            dl_state = parse_download_state(project)
            if dl_state and dl_state.workspace_dir:
                cleanup_workspace(dl_state.workspace_dir)
            if self.database.delete_project_history(project_id):
                self.refresh_all()

    def _log(self, level: str, message: str) -> None:
        self.live_logs.add_entry(level, message)
        self.logs_panel.refresh_count()

    def _refresh_queue_overview(self, stage_message: str = "") -> None:
        projects = self.project_rows or self.database.projects()
        msg_lower = stage_message.lower()
        if self.worker_thread:
            engine_state = (
                "Waiting"
                if any(tok in msg_lower for tok in ("waiting", "gaming mode", "thermal", "cooling", "throttl"))
                else "Processing"
            )
        elif self.queue_paused:
            engine_state = "Paused"
        else:
            engine_state = "Idle"
        self.queue_overview.update_summary(
            projects,
            engine_state=engine_state,
            profile_name=self.settings.performance().profile,
            paused=self.queue_paused,
        )

    def pause_processing(self) -> None:
        downloading = not self.download_view.isHidden()
        if self.worker and downloading and self.pause_button.isEnabled():
            self.pause_button.setEnabled(False)
            self.cancel_button.setEnabled(False)
            self.download_view.cancel_button.setEnabled(False)
            self.download_view.status.setText("Pausing download (preserving partial files)…")
            self._log("INFO", "Pausing active download and preserving partial files…")
            self.pipeline.manager.pause()

    @Slot(str)
    def _on_model_initialization(self, stage: str) -> None:
        if not self.worker or (self.sender() is not None and self.sender() is not self.worker):
            return
        self._model_initializing = bool(stage)
        if stage and not self.pipeline.manager.is_cancelled():
            init_tip = "Cancellation is temporarily unavailable while the transcription model loads."
            self.show_speech(True)
            self.active_job_card.busy_spinner.show()
            self.speech_progress.stage.setText("Initializing transcription model…")
            self.speech_progress.progress_header.set_subtitle(init_tip)
            self.speech_progress.percent.setText("—")
            self.speech_progress.progress_header.set_indeterminate(True)
            self.cancel_button.setEnabled(False)
            self.cancel_button.setToolTip(init_tip)
            self.speech_progress.cancel_button.setEnabled(False)
            self.speech_progress.cancel_button.setToolTip(init_tip)
            self._sync_active_queue_state(max(12, self._active_job_progress), "Initializing transcription model")
            if hasattr(self, "queue_panel"):
                self.queue_panel.set_active_job_cancel_state(
                    self._active_project_id, enabled=False, tooltip=init_tip,
                )
        elif self.pipeline.manager.is_cancelled():
            self._show_cancelling()
        else:
            self.active_job_card.busy_spinner.hide()
            self.cancel_button.setEnabled(True)
            self.cancel_button.setToolTip("")
            self.speech_progress.cancel_button.setEnabled(True)
            self.speech_progress.cancel_button.setToolTip("")
            self.speech_progress.stage.setText("Preparing inference backend…")
            self.speech_progress.progress_header.set_subtitle("")
            if hasattr(self, "queue_panel"):
                self.queue_panel.set_active_job_cancel_state(
                    self._active_project_id, enabled=True, text="Cancel Job", tooltip="",
                )

    def _show_cancelling(self) -> None:
        self.active_job_card.busy_spinner.show()
        for button in (self.pause_button, self.cancel_button, self.download_view.cancel_button,
                       self.speech_progress.cancel_button):
            button.setEnabled(False)
        self.queue_status.setText("Cancelling…")
        if hasattr(self, "queue_panel") and self._active_project_id:
            self.queue_panel.set_active_job_cancel_state(
                self._active_project_id, enabled=False, text="Cancelling…", tooltip="Cancelling active job…",
            )
        if not self.download_view.isHidden():
            self.download_view.stale_timer.stop()
            self.download_view.status.setText("Cancelling download…")
            self.download_view.progress_header.set_indeterminate(True)
        elif not self.speech_progress.isHidden():
            self.speech_progress.stage.setText("Cancelling transcription…")
            self.speech_progress.progress_header.set_indeterminate(True)
        else:
            self.active_job_card.progress_bar.setRange(0, 0)
            self.active_job_card.progress_text.setText("—")

    def cancel_processing(self, *, force: bool = False) -> None:
        if not self.worker:
            return
        if not force and getattr(self, "_model_initializing", False):
            return
        cancel_fn = getattr(self.worker, "cancel", None)
        accepted = cancel_fn() if callable(cancel_fn) else self.pipeline.manager.cancel(background=True)
        if accepted:
            if getattr(self, "_model_initializing", False):
                self.speech_progress.progress_header.set_subtitle(
                    "Cancellation requested. Model loading must reach a safe stopping point.")
            else:
                self._show_cancelling()

    def show_download(self, active: bool) -> None:
        if active:
            self.active_job_card.ensure_active_visible()
            if self.download_view.isHidden():
                self.download_view.reset()
        else:
            self.download_view.stale_timer.stop()
        self.download_view.setVisible(active)
        self._update_processing_rows()

    def show_speech(self, active: bool) -> None:
        if active:
            self.active_job_card.ensure_active_visible()
            if self.speech_progress.isHidden():
                self.speech_progress.begin()
        else:
            self.speech_progress.timer.stop()
        self.speech_progress.setVisible(active)
        self._update_processing_rows()

    def _update_processing_rows(self) -> None:
        downloading = not self.download_view.isHidden()
        transcribing = not self.speech_progress.isHidden()
        visible = (not downloading) and (not transcribing)
        self.processing_status_row.setVisible(visible)
        self.processing_progress_row.setVisible(visible)
        mode = "download" if downloading else ("speech" if transcribing else "generic")
        self.active_job_card.set_stage_mode(mode)

    def _sync_active_queue_state(self, overall_pct: int, stage_label: str, *, detail: str = "") -> None:
        if not self._active_project_id:
            return
        safe_pct = max(self._active_job_progress, max(0, min(100, int(overall_pct))))
        clean_stage = redact(stage_label).partition("\n")[0].strip() or self._active_job_stage
        self._active_job_progress = safe_pct
        self._active_job_stage = clean_stage
        if detail:
            self._active_job_stage_detail = detail
        if self.project_rows:
            for row in self.project_rows:
                if str(row.get("id") or "") == self._active_project_id and str(row.get("status") or "") == "processing":
                    row["progress"] = safe_pct
                    row["stage"] = clean_stage
        tooltip = (
            f"Overall job progress: {safe_pct}%\nCurrent operation: {clean_stage} ({detail})"
            if detail else (f"Overall job progress: {safe_pct}%\nCurrent operation: {clean_stage}" if clean_stage else f"{safe_pct}%")
        )
        if hasattr(self, "queue_panel"):
            self.queue_panel.update_project_progress(
                self._active_project_id, safe_pct, clean_stage, stage_tooltip=tooltip,
            )

    @Slot(object)
    def on_download_progress(self, progress: DownloadProgress) -> None:
        if (
            self.worker
            and (self.sender() is None or self.sender() is self.worker)
            and not self.download_view.isHidden()
            and not self.pipeline.manager.cancel_event.is_set()
            and not self.pipeline.manager.pause_event.is_set()
        ):
            progress = self.download_view.update_transfer(progress)
            reliable = bool(progress.total and progress.downloaded is not None and progress.eta_seconds is not None)
            self.active_job_card.set_stage_telemetry(eta_seconds=progress.eta_seconds, reliable=reliable)
            overall_pct, op_label, stage_pct_txt = map_download_overall_progress(progress, self._active_job_progress)
            self.active_job_card.sync_overall_progress(overall_pct, op_label, stage_pct_txt)
            self._sync_active_queue_state(overall_pct, op_label, detail=stage_pct_txt)

    @Slot(str)
    def on_download_log(self, message: str) -> None:
        if self.sender() is not None and self.sender() is not self.worker:
            return
        self._log("INFO", message)

    @Slot(object)
    def on_speech_progress(self, progress: SpeechProgress) -> None:
        if (
            self.worker
            and (self.sender() is None or self.sender() is self.worker)
            and not self.speech_progress.isHidden()
            and not getattr(self, "_model_initializing", False)
            and not self.pipeline.manager.cancel_event.is_set()
            and not self.pipeline.manager.pause_event.is_set()
        ):
            self.speech_progress.update_transcription(progress)
            self.active_job_card.set_stage_telemetry(
                eta_seconds=progress.eta,
                reliable=bool(progress.reliable_percentage and progress.processed is not None and progress.duration),
            )
            overall_pct, op_label, stage_pct_txt = map_speech_overall_progress(progress, self._active_job_progress)
            self.active_job_card.sync_overall_progress(overall_pct, op_label, stage_pct_txt)
            self._sync_active_queue_state(overall_pct, op_label, detail=stage_pct_txt)

    def on_progress(self, value: int, message: str) -> None:
        if not self.worker or (self.sender() is not None and self.sender() is not self.worker):
            return
        if self.pipeline.manager.cancel_event.is_set() or self.pipeline.manager.pause_event.is_set():
            return
        if message.startswith(CAPTION_QC_LOG_PREFIX):
            self._log("INFO", message)
            return
        effective_pct = max(int(value), self._active_job_progress)
        clean_msg = redact(message).partition("\n")[0].strip()
        if self.worker and self.worker.options.manual_export is not None:
            self.active_job_card.update_stage(effective_pct, message)
            self._sync_active_queue_state(effective_pct, clean_msg)
            self._refresh_queue_overview(message)
            return
        if effective_pct >= 12 and not self.download_view.isHidden():
            self.show_download(False)
        if value == 12:
            self.show_speech(True)
        elif effective_pct >= 40 and not self.speech_progress.isHidden():
            self.show_speech(False)
        self.active_job_card.update_stage(effective_pct, message)
        self._sync_active_queue_state(effective_pct, clean_msg)
        self._log("INFO", message)
        self._refresh_queue_overview(message)

    def on_completed(self, project_id: str, count: int) -> None:
        if self.sender() is not None and self.sender() is not self.worker:
            return
        self._model_initializing = False
        self.cancel_button.setToolTip("")
        self.speech_progress.cancel_button.setToolTip("")
        elapsed_s = self.active_job_card.elapsed_seconds()
        self.show_download(False)
        self.show_speech(False)
        self.active_job_card.mark_finished("completed", f"Completed {count} clips")
        self._log("SUCCESS", "All outputs passed MP4 validation.")
        self.refresh_all()
        self._show_job_completed_popup(project_id, count, elapsed_s)

    def _show_job_completed_popup(self, project_id: str, count: int, elapsed_seconds: float | None) -> None:
        if self.closing or count <= 0 or not project_id or project_id in self._completed_popups_shown:
            return
        self._completed_popups_shown.add(project_id)
        projects = self.project_rows or self.database.projects()
        project = next((p for p in projects if str(p["id"]) == str(project_id)), None)
        clips = [c for c in (self.clip_rows or self.database.clips()) if str(c.get("project_id") or "") == str(project_id)]
        combined_duration = sum(float(c.get("duration") or 0.0) for c in clips)
        title = project_display_name(project) if project else "Completed Project"
        options = parse_project_options(project)
        requested_count = options.get("clip_count") if options.get("highlight_mode") == "smart" else None

        if self._active_completion_dialog is not None:
            try:
                self._active_completion_dialog.close()
            except RuntimeError:
                pass
            self._active_completion_dialog = None

        dlg = JobCompletedDialog(
            str(project_id), title, len(clips) or count, combined_duration, elapsed_seconds, self,
            requested_count=requested_count if isinstance(requested_count, int) else None,
        )
        dlg.view_clips_requested.connect(self._navigate_to_project_clips)
        dlg.destroyed.connect(lambda: setattr(self, "_active_completion_dialog", None))
        self._active_completion_dialog = dlg
        dlg.show()
        dlg.raise_()

    def _navigate_to_project_clips(self, project_id: str) -> None:
        projects = self.project_rows or self.database.projects()
        project = next((p for p in projects if str(p["id"]) == str(project_id)), None)
        clips = [c for c in (self.clip_rows or self.database.clips()) if str(c.get("project_id") or "") == str(project_id)]
        self.show_page(self.PAGE_CLIPS)
        if hasattr(self, "clips_library"):
            self.clips_library.filter_by_project(str(project_id), project_display_name(project) if project else "")
            if clips:
                self.clips_library.select_clip(str(clips[0]["id"]))

    def on_paused(self, project_id: str, message: str) -> None:
        if self.sender() is not None and self.sender() is not self.worker:
            return
        self.show_download(False)
        self.show_speech(False)
        self.refresh_all()
        self.active_job_card.mark_finished("paused", message)
        self._log("INFO", f"{message} (job {project_id}). Click Resume Download to continue.")

    def on_failed(self, project_id: str, message: str) -> None:
        if self.sender() is not None and self.sender() is not self.worker:
            return
        self._model_initializing = False
        self.cancel_button.setToolTip("")
        self.speech_progress.cancel_button.setToolTip("")
        self.show_download(False)
        self.show_speech(False)
        self.refresh_all()
        cancelled = message == "Processing cancelled"
        project_status = "failed"
        for project in self.project_rows or []:
            if project["id"] == project_id:
                project_status = str(project.get("status") or "failed")
                if project_status in ("analysis_failed", "rate_limited", "auth_required"):
                    self.queue_panel.select_project(project_id)
                break
        retryable = project_status == "analysis_failed"
        rate_limited = project_status == "rate_limited"
        auth_required = project_status == "auth_required"
        summary = message.partition("\n")[0]
        display_msg = f"{summary}\nUse the job actions to retry or switch detection modes." if retryable else summary
        card_status = (
            "cancelled" if cancelled
            else ("analysis_failed" if retryable else (project_status if (rate_limited or auth_required) else "failed"))
        )
        self.active_job_card.mark_finished(card_status, display_msg)
        self._log("WARNING" if (cancelled or rate_limited or auth_required) else "ERROR", message)
        if not cancelled and not retryable and not self.closing:
            if self.worker and self.worker.options.manual_export is not None:
                dialog = ErrorDetailsDialog("Manual export failed", message, allow_retry=True, parent=self)
                dialog.exec()
                if dialog.chosen_action == "retry":
                    self._handle_queue_action("retry_failed", project_id)
                return
            low = message.lower()
            needs_deps = (not rate_limited and not auth_required) and any(
                tok in low for tok in ("yt-dlp", "ffmpeg", "ffprobe", "dependency manager", "javascript runtime", "403")
            )
            # Never offer immediate retry inside modal for active HTTP 429 cooldown or auth verification!
            can_retry = (not rate_limited and not auth_required) and any(
                tok in low for tok in ("retry", "403", "network", "timed out", "format", "merging")
            )
            title = (
                "YouTube Rate Limit Active" if rate_limited
                else ("YouTube Verification Required" if auth_required else "Processing failed")
            )
            dlg = ErrorDetailsDialog(
                title,
                message,
                allow_retry=can_retry,
                allow_dependencies=needs_deps,
                parent=self,
            )
            dlg.exec()
            if dlg.chosen_action == "dependencies":
                self.show_route("settings.dependencies")
            elif dlg.chosen_action == "retry":
                self._handle_queue_action("resume_download", project_id)

    def _worker_finished(self) -> None:
        self._model_initializing = False
        self.pause_button.setEnabled(False)
        self.cancel_button.setEnabled(False)
        self.cancel_button.setToolTip("")
        self.speech_progress.cancel_button.setToolTip("")
        self.active_job_card.busy_spinner.hide()
        self.active_job_card.progress_bar.setRange(0, 100)
        if hasattr(self, "queue_panel"):
            self.queue_panel.set_active_job_cancel_state(None, enabled=True)
        if self.worker_thread:
            self.worker_thread.deleteLater()
        self.worker_thread = None; self.worker = None; self._active_project_id = None
        self._active_job_progress = 0
        self._active_job_stage = ""
        self._active_job_stage_detail = ""
        self._storage_lock.unlock()
        self.refresh_all()
        started_next = self.dispatch_next_queued_job()
        if not started_next:
            self.active_job_card.show_idle()
        self._update_retry_button()
        self._refresh_queue_overview()
        self._finish_close()

    def refresh_all(self, *, preserve_playback: bool = False) -> None:
        projects, clips = self.database.projects(), self.database.clips()
        if self._active_project_id and self.worker_thread is not None:
            for row in projects:
                if str(row.get("id") or "") == self._active_project_id and str(row.get("status") or "") == "processing":
                    db_pct = int(row.get("progress") or 0)
                    if self._active_job_progress > db_pct:
                        row["progress"] = self._active_job_progress
                    if self._active_job_stage and (str(row.get("stage") or "") in {"", "Starting", "Starting pipeline"} or self._active_job_progress >= db_pct):
                        row["stage"] = self._active_job_stage
        projects_changed = projects != self.project_rows
        clips_changed = clips != self.clip_rows
        if projects_changed or clips_changed:
            selected_project = self._selected_project()
            with QSignalBlocker(self.queue_panel):
                self.queue_panel.set_data(projects, clips)
                if selected_project:
                    self.queue_panel.select_project(str(selected_project["id"]))
            self.project_rows = projects
            self._update_retry_button()
            self._refresh_queue_overview()
        if not clips_changed:
            return
        busy_ids: set[str] = set()
        for clip in clips:
            thumb_file = Path(clip.get("thumbnail_path") or "")
            clip_file = Path(clip["path"])
            if not self.storage_view.cleaning and clip_file.is_file() and not thumb_file.is_file():
                self.thumb_runner.submit(
                    clip["id"], clip_file, title=clip["title"],
                    profile=self.settings.performance().profile,
                    existing_cache_key=clip.get("thumbnail_cache_key", ""),
                )
            if self.thumb_runner.is_busy(clip["id"]):
                busy_ids.add(str(clip["id"]))
        on_clips_page = hasattr(self, "stack") and self.stack.currentIndex() == self.PAGE_CLIPS
        with QSignalBlocker(self.clips_library):
            self.clips_library.set_clips(clips, busy_ids=busy_ids)
        self.clip_rows = clips
        if self.publishing.create.player is not None:
            self.publishing.create.refresh_library(keep_editor=True)
        elif on_clips_page and not preserve_playback:
            self.preview_selected()
        elif not preserve_playback and hasattr(self, "clip_detail") and not self.clip_detail.player.source().isEmpty():
            self.clip_detail.release_media()

    @Slot(dict)
    def _on_clip_selected(self, clip: dict) -> None:
        if self.storage_view.cleaning or self.publishing.create.player is not None:
            return
        cid = str(clip.get("id") or "")
        self.clip_detail.display_clip(clip or None, busy=bool(cid and self.thumb_runner.is_busy(cid)))

    def preview_selected(self) -> None:
        if self.storage_view.cleaning or self.publishing.create.player is not None:
            return
        clip = self._selected_clip()
        cid = str(clip.get("id") or "") if clip else ""
        self.clip_detail.display_clip(clip, busy=bool(cid and self.thumb_runner.is_busy(cid)))

    @Slot(str, object)
    def _on_thumbnail_ready(self, clip_id: str, result) -> None:
        self.database.update_clip_thumbnail(
            clip_id, str(result.preview_path), str(result.raw_path), result.timestamp, result.cache_key,
        )
        self.clips_library.set_clip_busy(clip_id, False)
        self.clip_rows = None
        self.refresh_all()

    @Slot(str, str)
    def _on_thumbnail_failed(self, clip_id: str, message: str) -> None:
        LOG.warning("Thumbnail generation failed for %s: %s", clip_id, message)
        self.clips_library.set_clip_busy(clip_id, False)
        selected = self._selected_clip()
        if self.stack.currentIndex() == self.PAGE_CLIPS and selected and selected["id"] == clip_id:
            self.clip_detail.stage.thumb_preview.set_thumbnail(None, float(selected["duration"]), status="Thumbnail unavailable")

    def regenerate_thumbnail(self) -> None:
        clip = self._selected_clip()
        if not clip:
            return
        clip_path = Path(clip["path"])
        if not clip_path.is_file():
            return
        self.clips_library.set_clip_busy(clip["id"], True)
        self.clip_detail.display_clip(clip, busy=True)
        self.thumb_runner.submit(
            clip["id"], clip_path, title=clip["title"],
            profile=self.settings.performance().profile, force=True,
        )

    def select_thumbnail_frame(self) -> None:
        clip = self._selected_clip()
        if not clip:
            return
        clip_path = Path(clip["path"])
        if not clip_path.is_file():
            return
        dialog = FramePickerDialog(clip_path, float(clip["duration"]), clip.get("thumbnail_timestamp"), self)
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            timestamp, frame = dialog.selected_timestamp, dialog.selected_frame
        finally:
            dialog.deleteLater()
        if frame is None or not clip_path.is_file():
            return
        self.clips_library.set_clip_busy(clip["id"], True)
        self.clip_detail.display_clip(clip, busy=True)
        self.thumb_runner.submit(
            clip["id"], clip_path, title=clip["title"],
            timestamp=timestamp, selected_frame=frame,
            profile=self.settings.performance().profile, force=True,
        )

    def export_selected_thumbnail(self) -> None:
        clip = self._selected_clip()
        if not clip:
            return
        raw_path = Path(clip.get("thumbnail_raw_path") or "")
        source = raw_path if raw_path.is_file() else Path(clip["path"])
        if not source.is_file():
            QMessageBox.warning(self, "Export unavailable", "Neither the clip nor its raw thumbnail frame was found.")
            return
        options_dialog = ExportThumbnailDialog(clip["title"], self)
        if options_dialog.exec() != QDialog.DialogCode.Accepted:
            return
        default_name = f"{Path(clip['path']).stem}-thumbnail-1080x1920.jpg"
        filename, _ = QFileDialog.getSaveFileName(
            self, "Export Thumbnail", default_name, "JPEG images (*.jpg);;PNG images (*.png)",
        )
        if not filename:
            return
        try:
            export_thumbnail(
                source, Path(filename), title=clip["title"],
                overlay_title=options_dialog.overlay_check.isChecked(),
                size=(1080, 1920), template_name=self.default_template(),
                timestamp=clip.get("thumbnail_timestamp"),
            )
        except Exception as error:
            QMessageBox.warning(self, "Thumbnail export failed", redact(str(error)))

    def rename_selected_clip(self) -> None:
        clip = self._selected_clip()
        if not clip:
            return
        new_title, ok = QInputDialog.getText(self, "Rename Clip", "Clip title:", text=str(clip["title"]))
        if not ok or not new_title.strip():
            return
        if self.database.rename_clip(clip["id"], new_title):
            self.clip_rows = None
            self.refresh_all()

    def _clip_output_roots(self) -> tuple[Path, ...]:
        configured = str(self.settings.data.get("output_dir") or "").strip()
        if configured:
            return (Path(configured).expanduser(), OUTPUT_DIR)
        return (OUTPUT_DIR,)

    def _active_detail_or_selected_clip(self) -> dict | None:
        lib_clip = self._selected_clip()
        detail_clip = self.clip_detail.current_clip() if hasattr(self, "clip_detail") else None
        if detail_clip and lib_clip and str(detail_clip.get("id") or "") == str(lib_clip.get("id") or ""):
            return detail_clip
        return lib_clip or detail_clip

    def open_selected_clip_folder(self) -> None:
        clip = self._active_detail_or_selected_clip()
        if clip:
            self._open_clip_folder_item(clip)

    def _open_clip_folder_item(self, clip: dict) -> None:
        path = resolve_clip_path(clip, database=self.database, output_roots=self._clip_output_roots())
        ok, err = reveal_in_file_manager_checked(path)
        if not ok:
            QMessageBox.warning(self, "Folder unavailable", err or "The clip folder could not be found on disk.")
            if hasattr(self, "clips_library"):
                self.clips_library.refresh_file_availability()
                self.preview_selected()

    def export_all_clips(self) -> None:
        clips = self.clip_rows or self.database.clips()
        valid_files = [Path(c["path"]) for c in clips if Path(c["path"]).is_file()]
        if not valid_files:
            QMessageBox.information(self, "No clips to export", "No valid exported clip files were found.")
            return
        dest = QFileDialog.getExistingDirectory(self, "Choose Export Folder", str(OUTPUT_DIR))
        if not dest:
            return
        dest_dir = Path(dest)
        copied = 0
        for src in valid_files:
            target = dest_dir / src.name
            if src.resolve() != target.resolve():
                shutil.copy2(src, target)
            copied += 1
        QMessageBox.information(self, "Export complete", f"Exported {copied} clip(s) to:\n{dest_dir}")

    def delete_selected_clip(self) -> None:
        clip = self._selected_clip()
        if clip:
            self._confirm_and_delete_clips([clip])

    def _confirm_and_delete_clips(self, clips: list[dict]) -> None:
        if not clips:
            return
        dialog = ClipDeleteDialog(clips, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.execute_clip_deletion(clips, delete_files=dialog.delete_files)

    def execute_clip_deletion(self, clips: list[dict], *, delete_files: bool = False) -> None:
        if self.storage_view.cleaning:
            return
        protected_ids = (
            self.publishing.service.protected_clip_ids()
            if delete_files and hasattr(self, "publishing") else frozenset()
        )
        blocked_clips = [c for c in clips if str(c.get("id") or "") in protected_ids]
        eligible_clips = [c for c in clips if str(c.get("id") or "") not in protected_ids]
        if blocked_clips and not eligible_clips:
            QMessageBox.warning(
                self,
                "Protected publishing clips",
                "Some clips are required by pending publishing jobs.\n\n"
                "Remove or complete those publishing drafts/jobs in Publishing Studio before deleting their local video files.",
            )
            return
        if blocked_clips:
            QMessageBox.information(
                self,
                "Some clips protected",
                f"{len(blocked_clips)} clip(s) were skipped because some clips are required by pending publishing jobs.",
            )
        clips = eligible_clips
        def _release_handles(target_paths: set[Path]) -> None:
            active_src = self.player.source().toLocalFile()
            current_clip = self._selected_clip()
            target_ids = {str(c.get("id") or "") for c in clips}
            matches_current = bool(current_clip and str(current_clip.get("id") or "") in target_ids)
            matches_src = False
            if active_src:
                try:
                    matches_src = Path(active_src).resolve() in target_paths
                except OSError:
                    matches_src = False
            if matches_current or matches_src:
                self.clip_detail.release_media()
                app = QApplication.instance()
                if app is not None:
                    app.processEvents()

        report = delete_clips_transaction(
            clips,
            self.database,
            delete_files=delete_files,
            release_handles=_release_handles,
        )
        deleted_set = set(report.deleted_ids)
        if deleted_set and hasattr(self, "clips_library"):
            self.clips_library.sync_after_deletion(deleted_set)
        self.clip_rows = None
        self.refresh_all()
        if report.failed_items:
            summary_lines = [f"• {title}: {err}" for title, err in report.failed_items[:6]]
            if len(report.failed_items) > 6:
                summary_lines.append(f"• …and {len(report.failed_items) - 6} more.")
            QMessageBox.warning(
                self,
                "Some clip files could not be removed",
                "Removed "
                f"{len(report.deleted_ids)} of {report.requested_count} clip(s).\n\n"
                "The remaining items were kept in your library because their files could not be moved to Trash / Recycle Bin:\n"
                + "\n".join(summary_lines),
            )

    def toggle_play(self) -> None:
        self.clip_detail.toggle_play()

    def _selected_clip(self) -> dict | None:
        return self.clips_library.selected_clip()

    def open_selected_clip(self) -> None:
        clip = self._active_detail_or_selected_clip()
        if clip:
            self._open_clip_item(clip)

    def _open_clip_item(self, clip: dict) -> None:
        path = resolve_clip_path(clip, database=self.database, output_roots=self._clip_output_roots())
        if path is not None and path.is_file() and hasattr(self, "clip_detail"):
            self.clip_detail.stop_playback()
        ok, err = open_clip_file_checked(path)
        if not ok:
            QMessageBox.warning(self, "Could not open clip", err or "The generated clip file could not be opened.")
            if hasattr(self, "clips_library"):
                self.clips_library.refresh_file_availability()
                self.preview_selected()

    def open_output_folder(self) -> None:
        path = Path(self.settings.data.get("output_dir") or OUTPUT_DIR)
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def default_template(self) -> str:
        name = self.settings.data.get("caption_template")
        return name if isinstance(name, str) and name in TEMPLATES else TEMPLATE_DEFAULT

    def choose_template(self, name: str) -> None:
        previous = self.default_template()
        self.settings.data["caption_template"] = name
        try:
            self.settings.save()
        except OSError as error:
            self.settings.data["caption_template"] = previous
            log_error("Could not save caption template", error)
            self.caption_library.show_notice("Could not save the default caption template. Try again.")
            return
        self.caption_library.set_selected(name)
        self.caption_library.show_notice("")
        if self.template_combo.currentText() == previous:
            self.template_combo.setCurrentText(name)

    def _on_caption_timing_changed(self, mode: str, offset_ms: int) -> None:
        if self._hydrating_ui:
            return
        try:
            self.settings.update_caption_timing(mode, offset_ms, debounced=False)
        except OSError as error:
            log_error("Could not save caption timing preferences", error)
            self.caption_library.show_notice("Could not save caption timing settings. Try again.")
            return
        self.caption_library.show_notice("")

    def set_project_caption_positioning(
        self,
        y_ratio: float,
        avoid_faces: bool,
        show_safe_area: bool,
        platform: str,
    ) -> None:
        if not hasattr(self, "caption_y_slider"):
            return
        clean_y = max(CAPTION_Y_MIN, min(CAPTION_Y_MAX, float(y_ratio)))
        pct = round(clean_y * 100)
        clean_platform = platform.strip().lower() if isinstance(platform, str) and platform.strip().lower() in PLATFORM_SAFE_AREAS else "all"
        idx = self.caption_safe_platform_combo.findData(clean_platform)
        with (
            QSignalBlocker(self.caption_y_slider),
            QSignalBlocker(self.caption_avoid_faces_check),
            QSignalBlocker(self.caption_safe_area_check),
            QSignalBlocker(self.caption_safe_platform_combo),
        ):
            self.caption_y_slider.setValue(pct)
            self.caption_avoid_faces_check.setChecked(bool(avoid_faces))
            self.caption_safe_area_check.setChecked(bool(show_safe_area))
            self.caption_safe_platform_combo.setCurrentIndex(idx if idx >= 0 else 0)
        if hasattr(self, "caption_y_value_label"):
            self.caption_y_value_label.setText(f"{pct}%")
        self._refresh_project_footer()

    def project_caption_positioning(self) -> tuple[float, bool, bool, str]:
        if not hasattr(self, "caption_y_slider"):
            return self.settings.caption_positioning()
        return (
            round(self.caption_y_slider.value() / 100.0, 2),
            self.caption_avoid_faces_check.isChecked(),
            self.caption_safe_area_check.isChecked(),
            str(self.caption_safe_platform_combo.currentData() or "all"),
        )

    def reset_project_caption_positioning(self) -> None:
        self.set_project_caption_positioning(DEFAULT_CAPTION_Y_RATIO, True, True, "all")
        self._on_project_caption_positioning_changed()

    def _on_preview_caption_y_picked(self, ratio: float) -> None:
        if hasattr(self, "caption_y_slider") and self.caption_y_slider.isEnabled():
            self.caption_y_slider.setValue(round(ratio * 100))

    def _on_project_caption_positioning_changed(self) -> None:
        y_ratio, avoid_faces, show_safe_area, platform = self.project_caption_positioning()
        self._on_caption_positioning_changed(y_ratio, avoid_faces, show_safe_area, platform)

    def _on_caption_positioning_changed(self, y_ratio: float, avoid_faces: bool, show_safe_area: bool, platform: str) -> None:
        if self._hydrating_ui:
            return
        try:
            self.settings.update_caption_positioning(
                y_ratio=y_ratio,
                avoid_faces=avoid_faces,
                show_safe_area=show_safe_area,
                platform=platform,
                debounced=False,
            )
        except OSError as error:
            log_error("Could not save caption positioning preferences", error)
            if hasattr(self, "caption_status_note"):
                self.caption_status_note.setText("Could not save caption positioning settings. Try again.")
            return
        self._refresh_project_footer()

    def _on_reframe_mode_changed(self) -> None:
        mode = str(self.reframe_combo.currentData() or "auto")
        self.face_tracking.setChecked(mode != "off")
        if hasattr(self, "reframe_style_combo"):
            enabled = mode not in ("off", "fit_original")
            self.reframe_style_combo.setEnabled(enabled)
            self.reframe_style_combo.setToolTip(
                "Natural: balanced editorial switching · Stable: longer holds, fewer cuts · Dynamic: faster turns"
                if enabled
                else "Reframing style applies when Smart Reframing is active."
            )
        self._persist_project_preferences()

    def _sync_caption_controls_state(self, enabled: bool) -> None:
        self.template_combo.setEnabled(enabled)
        self.template_combo.setToolTip(
            "Select the burned-in caption template for generated clips."
            if enabled
            else "Enable Animated word captions to apply this template on export. Your selected template is preserved."
        )
        for widget_name in (
            "caption_y_slider",
            "caption_avoid_faces_check",
            "caption_safe_area_check",
            "caption_safe_platform_combo",
            "reset_caption_position_btn",
        ):
            widget = getattr(self, widget_name, None)
            if widget is not None:
                widget.setEnabled(enabled)
        self._refresh_project_footer()

    def _on_project_captions_toggled(self, enabled: bool) -> None:
        self._sync_caption_controls_state(enabled)
        self._persist_project_preferences()

    def _on_project_template_changed(self, name: str) -> None:
        self._refresh_project_footer()
        if self._hydrating_ui or not name or name not in TEMPLATES:
            return
        self.settings.data["caption_template"] = name
        self.settings.save_debounced()

    def _refresh_project_config_summary(self) -> None:
        if not hasattr(self, "highlight_mode_combo"):
            return
        provider_key = str(self.settings.data.get("active_provider") or "gemini")
        provider_cfg = self.settings.provider(provider_key)
        self._project_ai_ready = bool(str(provider_cfg.get("model") or "").strip() and self.settings.api_key(provider_key))
        mode = self.highlight_mode_combo.currentData()
        needs_ai = mode in {"ai", "hybrid"}
        self._project_config_status = ("AI provider configured" if self._project_ai_ready else "AI provider required") if needs_ai else "No AI API required"
        model = str(self.settings.data.get("whisper_model") or DEFAULT_TRANSCRIPTION_MODEL)
        speech = model.replace("-", " ").title() if model in MODELS else "Whisper"
        self._project_config_detail = f"{self._project_config_status} · {speech} transcription"
        if hasattr(self, "project_config_shortcut"):
            self.project_config_shortcut.setToolTip("AI provider settings" if needs_ai else "Transcription settings")
        self._sync_highlight_mode_availability()

    def _open_project_settings(self) -> None:
        needs_ai = self.highlight_mode_combo.currentData() in {"ai", "hybrid"}
        self.open_settings("settings.ai_providers" if needs_ai else "settings.transcription")

    def _persist_project_preferences(self) -> None:
        self._refresh_project_footer()
        if self._hydrating_ui:
            return
        if not hasattr(self, "clip_count") or not hasattr(self, "reframe_combo") or not hasattr(self, "highlight_mode_combo"):
            return
        aspect_ratio, resolution = self._resolved_output_format()
        self.settings.update_project_defaults({
            "clip_count": int(self.clip_count.value()),
            "min_duration": int(self.min_duration.value()),
            "max_duration": int(self.max_duration.value()),
            "aspect_ratio": aspect_ratio,
            "resolution": resolution,
            "reframe_mode": str(self.reframe_combo.currentData() or "auto"),
            "reframe_style": str(self.reframe_style_combo.currentData() or "natural") if hasattr(self, "reframe_style_combo") else "natural",
            "captions": bool(self.captions.isChecked()),
            "highlight_mode": str(self.highlight_mode_combo.currentData() or "smart"),
            "ai_weight_pct": int(self.hybrid_weight_spin.value()),
            "use_youtube_subtitles": bool(self.use_yt_subtitles_check.isChecked()),
        }, debounced=True)

    @staticmethod
    def _aspect_ratio_tile_icon(ratio_key: str, color_hex: str) -> QIcon:
        """Render a crisp, proportional aspect-ratio vector frame inside a shared 26×26 logical box."""
        from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
        from PySide6.QtCore import QRectF
        ratio_w, ratio_h = (int(value) for value in ratio_key.split(":"))
        box = 26.0
        max_dim = 20.0
        scale = max_dim / max(ratio_w, ratio_h)
        w, h = ratio_w * scale, ratio_h * scale
        icon = QIcon()
        for dpr in {1.0, 2.0, 3.0, QApplication.primaryScreen().devicePixelRatio()}:
            pix = QPixmap(int(round(box * dpr)), int(round(box * dpr)))
            pix.setDevicePixelRatio(dpr)
            pix.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pix)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(color_hex), 1.5))
            painter.drawRoundedRect(QRectF((box - w) / 2.0, (box - h) / 2.0, w, h), 2.5, 2.5)
            painter.end()
            icon.addPixmap(pix)
        return icon

    @staticmethod
    def _aspect_ratio_icon(ratio_key: str, color_hex: str) -> QIcon:
        from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
        from PySide6.QtCore import QRectF
        ratio_w, ratio_h = (int(value) for value in ratio_key.split(":"))
        scale = 12 / max(ratio_w, ratio_h)
        w, h = ratio_w * scale, ratio_h * scale
        icon = QIcon()
        for dpr in {1., 2., 3., QApplication.primaryScreen().devicePixelRatio()}:
            pix = QPixmap(QSize(16, 16) * dpr)
            pix.setDevicePixelRatio(dpr)
            pix.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pix)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(color_hex), 1.5))
            painter.drawRoundedRect(QRectF((16 - w) / 2, (16 - h) / 2, w, h), 1.5, 1.5)
            painter.end()
            icon.addPixmap(pix)
        return icon

    _OUTPUT_FORMATS: tuple[tuple[str, str, str, str, bool], ...] = (
        ("1080x1920", "9:16", "Vertical Full HD (9:16) — 1080 × 1920 px", "TikTok, Reels, Shorts", True),
        ("720x1280", "9:16", "Vertical HD (9:16) — 720 × 1280 px", "Smaller exports", False),
        ("1080x1350", "4:5", "Portrait (4:5) — 1080 × 1350 px", "Instagram Feed", False),
        ("1080x1080", "1:1", "Square (1:1) — 1080 × 1080 px", "Instagram, Facebook", False),
        ("1920x1080", "16:9", "Landscape Full HD (16:9) — 1920 × 1080 px", "YouTube, Facebook", False),
    )
    _RESOLUTION_TO_ASPECT: dict[str, str] = {
        res: ratio for res, ratio, _title, _desc, _rec in _OUTPUT_FORMATS
    }
    _ASPECT_DEFAULT_RESOLUTION: dict[str, str] = {
        "9:16": "1080x1920",
        "4:5": "1080x1350",
        "1:1": "1080x1080",
        "16:9": "1920x1080",
    }

    @classmethod
    def _resolve_initial_resolution(cls, resolution: str, aspect_ratio: str) -> str:
        res_clean = resolution.strip()
        if res_clean in cls._RESOLUTION_TO_ASPECT:
            return res_clean
        return cls._ASPECT_DEFAULT_RESOLUTION.get(aspect_ratio.strip(), "1080x1920")

    def _resolved_output_format(self) -> tuple[str, str]:
        """Return validated (aspect_ratio, resolution) derived from the Output Format selector."""
        resolution = str(self.resolution.currentData() or "1080x1920")
        if resolution not in self._RESOLUTION_TO_ASPECT:
            resolution = "1080x1920"
        aspect_ratio = self._RESOLUTION_TO_ASPECT[resolution]
        return aspect_ratio, resolution

    def _populate_resolution_combo(self, selected_resolution: str) -> None:
        t = theme_manager().tokens
        self.resolution.blockSignals(True)
        try:
            self.resolution.clear()
            for idx, (res_value, ratio_key, title, desc, recommended) in enumerate(self._OUTPUT_FORMATS):
                icon = self._aspect_ratio_icon(ratio_key, t["brand_primary"] if recommended else t["text_secondary"])
                closed_label = f"{title} · {desc}"
                self.resolution.addItem(icon, closed_label, res_value)
                set_combo_item_meta(
                    self.resolution,
                    idx,
                    description=desc,
                    recommended=recommended,
                )
            idx = self.resolution.findData(selected_resolution)
            self.resolution.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self.resolution.blockSignals(False)

    def _selected_provider_id(self) -> str:
        if not hasattr(self, "settings_provider"):
            return str(self.settings.data.get("active_provider") or "gemini")
        data = self.settings_provider.currentData()
        if isinstance(data, str) and data in {"gemini", "openai", "custom"}:
            return data
        raw = self.settings_provider.currentText().strip()
        for pid, title, _desc in _PROVIDER_DROPDOWN_SPECS:
            if raw == pid or raw == title:
                return pid
        return str(self.settings.data.get("active_provider") or "gemini")

    def _refresh_provider_combo_icons(self, resolved: str) -> None:
        if not hasattr(self, "settings_provider"):
            return
        for idx_p in range(self.settings_provider.count()):
            pid = str(self.settings_provider.itemData(idx_p) or "")
            if pid:
                self.settings_provider.setItemIcon(idx_p, provider_icon(pid, resolved))
        self.settings_provider.update()

    def _set_provider_feedback(
        self,
        title: str,
        detail: str = "",
        *,
        tone: str = "info",
    ) -> None:
        if not hasattr(self, "provider_feedback"):
            return
        if not title and not detail:
            self.provider_feedback.set_message("", "", tone="info")
            self.provider_feedback.hide()
            return
        self.provider_feedback.set_message(title, detail, tone=tone)  # type: ignore[arg-type]
        self.provider_feedback.show()

    def _saved_provider_form_state(self, name: str) -> dict[str, object]:
        values = self.settings.provider(name)
        default_display = {
            "gemini": "Google Gemini",
            "openai": "OpenAI",
            "custom": "",
        }.get(name, name)
        return {
            "display_name": str(values.get("display_name") or default_display),
            "api_key": self.settings.api_key(name),
            "base_url": str(values.get("base_url") or ""),
            "model": str(values.get("model") or "").strip(),
            "multimodal": bool(self.settings.project_defaults().get("multimodal", False)) if name == "gemini" else False,
        }

    def _capture_provider_form_state(self, name: str) -> dict[str, object]:
        return {
            "display_name": self.provider_name_input.text().strip(),
            "api_key": self.api_key_input.text().strip(),
            "base_url": self.base_url_input.text().strip(),
            "model": self.model_input.currentText().strip(),
            "multimodal": bool(self.multimodal_check.isChecked()) if (name == "gemini" and hasattr(self, "multimodal_check")) else False,
        }

    def _set_provider_busy_state(self, busy: bool) -> None:
        for attr in (
            "test_provider_btn", "refresh_models_btn", "settings_provider",
            "provider_name_input", "api_key_input", "base_url_input", "model_input",
            "multimodal_check",
        ):
            widget = getattr(self, attr, None)
            if widget is not None:
                widget.setEnabled(not busy)
        if hasattr(self, "provider_spinner"):
            self.provider_spinner.setVisible(busy)

    def _populate_model_combo(self, saved_model: str, cached_models: list[str]) -> None:
        """Populate model_input cleanly without firing spurious signals or losing manual/saved model IDs."""
        items: list[str] = []
        cleaned_saved = saved_model.strip()
        if cleaned_saved:
            items.append(cleaned_saved)
        for item in cached_models:
            text = str(item).strip()
            if text and text not in items:
                items.append(text)
        with QSignalBlocker(self.model_input):
            self.model_input.clear()
            if items:
                self.model_input.addItems(items)
            self.model_input.setEditText(cleaned_saved)
        if (completer := self.model_input.completer()) is not None:
            completer.setModel(self.model_input.model())

    def load_provider_form(self, name: str, *, save_current_draft: bool = True) -> None:
        if save_current_draft and self._active_form_provider and self._active_form_provider != name:
            if not self._loading_provider_form and not self._hydrating_ui:
                prev = self._active_form_provider
                draft = self._capture_provider_form_state(prev)
                if draft != self._saved_provider_form_state(prev):
                    self._provider_drafts[prev] = draft
                else:
                    self._provider_drafts.pop(prev, None)

        self._loading_provider_form = True
        try:
            saved = self._saved_provider_form_state(name)
            source = self._provider_drafts.get(name, saved)
            is_custom = name == "custom"
            is_gemini = name == "gemini"

            with QSignalBlocker(self.provider_name_input):
                self.provider_name_input.setText(str(source.get("display_name") if is_custom else saved["display_name"]))
                self.provider_name_input.setReadOnly(not is_custom)
            with QSignalBlocker(self.api_key_input):
                self.api_key_input.setText(str(source.get("api_key") or ""))
            with QSignalBlocker(self.base_url_input):
                self.base_url_input.setText(str(source.get("base_url") or ""))

            cached_models = list(self.settings.provider(name).get("cached_models") or [])
            self._populate_model_combo(str(source.get("model") or ""), cached_models)

            if hasattr(self, "_provider_form"):
                self._provider_form.setRowVisible(self.provider_name_input, is_custom)
                self._provider_form.setRowVisible(self.base_url_input, is_custom)
            self.provider_name_input.setVisible(is_custom)
            self.base_url_input.setVisible(is_custom)

            if hasattr(self, "multimodal_check"):
                if hasattr(self, "_provider_form"):
                    self._provider_form.setRowVisible(self.multimodal_check, is_gemini)
                self.multimodal_check.setVisible(is_gemini)
                with QSignalBlocker(self.multimodal_check):
                    self.multimodal_check.setChecked(is_gemini and bool(source.get("multimodal", False)))

            self._active_form_provider = name
        finally:
            self._loading_provider_form = False
        self._sync_ai_providers_dirty()

    def _on_settings_model_committed(self) -> None:
        if self._hydrating_ui or self._loading_provider_form:
            return
        self._sync_ai_providers_dirty()

    def save_provider(self) -> bool:
        name = self._selected_provider_id()
        current_state = self._capture_provider_form_state(name)
        to_persist = dict(self._provider_drafts)
        to_persist[name] = current_state

        try:
            for pid, state in to_persist.items():
                existing = self.settings.provider(pid)
                base_url = str(state.get("base_url") or "").strip() if pid == "custom" else str(existing.get("base_url") or "")
                display_name = str(state.get("display_name") or "").strip() if pid == "custom" else str(existing.get("display_name") or pid)
                if pid == "custom" and not display_name:
                    display_name = "Custom Provider"
                model = str(state.get("model") or "").strip()
                api_key = str(state.get("api_key") or "").strip()
                self.settings.set_provider(
                    pid,
                    base_url=base_url,
                    model=model,
                    display_name=display_name,
                    set_active=(pid == name),
                    persist=False,
                )
                if api_key != self.settings.api_key(pid) and not set(api_key) <= {"•", "*"}:
                    self.settings.set_api_key(pid, api_key)
                if pid == "gemini" and "multimodal" in state:
                    self.settings.update_project_defaults({"multimodal": bool(state["multimodal"])}, debounced=False)
            if name != "gemini" and hasattr(self, "multimodal_check"):
                self.settings.update_project_defaults({"multimodal": False}, debounced=False)
            self.settings.save()
        except Exception as error:
            self._set_provider_feedback(
                "Could not save provider settings",
                redact(str(error), self.api_key_input.text().strip()),
                tone="danger",
            )
            return False

        self._provider_drafts.clear()
        self._sync_ai_providers_dirty()
        self._refresh_project_config_summary()
        display_label = dict((pid, title) for pid, title, _ in _PROVIDER_DROPDOWN_SPECS).get(name, name)
        model = str(current_state.get("model") or "")
        if model:
            self._set_provider_feedback(
                f"Saved {display_label} configuration ({model}).",
                tone="success",
            )
        else:
            self._set_provider_feedback(
                f"Saved {display_label} credentials.",
                "Select or enter a model ID before running AI analysis.",
                tone="info",
            )
        return True

    def _form_provider(self) -> AIProvider:
        pid = self._selected_provider_id()
        return AIProvider(
            pid,
            self.api_key_input.text().strip(),
            self.base_url_input.text().strip(),
            self.model_input.currentText().strip(),
            cancel_event=self.utility_cancel,
        )

    def test_provider(self) -> None:
        if self.utility_threads:
            return
        provider = self._form_provider()
        if not provider.api_key.strip():
            self._set_provider_feedback("Enter an API key before testing the connection.", tone="warning")
            return
        if provider.kind == "custom" and not provider.base_url.strip():
            self._set_provider_feedback("Enter an API endpoint for the custom provider.", tone="warning")
            return
        if not provider.model.strip():
            self._set_provider_feedback("Select or enter a model ID before testing the connection.", tone="warning")
            return
        self._set_provider_feedback("Testing connection…", tone="info")
        self._run_utility(
            provider,
            provider.test,
            lambda result: self._set_provider_feedback(f"Connected: {result}", tone="success"),
        )

    def load_models(self) -> None:
        if self.utility_threads:
            return
        target_provider = self._selected_provider_id()
        typed_before = self.model_input.currentText().strip()
        provider = self._form_provider()
        if not provider.api_key.strip():
            self._set_provider_feedback("Enter an API key before refreshing models.", tone="warning")
            return
        if provider.kind == "custom" and not provider.base_url.strip():
            self._set_provider_feedback("Enter an API endpoint before refreshing models.", tone="warning")
            return
        self._model_load_seq += 1
        req_seq = self._model_load_seq
        display_label = dict((pid, title) for pid, title, _ in _PROVIDER_DROPDOWN_SPECS).get(target_provider, target_provider)
        self._set_provider_feedback(f"Refreshing models for {display_label}…", tone="info")

        def done(models: object) -> None:
            if req_seq != self._model_load_seq:
                return
            values = [str(m).strip() for m in list(models) if str(m).strip()]  # type: ignore[arg-type]
            self.settings.set_cached_models(target_provider, values, persist=True)
            if self._selected_provider_id() != target_provider:
                self._set_provider_feedback(f"Refreshed {len(values)} models for {display_label}.", tone="success")
                return
            saved_model = str(self.settings.provider(target_provider).get("model") or "").strip()
            live_text = self.model_input.currentText().strip()
            preserved = live_text or typed_before or saved_model
            self._populate_model_combo(preserved, values)
            if preserved:
                self._set_provider_feedback(
                    f"Loaded {len(values)} models — kept {preserved}.",
                    tone="success",
                )
            elif values:
                self._set_provider_feedback(
                    f"Loaded {len(values)} models. Select a model and click Save Changes.",
                    tone="success",
                )
            else:
                self._set_provider_feedback("No models returned by this endpoint.", tone="warning")

        self._run_utility(provider, provider.list_models, done)

    def _speech_settings_page(self) -> QWidget:
        outer, layout = self._page("Transcription", "Configure local models, cloud engines, language preferences, and acceleration")
        self.speech_settings = SpeechSettingsView(
            self.settings,
            self._sync_speech_defaults,
            self._start_speech_task,
            defer_probes=True,
        )
        self.speech_settings.manage_cache_btn.clicked.connect(
            lambda: self.settings_dialog.select_category("settings.storage"))
        if sys.platform == "win32":
            self.speech_settings.probe_finished.connect(self._finish_close)
        layout.addWidget(self.speech_settings)
        layout.addStretch()
        return outer

    def _sync_speech_defaults(self) -> None:
        self._refresh_project_config_summary()

    def _start_speech_task(self, function: Callable[[], object], done: Callable[[object], None]) -> bool:
        if self.worker_thread or self.utility_threads or self.storage_view.cleaning:
            self.speech_settings.status.setText("Wait for the current task to finish.")
            return False

        def action() -> object:
            try:
                return function()
            except Exception as error:
                raise ProviderError(redact(str(error))) from None

        self.speech_utility_active = True
        self.speech_settings.setEnabled(False)
        self._refresh_project_footer()
        self._update_retry_button()
        self._run_utility(None, action, done)
        return True

    def _run_utility(self, provider: AIProvider | None, function: Callable[[], object],
                     done: Callable[[object], None]) -> None:
        if self.utility_threads:
            return
        if not self.speech_utility_active:
            self._set_provider_busy_state(True)
        self.utility_done = done
        self.utility_cancel.clear()
        thread = FunctionThread(function, self); self.utility_threads.append(thread)
        if provider:
            provider.notify = thread.warning.emit
        thread.succeeded.connect(self._utility_succeeded)
        thread.failed.connect(self._utility_failed)
        thread.warning.connect(self._utility_warning)
        thread.finished.connect(self._utility_finished)
        thread.start()

    @Slot(str)
    def _provider_warning(self, message: str) -> None:
        self._log("WARNING", message)
        if not self.pipeline.manager.cancel_event.is_set():
            self.active_job_card.set_retry_status(message)

    @Slot(str)
    def _utility_warning(self, message: str) -> None:
        clean = redact(message, self.api_key_input.text().strip()) if hasattr(self, "api_key_input") else message
        self.live_logs.add_entry("WARNING", clean)
        if not self.closing:
            self._set_provider_feedback(clean.rpartition("\n")[2], tone="warning")

    @Slot(object)
    def _utility_succeeded(self, result: object) -> None:
        if self.utility_done and not self.closing:
            self.utility_done(result)
            operation = "Speech-to-Text operation" if self.speech_utility_active else "AI provider operation"
            self.live_logs.add_entry("SUCCESS", f"{operation} completed.")
            LOG.log(SUCCESS, "%s completed", operation)

    @Slot(str)
    def _utility_failed(self, message: str) -> None:
        secret = self.api_key_input.text().strip() if hasattr(self, "api_key_input") else ""
        safe_msg = redact(message, secret)
        self.live_logs.add_entry("ERROR", safe_msg)
        operation = "Speech-to-Text operation" if self.speech_utility_active else "AI provider operation"
        LOG.error("%s failed\n%s", operation, safe_msg)
        if self.speech_utility_active:
            self.speech_settings.status.setText(safe_msg)
            return
        if not self.closing:
            summary = safe_msg.partition("\n")[0]
            self._set_provider_feedback(summary, "See Processing Queue for full logs.", tone="danger")

    def _utility_finished(self) -> None:
        thread = self.sender()
        self.utility_threads.remove(thread)
        thread.deleteLater()
        self.utility_done = None
        self._set_provider_busy_state(False)
        if self.speech_utility_active:
            self.speech_utility_active = False
            self.speech_settings.setEnabled(True)
            self._refresh_project_footer()
            self._update_retry_button()
        self._finish_close()

    def _finish_close(self) -> None:
        if self.closing and not self._background_jobs_active():
            self.close()

    def _background_jobs_active(self) -> bool:
        return bool(
            self.worker_thread or self.utility_threads or self.caption_library.busy
            or (self._metadata_translate_thread is not None and self._metadata_translate_thread.isRunning())
            or (self.manual_clipping and self.manual_clipping.busy)
            or self.youtube_preview.busy or self.local_preview.busy or self.storage_view.thread or self.dependency_view.busy
            or self.youtube_auth_card.busy
            or (sys.platform == "win32" and self.speech_settings.probe_running)
        )

    @staticmethod
    def _connect_dirty_signal(widget: object, slot: Callable[..., None]) -> None:
        if widget is None:
            return
        if isinstance(widget, QLineEdit):
            widget.textChanged.connect(slot)
        elif isinstance(widget, QComboBox):
            if widget.isEditable():
                widget.currentTextChanged.connect(slot)
            else:
                widget.currentIndexChanged.connect(slot)
        elif isinstance(widget, QCheckBox):
            widget.toggled.connect(slot)
        elif isinstance(widget, (QSpinBox, QDoubleSpinBox, QSlider)):
            widget.valueChanged.connect(slot)
        elif isinstance(widget, QTextEdit):
            widget.textChanged.connect(slot)
        elif isinstance(widget, QPushButton):
            widget.clicked.connect(slot)
        else:
            raise TypeError(f"Unsupported settings widget type for dirty tracking: {type(widget).__name__}")

    def _wire_settings_dirty_tracking(self) -> None:
        if self._settings_dirty_wired:
            return
        self._settings_dirty_wired = True

        for widget in (
            getattr(self, "output_input", None),
            getattr(self, "hardware_check", None),
            getattr(self, "general_cache_check", None),
        ):
            self._connect_dirty_signal(widget, self._sync_general_dirty)

        for widget in (
            getattr(self, "provider_name_input", None),
            getattr(self, "api_key_input", None),
            getattr(self, "base_url_input", None),
            getattr(self, "model_input", None),
            getattr(self, "multimodal_check", None),
        ):
            self._connect_dirty_signal(widget, self._sync_ai_providers_dirty)

        if hasattr(self, "performance_view"):
            for btn in self.performance_view.profile_buttons.values():
                self._connect_dirty_signal(btn, self._sync_performance_dirty)

        if hasattr(self, "speech_settings"):
            sv = self.speech_settings
            for widget in (
                sv.language,
                sv.srt,
                sv.engine,
                sv.model,
                sv.device,
                sv.compute,
                sv.batch,
                sv.fallback,
                sv.vad,
                sv.words,
                sv.model_path,
                sv.exe_path,
            ):
                self._connect_dirty_signal(widget, self._sync_transcription_dirty)
            for btn in sv.profile_buttons.values():
                self._connect_dirty_signal(btn, self._sync_transcription_dirty)

    def _sync_general_dirty(self, *_args: object) -> None:
        if self._hydrating_ui or not hasattr(self, "settings_dialog"):
            return
        dirty = (
            self.output_input.text().strip() != str(self.settings.data.get("output_dir") or "")
            or bool(self.hardware_check.isChecked()) != bool(self.settings.data.get("hardware_encoding", True))
            or self.youtube_auth_card.preference() != self.settings.youtube_auth()
            or (
                hasattr(self, "general_cache_check")
                and bool(self.general_cache_check.isChecked()) != bool(self.settings.cache_enabled())
            )
        )
        self.settings_dialog.set_category_dirty("settings.general", dirty)

    def _sync_ai_providers_dirty(self, *_args: object) -> None:
        if self._hydrating_ui or self._loading_provider_form or not hasattr(self, "settings_dialog"):
            return
        pid = self._selected_provider_id()
        active_changed = pid != str(self.settings.data.get("active_provider") or "gemini")
        current_dirty = self._capture_provider_form_state(pid) != self._saved_provider_form_state(pid)
        drafts_dirty = any(
            state != self._saved_provider_form_state(draft_pid)
            for draft_pid, state in self._provider_drafts.items()
        )
        self.settings_dialog.set_category_dirty("settings.ai_providers", active_changed or current_dirty or drafts_dirty)

    def _sync_performance_dirty(self, *_args: object) -> None:
        if self._hydrating_ui or not hasattr(self, "settings_dialog") or not hasattr(self, "performance_view"):
            return
        dirty = self.performance_view.selected_profile() != self.settings.performance().profile
        self.settings_dialog.set_category_dirty("settings.performance", dirty)

    def _sync_transcription_dirty(self, *_args: object) -> None:
        if self._hydrating_ui or not hasattr(self, "settings_dialog") or not hasattr(self, "speech_settings"):
            return
        sv = self.speech_settings
        if getattr(sv, "_hydrating", False):
            return
        saved = self.settings.speech()
        saved_dev = str(self.settings.data.get("whisper_device") or "auto")
        if sys.platform == "darwin" and saved_dev == "cuda":
            saved_dev = "auto"
        dirty = (
            sv.language.text().strip().lower() != str(saved.language or "").strip().lower()
            or bool(sv.srt.isChecked()) != bool(saved.export_srt)
            or str(sv.engine.currentData() or "auto") != str(saved.engine)
            or sv.model.currentText() != str(self.settings.data.get("whisper_model") or "")
            or sv.device.currentText() != saved_dev
            or sv.compute.currentText() != str(saved.compute_type)
            or int(sv.batch.value()) != int(saved.batch_size)
            or bool(sv.fallback.isChecked()) != bool(saved.cpu_fallback)
            or bool(sv.vad.isChecked()) != bool(saved.vad)
            or bool(sv.words.isChecked()) != bool(saved.word_timestamps)
            or sv.model_path.text().strip() != str(saved.model_directory or "").strip()
            or sv.exe_path.text().strip() != str(saved.executable or "").strip()
        )
        self.settings_dialog.set_category_dirty("settings.transcription", dirty)

    def _reload_settings_from_store(self) -> None:
        self._hydrating_ui = True
        self._provider_drafts.clear()
        try:
            active_id = str(self.settings.data.get("active_provider") or "gemini")
            self.settings_provider.setCurrentText(active_id)
            self.load_provider_form(active_id, save_current_draft=False)
            self._set_provider_feedback("", tone="info")
            self.output_input.setText(self.settings.data.get("output_dir", ""))
            self.hardware_check.setChecked(bool(self.settings.data.get("hardware_encoding", True)))
            self.youtube_auth_card.load(self.settings.youtube_auth())
            if hasattr(self, "general_cache_check"):
                self.general_cache_check.setChecked(bool(self.settings.cache_enabled()))
            if hasattr(self, "general_status"):
                self.general_status.setText("")
            if hasattr(self, "performance_view"):
                self.performance_view.set_profile(self.settings.performance().profile)
            if hasattr(self, "speech_settings"):
                self.speech_settings.reload_settings()
        finally:
            self._hydrating_ui = False

    def _discard_unsaved_settings(self) -> None:
        self._reload_settings_from_store()
        self.settings_dialog.mark_all_clean()

    def save_local_settings(self) -> None:
        self.settings.data["output_dir"] = self.output_input.text().strip()
        self.settings.data["hardware_encoding"] = self.hardware_check.isChecked()
        self.settings.set_youtube_auth(self.youtube_auth_card.preference())
        if hasattr(self, "general_cache_check"):
            cache_on = self.general_cache_check.isChecked()
            self.settings.set_cache_enabled(cache_on, debounced=False)
            if hasattr(self, "storage_view"):
                self.storage_view.set_cache_reuse(cache_on)
        self.settings.save()
        if hasattr(self, "general_status"):
            self.general_status.setText("General settings saved.")
        if hasattr(self, "settings_dialog"):
            self.settings_dialog.set_category_dirty("settings.general", False)

    def reset_all_settings(self) -> None:
        answer = QMessageBox.question(
            self, "Reset application settings",
            "Reset all non-credential application preferences to their default values?\n\n"
            f"Saved API keys in {credential_store_name()} and existing projects/clips will be preserved.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.settings.reset_to_defaults(clear_credentials=False)
        self._hydrating_ui = True
        self._provider_drafts.clear()
        try:
            self.settings_provider.setCurrentText(self.settings.data["active_provider"])
            self.load_provider_form(self._selected_provider_id(), save_current_draft=False)
            self.output_input.setText(self.settings.data.get("output_dir", ""))
            self.hardware_check.setChecked(bool(self.settings.data.get("hardware_encoding", True)))
            self.youtube_auth_card.load(self.settings.youtube_auth())
            self.speech_settings.reload_settings()
            self._sync_speech_defaults()
            if hasattr(self, "general_cache_check"):
                self.general_cache_check.setChecked(self.settings.cache_enabled())
            if hasattr(self, "storage_view"):
                self.storage_view.set_cache_reuse(self.settings.cache_enabled())
            if hasattr(self, "sidebar"):
                self.sidebar.set_collapsed(False, emit_signal=False)
                self.sidebar.set_settings_expanded(False, emit_signal=False)
            if hasattr(self, "sidebar_compact_check"):
                self.sidebar_compact_check.setChecked(False)
            appearance = str(self.settings.data.get("appearance") or "light")
            for mode_id, btn in self.appearance_buttons.items():
                with QSignalBlocker(btn):
                    btn.setChecked(mode_id == appearance)
            if hasattr(self, "performance_view"):
                self.performance_view.set_profile(self.settings.performance().profile)
            self._theme.apply(appearance)
            if hasattr(self, "clip_detail"):
                self.clip_detail.set_audio_preferences(80, False)
            if hasattr(self, "caption_library"):
                self.caption_library.set_timing_preferences(*self.settings.caption_timing())
            self.set_project_caption_positioning(*self.settings.caption_positioning())
        finally:
            self._hydrating_ui = False
        if hasattr(self, "settings_dialog"):
            self.settings_dialog.mark_all_clean()
        if hasattr(self, "general_status"):
            self.general_status.setText("Settings reset to defaults.")
        self._set_provider_feedback("Settings reset to defaults.", tone="info")

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self.closing:
            if self.manual_clipping is not None and not self.manual_clipping.confirm_discard():
                event.ignore()
                return
            self.closing = True
            self.publishing.create.stop_metrics.set()
            if hasattr(self.publishing.service, "shutdown"):
                self.publishing.service.shutdown()
            self.settings.update_ui_state({
                "window_width": int(self.width()),
                "window_height": int(self.height()),
                "window_maximized": bool(self.isMaximized()),
                "player_volume": int(self.clip_detail.volume_slider.value()) if hasattr(self, "clip_detail") else 80,
                "player_muted": bool(self.clip_detail.audio_output.isMuted()) if hasattr(self, "clip_detail") else False,
                "sidebar_collapsed": bool(self.sidebar.collapsed) if hasattr(self, "sidebar") else False,
                "settings_expanded": bool(self.sidebar.settings_expanded) if hasattr(self, "sidebar") else False,
            }, debounced=False)
            self.settings.flush()
            if self.manual_clipping is not None:
                self.manual_clipping.release_media()
            if hasattr(self, "clip_detail"):
                self.clip_detail.release_media()
            else:
                self.player.stop()
            self.caption_library.stop()
            if hasattr(self, "settings_dialog") and self.settings_dialog.isVisible():
                self.settings_dialog.close()
            if hasattr(self, "thumb_runner"):
                self.thumb_runner.shutdown()
            if hasattr(self, "dependency_view") and self.dependency_view.busy:
                self.dependency_view.request_cancel()
            if self._deps_check_thread is not None and self._deps_check_thread.isRunning():
                self._deps_check_thread.wait(1000)
            if self._metadata_translate_thread is not None and self._metadata_translate_thread.isRunning():
                self._metadata_translate_thread.wait(500)
            self.youtube_auth_card.cancel()
            self.youtube_preview.cancel()
            self.local_preview.cancel()
            if self.worker:
                self.cancel_processing(force=True)
            else:
                self.pipeline.manager.cancel(background=True)
            self.utility_cancel.set()
        if self._background_jobs_active():
            self.setEnabled(False)
            self.setWindowTitle("AutoClip Studio — Shutting down…")
            event.ignore()
            return
        self.pipeline.monitor.shutdown()
        event.accept()


def run(
    *,
    app: QApplication | None = None,
    splash: object | None = None,
    stage_cb: Callable[[str, float], None] | None = None,
    on_window_ready: Callable[[MainWindow], None] | None = None,
    open_dependencies: bool = False,
) -> int:
    from .ui.splash import (
        StartupSplashScreen,
        notify_native_launcher_status,
        signal_native_launcher_ready,
        splash_message_for_progress,
    )

    if app is None:
        from .app_identity import configure_qt_identity, set_windows_app_id

        set_windows_app_id()
        app = QApplication(sys.argv)
        configure_qt_identity(app)

    install_global_wheel_protection(app)
    has_native_splash = bool(os.environ.get("AUTOCLIP_SPLASH_EVENT") or os.environ.get("AUTOCLIP_SPLASH_READY_FILE"))
    if splash is None and not has_native_splash:
        splash = StartupSplashScreen()
        splash.show()
        app.processEvents()

    def _report(status: str, pct: float) -> None:
        LOG.info("Startup milestone (%.0f%%): %s", max(0.0, min(1.0, float(pct))) * 100.0, status)
        if stage_cb is not None:
            stage_cb(status, pct)
        elif isinstance(splash, StartupSplashScreen):
            splash.set_progress(status, pct)
            app.processEvents()
        if has_native_splash:
            _, playful = splash_message_for_progress(pct)
            notify_native_launcher_status(playful, pct)
            if sys.platform == "darwin":
                app.processEvents()

    try:
        window = MainWindow(on_startup_stage=_report)
        if on_window_ready is not None:
            on_window_ready(window)
        _report("Ready to create.", 1.0)
        window.show()
        app.processEvents()
        # Warm up deferred hardware detection and check missing dependencies quietly after first frame appears
        from PySide6.QtCore import QTimer
        QTimer.singleShot(250, window._check_missing_dependencies_async)
        QTimer.singleShot(350, window.speech_settings.ensure_loaded)
        if open_dependencies:
            QTimer.singleShot(100, lambda: window.open_settings("settings.dependencies"))
        if has_native_splash:
            signal_native_launcher_ready()
        if isinstance(splash, StartupSplashScreen):
            splash.finish_with(window)
        return app.exec()
    except Exception as error:
        log_error("Application startup failed", error)
        if has_native_splash:
            signal_native_launcher_ready()
        if splash is None or not isinstance(splash, StartupSplashScreen):
            splash = StartupSplashScreen()
        splash.show_error(str(error), Path(APP_ROOT) if not LOG_DIR else LOG_DIR / "autoclip.log")
        splash.show()
        app.exec()
        return 1
