"""Native Project-only layout and selection controls."""
from __future__ import annotations

from collections.abc import Callable
from math import lcm

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QBoxLayout, QButtonGroup, QComboBox, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from ..captions import TEMPLATES
from .theme import RADIUS, SPACING, TYPOGRAPHY, theme_manager


class ProjectActionBar(QFrame):
    def __init__(self, settings_button: QPushButton) -> None:
        super().__init__(objectName="projectActionBar")
        self.settings_button = settings_button

    def resizeEvent(self, event) -> None:
        label = "" if event.size().width() < 570 else "Settings"
        if self.settings_button.text() != label:
            self.settings_button.setText(label)
        super().resizeEvent(event)


class ResponsiveProjectPair(QWidget):
    def __init__(self, controls: QWidget, preview: QWidget) -> None:
        super().__init__()
        self.columns = QBoxLayout(QBoxLayout.Direction.TopToBottom, self)
        self.columns.setContentsMargins(0, 0, 0, 0)
        self.columns.setSpacing(SPACING["ms"])
        self.columns.addWidget(controls, 3)
        self.columns.addWidget(preview, 2)

    def resizeEvent(self, event) -> None:
        direction = (QBoxLayout.Direction.LeftToRight if event.size().width() >= 850
                     else QBoxLayout.Direction.TopToBottom)
        if self.columns.direction() != direction:
            self.columns.setDirection(direction)
            self.columns.itemAt(1).setAlignment(
                Qt.AlignmentFlag.AlignTop if direction == QBoxLayout.Direction.LeftToRight else Qt.AlignmentFlag(0)
            )
        super().resizeEvent(event)


class ProjectChoices(QWidget):
    """Visual selector backed by the existing preference and snapshot binding."""

    def __init__(self, binding: QComboBox, choices: list[tuple[str, str, str, str]],
                 icon_for: Callable[[str, str], QIcon], *, formats: bool = False) -> None:
        super().__init__()
        self.binding = binding
        self.icon_for = icon_for
        self.formats = formats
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
            button.setAccessibleDescription(detail)
            button.setToolTip(detail)
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            button.setFixedHeight(76 if formats else 68)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.group.addButton(button)
            button.clicked.connect(lambda _checked=False, key=value: binding.setCurrentIndex(binding.findData(key)))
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
            self.cards[value] = (button, picture, icon)
        self._arrange(2)
        binding.currentIndexChanged.connect(self.sync)
        theme_manager().theme_changed.connect(self.apply_theme)
        self.apply_theme()

    @staticmethod
    def _label(text: str, name: str) -> QLabel:
        label = QLabel(text, objectName=name, wordWrap=True)
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        return label

    def sync(self) -> None:
        tokens = theme_manager().tokens
        for key, (button, pic, icon) in self.cards.items():
            selected = key == self.binding.currentData()
            button.setChecked(selected)
            color = tokens["brand_accent"] if selected else tokens["text_secondary"]
            pic.setPixmap(self.icon_for(icon, color).pixmap(QSize(16, 16), pic.devicePixelRatioF()))

    def resizeEvent(self, event) -> None:
        width = event.size().width()
        columns = (5 if width >= 740 else 3 if width >= 468 else 2) if self.formats else 2
        self._arrange(columns)
        super().resizeEvent(event)

    def _arrange(self, columns: int) -> None:
        if columns == self._columns:
            return
        self._columns = columns
        buttons = [button for button, _, _ in self.cards.values()]
        for button in buttons:
            self.grid.removeWidget(button)
        # The last row shares its full width among the remaining cards.
        units = lcm(columns, len(buttons) % columns or columns)
        for index in range(self.grid.columnCount()):
            self.grid.setColumnStretch(index, 0)
        for index in range(units):
            self.grid.setColumnStretch(index, 1)
        for index, button in enumerate(buttons):
            row, column = divmod(index, columns)
            width = units // min(columns, len(buttons) - row * columns)
            self.grid.addWidget(button, row, column * width, 1, width)

    def apply_theme(self, _resolved: str = "") -> None:
        t = theme_manager().tokens
        self.setStyleSheet(f"""
            QPushButton#projectChoice {{
                background: {t['bg_elevated']}; border: 1px solid {t['border_subtle']};
                border-radius: {RADIUS['md']}px; padding: 0;
            }}
            QPushButton#projectChoice:hover {{ background: {t['bg_hover']}; }}
            QPushButton#projectChoice:checked, QPushButton#projectChoice:focus {{
                border-color: {t['brand_accent']};
            }}
            QPushButton#projectChoice:checked {{ background: {t['brand_tint']}; }}
            QPushButton#projectChoice:checked:hover {{ background: {t['brand_tint_hover']}; }}
            QLabel#projectChoiceTitle {{ color: {t['text_primary']}; font-weight: 600; background: transparent; }}
            QLabel#projectChoiceDetail {{ color: {t['text_secondary']}; font-size: {TYPOGRAPHY['secondary'][0]}px; background: transparent; }}
        """)
        self.sync()


class OutputComposition(QWidget):
    """A still illustration driven by already-loaded source artwork and project controls."""

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumHeight(300)
        self.setMaximumHeight(395)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setAccessibleName("Illustrative output preview")
        self.image = QImage()
        self.resolution = (1080, 1920)
        self.template = ""
        self.reframe = "auto"
        self.caption_position = .73
        theme_manager().theme_changed.connect(self.update)

    def sizeHint(self) -> QSize:
        return QSize(310, 360)

    def configure(self, image: QImage, resolution: tuple[int, int], template: str,
                  reframe: str, caption_position: float) -> None:
        self.image = image
        self.resolution = resolution
        self.template = template
        self.reframe = reframe
        self.caption_position = caption_position
        self.update()

    def paintEvent(self, _event) -> None:
        t = theme_manager().tokens
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        stage = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        painter.setBrush(QColor(t["bg_elevated"]))
        painter.setPen(QColor(t["border_subtle"]))
        painter.drawRoundedRect(stage, 8, 8)
        w, h = self.resolution
        scale = min((stage.width() - 28) / w, (stage.height() - 24) / h)
        if scale <= 0:
            return
        frame = QRectF(0, 0, w * scale, h * scale)
        frame.moveCenter(stage.center())
        painter.save()
        clip = QPainterPath()
        clip.addRoundedRect(frame, 5, 5)
        painter.setClipPath(clip)
        painter.fillRect(frame, QColor(t["bg_surface"]))
        if not self.image.isNull():
            iw, ih = self.image.width(), self.image.height()
            fit = self.reframe == "fit_original"
            factor = min(frame.width() / iw, frame.height() / ih) if fit else max(frame.width() / iw, frame.height() / ih)
            target = QRectF(0, 0, iw * factor, ih * factor)
            target.moveCenter(frame.center())
            painter.drawImage(target, self.image)
        else:
            self._paint_placeholder(painter, frame, QColor(t["brand_accent"]))
        if self.reframe == "split_screen":
            painter.setPen(QPen(QColor(t["brand_accent"]), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(frame.left(), frame.center().y()), QPointF(frame.right(), frame.center().y()))
        template = TEMPLATES.get(self.template)
        if template:
            font = painter.font()
            font.setFamily(template.font)
            font.setBold(template.bold or template.uppercase)
            font.setPixelSize(max(8, min(28, round(template.size * frame.height() / 1000))))
            sample = template.sample.upper() if template.uppercase else template.sample
            shape = QPainterPath()
            shape.addText(0, 0, font, sample)
            bounds = shape.boundingRect()
            shrink = min(1.0, (frame.width() - 10) / max(1.0, bounds.width()))
            painter.save()
            painter.translate(frame.center().x(), frame.top() + frame.height() * self.caption_position)
            painter.scale(shrink, shrink)
            painter.translate(-bounds.center())
            painter.setPen(QPen(QColor("#17171B"), max(1.0, template.outline * .31), Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.setBrush(QColor(template.accent if template.effect in {"glow", "emphasis", "karaoke"} else template.primary))
            painter.drawPath(shape)
            painter.restore()
        painter.restore()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QColor(t["border_subtle"]))
        painter.drawRoundedRect(frame, 5, 5)

    @staticmethod
    def _paint_placeholder(painter: QPainter, frame: QRectF, accent: QColor) -> None:
        wash = QLinearGradient(frame.topLeft(), frame.bottomRight())
        wash.setColorAt(0, QColor("#30343E"))
        wash.setColorAt(1, QColor("#171920"))
        painter.fillRect(frame, wash)
        painter.save()
        painter.translate(frame.topLeft())
        painter.scale(frame.width(), frame.height())
        backdrop = QPainterPath(QPointF(0, .70))
        backdrop.cubicTo(.37, .53, .60, .35, 1, .39)
        backdrop.lineTo(1, 1)
        backdrop.lineTo(0, 1)
        backdrop.closeSubpath()
        painter.fillPath(backdrop, QColor("#22252D"))
        painter.restore()
        guides = frame.adjusted(frame.width() * .09, frame.height() * .08,
                                -frame.width() * .09, -frame.height() * .08)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(237, 240, 247, 48), 1, Qt.PenStyle.DotLine))
        painter.drawRect(guides)
        painter.drawLine(QPointF(guides.center().x(), guides.top()), QPointF(guides.center().x(), guides.bottom()))
        painter.drawLine(QPointF(guides.left(), guides.center().y()), QPointF(guides.right(), guides.center().y()))
        painter.setPen(QPen(accent, 1.5))
        painter.drawLine(guides.topLeft(), guides.topLeft() + QPointF(min(14., guides.width() / 4), 0))
