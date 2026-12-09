"""Centralized Atlassian-inspired Design System, Poppins font loader, Light/Dark tokens, and ThemeManager."""
from __future__ import annotations

import sys
from typing import Literal

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QVBoxLayout, QWidget

from ..diagnostics import LOG
from ..paths import ASSETS_DIR


AppearanceMode = Literal["dark", "light", "system"]
ResolvedTheme = Literal["dark", "light"]

# 8px-based spacing scale with 2px/4px/6px micro-steps (logical pixels)
SPACING: dict[str, int] = {
    "2xs": 2,
    "xs": 4,
    "sm2": 6,
    "sm": 8,
    "ms": 12,
    "md": 16,
    "lg": 20,
    "xl": 24,
    "2xl": 32,
    "3xl": 40,
    "4xl": 48,
}

# Border radius tokens (logical pixels): 4-6px controls, 6-8px panels, 8-12px dialogs
RADIUS: dict[str, int] = {
    "xs": 3,
    "sm": 4,
    "md": 6,
    "lg": 8,
    "xl": 10,
}

# Typography scale: (pixel_size, font_weight) using bundled Poppins
TYPOGRAPHY: dict[str, tuple[int, int]] = {
    "page_title": (24, 600),
    "section_heading": (16, 500),
    "card_heading": (14, 500),
    "body": (13, 400),
    "input_label": (13, 400),
    "input": (13, 400),
    "button": (13, 500),
    "secondary": (12, 400),
    "helper": (12, 300),
    "metric": (24, 500),
}

# Reference line-height tokens (logical pixels)
LINE_HEIGHTS: dict[str, int] = {
    "page_title": 32,
    "section_heading": 24,
    "card_heading": 20,
    "body": 20,
    "input_label": 20,
    "secondary": 16,
    "helper": 16,
}

DARK_TOKENS: dict[str, str] = {
    "name": "dark",
    # Core neutral surfaces (ADS dark elevation hierarchy)
    "bg_app": "#161A1D",            # Sunken workspace canvas
    "bg_sunken": "#161A1D",
    "bg_canvas": "#1D2125",         # Default surface
    "bg_sidebar": "#1D2125",        # Navigation rail
    "bg_surface": "#22272B",        # Raised cards & panels
    "bg_raised": "#22272B",
    "bg_popup": "#282E33",          # Overlay popups, menus, dropdowns
    "bg_overlay": "#282E33",
    "bg_elevated": "#2C333A",       # Neutral interactive controls & inset chips
    "bg_input": "#22272B",          # Form input background
    "bg_input_hover": "#282E33",
    "bg_hover": "#38414A",
    "bg_nav_hover": "#282E33",
    "bg_pressed": "#454F59",
    "bg_alt_row": "#1D2125",
    "bg_player": "#0E1114",
    # Borders & focus
    "border_subtle": "#38414A",
    "border_strong": "#596773",
    "border_input": "#454F59",
    "focus_ring": "#E85D68",
    # Brand red accents (accessible dark-mode coral red with dark on-brand text)
    "brand_primary": "#E45A64",
    "brand_primary_hover": "#F0757E",
    "brand_primary_pressed": "#F69198",
    "brand_accent": "#FF9DA4",
    "brand_tint": "#42272D",
    "brand_selected_bg": "#42272D",
    "brand_selected_fg": "#FF9DA4",
    "brand_tint_hover": "#502E36",
    "brand_border_soft": "#8B3E47",
    "brand_disabled_bg": "#362226",
    "brand_disabled_border": "#4A2E34",
    "brand_disabled_fg": "#9A7A80",
    # Typography
    "text_primary": "#DEE4EA",
    "text_secondary": "#B6C2CF",
    "text_supporting": "#9FADBC",
    "text_disabled": "#6B778C",
    "text_on_brand": "#1D2125",
    "text_inverse": "#1D2125",
    # Semantic colors & tinted chip surfaces
    "semantic_success": "#7EE2B8",
    "semantic_success_bg": "#1C3329",
    "semantic_success_border": "#216E4E",
    "semantic_warning": "#F5CD47",
    "semantic_warning_bg": "#332E1B",
    "semantic_warning_border": "#7F5F01",
    "semantic_danger_fg": "#FD9891",
    "semantic_danger_border": "#8F2F28",
    "semantic_danger_bg": "#42221F",
    "semantic_danger_hover": "#5D1F1A",
    "semantic_danger_pressed": "#722620",
    "semantic_danger_solid": "#F87168",
    "semantic_danger_solid_hover": "#FD9891",
    "semantic_danger_solid_pressed": "#FFB5B0",
    "text_on_danger": "#1D2125",
    "semantic_info": "#85B8FF",
    "semantic_info_bg": "#1C2B41",
    "semantic_info_border": "#0055CC",
    # Log colors
    "log_info": "#B6C2CF",
    "log_success": "#7EE2B8",
    "log_warning": "#F5CD47",
    "log_error": "#FD9891",
}

LIGHT_TOKENS: dict[str, str] = {
    "name": "light",
    # Core neutral surfaces (ADS light elevation hierarchy)
    "bg_app": "#F7F8F9",            # Sunken workspace canvas
    "bg_sunken": "#F7F8F9",
    "bg_canvas": "#FFFFFF",         # Default surface
    "bg_sidebar": "#FFFFFF",        # Navigation rail
    "bg_surface": "#FFFFFF",        # Raised cards & panels
    "bg_raised": "#FFFFFF",
    "bg_popup": "#FFFFFF",          # Overlay popups, menus, dropdowns
    "bg_overlay": "#FFFFFF",
    "bg_elevated": "#F1F2F4",       # Neutral interactive controls & inset chips
    "bg_input": "#FFFFFF",          # Crisp white input field with strong border
    "bg_input_hover": "#F7F8F9",
    "bg_hover": "#E9EBEE",
    "bg_nav_hover": "#F1F2F4",
    "bg_pressed": "#DCDFE4",
    "bg_alt_row": "#F7F8F9",
    "bg_player": "#101214",
    # Borders & focus
    "border_subtle": "#DCDFE4",
    "border_strong": "#9FADBC",
    "border_input": "#C1C7D0",
    "focus_ring": "#E85D68",
    # Brand red accents (AutoClip red tuned for >= 4.5:1 contrast with white)
    "brand_primary": "#C92C38",
    "brand_primary_hover": "#A9212C",
    "brand_primary_pressed": "#8F1A23",
    "brand_accent": "#A9212C",
    "brand_tint": "#FDEBEC",
    "brand_selected_bg": "#FDEBEC",
    "brand_selected_fg": "#A9212C",
    "brand_tint_hover": "#FAD6D9",
    "brand_border_soft": "#EBAAB0",
    "brand_disabled_bg": "#F2D5D8",
    "brand_disabled_border": "#E8C0C4",
    "brand_disabled_fg": "#7A5256",
    # Typography (ADS deep navy-slate ink scale)
    "text_primary": "#172B4D",
    "text_secondary": "#44546F",
    "text_supporting": "#626F86",
    "text_disabled": "#8993A4",
    "text_on_brand": "#FFFFFF",
    "text_inverse": "#FFFFFF",
    # Semantic colors & tinted chip surfaces
    "semantic_success": "#216E4E",
    "semantic_success_bg": "#DCFFF1",
    "semantic_success_border": "#BAF3DB",
    "semantic_warning": "#7F5F01",
    "semantic_warning_bg": "#FFF7D6",
    "semantic_warning_border": "#F8E6A0",
    "semantic_danger_fg": "#AE2E24",
    "semantic_danger_border": "#F8B4AF",
    "semantic_danger_bg": "#FFECEB",
    "semantic_danger_hover": "#FFD5D2",
    "semantic_danger_pressed": "#F8B4AF",
    "semantic_danger_solid": "#C9372C",
    "semantic_danger_solid_hover": "#AE2E24",
    "semantic_danger_solid_pressed": "#8F221A",
    "text_on_danger": "#FFFFFF",
    "semantic_info": "#0055CC",
    "semantic_info_bg": "#E9F2FF",
    "semantic_info_border": "#CCE0FF",
    # Log colors
    "log_info": "#44546F",
    "log_success": "#216E4E",
    "log_warning": "#7F5F01",
    "log_error": "#AE2E24",
}

_POPPINS_FAMILY = "Poppins"
_UI_FONT_FAMILY: str | None = None
_STYLESHEET_CACHE: dict[tuple[str, str], str] = {}

_POPPINS_FONT_FILES: tuple[str, ...] = (
    "Poppins-Light.ttf",
    "Poppins-Regular.ttf",
    "Poppins-Medium.ttf",
    "Poppins-SemiBold.ttf",
    "Poppins-Bold.ttf",
)


def load_bundled_fonts() -> str:
    """Register the original bundled Poppins faces with Qt."""
    global _UI_FONT_FAMILY
    if _UI_FONT_FAMILY is not None:
        return _UI_FONT_FAMILY
    if QApplication.instance() is None:
        return _POPPINS_FAMILY

    font_dir = ASSETS_DIR / "fonts" / "poppins"
    failed = [
        filename for filename in _POPPINS_FONT_FILES
        if QFontDatabase.addApplicationFont(str(font_dir / filename)) < 0
    ]
    if len(failed) == len(_POPPINS_FONT_FILES):
        _UI_FONT_FAMILY = QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont).family()
        LOG.warning("Bundled Poppins unavailable in %s. Using %r.", font_dir, _UI_FONT_FAMILY)
    else:
        _UI_FONT_FAMILY = _POPPINS_FAMILY
        LOG.info("UI font loaded: %s (styles=%s)", _UI_FONT_FAMILY, QFontDatabase.styles(_UI_FONT_FAMILY))
        if failed:
            LOG.warning("Missing or failed bundled font files: %s", ", ".join(failed))
    return _UI_FONT_FAMILY


def create_ui_font(pixel_size: int, weight: int) -> QFont:
    """Construct a logical-pixel QFont for a semantic typography role."""
    font = QFont(load_bundled_fonts())
    font.setPixelSize(pixel_size)
    font.setWeight(QFont.Weight(weight))
    return font


def _icon_url(filename: str) -> str:
    path = (ASSETS_DIR / "icons" / filename).resolve()
    return path.as_posix()


def tokens_for(resolved: ResolvedTheme) -> dict[str, str]:
    return LIGHT_TOKENS if resolved == "light" else DARK_TOKENS


def build_palette(resolved: ResolvedTheme) -> QPalette:
    t = tokens_for(resolved)
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(t["bg_app"]))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(t["text_primary"]))
    palette.setColor(QPalette.ColorRole.Base, QColor(t["bg_input"]))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(t["bg_alt_row"]))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(t["bg_popup"]))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(t["text_primary"]))
    palette.setColor(QPalette.ColorRole.Text, QColor(t["text_primary"]))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(t["text_supporting"]))
    palette.setColor(QPalette.ColorRole.Button, QColor(t["bg_elevated"]))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(t["text_primary"]))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(t["brand_primary"]))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(t["text_on_brand"]))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor(t["text_disabled"]))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor(t["text_disabled"]))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, QColor(t["text_disabled"]))
    return palette


def build_theme_stylesheet(resolved: ResolvedTheme = "light") -> str:
    family = load_bundled_fonts()
    cache_key = (resolved, family)
    if cache_key in _STYLESHEET_CACHE:
        return _STYLESHEET_CACHE[cache_key]

    t = tokens_for(resolved)
    suffix = "light" if resolved == "light" else "dark"
    chev_down = _icon_url(f"chevron-down-{suffix}.svg")
    spin_up = _icon_url(f"spin-up-{suffix}.svg")
    spin_down = _icon_url(f"spin-down-{suffix}.svg")
    spin_up_dis = _icon_url(f"spin-up-{suffix}-disabled.svg")
    spin_down_dis = _icon_url(f"spin-down-{suffix}-disabled.svg")
    check_svg = _icon_url("check-white.svg")
    mono_font = '"Menlo", "Consolas", "Courier New"' if sys.platform == "darwin" else '"Consolas", "Menlo", "Courier New"'
    r_sm = RADIUS["sm"]
    r_md = RADIUS["md"]
    r_lg = RADIUS["lg"]
    r_xl = RADIUS["xl"]
    project_choice_min_h = "min-height: 50px;" if sys.platform == "win32" else ""

    qss = f"""
* {{
    font-family: "{family}";
    font-size: {TYPOGRAPHY["body"][0]}px;
    font-weight: {TYPOGRAPHY["body"][1]};
}}
QMainWindow, QWidget, QDialog {{
    background: {t["bg_app"]};
    color: {t["text_primary"]};
}}
QLabel, QCheckBox, QRadioButton {{
    background: transparent;
}}
QScrollArea, QScrollArea > QWidget > QWidget {{
    background: transparent;
}}
QWidget#manualActions, QWidget#manualEmptyClips, QWidget#manualClipActions,
QWidget#projectSrtFields, QWidget#projectSubtitleRow, QWidget#projectFramingFields,
QWidget#projectCaptionFields, QWidget#projectReplayActions, QWidget#projectHybridWeight,
QWidget#projectCountPane, QWidget#projectDurationPane,
QWidget#transcriptionProfileRow, QFrame#projectSourceDetails {{
    background: transparent;
}}

/* Navigation Sidebar */
QFrame#sidebar, QFrame#floatingSidebar {{
    background: {t["bg_sidebar"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_xl}px;
}}
QFrame#floatingSidebar QScrollArea, QFrame#floatingSidebar QScrollArea > QWidget > QWidget {{
    background: transparent;
}}
QPushButton#sidebarCollapseBtn {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: {r_md}px;
    padding: 0;
    min-height: 26px;
    max-height: 28px;
    min-width: 26px;
    max-width: 28px;
}}
QPushButton#sidebarCollapseBtn:hover {{
    background: {t["bg_nav_hover"]};
    border-color: {t["border_subtle"]};
}}
QPushButton#sidebarCollapseBtn:pressed {{
    background: {t["bg_pressed"]};
}}
QPushButton#sidebarCollapseBtn:focus {{
    border: 1px solid {t["focus_ring"]};
    outline: none;
}}
QLabel#brand {{
    background: transparent;
    font-size: 16px;
    font-weight: 600;
    color: {t["text_primary"]};
    padding: 2px;
}}

/* Typography Roles */
QLabel#pageTitle {{
    font-size: {TYPOGRAPHY["page_title"][0]}px;
    font-weight: {TYPOGRAPHY["page_title"][1]};
    color: {t["text_primary"]};
}}
QLabel#sectionHeading {{
    font-size: {TYPOGRAPHY["section_heading"][0]}px;
    font-weight: {TYPOGRAPHY["section_heading"][1]};
    color: {t["text_primary"]};
}}
QLabel#sectionTitle, QLabel#cardTitle {{
    font-size: {TYPOGRAPHY["card_heading"][0]}px;
    font-weight: {TYPOGRAPHY["card_heading"][1]};
    color: {t["text_primary"]};
}}
QLabel#clipCardTitle, QLabel#queueRowTitle {{
    font-size: 13px;
    font-weight: 500;
    color: {t["text_primary"]};
    background: transparent;
}}
QLabel#clipCardTitleList {{
    font-size: 14px;
    font-weight: 500;
    color: {t["text_primary"]};
    background: transparent;
}}
QLabel#clipSectionHeader {{
    font-size: 11px;
    font-weight: 500;
    color: {t["text_supporting"]};
    text-transform: uppercase;
    background: transparent;
}}
QLabel#clipGuardNote {{
    font-size: 12px;
    color: {t["text_secondary"]};
    background: transparent;
}}
QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QComboBox QAbstractItemView,
QAbstractSpinBox, QAbstractItemView, QCheckBox, QRadioButton, QTabBar::tab, QToolTip,
QMenu::item, QProgressBar, QToolButton {{
    font-weight: {TYPOGRAPHY["input"][1]};
}}
QTabBar::tab:selected {{
    font-weight: {TYPOGRAPHY["button"][1]};
}}
QLabel#muted {{
    font-weight: {TYPOGRAPHY["helper"][1]};
    font-size: {TYPOGRAPHY["secondary"][0]}px;
    color: {t["text_secondary"]};
}}
QLabel#helperText {{
    font-size: {TYPOGRAPHY["helper"][0]}px;
    font-weight: {TYPOGRAPHY["helper"][1]};
    color: {t["text_supporting"]};
}}
QLabel#metricValue {{
    font-family: {mono_font};
    font-size: {TYPOGRAPHY["metric"][0]}px;
    font-weight: {TYPOGRAPHY["metric"][1]};
    color: {t["text_primary"]};
}}

/* Dividers */
QFrame#divider {{
    background: {t["border_subtle"]};
    max-height: 1px;
    min-height: 1px;
    border: none;
}}
QFrame#verticalDivider {{
    background: {t["border_subtle"]};
    max-width: 1px;
    min-width: 1px;
    border: none;
}}

/* Settings Modal Dialog */
QDialog#settingsModalDialog {{
    background: transparent;
}}
QFrame#settingsModalShell {{
    background: {t["bg_app"]};
    border: 1px solid {t["border_strong"]};
    border-radius: {r_xl}px;
}}
QFrame#settingsModalHeader {{
    background: {t["bg_surface"]};
    border-top-left-radius: {r_xl - 1}px;
    border-top-right-radius: {r_xl - 1}px;
}}
QFrame#settingsModalFooter {{
    background: {t["bg_surface"]};
    border-bottom-left-radius: {r_xl - 1}px;
    border-bottom-right-radius: {r_xl - 1}px;
}}
QFrame#settingsNavRail {{
    background: {t["bg_sidebar"]};
    border-bottom-left-radius: {r_xl - 1}px;
}}
QScrollArea#settingsCategoryScroll, QScrollArea#settingsCategoryScroll > QWidget > QWidget {{
    background: transparent;
}}

/* Cards & Panels (ADS crisp 8px panel radius, neutral surface, border-first hierarchy) */
QFrame#card, QGroupBox, QFrame#videoPreview {{
    background: {t["bg_surface"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_lg}px;
}}
QFrame#card QStackedWidget, QFrame#card QStackedWidget > QWidget,
QGroupBox QStackedWidget, QGroupBox QStackedWidget > QWidget {{
    background: transparent;
}}
QFrame#videoPreview QLabel, QWidget#videoPreviewSkeleton {{
    background: transparent;
}}
QLabel#projectNameLabel {{
    background: transparent;
}}
QLabel#videoPreviewStatus {{
    color: {t["brand_selected_fg"]};
    font-size: 12px;
    font-weight: 400;
}}
QLabel#videoPreviewTitle {{
    color: {t["text_primary"]};
    font-size: 14px;
    font-weight: 500;
}}
QLabel#videoPreviewChannel {{
    color: {t["text_primary"]};
    font-weight: 400;
}}
QLabel#videoPreviewDetail {{
    color: {t["text_secondary"]};
    font-size: 12px;
}}
QFrame#videoPreviewBar {{
    background: {t["bg_elevated"]};
    border-radius: {r_sm}px;
}}
QGroupBox {{
    margin-top: 12px;
    padding: 16px 16px 14px;
    font-weight: 500;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: {t["text_secondary"]};
    background: {t["bg_app"]};
}}

/* Inline Message Banners */
QFrame#inlineBanner {{
    background: {t["bg_elevated"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_md}px;
}}
QFrame#inlineBanner[tone="info"] {{
    background: {t["semantic_info_bg"]};
    border-color: {t["semantic_info_border"]};
}}
QFrame#inlineBanner[tone="success"] {{
    background: {t["semantic_success_bg"]};
    border-color: {t["semantic_success_border"]};
}}
QFrame#inlineBanner[tone="warning"] {{
    background: {t["semantic_warning_bg"]};
    border-color: {t["semantic_warning_border"]};
}}
QFrame#inlineBanner[tone="danger"] {{
    background: {t["semantic_danger_bg"]};
    border-color: {t["semantic_danger_border"]};
}}

/* Project Workflow Tabs (ADS underline tabs) */
QTabBar#projectWorkflows {{
    background: transparent;
    border: none;
}}
QTabBar#projectWorkflows::tab {{
    background: transparent;
    padding: 7px 14px;
    margin-right: 4px;
    color: {t["text_secondary"]};
    border: none;
    border-bottom: 2px solid transparent;
    font-size: 13px;
    font-weight: 400;
}}
QTabBar#projectWorkflows::tab:hover {{
    color: {t["text_primary"]};
    background: {t["bg_nav_hover"]};
    border-top-left-radius: {r_sm}px;
    border-top-right-radius: {r_sm}px;
}}
QTabBar#projectWorkflows::tab:selected {{
    font-weight: 500;
    color: {t["brand_selected_fg"]};
    border-bottom: 2px solid {t["brand_primary"]};
}}
QTabBar::tab:focus {{
    outline: none;
    border-bottom: 2px solid {t["focus_ring"]};
}}
QTabBar#projectWorkflows::tab:focus {{
    outline: none;
    border: none;
    border-bottom: 2px solid {t["focus_ring"]};
}}
QFrame#projectTabDivider {{
    background: {t["border_subtle"]};
    border: none;
    max-height: 1px;
    min-height: 1px;
}}

/* Compact Project Page Surfaces & Typography */
QFrame#projectSectionCard, QFrame#projectPreviewPanel {{
    background: {t["bg_surface"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_xl}px;
}}
QLabel#projectSectionTitle {{
    color: {t["text_primary"]};
    font-size: 14px;
    font-weight: 500;
    background: transparent;
}}
QLabel#projectSubheading {{
    color: {t["text_primary"]};
    font-size: 12px;
    font-weight: 500;
    background: transparent;
}}
QLabel#projectFieldLabel {{
    color: {t["text_secondary"]};
    font-size: 12px;
    font-weight: 500;
    background: transparent;
}}
QLabel#projectRatioBadge {{
    background: {t["brand_selected_bg"]};
    color: {t["brand_selected_fg"]};
    border: 1px solid {t["brand_border_soft"]};
    border-radius: {r_sm}px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 500;
}}
QLabel#projectSummaryKey {{
    color: {t["text_secondary"]};
    font-size: 12px;
    font-weight: 400;
    background: transparent;
}}
QLabel#projectSummaryValue {{
    color: {t["text_primary"]};
    font-size: 12px;
    font-weight: 500;
    background: transparent;
}}
QFrame#projectInlineNotice {{
    background: {t["bg_alt_row"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_lg}px;
}}

/* Source Segmented Control & Project Controls */
QFrame#sourceSegmentedTrack {{
    background: {t["bg_elevated"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_lg}px;
}}
QPushButton#sourceSegment {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: {r_md}px;
    color: {t["text_secondary"]};
    font-size: 12px;
    font-weight: 500;
    padding: 0 10px;
    min-height: 26px;
}}
QPushButton#sourceSegment:hover {{
    background: {t["bg_hover"]};
    color: {t["text_primary"]};
}}
QPushButton#sourceSegment:checked {{
    background: {t["brand_selected_bg"]};
    border: 1px solid transparent;
    color: {t["brand_selected_fg"]};
    font-weight: 500;
}}
QPushButton#sourceSegment:focus {{
    border: 1px solid {t["focus_ring"]};
    outline: none;
}}
QPushButton#sourceSegment:disabled {{
    background: transparent;
    color: {t["text_disabled"]};
}}
QFrame#captionAnimationRow {{
    background: {t["bg_input"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_md}px;
}}
QFrame#projectReplay {{
    background: {t["bg_alt_row"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_lg}px;
}}
QPushButton#projectChoice {{
    background: {t["bg_surface"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_lg}px;
    padding: 0;
    {project_choice_min_h}
}}
QPushButton#projectChoice:hover {{
    background: {t["bg_nav_hover"]};
    border-color: {t["border_strong"]};
}}
QPushButton#projectChoice:checked {{
    background: {t["brand_selected_bg"]};
    border: 1px solid {t["border_subtle"]};
}}
QPushButton#projectChoice:checked:hover {{
    background: {t["brand_tint_hover"]};
    border-color: {t["border_strong"]};
}}
QPushButton#projectChoice:focus {{
    border: 1px solid {t["focus_ring"]};
    outline: none;
}}
QPushButton#projectChoice:disabled, QPushButton#projectChoice:checked:disabled {{
    background: {t["bg_alt_row"]};
    border-color: {t["border_subtle"]};
    color: {t["text_disabled"]};
}}
QLabel#projectChoiceTitle {{
    color: {t["text_primary"]};
    font-size: 13px;
    font-weight: 500;
    background: transparent;
}}
QLabel#projectChoiceResolution {{
    color: {t["text_primary"]};
    font-size: 12px;
    font-weight: 500;
    background: transparent;
}}
QLabel#projectChoiceDetail {{
    color: {t["text_secondary"]};
    font-size: 11px;
    font-weight: 400;
    background: transparent;
}}
QLabel#skeletonText {{
    background-color: {t["bg_elevated"]};
    border-radius: {r_sm}px;
    padding: 2px 8px;
    color: {t["text_supporting"]};
}}

/* Buttons — unified 34px control height, crisp 6px radius, accessible states */
QPushButton {{
    background: {t["bg_elevated"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_md}px;
    padding: 0 14px;
    min-height: 32px;
    font-size: 13px;
    font-weight: 500;
    color: {t["text_primary"]};
}}
QPushButton:hover {{
    background: {t["bg_hover"]};
    border-color: {t["border_strong"]};
}}
QPushButton:pressed {{
    background: {t["bg_pressed"]};
}}
QPushButton:disabled {{
    color: {t["text_disabled"]};
    background: {t["bg_alt_row"]};
    border-color: {t["border_subtle"]};
}}
QPushButton#primary {{
    background: {t["brand_primary"]};
    border: 1px solid {t["brand_primary"]};
    color: {t["text_on_brand"]};
    font-weight: 500;
    padding: 0 16px;
    min-height: 32px;
}}
QPushButton#primary:hover {{
    background: {t["brand_primary_hover"]};
    border-color: {t["brand_primary_hover"]};
}}
QPushButton#primary:pressed {{
    background: {t["brand_primary_pressed"]};
    border-color: {t["brand_primary_pressed"]};
}}
QPushButton#primary:disabled {{
    background: {t["brand_disabled_bg"]};
    border-color: {t["brand_disabled_border"]};
    color: {t["brand_disabled_fg"]};
}}
QPushButton#ghost {{
    background: transparent;
    border: 1px solid transparent;
    color: {t["text_secondary"]};
    padding: 0 10px;
    min-height: 30px;
}}
QPushButton#ghost:hover {{
    background: {t["bg_nav_hover"]};
    color: {t["text_primary"]};
}}
QPushButton#ghost:pressed {{
    background: {t["bg_pressed"]};
}}
QPushButton#subtle {{
    background: {t["bg_surface"]};
    border: 1px solid {t["border_subtle"]};
    color: {t["text_primary"]};
    padding: 0 14px;
    min-height: 32px;
}}
QPushButton#subtle:hover {{
    background: {t["bg_nav_hover"]};
    border-color: {t["border_strong"]};
}}
QPushButton#subtle:pressed {{
    background: {t["bg_pressed"]};
}}
QPushButton#subtle:disabled {{
    color: {t["text_disabled"]};
    background: {t["bg_alt_row"]};
    border-color: {t["border_subtle"]};
}}
QPushButton#danger {{
    color: {t["semantic_danger_fg"]};
    background: {t["semantic_danger_bg"]};
    border: 1px solid {t["semantic_danger_border"]};
    padding: 0 14px;
    min-height: 32px;
}}
QPushButton#danger:hover {{
    background: {t["semantic_danger_hover"]};
    border-color: {t["semantic_danger_fg"]};
}}
QPushButton#danger:pressed {{
    background: {t["semantic_danger_pressed"]};
}}
QPushButton#danger:disabled {{
    color: {t["text_disabled"]};
    background: {t["bg_alt_row"]};
    border-color: {t["border_subtle"]};
}}
QPushButton#dangerSolid {{
    color: {t["text_on_danger"]};
    background: {t["semantic_danger_solid"]};
    border: 1px solid {t["semantic_danger_solid"]};
    padding: 0 16px;
    min-height: 32px;
}}
QPushButton#dangerSolid:hover {{
    background: {t["semantic_danger_solid_hover"]};
    border-color: {t["semantic_danger_solid_hover"]};
}}
QPushButton#dangerSolid:pressed {{
    background: {t["semantic_danger_solid_pressed"]};
    border-color: {t["semantic_danger_solid_pressed"]};
}}
QPushButton#dangerSolid:disabled {{
    color: {t["text_disabled"]};
    background: {t["bg_alt_row"]};
    border-color: {t["border_subtle"]};
}}
QPushButton#inlineLinkButton {{
    background: transparent;
    border: none;
    color: {t["semantic_info"]};
    font-size: 12px;
    font-weight: 500;
    padding: 2px 6px;
    min-height: 20px;
}}
QPushButton#inlineLinkButton:hover {{
    text-decoration: underline;
}}
QPushButton#nav {{
    text-align: left;
    border: none;
    border-radius: {r_md}px;
    background: transparent;
    color: {t["text_secondary"]};
    padding: 0 10px;
    min-height: 44px;
    max-height: 44px;
    font-size: 14px;
    font-weight: 400;
}}
QPushButton#nav:hover {{
    background: {t["bg_nav_hover"]};
    color: {t["text_primary"]};
}}
QPushButton#nav:checked, QPushButton#nav[parentActive="true"] {{
    background: {t["brand_selected_bg"]};
    color: {t["brand_selected_fg"]};
    font-weight: 500;
}}
QPushButton#navChild {{
    text-align: left;
    border: none;
    border-radius: {r_md}px;
    background: transparent;
    color: {t["text_secondary"]};
    padding: 0 12px;
    min-height: 38px;
    max-height: 38px;
    font-size: 14px;
    font-weight: 400;
}}
QPushButton#navChild:hover {{
    background: {t["bg_nav_hover"]};
    color: {t["text_primary"]};
}}
QPushButton#navChild:checked {{
    background: {t["brand_selected_bg"]};
    color: {t["brand_selected_fg"]};
    font-weight: 500;
}}
QPushButton#themePreviewCard {{
    background: {t["bg_surface"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_lg}px;
    padding: 0;
    min-height: 160px;
    max-height: 166px;
    text-align: left;
}}
QPushButton#themePreviewCard:hover {{
    border-color: {t["border_strong"]};
    background: {t["bg_nav_hover"]};
}}
QPushButton#themePreviewCard:checked {{
    border: 1px solid {t["border_subtle"]};
    background: {t["brand_selected_bg"]};
}}
QPushButton#themePreviewCard:focus {{
    border: 1px solid {t["focus_ring"]};
    outline: none;
}}
QPushButton#transcriptionProfileCard {{
    background: {t["bg_surface"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_lg}px;
    padding: 0;
    min-height: 88px;
    text-align: left;
}}
QPushButton#transcriptionProfileCard:hover {{
    border-color: {t["border_strong"]};
    background: {t["bg_nav_hover"]};
}}
QPushButton#transcriptionProfileCard:checked {{
    border: 1px solid {t["border_subtle"]};
    background: {t["brand_selected_bg"]};
}}
QPushButton#transcriptionProfileCard:focus {{
    border: 1px solid {t["focus_ring"]};
    outline: none;
}}
QPushButton#perfProfileCard {{
    background: {t["bg_surface"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_lg}px;
    text-align: left;
    padding: 0;
}}
QPushButton#perfProfileCard:hover {{
    background: {t["bg_nav_hover"]};
    border-color: {t["border_strong"]};
}}
QPushButton#perfProfileCard:checked {{
    background: {t["brand_selected_bg"]};
    border: 1px solid {t["border_subtle"]};
}}
QPushButton#perfProfileCard:focus {{
    border: 1px solid {t["focus_ring"]};
    outline: none;
}}
QPushButton#perfDetailsToggle {{
    background: transparent;
    border: none;
    padding: 2px 0;
    min-height: 24px;
    color: {t["text_secondary"]};
    font-size: 13px;
    font-weight: 500;
    text-align: left;
}}
QPushButton#perfDetailsToggle:hover {{
    color: {t["text_primary"]};
}}
QFrame#perfDetailsPanel {{
    background: {t["bg_alt_row"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_md}px;
}}
QFrame#perfDeviceTile {{
    background: {t["bg_elevated"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_md}px;
}}
QPushButton#collapsibleHeader {{
    background: {t["bg_surface"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_lg}px;
    padding: 8px 14px 8px 34px;
    text-align: left;
    font-weight: 500;
    color: {t["text_primary"]};
}}
QPushButton#collapsibleHeader:hover {{
    border-color: {t["border_strong"]};
    background: {t["bg_alt_row"]};
}}
QPushButton#collapsibleHeader:checked {{
    border-bottom-left-radius: 0;
    border-bottom-right-radius: 0;
    border-color: {t["border_strong"]};
}}
QPushButton#projectAdvancedHeader {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: {r_lg}px;
    padding: {SPACING["sm"]}px {SPACING["md"]}px {SPACING["sm"]}px {SPACING["2xl"]}px;
    text-align: left;
    font-weight: 500;
}}
QPushButton#projectAdvancedHeader:hover {{
    background: {t["bg_nav_hover"]};
}}
QPushButton#projectAdvancedHeader:focus {{
    border: 1px solid {t["focus_ring"]};
    outline: none;
}}
QFrame#projectActionBar {{
    background: {t["bg_surface"]};
    border: 1px solid {t["border_subtle"]};
    border-top-color: {t["border_strong"]};
    border-radius: {r_xl}px;
}}
QPushButton#projectSettingsShortcut {{
    background: transparent;
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_md}px;
    color: {t["text_secondary"]};
    padding: 0 12px;
    min-width: 20px;
}}
QPushButton#projectSettingsShortcut:hover {{
    background: {t["bg_nav_hover"]};
    border-color: {t["border_strong"]};
    color: {t["text_primary"]};
}}
QFrame#collapsibleBody {{
    background: {t["bg_surface"]};
    border: 1px solid {t["border_strong"]};
    border-top: none;
    border-bottom-left-radius: {r_lg}px;
    border-bottom-right-radius: {r_lg}px;
}}
QLabel#speechBadgeSuccess, QLabel#speechBadgeWarning, QLabel#speechBadgeMuted, QLabel#speechBadgeAccent {{
    border-radius: {r_sm}px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 500;
}}
QLabel#speechBadgeSuccess {{
    background: {t["semantic_success_bg"]};
    border: 1px solid {t["semantic_success_border"]};
    color: {t["semantic_success"]};
}}
QLabel#speechBadgeWarning {{
    background: {t["semantic_warning_bg"]};
    border: 1px solid {t["semantic_warning_border"]};
    color: {t["semantic_warning"]};
}}
QLabel#speechBadgeMuted {{
    background: {t["bg_elevated"]};
    border: 1px solid {t["border_subtle"]};
    color: {t["text_secondary"]};
}}
QLabel#speechBadgeAccent {{
    background: {t["brand_selected_bg"]};
    border: 1px solid {t["brand_border_soft"]};
    color: {t["brand_selected_fg"]};
}}
QPushButton#videoPreviewRetry {{
    padding: 0 14px;
    min-height: 32px;
}}

/* Accessible Focus Indicators (controlled 1px restrained focus ring, no layout shift) */
QPushButton:focus, QPushButton#primary:focus, QPushButton#danger:focus, QPushButton#dangerSolid:focus,
QPushButton#subtle:focus, QPushButton#ghost:focus, QPushButton#iconButton:focus,
QPushButton#compactButton:focus, QPushButton#viewToggle:focus, QPushButton#collapsibleHeader:focus,
QPushButton#projectSettingsShortcut:focus, QPushButton#depRowAction:focus, QPushButton#cancelDownload:focus,
QPushButton#videoPreviewRetry:focus, QTableWidget:focus {{
    border: 1px solid {t["focus_ring"]};
    outline: none;
}}
QPushButton#nav:focus, QPushButton#navChild:focus,
QPushButton#nav:checked:focus, QPushButton#navChild:checked:focus {{
    border: 1px solid {t["focus_ring"]};
    outline: none;
}}

/* Text Inputs, SpinBoxes, ComboBoxes — standardized 34px control height & clean padding */
QLineEdit, QTextEdit, QPlainTextEdit {{
    background: {t["bg_input"]};
    border: 1px solid {t["border_input"]};
    border-radius: {r_md}px;
    padding: 0 12px;
    min-height: 32px;
    color: {t["text_primary"]};
    selection-background-color: {t["brand_primary"]};
    selection-color: {t["text_on_brand"]};
}}
QTextEdit, QPlainTextEdit {{
    padding: 8px 12px;
}}
QLineEdit:hover, QTextEdit:hover, QPlainTextEdit:hover {{
    background: {t["bg_input_hover"]};
    border-color: {t["border_strong"]};
}}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus {{
    background: {t["bg_input"]};
    border: 1px solid {t["focus_ring"]};
    outline: none;
}}
QLineEdit[invalid="true"], QTextEdit[invalid="true"], QPlainTextEdit[invalid="true"] {{
    border: 1.5px solid {t["semantic_danger_fg"]};
}}
QLineEdit:disabled, QTextEdit:disabled, QPlainTextEdit:disabled {{
    color: {t["text_disabled"]};
    background: {t["bg_alt_row"]};
    border-color: {t["border_subtle"]};
}}
QPlainTextEdit#logView {{
    font-family: {mono_font};
    font-size: 12px;
    background: {t["bg_alt_row"]};
    border-color: {t["border_subtle"]};
}}

QSpinBox, QDoubleSpinBox {{
    background: {t["bg_input"]};
    border: 1px solid {t["border_input"]};
    border-radius: {r_md}px;
    padding: 0 30px 0 12px;
    min-height: 32px;
    max-height: 34px;
    color: {t["text_primary"]};
    selection-background-color: {t["brand_primary"]};
    selection-color: {t["text_on_brand"]};
}}
QSpinBox#centeredSpin {{
    padding: 0 28px 0 4px;
    qproperty-alignment: AlignCenter;
}}
QSpinBox:hover, QDoubleSpinBox:hover {{
    background: {t["bg_input_hover"]};
    border-color: {t["border_strong"]};
}}
QSpinBox:focus, QDoubleSpinBox:focus {{
    background: {t["bg_input"]};
    border: 1px solid {t["focus_ring"]};
    outline: none;
}}
QSpinBox[invalid="true"], QDoubleSpinBox[invalid="true"] {{
    border: 1.5px solid {t["semantic_danger_fg"]};
}}
QSpinBox:disabled, QDoubleSpinBox:disabled {{
    color: {t["text_disabled"]};
    background: {t["bg_alt_row"]};
    border-color: {t["border_subtle"]};
}}
QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    top: 1px;
    right: 1px;
    width: 26px;
    height: 16px;
    border-left: 1px solid {t["border_subtle"]};
    border-bottom: 1px solid {t["border_subtle"]};
    border-top-right-radius: {r_md - 1}px;
    background: transparent;
}}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    bottom: 1px;
    right: 1px;
    width: 26px;
    height: 16px;
    border-left: 1px solid {t["border_subtle"]};
    border-bottom-right-radius: {r_md - 1}px;
    background: transparent;
}}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
    background: {t["bg_hover"]};
}}
QSpinBox::up-button:pressed, QDoubleSpinBox::up-button:pressed,
QSpinBox::down-button:pressed, QDoubleSpinBox::down-button:pressed {{
    background: {t["bg_pressed"]};
}}
QSpinBox::up-button:disabled, QDoubleSpinBox::up-button:disabled,
QSpinBox::down-button:disabled, QDoubleSpinBox::down-button:disabled {{
    background: transparent;
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
    image: url("{spin_up}");
    width: 12px;
    height: 12px;
}}
QSpinBox::up-arrow:disabled, QSpinBox::up-arrow:off,
QDoubleSpinBox::up-arrow:disabled, QDoubleSpinBox::up-arrow:off {{
    image: url("{spin_up_dis}");
    width: 12px;
    height: 12px;
}}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
    image: url("{spin_down}");
    width: 12px;
    height: 12px;
}}
QSpinBox::down-arrow:disabled, QSpinBox::down-arrow:off,
QDoubleSpinBox::down-arrow:disabled, QDoubleSpinBox::down-arrow:off {{
    image: url("{spin_down_dis}");
    width: 12px;
    height: 12px;
}}

QComboBox {{
    background: {t["bg_input"]};
    border: 1px solid {t["border_input"]};
    border-radius: {r_md}px;
    padding: 0 32px 0 12px;
    min-height: 32px;
    max-height: 34px;
    color: {t["text_primary"]};
    selection-background-color: {t["brand_primary"]};
    selection-color: {t["text_on_brand"]};
}}
QComboBox:hover {{
    background: {t["bg_input_hover"]};
    border-color: {t["border_strong"]};
}}
QComboBox:focus {{
    background: {t["bg_input"]};
    border: 1px solid {t["focus_ring"]};
    outline: none;
}}
QComboBox[invalid="true"] {{
    border: 1.5px solid {t["semantic_danger_fg"]};
}}
QComboBox:disabled {{
    color: {t["text_disabled"]};
    background: {t["bg_alt_row"]};
    border-color: {t["border_subtle"]};
}}
QComboBox::drop-down {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    top: 1px;
    bottom: 1px;
    right: 1px;
    width: 28px;
    border: none;
    border-top-right-radius: {r_md - 1}px;
    border-bottom-right-radius: {r_md - 1}px;
    background: transparent;
}}
QComboBox::drop-down:hover {{
    background: {t["bg_hover"]};
}}
QComboBox::down-arrow {{
    image: url("{chev_down}");
    width: 12px;
    height: 12px;
}}
QComboBox QLineEdit, QAbstractSpinBox QLineEdit {{
    background: transparent;
    border: none;
    border-radius: 0;
    padding: 0;
    margin: 0;
    min-height: 0;
    max-height: none;
}}
QComboBox QLineEdit:hover, QComboBox QLineEdit:focus,
QAbstractSpinBox QLineEdit:hover, QAbstractSpinBox QLineEdit:focus {{
    background: transparent;
    border: none;
    outline: none;
}}
QFrame#comboPopupContainer, QComboBox QAbstractItemView, QComboBox QListView {{
    background-color: {t["bg_popup"]};
    color: {t["text_primary"]};
    selection-background-color: {t["brand_selected_bg"]};
    selection-color: {t["text_primary"]};
    border: 1px solid {t["border_strong"]};
    border-radius: {r_lg}px;
    padding: 4px;
    outline: none;
}}
QComboBox QAbstractItemView::item {{
    background-color: {t["bg_popup"]};
    color: {t["text_primary"]};
    border: none;
    padding: 6px 10px;
    border-radius: {r_sm}px;
    min-height: 24px;
}}
QComboBox QAbstractItemView::item:hover {{
    background-color: {t["bg_hover"]};
}}
QComboBox QAbstractItemView::item:selected {{
    background-color: {t["brand_selected_bg"]};
    color: {t["text_primary"]};
}}

/* Checkboxes & Radio buttons — transparent widget, 18x18 indicator, zero label focus box */
QCheckBox, QRadioButton {{
    spacing: 8px;
    padding: 2px 0;
    min-height: 24px;
    background: transparent;
    border: none;
    outline: none;
    color: {t["text_primary"]};
}}
QCheckBox:hover, QCheckBox:checked, QCheckBox:focus, QCheckBox:checked:focus,
QRadioButton:hover, QRadioButton:checked, QRadioButton:focus, QRadioButton:checked:focus {{
    background: transparent;
    border: none;
    outline: none;
}}
QCheckBox:disabled, QRadioButton:disabled {{
    color: {t["text_disabled"]};
}}
QCheckBox::indicator {{
    width: 18px;
    height: 18px;
    border: 1.5px solid {t["border_input"]};
    border-radius: {r_sm}px;
    background: {t["bg_input"]};
}}
QCheckBox::indicator:hover {{
    border-color: {t["border_strong"]};
    background: {t["bg_input_hover"]};
}}
QCheckBox::indicator:focus {{
    border-color: {t["border_strong"]};
}}
QCheckBox::indicator:checked {{
    background: {t["brand_primary"]};
    border: 1.5px solid {t["brand_primary"]};
    image: url("{check_svg}");
}}
QCheckBox::indicator:checked:hover {{
    background: {t["brand_primary_hover"]};
    border-color: {t["brand_primary_hover"]};
}}
QCheckBox::indicator:checked:focus {{
    background: {t["brand_primary"]};
    border: 1.5px solid {t["brand_primary_hover"]};
    image: url("{check_svg}");
}}
QCheckBox::indicator:disabled {{
    background: {t["bg_alt_row"]};
    border-color: {t["border_subtle"]};
}}
QCheckBox::indicator:checked:disabled {{
    background: {t["brand_disabled_bg"]};
    border-color: {t["brand_disabled_border"]};
    image: url("{check_svg}");
}}
QRadioButton::indicator {{
    width: 18px;
    height: 18px;
    border: 1.5px solid {t["border_input"]};
    border-radius: 9px;
    background: {t["bg_input"]};
}}
QRadioButton::indicator:hover {{
    border-color: {t["border_strong"]};
    background: {t["bg_input_hover"]};
}}
QRadioButton::indicator:focus {{
    border-color: {t["border_strong"]};
}}
QRadioButton::indicator:checked {{
    background: {t["bg_input"]};
    border: 5px solid {t["brand_primary"]};
}}
QRadioButton::indicator:checked:hover {{
    border-color: {t["brand_primary_hover"]};
}}
QRadioButton::indicator:checked:focus {{
    border-color: {t["brand_primary_hover"]};
}}
QRadioButton::indicator:disabled {{
    background: {t["bg_alt_row"]};
    border-color: {t["border_subtle"]};
}}
QRadioButton::indicator:checked:disabled {{
    background: {t["bg_alt_row"]};
    border: 5px solid {t["brand_disabled_border"]};
}}

/* Tables */
QTableWidget {{
    background: {t["bg_surface"]};
    alternate-background-color: {t["bg_alt_row"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_lg}px;
    gridline-color: {t["border_subtle"]};
    color: {t["text_primary"]};
}}
QHeaderView::section {{
    background: {t["bg_alt_row"]};
    color: {t["text_secondary"]};
    border: none;
    border-bottom: 1px solid {t["border_subtle"]};
    padding: 8px 12px;
    font-size: 12px;
    font-weight: 500;
}}

/* Progress bars & Sliders */
QProgressBar {{
    background: {t["bg_elevated"]};
    border: none;
    border-radius: {r_sm}px;
    height: 6px;
    text-align: center;
    color: transparent;
}}
QProgressBar::chunk {{
    background: {t["brand_primary"]};
    border-radius: {r_sm}px;
}}
QSlider::groove:horizontal {{
    height: 4px;
    background: {t["border_subtle"]};
    border-radius: 2px;
}}
QSlider::sub-page:horizontal {{
    height: 4px;
    background: {t["brand_primary"]};
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    width: 14px;
    height: 14px;
    margin: -5px 0;
    background: {t["brand_primary"]};
    border: 2px solid {t["bg_surface"]};
    border-radius: 7px;
}}
QSplitter::handle {{
    background: transparent;
}}
QSplitter::handle:hover {{
    background: {t["border_subtle"]};
    border-radius: 2px;
}}

/* Transfer & Speech progress (tabular monospace digits for live metrics) */
QWidget#downloadView, QWidget#downloadView QLabel, QWidget#metricCell,
QFrame#summaryPill QLabel {{
    background: transparent;
}}
QFrame#transferIndicator {{
    background: {t["brand_primary"]};
    border-radius: 4px;
}}
QLabel#transferStatus {{
    color: {t["text_primary"]};
    font-weight: 500;
}}
QLabel#transferSummary, QLabel#transferMetric, QLabel#transferPercent {{
    font-family: {mono_font};
}}
QLabel#transferSummary {{
    color: {t["text_secondary"]};
    font-size: 12px;
}}
QLabel#transferMetricLabel {{
    color: {t["text_supporting"]};
    font-size: 11px;
    font-weight: 400;
}}
QLabel#transferMetric {{
    color: {t["text_primary"]};
    font-size: 13px;
}}
QLabel#transferPercent {{
    min-width: 64px;
    color: {t["brand_selected_fg"]};
    font-size: 15px;
    font-weight: 500;
}}
QLabel#transferPercentCompact {{
    font-family: {mono_font};
    min-width: 52px;
    color: {t["brand_selected_fg"]};
    font-size: 13px;
    font-weight: 500;
}}
QProgressBar#downloadTransfer {{
    background: {t["bg_elevated"]};
    border-radius: {r_sm}px;
}}
QProgressBar#downloadTransfer::chunk {{
    background: {t["brand_primary"]};
    border-radius: {r_sm}px;
}}
QPushButton#cancelDownload {{
    color: {t["semantic_danger_fg"]};
    background: {t["semantic_danger_bg"]};
    border: 1px solid {t["semantic_danger_border"]};
    padding: 0 12px;
    min-height: 30px;
}}
QPushButton#cancelDownload:hover {{
    background: {t["semantic_danger_hover"]};
    border-color: {t["semantic_danger_fg"]};
}}

/* Queue Pipeline Stepper, Interactive Metrics, Jira-Style Table & Logs */
QWidget#queueOverviewHost, QWidget#queueTransparent, QStackedWidget#queueStack {{
    background: transparent;
    border: none;
}}
QFrame#queueMetricCard {{
    background: {t["bg_surface"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_lg}px;
}}
QFrame#queueMetricCard:hover {{
    background: {t["bg_nav_hover"]};
    border-color: {t["border_strong"]};
}}
QFrame#queueMetricCard[selected="true"] {{
    background: {t["brand_selected_bg"]};
    border: 1px solid {t["border_subtle"]};
}}
QFrame#queueMetricCard:focus {{
    border: 1px solid {t["focus_ring"]};
    outline: none;
}}
QLabel#queueMetricLabel {{
    color: {t["text_secondary"]};
    font-size: 12px;
    font-weight: 400;
    background: transparent;
}}
QLabel#queueMetricValue {{
    font-family: "{family}";
    color: {t["text_primary"]};
    font-size: 24px;
    font-weight: 500;
    background: transparent;
}}
QLabel#queueEngineStatus {{
    color: {t["text_secondary"]};
    font-size: 12px;
    font-weight: 400;
    background: transparent;
}}
QFrame#queueIdlePanel, QFrame#queueActivePanel, QFrame#queueTableCard, QFrame#queueLogsPanel {{
    background: {t["bg_surface"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_lg}px;
}}
QPushButton#queueLogsToggle {{
    background: transparent;
    border: none;
    border-radius: {r_sm}px;
    color: {t["text_primary"]};
    font-size: 13px;
    font-weight: 500;
    text-align: left;
    padding: 2px 4px;
    min-height: 24px;
    max-height: 28px;
}}
QPushButton#queueLogsToggle:hover {{
    color: {t["brand_selected_fg"]};
}}
QPushButton#queueLogsToggle:focus {{
    border: 1px solid {t["focus_ring"]};
    outline: none;
}}
QFrame#queueStageBox {{
    background: {t["bg_alt_row"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_lg}px;
}}
QFrame#queueTableHeader {{
    background: {t["bg_alt_row"]};
    border: none;
    border-top: 1px solid {t["border_subtle"]};
    border-bottom: 1px solid {t["border_subtle"]};
}}
QLabel#queueColHeader {{
    color: {t["text_supporting"]};
    font-size: 11px;
    font-weight: 500;
    background: transparent;
}}
QPushButton#queueExpandBtn {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: {r_sm}px;
    padding: 0;
    min-width: 22px;
    max-width: 22px;
    min-height: 22px;
    max-height: 22px;
}}
QPushButton#queueExpandBtn:hover {{
    background: {t["bg_hover"]};
    border-color: transparent;
}}
QPushButton#queueExpandBtn:pressed {{
    background: {t["bg_pressed"]};
}}
QPushButton#queueExpandBtn:focus {{
    border: 1px solid {t["focus_ring"]};
    outline: none;
}}
QPushButton#queueExpandBtn:disabled {{
    background: transparent;
    border-color: transparent;
}}
QFrame#sourceBadge, QFrame#sourceBadgeCompact {{
    background: {t["bg_elevated"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_sm}px;
}}
QLabel#sourceBadgeText {{
    font-size: 11px;
    font-weight: 500;
    color: {t["text_secondary"]};
    background: transparent;
}}
QLabel#queueOverallPill {{
    background: {t["bg_elevated"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_sm}px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 500;
    color: {t["text_secondary"]};
}}
QFrame#queueRowDetail {{
    background: {t["bg_alt_row"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_lg}px;
}}
QProgressBar#queueMiniProgress {{
    background: {t["bg_elevated"]};
    border: none;
    border-radius: 2px;
    min-height: 4px;
    max-height: 4px;
}}
QProgressBar#queueMiniProgress::chunk {{
    background: {t["brand_primary"]};
    border-radius: 2px;
}}
QPushButton#queueErrorCountBadge {{
    background: {t["semantic_danger_bg"]};
    border: 1px solid {t["semantic_danger_border"]};
    border-radius: {r_sm}px;
    color: {t["semantic_danger_fg"]};
    padding: 1px 8px;
    min-height: 20px;
    max-height: 22px;
    font-size: 11px;
    font-weight: 500;
}}
QPushButton#queueErrorCountBadge:hover {{
    background: {t["semantic_danger_hover"]};
}}
QFrame#pipelineStepper {{
    background-color: {t["bg_alt_row"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_lg}px;
}}
QLabel#queueErrorSummary {{
    font-size: 12px;
    color: {t["semantic_danger_fg"]};
    background: transparent;
}}
QLabel#queueErrorDetails {{
    background-color: {t["bg_surface"]};
    border: 1px solid {t["semantic_danger_border"]};
    border-radius: {r_md}px;
    padding: 8px 10px;
    font-family: {mono_font};
    font-size: 11px;
    color: {t["text_primary"]};
}}
QLabel#queueRecoveryBanner {{
    font-size: 12px;
    color: {t["semantic_warning"]};
    margin-left: 28px;
    background: transparent;
}}
QLabel#queueRecoveryBanner[tone="danger"] {{
    color: {t["semantic_danger_fg"]};
}}

/* Caption Template cards */
QFrame#captionCard {{
    background: {t["bg_surface"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_lg}px;
}}
QFrame#captionCard:hover {{
    border-color: {t["border_strong"]};
}}
QFrame#captionCard[playing="true"] {{
    border-color: {t["border_strong"]};
}}
QFrame#captionCard[selected="true"] {{
    background: {t["brand_selected_bg"]};
    border: 1px solid {t["border_subtle"]};
}}
QLabel#captionTitle {{
    background: transparent;
    color: {t["text_primary"]};
    font-size: 14px;
    font-weight: 500;
}}
QLabel#captionDescription {{
    background: transparent;
    color: {t["text_secondary"]};
    font-size: 12px;
}}
QProgressBar#captionPreviewProgress {{
    background: {t["bg_elevated"]};
    border-radius: 1px;
}}
QProgressBar#captionPreviewProgress::chunk {{
    background: {t["brand_primary"]};
    border-radius: 1px;
}}
QPushButton#captionPreviewPlay, QPushButton#captionPreviewReplay, QPushButton#captionSelect {{
    padding: 6px 10px;
}}
QPushButton#captionSelect[selected="true"] {{
    background: {t["brand_selected_bg"]};
    color: {t["brand_selected_fg"]};
    border-color: {t["border_subtle"]};
}}

/* Scrollbars */
QAbstractScrollArea::corner {{
    background: transparent;
    border: none;
}}
QScrollBar:vertical {{
    width: 10px;
    background: transparent;
    border: none;
    border-radius: 5px;
    margin: 2px 1px;
    padding: 1px;
}}
QScrollBar::handle:vertical {{
    background: {t["border_strong"]};
    min-height: 36px;
    border: none;
    border-radius: 4px;
}}
QScrollBar::handle:vertical:hover {{
    background: {t["text_supporting"]};
}}
QScrollBar::handle:vertical:pressed {{
    background: {t["text_secondary"]};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::up-arrow:vertical, QScrollBar::down-arrow:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: transparent;
    border: none;
    height: 0px;
    width: 0px;
}}
QScrollBar:horizontal {{
    height: 10px;
    background: transparent;
    border: none;
    border-radius: 5px;
    margin: 1px 2px;
    padding: 1px;
}}
QScrollBar::handle:horizontal {{
    background: {t["border_strong"]};
    min-width: 36px;
    border: none;
    border-radius: 4px;
}}
QScrollBar::handle:horizontal:hover {{
    background: {t["text_supporting"]};
}}
QScrollBar::handle:horizontal:pressed {{
    background: {t["text_secondary"]};
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::left-arrow:horizontal, QScrollBar::right-arrow:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: transparent;
    border: none;
    height: 0px;
    width: 0px;
}}

/* Summary KPIs, Status Lozenges, Cards, Tabs */
QFrame#summaryPill {{
    background: {t["bg_alt_row"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_md}px;
}}
QLabel#summaryValue {{
    font-family: "{family}";
    font-size: 16px;
    font-weight: 500;
    color: {t["text_primary"]};
}}
QFrame#clipLibraryCard {{
    background: {t["bg_surface"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_md}px;
}}
QFrame#queueRowCard {{
    background: transparent;
    border: none;
    border-left: 2px solid transparent;
    border-bottom: 1px solid {t["border_subtle"]};
    border-radius: 0px;
}}
QFrame#cacheItemRow {{
    background: {t["bg_alt_row"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_md}px;
}}
QFrame#cacheItemRow:hover {{
    border-color: {t["border_strong"]};
}}
QFrame#clipLibraryCard:hover {{
    background: {t["bg_alt_row"]};
    border-color: {t["border_strong"]};
}}
QFrame#queueRowCard:hover {{
    background: {t["bg_nav_hover"]};
}}
QFrame#clipLibraryCard[selected="true"] {{
    background: {t["brand_selected_bg"]};
    border: 1px solid {t["border_subtle"]};
}}
QFrame#queueRowCard[selected="true"] {{
    background: {t["brand_selected_bg"]};
    border-left: 2px solid {t["brand_primary"]};
}}
QLabel#scorePill {{
    font-family: {mono_font};
    background: {t["bg_elevated"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_sm}px;
    padding: 2px 7px;
    font-size: 11px;
    font-weight: 500;
    color: {t["text_primary"]};
}}
QLabel#statusChip {{
    background: {t["bg_elevated"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_sm}px;
    padding: 2px 8px;
    min-height: 18px;
    font-size: 11px;
    font-weight: 500;
    color: {t["text_secondary"]};
}}
QLabel#statusChip[tone="success"] {{
    background: {t["semantic_success_bg"]};
    border-color: {t["semantic_success_border"]};
    color: {t["semantic_success"]};
}}
QLabel#statusChip[tone="warning"] {{
    background: {t["semantic_warning_bg"]};
    border-color: {t["semantic_warning_border"]};
    color: {t["semantic_warning"]};
}}
QLabel#statusChip[tone="danger"] {{
    background: {t["semantic_danger_bg"]};
    border-color: {t["semantic_danger_border"]};
    color: {t["semantic_danger_fg"]};
}}
QLabel#statusChip[tone="info"] {{
    background: {t["semantic_info_bg"]};
    border-color: {t["semantic_info_border"]};
    color: {t["semantic_info"]};
}}
QPushButton#viewToggle {{
    background: {t["bg_surface"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_sm}px;
    padding: 0;
    min-width: 28px;
    min-height: 28px;
    color: {t["text_secondary"]};
}}
QPushButton#viewToggle:hover {{
    background: {t["bg_nav_hover"]};
    border-color: {t["border_strong"]};
}}
QPushButton#viewToggle:checked {{
    background: {t["brand_selected_bg"]};
    border-color: {t["brand_primary"]};
    color: {t["brand_selected_fg"]};
}}
QFrame#selectionToolbar {{
    background: {t["bg_elevated"]};
    border: 1px solid {t["border_strong"]};
    border-radius: {r_md}px;
}}
QFrame#clipLibraryCard[checked="true"], QFrame#queueRowCard[checked="true"] {{
    background: {t["brand_selected_bg"]};
    border: 1px solid {t["border_subtle"]};
}}
QPushButton#clipDeleteButton {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: {r_sm}px;
    padding: 0;
    min-width: 24px;
    max-width: 24px;
    min-height: 24px;
    max-height: 24px;
}}
QPushButton#clipDeleteButton:hover {{
    background: {t["semantic_danger_bg"]};
    border-color: transparent;
}}
QPushButton#clipCopyButton {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: {r_sm}px;
    padding: 0;
    min-width: 22px;
    max-width: 22px;
    min-height: 22px;
    max-height: 22px;
}}
QPushButton#clipCopyButton:hover {{
    background: {t["bg_hover"]};
    border-color: transparent;
}}
QPushButton#clipCopyButton:disabled {{
    background: transparent;
    border-color: transparent;
}}
QLabel#clipScoreBadge, QLabel#clipDurationBadge, QLabel#clipStatusBadge {{
    background: {t["bg_elevated"]};
    border: none;
    border-radius: {r_sm}px;
    padding: 2px 7px;
    min-height: 18px;
    max-height: 22px;
    font-family: "{family}";
    font-size: 11px;
    font-weight: 400;
    color: {t["text_secondary"]};
}}
QLabel#clipScoreBadge {{
    font-weight: 500;
    color: {t["text_primary"]};
}}
QLabel#clipStatusBadge[tone="success"] {{
    background: {t["semantic_success_bg"]};
    color: {t["semantic_success"]};
}}
QLabel#clipStatusBadge[tone="warning"] {{
    background: {t["semantic_warning_bg"]};
    color: {t["semantic_warning"]};
}}
QLabel#clipStatusBadge[tone="danger"] {{
    background: {t["semantic_danger_bg"]};
    color: {t["semantic_danger_fg"]};
}}
QPushButton#cardOverflowButton {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: {r_sm}px;
    padding: 0;
    min-width: 26px;
    min-height: 26px;
}}
QPushButton#cardOverflowButton:hover {{
    background: {t["bg_hover"]};
    border-color: {t["border_subtle"]};
}}
QPushButton#cardOverflowButton::menu-indicator, QPushButton#iconButton::menu-indicator {{
    image: none;
    width: 0px;
}}
QFrame#selectionToolbar QPushButton,
QWidget#clipFooterRow QPushButton {{
    padding: 0 9px;
}}
QPushButton#compactButton {{
    padding: 0 10px;
    font-size: 12px;
    min-height: 26px;
    max-height: 28px;
}}
QPushButton#queueRowAction {{
    background: {t["bg_surface"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_md}px;
    padding: 0 10px;
    font-size: 12px;
    font-weight: 500;
    color: {t["text_primary"]};
    min-height: 28px;
    max-height: 28px;
}}
QPushButton#queueRowAction:hover {{
    background: {t["bg_nav_hover"]};
    border-color: {t["border_strong"]};
}}
QPushButton#queueRowAction:pressed {{
    background: {t["bg_pressed"]};
}}
QPushButton#queueRowAction:focus {{
    border: 1px solid {t["focus_ring"]};
    outline: none;
}}
QPushButton#queueRowAction:disabled {{
    color: {t["text_disabled"]};
    background: {t["bg_alt_row"]};
    border-color: {t["border_subtle"]};
}}
QPushButton#queueRowAction[role="primary"] {{
    background: {t["brand_primary"]};
    border-color: {t["brand_primary"]};
    color: {t["text_on_brand"]};
}}
QPushButton#queueRowAction[role="primary"]:hover {{
    background: {t["brand_primary_hover"]};
    border-color: {t["brand_primary_hover"]};
}}
QPushButton#queueRowAction[role="primary"]:pressed {{
    background: {t["brand_primary_pressed"]};
    border-color: {t["brand_primary_pressed"]};
}}
QPushButton#queueRowAction[role="primary"]:disabled {{
    background: {t["brand_disabled_bg"]};
    border-color: {t["brand_disabled_border"]};
    color: {t["brand_disabled_fg"]};
}}
QPushButton#queueRowAction[role="danger"] {{
    background: {t["semantic_danger_bg"]};
    border-color: {t["semantic_danger_border"]};
    color: {t["semantic_danger_fg"]};
}}
QPushButton#queueRowAction[role="danger"]:hover {{
    background: {t["semantic_danger_hover"]};
    border-color: {t["semantic_danger_fg"]};
}}
QPushButton#queueRowAction[role="danger"]:pressed {{
    background: {t["semantic_danger_pressed"]};
}}
QPushButton#queueRowAction[role="danger"]:disabled {{
    color: {t["text_disabled"]};
    background: {t["bg_alt_row"]};
    border-color: {t["border_subtle"]};
}}
QPushButton#queueMenuBtn {{
    background: {t["bg_surface"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_md}px;
    padding: 0;
    min-width: 28px;
    max-width: 28px;
    min-height: 28px;
    max-height: 28px;
}}
QPushButton#queueMenuBtn:hover {{
    background: {t["bg_nav_hover"]};
    border-color: {t["border_strong"]};
}}
QPushButton#queueMenuBtn:pressed {{
    background: {t["bg_pressed"]};
}}
QPushButton#queueMenuBtn:focus {{
    border: 1px solid {t["focus_ring"]};
    outline: none;
}}
QPushButton#sourceTab {{
    background: {t["bg_surface"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_md}px;
    padding: 0 14px;
    min-height: 34px;
    color: {t["text_secondary"]};
    font-weight: 400;
}}
QPushButton#sourceTab:hover {{
    background: {t["bg_nav_hover"]};
    border-color: {t["border_strong"]};
    color: {t["text_primary"]};
}}
QPushButton#sourceTab:checked {{
    background: {t["brand_selected_bg"]};
    border-color: {t["border_subtle"]};
    color: {t["brand_selected_fg"]};
    font-weight: 500;
}}
QPushButton#sourceTab:focus {{
    border: 1px solid {t["focus_ring"]};
    outline: none;
}}
QPushButton#clipCountPreset {{
    background: {t["bg_surface"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_md}px;
    padding: 0;
    min-width: 34px;
    max-width: 34px;
    min-height: 30px;
    max-height: 32px;
    color: {t["text_secondary"]};
    font-size: 12px;
    font-weight: 500;
}}
QPushButton#clipCountPreset:hover {{
    background: {t["bg_nav_hover"]};
    border-color: {t["border_strong"]};
    color: {t["text_primary"]};
}}
QPushButton#clipCountPreset:checked {{
    background: {t["brand_selected_bg"]};
    border-color: {t["border_subtle"]};
    color: {t["brand_selected_fg"]};
}}
QPushButton#clipCountPreset:focus {{
    border: 1px solid {t["focus_ring"]};
    outline: none;
}}
QPushButton#filterTab {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: {r_md}px;
    padding: 0 10px;
    min-height: 30px;
    max-height: 32px;
    color: {t["text_secondary"]};
    font-size: 12px;
    font-weight: 400;
}}
QPushButton#filterTab:hover {{
    background: {t["bg_nav_hover"]};
    color: {t["text_primary"]};
}}
QPushButton#filterTab:pressed {{
    background: {t["bg_pressed"]};
}}
QPushButton#filterTab:checked {{
    background: {t["brand_selected_bg"]};
    border-color: transparent;
    color: {t["brand_selected_fg"]};
    font-weight: 500;
}}
QPushButton#filterTab:focus {{
    border: 1px solid {t["focus_ring"]};
    outline: none;
}}
QFrame#playerStage {{
    background: {t["bg_player"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_lg}px;
}}
QPushButton#iconButton {{
    background: {t["bg_surface"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_md}px;
    padding: 0 8px;
    min-height: 30px;
}}
QPushButton#iconButton:hover {{
    background: {t["bg_nav_hover"]};
    border-color: {t["border_strong"]};
}}
QPushButton#iconButton::menu-indicator {{
    subcontrol-origin: padding;
    subcontrol-position: right center;
    right: 6px;
}}

/* Dependency Manager & Missing Dependency Banner */
QFrame#missingDepsBanner {{
    background: {t["semantic_warning_bg"]};
    border: 1px solid {t["semantic_warning_border"]};
    border-radius: {r_md}px;
}}
QLabel#missingDepsTitle {{
    background: transparent;
    color: {t["text_primary"]};
    font-size: 13px;
    font-weight: 500;
}}
QLabel#missingDepsDetail {{
    background: transparent;
    color: {t["text_secondary"]};
    font-size: 12px;
    font-weight: 400;
}}
QFrame#depListSurface {{
    background: {t["bg_surface"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_lg}px;
}}
QWidget#depRow {{
    background: transparent;
}}
QFrame#depRowDivider {{
    background: {t["border_subtle"]};
    max-height: 1px;
    min-height: 1px;
    border: none;
}}
QFrame#depStageCard {{
    background: {t["bg_alt_row"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_md}px;
}}
QLabel#depSectionLabel {{
    background: transparent;
    color: {t["text_secondary"]};
    font-size: 12px;
    font-weight: 500;
}}
QLabel#depRowTitle {{
    background: transparent;
    color: {t["text_primary"]};
    font-size: 13px;
    font-weight: 500;
}}
QLabel#depRowSubtitle {{
    background: transparent;
    color: {t["text_secondary"]};
    font-size: 12px;
    font-weight: 300;
}}
QLabel#depLightValue {{
    background: transparent;
    color: {t["text_primary"]};
    font-size: 13px;
    font-weight: 400;
}}
QLabel#depLightMuted {{
    background: transparent;
    color: {t["text_secondary"]};
    font-size: 12px;
    font-weight: 300;
}}
QLabel#depKindBadge {{
    background: {t["bg_elevated"]};
    border: 1px solid {t["border_subtle"]};
    border-radius: {r_sm}px;
    padding: 1px 6px;
    color: {t["text_supporting"]};
    font-size: 11px;
    font-weight: 400;
}}
QLabel#depStageTitle {{
    background: transparent;
    color: {t["text_primary"]};
    font-size: 13px;
    font-weight: 500;
}}
QLabel#depStageMetrics {{
    background: transparent;
    font-family: {mono_font};
    color: {t["text_secondary"]};
    font-size: 11px;
    font-weight: 400;
}}
QProgressBar#depOverallBar {{
    background: {t["bg_elevated"]};
    border: none;
    border-radius: 3px;
    height: 6px;
    max-height: 6px;
}}
QProgressBar#depOverallBar::chunk {{
    background: {t["brand_primary"]};
    border-radius: 3px;
}}
QProgressBar#depRowBar {{
    background: {t["bg_elevated"]};
    border: none;
    border-radius: 2px;
    height: 4px;
    max-height: 4px;
}}
QProgressBar#depRowBar::chunk {{
    background: {t["brand_primary"]};
    border-radius: 2px;
}}
QPushButton#depRowAction {{
    min-height: 28px;
    max-height: 28px;
    padding: 0 10px;
    font-size: 12px;
    font-weight: 500;
}}

/* Menus & Tooltips (Overlay elevation) */
QMenu {{
    background: {t["bg_popup"]};
    border: 1px solid {t["border_strong"]};
    border-radius: {r_md}px;
    padding: 4px;
}}
QMenu::item {{
    padding: 6px 12px;
    border-radius: {r_sm}px;
    color: {t["text_primary"]};
}}
QMenu::item:selected {{
    background: {t["bg_hover"]};
}}
QMenu::item:disabled {{
    color: {t["text_disabled"]};
}}
QMenu::separator {{
    height: 1px;
    background: {t["border_subtle"]};
    margin: 4px 6px;
}}
QToolTip {{
    background: {t["bg_popup"]};
    color: {t["text_primary"]};
    border: 1px solid {t["border_strong"]};
    border-radius: {r_sm}px;
    padding: 5px 9px;
    font-size: 12px;
}}
"""
    _STYLESHEET_CACHE[cache_key] = qss
    return qss


def detect_system_theme() -> ResolvedTheme:
    """Detect native OS light/dark appearance via Qt 6.5+ QStyleHints."""
    app = QApplication.instance()
    if app is not None:
        try:
            scheme = app.styleHints().colorScheme()
            if scheme == Qt.ColorScheme.Light:
                return "light"
            if scheme == Qt.ColorScheme.Dark:
                return "dark"
        except Exception:
            pass
    return "light"


class SectionCard(QFrame):
    """Structured neutral card container with clean internal title header."""

    def __init__(
        self,
        title: str = "",
        subtitle: str = "",
        parent: QWidget | None = None,
        *,
        vector_text: bool = False,
    ) -> None:
        super().__init__(parent, objectName="card")
        self.root_layout = QVBoxLayout(self)
        self.root_layout.setContentsMargins(*(SPACING["md"],) * 4)
        self.root_layout.setSpacing(SPACING["ms"])
        if title:
            from .vector_text import VectorLabel

            label_cls = VectorLabel if vector_text else QLabel
            header = QVBoxLayout()
            header.setContentsMargins(0, 0, 0, 0)
            header.setSpacing(SPACING["2xs"])
            self.title_label = label_cls(title, objectName="cardTitle")
            self.title_label.setWordWrap(True)
            header.addWidget(self.title_label)
            if subtitle:
                self.subtitle_label = label_cls(subtitle, objectName="muted")
                self.subtitle_label.setWordWrap(True)
                header.addWidget(self.subtitle_label)
            else:
                self.subtitle_label = None
            self.root_layout.addLayout(header)
        else:
            self.title_label = None
            self.subtitle_label = None

    def body_layout(self) -> QVBoxLayout:
        return self.root_layout


class ThemeManager(QObject):
    """Application-wide ThemeManager supporting Light (default), Dark, and System appearance modes."""

    theme_changed = Signal(str)  # Emits resolved theme: "dark" | "light"

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._mode: AppearanceMode = "light"
        self._resolved: ResolvedTheme = "light"
        self._hooked_system = False

    @property
    def mode(self) -> AppearanceMode:
        return self._mode

    @property
    def resolved(self) -> ResolvedTheme:
        return self._resolved

    @property
    def tokens(self) -> dict[str, str]:
        return tokens_for(self._resolved)

    def _ensure_system_hook(self) -> None:
        if self._hooked_system:
            return
        app = QApplication.instance()
        if app is not None:
            try:
                app.styleHints().colorSchemeChanged.connect(self._on_system_scheme_changed)
                self._hooked_system = True
            except Exception:
                pass

    def _on_system_scheme_changed(self, _scheme: object) -> None:
        if self._mode == "system":
            self.apply("system")

    def apply(self, mode: str = "light") -> ResolvedTheme:
        normalized: AppearanceMode = mode if mode in {"dark", "light", "system"} else "light"  # type: ignore[assignment]
        self._mode = normalized
        self._ensure_system_hook()
        resolved: ResolvedTheme = detect_system_theme() if normalized == "system" else normalized  # type: ignore[assignment]
        self._resolved = resolved

        app = QApplication.instance()
        if app is not None:
            from .style import install_global_wheel_protection
            from .vector_text import install_vector_text_style

            install_global_wheel_protection(app)
            install_vector_text_style(app)
            app.setFont(create_ui_font(*TYPOGRAPHY["body"]))
            app.setPalette(build_palette(resolved))
            app.setStyleSheet(build_theme_stylesheet(resolved))
        self.theme_changed.emit(resolved)
        return resolved


_GLOBAL_THEME_MANAGER: ThemeManager | None = None


def theme_manager() -> ThemeManager:
    global _GLOBAL_THEME_MANAGER
    if _GLOBAL_THEME_MANAGER is None:
        _GLOBAL_THEME_MANAGER = ThemeManager()
    return _GLOBAL_THEME_MANAGER
