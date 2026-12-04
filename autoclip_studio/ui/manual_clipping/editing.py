"""Editing Setup stores options locally, connects Phase 2 subtitle settings, and summarizes output."""
from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from ...manual_ai_director import (
    DIRECTOR_MODES,
    DIRECTOR_MODE_LABELS,
    estimate_director_request,
    permissions_from_project,
    budget_from_project,
)
from ...manual_assets import AssetLibrary
from ...manual_editing_plan import (
    EDITING_PRESET_CATALOG,
    INTENSITY_PRESETS,
    ManualEditingPlan,
    TRANSITION_REGISTRY,
)
from ...manual_export import LOSSLESS, validate_export
from ...manual_project import EDITING_PRESETS, EditingSettings, ManualProject, timestamp
from ...manual_speakers import inspect_diarization_backend
from ...manual_subtitle_renderer import PRESET_SPECS, available_subtitle_fonts
from ...manual_subtitles import (
    CAPTION_DENSITIES,
    SPEAKER_ID_MODES,
    SUBTITLE_ANIMATIONS,
    SUBTITLE_DELIVERY_MODES,
    SUBTITLE_MODES,
    SUBTITLE_PRESETS,
    normalize_hex_color,
)
from ...speech_engine import MODELS, SpeechSettings, find_executable, find_model
from ..components import make_button
from ..dropdown import configure_rich_combo
from ..style import FlowLayout, configure_form_layout, configure_input, protect_from_wheel
from ..theme import SPACING, SectionCard
from ..vector_text import VectorItemDelegate, VectorLabel

_LANGUAGES: tuple[tuple[str, str], ...] = (
    ("Auto Detect", "auto"),
    ("Indonesian (Bahasa Indonesia)", "id"),
    ("English", "en"),
    ("Malay", "ms"),
    ("Japanese", "ja"),
    ("Korean", "ko"),
    ("Spanish", "es"),
    ("French", "fr"),
    ("German", "de"),
)

_DELIVERY_LABELS: dict[str, str] = {
    "burn_in": "Burn into video (Precise H.264)",
    "external_srt": "External SRT file (compatible with Lossless)",
    "external_ass": "External ASS file (compatible with Lossless)",
    "burn_in_and_files": "Burn-in + External SRT & ASS",
}

_MODE_LABELS: dict[str, str] = {
    "standard": "Standard Subtitles",
    "gaming": "Gaming Subtitles",
    "manual": "Manual Subtitle Review",
}

_SPEAKER_MODE_LABELS: dict[str, str] = {
    "off": "Off (Single / Neutral)",
    "manual": "Manual Speaker Assignment",
    "tracks": "Multi-Track Isolated Voices",
    "auto": "Auto Diarization (Optional)",
}


class EditingSetup(QWidget):
    back_requested = Signal()
    subtitle_review_requested = Signal(bool)  # True = auto-start generation if empty
    editing_review_requested = Signal()
    director_run_requested = Signal()
    preview_audio_track_requested = Signal(int)
    export_requested = Signal()

    def __init__(self, project: ManualProject, *, default_whisper_model: str = "large-v2", settings_provider=None) -> None:
        super().__init__()
        self.project = project
        self._default_whisper_model = default_whisper_model
        self._settings_provider = settings_provider
        settings = project.editing
        sub = settings.subtitles

        root = QVBoxLayout(self)
        root.setContentsMargins(0, SPACING["ms"], 0, 0)
        root.setSpacing(SPACING["ms"])
        header = QHBoxLayout()
        back = make_button("Back to Selection")
        back.clicked.connect(self.back_requested)
        header.addWidget(back)
        header.addWidget(VectorLabel("Editing Setup", objectName="sectionTitle"), 1)
        root.addLayout(header)

        self.scroll = QScrollArea()
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidgetResizable(True)
        content = QWidget()
        self.cards = QVBoxLayout(content)
        self.cards.setContentsMargins(0, 0, SPACING["sm"], SPACING["ms"])
        self.cards.setSpacing(SPACING["ms"])
        self.scroll.setWidget(content)
        root.addWidget(self.scroll, 1)

        # 1. Project summary card
        summary = SectionCard("Project summary", vector_text=True)
        self.summary = VectorLabel(wordWrap=True)
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        summary.body_layout().addWidget(self.summary)
        summary.body_layout().addWidget(VectorLabel("Clip output order", objectName="muted"))
        self.order = QListWidget()
        self.order.setItemDelegate(VectorItemDelegate(self.order))
        self.order.setAccessibleName("Clip output order")
        self.order.setMaximumHeight(96)
        self.order.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.order.setTextElideMode(Qt.TextElideMode.ElideRight)
        summary.body_layout().addWidget(self.order)
        self.cards.addWidget(summary)

        # 2. Workflow Preset & Output Mode card
        preset_form = self._form("Workflow & output mode")
        self.preset_combo = configure_rich_combo(QComboBox())
        for name in EDITING_PRESETS:
            self.preset_combo.addItem(name, name)
        self.preset_combo.setCurrentIndex(max(0, self.preset_combo.findData(settings.preset)))
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        preset_form.addRow("Editing preset", configure_input(self.preset_combo))

        self.output_mode = self._choice(preset_form, "Output", settings.export, "mode", {
            "Combine all selected clips": "combined",
            "Export clips individually": "individual",
            "Export both versions": "both",
        })

        # 3. Automatic Subtitles card (Phase 2)
        sub_card = SectionCard("Automatic Subtitles & Expressive Captions", vector_text=True)
        sub_layout = sub_card.body_layout()
        self.subtitles_enabled = QCheckBox("Enable Automatic Subtitles (selected ranges only)")
        self.subtitles_enabled.setChecked(sub.enabled)
        self.subtitles_enabled.toggled.connect(self._on_subtitles_toggled)
        sub_layout.addWidget(self.subtitles_enabled)

        self.subtitle_panel = QWidget()
        sub_panel_layout = QVBoxLayout(self.subtitle_panel)
        sub_panel_layout.setContentsMargins(0, SPACING["xs"], 0, 0)
        sub_panel_layout.setSpacing(SPACING["sm"])

        sub_form = configure_form_layout(QFormLayout(), vertical_spacing=SPACING["sm"])
        sub_panel_layout.addLayout(sub_form)

        self.subtitle_mode = self._choice(
            sub_form, "Subtitle mode", sub, "mode",
            {_MODE_LABELS[k]: k for k in SUBTITLE_MODES},
        )
        self.subtitle_preset = configure_rich_combo(QComboBox())
        for name in SUBTITLE_PRESETS:
            self.subtitle_preset.addItem(name, name)
        self.subtitle_preset.setCurrentIndex(max(0, self.subtitle_preset.findData(sub.style)))
        self.subtitle_preset.currentIndexChanged.connect(self._on_subtitle_preset_changed)
        sub_form.addRow("Subtitle preset", configure_input(self.subtitle_preset))

        self.preset_desc = VectorLabel("", objectName="muted", wordWrap=True)
        sub_form.addRow("", self.preset_desc)

        self.language_combo = self._choice(
            sub_form, "Transcription language", sub, "language",
            dict(_LANGUAGES),
        )

        self.model_combo = configure_rich_combo(QComboBox())
        self._populate_model_combo()
        self.model_combo.currentIndexChanged.connect(self._on_model_changed)
        sub_form.addRow("Transcription model", configure_input(self.model_combo))

        # Audio track picker + preview track button
        track_row = QHBoxLayout()
        track_row.setSpacing(SPACING["xs"])
        self.audio_track_combo = configure_rich_combo(QComboBox())
        self.audio_track_combo.currentIndexChanged.connect(self._on_audio_track_changed)
        track_row.addWidget(configure_input(self.audio_track_combo), 1)
        self.preview_track_btn = make_button("Preview Track", tooltip="Preview the selected transcription audio track")
        self.preview_track_btn.clicked.connect(self._on_preview_track)
        track_row.addWidget(self.preview_track_btn)
        sub_form.addRow("Transcription audio track", track_row)
        sub_form.addRow("", VectorLabel(
            "Transcription input track is separate from exported video audio.",
            objectName="muted", wordWrap=True,
        ))

        self.speaker_mode_combo = configure_rich_combo(QComboBox())
        for key in SPEAKER_ID_MODES:
            self.speaker_mode_combo.addItem(_SPEAKER_MODE_LABELS[key], key)
        self.speaker_mode_combo.setCurrentIndex(max(0, self.speaker_mode_combo.findData(sub.speaker_id_mode)))
        self.speaker_mode_combo.currentIndexChanged.connect(self._on_speaker_mode_changed)
        sub_form.addRow("Speaker identification", configure_input(self.speaker_mode_combo))

        self.speaker_status_label = VectorLabel("", objectName="muted", wordWrap=True)
        sub_form.addRow("", self.speaker_status_label)

        self.multi_track_container = QWidget()
        self.multi_track_layout = QVBoxLayout(self.multi_track_container)
        self.multi_track_layout.setContentsMargins(0, 0, 0, 0)
        self.multi_track_layout.setSpacing(4)
        self._track_checkboxes: list[tuple[int, QCheckBox]] = []
        sub_form.addRow("Isolated voice tracks", self.multi_track_container)
        self._multi_track_row_label = sub_form.labelForField(self.multi_track_container)

        self.density_combo = self._choice(sub_form, "Caption density", sub, "density", CAPTION_DENSITIES)
        self.animation_combo = self._choice(sub_form, "Animation preset", sub, "animation", SUBTITLE_ANIMATIONS)
        self.delivery_combo = self._choice(
            sub_form, "Subtitle delivery", sub, "delivery",
            {_DELIVERY_LABELS[k]: k for k in SUBTITLE_DELIVERY_MODES},
        )

        quick_toggles = QWidget()
        toggle_flow = FlowLayout(quick_toggles, spacing=SPACING["sm"])
        toggle_flow.setContentsMargins(0, 0, 0, 0)
        self.speaker_colors_cb = QCheckBox("Speaker-specific colors")
        self.speaker_colors_cb.setChecked(sub.speaker_colors)
        self.speaker_colors_cb.toggled.connect(lambda v: self._set_sub_attr("speaker_colors", v))
        self.dynamic_pos_cb = QCheckBox("Multi-speaker lanes")
        self.dynamic_pos_cb.setChecked(sub.dynamic_position)
        self.dynamic_pos_cb.toggled.connect(lambda v: self._set_sub_attr("dynamic_position", v))
        self.word_emphasis_cb = QCheckBox("Word emphasis")
        self.word_emphasis_cb.setChecked(sub.word_emphasis)
        self.word_emphasis_cb.toggled.connect(lambda v: self._set_sub_attr("word_emphasis", v))
        for cb in (self.speaker_colors_cb, self.dynamic_pos_cb, self.word_emphasis_cb):
            toggle_flow.addWidget(cb)
        sub_panel_layout.addWidget(quick_toggles)

        # Collapsible Appearance & Advanced group
        self.advanced_toggle = make_button("Show Appearance & Advanced Options")
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.toggled.connect(self._toggle_advanced)
        sub_panel_layout.addWidget(self.advanced_toggle, alignment=Qt.AlignmentFlag.AlignLeft)

        self.advanced_panel = QWidget()
        self.advanced_panel.setVisible(False)
        adv_form = configure_form_layout(QFormLayout(self.advanced_panel), vertical_spacing=SPACING["xs"])

        self.font_combo = configure_rich_combo(QComboBox())
        self.font_combo.addItem("Preset Default", "")
        for fam in available_subtitle_fonts():
            self.font_combo.addItem(fam, fam)
        self.font_combo.setCurrentIndex(max(0, self.font_combo.findData(sub.font_family)))
        self.font_combo.currentIndexChanged.connect(lambda: self._set_sub_attr("font_family", self.font_combo.currentData() or ""))
        adv_form.addRow("Subtitle font", configure_input(self.font_combo))

        self.font_size_spin = QSpinBox()
        self.font_size_spin.setRange(0, 140)
        self.font_size_spin.setSpecialValueText("Preset Default")
        self.font_size_spin.setValue(sub.font_size)
        protect_from_wheel(self.font_size_spin)
        self.font_size_spin.valueChanged.connect(lambda v: self._set_sub_attr("font_size", v))
        adv_form.addRow("Font size (1080p px)", configure_input(self.font_size_spin))

        color_row = QHBoxLayout()
        self.text_color_btn = make_button(sub.text_color or "Preset Text Color")
        self.text_color_btn.clicked.connect(lambda: self._pick_color("text_color", self.text_color_btn, "Preset Text Color"))
        self.outline_color_btn = make_button(sub.outline_color or "Preset Outline Color")
        self.outline_color_btn.clicked.connect(lambda: self._pick_color("outline_color", self.outline_color_btn, "Preset Outline Color"))
        color_reset = make_button("Reset Colors")
        color_reset.clicked.connect(self._reset_colors)
        color_row.addWidget(self.text_color_btn)
        color_row.addWidget(self.outline_color_btn)
        color_row.addWidget(color_reset)
        adv_form.addRow("Colors", color_row)

        self.outline_width_spin = QDoubleSpinBox()
        self.outline_width_spin.setRange(-1.0, 16.0)
        self.outline_width_spin.setSingleStep(0.5)
        self.outline_width_spin.setSpecialValueText("Preset Default")
        self.outline_width_spin.setValue(sub.outline_width)
        protect_from_wheel(self.outline_width_spin)
        self.outline_width_spin.valueChanged.connect(lambda v: self._set_sub_attr("outline_width", round(v, 2)))
        adv_form.addRow("Outline width", configure_input(self.outline_width_spin))

        self.glow_spin = QSpinBox()
        self.glow_spin.setRange(-1, 100)
        self.glow_spin.setSuffix("%")
        self.glow_spin.setSpecialValueText("Preset Default")
        self.glow_spin.setValue(-1 if sub.glow_intensity < 0 else round(sub.glow_intensity * 100))
        protect_from_wheel(self.glow_spin)
        self.glow_spin.valueChanged.connect(lambda v: self._set_sub_attr("glow_intensity", -1.0 if v < 0 else round(v / 100.0, 2)))
        adv_form.addRow("Glow intensity", configure_input(self.glow_spin))

        self.shadow_opacity_spin = QSpinBox()
        self.shadow_opacity_spin.setRange(-1, 100)
        self.shadow_opacity_spin.setSuffix("%")
        self.shadow_opacity_spin.setSpecialValueText("Preset Default")
        self.shadow_opacity_spin.setValue(-1 if sub.shadow_opacity < 0 else round(sub.shadow_opacity * 100))
        protect_from_wheel(self.shadow_opacity_spin)
        self.shadow_opacity_spin.valueChanged.connect(lambda v: self._set_sub_attr("shadow_opacity", -1.0 if v < 0 else round(v / 100.0, 2)))
        adv_form.addRow("Shadow opacity", configure_input(self.shadow_opacity_spin))

        self.shadow_offset_spin = QDoubleSpinBox()
        self.shadow_offset_spin.setRange(-1.0, 12.0)
        self.shadow_offset_spin.setSingleStep(0.5)
        self.shadow_offset_spin.setSpecialValueText("Preset Default")
        self.shadow_offset_spin.setValue(sub.shadow_offset)
        protect_from_wheel(self.shadow_offset_spin)
        self.shadow_offset_spin.valueChanged.connect(lambda v: self._set_sub_attr("shadow_offset", round(v, 2)))
        adv_form.addRow("Shadow offset", configure_input(self.shadow_offset_spin))

        self.vpos_combo = self._choice(adv_form, "Vertical position", sub, "vertical_position", {
            "Preset Default": "", "Lower": "lower", "Middle": "middle", "Upper": "upper",
        })
        self.hpos_combo = self._choice(adv_form, "Horizontal position", sub, "horizontal_position", {
            "Preset Default": "", "Left": "left", "Center": "center", "Right": "right",
        })
        self.align_combo = self._choice(adv_form, "Text alignment", sub, "alignment", {
            "Preset Default": "", "Left": "left", "Center": "center", "Right": "right",
        })

        self.max_width_spin = QSpinBox()
        self.max_width_spin.setRange(0, 94)
        self.max_width_spin.setSuffix("%")
        self.max_width_spin.setSpecialValueText("Preset Default")
        self.max_width_spin.setValue(sub.max_width_pct)
        protect_from_wheel(self.max_width_spin)
        self.max_width_spin.valueChanged.connect(lambda v: self._set_sub_attr("max_width_pct", v))
        adv_form.addRow("Max caption width", configure_input(self.max_width_spin))

        self.uppercase_combo = configure_rich_combo(QComboBox())
        self.uppercase_combo.addItem("Preset Default", None)
        self.uppercase_combo.addItem("Uppercase ON", True)
        self.uppercase_combo.addItem("Uppercase OFF", False)
        self.uppercase_combo.setCurrentIndex(0 if sub.uppercase is None else (1 if sub.uppercase else 2))
        self.uppercase_combo.currentIndexChanged.connect(lambda: self._set_sub_attr("uppercase", self.uppercase_combo.currentData()))
        adv_form.addRow("Uppercase", configure_input(self.uppercase_combo))

        self.context_pad_spin = QSpinBox()
        self.context_pad_spin.setRange(0, 5000)
        self.context_pad_spin.setSingleStep(250)
        self.context_pad_spin.setSuffix(" ms")
        self.context_pad_spin.setValue(sub.context_padding_ms)
        protect_from_wheel(self.context_pad_spin)
        self.context_pad_spin.valueChanged.connect(lambda v: self._set_sub_attr("context_padding_ms", v))
        adv_form.addRow("Context padding", configure_input(self.context_pad_spin))

        self.prompt_input = QLineEdit(sub.initial_prompt)
        self.prompt_input.setPlaceholderText("Optional local vocabulary, e.g. Anjir, woy, knock, revive, push, cover")
        self.prompt_input.textChanged.connect(lambda val: setattr(sub, "initial_prompt", val))
        adv_form.addRow("Custom vocabulary", self.prompt_input)

        sub_panel_layout.addWidget(self.advanced_panel)

        review_row = QHBoxLayout()
        self.review_subtitles_btn = make_button("Generate & Review Subtitles", variant="secondary")
        self.review_subtitles_btn.clicked.connect(lambda: self.subtitle_review_requested.emit(True))
        self.open_review_only_btn = make_button("Open Subtitle Review")
        self.open_review_only_btn.clicked.connect(lambda: self.subtitle_review_requested.emit(False))
        review_row.addWidget(self.review_subtitles_btn)
        review_row.addWidget(self.open_review_only_btn)
        review_row.addStretch(1)
        sub_panel_layout.addLayout(review_row)

        sub_layout.addWidget(self.subtitle_panel)
        self.cards.addWidget(sub_card)

        # 3B. Transitions, Visual Effects, Overlays & Sound Effects card (Phase 3)
        fx_card = SectionCard("Transitions, Visual Effects, Overlays & Sound Effects", vector_text=True)
        fx_layout = fx_card.body_layout()
        fx_form = configure_form_layout(QFormLayout(), vertical_spacing=SPACING["sm"])

        plan = project.editing_plan
        self.intensity_combo = configure_rich_combo(QComboBox())
        for key, info in INTENSITY_PRESETS.items():
            self.intensity_combo.addItem(f"{info['label']} — {info['description']}", key)
        self.intensity_combo.setCurrentIndex(max(0, self.intensity_combo.findData(plan.intensity)))
        self.intensity_combo.currentIndexChanged.connect(self._on_intensity_changed)
        fx_form.addRow("Effect intensity", configure_input(self.intensity_combo))

        self.default_transition_combo = configure_rich_combo(QComboBox())
        for tid, spec in TRANSITION_REGISTRY.items():
            self.default_transition_combo.addItem(spec.name, tid)
        self.default_transition_combo.setCurrentIndex(max(0, self.default_transition_combo.findData(plan.default_transition)))
        self.default_transition_combo.currentIndexChanged.connect(self._on_default_transition_changed)
        fx_form.addRow("Default transition", configure_input(self.default_transition_combo))

        self.transition_dur_spin = QSpinBox()
        self.transition_dur_spin.setRange(100, 2000)
        self.transition_dur_spin.setSingleStep(50)
        self.transition_dur_spin.setSuffix(" ms")
        self.transition_dur_spin.setValue(plan.default_transition_ms)
        protect_from_wheel(self.transition_dur_spin)
        self.transition_dur_spin.valueChanged.connect(self._on_transition_dur_changed)
        fx_form.addRow("Transition duration", configure_input(self.transition_dur_spin))

        self.apply_all_transitions_cb = QCheckBox("Apply default transition to all clip boundaries")
        self.apply_all_transitions_cb.setChecked(plan.apply_transition_to_all)
        self.apply_all_transitions_cb.toggled.connect(self._on_apply_all_transitions)
        fx_form.addRow("", self.apply_all_transitions_cb)

        self.reduced_flash_cb = QCheckBox("Reduced-flash safety cap (limits flash opacity <= 30%)")
        self.reduced_flash_cb.setChecked(plan.reduced_flash)
        self.reduced_flash_cb.toggled.connect(self._on_reduced_flash)
        fx_form.addRow("", self.reduced_flash_cb)

        fx_layout.addLayout(fx_form)
        self.plan_summary_label = VectorLabel("", objectName="muted", wordWrap=True)
        fx_layout.addWidget(self.plan_summary_label)

        fx_actions = QWidget()
        fx_actions.setObjectName("manualActions")
        fx_actions.setStyleSheet("QWidget#manualActions { background: transparent; }")
        fx_flow = FlowLayout(fx_actions, spacing=SPACING["xs"])
        fx_flow.setContentsMargins(0, 0, 0, 0)
        self.open_editing_review_btn = make_button("Open Editing Review & Asset Library")
        self.open_editing_review_btn.clicked.connect(self.editing_review_requested)
        self.clear_fx_btn = make_button("Clear All Effects & Transitions")
        self.clear_fx_btn.clicked.connect(self._clear_plan_events)
        fx_flow.addWidget(self.open_editing_review_btn)
        fx_flow.addWidget(self.clear_fx_btn)
        fx_layout.addWidget(fx_actions)
        self.cards.addWidget(fx_card)

        # 3C. AI Comedy Director card (Phase 4 — optional, disabled by default)
        dir_card = SectionCard("AI Comedy Director (Optional)", vector_text=True)
        dir_layout = dir_card.body_layout()
        director = settings.director
        self.director_enabled_cb = QCheckBox("Enable AI Comedy Director (contextual effects, emphasis, overlays & SFX)")
        self.director_enabled_cb.setChecked(director.enabled)
        self.director_enabled_cb.toggled.connect(self._on_director_toggled)
        dir_layout.addWidget(self.director_enabled_cb)

        self.director_panel = QWidget()
        self.director_panel.setObjectName("manualActions")
        self.director_panel.setStyleSheet("QWidget#manualActions { background: transparent; }")
        dp_layout = QVBoxLayout(self.director_panel)
        dp_layout.setContentsMargins(0, SPACING["xs"], 0, 0)
        dp_layout.setSpacing(SPACING["sm"])

        dir_form = configure_form_layout(QFormLayout(), vertical_spacing=SPACING["sm"])
        self.director_mode_combo = configure_rich_combo(QComboBox())
        for mkey in DIRECTOR_MODES:
            self.director_mode_combo.addItem(DIRECTOR_MODE_LABELS[mkey], mkey)
        self.director_mode_combo.setCurrentIndex(max(0, self.director_mode_combo.findData(director.mode)))
        self.director_mode_combo.currentIndexChanged.connect(self._on_director_mode_changed)
        dir_form.addRow("Analysis mode", configure_input(self.director_mode_combo))

        self.director_provider_combo = configure_rich_combo(QComboBox())
        self._populate_director_providers()
        self.director_provider_combo.currentIndexChanged.connect(self._on_director_provider_changed)
        dir_form.addRow("AI provider", configure_input(self.director_provider_combo))

        self.director_model_input = QLineEdit(director.model)
        self.director_model_input.setPlaceholderText("Use provider default model (configured in Settings)")
        self.director_model_input.textChanged.connect(self._on_director_model_changed)
        dir_form.addRow("Model override", self.director_model_input)

        self.director_visual_consent_cb = QCheckBox(
            "Approve sending bounded <=480p sampled frames from selected clips to the AI provider"
        )
        self.director_visual_consent_cb.setChecked(director.allow_visual_frames)
        self.director_visual_consent_cb.toggled.connect(lambda v: self._set_dir_attr("allow_visual_frames", v))
        dir_form.addRow("", self.director_visual_consent_cb)

        self.director_review_cb = QCheckBox("Review AI editing plan before rendering (recommended)")
        self.director_review_cb.setChecked(director.review and not director.auto_apply)
        self.director_review_cb.toggled.connect(self._on_director_review_toggled)
        dir_form.addRow("", self.director_review_cb)
        dp_layout.addLayout(dir_form)

        # Collapsible Permissions & Token Budget
        self.director_adv_toggle = make_button("Show Permissions & Token Budget")
        self.director_adv_toggle.setCheckable(True)
        self.director_adv_toggle.toggled.connect(self._on_director_adv_toggled)
        dp_layout.addWidget(self.director_adv_toggle, alignment=Qt.AlignmentFlag.AlignLeft)

        self.director_adv_panel = QWidget()
        self.director_adv_panel.setObjectName("manualActions")
        self.director_adv_panel.setStyleSheet("QWidget#manualActions { background: transparent; }")
        self.director_adv_panel.setVisible(False)
        dadv_layout = QVBoxLayout(self.director_adv_panel)
        dadv_layout.setContentsMargins(0, SPACING["xs"], 0, 0)
        dadv_layout.setSpacing(SPACING["xs"])

        perm_wrap = QWidget()
        perm_wrap.setObjectName("manualActions")
        perm_wrap.setStyleSheet("QWidget#manualActions { background: transparent; }")
        perm_flow = FlowLayout(perm_wrap, spacing=SPACING["sm"])
        perm_flow.setContentsMargins(0, 0, 0, 0)
        self.dir_perm_fx = QCheckBox("Visual effects")
        self.dir_perm_fx.setChecked(director.allow_visual_effects)
        self.dir_perm_fx.toggled.connect(lambda v: self._set_dir_attr("allow_visual_effects", v))
        self.dir_perm_sub = QCheckBox("Subtitle emphasis")
        self.dir_perm_sub.setChecked(director.allow_subtitles)
        self.dir_perm_sub.toggled.connect(lambda v: self._set_dir_attr("allow_subtitles", v))
        self.dir_perm_tr = QCheckBox("Transitions")
        self.dir_perm_tr.setChecked(director.allow_transitions)
        self.dir_perm_tr.toggled.connect(lambda v: self._set_dir_attr("allow_transitions", v))
        self.dir_perm_sfx = QCheckBox("Sound effects")
        self.dir_perm_sfx.setChecked(director.allow_sfx)
        self.dir_perm_sfx.toggled.connect(lambda v: self._set_dir_attr("allow_sfx", v))
        self.dir_perm_ov = QCheckBox("Meme / overlays")
        self.dir_perm_ov.setChecked(director.allow_overlays)
        self.dir_perm_ov.toggled.connect(lambda v: self._set_dir_attr("allow_overlays", v))
        for cb in (self.dir_perm_fx, self.dir_perm_sub, self.dir_perm_tr, self.dir_perm_sfx, self.dir_perm_ov):
            perm_flow.addWidget(cb)
        dadv_layout.addWidget(perm_wrap)

        bud_form = configure_form_layout(QFormLayout(), vertical_spacing=SPACING["xs"])
        self.dir_max_tokens_spin = QSpinBox()
        self.dir_max_tokens_spin.setRange(1500, 64000)
        self.dir_max_tokens_spin.setSingleStep(500)
        self.dir_max_tokens_spin.setValue(director.max_input_tokens)
        protect_from_wheel(self.dir_max_tokens_spin)
        self.dir_max_tokens_spin.valueChanged.connect(lambda v: self._set_dir_attr("max_input_tokens", v))
        bud_form.addRow("Max input tokens / request", configure_input(self.dir_max_tokens_spin))

        self.dir_max_reqs_spin = QSpinBox()
        self.dir_max_reqs_spin.setRange(1, 12)
        self.dir_max_reqs_spin.setValue(director.max_requests)
        protect_from_wheel(self.dir_max_reqs_spin)
        self.dir_max_reqs_spin.valueChanged.connect(lambda v: self._set_dir_attr("max_requests", v))
        bud_form.addRow("Max AI requests / project", configure_input(self.dir_max_reqs_spin))

        self.dir_max_frames_spin = QSpinBox()
        self.dir_max_frames_spin.setRange(0, 12)
        self.dir_max_frames_spin.setValue(director.max_sampled_frames)
        protect_from_wheel(self.dir_max_frames_spin)
        self.dir_max_frames_spin.valueChanged.connect(lambda v: self._set_dir_attr("max_sampled_frames", v))
        bud_form.addRow("Max sampled frames (Visual mode)", configure_input(self.dir_max_frames_spin))
        dadv_layout.addLayout(bud_form)
        dp_layout.addWidget(self.director_adv_panel)

        self.director_summary_label = VectorLabel("", objectName="muted", wordWrap=True)
        dp_layout.addWidget(self.director_summary_label)

        dir_actions = QWidget()
        dir_actions.setObjectName("manualActions")
        dir_actions.setStyleSheet("QWidget#manualActions { background: transparent; }")
        dir_flow = FlowLayout(dir_actions, spacing=SPACING["xs"])
        dir_flow.setContentsMargins(0, 0, 0, 0)
        self.generate_director_btn = make_button("Generate AI Editing Plan", variant="secondary")
        self.generate_director_btn.clicked.connect(self.director_run_requested)
        dir_flow.addWidget(self.generate_director_btn)
        dp_layout.addWidget(dir_actions)

        dir_layout.addWidget(self.director_panel)
        self.cards.addWidget(dir_card)

        # 4. Audio card
        audio = self._form("Audio")
        preserve = QCheckBox("Preserve all source audio tracks")
        preserve.setChecked(settings.audio.preserve_original)
        preserve.toggled.connect(self._preserve_audio)
        audio.addRow(preserve)
        audio.addRow(VectorLabel("The preview and transcription track pickers do not remove exported audio.",
                                 objectName="muted", wordWrap=True))

        # 5. Export card
        export = self._form("Export")
        export.addRow(VectorLabel("Hard cuts · Original aspect ratio, source resolution and frame timing",
                                  objectName="muted", wordWrap=True))
        self.encoding = self._choice(export, "Hardware acceleration", settings.export, "acceleration", ("Auto", "CPU"))
        self.method_combo = self._choice(export, "Export method", settings.export, "precision", {
            "Precise · H.264": "Precise",
            "Fast / Lossless · Keyframe-dependent": LOSSLESS,
        })
        self.method_combo.setToolTip(
            "Lossless keeps encoded streams when compatible, but burned-in subtitles require Precise · H.264."
        )
        self.lossless_note = VectorLabel("", objectName="muted", wordWrap=True)
        export.addRow("", self.lossless_note)
        name = QLineEdit(settings.export.name)
        name.setPlaceholderText("Source name")
        name.textChanged.connect(lambda value: setattr(settings.export, "name", value))
        export.addRow("Output name", name)
        self.folder = QLineEdit(settings.export.folder)
        self.folder.textChanged.connect(self._folder_changed)
        folder_picker = make_button("Browse")
        folder_picker.clicked.connect(self._browse_folder)
        folder_field = QHBoxLayout()
        folder_field.addWidget(self.folder, 1)
        folder_field.addWidget(folder_picker)
        folder_label = QLabel("Output folder")
        folder_label.setBuddy(self.folder)
        export.addRow(folder_label, folder_field)

        # Footer
        footer = QWidget()
        footer_layout = QVBoxLayout(footer)
        footer_layout.setContentsMargins(0, 0, 0, 0)
        footer_layout.setSpacing(SPACING["xs"])
        self.export_message = VectorLabel(objectName="muted", wordWrap=True)
        footer_layout.addWidget(self.export_message)
        footer_actions = QHBoxLayout()
        self.reset = make_button("Use Clean Cut")
        self.reset.clicked.connect(self._reset_clean_cut)
        footer_actions.addWidget(self.reset)
        footer_actions.addStretch(1)
        self.generate = make_button("Generate Edited Video", variant="primary")
        self.generate.clicked.connect(self.export_requested)
        footer_actions.addWidget(self.generate)
        footer_layout.addLayout(footer_actions)
        root.addWidget(footer)

        self._sync_subtitle_controls()
        self.refresh_summary()

    def _form(self, title: str) -> QFormLayout:
        card = SectionCard(title, vector_text=True)
        form = configure_form_layout(QFormLayout(), vertical_spacing=SPACING["sm"])
        card.body_layout().addLayout(form)
        self.cards.addWidget(card)
        return form

    def _choice(self, form, label, target, attr, choices) -> QComboBox:
        combo = configure_rich_combo(QComboBox())
        entries = choices.items() if isinstance(choices, dict) else ((name, name) for name in choices)
        for name, value in entries:
            combo.addItem(name, value)
        combo.setCurrentIndex(max(0, combo.findData(getattr(target, attr))))

        def update_choice() -> None:
            setattr(target, attr, combo.currentData())
            self._sync_subtitle_controls()
            self.refresh_summary()

        combo.currentIndexChanged.connect(update_choice)
        form.addRow(label, configure_input(combo))
        return combo

    def _populate_model_combo(self) -> None:
        with QSignalBlocker(self.model_combo):
            self.model_combo.clear()
            self.model_combo.addItem(f"App Default ({self._default_whisper_model})", "")
            exe = find_executable()
            speech = SpeechSettings()
            for name in MODELS:
                found = find_model(name, speech, exe) is not None
                label = f"{name} · Downloaded" if found else name
                self.model_combo.addItem(label, name)
            idx = self.model_combo.findData(self.project.editing.subtitles.model)
            self.model_combo.setCurrentIndex(max(0, idx))

    def _refresh_audio_tracks(self) -> None:
        source = self.project.source
        sub = self.project.editing.subtitles
        with QSignalBlocker(self.audio_track_combo):
            self.audio_track_combo.clear()
            if not source or not source.audio:
                self.audio_track_combo.addItem("No audio tracks in source", None)
                self.audio_track_combo.setEnabled(False)
                self.preview_track_btn.setEnabled(False)
            else:
                self.audio_track_combo.setEnabled(True)
                self.preview_track_btn.setEnabled(True)
                for pos, track in enumerate(source.audio, start=1):
                    self.audio_track_combo.addItem(track.display_label(pos), track.index)
                idx = self.audio_track_combo.findData(sub.audio_track_index)
                if idx < 0:
                    default_idx = next((i for i, t in enumerate(source.audio) if t.default), 0)
                    self.audio_track_combo.setCurrentIndex(default_idx)
                    sub.audio_track_index = source.audio[default_idx].index
                else:
                    self.audio_track_combo.setCurrentIndex(idx)

        # Rebuild multi-track voice checkboxes
        while self.multi_track_layout.count():
            item = self.multi_track_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._track_checkboxes.clear()
        if source and source.audio:
            selected = set(sub.track_speaker_indices)
            for pos, track in enumerate(source.audio, start=1):
                cb = QCheckBox(track.display_label(pos))
                cb.setChecked(track.index in selected)
                cb.toggled.connect(self._on_multi_track_toggled)
                self.multi_track_layout.addWidget(cb)
                self._track_checkboxes.append((track.index, cb))
        else:
            self.multi_track_layout.addWidget(VectorLabel("No audio tracks available.", objectName="muted"))

    def _on_multi_track_toggled(self) -> None:
        chosen = tuple(idx for idx, cb in self._track_checkboxes if cb.isChecked())
        self.project.editing.subtitles.track_speaker_indices = chosen
        self.refresh_summary()

    def _on_preset_changed(self) -> None:
        preset = self.preset_combo.currentData()
        if not preset:
            return
        self.project.editing.select_preset(preset)
        spec = EDITING_PRESET_CATALOG.get(preset)
        if spec is not None and preset != "Custom":
            plan = self.project.editing_plan
            plan.intensity = spec.intensity
            plan.default_transition = spec.default_transition
            if spec.default_transition_ms > 0:
                plan.default_transition_ms = spec.default_transition_ms
            plan.bump_revision()
        if preset != "Original / Clean Cut" and self.project.editing.export.precision == LOSSLESS:
            if self.project.editing.subtitles.enabled or self.project.editing_plan.has_overlapping_transitions():
                self.project.editing.export.precision = "Precise"
        self._sync_subtitle_controls()
        self.refresh_summary()

    def _on_intensity_changed(self) -> None:
        val = self.intensity_combo.currentData()
        if val:
            self.project.editing_plan.intensity = val
            self.refresh_summary()

    def _on_default_transition_changed(self) -> None:
        tid = self.default_transition_combo.currentData() or "hard_cut"
        plan = self.project.editing_plan
        plan.default_transition = tid
        spec = TRANSITION_REGISTRY.get(tid)
        if spec and spec.overlaps:
            if plan.default_transition_ms < spec.min_duration_ms or plan.default_transition_ms > spec.max_duration_ms:
                plan.default_transition_ms = spec.default_duration_ms
            if self.project.editing.export.precision == LOSSLESS:
                self.project.editing.export.precision = "Precise"
        plan.bump_revision()
        self._sync_subtitle_controls()
        self.refresh_summary()

    def _on_transition_dur_changed(self, value: int) -> None:
        self.project.editing_plan.default_transition_ms = int(value)
        self.project.editing_plan.bump_revision()
        self.refresh_summary()

    def _on_apply_all_transitions(self, checked: bool) -> None:
        self.project.editing_plan.apply_transition_to_all = bool(checked)
        self.project.editing_plan.bump_revision()
        self.refresh_summary()

    def _on_reduced_flash(self, checked: bool) -> None:
        self.project.editing_plan.reduced_flash = bool(checked)
        self.refresh_summary()

    def _clear_plan_events(self) -> None:
        self.project.editing_plan = ManualEditingPlan()
        self._sync_subtitle_controls()
        self.refresh_summary()

    def _on_subtitles_toggled(self, enabled: bool) -> None:
        self.project.editing.subtitles.enabled = enabled
        if enabled and self.project.editing.preset == "Original / Clean Cut":
            with QSignalBlocker(self.preset_combo):
                self.project.editing.preset = "Custom"
                self.preset_combo.setCurrentIndex(max(0, self.preset_combo.findData("Custom")))
        if enabled and self.project.editing.subtitles.delivery in {"burn_in", "burn_in_and_files"}:
            if self.project.editing.export.precision == LOSSLESS:
                self.project.editing.export.precision = "Precise"
        self._sync_subtitle_controls()
        self.refresh_summary()

    def _on_subtitle_preset_changed(self) -> None:
        name = self.subtitle_preset.currentData()
        if name:
            self.project.editing.subtitles.style = name
            spec = PRESET_SPECS.get(name)
            if spec and name != "Custom":
                self.project.editing.subtitles.animation = spec.default_animation
                self.project.editing.subtitles.density = spec.default_density
                self.project.editing.subtitles.speaker_colors = spec.use_speaker_outline
        self._sync_subtitle_controls()
        self.refresh_summary()

    def _on_model_changed(self) -> None:
        self.project.editing.subtitles.model = self.model_combo.currentData() or ""
        self.refresh_summary()

    def _on_audio_track_changed(self) -> None:
        data = self.audio_track_combo.currentData()
        self.project.editing.subtitles.audio_track_index = int(data) if isinstance(data, int) else None
        self.refresh_summary()

    def _on_preview_track(self) -> None:
        idx = self.audio_track_combo.currentIndex()
        if idx >= 0:
            self.preview_audio_track_requested.emit(idx)

    def _on_speaker_mode_changed(self) -> None:
        mode = self.speaker_mode_combo.currentData() or "off"
        self.project.editing.subtitles.speaker_id_mode = mode
        if mode in {"manual", "tracks", "auto"}:
            self.project.editing.subtitles.speaker_colors = True
        self._sync_subtitle_controls()
        self.refresh_summary()

    def _set_sub_attr(self, attr: str, value) -> None:
        setattr(self.project.editing.subtitles, attr, value)
        self.refresh_summary()

    def _toggle_advanced(self, checked: bool) -> None:
        self.advanced_panel.setVisible(checked)
        self.advanced_toggle.setText(
            "Hide Appearance & Advanced Options" if checked else "Show Appearance & Advanced Options"
        )

    def _pick_color(self, attr: str, button, empty_label: str) -> None:
        current = getattr(self.project.editing.subtitles, attr) or "#FFFFFF"
        chosen = QColorDialog.getColor(QColor(current), self, "Choose subtitle color")
        if chosen.isValid():
            hex_val = normalize_hex_color(chosen.name())
            setattr(self.project.editing.subtitles, attr, hex_val)
            button.setText(hex_val)
            self.refresh_summary()

    def _reset_colors(self) -> None:
        sub = self.project.editing.subtitles
        sub.text_color = ""
        sub.outline_color = ""
        self.text_color_btn.setText("Preset Text Color")
        self.outline_color_btn.setText("Preset Outline Color")
        self.refresh_summary()

    def _sync_subtitle_controls(self) -> None:
        sub = self.project.editing.subtitles
        with QSignalBlocker(self.subtitles_enabled):
            self.subtitles_enabled.setChecked(sub.enabled)
        self.subtitle_panel.setVisible(sub.enabled)
        with QSignalBlocker(self.preset_combo):
            self.preset_combo.setCurrentIndex(max(0, self.preset_combo.findData(self.project.editing.preset)))
        with QSignalBlocker(self.subtitle_preset):
            self.subtitle_preset.setCurrentIndex(max(0, self.subtitle_preset.findData(sub.style)))
        with QSignalBlocker(self.subtitle_mode):
            self.subtitle_mode.setCurrentIndex(max(0, self.subtitle_mode.findData(sub.mode)))
        with QSignalBlocker(self.density_combo):
            self.density_combo.setCurrentIndex(max(0, self.density_combo.findData(sub.density)))
        with QSignalBlocker(self.animation_combo):
            self.animation_combo.setCurrentIndex(max(0, self.animation_combo.findData(sub.animation)))
        with QSignalBlocker(self.delivery_combo):
            self.delivery_combo.setCurrentIndex(max(0, self.delivery_combo.findData(sub.delivery)))
        with QSignalBlocker(self.speaker_colors_cb):
            self.speaker_colors_cb.setChecked(sub.speaker_colors)
        with QSignalBlocker(self.dynamic_pos_cb):
            self.dynamic_pos_cb.setChecked(sub.dynamic_position)
        with QSignalBlocker(self.word_emphasis_cb):
            self.word_emphasis_cb.setChecked(sub.word_emphasis)
        with QSignalBlocker(self.method_combo):
            self.method_combo.setCurrentIndex(max(0, self.method_combo.findData(self.project.editing.export.precision)))

        spec = PRESET_SPECS.get(sub.style)
        self.preset_desc.setText(spec.description if spec else "")

        show_tracks = sub.speaker_id_mode == "tracks"
        self.multi_track_container.setVisible(show_tracks)
        if self._multi_track_row_label is not None:
            self._multi_track_row_label.setVisible(show_tracks)

        if sub.speaker_id_mode == "auto":
            status = inspect_diarization_backend()
            self.speaker_status_label.setText(status.detail)
            self.speaker_status_label.setVisible(True)
        elif sub.speaker_id_mode == "tracks":
            self.speaker_status_label.setText(
                "Select only isolated participant voice tracks. Do not select mixed game/Discord tracks as single-speaker voices."
            )
            self.speaker_status_label.setVisible(True)
        else:
            self.speaker_status_label.setVisible(False)

        burns_in = sub.enabled and sub.delivery in {"burn_in", "burn_in_and_files"}
        plan = self.project.editing_plan
        needs_reencode = burns_in or plan.has_visual_processing(combined=(self.project.editing.export.mode != "individual"))
        if needs_reencode:
            self.lossless_note.setText("Burned-in subtitles, visual effects, overlays, and transitions require Precise · H.264.")
            self.lossless_note.setVisible(True)
        else:
            self.lossless_note.setVisible(False)

        with QSignalBlocker(self.intensity_combo):
            self.intensity_combo.setCurrentIndex(max(0, self.intensity_combo.findData(plan.intensity)))
        with QSignalBlocker(self.default_transition_combo):
            self.default_transition_combo.setCurrentIndex(max(0, self.default_transition_combo.findData(plan.default_transition)))
        with QSignalBlocker(self.transition_dur_spin):
            self.transition_dur_spin.setValue(max(100, plan.default_transition_ms))
        self.transition_dur_spin.setEnabled(plan.default_transition != "hard_cut")
        with QSignalBlocker(self.apply_all_transitions_cb):
            self.apply_all_transitions_cb.setChecked(plan.apply_transition_to_all)
        with QSignalBlocker(self.reduced_flash_cb):
            self.reduced_flash_cb.setChecked(plan.reduced_flash)
        fx_n = sum(1 for e in plan.effects if e.enabled)
        ov_n = sum(1 for o in plan.overlays if o.enabled)
        au_n = sum(1 for a in plan.audio_events if a.enabled)
        tr_label = TRANSITION_REGISTRY.get(plan.default_transition, TRANSITION_REGISTRY["hard_cut"]).name
        self.plan_summary_label.setText(
            f"Scheduled: {fx_n} visual effect(s) · {ov_n} overlay(s) · {au_n} sound effect(s) · Default transition: {tr_label}"
        )
        self.clear_fx_btn.setEnabled(bool(fx_n or ov_n or au_n or plan.has_overlapping_transitions()))

        has_events = bool(self.project.subtitles.events)
        self.review_subtitles_btn.setText(
            f"Review Subtitles ({len(self.project.subtitles.events)} cues)" if has_events else "Generate & Review Subtitles"
        )
        self.open_review_only_btn.setVisible(not has_events)
        self._sync_director_controls()

    def _populate_director_providers(self) -> None:
        with QSignalBlocker(self.director_provider_combo):
            self.director_provider_combo.clear()
            active_label = "App Default"
            settings = self._settings_provider() if callable(self._settings_provider) else None
            if settings is not None:
                try:
                    active_name = str(settings.data.get("active_provider") or "gemini")
                    active_label = f"App Default ({active_name})"
                except Exception:
                    pass
            self.director_provider_combo.addItem(active_label, "")
            if settings is not None:
                try:
                    for key, cfg in (settings.data.get("providers") or {}).items():
                        disp = str(cfg.get("display_name") or key)
                        self.director_provider_combo.addItem(f"{disp} ({key})", str(key))
                except Exception:
                    pass
            else:
                for key, disp in (("gemini", "Google Gemini"), ("openai", "OpenAI"), ("custom", "Custom OpenAI-Compatible")):
                    self.director_provider_combo.addItem(f"{disp} ({key})", key)
            idx = self.director_provider_combo.findData(self.project.editing.director.provider)
            self.director_provider_combo.setCurrentIndex(max(0, idx))

    def _on_director_toggled(self, enabled: bool) -> None:
        self.project.editing.director.enabled = enabled
        self._sync_director_controls()
        self.refresh_summary()

    def _on_director_mode_changed(self) -> None:
        self.project.editing.director.mode = self.director_mode_combo.currentData() or "text"
        self._sync_director_controls()

    def _on_director_provider_changed(self) -> None:
        self.project.editing.director.provider = self.director_provider_combo.currentData() or ""
        self._sync_director_controls()

    def _on_director_model_changed(self, text: str) -> None:
        self.project.editing.director.model = text.strip()
        self._sync_director_controls()

    def _on_director_review_toggled(self, review_first: bool) -> None:
        self.project.editing.director.review = review_first
        self.project.editing.director.auto_apply = not review_first
        self._sync_director_controls()

    def _on_director_adv_toggled(self, checked: bool) -> None:
        self.director_adv_panel.setVisible(checked)
        self.director_adv_toggle.setText(
            "Hide Permissions & Token Budget" if checked else "Show Permissions & Token Budget"
        )

    def _set_dir_attr(self, attr: str, value) -> None:
        setattr(self.project.editing.director, attr, value)
        self._sync_director_controls()

    def _sync_director_controls(self) -> None:
        d = self.project.editing.director
        with QSignalBlocker(self.director_enabled_cb):
            self.director_enabled_cb.setChecked(d.enabled)
        self.director_panel.setVisible(d.enabled)
        if not d.enabled:
            return
        with QSignalBlocker(self.director_mode_combo):
            self.director_mode_combo.setCurrentIndex(max(0, self.director_mode_combo.findData(d.mode)))
        with QSignalBlocker(self.director_visual_consent_cb):
            self.director_visual_consent_cb.setChecked(d.allow_visual_frames)
        self.director_visual_consent_cb.setVisible(d.mode == "visual")
        with QSignalBlocker(self.director_review_cb):
            self.director_review_cb.setChecked(d.review and not d.auto_apply)

        est = estimate_director_request(
            self.project,
            mode=d.mode,
            permissions=permissions_from_project(self.project),
            budget=budget_from_project(self.project),
        )
        prov_note = "Configure API key in Settings -> AI Providers."
        settings = self._settings_provider() if callable(self._settings_provider) else None
        if settings is not None:
            try:
                cfg = settings.resolve_provider_config(d.provider or None, model_override=d.model or None)
                has_key = bool(cfg.get("api_key"))
                prov_note = (
                    f"Provider: {cfg['provider']} · Model: {cfg['model'] or '(unset)'} "
                    f"({'API key ready' if has_key else 'API key missing in Settings'})"
                )
            except Exception:
                pass
        status_txt = self.project.director_state.status.replace("_", " ").title()
        self.director_summary_label.setText(
            f"{prov_note}\n"
            f"Context: {est.selected_clips} clip(s) · {timestamp(est.selected_duration_ms)} · "
            f"{est.transcript_segments} caption(s) · {est.speaker_count} speaker(s) · "
            f"~{est.estimated_input_tokens} est. input tokens · {est.planned_frames} frame(s) · "
            f"Plan status: {status_txt}"
        )
        self.generate_director_btn.setEnabled(bool(self.project.clips and d.mode != "manual"))

    def _preserve_audio(self, enabled: bool) -> None:
        self.project.editing.audio.preserve_original = enabled
        self.refresh_summary()

    def _folder_changed(self, path: str) -> None:
        self.project.editing.export.folder = path
        self.refresh_summary()

    def _reset_clean_cut(self) -> None:
        settings = self.project.editing
        defaults = EditingSettings()
        for attr in ("preset", "subtitles", "effects", "director", "transitions"):
            setattr(settings, attr, getattr(defaults, attr))
        settings.audio.enhance = settings.audio.contextual_sounds = False
        for attr in ("aspect_ratio", "resolution", "fps", "codec"):
            setattr(settings.export, attr, getattr(defaults.export, attr))
        self._sync_subtitle_controls()
        self.refresh_summary()

    def _browse_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose output folder", self.folder.text())
        if folder:
            self.folder.setText(folder)

    def refresh_summary(self) -> None:
        self._refresh_audio_tracks()
        self._sync_subtitle_controls()
        project = self.project
        validated = False
        try:
            validate_export(project)
        except ValueError as error:
            message = str(error)
        else:
            if project.editing.subtitles.enabled:
                cue_count = len([ev for ev in project.subtitles.events if ev.enabled])
                if cue_count:
                    message = f"Ready to queue export with {cue_count} reviewed subtitle event(s)."
                elif project.editing.subtitles.mode == "manual":
                    message = "Manual subtitle mode: add captions in Subtitle Review before exporting."
                else:
                    message = "Adds a local export to the Queue (will transcribe selected ranges automatically)."
            else:
                message = "Adds a local export to the Queue."
            validated = True
        self.export_message.setText(message)
        self.generate.setEnabled(validated)
        self.reset.setVisible(message.startswith(("Turn off transitions", "Choose Original", "Choose a supported")))
        source = project.source.path.name if project.source else "No source"
        estimate = project.estimated_combined_ms()
        if project.editing.export.mode == "individual":
            duration = "Individual output durations follow the selected ranges."
        else:
            duration = f"Estimated combined duration   {timestamp(estimate) if estimate is not None else 'Unavailable'}"
        sub_note = ""
        if project.editing.subtitles.enabled:
            sub_note = f"\nSubtitles: {project.editing.subtitles.style} · {len(project.subtitles.events)} event(s) · {len(project.subtitles.speakers)} speaker(s)"
        self.summary.setText(
            f"{source}\n{len(project.clips)} clips   ·   {timestamp(project.total_ms)} selected\n{duration}{sub_note}"
        )
        self.order.setFixedHeight(max(30, min(88, len(project.clips) * 23 + 4)))
        self.order.clear()
        for index, clip in enumerate(project.clips, start=1):
            self.order.addItem(f"{index}. {clip.name}   ·   {timestamp(clip.duration_ms)}")
