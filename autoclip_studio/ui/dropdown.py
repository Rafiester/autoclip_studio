"""Premium theme-aware QComboBox item delegate with leading icons, descriptions, badges, and checkmarks."""
from __future__ import annotations

from PySide6.QtCore import QModelIndex, QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter
from PySide6.QtWidgets import QComboBox, QStyle, QStyleOptionViewItem, QStyledItemDelegate

from .icons import lucide_icon
from .theme import theme_manager

DESCRIPTION_ROLE = Qt.ItemDataRole.UserRole + 101
RECOMMENDED_ROLE = Qt.ItemDataRole.UserRole + 102


def set_combo_item_meta(
    combo: QComboBox,
    index: int,
    *,
    description: str = "",
    recommended: bool = False,
    icon_name: str = "",
    icon_color: str = "",
) -> None:
    """Attach optional description, recommended pill, and Lucide icon to an existing QComboBox item."""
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


class RichComboDelegate(QStyledItemDelegate):
    """Paints rounded dropdown items with leading icon, secondary description, Recommended badge, and checkmark."""

    def __init__(self, combo: QComboBox) -> None:
        super().__init__(combo)
        self._combo = combo

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        base = super().sizeHint(option, index)
        desc = str(index.data(DESCRIPTION_ROLE) or "")
        height = 46 if desc else 32
        return QSize(max(base.width() + 28, 180), height)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        t = theme_manager().tokens
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = option.rect.adjusted(4, 2, -4, -2)
        is_hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        is_focused = bool(option.state & QStyle.StateFlag.State_Selected)
        is_current = index.row() == self._combo.currentIndex()

        if is_current:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t["brand_tint"]))
            painter.drawRoundedRect(rect, 7, 7)
        elif is_hovered or is_focused:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t["bg_hover"]))
            painter.drawRoundedRect(rect, 7, 7)

        x_left = rect.left() + 10
        x_right = rect.right() - 10

        # Leading icon
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        if isinstance(icon, QIcon) and not icon.isNull():
            iy = rect.top() + (rect.height() - 16) // 2
            icon.paint(painter, QRect(x_left, iy, 16, 16))
            x_left += 24

        # Selected checkmark on the right
        if is_current:
            chk = lucide_icon("check-circle", t["brand_primary"], 15)
            cy = rect.top() + (rect.height() - 15) // 2
            chk.paint(painter, QRect(x_right - 15, cy, 15, 15))
            x_right -= 22

        # Optional Recommended pill
        is_rec = bool(index.data(RECOMMENDED_ROLE))
        rec_w = 0
        if is_rec:
            pill_font = QFont(option.font)
            pill_font.setPixelSize(10)
            pill_font.setWeight(QFont.Weight.DemiBold)
            fm_pill = QFontMetrics(pill_font)
            pill_txt = "Recommended"
            rec_w = fm_pill.horizontalAdvance(pill_txt) + 14
            pill_rect = QRect(x_right - rec_w, rect.top() + 8, rec_w, 18)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t["brand_tint"]))
            painter.drawRoundedRect(pill_rect, 5, 5)
            painter.setFont(pill_font)
            painter.setPen(QColor(t["brand_accent"]))
            painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, pill_txt)
            x_right -= rec_w + 8

        title = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        desc = str(index.data(DESCRIPTION_ROLE) or "")
        if desc and title.endswith(f" · {desc}"):
            title = title[: -len(f" · {desc}")]

        title_font = QFont(option.font)
        title_font.setWeight(QFont.Weight.DemiBold if is_current else QFont.Weight.Medium)
        painter.setFont(title_font)
        painter.setPen(QColor(t["text_primary"]))

        avail_w = max(40, x_right - x_left)
        if desc:
            title_rect = QRect(x_left, rect.top() + 6, avail_w, 20)
            elided_title = QFontMetrics(title_font).elidedText(title, Qt.TextElideMode.ElideRight, avail_w)
            painter.drawText(title_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided_title)

            desc_font = QFont(option.font)
            desc_font.setPixelSize(11)
            painter.setFont(desc_font)
            painter.setPen(QColor(t["text_secondary"]))
            desc_rect = QRect(x_left, rect.top() + 25, avail_w, 18)
            elided_desc = QFontMetrics(desc_font).elidedText(desc, Qt.TextElideMode.ElideRight, avail_w)
            painter.drawText(desc_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided_desc)
        else:
            title_rect = QRect(x_left, rect.top(), avail_w, rect.height())
            elided_title = QFontMetrics(title_font).elidedText(title, Qt.TextElideMode.ElideRight, avail_w)
            painter.drawText(title_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided_title)

        painter.restore()


def configure_rich_combo(combo: QComboBox) -> QComboBox:
    """Install RichComboDelegate on a QComboBox while preserving standard popup positioning and keyboard nav."""
    delegate = RichComboDelegate(combo)
    combo.setItemDelegate(delegate)
    view = combo.view()
    if view is not None:
        view.setMouseTracking(True)
    return combo
