from __future__ import annotations

import hashlib
import http.server
import os
import socketserver
import threading
from pathlib import Path

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from autoclip_studio import dependencies as deps
from autoclip_studio.speech_engine import SpeechSettings


def _app() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def test_manifest_contains_core_components_and_default_model() -> None:
    specs, models, default_model = deps.load_manifest()
    assert default_model == "large-v2"
    ids = {s.id for s in specs}
    assert {
        "uv", "python_runtime", "python_venv", "pyside6", "python_packages",
        "ffmpeg", "yt_dlp", "opencv_face_model", "whisper_engine",
        "cuda_runtime", "whisper_model_large_v3_turbo", "caption_fonts",
    } <= ids
    assert any(m["id"] == "large-v3-turbo" for m in models)


def test_clean_vs_configured_and_cloud_only_and_cuda_inspection(tmp_path: Path, monkeypatch) -> None:
    # Clean missing APP_ROOT
    fake_root = tmp_path / "clean_checkout"
    fake_root.mkdir()
    monkeypatch.setattr(deps, "APP_ROOT", fake_root)
    monkeypatch.setattr(deps, "MODEL_CACHE", tmp_path / "cache" / "models")
    monkeypatch.setattr(deps, "gpu_info", lambda: None)
    monkeypatch.setattr(deps, "python_cuda", lambda: False)
    monkeypatch.setattr(deps, "subtitle_edit_engine", lambda: None)
    monkeypatch.setattr(deps, "find_executable", lambda *_a: None)
    monkeypatch.setattr(deps, "find_model", lambda *_a: None)
    monkeypatch.setattr(deps, "bundled_binary", lambda *_a, **_kw: None)
    monkeypatch.setattr("shutil.which", lambda _name: None)

    clean_statuses = deps.inspect_all_dependencies(cloud_only=True, target_system="windows")
    by_id = {s.spec.id: s for s in clean_statuses}
    assert by_id["uv"].state == "Missing"
    assert by_id["python_venv"].state == "Missing"
    assert by_id["ffmpeg"].state == "Missing"
    assert by_id["cuda_runtime"].state == "Optional"
    assert by_id["whisper_model_large_v3_turbo"].state == "Optional"
    assert "cloud-only" in by_id["whisper_model_large_v3_turbo"].detail.lower()


def test_dependency_manager_checks_real_files_over_stale_state_flags(tmp_path: Path, monkeypatch) -> None:
    fake_root = tmp_path / "checkout"
    fake_root.mkdir()
    data_dir = tmp_path / "appdata"
    monkeypatch.setenv("AUTOCLIP_DATA_DIR", str(data_dir))
    deps.save_dependency_state(
        {
            "last_setup_ok": True,
            "yt_dlp_version": "2099.01.01",
            "setup_summary": {"ok": True, "required_validated": 9},
        },
        path=data_dir / "dependency_state.json",
    )
    monkeypatch.setattr(deps, "APP_ROOT", fake_root)
    monkeypatch.setattr(deps, "DATA_ROOT", data_dir)
    monkeypatch.setattr(deps, "MODEL_CACHE", data_dir / "runtime" / "models")
    monkeypatch.setattr(deps, "gpu_info", lambda: None)
    monkeypatch.setattr(deps, "python_cuda", lambda: False)
    monkeypatch.setattr(deps, "subtitle_edit_engine", lambda: None)
    monkeypatch.setattr(deps, "find_executable", lambda *_a: None)
    monkeypatch.setattr(deps, "find_model", lambda *_a: None)
    monkeypatch.setattr(deps, "bundled_binary", lambda *_a, **_kw: None)
    monkeypatch.setattr("shutil.which", lambda _name: None)

    by_id = {s.spec.id: s for s in deps.inspect_all_dependencies(target_system="windows")}
    assert by_id["uv"].state == "Missing"
    assert by_id["python_venv"].state == "Missing"
    assert by_id["ffmpeg"].state == "Missing"
    assert by_id["audio_enhancement_optional"].state == "Optional"
    assert by_id["speaker_diarization_optional"].state == "Optional"


def test_centralized_runtime_layout_and_environment(tmp_path: Path, monkeypatch) -> None:
    from autoclip_studio import runtime_paths as rp

    checkout = tmp_path / "repo"
    (checkout / "scripts").mkdir(parents=True)
    (checkout / "scripts" / "setup.py").write_text("# setup\n", encoding="utf-8")
    (checkout / "main.py").write_text("# main\n", encoding="utf-8")
    data_dir = tmp_path / "user_data"

    monkeypatch.delenv("AUTOCLIP_DATA_DIR", raising=False)
    monkeypatch.delenv("AUTOCLIP_RUNTIME_DIR", raising=False)
    layout = rp.build_runtime_layout(app_root=checkout, data_root=data_dir)
    assert layout.runtime_root == checkout / "runtime"
    assert layout.python_dir == checkout / "runtime" / "python"
    assert layout.venv_dir == checkout / "runtime" / "venv"
    assert layout.tools_dir == checkout / "runtime" / "tools"
    assert layout.models_dir == checkout / "runtime" / "models"
    assert layout.cache_dir == checkout / "runtime" / "cache"
    assert layout.temp_dir == checkout / "runtime" / "temp"

    fake_env: dict[str, str] = {}
    env_map = rp.configure_runtime_environment(layout, force=True, target_env=fake_env)
    assert fake_env == env_map
    assert Path(env_map["PYTHONPYCACHEPREFIX"]) == layout.pycache_dir
    assert Path(env_map["HF_HUB_CACHE"]) == layout.models_dir
    assert Path(env_map["UV_PYTHON_INSTALL_DIR"]) == layout.python_dir
    assert Path(env_map["UV_CACHE_DIR"]) == layout.uv_cache_dir
    assert Path(env_map["TORCH_HOME"]) == layout.torch_home_dir
    assert Path(env_map["DEEPFILTERNET_CACHE"]) == layout.deepfilternet_models_dir

    # Installed / macOS .app bundle paths must never place runtime inside protected .app Contents
    app_bundle = tmp_path / "AutoClip Studio.app" / "Contents" / "Resources"
    app_bundle.mkdir(parents=True)
    monkeypatch.setenv("AUTOCLIP_DATA_DIR", str(data_dir))
    isolated_rt = rp.resolve_runtime_root(app_root=app_bundle, data_root=data_dir)
    assert isolated_rt == data_dir / "runtime"
    assert ".app" not in str(isolated_rt)


def test_resumable_download_partial_recovery_and_sha256_corruption(tmp_path: Path, monkeypatch) -> None:
    payload = b"AutoClipStudio-BinaryPayload-" * 4096
    digest = hashlib.sha256(payload).hexdigest()

    class RangeHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            rng = self.headers.get("Range")
            if rng and rng.startswith("bytes="):
                start = int(rng.split("=")[1].split("-")[0])
                body = payload[start:]
                self.send_response(206)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Range", f"bytes {start}-{len(payload) - 1}/{len(payload)}")
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        def log_message(self, *_args):
            return

    server = socketserver.TCPServer(("127.0.0.1", 0), RangeHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        target = tmp_path / "pkg.bin"
        part = target.with_suffix(".bin.part")
        # Simulate interrupted partial download (first 1024 bytes already saved)
        part.write_bytes(payload[:1024])
        progress_events: list[deps.DownloadMetrics] = []
        deps.download_resumable(
            f"http://127.0.0.1:{port}/pkg.bin", target,
            expected_sha256=digest, on_progress=progress_events.append,
        )
        assert target.read_bytes() == payload
        assert not part.exists()
        assert progress_events

        # Corrupted SHA-256 check fails & removes bad partial file
        bad_target = tmp_path / "bad.bin"
        with pytest.raises(RuntimeError, match="SHA-256 verification failed"):
            deps.download_resumable(f"http://127.0.0.1:{port}/pkg.bin", bad_target, expected_sha256="0" * 64)
        assert not bad_target.exists()

        # Insufficient disk space check fails before download
        monkeypatch.setattr(deps, "check_disk_space", lambda _need, _p=None: (False, 100))
        with pytest.raises(RuntimeError, match="Insufficient disk space"):
            deps.download_resumable(f"http://127.0.0.1:{port}/pkg.bin", tmp_path / "nospace.bin")
    finally:
        server.shutdown()
        server.server_close()


def test_whisper_model_external_protection_and_owned_removal(tmp_path: Path, monkeypatch) -> None:
    own_cache = tmp_path / "own_models"
    ext_cache = tmp_path / "Subtitle Edit" / "_models" / "faster-whisper-small"
    ext_cache.mkdir(parents=True)
    for fn in ("model.bin", "config.json", "tokenizer.json"):
        (ext_cache / fn).write_bytes(b"ext")

    own_tiny = own_cache / "faster-whisper-tiny"
    own_tiny.mkdir(parents=True)
    for fn in ("model.bin", "config.json", "tokenizer.json"):
        (own_tiny / fn).write_bytes(b"own")

    monkeypatch.setattr(deps, "MODEL_CACHE", own_cache)
    monkeypatch.setattr(deps, "find_executable", lambda *_a: None)

    def fake_find_model(name, *_a):
        if name == "small":
            return ext_cache
        if name == "tiny":
            return own_tiny
        return None

    monkeypatch.setattr(deps, "find_model", fake_find_model)
    rows = {r["id"]: r for r in deps.inspect_whisper_models(SpeechSettings())}
    assert rows["small"]["installed"] and not rows["small"]["owned"]
    assert rows["tiny"]["installed"] and rows["tiny"]["owned"]

    # External model cannot be removed; owned model can be removed
    assert not deps.remove_owned_whisper_model("small")
    assert ext_cache.exists()
    assert deps.remove_owned_whisper_model("tiny")
    assert not own_tiny.exists()


def test_dependency_manager_loads_on_demand_without_blocking_settings(tmp_path: Path, monkeypatch) -> None:
    app = _app()
    from autoclip_studio.config import SettingsStore
    from autoclip_studio.database import Database
    from autoclip_studio.gui import MainWindow

    monkeypatch.setattr("autoclip_studio.gui.Database", lambda: Database(tmp_path / "deps.db"))
    settings = SettingsStore(tmp_path / "settings.json")
    monkeypatch.setattr(settings, "api_key", lambda *_args: "")
    monkeypatch.setattr("autoclip_studio.gui.SettingsStore", lambda: settings)
    manager = deps.PackageManagerInfo("none", "", "", False, False, "Test package manager")
    monkeypatch.setattr("autoclip_studio.ui.dependency_view.detect_package_manager", lambda: manager)
    monkeypatch.setattr(deps, "find_model", lambda *_args: None)
    spec = deps.load_manifest()[0][0]
    started = threading.Event()
    release = threading.Event()
    calls = []

    def scan(**kwargs):
        calls.append((threading.get_ident(), kwargs["speech_settings"].executable))
        started.set()
        if not release.wait(timeout=30):
            raise RuntimeError("Test did not release the scan")
        return [deps.DependencyStatus(spec, "Ready", spec.version, "", 0, False, "Verified")]

    monkeypatch.setattr("autoclip_studio.ui.dependency_view.inspect_all_dependencies", scan)

    def wait_for(condition):
        for _ in range(200):
            if condition():
                return
            QTest.qWait(10)
        assert condition()

    window = MainWindow()
    view = window.dependency_view
    try:
        window.show()
        dialog = window.open_settings(modal=False)
        assert dialog.isVisible()
        assert dialog.active_category == "settings.general"
        assert not view.busy and not calls

        dialog.select_category("settings.dependencies")
        wait_for(started.is_set)
        assert len(calls) == 1 and calls[0][1] == ""
        assert calls[0][0] != threading.get_ident()
        assert dialog.detail_stack.currentWidget().widget().isAncestorOf(view)
        assert view._loading.isVisible() and not view._list_host.isVisible()
        assert not view.check_btn.isEnabled()

        for mode in ("light", "dark"):
            dialog._buttons_by_key["settings.appearance"].click()
            assert dialog.active_category == "settings.appearance"
            assert not view._loading.isVisible()
            window.appearance_buttons[mode].click()
            dialog._buttons_by_key["settings.dependencies"].click()
            assert view._loading.isVisible()
            assert window._theme.resolved == mode
        assert len(calls) == 1

        dialog.reject()
        assert view.busy and not dialog.isVisible()
        dialog = window.open_settings(modal=False)
        assert dialog.active_category == "settings.general"
        dialog.select_category("settings.dependencies")
        assert view._loading.isVisible() and len(calls) == 1

        release.set()
        wait_for(lambda: not view.busy)
        assert not view._loading.isVisible() and view._list_host.isVisible()
        assert view._list_layout.count() > 0 and view.model_combo.count() >= 7
        assert view.check_btn.isEnabled() and view.repair_btn.isEnabled()
        dialog.select_category("settings.general")
        dialog.select_category("settings.dependencies")
        assert not view.busy and len(calls) == 1

        started.clear()
        release.clear()
        dialog.select_category("settings.general")
        settings.data["speech"]["executable"] = "changed-whisper.exe"
        dialog.select_category("settings.dependencies")
        wait_for(started.is_set)
        assert len(calls) == 2 and calls[-1][1] == "changed-whisper.exe"
        assert not window.close()
        assert not dialog.isVisible() and view.busy
        release.set()
        wait_for(lambda: not window.isVisible())
    finally:
        release.set()
        wait_for(lambda: not view.busy)
        window.settings_dialog.close()
        window.close()


def test_optional_imports_are_lazy_for_minimal_gui_bootstrap(monkeypatch) -> None:
    import importlib
    import sys

    blocked = ("cv2", "numpy", "av", "yt_dlp", "faster_whisper")
    for mod_name in blocked:
        monkeypatch.setitem(sys.modules, mod_name, None)

    for target in (
        "autoclip_studio.smart_reframe",
        "autoclip_studio.thumbnails",
        "autoclip_studio.tracking",
        "autoclip_studio.manual_assets",
        "autoclip_studio.manual_speakers",
        "autoclip_studio.manual_ai_director.context_builder",
        "autoclip_studio.ui.clips_workspace",
        "autoclip_studio.ui.local_preview",
        "autoclip_studio.pipeline",
        "autoclip_studio.gui",
    ):
        module = importlib.import_module(target)
        assert importlib.reload(module) is not None


def test_feature_dependency_checks_and_cloud_only_skip(monkeypatch) -> None:
    monkeypatch.setattr(deps, "_tool_available", lambda _name: False)
    monkeypatch.setattr(deps, "_module_available", lambda _mod: False)
    monkeypatch.setattr(deps, "find_executable", lambda *_a: None)
    monkeypatch.setattr(deps, "find_model", lambda *_a: None)

    missing_flag, missing_items = deps.has_missing_dependencies(cloud_only=False)
    assert missing_flag is True
    assert "FFmpeg & FFprobe" in missing_items
    assert "Local transcription engine" in missing_items

    cloud_flag, cloud_items = deps.has_missing_dependencies(cloud_only=True)
    assert cloud_flag is True
    assert "Local transcription engine" not in cloud_items

    for feature in ("youtube_download", "video_processing", "local_transcription", "face_tracking", "manual_export"):
        ok, msg, missing = deps.check_feature_dependencies(feature, cloud_only=False)
        assert not ok
        assert "Dependencies" in msg
        assert missing

    monkeypatch.setattr(deps, "_tool_available", lambda _name: True)
    monkeypatch.setattr(deps, "_module_available", lambda _mod: True)
    assert deps.check_feature_dependencies("youtube_download")[0] is True
    assert deps.check_feature_dependencies("video_processing")[0] is True
    assert deps.check_feature_dependencies("local_transcription")[0] is True


def test_missing_dependency_banner_and_stream_progress_rows(tmp_path: Path, monkeypatch) -> None:
    app = _app()
    from autoclip_studio.config import SettingsStore
    from autoclip_studio.database import Database
    from autoclip_studio.gui import MainWindow

    monkeypatch.setattr("autoclip_studio.gui.Database", lambda: Database(tmp_path / "banner.db"))
    settings = SettingsStore(tmp_path / "settings.json")
    monkeypatch.setattr(settings, "api_key", lambda *_args: "")
    monkeypatch.setattr("autoclip_studio.gui.SettingsStore", lambda: settings)
    monkeypatch.setattr("autoclip_studio.gui.has_missing_dependencies", lambda **_k: (True, ["FFmpeg & FFprobe", "yt-dlp"]))
    spec = deps.load_manifest()[0][0]
    monkeypatch.setattr("autoclip_studio.ui.dependency_view.detect_package_manager", lambda: deps.PackageManagerInfo("uv", "uv", "python", True, True, "uv"))
    monkeypatch.setattr("autoclip_studio.ui.dependency_view.inspect_all_dependencies", lambda **_k: [
        deps.DependencyStatus(spec, "Missing", "—", "", 0, False, "Missing test package", compatibility="Incompatible", can_repair=True),
    ])
    monkeypatch.setattr("autoclip_studio.ui.dependency_view.inspect_whisper_models", lambda *_a: [])

    window = MainWindow()
    try:
        window.show()
        window._check_missing_dependencies_async()
        for _ in range(100):
            if window.missing_deps_banner.isVisible():
                break
            QTest.qWait(10)
        assert window.missing_deps_banner.isVisible()

        # Dismiss hides banner cleanly without marking dependencies installed
        window.missing_deps_dismiss_btn.click()
        assert not window.missing_deps_banner.isVisible()
        assert window._deps_banner_dismissed is True

        # Clicking Settings still defaults to General; Open Dependencies navigates to Dependencies
        dlg = window.open_settings(modal=False)
        assert dlg.active_category == "settings.general"
        dlg.close()
        window.open_settings("settings.dependencies", modal=False)
        assert dlg.active_category == "settings.dependencies"

        for _ in range(100):
            if not window.dependency_view.busy:
                break
            QTest.qWait(10)

        view = window.dependency_view
        assert not view.stage_card.isVisible()
        assert not view.diag_body.isVisible()
        row = view._rows[spec.id]
        assert not row.row_bar.isVisible()

        view._on_stream_event({
            "event": "progress",
            "id": spec.id,
            "stage_id": "virtual_env",
            "stage_index": 3,
            "stage_total": 8,
            "state": "Downloading",
            "detail": "Downloading uv.zip",
            "component_percent": 45.0,
            "overall_percent": 20.0,
            "downloaded": 450000,
            "total": 1000000,
            "speed_bps": 125000.0,
            "eta_seconds": 4.4,
        })
        assert row.row_bar.isVisible()
        assert row.row_bar.value() == 45

        view._on_stream_event({
            "event": "progress",
            "id": spec.id,
            "stage_index": 3,
            "stage_total": 8,
            "state": "Ready",
            "detail": "Verified",
            "component_percent": 100.0,
        })
        assert not row.row_bar.isVisible()

        view.cloud_only_check.setChecked(True)
        for _ in range(100):
            if not view.busy:
                break
            QTest.qWait(10)
        assert settings.cloud_only() is True
    finally:
        window.settings_dialog.close()
        window.close()
