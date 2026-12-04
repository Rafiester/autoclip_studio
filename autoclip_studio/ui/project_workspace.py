"""Native Project-only layout and selection controls."""
from __future__ import annotations

import sys
from collections.abc import Callable

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QIcon, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QBoxLayout, QButtonGroup, QComboBox, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from ..captions import TEMPLATES, template_font
from .icons import lucide_icon
from .motion import prefers_reduced_motion
from .theme import RADIUS, SPACING, TYPOGRAPHY, theme_manager
from .vector_text import VectorLabel, draw_vector_text


class SourceHeroPreview(QWidget):
    """Full-width source video thumbnail preview with theme-aware loading spinner and proportional high-DPI scaling."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(210)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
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
        clip.addRoundedRect(bounds, 10, 10)
        painter.save()
        painter.setClipPath(clip)
        painter.fillRect(bounds, QColor(t["bg_elevated"]))

        if not self.image.isNull():
            iw, ih = self.image.width(), self.image.height()
            if iw > 0 and ih > 0:
                scale = min(bounds.width() / iw, bounds.height() / ih)
                target = QRectF(0.0, 0.0, iw * scale, ih * scale)
                target.moveCenter(bounds.center())
                painter.drawImage(target, self.image)
        else:
            cx = bounds.center().x()
            cy = bounds.center().y()
            if self.loading:
                spinner_rect = QRectF(cx - 14.0, cy - 34.0, 28.0, 28.0)
                track_pen = QPen(QColor(t["border_subtle"]), 2.5)
                track_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                painter.setPen(track_pen)
                painter.drawArc(spinner_rect, 0, 360 * 16)
                arc_pen = QPen(QColor(t["brand_accent"]), 2.5)
                arc_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                painter.setPen(arc_pen)
                painter.drawArc(spinner_rect, self._spinner_angle * 16, 250 * 16)
            else:
                icon_size = 28
                icon_pm = lucide_icon("image", t["text_supporting"], icon_size).pixmap(
                    QSize(icon_size, icon_size), self.devicePixelRatioF()
                )
                painter.drawPixmap(int(round(cx - icon_size / 2.0)), int(round(cy - 34)), icon_pm)

            title_font = QFont(self.font())
            title_font.setPixelSize(14)
            title_font.setWeight(QFont.Weight.Medium)
            painter.setFont(title_font)
            draw_vector_text(
                painter,
                QRectF(bounds.left() + 16, cy + 2, bounds.width() - 32, 22),
                Qt.AlignmentFlag.AlignCenter,
                "Video preview",
                color=QColor(t["text_secondary"]),
            )

            sub_font = QFont(self.font())
            sub_font.setPixelSize(12)
            sub_font.setWeight(QFont.Weight.Normal)
            painter.setFont(sub_font)
            draw_vector_text(
                painter,
                QRectF(bounds.left() + 16, cy + 24, bounds.width() - 32, 20),
                Qt.AlignmentFlag.AlignCenter,
                self.status_text or "Load a video to preview",
                color=QColor(t["text_supporting"]),
            )

        painter.restore()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(t["border_subtle"]), 1.0))
        painter.drawRoundedRect(bounds, 10, 10)


class ResponsiveSubtitleRow(QWidget):
    """Side-by-side two-column subtitle checkboxes on wide windows, stacking cleanly on narrow windows."""

    def __init__(self, left_widget: QWidget, right_widget: QWidget, *, breakpoint: int = 460) -> None:
        super().__init__(objectName="projectSubtitleRow")
        self.setStyleSheet("QWidget#projectSubtitleRow { background: transparent; }")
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
        self.grid.setContentsMargins(SPACING["md"], SPACING["ms"], SPACING["md"], SPACING["ms"])
        self.grid.setHorizontalSpacing(SPACING["ms"])
        self.grid.setVerticalSpacing(SPACING["sm"])
        self.copy = QVBoxLayout()
        self.copy.setSpacing(SPACING["xs"])
        self.copy.addWidget(summary)
        self.copy.addWidget(status)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(SPACING["sm"])
        self.actions.addStretch()
        self.actions.addWidget(settings)
        self.actions.addWidget(generate)
        for button in (settings, generate):
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        settings.setMinimumHeight(generate.sizeHint().height())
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


class ProjectChoices(QWidget):
    """Visual selector backed by the existing preference and snapshot binding."""

    def __init__(self, binding: QComboBox, choices: list[tuple[str, str, str, str]],
                 icon_for: Callable[[str, str], QIcon], *, formats: bool = False) -> None:
        super().__init__()
        self.binding = binding
        self.icon_for = icon_for
        self.formats = formats
        self._choice_height = 64 if formats else 62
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
            if formats:
                row = QHBoxLayout(button)
                row.setContentsMargins(SPACING["ms"], 6, SPACING["ms"], 6)
                row.setSpacing(SPACING["ms"])
                picture = QLabel()
                picture.setFixedSize(32, 32)
                picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
                picture.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                row.addWidget(picture, 0, Qt.AlignmentFlag.AlignVCenter)

                text_col = QVBoxLayout()
                text_col.setContentsMargins(0, 0, 0, 0)
                text_col.setSpacing(2)
                text_col.addStretch(1)
                text_col.addWidget(self._label(title, "projectChoiceTitle", wrap=False))
                text_col.addWidget(self._label(sub_line, "projectChoiceDetail", wrap=False))
                text_col.addStretch(1)
                row.addLayout(text_col, 1)

                indicator = QLabel()
                indicator.setFixedSize(14, 14)
                indicator.setAlignment(Qt.AlignmentFlag.AlignCenter)
                indicator.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                row.addWidget(indicator, 0, Qt.AlignmentFlag.AlignVCenter)
                self.cards[value] = (button, picture, icon, indicator)
            else:
                layout = QVBoxLayout(button)
                layout.setContentsMargins(SPACING["ms"], SPACING["sm"], SPACING["ms"], SPACING["sm"])
                layout.setSpacing(SPACING["xs"])
                top = QHBoxLayout()
                top.setSpacing(SPACING["sm"])
                picture = QLabel()
                picture.setFixedSize(16, 16)
                picture.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                top.addWidget(picture)
                top.addWidget(self._label(title, "projectChoiceTitle"), 1)
                layout.addLayout(top)
                layout.addWidget(self._label(detail, "projectChoiceDetail"))
                layout.addStretch()
                self.cards[value] = (button, picture, icon, None)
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
            color = tokens["brand_accent"] if selected else tokens["text_secondary"]
            icon_sz = 32 if self.formats else 16
            pic.setPixmap(self.icon_for(icon, color).pixmap(QSize(icon_sz, icon_sz), pic.devicePixelRatioF()))
            if indicator is not None:
                if selected:
                    indicator.setStyleSheet(
                        f"background: {tokens['brand_primary']}; border: 2px solid {tokens['brand_accent']}; border-radius: 7px;"
                    )
                else:
                    indicator.setStyleSheet(
                        f"background: transparent; border: 1.5px solid {tokens['border_strong']}; border-radius: 7px;"
                    )

    def resizeEvent(self, event) -> None:
        width = event.size().width()
        columns = (2 if width >= 500 else 1) if self.formats else 2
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
        t = theme_manager().tokens
        # Windows Qt applies the shared QPushButton minimum during stylesheet polish.
        # Keep the approved tile height, including its one-pixel borders.
        min_height = f"min-height: {self._choice_height - 2}px;" if sys.platform == "win32" else ""
        self.setStyleSheet(f"""
            QPushButton#projectChoice {{
                background: {t['bg_elevated']}; border: 1px solid {t['border_subtle']};
                border-radius: {RADIUS['md']}px; padding: 0; {min_height}
            }}
            QPushButton#projectChoice:hover {{ background: {t['bg_hover']}; }}
            QPushButton#projectChoice:checked {{
                background: {t['brand_tint']}; border-color: {t['brand_accent']};
            }}
            QPushButton#projectChoice:focus {{ border: 2px solid {t['brand_accent']}; }}
            QPushButton#projectChoice:checked:hover {{ background: {t['brand_tint_hover']}; }}
            QLabel#projectChoiceTitle {{ color: {t['text_primary']}; font-weight: 500; background: transparent; }}
            QLabel#projectChoiceResolution {{ color: {t['text_primary']}; font-size: 12px; font-weight: 500; background: transparent; }}
            QLabel#projectChoiceDetail {{ color: {t['text_secondary']}; font-size: {TYPOGRAPHY['secondary'][0]}px; background: transparent; }}
        """)
        self.sync()


class OutputComposition(QWidget):
    """A clean, proportional still preview driven by loaded source artwork and project controls."""

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumHeight(236)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAccessibleName("Illustrative output preview")
        self.image = QImage()
        self.resolution = (1080, 1920)
        self.template = ""
        self.reframe = "auto"
        self.caption_position = .73
        theme_manager().theme_changed.connect(self.update)

    def sizeHint(self) -> QSize:
        return QSize(310, 236)

    def configure(self, image: QImage, resolution: tuple[int, int], template: str,
                  reframe: str, caption_position: float) -> None:
        self.image = image
        self.resolution = resolution
        self.template = template
        self.reframe = reframe
        self.caption_position = caption_position
        self.update()

    def frame_rect_for(self, bounds: QRectF) -> QRectF:
        """Return the centered proportional output frame inside bounds with comfortable padding."""
        w, h = self.resolution
        if w <= 0 or h <= 0:
            return QRectF()
        pad_x = 16.0
        pad_y = 12.0
        avail_w = max(0.0, bounds.width() - pad_x * 2)
        avail_h = max(0.0, bounds.height() - pad_y * 2)
        scale = min(avail_w / w, avail_h / h)
        if scale <= 0:
            return QRectF()
        frame = QRectF(0.0, 0.0, w * scale, h * scale)
        frame.moveCenter(bounds.center())
        return frame

    def paintEvent(self, _event) -> None:
        t = theme_manager().tokens
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
            | QPainter.RenderHint.TextAntialiasing
        )
        viewport = QRectF(self.rect())
        # Single clean neutral preview surface (no nested outer box border)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(t["bg_elevated"]))
        painter.drawRoundedRect(viewport, 10, 10)

        frame = self.frame_rect_for(viewport)
        if frame.isEmpty():
            return

        painter.save()
        clip = QPainterPath()
        clip.addRoundedRect(frame, 6, 6)
        painter.setClipPath(clip)
        painter.fillRect(frame, QColor(t["bg_surface"]))

        if not self.image.isNull():
            iw, ih = self.image.width(), self.image.height()
            if iw > 0 and ih > 0:
                fit = self.reframe == "fit_original"
                factor = min(frame.width() / iw, frame.height() / ih) if fit else max(frame.width() / iw, frame.height() / ih)
                target = QRectF(0.0, 0.0, iw * factor, ih * factor)
                target.moveCenter(frame.center())
                painter.drawImage(target, self.image)

        if self.reframe == "split_screen":
            painter.setPen(QPen(QColor(t["brand_accent"]), 1.0, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(frame.left(), frame.center().y()), QPointF(frame.right(), frame.center().y()))

        template = TEMPLATES.get(self.template)
        if template:
            font = painter.font()
            font.setFamily(template_font(template))
            font.setBold(template.bold or template.uppercase)
            # Scale proportionally from output frame while keeping readable bounds across all 5 ratios
            ref_dim = min(frame.width() * 1.45, frame.height())
            px_size = max(10, min(26, round(template.size * ref_dim / 1000.0)))
            font.setPixelSize(px_size)
            sample = template.sample.upper() if template.uppercase else template.sample
            shape = QPainterPath()
            shape.addText(0, 0, font, sample)
            bounds = shape.boundingRect()
            # Keep comfortable horizontal & vertical safe margins inside the actual output frame
            safe_w = max(12.0, frame.width() * 0.84)
            shrink = min(1.0, safe_w / max(1.0, bounds.width()))
            scaled_h = bounds.height() * shrink
            margin_y = max(8.0, frame.height() * 0.08)
            raw_y = frame.top() + frame.height() * self.caption_position
            clamped_y = max(
                frame.top() + margin_y + scaled_h / 2.0,
                min(frame.bottom() - margin_y - scaled_h / 2.0, raw_y),
            )
            painter.save()
            painter.translate(frame.center().x(), clamped_y)
            painter.scale(shrink, shrink)
            painter.translate(-bounds.center())
            outline = QPen(
                QColor("#17171B"),
                max(1.0, template.outline * 0.28),
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
            painter.strokePath(shape, outline)
            fill = template.accent if template.effect in {"glow", "emphasis", "karaoke"} else template.primary
            painter.fillPath(shape, QColor(fill))
            painter.restore()
        painter.restore()

        # Subtle single boundary distinguishing the actual output frame
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(t["border_strong"]), 1.0))
        painter.drawRoundedRect(frame.adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)
