"""Native application identity and activation for desktop entry points."""
from __future__ import annotations

import ctypes
import os
import sys
import tempfile
from pathlib import Path

APP_NAME = "AutoClip Studio"
WINDOWS_APP_ID = "AutoClip.Studio"
MAC_BUNDLE_ID = "com.autoclip.studio"


def set_windows_app_id() -> None:
    if os.name == "nt":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p(WINDOWS_APP_ID))


def _instance_directory() -> Path:
    if sys.platform == "darwin":
        # _CS_DARWIN_USER_TEMP_DIR, shared with the launcher regardless of TMPDIR.
        security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
        session = ctypes.c_uint32()
        if security.SessionGetInfo(ctypes.c_uint32(-1), ctypes.byref(session), None) != 0:
            session.value = 0
        return Path(os.confstr(65537)) / f"{MAC_BUNDLE_ID}.{session.value}"
    return Path(tempfile.gettempdir()) / f"{MAC_BUNDLE_ID}.{os.getuid()}"


class DesktopInstance:
    """Own the session lock or adopt it from the native bootstrap."""

    def __init__(self) -> None:
        self._fd: int | None = None
        self._mutex = None
        self._event = None
        self._request: Path | None = None
        self.primary = self._start_windows() if os.name == "nt" else self._start_posix()

    def _start_posix(self) -> bool:
        import fcntl

        directory = _instance_directory()
        directory.mkdir(mode=0o700, exist_ok=True)
        self._request = directory / "activate"
        inherited = os.environ.pop("AUTOCLIP_MACOS_INSTANCE_FD", "")
        if sys.platform == "darwin" and inherited:
            os.environ.pop("PYTHONEXECUTABLE", None)
            os.fstat(int(inherited))
            return True

        fd = os.open(directory / "instance.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            self._request.touch(mode=0o600)
            return False
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd
        return True

    def _start_windows(self) -> bool:
        import win32api
        import win32con
        import win32event
        import win32security

        token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
        try:
            sid, _attributes = win32security.GetTokenInformation(token, win32security.TokenUser)
        finally:
            token.Close()
        name = f"Local\\{WINDOWS_APP_ID}.{win32security.ConvertSidToStringSid(sid)}"
        self._event = win32event.CreateEvent(None, False, False, name + ".Activate")
        if os.environ.pop("AUTOCLIP_WINDOWS_INSTANCE_OWNER", "") == "1":
            return True

        mutex = win32event.CreateMutex(None, False, name + ".Instance")
        if win32event.WaitForSingleObject(mutex, 0) in (win32event.WAIT_OBJECT_0, 0x80):
            self._mutex = mutex
            return True
        mutex.Close()
        win32event.SetEvent(self._event)
        return False

    def take_activation_request(self) -> bool:
        if self._event is not None:
            import win32event

            return win32event.WaitForSingleObject(self._event, 0) == win32event.WAIT_OBJECT_0
        if self._request is not None:
            try:
                self._request.unlink()
                return True
            except FileNotFoundError:
                pass
        return False

    def close(self) -> None:
        if self._event is not None:
            self._event.Close()
            self._event = None
        if self._mutex is not None:
            import win32event

            win32event.ReleaseMutex(self._mutex)
            self._mutex.Close()
            self._mutex = None
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None


def activate_window(window) -> None:
    """Restore existing window flags, including maximized state, before asking for focus."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    window.setWindowState(window.windowState() & ~Qt.WindowState.WindowMinimized)
    window.show()
    target = QApplication.activeModalWidget() or window
    target.raise_()
    target.activateWindow()


def set_source_relaunch_properties(window, launcher: Path) -> None:
    """Pin the native source launcher when Windows cannot match a shortcut."""
    from win32com.propsys import propsys, pscon

    store = propsys.SHGetPropertyStoreForWindow(int(window.winId()), propsys.IID_IPropertyStore)
    for key, value in (
        (pscon.PKEY_AppUserModel_RelaunchCommand, f'"{launcher}"'),
        (pscon.PKEY_AppUserModel_RelaunchDisplayNameResource, APP_NAME),
        (pscon.PKEY_AppUserModel_RelaunchIconResource, f"{launcher},0"),
        (pscon.PKEY_AppUserModel_ID, WINDOWS_APP_ID),
    ):
        store.SetValue(key, propsys.PROPVARIANTType(value))
    store.Commit()

def configure_qt_identity(app) -> None:
    from PySide6.QtGui import QIcon

    from .paths import asset_path

    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setOrganizationName("AutoClip")
    path = asset_path("autoclip.icns" if sys.platform == "darwin" else "autoclip.ico")
    app.setWindowIcon(QIcon(str(path if path.is_file() else asset_path("symbol.png"))))
