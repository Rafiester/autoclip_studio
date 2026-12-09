from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QSize
from PySide6.QtGui import QFontInfo
from PySide6.QtWidgets import QApplication, QLabel

from autoclip_studio.config import SettingsStore
from autoclip_studio.database import Database
from autoclip_studio.ui.icons import lucide_icon
from autoclip_studio.ui.theme import (
    DARK_TOKENS, LIGHT_TOKENS, SectionCard, build_theme_stylesheet, load_bundled_fonts, theme_manager,
)


def _app() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def test_poppins_bundled_fonts_and_license_present_and_loaded() -> None:
    _app()
    font_dir = Path(__file__).resolve().parent.parent / "autoclip_studio" / "assets" / "fonts" / "poppins"
    for filename in (
        "Poppins-Light.ttf",
        "Poppins-Regular.ttf",
        "Poppins-Medium.ttf",
        "Poppins-SemiBold.ttf",
        "Poppins-Bold.ttf",
        "OFL.txt",
    ):
        assert (font_dir / filename).is_file()
    family = load_bundled_fonts()
    assert family == "Poppins"


def test_theme_tokens_and_stylesheets_cover_light_and_dark() -> None:
    _app()
    assert DARK_TOKENS["bg_app"] == "#161A1D"
    assert DARK_TOKENS["bg_surface"] == "#22272B"
    assert DARK_TOKENS["brand_primary"] == "#E45A64"
    assert DARK_TOKENS["text_on_brand"] == "#1D2125"
    assert DARK_TOKENS["focus_ring"] == "#85B8FF"
    assert LIGHT_TOKENS["bg_app"] == "#F7F8F9"
    assert LIGHT_TOKENS["bg_surface"] == "#FFFFFF"
    assert LIGHT_TOKENS["text_primary"] == "#172B4D"
    assert LIGHT_TOKENS["brand_primary"] == "#C92C38"
    assert LIGHT_TOKENS["text_on_brand"] == "#FFFFFF"
    assert LIGHT_TOKENS["focus_ring"] == "#0C66E4"

    dark_qss = build_theme_stylesheet("dark")
    light_qss = build_theme_stylesheet("light")
    assert "#161A1D" in dark_qss and "#F7F8F9" in light_qss
    for mode, stylesheet in (("dark", dark_qss), ("light", light_qss)):
        for direction in ("up", "down"):
            assert f"spin-{direction}-{mode}.svg" in stylesheet
            assert f"spin-{direction}-{mode}-disabled.svg" in stylesheet
    assert "check-white.svg" in dark_qss and "check-white.svg" in light_qss


def test_native_font_roles_and_fractional_icon_pixels():
    _app()
    for theme in ("light", "dark"):
        theme_manager().apply(theme)
        for name, style, size in (("pageTitle", "SemiBold", 24), ("cardTitle", "Medium", 14), ("muted", "Light", 12)):
            label = QLabel("AutoClip", objectName=name)
            label.ensurePolished()
            font = QFontInfo(label.font())
            assert (font.family(), font.styleName(), font.pixelSize()) == ("Poppins", style, size)
    icon = lucide_icon("settings")
    for ratio in (1., 1.25, 1.5625, 2.25):
        pixmap = icon.pixmap(QSize(16, 16), ratio)
        assert pixmap.devicePixelRatio() == ratio
        assert pixmap.size() == QSize(round(ratio * 16), round(ratio * 16))


def test_theme_manager_live_switching_and_persistence(tmp_path: Path, monkeypatch) -> None:
    app = _app()
    from autoclip_studio.gui import MainWindow

    settings_path = tmp_path / "settings.json"
    monkeypatch.setattr("autoclip_studio.gui.Database", lambda: Database(tmp_path / "ui.db"))
    monkeypatch.setattr("autoclip_studio.gui.SettingsStore", lambda: SettingsStore(settings_path))

    win = MainWindow()
    try:
        # Default for fresh installation is Light Mode
        assert theme_manager().mode == "light"
        assert theme_manager().resolved == "light"
        assert win.appearance_buttons["light"].isChecked()

        # Switch to Dark Mode inside Settings modal without changing active workspace page
        win.show_page(win.PAGE_AI_PROVIDERS)
        win.set_appearance("dark")
        app.processEvents()
        assert theme_manager().mode == "dark"
        assert theme_manager().resolved == "dark"
        assert win.settings_dialog.isVisible()
        assert win.settings_dialog.active_category == "settings.ai_providers"
        assert win.stack.currentIndex() == win.PAGE_PROJECT
        assert win.appearance_buttons["dark"].isChecked()
        win.settings_dialog.close()

        # Persists across reload
        reloaded = SettingsStore(settings_path)
        assert reloaded.data["appearance"] == "dark"

        # System mode resolves cleanly
        win.set_appearance("system")
        app.processEvents()
        assert theme_manager().mode == "system"
        assert theme_manager().resolved in {"dark", "light"}

        # Restore light for subsequent tests
        win.set_appearance("light")
    finally:
        win.close()
        app.processEvents()
        win.deleteLater()
