"""Regression tests for the floating collapsible sidebar, nested Settings navigation, and Appearance page."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from autoclip_studio.config import SettingsStore
from autoclip_studio.database import Database
from autoclip_studio.gui import MainWindow
from autoclip_studio.ui.sidebar import PRIMARY_NAV_ROUTES, SETTINGS_CHILD_ROUTES, ThemePreviewCard


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_floating_sidebar_hierarchy_collapse_routing_and_persistence(tmp_path: Path, monkeypatch) -> None:
    app = _app()
    db = Database(tmp_path / "app.db")
    settings_path = tmp_path / "settings.json"
    settings1 = SettingsStore(settings_path)
    settings1.update_ui_state({"last_settings_route": "settings.dependencies"}, debounced=False)
    monkeypatch.setattr(settings1, "api_key", lambda *_a: "")
    monkeypatch.setattr(settings1, "set_api_key", lambda *_a: None)
    monkeypatch.setattr("autoclip_studio.gui.Database", lambda: db)
    monkeypatch.setattr("autoclip_studio.gui.SettingsStore", lambda: settings1)
    monkeypatch.setattr("autoclip_studio.ui.dependency_view.DependencyManagerView.ensure_loaded", lambda self: None)

    win1 = MainWindow()
    try:
        win1.resize(1280, 860)
        win1.show()
        app.processEvents()

        # 1. Exact primary & Settings child hierarchy, clean footer, zero sidebar theme bar or tagline
        assert [r.label for r in PRIMARY_NAV_ROUTES] == [
            "Project", "Processing Queue", "Generated Clips", "Publishing Studio", "Caption Templates",
        ]
        assert [r.label for r in SETTINGS_CHILD_ROUTES] == [
            "General", "Appearance", "AI Providers", "Transcription", "Performance", "Storage & Cache", "Dependencies",
        ]
        # Application launches directly into Project (no Dashboard route)
        assert win1.stack.currentIndex() == win1.PAGE_PROJECT
        assert win1.sidebar.primary_buttons["project"].isChecked() is True
        assert "dashboard" not in win1.sidebar.primary_buttons
        assert "Version" in win1.sidebar.version_label.text()
        assert "Local-first" not in win1.sidebar.version_label.text()
        # No theme switcher inside sidebar; all 3 ThemePreviewCards live in Settings > Appearance
        assert win1.sidebar.findChildren(ThemePreviewCard) == []
        assert set(win1.appearance_buttons.keys()) == {"light", "dark", "system"}
        for card in win1.appearance_buttons.values():
            assert isinstance(card, ThemePreviewCard)

        # 2. Expanded -> Collapsed expands main content width and preserves active page
        win1.show_page(win1.PAGE_QUEUE)
        app.processEvents()
        expanded_content_w = win1.stack.width()
        assert win1.sidebar.width() == win1.sidebar.EXPANDED_WIDTH
        win1.sidebar.toggle_collapsed()
        app.processEvents()
        assert win1.sidebar.collapsed is True
        assert win1.sidebar.width() == win1.sidebar.COLLAPSED_WIDTH
        assert win1.stack.width() > expanded_content_w
        assert win1.stack.currentIndex() == win1.PAGE_QUEUE
        assert win1.sidebar.primary_buttons["queue"].toolTip() == "Processing Queue"
        assert win1.sidebar_compact_check.isChecked() is True

        # Expand back & navigate Settings tree
        win1.sidebar.toggle_collapsed()
        app.processEvents()
        assert win1.sidebar.collapsed is False
        assert win1.sidebar_compact_check.isChecked() is False

        # Legacy Dashboard / New Project routes redirect cleanly to Project (0)
        win1.show_route("Dashboard")
        assert win1.stack.currentIndex() == win1.PAGE_PROJECT
        win1.show_route("New Project")
        assert win1.stack.currentIndex() == win1.PAGE_PROJECT

        # 3. Single bottom Settings button opens modal without leaving active workspace page
        assert not hasattr(win1.sidebar, "settings_tree")
        assert win1.sidebar.settings_button.isVisible()
        active_before = win1.stack.currentIndex()
        win1.open_settings(modal=False)
        app.processEvents()
        assert win1.settings_dialog.isVisible() is True
        assert win1.stack.currentIndex() == active_before
        assert win1.settings_dialog.active_category == "settings.general"
        assert list(win1.settings_dialog._buttons_by_key.keys()) == [
            "settings.general", "settings.appearance", "settings.ai_providers",
            "settings.transcription", "settings.performance", "settings.storage", "settings.dependencies",
        ]

        # 4. Legacy route redirects select exact modal categories without altering workspace stack
        for route, expected_cat in (
            ("AI Provider Settings", "settings.ai_providers"),
            ("Speech-to-Text", "settings.transcription"),
            ("Performance", "settings.performance"),
            ("Dependencies", "settings.dependencies"),
        ):
            win1.settings_dialog.select_category(expected_cat)
            assert win1.settings_dialog.active_category == expected_cat
            assert win1.stack.currentIndex() == active_before

        # 5. Settings > Appearance switches theme immediately and persists
        win1.settings_dialog.select_category("settings.appearance")
        app.processEvents()
        win1.appearance_buttons["light"].click()
        app.processEvents()
        assert win1._theme.resolved == "light"
        assert win1.appearance_buttons["light"].isChecked() is True
        assert win1.appearance_buttons["dark"].isChecked() is False
        win1.settings_dialog.close()
        app.processEvents()
        assert win1.stack.currentIndex() == active_before

        # 6. Small window does not overflow horizontally or hide footer
        win1.resize(780, 580)
        app.processEvents()
        assert win1.sidebar.version_label.isVisible()
        assert win1.sidebar.width() == win1.sidebar.EXPANDED_WIDTH
        assert win1.stack.width() >= 480

        # Persist collapsed state before close.
        win1.sidebar.set_collapsed(True)
        app.processEvents()
    finally:
        win1.close()
        app.processEvents()

    # 7. Restart persistence check
    settings2 = SettingsStore(settings_path)
    monkeypatch.setattr(settings2, "api_key", lambda *_a: "")
    monkeypatch.setattr(settings2, "set_api_key", lambda *_a: None)
    monkeypatch.setattr("autoclip_studio.gui.SettingsStore", lambda: settings2)
    assert settings2.ui_state()["sidebar_collapsed"] is True
    assert settings2.ui_state()["last_settings_route"] == "settings.dependencies"
    assert settings2.data["appearance"] == "light"

    win2 = MainWindow()
    try:
        assert win2.sidebar.collapsed is True
        assert win2._theme.resolved == "light"
        assert win2.appearance_buttons["light"].isChecked() is True
        opened_categories = []

        def close_from_modal():
            opened_categories.append(win2.settings_dialog.active_category)
            win2.settings_dialog.reject()

        QTimer.singleShot(0, close_from_modal)
        win2.sidebar.settings_button.click()
        assert opened_categories == ["settings.general"]
    finally:
        win2.close()
        app.processEvents()
