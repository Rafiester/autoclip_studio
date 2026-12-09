"""Native Project-only layout and selection controls."""
from __future__ import annotations

import sys
from collections.abc import Callable

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QImage, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QBoxLayout, QButtonGroup, QComboBox, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from ..captions import (
    CAPTION_Y_MAX,
    CAPTION_Y_MIN,
    DEFAULT_CAPTION_Y_RATIO,
    PLATFORM_SAFE_AREAS,
    TEMPLATE_DEFAULT,
    TEMPLATES,
    FaceZone,
    estimate_caption_bbox,
    resolve_caption_y_center,
    template_font,
)
from .icons import lucide_icon
from .motion import prefers_reduced_motion
from .theme import RADIUS, SPACING, TYPOGRAPHY, theme_manager
from .vector_text import VectorLabel, draw_vector_text


class SourceHeroPreview(QWidget):
    """Compact 16:9 source video thumbnail preview with theme-aware loading spinner and high-DPI scaling."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(168, 96)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Source video preview")
        self.image = QImage()
        self.status_text = ""
        self.loading = False
        self._spinner_angle = 0
        self._spinner_timer = QTimer(self, interval=40)
        self._spinner_timer.timeout.connect(self._advance_spinner)
        theme_manager().theme_changed.connect(self.update)

    def _advance_spinner(self) -> None:
        self._spinner_angle = (self._spinner_angle - 18) % 360
        self.update()

    def _sync_spinner_timer(self) -> None:
        should_run = self.loading and self.image.isNull() and self.isVisible() and not prefers_reduced_motion()
        if should_run:
            if not self._spinner_timer.isActive():
                self._spinner_timer.start()
        elif self._spinner_timer.isActive():
            self._spinner_timer.stop()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_spinner_timer()

    def hideEvent(self, event) -> None:
        self._spinner_timer.stop()
        super().hideEvent(event)

    def set_preview(self, image: QImage | None, *, status: str = "", loading: bool = False) -> None:
        self.image = image if image is not None else QImage()
        self.status_text = status
        self.loading = bool(loading)
        self._sync_spinner_timer()
        self.update()

    def paintEvent(self, _event) -> None:
        t = theme_manager().tokens
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
            | QPainter.RenderHint.TextAntialiasing
        )
        bounds = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        clip = QPainterPath()
        clip.addRoundedRect(bounds, RADIUS["lg"], RADIUS["lg"])
        painter.save()
        painter.setClipPath(clip)
        painter.fillRect(bounds, QColor(t["bg_alt_row"]))

        if not self.image.isNull():
            iw, ih = self.image.width(), self.image.height()
            if iw > 0 and ih > 0:
                scale = max(bounds.width() / iw, bounds.height() / ih)
                target = QRectF(0.0, 0.0, iw * scale, ih * scale)
                target.moveCenter(bounds.center())
                painter.drawImage(target, self.image)
        else:
            cx = bounds.center().x()
            cy = bounds.center().y()
            if self.loading:
                spinner_rect = QRectF(cx - 11.0, cy - 11.0, 22.0, 22.0)
                track_pen = QPen(QColor(t["border_subtle"]), 2.2)
                track_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                painter.setPen(track_pen)
                painter.drawArc(spinner_rect, 0, 360 * 16)
                arc_pen = QPen(QColor(t["brand_primary"]), 2.2)
                arc_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                painter.setPen(arc_pen)
                painter.drawArc(spinner_rect, self._spinner_angle * 16, 250 * 16)
            else:
                icon_size = 22
                icon_pm = lucide_icon("film", t["text_supporting"], icon_size).pixmap(
                    QSize(icon_size, icon_size), self.devicePixelRatioF()
                )
                painter.drawPixmap(int(round(cx - icon_size / 2.0)), int(round(cy - 18)), icon_pm)
                sub_font = QFont(self.font())
                sub_font.setPixelSize(11)
                sub_font.setWeight(QFont.Weight.Normal)
                painter.setFont(sub_font)
                draw_vector_text(
                    painter,
                    QRectF(bounds.left() + 8, cy + 8, bounds.width() - 16, 16),
                    Qt.AlignmentFlag.AlignCenter,
                    "No preview",
                    color=QColor(t["text_supporting"]),
                )

        painter.restore()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(t["border_subtle"]), 1.0))
        painter.drawRoundedRect(bounds, RADIUS["lg"], RADIUS["lg"])


class ResponsiveSubtitleRow(QWidget):
    """Side-by-side two-column subtitle checkboxes on wide windows, stacking cleanly on narrow windows."""

    def __init__(self, left_widget: QWidget, right_widget: QWidget, *, breakpoint: int = 460) -> None:
        super().__init__(objectName="projectSubtitleRow")
        self.left_widget = left_widget
        self.right_widget = right_widget
        self.breakpoint = breakpoint
        self.box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(SPACING["md"])
        self.box.addWidget(left_widget, 1)
        self.box.addWidget(right_widget, 1)

    def set_left_visible(self, visible: bool) -> None:
        self.left_widget.setVisible(visible)
        self.box.setStretch(0, 1 if visible else 0)
        self.box.setStretch(1, 1)

    def resizeEvent(self, event) -> None:
        wide = event.size().width() >= self.breakpoint
        direction = QBoxLayout.Direction.LeftToRight if wide else QBoxLayout.Direction.TopToBottom
        if self.box.direction() != direction:
            self.box.setDirection(direction)
            self.box.setSpacing(SPACING["md"] if wide else SPACING["sm"])
        super().resizeEvent(event)


class ProjectActionBar(QFrame):
    def __init__(self, summary: QLabel, status: QLabel, settings: QPushButton, generate: QPushButton) -> None:
        super().__init__(objectName="projectActionBar")
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(SPACING["md"], 10, SPACING["md"], 10)
        self.grid.setHorizontalSpacing(SPACING["md"])
        self.grid.setVerticalSpacing(SPACING["xs"])
        self.copy = QVBoxLayout()
        self.copy.setContentsMargins(0, 0, 0, 0)
        self.copy.setSpacing(2)
        self.copy.addWidget(summary)
        self.copy.addWidget(status)
        self.actions = QHBoxLayout()
        self.actions.setContentsMargins(0, 0, 0, 0)
        self.actions.setSpacing(SPACING["sm"])
        self.actions.addStretch()
        self.actions.addWidget(settings)
        self.actions.addWidget(generate)
        for button in (settings, generate):
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        generate.setFixedHeight(36)
        generate.setMinimumWidth(148)
        settings.setFixedHeight(36)
        self._stacked = None
        self._arrange(False)

    def _arrange(self, stacked: bool) -> None:
        if self._stacked == stacked:
            return
        self._stacked = stacked
        self.grid.removeItem(self.copy)
        self.grid.removeItem(self.actions)
        self.grid.setColumnStretch(0, 1)
        self.grid.addLayout(self.copy, 0, 0, 1, 2 if stacked else 1)
        self.grid.addLayout(self.actions, int(stacked), 0 if stacked else 1, 1, 2 if stacked else 1)

    def resizeEvent(self, event) -> None:
        self._arrange(event.size().width() < 560)
        super().resizeEvent(event)


class ResponsiveProjectPair(QWidget):
    def __init__(self, controls: QWidget, preview: QWidget, *,
                 breakpoint: int = 850, stretches: tuple[int, int] = (3, 2),
                 equal_height: bool = False) -> None:
        super().__init__()
        self.controls = controls
        self.preview = preview
        self.breakpoint = breakpoint
        self.stretches = stretches
        self.equal_height = equal_height
        self.columns = QBoxLayout(QBoxLayout.Direction.TopToBottom, self)
        self.columns.setContentsMargins(0, 0, 0, 0)
        self.columns.setSpacing(SPACING["md"])
        self.columns.addWidget(controls, 0, Qt.AlignmentFlag.AlignTop)
        self.columns.addWidget(preview, 0, Qt.AlignmentFlag.AlignTop)

    def resizeEvent(self, event) -> None:
        wide = event.size().width() >= self.breakpoint
        direction = QBoxLayout.Direction.LeftToRight if wide else QBoxLayout.Direction.TopToBottom
        if self.columns.direction() != direction:
            self.columns.setDirection(direction)
            align = Qt.AlignmentFlag(0) if (wide and self.equal_height) else Qt.AlignmentFlag.AlignTop
            self.columns.setAlignment(self.controls, align)
            self.columns.setAlignment(self.preview, align)
            for i, stretch in enumerate(self.stretches):
                self.columns.setStretch(i, stretch if wide else 0)
        super().resizeEvent(event)


class ResponsiveProjectWorkspace(QWidget):
    """Two-column desktop workspace with a full-height stationary right inspector (28–30%, 360–420px)."""

    def __init__(
        self,
        left_scroll: QScrollArea,
        right_panel: QWidget,
        fallback_layout: QVBoxLayout,
        *,
        breakpoint: int = 920,
        min_right_width: int = 360,
        max_right_width: int = 420,
        right_ratio: float = 0.29,
    ) -> None:
        super().__init__()
        self._left_scroll = left_scroll
        self._right_panel = right_panel
        self._fallback_layout = fallback_layout
        self._breakpoint = breakpoint
        self._min_right_width = min_right_width
        self._max_right_width = max_right_width
        self._right_ratio = right_ratio
        self._two_col: bool | None = None
        self._applied_right_w: int = 0

        self._root = QHBoxLayout(self)
        self._root.setContentsMargins(0, 0, 0, 0)
        self._root.setSpacing(SPACING["md"])
        self._root.addWidget(left_scroll, 1)

        self._apply_mode(True, initial_width=max(1000, min_right_width * 3))

    def _update_right_width(self, total_width: int) -> None:
        if not self._two_col:
            return
        target = max(self._min_right_width, min(self._max_right_width, int(round(total_width * self._right_ratio))))
        if target != self._applied_right_w:
            self._applied_right_w = target
            self._right_panel.setMinimumWidth(target)
            self._right_panel.setMaximumWidth(target)

    def _apply_mode(self, two_col: bool, *, initial_width: int | None = None) -> None:
        if self._two_col == two_col:
            if two_col and initial_width is not None:
                self._update_right_width(initial_width)
            return
        self._two_col = two_col
        if two_col:
            self._fallback_layout.removeWidget(self._right_panel)
            self._right_panel.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
            if isinstance(self._right_panel, OutputSummaryPanel):
                self._right_panel.set_docked_mode(True)
            self._root.addWidget(self._right_panel, 0)
            self._update_right_width(initial_width if initial_width is not None else self.width())
        else:
            self._root.removeWidget(self._right_panel)
            self._applied_right_w = 0
            self._right_panel.setMinimumWidth(0)
            self._right_panel.setMaximumWidth(16777215)
            self._right_panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            if isinstance(self._right_panel, OutputSummaryPanel):
                self._right_panel.set_docked_mode(False)
            self._fallback_layout.addWidget(self._right_panel)

    def resizeEvent(self, event) -> None:
        w = event.size().width()
        self._apply_mode(w >= self._breakpoint, initial_width=w)
        if self._two_col:
            self._update_right_width(w)
        super().resizeEvent(event)


class OutputSummaryPanel(QFrame):
    """Full-height docked right-hand Output & Generation inspector panel with pinned bottom CTA."""

    def __init__(
        self,
        generate_button: QPushButton | None = None,
    ) -> None:
        super().__init__(objectName="projectPreviewPanel")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Scrollable upper inspector body (scrolls internally only when viewport height is tight)
        self._body_scroll = QScrollArea()
        self._body_scroll.setWidgetResizable(True)
        self._body_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._body_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._body_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._body_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        body_host = QWidget(objectName="queueTransparent")
        body = QVBoxLayout(body_host)
        body.setContentsMargins(16, 14, 16, 12)
        body.setSpacing(10)

        # ── 1. Output & Generation Header + Ratio Badge ───────────────────────
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(SPACING["sm"])
        self.title_label = VectorLabel("Output & Generation", objectName="projectSectionTitle")
        self.ratio_badge = VectorLabel("9:16", objectName="projectRatioBadge")
        self.ratio_badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        header.addWidget(self.title_label, 1)
        header.addWidget(self.ratio_badge, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        body.addLayout(header)

        # ── 2. Enlarged Interactive Composition & Positioning Preview ─────────
        self.composition = OutputComposition()
        body.addWidget(self.composition, 1)

        # ── 3. Resolution & Composition Guide Metadata ────────────────────────
        spec_row = QHBoxLayout()
        spec_row.setContentsMargins(0, 0, 0, 0)
        spec_row.setSpacing(SPACING["sm"])
        self.spec_label = VectorLabel("1080 × 1920 px", objectName="muted")
        self.note_label = VectorLabel("All Platforms · Face-safe", objectName="helperText")
        self.note_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        spec_row.addWidget(self.spec_label, 0)
        spec_row.addWidget(self.note_label, 1)
        body.addLayout(spec_row)

        self._body_scroll.setWidget(body_host)
        root.addWidget(self._body_scroll, 1)

        # ── 4. Pinned Bottom Generation Action Area ───────────────────────────
        root.addWidget(QFrame(objectName="divider"))

        footer = QWidget(objectName="queueTransparent")
        footer_lay = QVBoxLayout(footer)
        footer_lay.setContentsMargins(16, 12, 16, 14)
        footer_lay.setSpacing(10)

        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(8)
        self._status_icon = QLabel()
        self._status_icon.setFixedSize(15, 15)
        self.status_label = VectorLabel("Add a source video to continue.", objectName="helperText", wordWrap=True)
        self.status_label.setMinimumWidth(0)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        status_row.addWidget(self._status_icon, 0, Qt.AlignmentFlag.AlignTop)
        status_row.addWidget(self.status_label, 1)
        footer_lay.addLayout(status_row)

        if generate_button is not None:
            generate_button.setFixedHeight(40)
            generate_button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            footer_lay.addWidget(generate_button)

        root.addWidget(footer, 0)

        self._status_tone = "muted"
        theme_manager().theme_changed.connect(self._sync_status_icon)
        self._sync_status_icon()

    def set_docked_mode(self, docked: bool) -> None:
        """Toggle between full-height docked inspector scroll and inline stacked fallback."""
        if docked:
            self._body_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            self.composition.setMinimumHeight(260)
            self.composition.setMaximumHeight(540)
        else:
            self._body_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.composition.setMinimumHeight(220)
            self.composition.setMaximumHeight(380)

    def update_summary(
        self,
        *,
        ratio: str,
        resolution_label: str,
        guide_text: str,
        status_text: str,
        ready: bool,
        has_error: bool,
    ) -> None:
        self.ratio_badge.setText(ratio)
        self.spec_label.setText(resolution_label)
        self.note_label.setText(guide_text)
        self.status_label.setText(status_text)
        self._status_tone = "danger" if has_error else ("success" if ready else "muted")
        self._sync_status_icon()

    def _sync_status_icon(self, _resolved: str = "") -> None:
        t = theme_manager().tokens
        if self._status_tone == "success":
            icon_name, color = "check-circle", t["semantic_success"]
        elif self._status_tone == "danger":
            icon_name, color = "alert-circle", t["semantic_warning"]
        else:
            icon_name, color = "info", t["text_supporting"]
        self._status_icon.setPixmap(
            lucide_icon(icon_name, color, 15).pixmap(QSize(15, 15), self._status_icon.devicePixelRatioF())
        )


class ProjectChoices(QWidget):
    """Compact radio-card selector backed by existing preference and snapshot bindings."""

    def __init__(self, binding: QComboBox, choices: list[tuple[str, str, str, str]],
                 icon_for: Callable[[str, str], QIcon], *, formats: bool = False) -> None:
        super().__init__()
        self.binding = binding
        self.icon_for = icon_for
        self.formats = formats
        self._choice_height = 54 if formats else 58
        self._columns = 0
        self.cards = {}
        self.group = QButtonGroup(self)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(SPACING["sm"])
        for value, title, detail, icon in choices:
            button = QPushButton(objectName="projectChoice")
            button.setCheckable(True)
            button.setAccessibleName(title)
            tooltip = detail
            if formats and "\n" in detail:
                sub_line, platform_tip = detail.split("\n", 1)
                tooltip = f"{title} ({sub_line}) — {platform_tip}"
            else:
                sub_line = detail
            button.setAccessibleDescription(tooltip)
            button.setToolTip(tooltip)
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            button.setFixedHeight(self._choice_height)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.group.addButton(button)
            button.clicked.connect(lambda _checked=False, key=value: binding.setCurrentIndex(binding.findData(key)))

            indicator = QLabel()
            indicator.setFixedSize(14, 14)
            indicator.setAlignment(Qt.AlignmentFlag.AlignCenter)
            indicator.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

            if formats:
                row = QHBoxLayout(button)
                row.setContentsMargins(10, 6, 10, 6)
                row.setSpacing(10)
                picture = QLabel()
                picture.setFixedSize(26, 26)
                picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
                picture.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                row.addWidget(picture, 0, Qt.AlignmentFlag.AlignVCenter)

                text_col = QVBoxLayout()
                text_col.setContentsMargins(0, 0, 0, 0)
                text_col.setSpacing(1)
                text_col.addStretch(1)
                text_col.addWidget(self._label(title, "projectChoiceTitle", wrap=False))
                text_col.addWidget(self._label(sub_line, "projectChoiceDetail", wrap=False))
                text_col.addStretch(1)
                row.addLayout(text_col, 1)
                row.addWidget(indicator, 0, Qt.AlignmentFlag.AlignVCenter)
                self.cards[value] = (button, picture, icon, indicator)
            else:
                layout = QVBoxLayout(button)
                layout.setContentsMargins(12, 8, 12, 8)
                layout.setSpacing(3)
                top = QHBoxLayout()
                top.setContentsMargins(0, 0, 0, 0)
                top.setSpacing(SPACING["sm"])
                picture = QLabel()
                picture.setFixedSize(15, 15)
                picture.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                top.addWidget(picture, 0, Qt.AlignmentFlag.AlignVCenter)
                top.addWidget(self._label(title, "projectChoiceTitle", wrap=False), 1)
                top.addWidget(indicator, 0, Qt.AlignmentFlag.AlignVCenter)
                layout.addLayout(top)
                layout.addWidget(self._label(detail, "projectChoiceDetail", wrap=False))
                layout.addStretch(1)
                self.cards[value] = (button, picture, icon, indicator)
        self._arrange(2)
        binding.currentIndexChanged.connect(self.sync)
        theme_manager().theme_changed.connect(self.apply_theme)
        self.apply_theme()

    @staticmethod
    def _label(text: str, name: str, *, wrap: bool = True) -> QLabel:
        label = VectorLabel(text, objectName=name, wordWrap=wrap)
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        return label

    def sync(self) -> None:
        tokens = theme_manager().tokens
        for key, (button, pic, icon, indicator) in self.cards.items():
            selected = key == self.binding.currentData()
            button.setChecked(selected)
            color = tokens["brand_selected_fg"] if selected else tokens["text_secondary"]
            icon_sz = 26 if self.formats else 15
            pic.setPixmap(self.icon_for(icon, color).pixmap(QSize(icon_sz, icon_sz), pic.devicePixelRatioF()))
            if indicator is not None:
                if selected:
                    indicator.setStyleSheet(
                        f"background: {tokens['brand_primary']}; border: 3px solid {tokens['brand_selected_bg']};"
                        f" border-radius: 7px;"
                    )
                else:
                    indicator.setStyleSheet(
                        f"background: transparent; border: 1.5px solid {tokens['border_input']}; border-radius: 7px;"
                    )

    def resizeEvent(self, event) -> None:
        width = event.size().width()
        columns = 2 if width >= 380 else 1
        self._arrange(columns)
        super().resizeEvent(event)

    def event(self, event: QEvent) -> bool:
        if (sys.platform == "win32" and event.type() == QEvent.Type.DevicePixelRatioChange
                and getattr(self, "cards", None)):
            self.sync()
        return super().event(event)

    def _arrange(self, columns: int) -> None:
        if columns == self._columns:
            return
        self._columns = columns
        buttons = [entry[0] for entry in self.cards.values()]
        for button in buttons:
            self.grid.removeWidget(button)
        for index in range(max(columns, self.grid.columnCount())):
            self.grid.setColumnStretch(index, int(index < columns))
        for index, button in enumerate(buttons):
            row, column = divmod(index, columns)
            self.grid.addWidget(button, row, column)

    def apply_theme(self, _resolved: str = "") -> None:
        self.sync()


_MOCK_SINGLE_FACE = (0.34, 0.22, 0.66, 0.49)
_MOCK_SPLIT_FACES = ((0.34, 0.10, 0.66, 0.31), (0.34, 0.59, 0.66, 0.80))


class OutputComposition(QWidget):
    """Interactive proportional composition & caption positioning preview synced to rendering logic."""

    caption_y_picked = Signal(float)

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumHeight(260)
        self.setMaximumHeight(540)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAccessibleName("Interactive output composition and caption position preview")
        self.setToolTip("Click or drag vertically inside the frame to adjust caption height.")
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.image = QImage()
        self.resolution = (1080, 1920)
        self.template = TEMPLATE_DEFAULT
        self.captions_enabled = True
        self.reframe = "auto"
        self.caption_position = DEFAULT_CAPTION_Y_RATIO
        self.avoid_faces = True
        self.show_safe_area = True
        self.safe_platform = "all"
        self.resolved_y = DEFAULT_CAPTION_Y_RATIO
        self.shifted_by_face = False
        self._dragging = False
        self._recompute()
        theme_manager().theme_changed.connect(self.update)

    def sizeHint(self) -> QSize:
        return QSize(340, 390)

    def resolved_state(self) -> tuple[float, bool]:
        return self.resolved_y, self.shifted_by_face

    def configure(
        self,
        image: QImage,
        resolution: tuple[int, int],
        template: str,
        reframe: str,
        caption_position: float,
        *,
        captions_enabled: bool | None = None,
        avoid_faces: bool = True,
        show_safe_area: bool = True,
        safe_platform: str = "all",
    ) -> tuple[float, bool]:
        self.image = image
        self.resolution = resolution
        if captions_enabled is None:
            self.captions_enabled = bool(template and template in TEMPLATES)
        else:
            self.captions_enabled = bool(captions_enabled)
        self.template = template if template in TEMPLATES else (self.template if self.template in TEMPLATES else TEMPLATE_DEFAULT)
        self.reframe = reframe
        self.caption_position = max(CAPTION_Y_MIN, min(CAPTION_Y_MAX, float(caption_position)))
        self.avoid_faces = bool(avoid_faces)
        self.show_safe_area = bool(show_safe_area)
        clean_plat = str(safe_platform or "all").strip().lower()
        self.safe_platform = clean_plat if clean_plat in PLATFORM_SAFE_AREAS else "all"
        self.setCursor(Qt.CursorShape.OpenHandCursor if self.captions_enabled else Qt.CursorShape.ArrowCursor)
        self._recompute()
        self.update()
        return self.resolved_y, self.shifted_by_face

    def _face_boxes(self) -> tuple[tuple[float, float, float, float], ...]:
        if self.reframe == "split_screen":
            return _MOCK_SPLIT_FACES
        return (_MOCK_SINGLE_FACE,)

    def _recompute(self) -> None:
        tmpl = TEMPLATES.get(self.template, TEMPLATES[TEMPLATE_DEFAULT])
        w, h = self.resolution
        if w <= 0 or h <= 0:
            w, h = 1080, 1920
        split = self.reframe == "split_screen"
        mock_zones = (FaceZone(0.0, 5.0, self._face_boxes()),)
        self.resolved_y, self.shifted_by_face = resolve_caption_y_center(
            0.0, 2.0, tmpl.sample, tmpl, w, h,
            y_ratio=self.caption_position,
            avoid_faces=self.avoid_faces,
            split_screen=split,
            face_regions=mock_zones,
            platform_guide=self.safe_platform,
        )

    def _emit_from_pos_y(self, py: float) -> None:
        if not self.captions_enabled:
            return
        frame = self.frame_rect_for(QRectF(self.rect()))
        if frame.isEmpty():
            return
        ratio = max(CAPTION_Y_MIN, min(CAPTION_Y_MAX, (py - frame.top()) / max(1.0, frame.height())))
        self.caption_y_picked.emit(round(ratio, 2))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.captions_enabled:
            frame = self.frame_rect_for(QRectF(self.rect()))
            if not frame.isEmpty() and frame.adjusted(-8, -8, 8, 8).contains(event.position()):
                self._dragging = True
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self._emit_from_pos_y(event.position().y())

    def mouseMoveEvent(self, event) -> None:
        if self._dragging and (event.buttons() & Qt.MouseButton.LeftButton) and self.captions_enabled:
            self._emit_from_pos_y(event.position().y())

    def mouseReleaseEvent(self, event) -> None:
        self._dragging = False
        self.setCursor(Qt.CursorShape.OpenHandCursor if self.captions_enabled else Qt.CursorShape.ArrowCursor)

    def frame_rect_for(self, bounds: QRectF) -> QRectF:
        """Return the centered proportional output frame inside bounds with minimal clean padding."""
        w, h = self.resolution
        if w <= 0 or h <= 0:
            return QRectF()
        pad_x = 12.0
        pad_y = 10.0
        avail_w = max(0.0, bounds.width() - pad_x * 2)
        avail_h = max(0.0, bounds.height() - pad_y * 2)
        scale = min(avail_w / w, avail_h / h)
        if scale <= 0:
            return QRectF()
        frame = QRectF(0.0, 0.0, w * scale, h * scale)
        frame.moveCenter(bounds.center())
        return frame

    def _paint_speaker_silhouette(self, painter: QPainter, frame: QRectF) -> None:
        fw, fh = frame.width(), frame.height()
        bg = QLinearGradient(frame.left(), frame.top(), frame.left(), frame.bottom())
        bg.setColorAt(0.0, QColor("#181B24"))
        bg.setColorAt(1.0, QColor("#101218"))
        painter.fillRect(frame, bg)

        silhouette = QColor("#272C3B")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(silhouette)
        if self.reframe == "split_screen":
            for cy_head, y_bot in ((0.20, 0.49), (0.69, 0.98)):
                head_r = min(fw * 0.12, fh * 0.095)
                painter.drawEllipse(QPointF(frame.center().x(), frame.top() + fh * cy_head), head_r, head_r * 1.1)
                torso = QPainterPath()
                top_y = frame.top() + fh * (cy_head + 0.11)
                bot_y = frame.top() + fh * y_bot
                torso.moveTo(frame.left() + fw * 0.20, bot_y)
                torso.quadTo(frame.left() + fw * 0.24, top_y, frame.left() + fw * 0.40, top_y)
                torso.lineTo(frame.left() + fw * 0.60, top_y)
                torso.quadTo(frame.left() + fw * 0.76, top_y, frame.left() + fw * 0.80, bot_y)
                torso.closeSubpath()
                painter.drawPath(torso)
        else:
            box = _MOCK_SINGLE_FACE
            head_w = min(fw * (box[2] - box[0]), fh * (box[3] - box[1]) * 0.88)
            head_h = fh * (box[3] - box[1]) * 0.90
            head_rect = QRectF(0.0, 0.0, head_w, head_h)
            head_rect.moveCenter(QPointF(frame.center().x(), frame.top() + fh * (box[1] + box[3]) * 0.48))
            painter.drawEllipse(head_rect)
            torso = QPainterPath()
            torso.moveTo(frame.left() + fw * 0.18, frame.top() + fh * 0.93)
            torso.quadTo(frame.left() + fw * 0.20, frame.top() + fh * 0.56, frame.left() + fw * 0.39, frame.top() + fh * 0.50)
            torso.lineTo(frame.left() + fw * 0.61, frame.top() + fh * 0.50)
            torso.quadTo(frame.left() + fw * 0.80, frame.top() + fh * 0.56, frame.left() + fw * 0.82, frame.top() + fh * 0.93)
            torso.closeSubpath()
            painter.drawPath(torso)

    def paintEvent(self, _event) -> None:
        t = theme_manager().tokens
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
            | QPainter.RenderHint.TextAntialiasing
        )
        viewport = QRectF(self.rect())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(t["bg_alt_row"]))
        painter.drawRoundedRect(viewport, RADIUS["lg"], RADIUS["lg"])

        frame = self.frame_rect_for(viewport)
        if frame.isEmpty():
            return

        painter.save()
        clip = QPainterPath()
        clip.addRoundedRect(frame, 8, 8)
        painter.setClipPath(clip)

        if not self.image.isNull():
            painter.fillRect(frame, QColor(t["bg_surface"]))
            iw, ih = self.image.width(), self.image.height()
            if iw > 0 and ih > 0:
                fit = self.reframe == "fit_original"
                factor = min(frame.width() / iw, frame.height() / ih) if fit else max(frame.width() / iw, frame.height() / ih)
                target = QRectF(0.0, 0.0, iw * factor, ih * factor)
                target.moveCenter(frame.center())
                painter.drawImage(target, self.image)
        else:
            self._paint_speaker_silhouette(painter, frame)

        fw, fh = frame.width(), frame.height()

        if self.reframe == "split_screen":
            painter.setPen(QPen(QColor(t["brand_accent"]), 1.0, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(frame.left(), frame.center().y()), QPointF(frame.right(), frame.center().y()))

        # Face-safe zones
        face_pen = QPen(QColor("#5EC2FF" if self.avoid_faces else "#7D8599"), 1.2, Qt.PenStyle.DashLine)
        face_font = QFont(self.font())
        face_font.setPixelSize(10)
        face_font.setWeight(QFont.Weight.Medium)
        for idx_f, fbox in enumerate(self._face_boxes()):
            face_rect = QRectF(
                frame.left() + fw * fbox[0],
                frame.top() + fh * fbox[1],
                fw * (fbox[2] - fbox[0]),
                fh * (fbox[3] - fbox[1]),
            )
            painter.setPen(face_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(face_rect, 6, 6)
            if idx_f == 0:
                painter.setFont(face_font)
                draw_vector_text(
                    painter,
                    QRectF(face_rect.left() + 2, max(frame.top() + 2, face_rect.top() - 15), max(72.0, face_rect.width()), 14.0),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    "Face Zone" if self.avoid_faces else "Face Zone (Ignored)",
                    color=face_pen.color(),
                )

        # Platform Safe-Area UI Guides (portrait & aspect-aware preview overlay)
        if self.show_safe_area:
            safe = PLATFORM_SAFE_AREAS.get(self.safe_platform, PLATFORM_SAFE_AREAS["all"])
            is_portrait = self.resolution[1] >= self.resolution[0]
            top_frac = safe.top if is_portrait else 0.06
            bot_frac = safe.bottom if is_portrait else 0.11
            right_frac = safe.right if is_portrait else 0.06
            left_frac = safe.left if is_portrait else 0.04
            right_rail_top = safe.right_rail_top if is_portrait else 0.35

            danger_fill = QColor(229, 57, 53, 42)
            danger_pen = QPen(QColor(255, 90, 79, 145), 1.0, Qt.PenStyle.DashLine)
            top_h = fh * top_frac
            bot_h = fh * bot_frac
            bot_top = frame.bottom() - bot_h
            right_w = fw * right_frac
            rail_y = frame.top() + fh * right_rail_top
            painter.fillRect(QRectF(frame.left(), frame.top(), fw, top_h), danger_fill)
            painter.fillRect(QRectF(frame.left(), bot_top, fw, bot_h), danger_fill)
            painter.fillRect(
                QRectF(frame.right() - right_w, rail_y, right_w, max(0.0, bot_top - rail_y)),
                danger_fill,
            )

            safe_box = QRectF(
                frame.left() + fw * left_frac,
                frame.top() + top_h,
                fw * (1.0 - left_frac - right_frac),
                max(20.0, fh - top_h - bot_h),
            )
            painter.setPen(danger_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(safe_box)

            guide_font = QFont(self.font())
            guide_font.setPixelSize(10)
            guide_font.setWeight(QFont.Weight.Medium)
            painter.setFont(guide_font)
            guide_color = QColor("#FFB4AE")
            if top_h >= 16:
                draw_vector_text(
                    painter,
                    QRectF(frame.left() + 8, frame.top() + 2, fw - 16, max(14.0, top_h - 4)),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    f"{safe.label} · Safe Area",
                    color=guide_color,
                )
            if bot_h >= 18:
                draw_vector_text(
                    painter,
                    QRectF(frame.left() + 8, bot_top + 3, fw - 16, 16),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    "Platform UI Zone",
                    color=guide_color,
                )

        # User requested Y hairline when face-avoidance shifted resolved position
        if self.captions_enabled and abs(self.resolved_y - self.caption_position) > 0.01:
            pref_py = frame.top() + fh * self.caption_position
            painter.setPen(QPen(QColor(255, 255, 255, 90), 1.0, Qt.PenStyle.DotLine))
            painter.drawLine(QPointF(frame.left() + 8, pref_py), QPointF(frame.right() - 8, pref_py))

        template = TEMPLATES.get(self.template) if self.captions_enabled else None
        if template:
            w_res, h_res = self.resolution
            if w_res <= 0 or h_res <= 0:
                w_res, h_res = 1080, 1920
            box_w_norm, box_h_norm = estimate_caption_bbox(template.sample, template, w_res, h_res)
            cap_w, cap_h = fw * box_w_norm, fh * box_h_norm
            cap_cy = frame.top() + fh * self.resolved_y

            font = QFont(template_font(template))
            font.setBold(template.bold or template.uppercase)
            ref_dim = min(fw * 1.45, fh)
            px_size = max(10, min(24, round(template.size * ref_dim / 1000.0)))
            font.setPixelSize(px_size)
            painter.setFont(font)
            sample = template.sample.upper() if template.uppercase else template.sample
            while painter.fontMetrics().horizontalAdvance(sample) > fw * 0.84 and px_size > 8:
                px_size -= 1
                font.setPixelSize(px_size)
                painter.setFont(font)

            fm = painter.fontMetrics()
            tw = fm.horizontalAdvance(sample)
            tx = frame.left() + (fw * 0.08 if (template.alignment in (1, 4, 7)) else (fw - tw) * 0.5)
            baseline = cap_cy + (fm.ascent() - fm.descent()) * 0.5
            shape = QPainterPath()
            shape.addText(tx, baseline, font, sample)

            if template.effect in {"box", "podcast"}:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(template.accent))
                painter.drawRoundedRect(shape.boundingRect().adjusted(-5, -3, 5, 3), 3, 3)
            elif template.effect == "glow":
                glow = QColor(template.accent)
                glow.setAlpha(110)
                painter.strokePath(shape, QPen(glow, 4))

            fill = QColor(template.accent if template.effect in {"emphasis", "karaoke"} else template.primary)
            if template.effect == "gradient":
                grad = QLinearGradient(tx, 0, tx + tw, 0)
                grad.setColorAt(0, QColor(template.primary))
                grad.setColorAt(1, QColor(template.accent))
                fill = grad
            outline = QPen(
                QColor(t["bg_player"]),
                max(1.0, template.outline * 0.25),
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
            painter.strokePath(shape, outline)
            painter.fillPath(shape, fill)

            guide_x = frame.left() + (fw * 0.065 if template.alignment in (1, 4, 7) else (fw - cap_w) * 0.5)
            guide_rect = QRectF(guide_x, cap_cy - cap_h * 0.5, cap_w, cap_h)
            painter.setPen(QPen(QColor("#5FE3B4" if not self.shifted_by_face else "#FFD45A"), 1.0, Qt.PenStyle.SolidLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(guide_rect, 4, 4)
        painter.restore()

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(t["border_strong"]), 1.0))
        painter.drawRoundedRect(frame.adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
