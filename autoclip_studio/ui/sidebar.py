"""Floating SaaS navigation sidebar, nested Settings tree, and Appearance preview cards."""
from __future__ import annotations

import sys
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QMenu, QPushButton,
    QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from .. import __version__
from ..paths import asset_path
from .icons import lucide_icon
from .style import install_global_wheel_protection
from .theme import DARK_TOKENS, LIGHT_TOKENS, theme_manager
from .vector_text import draw_vector_text, elided_vector_text


@dataclass(frozen=True, slots=True)
class NavRouteSpec:
    key: str
    label: str
    icon: str
    page_index: int


PRIMARY_NAV_ROUTES: tuple[NavRouteSpec, ...] = (
    NavRouteSpec("project", "Project", "square-plus", 0),
    NavRouteSpec("queue", "Processing Queue", "list-video", 1),
    NavRouteSpec("clips", "Generated Clips", "clapperboard", 2),
    NavRouteSpec("publishing", "Publishing Studio", "send", 11),
    NavRouteSpec("templates", "Caption Templates", "captions", 3),
)

SETTINGS_CHILD_ROUTES: tuple[NavRouteSpec, ...] = (
    NavRouteSpec("settings.general", "General", "settings", 8),
    NavRouteSpec("settings.appearance", "Appearance", "sun", 9),
    NavRouteSpec("settings.ai_providers", "AI Providers", "globe", 4),
    NavRouteSpec("settings.transcription", "Transcription", "captions", 5),
    NavRouteSpec("settings.performance", "Performance", "clock", 6),
    NavRouteSpec("settings.storage", "Storage & Cache", "hard-drive", 10),
    NavRouteSpec("settings.dependencies", "Dependencies", "download", 7),
)

ALL_ROUTES_BY_KEY: dict[str, NavRouteSpec] = {
    spec.key: spec for spec in (*PRIMARY_NAV_ROUTES, *SETTINGS_CHILD_ROUTES)
}
ALL_ROUTES_BY_INDEX: dict[int, NavRouteSpec] = {
    spec.page_index: spec for spec in (*PRIMARY_NAV_ROUTES, *SETTINGS_CHILD_ROUTES)
}

LEGACY_ROUTE_ALIASES: dict[str, str] = {
    "dashboard": "project",
    "new project": "project",
    "new_project": "project",
    "project": "project",
    "processing queue": "queue",
    "generated clips": "clips",
    "publishing studio": "publishing",
    "caption templates": "templates",
    "settings": "settings.general",
    "general": "settings.general",
    "appearance": "settings.appearance",
    "ai providers": "settings.ai_providers",
    "ai provider settings": "settings.ai_providers",
    "transcription": "settings.transcription",
    "speech-to-text": "settings.transcription",
    "performance": "settings.performance",
    "storage & cache": "settings.storage",
    "dependencies": "settings.dependencies",
    "dependency manager": "settings.dependencies",
}


class _NavItemButton(QPushButton):
    """Floating sidebar row with fixed 30x30 icon container that turns solid red with white icon when active."""

    def __init__(
        self,
        label: str,
        icon_name: str,
        *,
        has_chevron: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("nav")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(44)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._label_text = label
        self._icon_name = icon_name
        self._has_chevron = has_chevron
        self._chevron_expanded = False
        self._collapsed = False
        self._parent_active = False
        self.setAccessibleName(label)
        self.setToolTip(label)
        self.setText("")  # Painted crisply with aligned icon box and zero layout shift

    def set_collapsed(self, collapsed: bool) -> None:
        self._collapsed = bool(collapsed)
        self.setToolTip(self._label_text)
        self.update()

    def set_chevron_expanded(self, expanded: bool) -> None:
        self._chevron_expanded = bool(expanded)
        self.update()

    def set_parent_active(self, active: bool) -> None:
        self._parent_active = bool(active)
        self.setProperty("parentActive", "true" if active else "false")
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def is_visually_active(self) -> bool:
        return self.isChecked() or self._parent_active

    def paintEvent(self, _event) -> None:
        t = theme_manager().tokens
        active = self.is_visually_active()
        hovered = self.underMouse()

        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)

        # Draw crisp pill background natively so macOS QMacStyle never drops soft red tints
        bg_rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if active:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t["brand_tint"]))
            painter.drawRoundedRect(bg_rect, 8, 8)
        elif hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t["bg_nav_hover"]))
            painter.drawRoundedRect(bg_rect, 8, 8)

        if self.hasFocus():
            focus_pen = QPen(QColor(t["brand_border_soft"] if active else t["border_strong"]), 1.0)
            painter.setPen(focus_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(bg_rect, 8, 8)

        box_size = 32
        icon_size = 20
        cy = self.height() / 2.0
        box_y = cy - box_size / 2.0

        if self._collapsed:
            box_x = (self.width() - box_size) / 2.0
        else:
            box_x = 8.0

        box_rect = QRectF(box_x, box_y, box_size, box_size)
        if active:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t["brand_primary"]))
            painter.drawRoundedRect(box_rect, 8, 8)
            icon_color = "#FFFFFF"
        else:
            icon_color = t["text_primary"] if hovered else t["text_secondary"]

        icon_pm = lucide_icon(self._icon_name, icon_color, icon_size).pixmap(
            QSize(icon_size, icon_size), self.devicePixelRatioF()
        )
        ix = box_x + (box_size - icon_size) / 2.0
        iy = box_y + (box_size - icon_size) / 2.0
        painter.drawPixmap(int(round(ix)), int(round(iy)), icon_pm)

        if not self._collapsed:
            right_reserve = 26 if self._has_chevron else 10
            text_x = int(round(box_x + box_size + 12))
            text_w = max(0, self.width() - text_x - right_reserve)
            font = QFont(self.font())
            font.setPixelSize(14)
            font.setWeight(QFont.Weight.DemiBold if active else QFont.Weight.Medium)
            painter.setFont(font)
            text_color = t["text_primary"] if (active or hovered) else t["text_secondary"]
            elided = elided_vector_text(
                font, self._label_text, Qt.TextElideMode.ElideRight, text_w,
            )
            draw_vector_text(
                painter,
                QRectF(text_x, 0, text_w, self.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                elided,
                color=QColor(text_color),
            )

            if self._has_chevron:
                chev_name = "chevron-up" if self._chevron_expanded else "chevron-down"
                chev_color = t["text_primary"] if active else t["text_secondary"]
                chev_pm = lucide_icon(chev_name, chev_color, 14).pixmap(14, 14)
                cx = self.width() - 22
                cy_i = int(round((self.height() - 14) / 2.0))
                painter.drawPixmap(cx, cy_i, chev_pm)

        painter.end()


class FloatingSidebar(QFrame):
    """Premium inset floating navigation sidebar with collapse toggle and bottom Settings trigger."""

    EXPANDED_WIDTH = 260
    COLLAPSED_WIDTH = 72

    route_selected = Signal(str)
    settings_requested = Signal(str)
    collapsed_changed = Signal(bool)
    settings_expanded_changed = Signal(bool)

    def __init__(
        self,
        *,
        collapsed: bool = False,
        settings_expanded: bool = False,
        last_settings_route: str = "settings.general",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        install_global_wheel_protection()
        self.setObjectName("floatingSidebar")
        self._collapsed = bool(collapsed)
        self._settings_expanded = bool(settings_expanded)
        self._last_settings_route = (
            last_settings_route if last_settings_route in ALL_ROUTES_BY_KEY else "settings.general"
        )
        self._active_route = "project"
        self._resolved_theme = theme_manager().resolved

        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.setFixedWidth(self.COLLAPSED_WIDTH if self._collapsed else self.EXPANDED_WIDTH)

        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(14, 14, 14, 14)
        self._root.setSpacing(10)

        # 1. Brand header (compact top-right collapse button + prominent centered AutoClip Studio logo)
        self._header_widget = QWidget()
        self._header_widget.setStyleSheet("background: transparent;")
        self._header_layout = QVBoxLayout(self._header_widget)
        self._header_layout.setContentsMargins(0, 0, 0, 4)
        self._header_layout.setSpacing(6)

        self._header_top_bar = QHBoxLayout()
        self._header_top_bar.setContentsMargins(0, 0, 0, 0)
        self._header_top_bar.addStretch(1)
        self.collapse_btn = QPushButton(objectName="sidebarCollapseBtn")
        self.collapse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.collapse_btn.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.collapse_btn.setIconSize(QSize(14, 14))
        self.collapse_btn.clicked.connect(self.toggle_collapsed)
        self._header_top_bar.addWidget(self.collapse_btn)
        self._header_top_host = QWidget()
        self._header_top_host.setStyleSheet("background: transparent;")
        self._header_top_host.setLayout(self._header_top_bar)
        self._header_layout.addWidget(self._header_top_host)

        self.brand_label = QLabel(objectName="brand")
        self.brand_label.setAccessibleName("AutoClip Studio")
        self.brand_label.setToolTip("AutoClip Studio")
        self.brand_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.brand_label.setStyleSheet("padding: 0; background: transparent;")
        self._header_layout.addWidget(self.brand_label)

        # Preserved attribute for backward compatibility
        self._header_left_balance = QWidget()
        self._header_left_balance.hide()

        self._collapsed_toggle_row = QHBoxLayout()
        self._collapsed_toggle_row.setContentsMargins(0, 0, 0, 0)
        self._collapsed_toggle_row.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.expand_btn = QPushButton(objectName="sidebarCollapseBtn")
        self.expand_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.expand_btn.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.expand_btn.setIconSize(QSize(14, 14))
        self.expand_btn.setToolTip("Expand sidebar")
        self.expand_btn.setAccessibleName("Expand sidebar")
        self.expand_btn.clicked.connect(self.toggle_collapsed)
        self._collapsed_toggle_row.addWidget(self.expand_btn)
        self._collapsed_toggle_host = QWidget()
        self._collapsed_toggle_host.setStyleSheet("background: transparent;")
        self._collapsed_toggle_host.setLayout(self._collapsed_toggle_row)
        self._header_layout.addWidget(self._collapsed_toggle_host)
        self._root.addWidget(self._header_widget)

        top_div = QFrame(objectName="divider")
        self._root.addWidget(top_div)

        # 2. Scrollable navigation body (prevents overflow on compact windows)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._nav_host = QWidget()
        self._nav_host.setStyleSheet("background: transparent;")
        self._nav_layout = QVBoxLayout(self._nav_host)
        self._nav_layout.setContentsMargins(0, 6, 0, 2)
        self._nav_layout.setSpacing(6)

        self.primary_buttons: dict[str, _NavItemButton] = {}
        self._route_buttons_by_index: dict[int, QPushButton] = {}

        for spec in PRIMARY_NAV_ROUTES:
            btn = _NavItemButton(spec.label, spec.icon, parent=self._nav_host)
            btn.clicked.connect(lambda _c=False, k=spec.key: self._on_primary_clicked(k))
            self._nav_layout.addWidget(btn)
            self.primary_buttons[spec.key] = btn
            self._route_buttons_by_index[spec.page_index] = btn

        self._nav_layout.addStretch(1)

        mid_div_wrap = QWidget()
        mid_div_wrap.setStyleSheet("background: transparent;")
        mid_div_lay = QVBoxLayout(mid_div_wrap)
        mid_div_lay.setContentsMargins(4, 6, 4, 6)
        mid_div_lay.addWidget(QFrame(objectName="divider"))
        self._nav_layout.addWidget(mid_div_wrap)

        # Single Settings button positioned at the bottom of the sidebar
        self.settings_button = _NavItemButton("Settings", "settings", has_chevron=False, parent=self._nav_host)
        self.settings_button.clicked.connect(self._on_settings_clicked)
        self._nav_layout.addWidget(self.settings_button)

        self._scroll.setWidget(self._nav_host)
        self._root.addWidget(self._scroll, 1)

        # 3. Anchored compact version footer
        self.version_label = QLabel(f"Version {__version__}", objectName="helperText")
        self.version_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.version_label.setContentsMargins(0, 2, 0, 0)
        self._root.addWidget(self.version_label)

        self._sync_collapsed_visuals()
        self.apply_theme(self._resolved_theme)

    @property
    def collapsed(self) -> bool:
        return self._collapsed

    @property
    def settings_expanded(self) -> bool:
        return False

    @property
    def last_settings_route(self) -> str:
        return self._last_settings_route

    def set_last_settings_route(self, route_key: str) -> None:
        if route_key in ALL_ROUTES_BY_KEY and route_key.startswith("settings."):
            self._last_settings_route = route_key

    def set_settings_open(self, is_open: bool) -> None:
        self.settings_button.setChecked(False)
        self.settings_button.set_parent_active(bool(is_open))

    def ordered_nav_buttons_by_page_index(self) -> list[QPushButton]:
        return [self._route_buttons_by_index[idx] for idx in sorted(self._route_buttons_by_index)]

    def set_collapsed(self, collapsed: bool, *, emit_signal: bool = True) -> None:
        target = bool(collapsed)
        if self._collapsed == target:
            return
        self._collapsed = target
        self._sync_collapsed_visuals()
        self._apply_brand_pixmap(self._resolved_theme)
        if emit_signal:
            self.collapsed_changed.emit(self._collapsed)

    def toggle_collapsed(self) -> None:
        self.set_collapsed(not self._collapsed, emit_signal=True)

    def set_settings_expanded(self, expanded: bool, *, emit_signal: bool = True) -> None:
        self._settings_expanded = False

    def set_active_route(self, route_key: str) -> None:
        if route_key not in ALL_ROUTES_BY_KEY:
            return
        if route_key.startswith("settings."):
            self._last_settings_route = route_key
            return
        self._active_route = route_key
        for key, btn in self.primary_buttons.items():
            btn.setChecked(key == route_key)
        self.settings_button.setChecked(False)

    def _on_primary_clicked(self, key: str) -> None:
        self.set_active_route(key)
        self.route_selected.emit(key)

    def _on_settings_clicked(self) -> None:
        self.settings_button.setChecked(False)
        self.settings_requested.emit(self._last_settings_route)

    def _sync_collapsed_visuals(self) -> None:
        self.setFixedWidth(self.COLLAPSED_WIDTH if self._collapsed else self.EXPANDED_WIDTH)
        if self._collapsed:
            self._root.setContentsMargins(10, 14, 10, 12)
        else:
            self._root.setContentsMargins(14, 14, 14, 14)

        self._header_top_host.setVisible(not self._collapsed)
        self.collapse_btn.setVisible(not self._collapsed)
        self._collapsed_toggle_host.setVisible(self._collapsed)

        for btn in self.primary_buttons.values():
            btn.set_collapsed(self._collapsed)
        self.settings_button.set_collapsed(self._collapsed)

        self.version_label.setText(f"v{__version__}" if self._collapsed else f"Version {__version__}")
        self.collapse_btn.setToolTip("Collapse sidebar")
        self.collapse_btn.setAccessibleName("Collapse sidebar")

    def apply_theme(self, resolved: str = "") -> None:
        self._resolved_theme = resolved or theme_manager().resolved
        t = theme_manager().tokens
        self.collapse_btn.setIcon(lucide_icon("chevron-left", t["text_secondary"], 14))
        self.expand_btn.setIcon(lucide_icon("chevron-right", t["text_secondary"], 14))
        self._apply_brand_pixmap(self._resolved_theme)
        for btn in self.primary_buttons.values():
            btn.update()
        self.settings_button.update()

    def event(self, event: QEvent) -> bool:
        if (sys.platform == "win32" and event.type() == QEvent.Type.DevicePixelRatioChange
                and hasattr(self, "brand_label")):
            self._apply_brand_pixmap(self._resolved_theme)
        return super().event(event)

    def _apply_brand_pixmap(self, resolved_theme: str) -> None:
        dpr = max(1.0, self.devicePixelRatioF())
        if self._collapsed:
            sym_path = asset_path("symbol.png")
            image = QImage(str(sym_path)) if sym_path.is_file() else QImage()
            if not image.isNull():
                pixmap = QPixmap.fromImage(image)
                target = int(round(32 * dpr))
                scaled = pixmap.scaled(
                    target, target,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                scaled.setDevicePixelRatio(dpr)
                self.brand_label.setPixmap(scaled)
                self.brand_label.setFixedHeight(36)
                return
            self.brand_label.setText("AC")
            self.brand_label.setFixedHeight(36)
            return

        wordmark_path = asset_path("AutoClipTrans.png")
        image = QImage(str(wordmark_path)) if wordmark_path.is_file() else QImage()
        if not image.isNull():
            image = image.convertToFormat(QImage.Format.Format_ARGB32)
            w, h = image.width(), image.height()
            # Safely trim excessive transparent padding in memory so visible branding fills 186 logical px cleanly.
            min_x, min_y, max_x, max_y = w, h, -1, -1
            for y in range(h):
                for x in range(w):
                    c = image.pixelColor(x, y)
                    if c.alpha() > 8:
                        if x < min_x:
                            min_x = x
                        if x > max_x:
                            max_x = x
                        if y < min_y:
                            min_y = y
                        if y > max_y:
                            max_y = y
                        if (
                            resolved_theme == "light"
                            and c.alpha() > 20
                            and c.red() > 160
                            and c.green() > 155
                            and c.blue() > 155
                            and abs(c.red() - c.blue()) < 35
                        ):
                            image.setPixelColor(x, y, QColor(23, 24, 28, c.alpha()))
            if max_x >= min_x and max_y >= min_y:
                image = image.copy(QRect(min_x, min_y, max_x - min_x + 1, max_y - min_y + 1))
            pixmap = QPixmap.fromImage(image)
            scaled = pixmap.scaledToWidth(
                int(round(186 * dpr)),
                Qt.TransformationMode.SmoothTransformation,
            )
            scaled.setDevicePixelRatio(dpr)
            self.brand_label.setPixmap(scaled)
            self.brand_label.setFixedHeight(max(44, int(round(scaled.height() / dpr)) + 4))
        else:
            self.brand_label.setText("AutoClip Studio")
            self.brand_label.setFixedHeight(44)


class _ThemeMiniPreview(QWidget):
    """Crisp painted mini-app thumbnail illustrating Light, Dark, or System floating sidebar layout."""

    def __init__(self, mode_id: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._mode_id = mode_id
        self.setFixedHeight(86)
        self.setMinimumWidth(96)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        clip = QPainterPath()
        clip.addRoundedRect(rect, 8, 8)
        painter.setClipPath(clip)

        if self._mode_id == "system":
            half = rect.width() / 2.0
            self._paint_half(painter, rect, LIGHT_TOKENS, QRectF(rect.x(), rect.y(), half, rect.height()))
            self._paint_half(painter, rect, DARK_TOKENS, QRectF(rect.x() + half, rect.y(), half, rect.height()))
            painter.setClipPath(clip)
            painter.setPen(QPen(QColor("#8892A4"), 1.0))
            painter.drawLine(int(rect.x() + half), int(rect.y()), int(rect.x() + half), int(rect.bottom()))
        else:
            tok = LIGHT_TOKENS if self._mode_id == "light" else DARK_TOKENS
            self._paint_half(painter, rect, tok, rect)

        painter.setClipping(False)
        painter.setPen(QPen(QColor(theme_manager().tokens["border_subtle"]), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, 8, 8)
        painter.end()

    @staticmethod
    def _paint_half(painter: QPainter, full: QRectF, tok: dict[str, str], clip_rect: QRectF) -> None:
        painter.save()
        painter.setClipRect(clip_rect, Qt.ClipOperation.IntersectClip)
        painter.fillRect(full, QColor(tok["bg_app"]))
        # Floating mini sidebar
        sb = QRectF(full.x() + 7, full.y() + 7, 42, full.height() - 14)
        painter.setPen(QPen(QColor(tok["border_subtle"]), 0.8))
        painter.setBrush(QColor(tok["bg_sidebar"]))
        painter.drawRoundedRect(sb, 6, 6)
        # Active red icon + soft tint pill inside sidebar
        pill = QRectF(sb.x() + 5, sb.y() + 14, sb.width() - 10, 11)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(tok["brand_tint"]))
        painter.drawRoundedRect(pill, 3, 3)
        painter.setBrush(QColor(tok["brand_primary"]))
        painter.drawRoundedRect(QRectF(pill.x() + 2, pill.y() + 2, 7, 7), 2, 2)
        # Inactive nav rows
        painter.setBrush(QColor(tok["border_subtle"]))
        for row_y in (30, 42, 54):
            painter.drawRoundedRect(QRectF(sb.x() + 6, sb.y() + row_y, sb.width() - 14, 5), 2, 2)

        # Main content cards
        cx = sb.right() + 8
        cw = full.right() - cx - 8
        painter.setBrush(QColor(tok["text_primary"]))
        painter.drawRoundedRect(QRectF(cx, full.y() + 10, min(52.0, cw * 0.45), 6), 3, 3)
        card1 = QRectF(cx, full.y() + 22, cw, 24)
        painter.setPen(QPen(QColor(tok["border_subtle"]), 0.8))
        painter.setBrush(QColor(tok["bg_surface"]))
        painter.drawRoundedRect(card1, 5, 5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(tok["brand_primary"]))
        painter.drawRoundedRect(QRectF(card1.x() + 7, card1.y() + 8, 28, 8), 3, 3)
        card2 = QRectF(cx, full.y() + 52, cw, full.bottom() - (full.y() + 59))
        painter.setPen(QPen(QColor(tok["border_subtle"]), 0.8))
        painter.setBrush(QColor(tok["bg_surface"]))
        painter.drawRoundedRect(card2, 5, 5)
        painter.restore()


class ThemePreviewCard(QPushButton):
    """Selectable visual theme preview card for Settings > Appearance."""

    def __init__(self, mode_id: str, title: str, subtitle: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.mode_id = mode_id
        self.setObjectName("themePreviewCard")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(166)
        self.setAccessibleName(f"{title} theme")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)

        self.preview = _ThemeMiniPreview(mode_id, self)
        self.preview.setFixedHeight(92)
        lay.addWidget(self.preview)

        foot = QHBoxLayout()
        foot.setContentsMargins(2, 0, 2, 0)
        foot.setSpacing(8)
        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)
        self.title_lbl = QLabel(title)
        self.title_lbl.setStyleSheet("font-size: 13px; font-weight: 600; background: transparent;")
        self.sub_lbl = QLabel(subtitle, objectName="muted")
        text_col.addWidget(self.title_lbl)
        text_col.addWidget(self.sub_lbl)
        foot.addLayout(text_col, 1)

        self.check_badge = QLabel()
        self.check_badge.setFixedSize(20, 20)
        self.check_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        foot.addWidget(self.check_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(foot)

        self.toggled.connect(self._sync_badge)
        self._sync_badge(self.isChecked())

    def sizeHint(self) -> QSize:
        return QSize(150, 166)

    def _sync_badge(self, checked: bool) -> None:
        t = theme_manager().tokens
        if checked:
            self.check_badge.setStyleSheet(
                f"background: {t['brand_primary']}; border-radius: 10px; border: none;"
            )
            self.check_badge.setPixmap(lucide_icon("check", "#FFFFFF", 12).pixmap(12, 12))
        else:
            self.check_badge.setStyleSheet(
                f"background: transparent; border: 1.5px solid {t['border_strong']}; border-radius: 10px;"
            )
            self.check_badge.setPixmap(QPixmap())

    def apply_theme(self, _resolved: str = "") -> None:
        self._sync_badge(self.isChecked())
        self.preview.update()
