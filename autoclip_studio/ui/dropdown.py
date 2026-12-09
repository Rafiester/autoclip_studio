"""Unified, opaque, theme-aware global QComboBox dropdown system."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QModelIndex, QObject, QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPalette
from PySide6.QtWidgets import QComboBox, QStyle, QStyleOptionViewItem, QStyledItemDelegate, QWidget

from .icons import lucide_icon
from .theme import RADIUS, theme_manager
from .vector_text import draw_vector_text, elided_vector_text, unhinted_font_metrics

DESCRIPTION_ROLE = Qt.ItemDataRole.UserRole + 101
RECOMMENDED_ROLE = Qt.ItemDataRole.UserRole + 102

_DROPDOWN_SYSTEM_ATTR = "_autoclip_dropdown_system"


def set_combo_item_meta(
    combo: QComboBox,
    index: int,
    *,
    description: str = "",
    recommended: bool = False,
    icon_name: str = "",
    icon_color: str = "",
) -> None:
    """Attach optional description, recommended label, and Lucide icon to an existing QComboBox item."""
    if index < 0 or index >= combo.count():
        return
    if description:
        combo.setItemData(index, description, DESCRIPTION_ROLE)
        combo.setItemData(index, description, Qt.ItemDataRole.ToolTipRole)
    if recommended:
        combo.setItemData(index, True, RECOMMENDED_ROLE)
    if icon_name:
        t = theme_manager().tokens
        color = icon_color or (t["brand_primary"] if recommended else t["text_secondary"])
        combo.setItemIcon(index, lucide_icon(icon_name, color, 16))


def _sync_combo_popup_surface(combo: QComboBox) -> None:
    """Enforce fully opaque theme-aware backgrounds on the popup container, list view, and viewport."""
    t = theme_manager().tokens
    bg_popup = QColor(t["bg_popup"])
    fg_primary = QColor(t["text_primary"])
    border_col = t["border_strong"]

    view = combo.view()
    if view is None:
        return

    view.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
    view.setAutoFillBackground(True)
    v_pal = view.palette()
    for role in (QPalette.ColorRole.Base, QPalette.ColorRole.Window, QPalette.ColorRole.AlternateBase):
        v_pal.setColor(role, bg_popup)
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText, QPalette.ColorRole.ButtonText):
        v_pal.setColor(role, fg_primary)
    view.setPalette(v_pal)

    viewport = view.viewport()
    if viewport is not None:
        viewport.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        viewport.setAutoFillBackground(True)
        vp_pal = viewport.palette()
        for role in (QPalette.ColorRole.Base, QPalette.ColorRole.Window, QPalette.ColorRole.AlternateBase):
            vp_pal.setColor(role, bg_popup)
        viewport.setPalette(vp_pal)

    popup = view.window()
    if popup is not None and popup is not combo.window():
        popup.setObjectName("comboPopupContainer")
        popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        popup.setAutoFillBackground(True)
        p_pal = popup.palette()
        for role in (QPalette.ColorRole.Window, QPalette.ColorRole.Base, QPalette.ColorRole.AlternateBase):
            p_pal.setColor(role, bg_popup)
        p_pal.setColor(QPalette.ColorRole.WindowText, fg_primary)
        popup.setPalette(p_pal)
        popup.setStyleSheet(
            f"QFrame#comboPopupContainer {{"
            f" background-color: {t['bg_popup']};"
            f" border: 1px solid {border_col};"
            f" border-radius: {RADIUS['lg']}px;"
            f"}}"
        )


class _ComboPopupSyncFilter(QObject):
    """Synchronizes opaque popup palette & surface on theme changes and right before popup display."""

    def __init__(self, combo: QComboBox) -> None:
        super().__init__(combo)
        self._combo = combo
        view = combo.view()
        if view is not None:
            popup = view.window()
            if popup is not None and popup is not combo.window():
                popup.installEventFilter(self)
        theme_manager().theme_changed.connect(self._on_theme_changed)

    def _on_theme_changed(self, _resolved: str = "") -> None:
        _sync_combo_popup_surface(self._combo)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Show:
            _sync_combo_popup_surface(self._combo)
            if isinstance(watched, QWidget):
                watched.setWindowOpacity(1.0)
        return super().eventFilter(watched, event)


class RichComboDelegate(QStyledItemDelegate):
    """Paints opaque, theme-aware dropdown items with leading icons, optional descriptions, badges, and checkmarks."""

    def __init__(self, combo: QComboBox) -> None:
        super().__init__(combo)
        self._combo = combo

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        base = super().sizeHint(option, index)
        desc = str(index.data(DESCRIPTION_ROLE) or "")
        height = 50 if desc else 34
        return QSize(max(base.width() + 40, 210), height)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        t = theme_manager().tokens
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # Always paint an opaque solid row background first to prevent bleed-through or double-text ghosting.
        painter.fillRect(option.rect, QColor(t["bg_popup"]))

        rect = option.rect.adjusted(4, 2, -4, -2)
        is_enabled = bool(option.state & QStyle.StateFlag.State_Enabled)
        is_hovered = bool(option.state & QStyle.StateFlag.State_MouseOver) and is_enabled
        is_focused = bool(option.state & QStyle.StateFlag.State_Selected) and is_enabled
        is_current = index.row() == self._combo.currentIndex()

        if is_current:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t["brand_selected_bg"]))
            painter.drawRoundedRect(rect, RADIUS["md"], RADIUS["md"])
        elif is_hovered or is_focused:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t["bg_hover"]))
            painter.drawRoundedRect(rect, RADIUS["md"], RADIUS["md"])

        x_left = rect.left() + 10
        x_right = rect.right() - 10

        # Leading icon (20x20 when combo configures 20px icons, otherwise 16x16)
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        if isinstance(icon, QIcon) and not icon.isNull():
            icon_sz = max(16, min(20, self._combo.iconSize().width() or 16))
            iy = rect.top() + (rect.height() - icon_sz) // 2
            mode = QIcon.Mode.Normal if is_enabled else QIcon.Mode.Disabled
            icon.paint(painter, QRect(x_left, iy, icon_sz, icon_sz), Qt.AlignmentFlag.AlignCenter, mode)
            x_left += icon_sz + 10

        # Selected checkmark aligned to the right
        if is_current:
            chk_color = t["brand_primary"] if is_enabled else t["text_disabled"]
            chk = lucide_icon("check", chk_color, 15)
            cy = rect.top() + (rect.height() - 15) // 2
            chk.paint(painter, QRect(x_right - 15, cy, 15, 15))
            x_right -= 24

        # Optional Recommended pill
        is_rec = bool(index.data(RECOMMENDED_ROLE))
        if is_rec:
            pill_font = QFont(option.font)
            pill_font.setPixelSize(10)
            pill_font.setWeight(QFont.Weight.Normal)
            fm_pill = unhinted_font_metrics(pill_font)
            pill_txt = "Recommended"
            rec_w = int(round(fm_pill.horizontalAdvance(pill_txt))) + 14
            pill_rect = QRect(x_right - rec_w, rect.top() + 7, rec_w, 18)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t["brand_selected_bg"]))
            painter.drawRoundedRect(pill_rect, RADIUS["sm"], RADIUS["sm"])
            painter.setFont(pill_font)
            draw_vector_text(
                painter,
                pill_rect,
                Qt.AlignmentFlag.AlignCenter,
                pill_txt,
                color=QColor(t["brand_selected_fg"] if is_enabled else t["text_disabled"]),
            )
            x_right -= rec_w + 8

        title = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        desc = str(index.data(DESCRIPTION_ROLE) or "")
        if desc and title.endswith(f" · {desc}"):
            title = title[: -len(f" · {desc}")]

        title_font = QFont(option.font)
        title_font.setPixelSize(13)
        title_font.setWeight(QFont.Weight.Normal)
        painter.setFont(title_font)
        title_color = QColor(t["text_primary"] if is_enabled else t["text_disabled"])

        avail_w = max(40, x_right - x_left)
        if desc:
            title_rect = QRect(x_left, rect.top() + 5, avail_w, 20)
            elided_title = elided_vector_text(title_font, title, Qt.TextElideMode.ElideRight, avail_w)
            draw_vector_text(
                painter,
                title_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                elided_title,
                color=title_color,
            )

            desc_font = QFont(option.font)
            desc_font.setPixelSize(11)
            desc_font.setWeight(QFont.Weight.Normal)
            painter.setFont(desc_font)
            desc_rect = QRect(x_left, rect.top() + 25, avail_w, 18)
            elided_desc = elided_vector_text(desc_font, desc, Qt.TextElideMode.ElideRight, avail_w)
            draw_vector_text(
                painter,
                desc_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                elided_desc,
                color=QColor(t["text_supporting"] if is_enabled else t["text_disabled"]),
            )
        else:
            title_rect = QRect(x_left, rect.top(), avail_w, rect.height())
            elided_title = elided_vector_text(title_font, title, Qt.TextElideMode.ElideRight, avail_w)
            draw_vector_text(
                painter,
                title_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                elided_title,
                color=title_color,
            )

        painter.restore()


def apply_dropdown_system(combo: QComboBox) -> QComboBox:
    """Idempotently configure unified opaque delegate, palette, and theme sync on any QComboBox."""
    if getattr(combo, _DROPDOWN_SYSTEM_ATTR, None) is None:
        combo.setItemDelegate(RichComboDelegate(combo))
        view = combo.view()
        if view is not None:
            view.setMouseTracking(True)
            view.setTextElideMode(Qt.TextElideMode.ElideNone)
        sync_filter = _ComboPopupSyncFilter(combo)
        setattr(combo, _DROPDOWN_SYSTEM_ATTR, sync_filter)
    _sync_combo_popup_surface(combo)
    return combo


def configure_rich_combo(combo: QComboBox) -> QComboBox:
    """Backward-compatible alias that applies the unified global dropdown design system."""
    return apply_dropdown_system(combo)
