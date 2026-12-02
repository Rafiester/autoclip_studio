from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtGui import QFontDatabase, QFontInfo
from PySide6.QtWidgets import QApplication, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from autoclip_studio.paths import ASSETS_DIR
from autoclip_studio.ui.style import STYLESHEET, TOKENS
from autoclip_studio.ui.theme import DARK_TOKENS, LIGHT_TOKENS, load_bundled_fonts, theme_manager

LEGACY_PURPLE_HEXES = (
    "#6d5dfc", "#7868ff", "#a99fff", "#c8b7ff", "#7566ff",
    "#8876ff", "#9f90ff", "#7b6cff", "#24233d", "#1a1a29",
)


def _app() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def test_brand_tokens_and_no_legacy_purple() -> None:
    assert TOKENS["bg_app"] == "#101116"
    assert TOKENS["brand_primary"] == "#E53935"
    assert TOKENS["brand_accent"] == "#FF5A4F"
    assert TOKENS["text_primary"] == "#F5F5F7"
    assert TOKENS["bg_surface"] == "#1A1C23"
    assert TOKENS["bg_elevated"] == "#22242C"
    assert TOKENS["border_subtle"] == "#30323A"
    assert TOKENS["text_secondary"] == "#B5B8C2"
    assert DARK_TOKENS["text_supporting"] == "#979BA8"
    assert LIGHT_TOKENS["text_primary"] == "#17181C"
    assert LIGHT_TOKENS["text_secondary"] == "#525866"
    assert LIGHT_TOKENS["text_supporting"] == "#667085"

    lowered = STYLESHEET.lower()
    for legacy in LEGACY_PURPLE_HEXES:
        assert legacy not in lowered, f"Legacy purple token still present: {legacy}"


def test_bundled_poppins_fonts_and_qfontinfo_resolution() -> None:
    app = _app()
    font_dir = ASSETS_DIR / "fonts" / "poppins"
    for filename in (
        "Poppins-Regular.ttf",
        "Poppins-Medium.ttf",
        "Poppins-SemiBold.ttf",
        "Poppins-Bold.ttf",
        "OFL.txt",
    ):
        assert (font_dir / filename).is_file(), f"Missing bundled font asset: {filename}"

    family = load_bundled_fonts()
    assert family == "Poppins"
    styles = set(QFontDatabase.styles(family))
    assert {"Regular", "Medium", "SemiBold", "Bold"}.issubset(styles)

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

    assert QFontInfo(body.font()).family() == "Poppins"
    assert QFontInfo(body.font()).weight() == 400
    assert QFontInfo(page_title.font()).family() == "Poppins"
    assert QFontInfo(page_title.font()).weight() == 600
    assert QFontInfo(page_title.font()).pixelSize() == 26
    assert QFontInfo(section_heading.font()).family() == "Poppins"
    assert QFontInfo(section_heading.font()).weight() == 600
    assert QFontInfo(card_title.font()).family() == "Poppins"
    assert QFontInfo(card_title.font()).weight() == 600
    assert QFontInfo(helper.font()).family() == "Poppins"
    assert QFontInfo(helper.font()).pixelSize() == 12
    assert QFontInfo(primary_btn.font()).family() == "Poppins"
    assert QFontInfo(primary_btn.font()).weight() == 600
    assert QFontInfo(medium_lbl.font()).family() == "Poppins"
    assert QFontInfo(medium_lbl.font()).weight() == 500
    assert QFontInfo(bold_lbl.font()).family() == "Poppins"
    assert QFontInfo(bold_lbl.font()).weight() == 700
    assert QFontInfo(log_view.font()).family() != "Poppins"
    app.processEvents()


def test_all_pages_render_at_standard_and_minimum_sizes(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AUTOCLIP_DATA_DIR", str(tmp_path / "data"))
    app = _app()
    from autoclip_studio.gui import MainWindow

    window = MainWindow()
    try:
        for size in ((1280, 820), (760, 560)):
            window.resize(*size)
            for page_index in range(len(window.NAV_ITEMS)):
                window.show_page(page_index)
                app.processEvents()
                assert window.stack.currentIndex() == page_index
                assert window.nav_buttons[page_index].isChecked()
    finally:
        window.close()
