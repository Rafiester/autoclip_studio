"""Editing Setup stores options locally and summarizes the planned output."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QScrollArea, QVBoxLayout, QWidget,
)

from ...manual_export import LOSSLESS, validate_export
from ...manual_project import EditingSettings, ManualProject, timestamp
from ..components import make_button
from ..dropdown import configure_rich_combo
from ..style import configure_form_layout, configure_input
from ..theme import SPACING, SectionCard
from ..vector_text import VectorItemDelegate, VectorLabel


class EditingSetup(QWidget):
    back_requested = Signal()
    export_requested = Signal()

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
        self.output_mode = self._choice(output, "Output", settings.export, "mode", {
            "Combine all selected clips": "combined",
            "Export clips individually": "individual",
            "Export both versions": "both",
        })

        audio = self._form("Audio")
        preserve = QCheckBox("Preserve all source audio tracks")
        preserve.setChecked(settings.audio.preserve_original)
        preserve.toggled.connect(self._preserve_audio)
        audio.addRow(preserve)
        audio.addRow(VectorLabel("The preview track picker changes playback only.", objectName="muted", wordWrap=True))

        export = self._form("Clean Cut export")
        export.addRow(VectorLabel("Hard cuts · Original aspect ratio, source resolution and frame timing",
                                 objectName="muted", wordWrap=True))
        self.encoding = self._choice(export, "Hardware acceleration", settings.export, "acceleration", ("Auto", "CPU"))
        method = self._choice(export, "Export method", settings.export, "precision", {
            "Precise · H.264": "Precise",
            "Fast / Lossless · Keyframe-dependent": LOSSLESS,
        })
        method.setToolTip("Lossless keeps the encoded streams and requires a compatible source and start keyframe.")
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

        footer = QWidget()
        footer_layout = QVBoxLayout(footer)
        footer_layout.setContentsMargins(0, 0, 0, 0)
        footer_layout.setSpacing(SPACING["xs"])
        footer_layout.addWidget(VectorLabel(
            "Subtitles, transitions, effects and the AI Director become available in later phases.",
            objectName="muted", wordWrap=True))
        self.export_message = VectorLabel(objectName="muted", wordWrap=True)
        footer_layout.addWidget(self.export_message)
        self.reset = make_button("Use Clean Cut")
        self.reset.clicked.connect(self._reset_clean_cut)
        footer_layout.addWidget(self.reset)
        self.generate = make_button("Generate Edited Video", variant="primary")
        self.generate.clicked.connect(self.export_requested)
        footer_layout.addWidget(self.generate, alignment=Qt.AlignmentFlag.AlignRight)
        root.addWidget(footer)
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
        combo.setCurrentIndex(combo.findData(getattr(target, attr)))
        def update_choice() -> None:
            setattr(target, attr, combo.currentData())
            self.refresh_summary()

        combo.currentIndexChanged.connect(update_choice)
        form.addRow(label, configure_input(combo))
        return combo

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
        self.refresh_summary()

    def _browse_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose output folder", self.folder.text())
        if folder:
            self.folder.setText(folder)

    def refresh_summary(self) -> None:
        project = self.project
        validated = False
        try:
            validate_export(project)
        except ValueError as error:
            message = str(error)
        else:
            message = "Adds a local export to the Queue."
            validated = True
        self.export_message.setText(message)
        self.generate.setEnabled(validated)
        self.reset.setVisible(message.startswith(("Choose Original", "Choose a supported")))
        source = project.source.path.name if project.source else "No source"
        estimate = project.estimated_combined_ms()
        if project.editing.export.mode == "individual":
            duration = "Individual output durations follow the selected ranges."
        else:
            duration = f"Estimated combined duration   {timestamp(estimate) if estimate is not None else 'Unavailable'}"
        self.summary.setText(f"{source}\n{len(project.clips)} clips   ·   {timestamp(project.total_ms)} selected\n{duration}")
        self.order.setFixedHeight(max(30, min(88, len(project.clips) * 23 + 4)))
        self.order.clear()
        for index, clip in enumerate(project.clips, start=1):
            self.order.addItem(f"{index}. {clip.name}   ·   {timestamp(clip.duration_ms)}")
