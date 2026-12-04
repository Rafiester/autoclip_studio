import ctypes
import logging
import os
import signal
import sys

# On macOS, Qt 6.8's FFmpeg multimedia backend fails to resample 48 kHz AAC audio for
# 44.1 kHz-capped Bluetooth CoreAudio devices, causing silent video playback.
# Selecting Qt's native Apple AVFoundation ("darwin") backend before QApplication initializes
# routes audio through macOS CoreAudio's native hardware sample-rate converter.
if sys.platform == "darwin":
    os.environ.setdefault("QT_MEDIA_BACKEND", "darwin")

from autoclip_studio.runtime_paths import configure_runtime_environment

configure_runtime_environment()

from autoclip_studio.app_identity import (APP_NAME, DesktopInstance, activate_window, configure_qt_identity,
                                          set_source_relaunch_properties, set_windows_app_id)
from autoclip_studio.diagnostics import LOG, configure_logging, log_error
from autoclip_studio.paths import APP_ROOT, LOG_DIR


def main() -> int:
    instance = None
    splash = None
    app = None
    has_native_splash = bool(os.environ.get("AUTOCLIP_SPLASH_EVENT") or os.environ.get("AUTOCLIP_SPLASH_READY_FILE"))
    try:
        instance = DesktopInstance()
        if not instance.primary:
            return 0

        for stream in ("stdout", "stderr"):
            if getattr(sys, stream) is None:
                setattr(sys, stream, open(os.devnull, "w", encoding="utf-8"))
        configure_logging()
        sys.excepthook = lambda _kind, error, _trace: log_error("Unhandled exception", error)
        set_windows_app_id()

        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication
        from autoclip_studio.ui.splash import StartupSplashScreen, notify_native_launcher_status, signal_native_launcher_ready

        app = QApplication(sys.argv)
        configure_qt_identity(app)
        window = None

        def attach_main_window(main_window) -> None:
            nonlocal window
            window = main_window
            launcher = next(
                (
                    candidate
                    for candidate in (
                        APP_ROOT / "dist" / "windows" / "AutoClip Studio.exe",
                        APP_ROOT / "AutoClipStudio.exe",
                    )
                    if candidate.is_file()
                ),
                None,
            )
            if os.name == "nt" and not getattr(sys, "frozen", False) and launcher is not None:
                try:
                    set_source_relaunch_properties(window, launcher)
                except Exception as error:
                    log_error("Could not set the source launcher’s Taskbar shortcut", error)

        def activate_existing_window() -> None:
            if window is not None and not window.closing and instance.take_activation_request():
                activate_window(window)

        activation_timer = QTimer(app, interval=120)
        activation_timer.timeout.connect(activate_existing_window)
        activation_timer.start()

        if sys.platform == "darwin":
            def close_on_termination(_signum, _frame) -> None:
                if window is None:
                    app.quit()
                else:
                    QTimer.singleShot(0, window.close)

            signal.signal(signal.SIGTERM, close_on_termination)
        if not has_native_splash:
            splash = StartupSplashScreen()
            splash.show()
            splash.set_progress("Loading core modules…", 0.16)
            app.processEvents()
        else:
            notify_native_launcher_status("Loading core modules…", 0.16)
            if sys.platform == "darwin":
                app.processEvents()

        from autoclip_studio.gui import run

        open_dependencies = "--open-dependencies" in sys.argv or "--setup" in sys.argv
        LOG.info("AutoClip Studio starting")
        result = run(
            app=app,
            splash=splash,
            on_window_ready=attach_main_window,
            open_dependencies=open_dependencies,
        )
        LOG.info("AutoClip Studio exited with code %s", result)
        return result
    except Exception as error:
        log_error("Application startup or event loop failed", error)
        try:
            from autoclip_studio.ui.splash import StartupSplashScreen, signal_native_launcher_ready

            if app is not None:
                if has_native_splash:
                    signal_native_launcher_ready()
                if splash is None:
                    splash = StartupSplashScreen()
                splash.show_error(str(error), LOG_DIR / "autoclip.log")
                splash.show()
                app.exec()
                return 1
        except Exception:
            pass
        if os.name == "nt" and not os.environ.get("AUTOCLIP_MANAGED_LAUNCH"):
            ctypes.windll.user32.MessageBoxW(
                None, f"AutoClip Studio could not start. See {LOG_DIR / 'autoclip.log'}.",
                "AutoClip Studio", 0x10,
            )
        return 1
    finally:
        if instance is not None:
            instance.close()


if __name__ == "__main__":
    if getattr(sys, "frozen", False) and sys.argv[1:2] == ["--dependency-worker"]:
        from scripts.setup import main as run_dependency_setup

        sys.argv.pop(1)
        if os.name == "nt":
            ctypes.windll.kernel32.SetDllDirectoryW(None)
        raise SystemExit(run_dependency_setup())
    exit_code = main()
    if getattr(sys, "frozen", False):
        # Qt has drained the workers, the database writes are committed, and Job
        # Objects own any remaining media children. Windows DLL detach can hang
        # after ML inference, even after the event loop has exited cleanly.
        logging.shutdown()
        if os.name == "nt":
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.GetCurrentProcess.restype = ctypes.c_void_p
            kernel.TerminateProcess.argtypes = (ctypes.c_void_p, ctypes.c_uint)
            kernel.TerminateProcess(kernel.GetCurrentProcess(), exit_code)
        os._exit(exit_code)
    raise SystemExit(exit_code)
