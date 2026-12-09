from __future__ import annotations

import os
import sys
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtGui import QFontDatabase, QFontInfo
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from autoclip_studio.paths import ASSETS_DIR
from autoclip_studio.ui.style import TOKENS
from autoclip_studio.ui.theme import DARK_TOKENS, LIGHT_TOKENS, build_theme_stylesheet, load_bundled_fonts, theme_manager

LEGACY_PURPLE_HEXES = (
    "#6d5dfc", "#7868ff", "#a99fff", "#c8b7ff", "#7566ff",
    "#8876ff", "#9f90ff", "#7b6cff", "#24233d", "#1a1a29",
)


def _app() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def test_brand_tokens_and_no_legacy_purple() -> None:
    assert TOKENS["bg_app"] == "#161A1D"
    assert TOKENS["brand_primary"] == "#E45A64"
    assert TOKENS["brand_accent"] == "#FF9DA4"
    assert TOKENS["text_primary"] == "#DEE4EA"
    assert TOKENS["bg_surface"] == "#22272B"
    assert TOKENS["bg_elevated"] == "#2C333A"
    assert TOKENS["border_subtle"] == "#38414A"
    assert TOKENS["text_secondary"] == "#B6C2CF"
    assert DARK_TOKENS["text_supporting"] == "#9FADBC"
    assert LIGHT_TOKENS["text_primary"] == "#172B4D"
    assert LIGHT_TOKENS["text_secondary"] == "#44546F"
    assert LIGHT_TOKENS["text_supporting"] == "#626F86"

    for theme_name in ("light", "dark"):
        lowered = build_theme_stylesheet(theme_name).lower()
        for legacy in LEGACY_PURPLE_HEXES:
            assert legacy not in lowered, f"Legacy purple token still present in {theme_name}: {legacy}"


def test_bundled_poppins_fonts_and_qfontinfo_resolution() -> None:
    app = _app()
    font_dir = ASSETS_DIR / "fonts" / "poppins"
    for filename in (
        "Poppins-Light.ttf",
        "Poppins-Regular.ttf",
        "Poppins-Medium.ttf",
        "Poppins-SemiBold.ttf",
        "Poppins-Bold.ttf",
        "OFL.txt",
    ):
        assert (font_dir / filename).is_file(), f"Missing bundled font asset: {filename}"

    expected_family = "Poppins"
    family = load_bundled_fonts()
    assert family == expected_family
    styles = set(QFontDatabase.styles(family))
    assert {"Light", "Regular", "Medium", "SemiBold", "Bold"}.issubset(styles)

    theme_manager().apply("dark")
    container = QWidget()
    layout = QVBoxLayout(container)

    body = QLabel("Body", container)
    page_title = QLabel("Title", container, objectName="pageTitle")
    section_heading = QLabel("Section", container, objectName="sectionHeading")
    card_title = QLabel("Card", container, objectName="cardTitle")
    helper = QLabel("Helper", container, objectName="helperText")
    primary_btn = QPushButton("Action", container, objectName="primary")
    medium_lbl = QLabel("Medium", container)
    medium_lbl.setStyleSheet("font-weight: 500; font-size: 13px;")
    bold_lbl = QLabel("Bold", container)
    bold_lbl.setStyleSheet("font-weight: 700; font-size: 13px;")
    log_view = QPlainTextEdit(container)
    log_view.setObjectName("logView")

    for w in (body, page_title, section_heading, card_title, helper, primary_btn, medium_lbl, bold_lbl, log_view):
        layout.addWidget(w)
        w.ensurePolished()

    assert QFontInfo(body.font()).family() == expected_family
    assert QFontInfo(body.font()).weight() == 400
    assert QFontInfo(body.font()).styleName() == "Regular"
    assert QFontInfo(page_title.font()).family() == expected_family
    assert QFontInfo(page_title.font()).weight() == 600
    assert QFontInfo(page_title.font()).pixelSize() == 24
    assert QFontInfo(section_heading.font()).family() == expected_family
    assert QFontInfo(section_heading.font()).weight() == 500
    assert QFontInfo(card_title.font()).family() == expected_family
    assert QFontInfo(card_title.font()).weight() == 500
    assert QFontInfo(helper.font()).family() == expected_family
    assert QFontInfo(helper.font()).pixelSize() == 12
    assert QFontInfo(helper.font()).weight() == 300
    assert QFontInfo(primary_btn.font()).family() == expected_family
    assert QFontInfo(primary_btn.font()).weight() == 500
    assert QFontInfo(medium_lbl.font()).family() == expected_family
    assert QFontInfo(medium_lbl.font()).weight() == 500
    assert QFontInfo(bold_lbl.font()).family() == expected_family
    assert QFontInfo(bold_lbl.font()).weight() == 700
    assert expected_family not in log_view.font().families()
    if app.platformName() != "offscreen":
        assert QFontInfo(log_view.font()).family() != expected_family
    app.processEvents()


def test_all_pages_render_at_standard_and_minimum_sizes(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AUTOCLIP_DATA_DIR", str(tmp_path / "data"))
    app = _app()
    from autoclip_studio.gui import MainWindow
    from autoclip_studio.ui.sidebar import PRIMARY_NAV_ROUTES

    window = MainWindow()
    try:
        for size in ((1280, 820), (760, 560)):
            window.resize(*size)
            for route in PRIMARY_NAV_ROUTES:
                window.show_page(route.page_index)
                app.processEvents()
                if route.page_index == window.PAGE_PUBLISHING:
                    assert window.stack.currentWidget() is window.publishing
                else:
                    assert window.stack.currentIndex() == route.page_index
                assert window.sidebar.primary_buttons[route.key].isChecked()
    finally:
        window.close()


def test_poppins_roles_survive_theme_switch_and_splash() -> None:
    from autoclip_studio.ui.splash import SPLASH_LOADING_MESSAGES, StartupSplashScreen

    _app()
    manager = theme_manager()
    splash = StartupSplashScreen()
    label = QLabel("Section", objectName="sectionHeading")
    try:
        title_font = QFontInfo(splash.title_label.font())
        status_font = QFontInfo(splash.status_label.font())
        pct_font = QFontInfo(splash.percent_label.font())
        assert (title_font.family(), title_font.weight()) == ("Poppins", 300)
        assert (status_font.family(), status_font.weight()) in {("Poppins", 300), ("Poppins", 400)}
        assert (pct_font.family(), pct_font.weight()) == ("Poppins", 400)
        assert not hasattr(splash, "subtitle_label")
        assert not hasattr(splash, "version_label")
        splash.set_progress("Preparing media engines…", 0.68)
        assert splash.percent_label.text() == "68%"
        assert splash.status_label.text() == "Entering Goblin Mode..."
        splash.set_progress("Ready to create.", 1.0)
        assert splash.percent_label.text() == "100%"
        assert splash.status_label.text() == "Let's Cook."
        assert len(SPLASH_LOADING_MESSAGES) == 21
        for appearance in ("light", "dark"):
            manager.apply(appearance)
            label.ensurePolished()
            section_font = QFontInfo(label.font())
            assert (section_font.family(), section_font.weight()) == ("Poppins", 500)
    finally:
        label.close()
        splash.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows managed GUI shutdown")
def test_close_waits_for_startup_transcription_probe(tmp_path: Path, monkeypatch) -> None:
    from autoclip_studio.gui import MainWindow
    from autoclip_studio.ui import speech_view

    monkeypatch.setenv("AUTOCLIP_DATA_DIR", str(tmp_path))
    release = Event()
    hardware = speech_view._default_deferred_hardware_status()

    def probe(_settings):
        release.wait(5)
        return hardware

    monkeypatch.setattr(speech_view, "_detect_hardware_status", probe)
    _app()
    window = MainWindow()
    window.show()
    window.speech_settings.ensure_loaded()
    try:
        assert not window.close()
        assert window.isVisible()
    finally:
        release.set()
        for _ in range(100):
            if not window.isVisible():
                break
            QTest.qWait(10)
    assert not window.isVisible()
