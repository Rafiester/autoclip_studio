"""CapCut-inspired SaaS Settings modal dialog with two-column master-detail navigation."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .icons import lucide_icon
from .style import install_global_wheel_protection
from .theme import theme_manager


@dataclass(frozen=True, slots=True)
class SettingsCategorySpec:
    key: str
    label: str
    icon: str
    description: str
    explicit_save: bool = True
    footer_note: str = "Click Save Changes to persist updates made in this category."


class _SettingsCategoryButton(QPushButton):
    """Master-list category button with crisp Lucide icon and subtle red accent highlight."""

    def __init__(self, spec: SettingsCategorySpec, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.spec = spec
        self.setObjectName("settingsCategoryBtn")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(40)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(f"{spec.label} settings")
        self.setToolTip(spec.label)
        self.setText("")

    def paintEvent(self, _event) -> None:
        t = theme_manager().tokens
        active = self.isChecked()
        hovered = self.underMouse()

        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)

        bg_rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if active:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t["brand_tint"]))
            painter.drawRoundedRect(bg_rect, 10, 10)
        elif hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t["bg_nav_hover"]))
            painter.drawRoundedRect(bg_rect, 10, 10)

        if self.hasFocus():
            painter.setPen(QPen(QColor(t["brand_border_soft"] if active else t["border_strong"]), 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(bg_rect, 10, 10)

        # Left accent indicator bar for active category
        if active:
            bar_rect = QRectF(3.0, 9.0, 3.0, self.height() - 18.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t["brand_primary"]))
            painter.drawRoundedRect(bar_rect, 1.5, 1.5)

        icon_size = 16
        icon_x = 14
        icon_y = int(round((self.height() - icon_size) / 2.0))
        icon_color = t["brand_accent"] if active else (t["text_primary"] if hovered else t["text_secondary"])
        pm = lucide_icon(self.spec.icon, icon_color, icon_size).pixmap(icon_size, icon_size)
        painter.drawPixmap(icon_x, icon_y, pm)

        text_x = icon_x + icon_size + 10
        text_w = max(0, self.width() - text_x - 10)
        font = QFont(self.font())
        font.setPixelSize(13)
        font.setWeight(QFont.Weight.DemiBold if active else QFont.Weight.Medium)
        painter.setFont(font)
        text_color = t["text_primary"] if (active or hovered) else t["text_secondary"]
        painter.setPen(QColor(text_color))
        elided = painter.fontMetrics().elidedText(self.spec.label, Qt.TextElideMode.ElideRight, text_w)
        painter.drawText(
            QRect(text_x, 0, text_w, self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            elided,
        )
        painter.end()


class SettingsDialog(QDialog):
    """Dedicated SaaS modal Settings dialog with fixed header, master-detail body, and pinned footer."""

    category_changed = Signal(str)

    PREFERRED_WIDTH = 1000
    PREFERRED_HEIGHT = 700
    MIN_WIDTH = 720
    MIN_HEIGHT = 500

    def __init__(
        self,
        categories: list[tuple[SettingsCategorySpec, QWidget, Callable[[], None] | None]],
        *,
        on_category_activated: Callable[[str], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        install_global_wheel_protection()
        self.setObjectName("settingsModalDialog")
        self.setWindowTitle("Settings — AutoClip Studio")
        self.setModal(True)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)

        self._specs_by_key: dict[str, SettingsCategorySpec] = {}
        self._save_handlers: dict[str, Callable[[], None] | None] = {}
        self._index_by_key: dict[str, int] = {}
        self._buttons_by_key: dict[str, _SettingsCategoryButton] = {}
        self._on_category_activated = on_category_activated
        self._active_key: str = categories[0][0].key if categories else "settings.general"

        self._apply_responsive_size()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 1. Fixed modal header
        header_host = QFrame(objectName="settingsModalHeader")
        header_lay = QHBoxLayout(header_host)
        header_lay.setContentsMargins(24, 16, 20, 14)
        header_lay.setSpacing(12)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(2)
        self.header_title = QLabel("Settings", objectName="sectionHeading")
        self.header_subtitle = QLabel("Configure workspace preferences, AI providers, transcription, and hardware", objectName="muted")
        self.header_subtitle.setWordWrap(True)
        title_col.addWidget(self.header_title)
        title_col.addWidget(self.header_subtitle)
        header_lay.addLayout(title_col, 1)

        self.close_icon_btn = QPushButton(objectName="iconButton")
        self.close_icon_btn.setFixedSize(32, 32)
        self.close_icon_btn.setToolTip("Close Settings")
        self.close_icon_btn.setAccessibleName("Close Settings")
        self.close_icon_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_icon_btn.clicked.connect(self.reject)
        header_lay.addWidget(self.close_icon_btn, 0, Qt.AlignmentFlag.AlignTop)
        outer.addWidget(header_host)

        outer.addWidget(QFrame(objectName="divider"))

        # 2. Master-detail body
        body_host = QWidget(objectName="settingsModalBody")
        body_lay = QHBoxLayout(body_host)
        body_lay.setContentsMargins(0, 0, 0, 0)
        body_lay.setSpacing(0)

        # Left category rail
        self.nav_rail = QFrame(objectName="settingsNavRail")
        self.nav_rail.setFixedWidth(218)
        rail_lay = QVBoxLayout(self.nav_rail)
        rail_lay.setContentsMargins(14, 16, 14, 16)
        rail_lay.setSpacing(6)

        self._btn_group = QButtonGroup(self)
        self._btn_group.setExclusive(True)

        self.detail_stack = QStackedWidget(objectName="settingsDetailStack")

        for idx, (spec, page_widget, save_cb) in enumerate(categories):
            self._specs_by_key[spec.key] = spec
            self._save_handlers[spec.key] = save_cb
            self._index_by_key[spec.key] = idx

            btn = _SettingsCategoryButton(spec, self.nav_rail)
            btn.clicked.connect(lambda _c=False, k=spec.key: self.select_category(k))
            self._btn_group.addButton(btn)
            rail_lay.addWidget(btn)
            self._buttons_by_key[spec.key] = btn

            scroll = QScrollArea()
            scroll.setObjectName("settingsCategoryScroll")
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setWidget(page_widget)
            self.detail_stack.addWidget(scroll)

        rail_lay.addStretch(1)
        body_lay.addWidget(self.nav_rail)

        v_div = QFrame(objectName="verticalDivider")
        v_div.setFixedWidth(1)
        body_lay.addWidget(v_div)

        body_lay.addWidget(self.detail_stack, 1)
        outer.addWidget(body_host, 1)

        outer.addWidget(QFrame(objectName="divider"))

        # 3. Pinned footer (always visible while scrolling)
        footer_host = QFrame(objectName="settingsModalFooter")
        footer_lay = QHBoxLayout(footer_host)
        footer_lay.setContentsMargins(24, 14, 24, 14)
        footer_lay.setSpacing(10)

        self.footer_note_label = QLabel("", objectName="muted")
        self.footer_note_label.setWordWrap(True)
        footer_lay.addWidget(self.footer_note_label, 1)

        self.close_btn = QPushButton("Close")
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.clicked.connect(self.reject)
        footer_lay.addWidget(self.close_btn)

        self.save_btn = QPushButton("Save Changes", objectName="primary")
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.clicked.connect(self._save_active_category)
        footer_lay.addWidget(self.save_btn)
        outer.addWidget(footer_host)

        self.apply_theme()
        if categories:
            self.select_category(categories[0][0].key)

    def _apply_responsive_size(self) -> None:
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            target_w = min(self.PREFERRED_WIDTH, max(self.MIN_WIDTH, int(avail.width() * 0.88)))
            target_h = min(self.PREFERRED_HEIGHT, max(self.MIN_HEIGHT, int(avail.height() * 0.86)))
            self.setMinimumSize(
                min(self.MIN_WIDTH, max(620, avail.width() - 40)),
                min(self.MIN_HEIGHT, max(440, avail.height() - 40)),
            )
            self.resize(target_w, target_h)
        else:
            self.setMinimumSize(self.MIN_WIDTH, self.MIN_HEIGHT)
            self.resize(self.PREFERRED_WIDTH, self.PREFERRED_HEIGHT)

    @property
    def active_category(self) -> str:
        return self._active_key

    def select_category(self, key: str) -> None:
        if key not in self._index_by_key:
            return
        self._active_key = key
        self.detail_stack.setCurrentIndex(self._index_by_key[key])
        if key in self._buttons_by_key:
            self._buttons_by_key[key].setChecked(True)
        spec = self._specs_by_key[key]
        self.footer_note_label.setText(spec.footer_note)
        has_save = bool(spec.explicit_save and self._save_handlers.get(key) is not None)
        self.save_btn.setVisible(has_save)
        self.save_btn.setEnabled(has_save)
        if self._on_category_activated is not None:
            self._on_category_activated(key)
        self.category_changed.emit(key)

    def _save_active_category(self) -> None:
        handler = self._save_handlers.get(self._active_key)
        if handler is not None:
            handler()

    def apply_theme(self, _resolved: str = "") -> None:
        t = theme_manager().tokens
        self.close_icon_btn.setIcon(lucide_icon("x", t["text_secondary"], 16))
        for btn in self._buttons_by_key.values():
            btn.update()
        self.nav_rail.update()
        self.update()
