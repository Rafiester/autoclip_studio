from __future__ import annotations

from threading import Event
from time import monotonic

import pytest
from PySide6.QtCore import QLockFile, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from autoclip_studio.config import SettingsStore
from autoclip_studio.database import Database
from autoclip_studio.gui import MainWindow
from autoclip_studio.storage import StorageService
from tests.test_storage import library_clip, write


def wait_until(predicate):
    deadline = monotonic() + 20
    while not predicate() and monotonic() < deadline:
        QTest.qWait(15)
    assert predicate()


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    settings = SettingsStore(tmp_path / "settings.json")
    monkeypatch.setattr(settings, "api_key", lambda *_args: "")
    db = Database(tmp_path / "autoclip.db")
    service = StorageService(db, data=tmp_path, cache=tmp_path / "cache", output=tmp_path / "output")
    monkeypatch.setattr("autoclip_studio.gui.SettingsStore", lambda: settings)
    monkeypatch.setattr("autoclip_studio.gui.Database", lambda: db)
    monkeypatch.setattr("autoclip_studio.gui.StorageService", lambda _db: service)
    window = MainWindow()
    window.show()
    try:
        yield window, service, tmp_path
    finally:
        wait_until(lambda: window.storage_view.thread is None)
        window.settings_dialog.close()
        window.close()
        app.processEvents()


def answer_confirmation(expected, accept):
    def click():
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, QMessageBox)
        assert dialog.windowTitle() == expected
        if accept:
            button = next(b for b in dialog.buttons() if dialog.buttonRole(b) == QMessageBox.ButtonRole.DestructiveRole)
        else:
            button = dialog.button(QMessageBox.StandardButton.Cancel)
        button.click()

    QTimer.singleShot(0, click)


def test_storage_settings_lazy_scan_cancel_and_selective_cleanup(workspace, monkeypatch):
    window, service, _ = workspace
    view = window.storage_view
    first_scan = Event()
    started = Event()
    actual_scan = service.scan

    def slow_scan(**options):
        started.set()
        if not first_scan.wait(5):
            raise RuntimeError("Scan was not released by the test")
        return actual_scan(**options)

    monkeypatch.setattr(service, "scan", slow_scan)
    cache = write(service.cache, "downloads/jNQXAC9IVRw.mp4", b"a" * 1250)
    analysis = write(service.cache, f"tracking/{'a'*32}.json")
    assert view.snapshot is None and not started.is_set()
    window.open_settings("settings.storage", modal=False)
    try:
        wait_until(started.is_set)
        assert "Calculating" in view.scan_time.text()
        assert not view.clear_selected.isEnabled()
    finally:
        first_scan.set()
    wait_until(lambda: view.thread is None)
    assert view.snapshot.cache_size == 1254
    assert view.bar.values[0] == 1254
    assert window.settings_dialog.active_category == "settings.storage"
    routes = list(window.settings_dialog._index_by_key)
    assert routes.index("settings.performance") < routes.index("settings.storage") < routes.index("settings.dependencies")
    view.select_all.click()
    assert view._selection() == {"downloads", "analysis"}
    view.deselect_all.click()
    assert not view._selection()
    view.checks["downloads"][0].click()
    assert view.selected.text() == "1.2 KB selected"
    answer_confirmation("Clear selected cache?", False)
    view.clear_selected.click()
    assert view.thread is None and cache.exists() and analysis.exists()
    answer_confirmation("Clear selected cache?", True)
    view.clear_selected.click()
    wait_until(lambda: view.thread is None)
    assert not cache.exists() and analysis.exists()
    assert view.snapshot.cache_size == 4
    assert "1.2 KB cleared" in view.result.text()
    cache = write(service.cache, "downloads/jNQXAC9IVRw.mp4")
    view.refresh_button.click()
    wait_until(lambda: view.thread is None)
    assert view.snapshot.cache_size == 8
    view.select_all.click()
    answer_confirmation("Clear selected cache?", True)
    view.clear_selected.click()
    wait_until(lambda: view.thread is None)
    assert view.snapshot.cache_size == 0 and not cache.exists() and not analysis.exists()


def test_generated_confirmation_sync_and_storage_lock(workspace, monkeypatch):
    window, service, root = workspace
    view, db = window.storage_view, service.db
    original = write(root, "original.mov")
    subtitle = write(root, "subtitles.srt")
    pid, cid, video, _, _, _ = library_clip(db, service.output, original, options={"srt_path": str(subtitle)})
    unrelated = write(video.parent, "unrelated.mp4")
    window.show_page(window.PAGE_CLIPS)
    window.open_settings("settings.storage", modal=False)
    wait_until(lambda: view.thread is None)
    assert cid in view.snapshot.generated

    # A competing window holding the lock prevents the cleanup from starting.
    contender = QLockFile(str(db.path.with_suffix(".storage.lock")))
    assert contender.tryLock(0)
    try:
        answer_confirmation("Clear generated clips?", True)
        view.clear_generated.click()
        wait_until(lambda: view.thread is None)
        assert "Another AutoClip Studio window" in view.result.text() and video.is_file()
    finally:
        contender.unlock()

    trash_root = root / "test-trash"
    trash_root.mkdir()
    def trash(path):
        path.replace(trash_root / path.name)
        return True, ""

    real_clear = service.clear_generated
    started, resume = Event(), Event()

    def blocked_clear(snapshot, **options):
        started.set()
        if not resume.wait(5):
            raise RuntimeError("Cleanup was not released by the test")
        return real_clear(snapshot, trash=trash, **options)

    monkeypatch.setattr(service, "clear_generated", blocked_clear)
    answer_confirmation("Clear generated clips?", False)
    view.clear_generated.click()
    assert video.exists() and view.thread is None
    answer_confirmation("Clear generated clips?", True)
    view.clear_generated.click()
    try:
        wait_until(started.is_set)
        assert view.cleaning and not window.stack.isEnabled()
        assert not contender.tryLock(0)
        assert not window.dispatch_next_queued_job()
    finally:
        resume.set()
    wait_until(lambda: view.thread is None)
    assert window.stack.isEnabled() and contender.tryLock(0)
    contender.unlock()
    assert not video.exists() and unrelated.is_file() and original.is_file() and subtitle.is_file()
    assert db.get_clip(cid) is None and db.projects()[0]["id"] == pid
    assert cid not in window.clips_library._cards and window._selected_clip() is None
    assert "moved to Trash" in view.result.text() and view.snapshot.library_count == 0
