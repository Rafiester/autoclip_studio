from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from autoclip_studio import app_identity


@pytest.mark.skipif(os.name == "nt", reason="POSIX flock and activation mailbox")
@pytest.mark.parametrize("abnormal_exit", [False, True], ids=["normal-exit", "process-death"])
def test_instance_reuses_owner_and_recovers_after_exit(tmp_path, monkeypatch, abnormal_exit):
    monkeypatch.setattr(app_identity, "_instance_directory", lambda: tmp_path)
    monkeypatch.delenv("AUTOCLIP_MACOS_INSTANCE_FD", raising=False)
    code = """
import sys, time
from pathlib import Path
from autoclip_studio import app_identity
directory = Path(sys.argv[1])
app_identity._instance_directory = lambda: directory
instance = app_identity.DesktopInstance()
try:
    assert instance.primary
    (directory / "ready").touch()
    while not (directory / "stop").exists():
        if instance.take_activation_request():
            (directory / "activated").touch()
        time.sleep(0.01)
finally:
    instance.close()
"""
    owner = subprocess.Popen([sys.executable, "-c", code, str(tmp_path)])
    try:
        def wait_for_file(name):
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and owner.poll() is None:
                if (tmp_path / name).is_file():
                    return
                time.sleep(0.02)
            pytest.fail(f"The primary did not report {name!r}")

        wait_for_file("ready")
        for _ in range(5):
            duplicate = app_identity.DesktopInstance()
            try:
                assert not duplicate.primary
            finally:
                duplicate.close()
        wait_for_file("activated")

        if abnormal_exit:
            owner.kill()
        else:
            (tmp_path / "stop").touch()
        return_code = owner.wait(timeout=8)
        assert (return_code != 0) == abnormal_exit
        # The lock file survives the process. The OS releases its ownership.
        assert (tmp_path / "instance.lock").exists()
        next_instance = app_identity.DesktopInstance()
        try:
            assert next_instance.primary
        finally:
            next_instance.close()
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(timeout=8)


def test_windows_launcher_and_installer_use_same_taskbar_identity():
    root = Path(__file__).resolve().parent.parent
    launcher = (root / "packaging/launcher/Launcher.cs").read_text(encoding="utf-8")
    installer = (root / "packaging/AutoClipStudio.iss").read_text(encoding="utf-8")
    assert f'AppUserModelId = "{app_identity.WINDOWS_APP_ID}"' in launcher
    assert f'#define AppUserModelId "{app_identity.WINDOWS_APP_ID}"' in installer
    assert installer.count('AppUserModelID: "{#AppUserModelId}"') == 2
