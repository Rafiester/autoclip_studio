"""CapCut-inspired SaaS Settings modal dialog with two-column master-detail navigation."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .icons import lucide_icon
from .motion import AnimatedHoverButton
from .style import install_global_wheel_protection
from .theme import RADIUS, theme_manager
from .vector_text import draw_vector_text, elided_vector_text


@dataclass(frozen=True, slots=True)
class SettingsCategorySpec:
    key: str
    label: str
    icon: str
    description: str
    explicit_save: bool = True
    footer_note: str = "Click Save Changes to persist updates made in this category."
    secondary_action_label: str = ""
    secondary_action: Callable[[], None] | None = None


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
        r = float(RADIUS["md"])
        if active:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t["brand_selected_bg"]))
            painter.drawRoundedRect(bg_rect, r, r)
        elif hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t["bg_nav_hover"]))
            painter.drawRoundedRect(bg_rect, r, r)

        if self.hasFocus():
            painter.setPen(QPen(QColor(t["focus_ring"]), 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(bg_rect.adjusted(0.5, 0.5, -0.5, -0.5), r, r)

        # Left accent indicator bar for active category
        if active:
            bar_rect = QRectF(3.0, 9.0, 3.0, self.height() - 18.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t["brand_primary"]))
            painter.drawRoundedRect(bar_rect, 1.5, 1.5)

        icon_size = 18
        icon_x = 14
        icon_y = int(round((self.height() - icon_size) / 2.0))
        icon_color = t["brand_selected_fg"] if active else (t["text_primary"] if hovered else t["text_secondary"])
        pm = lucide_icon(self.spec.icon, icon_color, icon_size).pixmap(
            QSize(icon_size, icon_size), self.devicePixelRatioF()
        )
        painter.drawPixmap(icon_x, icon_y, pm)

        text_x = icon_x + icon_size + 11
        text_w = max(0, self.width() - text_x - 10)
        font = QFont(self.font())
        font.setPixelSize(14)
        font.setWeight(QFont.Weight.Medium if active else QFont.Weight.Normal)
        painter.setFont(font)
        text_color = t["brand_selected_fg"] if active else (t["text_primary"] if hovered else t["text_secondary"])
        elided = elided_vector_text(font, self.spec.label, Qt.TextElideMode.ElideRight, text_w)
        draw_vector_text(
            painter,
            QRectF(text_x, 0, text_w, self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            elided,
            color=QColor(text_color),
        )
        painter.end()


class SettingsDialog(QDialog):
    """Dedicated CapCut-inspired frameless SaaS modal Settings dialog with master-detail layout."""

    category_changed = Signal(str)

    PREFERRED_WIDTH = 1000
    PREFERRED_HEIGHT = 700
    MIN_WIDTH = 720
    MIN_HEIGHT = 500
    _SHADOW_MARGIN = 12

    def __init__(
        self,
        categories: list[tuple[SettingsCategorySpec, QWidget, Callable[[], object] | None]],
        *,
        on_category_activated: Callable[[str], None] | None = None,
        on_discard: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        install_global_wheel_protection()
        self.setObjectName("settingsModalDialog")
        self.setWindowTitle("Settings — AutoClip Studio")
        self.setModal(True)
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.FramelessWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self._specs_by_key: dict[str, SettingsCategorySpec] = {}
        self._save_handlers: dict[str, Callable[[], object] | None] = {}
        self._index_by_key: dict[str, int] = {}
        self._buttons_by_key: dict[str, _SettingsCategoryButton] = {}
        self._dirty_by_key: dict[str, bool] = {}
        self._on_category_activated = on_category_activated
        self._on_discard = on_discard
        self._active_key: str = categories[0][0].key if categories else "settings.general"
        self._drag_origin: QPoint | None = None
        self._drag_press_global: QPoint | None = None
        self._bypass_unsaved_prompt = False

        self._apply_responsive_size()

        root_wrap = QVBoxLayout(self)
        root_wrap.setContentsMargins(
            self._SHADOW_MARGIN, self._SHADOW_MARGIN, self._SHADOW_MARGIN, self._SHADOW_MARGIN,
        )
        root_wrap.setSpacing(0)

        self.shell = QFrame(objectName="settingsModalShell")
        root_wrap.addWidget(self.shell)

        outer = QVBoxLayout(self.shell)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 1. Fixed draggable modal header with single close X button
        self.header_host = QFrame(objectName="settingsModalHeader")
        self.header_host.installEventFilter(self)
        header_lay = QHBoxLayout(self.header_host)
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
        outer.addWidget(self.header_host)

        outer.addWidget(QFrame(objectName="divider"))

        # 2. Master-detail body
        body_host = QWidget(objectName="settingsModalBody")
        body_lay = QHBoxLayout(body_host)
        body_lay.setContentsMargins(0, 0, 0, 0)
        body_lay.setSpacing(0)

        # Left category rail (compact, never wraps)
        self.nav_rail = QFrame(objectName="settingsNavRail")
        self.nav_rail.setFixedWidth(208)
        rail_lay = QVBoxLayout(self.nav_rail)
        rail_lay.setContentsMargins(10, 12, 10, 12)
        rail_lay.setSpacing(5)

        self._btn_group = QButtonGroup(self)
        self._btn_group.setExclusive(True)

        self.detail_stack = QStackedWidget(objectName="settingsDetailStack")

        for idx, (spec, page_widget, save_cb) in enumerate(categories):
            self._specs_by_key[spec.key] = spec
            self._save_handlers[spec.key] = save_cb
            self._index_by_key[spec.key] = idx
            self._dirty_by_key[spec.key] = False

            btn = _SettingsCategoryButton(spec, self.nav_rail)
            btn.clicked.connect(lambda _c=False, k=spec.key: self.select_category(k))
            self._btn_group.addButton(btn)
            rail_lay.addWidget(btn)
            self._buttons_by_key[spec.key] = btn

            page_widget.setMinimumWidth(0)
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

        self.footer_divider = QFrame(objectName="divider")
        outer.addWidget(self.footer_divider)

        # 3. Pinned footer (shown only on editable pages with actions)
        self.footer_host = QFrame(objectName="settingsModalFooter")
        footer_lay = QHBoxLayout(self.footer_host)
        footer_lay.setContentsMargins(24, 12, 24, 12)
        footer_lay.setSpacing(10)

        self.footer_note_label = QLabel("", objectName="muted")
        self.footer_note_label.setWordWrap(True)
        footer_lay.addWidget(self.footer_note_label, 1)

        t = theme_manager().tokens
        self.secondary_btn = AnimatedHoverButton("", objectName="subtle", accent_color=t["brand_primary"])
        self.secondary_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.secondary_btn.clicked.connect(self._run_secondary_action)
        self.secondary_btn.setVisible(False)
        footer_lay.addWidget(self.secondary_btn)

        self.save_btn = AnimatedHoverButton("Save Changes", objectName="primary", accent_color=t["brand_primary"])
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.clicked.connect(self._save_active_category)
        footer_lay.addWidget(self.save_btn)
        outer.addWidget(self.footer_host)

        self.apply_theme()
        if categories:
            self.select_category(categories[0][0].key)

    def _apply_responsive_size(self) -> None:
        pad = self._SHADOW_MARGIN * 2
        screen = (self.parentWidget().screen() if self.parentWidget() is not None else None) or self.screen() or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            target_w = min(self.PREFERRED_WIDTH + pad, max(self.MIN_WIDTH, int(avail.width() * 0.90)))
            target_h = min(self.PREFERRED_HEIGHT + pad, max(self.MIN_HEIGHT, int(avail.height() * 0.88)))
            self.setMinimumSize(
                min(self.MIN_WIDTH, max(620, avail.width() - 24)),
                min(self.MIN_HEIGHT, max(440, avail.height() - 24)),
            )
            self.resize(target_w, target_h)
        else:
            self.setMinimumSize(self.MIN_WIDTH, self.MIN_HEIGHT)
            self.resize(self.PREFERRED_WIDTH + pad, self.PREFERRED_HEIGHT + pad)

    def center_on_parent(self) -> None:
        parent = self.parentWidget()
        screen = (parent.screen() if parent is not None else None) or self.screen() or QApplication.primaryScreen()
        if parent is not None and parent.isVisible():
            center_pt = parent.frameGeometry().center()
        elif screen is not None:
            center_pt = screen.availableGeometry().center()
        else:
            return
        x = center_pt.x() - self.width() // 2
        y = center_pt.y() - self.height() // 2
        if screen is not None:
            avail = screen.availableGeometry()
            x = max(avail.left(), min(x, avail.right() - self.width() + 1))
            y = max(avail.top(), min(y, avail.bottom() - self.height() + 1))
        self.move(x, y)

    def showEvent(self, event) -> None:
        self._apply_responsive_size()
        self.center_on_parent()
        super().showEvent(event)

    def eventFilter(self, watched, event: QEvent) -> bool:
        if watched is self.header_host:
            etype = event.type()
            if etype == QEvent.Type.MouseButtonPress and isinstance(event, QMouseEvent):
                if event.button() == Qt.MouseButton.LeftButton:
                    child = self.header_host.childAt(event.position().toPoint())
                    if child is not self.close_icon_btn:
                        handle = self.windowHandle()
                        if handle is not None and handle.startSystemMove():
                            return True
                        self._drag_origin = self.pos()
                        self._drag_press_global = event.globalPosition().toPoint()
                        return True
            elif etype == QEvent.Type.MouseMove and isinstance(event, QMouseEvent):
                if self._drag_origin is not None and self._drag_press_global is not None and (event.buttons() & Qt.MouseButton.LeftButton):
                    delta = event.globalPosition().toPoint() - self._drag_press_global
                    self.move(self._drag_origin + delta)
                    return True
            elif etype == QEvent.Type.MouseButtonRelease:
                self._drag_origin = None
                self._drag_press_global = None
        return super().eventFilter(watched, event)

    @property
    def active_category(self) -> str:
        return self._active_key

    def set_category_dirty(self, key: str, dirty: bool = True) -> None:
        if key not in self._specs_by_key:
            return
        self._dirty_by_key[key] = bool(dirty)
        if key == self._active_key:
            self._sync_footer()

    def mark_all_clean(self) -> None:
        for k in list(self._dirty_by_key):
            self._dirty_by_key[k] = False
        self._sync_footer()

    def has_unsaved_changes(self) -> bool:
        return any(
            self._dirty_by_key.get(k, False)
            and self._specs_by_key[k].explicit_save
            and self._save_handlers.get(k) is not None
            for k in self._specs_by_key
        )

    def force_close(self) -> None:
        self._bypass_unsaved_prompt = True
        try:
            super().reject()
        finally:
            self._bypass_unsaved_prompt = False

    def _sync_footer(self) -> None:
        spec = self._specs_by_key.get(self._active_key)
        if spec is None:
            return
        has_secondary = bool(spec.secondary_action_label and spec.secondary_action is not None)
        has_save = bool(spec.explicit_save and self._save_handlers.get(self._active_key) is not None)
        show_footer = has_save or has_secondary
        self.footer_divider.setVisible(show_footer)
        self.footer_host.setVisible(show_footer)
        if not show_footer:
            return
        is_dirty = bool(self._dirty_by_key.get(self._active_key, False))
        self.footer_note_label.setText(
            "You have unsaved changes." if (has_save and is_dirty) else spec.footer_note
        )
        self.secondary_btn.setText(spec.secondary_action_label if has_secondary else "")
        self.secondary_btn.setVisible(has_secondary)
        self.secondary_btn.setEnabled(has_secondary)
        self.save_btn.setVisible(has_save)
        self.save_btn.setEnabled(has_save and is_dirty)

    def select_category(self, key: str) -> None:
        if key not in self._index_by_key:
            return
        self._active_key = key
        self.detail_stack.setCurrentIndex(self._index_by_key[key])
        if key in self._buttons_by_key:
            self._buttons_by_key[key].setChecked(True)
        self._sync_footer()
        if self._on_category_activated is not None:
            self._on_category_activated(key)
        self.category_changed.emit(key)

    def _run_secondary_action(self) -> None:
        spec = self._specs_by_key.get(self._active_key)
        if spec is not None and spec.secondary_action is not None:
            spec.secondary_action()

    def _save_category(self, key: str) -> bool:
        handler = self._save_handlers.get(key)
        if handler is None:
            return True
        res = handler()
        if res is False:
            return False
        self._dirty_by_key[key] = False
        if key == self._active_key:
            self._sync_footer()
        return True

    def _save_active_category(self) -> None:
        self._save_category(self._active_key)

    def reject(self) -> None:
        parent = self.parentWidget()
        parent_closing = bool(parent is not None and getattr(parent, "closing", False))
        if not self._bypass_unsaved_prompt and not parent_closing and self.has_unsaved_changes():
            box = QMessageBox(self)
            box.setWindowTitle("Unsaved Changes")
            box.setIcon(QMessageBox.Icon.Warning)
            box.setText("You have unsaved changes in Settings.")
            box.setInformativeText("Save your changes before closing, or discard them?")
            save_btn = box.addButton("Save Changes", QMessageBox.ButtonRole.AcceptRole)
            discard_btn = box.addButton("Discard", QMessageBox.ButtonRole.DestructiveRole)
            cancel_btn = box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(save_btn)
            box.exec()
            clicked = box.clickedButton()
            if clicked is cancel_btn or clicked is None:
                return
            if clicked is save_btn:
                for key in list(self._dirty_by_key):
                    if self._dirty_by_key.get(key):
                        if not self._save_category(key):
                            return
            elif clicked is discard_btn:
                self.mark_all_clean()
                if self._on_discard is not None:
                    self._on_discard()
        super().reject()

    def apply_theme(self, _resolved: str = "") -> None:
        t = theme_manager().tokens
        self.close_icon_btn.setIcon(lucide_icon("x", t["text_secondary"], 16))
        for btn in (self.secondary_btn, self.save_btn):
            btn.set_accent_color(t["brand_primary"])
        for btn in self._buttons_by_key.values():
            btn.update()
        self.nav_rail.update()
        self.update()
