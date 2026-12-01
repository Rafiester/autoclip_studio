"""Native Project-only layout and selection controls."""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QBoxLayout, QButtonGroup, QComboBox, QGridLayout, QHBoxLayout,
    QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from ..captions import TEMPLATES
from .icons import lucide_icon
from .theme import theme_manager


class ResponsiveProjectPair(QWidget):
    def __init__(self, controls: QWidget, preview: QWidget) -> None:
        super().__init__()
        self.columns = QBoxLayout(QBoxLayout.Direction.TopToBottom, self)
        self.columns.setContentsMargins(0, 0, 0, 0)
        self.columns.setSpacing(12)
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
                 icon_for: Callable[[str, str], QIcon], *, columns: int = 2) -> None:
        super().__init__()
        self.binding = binding
        self.icon_for = icon_for
        self.cards = {}
        self.group = QButtonGroup(self)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(7)
        for col in range(columns):
            grid.setColumnStretch(col, 1)
        for idx, (value, title, detail, icon) in enumerate(choices):
            button = QPushButton(objectName="projectChoice")
            button.setCheckable(True)
            button.setAccessibleName(title)
            button.setAccessibleDescription(detail)
            button.setToolTip(detail)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.group.addButton(button)
            button.clicked.connect(lambda _checked=False, key=value: binding.setCurrentIndex(binding.findData(key)))
            layout = QVBoxLayout(button)
            layout.setContentsMargins(10, 8, 10, 8)
            layout.setSpacing(3)
            top = QHBoxLayout()
            top.setSpacing(6)
            picture = QLabel()
            picture.setFixedSize(16, 16)
            picture.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            top.addWidget(picture)
            top.addWidget(self._label(title, "projectChoiceTitle"), 1)
            layout.addLayout(top)
            layout.addWidget(self._label(detail, "projectChoiceDetail"))
            grid.addWidget(button, idx // columns, idx % columns)
            self.cards[value] = (button, picture, icon)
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
            pic.setPixmap(self.icon_for(icon, color).pixmap(QSize(16, 16)))

    def apply_theme(self, _resolved: str = "") -> None:
        t = theme_manager().tokens
        self.setStyleSheet(f"""
            QPushButton#projectChoice {{
                background: {t['bg_elevated']}; border: 1px solid {t['border_subtle']};
                border-radius: 8px; padding: 0; min-height: 60px;
            }}
            QPushButton#projectChoice:hover {{ background: {t['bg_hover']}; }}
            QPushButton#projectChoice:checked, QPushButton#projectChoice:focus {{
                border-color: {t['brand_accent']};
            }}
            QPushButton#projectChoice:checked {{ background: {t['bg_surface']}; }}
            QLabel#projectChoiceTitle {{ color: {t['text_primary']}; font-weight: 600; background: transparent; }}
            QLabel#projectChoiceDetail {{ color: {t['text_secondary']}; font-size: 11px; background: transparent; }}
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
            icon = lucide_icon("film", t["text_secondary"], 22).pixmap(22, 22)
            painter.drawPixmap(int(frame.center().x()) - 11, int(frame.center().y()) - 11, icon)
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
