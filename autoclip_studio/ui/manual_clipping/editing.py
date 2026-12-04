"""Editing Setup stores options locally and summarizes the planned output."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QScrollArea, QVBoxLayout, QWidget,
)

from ...manual_project import EDITING_PRESETS, ManualProject, timestamp
from ..components import make_button
from ..dropdown import configure_rich_combo
from ..style import configure_form_layout, configure_input
from ..theme import SPACING, SectionCard
from ..vector_text import VectorItemDelegate, VectorLabel


class EditingSetup(QWidget):
    back_requested = Signal()

    def __init__(self, project: ManualProject) -> None:
        super().__init__()
        self.project = project
        settings = project.editing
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

        output = self._form("Output mode")
        self._choice(output, "Output", settings.export, "mode", {
            "Combine all selected clips": "combined",
            "Export clips individually": "individual",
            "Export both versions": "both",
        }).currentIndexChanged.connect(self._transition_changed)

        presets = self._form("Editing preset")
        preset = self._choice(presets, "Preset", settings, "preset", EDITING_PRESETS.keys(),
                              changed=self._select_preset)

        subtitles = self._form("Subtitles")
        self.subtitle_enabled = self._check(subtitles, "Enable automatic subtitles", settings.subtitles, "enabled")
        self._choice(subtitles, "Language", settings.subtitles, "language", {
            "Auto detect": "auto", "Indonesian": "id", "English": "en",
        })
        self._check(subtitles, "Speaker-colored subtitles", settings.subtitles, "speaker_colors")
        self._check(subtitles, "Dynamic positioning", settings.subtitles, "dynamic_position")
        self._choice(subtitles, "Animation", settings.subtitles, "animation", ("None", "Scale emphasis"))
        self.subtitle_style = self._choice(subtitles, "Style preset", settings.subtitles, "style",
                                           ("Clean", "Gaming Comedy"))
        self._check(subtitles, "Review subtitles before rendering", settings.subtitles, "review")
        subtitles.addRow(VectorLabel("Subtitle preview and review will be available in Phase 2.",
                                     objectName="muted", wordWrap=True))

        transitions = self._form("Transitions")
        self.transition_kind = self._choice(transitions, "Between clips", settings.transitions, "kind",
                                            ("Hard Cut", "Crossfade", "Fade Through Black"))
        self.transition_kind.currentIndexChanged.connect(self._transition_changed)
        self.transition_duration = QDoubleSpinBox()
        self.transition_duration.setRange(0.05, 5)
        self.transition_duration.setDecimals(2)
        self.transition_duration.setSingleStep(0.05)
        self.transition_duration.setSuffix(" s")
        self.transition_duration.setValue(settings.transitions.duration_ms / 1000)
        self.transition_duration.valueChanged.connect(self._set_transition_duration)
        transitions.addRow("Duration", configure_input(self.transition_duration))
        self.apply_all = self._check(transitions, "Apply to all clip boundaries", settings.transitions, "apply_to_all")
        self.apply_all.toggled.connect(self.refresh_summary)
        transitions.addRow(VectorLabel("Transitions apply to combined output. Per-boundary settings are planned.",
                                       objectName="muted", wordWrap=True))

        effects = self._form("Effects")
        for name in ("Punch-in Zoom", "Screen Shake", "Grayscale", "Sepia", "Red Rage", "Flash",
                     "Anime Speed Lines", "Spotlight Zoom", "Meme Overlay", "Freeze Frame"):
            box = QCheckBox(name)
            box.toggled.connect(lambda enabled, effect=name: self._set_effect(effect, enabled))
            effects.addRow(box)

        audio = self._form("Audio")
        self._check(audio, "Preserve original audio", settings.audio, "preserve_original")
        self._check(audio, "Audio enhancement", settings.audio, "enhance")
        self._check(audio, "Contextual sound effects", settings.audio, "contextual_sounds")
        self._choice(audio, "Sound effect intensity", settings.audio, "sound_intensity", ("Low", "Medium", "High"))
        audio.addRow(VectorLabel("Microphone and voice chat tracks and background music are planned.",
                                 objectName="muted", wordWrap=True))

        director = self._form("AI Comedy Director")
        self._check(director, "Enable AI contextual editing", settings.director, "enabled")
        self._choice(director, "Editing intensity", settings.director, "intensity", ("Low", "Medium", "High"))
        self._choice(director, "Effect frequency", settings.director, "effect_frequency", ("Low", "Medium", "High"))
        self._choice(director, "Humor style", settings.director, "humor_style", ("Contextual", "Deadpan", "High energy"))
        self._check(director, "Review editing plan before rendering", settings.director, "review")
        director.addRow(VectorLabel("The director will use the AI provider configured in Settings.",
                                    objectName="muted", wordWrap=True))

        export = self._form("Export")
        self._choice(export, "Aspect ratio", settings.export, "aspect_ratio", ("Original", "16:9", "9:16", "1:1"))
        self._choice(export, "Resolution", settings.export, "resolution", ("Source", "720p", "1080p", "2160p"))
        self._choice(export, "Frame rate", settings.export, "fps", ("Source", "30", "60"))
        self._choice(export, "Codec", settings.export, "codec", ("H.264",))
        self._choice(export, "Hardware acceleration", settings.export, "acceleration", ("Auto", "CPU"))
        self._choice(export, "Export method", settings.export, "precision", ("Precise", "Lossless when compatible"))
        self.folder = QLineEdit(settings.export.folder)
        self.folder.textChanged.connect(lambda path: setattr(settings.export, "folder", path))
        folder_picker = make_button("Browse")
        folder_picker.clicked.connect(self._browse_folder)
        folder_field = QHBoxLayout()
        folder_field.addWidget(self.folder, 1)
        folder_field.addWidget(folder_picker)
        folder_label = QLabel("Output folder")
        folder_label.setBuddy(self.folder)
        export.addRow(folder_label, folder_field)

        footer = QWidget()
        footer_layout = QVBoxLayout(footer)
        footer_layout.setContentsMargins(0, 0, 0, 0)
        footer_layout.setSpacing(SPACING["xs"])
        footer_layout.addWidget(VectorLabel(
            "These settings are kept in this session. Editing and export will be enabled in later phases.",
            objectName="muted", wordWrap=True))
        generate = make_button("Generate Edited Video", variant="primary",
                               tooltip="The Manual Clipping processing engine is planned for later phases.")
        generate.setEnabled(False)
        footer_layout.addWidget(generate, alignment=Qt.AlignmentFlag.AlignRight)
        root.addWidget(footer)
        preset.setAccessibleName("Editing preset")
        self._transition_changed()

    def _form(self, title: str) -> QFormLayout:
        card = SectionCard(title, vector_text=True)
        form = configure_form_layout(QFormLayout(), vertical_spacing=SPACING["sm"])
        card.body_layout().addLayout(form)
        self.cards.addWidget(card)
        return form

    @staticmethod
    def _choice(form, label, target, attr, choices, *, changed=None) -> QComboBox:
        combo = configure_rich_combo(QComboBox())
        entries = choices.items() if isinstance(choices, dict) else ((name, name) for name in choices)
        for name, value in entries:
            combo.addItem(name, value)
        combo.setCurrentIndex(combo.findData(getattr(target, attr)))
        if changed is None:
            changed = lambda value: setattr(target, attr, value)
        combo.currentIndexChanged.connect(lambda: changed(combo.currentData()))
        form.addRow(label, configure_input(combo))
        return combo

    @staticmethod
    def _check(form, label, target, attr) -> QCheckBox:
        checkbox = QCheckBox(label)
        checkbox.setChecked(getattr(target, attr))
        checkbox.toggled.connect(lambda enabled: setattr(target, attr, enabled))
        form.addRow(checkbox)
        return checkbox

    def _select_preset(self, name: str) -> None:
        settings = self.project.editing
        settings.select_preset(name)
        self.subtitle_enabled.setChecked(settings.subtitles.enabled)
        self.subtitle_style.setCurrentText(settings.subtitles.style)

    def _set_effect(self, effect: str, enabled: bool) -> None:
        settings = self.project.editing.effects
        settings.enabled = (*settings.enabled, effect) if enabled else tuple(
            name for name in settings.enabled if name != effect)

    def _set_transition_duration(self, seconds: float) -> None:
        self.project.editing.transitions.duration_ms = round(seconds * 1000)
        self.refresh_summary()

    def _transition_changed(self) -> None:
        enabled = (self.project.editing.transitions.kind != "Hard Cut"
                   and self.project.editing.export.mode != "individual")
        self.transition_duration.setEnabled(enabled)
        self.apply_all.setEnabled(enabled)
        self.refresh_summary()

    def _browse_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose output folder", self.folder.text())
        if folder:
            self.folder.setText(folder)

    def refresh_summary(self) -> None:
        project = self.project
        source = project.source.path.name if project.source else "No source"
        estimate = project.estimated_combined_ms()
        if project.editing.export.mode == "individual":
            duration = "Individual output durations follow the selected ranges."
        else:
            duration = f"Estimated combined duration   {timestamp(estimate) if estimate is not None else 'Unavailable'}"
        self.summary.setText(f"{source}\n{len(project.clips)} clips   ·   {timestamp(project.total_ms)} selected\n{duration}")
        self.order.clear()
        for index, clip in enumerate(project.clips, start=1):
            self.order.addItem(f"{index}. {clip.name}   ·   {timestamp(clip.duration_ms)}")
