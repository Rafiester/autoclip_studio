from __future__ import annotations

from contextlib import contextmanager

import os
import shutil
import signal
import subprocess
import sys
import threading
from collections import deque
from pathlib import Path
from typing import Callable, Sequence

from .paths import bundled_binary
from .platform_utils import subprocess_creation_flags

if os.name == "nt":
    import pywintypes
    import win32api
    import win32con
    import win32job


class CancelledError(RuntimeError):
    pass


class PausedError(CancelledError):
    """Raised when the user pauses an active download while preserving partial files."""


class ProcessManager:
    """Tracks only subprocesses owned by this application."""

    def __init__(self) -> None:
        self.cancel_event = threading.Event()
        self.pause_event = threading.Event()
        self._processes: dict[subprocess.Popen[str], object] = {}
        self._lock = threading.Lock()
        self.default_creationflags = 0
        self._cancel_lock = threading.Lock()
        self._initializing = False
        self._cancel_thread = None
        self.initialization_changed = None

    def reset(self) -> None:
        self.wait_for_cancellation()
        self.cancel_event.clear()
        self.pause_event.clear()

    def pause(self) -> None:
        """Gracefully terminate active subprocesses for pause while preserving partial files."""
        self.pause_event.set()
        self.terminate_all()

    @contextmanager
    def model_initialization(self, stage: str):
        with self._cancel_lock:
            self.check_cancelled()
            self._initializing = True
        notify = self.initialization_changed
        try:
            if notify:
                notify(stage)
            yield
        except Exception:
            self.check_cancelled()
            raise
        finally:
            with self._cancel_lock:
                self._initializing = False
            if notify:
                notify("")
        self.check_cancelled()

    def cancel(self, *, background: bool = False) -> bool:
        with self._cancel_lock:
            if self.cancel_event.is_set():
                return False
            self.cancel_event.set()
            if self._initializing:
                return True
            if background:
                self._cancel_thread = threading.Thread(
                    target=self.terminate_all, name="autoclip-cancel", daemon=True,
                )
                self._cancel_thread.start()
                return True
        self.terminate_all()
        return True

    def wait_for_cancellation(self) -> None:
        with self._cancel_lock:
            thread = self._cancel_thread
            self._cancel_thread = None
        if thread is not None:
            thread.join()

    def is_paused(self) -> bool:
        return self.pause_event.is_set()

    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def check_cancelled(self) -> None:
        if self.pause_event.is_set():
            raise PausedError("Download paused")
        if self.cancel_event.is_set():
            raise CancelledError("Processing cancelled")

    def run(self, command: Sequence[str | Path], *, cwd: Path | None = None,
            on_output: Callable[[str], None] | None = None,
            env: dict[str, str] | None = None,
            output_tail: int | None = None,
            separate_stderr: bool = False,
            creationflags_extra: int | None = None) -> subprocess.CompletedProcess[str]:
        """Run an owned process. Separate stderr capture buffers both streams without progress callbacks."""
        extra = self.default_creationflags if creationflags_extra is None else creationflags_extra
        flags = subprocess_creation_flags(extra)
        with self._lock:
            self.check_cancelled()
            job = win32job.CreateJobObject(None, "") if os.name == "nt" else None
            process = None
            try:
                if job is not None:
                    limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
                    limits["BasicLimitInformation"]["LimitFlags"] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                    win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
                popen_kwargs: dict[str, object] = {
                    "cwd": cwd,
                    "env": env,
                    "stdin": subprocess.DEVNULL,
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.PIPE if separate_stderr else subprocess.STDOUT,
                    "text": True,
                    "encoding": "utf-8",
                    "errors": "replace",
                    "creationflags": flags,
                }
                if os.name != "nt":
                    popen_kwargs["start_new_session"] = True
                process = subprocess.Popen([str(item) for item in command], **popen_kwargs)
                if job is not None and process.poll() is None:
                    handle = win32api.OpenProcess(
                        win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, process.pid
                    )
                    try:
                        win32job.AssignProcessToJobObject(job, handle)
                    except pywintypes.error:
                        if process.poll() is None:
                            raise
                    finally:
                        handle.Close()
                self._processes[process] = job
            except BaseException:
                if job is not None:
                    job.Close()
                if process is not None:
                    process.kill()
                    process.wait()
                    process.stdout.close()
                    if process.stderr is not None:
                        process.stderr.close()
                raise
        lines = [] if output_tail is None else deque(maxlen=output_tail)
        diagnostics = ""
        try:
            assert process.stdout is not None
            if separate_stderr:
                output, diagnostics = process.communicate()
                code = process.returncode
            else:
                for line in iter(process.stdout.readline, ""):
                    self.check_cancelled()
                    stripped = line.rstrip()
                    lines.append(stripped)
                    if on_output and stripped:
                        on_output(stripped)
                code = process.wait()
                output = "\n".join(lines)
            self.check_cancelled()
        finally:
            process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()
            with self._lock:
                self._processes.pop(process, None)
                if job is not None:
                    job.Close()
                elif process.poll() is None:
                    self._terminate(process)
            process.wait()
        result = subprocess.CompletedProcess(command, code, output, diagnostics)
        if code:
            raise subprocess.CalledProcessError(code, command, output=output, stderr=diagnostics)
        return result

    def terminate_all(self) -> None:
        with self._lock:
            entries = list(self._processes.items())
        for process, job in entries:
            if job is not None:
                try:
                    win32job.TerminateJobObject(job, 1)
                except Exception:
                    pass
                if process.poll() is None:
                    self._terminate(process)
                else:
                    try:
                        process.wait(timeout=2)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
            else:
                try:
                    self._terminate(process)
                except Exception:
                    pass

    @staticmethod
    def _terminate(process: subprocess.Popen[str]) -> None:
        if process.poll() is not None:
            return
        pgid: int | None = None
        try:
            if os.name != "nt":
                pgid = os.getpgid(process.pid)
                os.killpg(pgid, signal.SIGTERM)
            else:
                process.send_signal(signal.SIGTERM)
            process.wait(timeout=4)
        except (OSError, subprocess.TimeoutExpired):
            if os.name != "nt" and pgid is not None:
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except OSError:
                    process.kill()
            else:
                process.kill()
            try:
                process.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass


def find_media_tool(name: str) -> str:
    bundled = bundled_binary(name)
    if bundled:
        return str(bundled)
    found = shutil.which(name)
    if found:
        return found
    if getattr(sys, "frozen", False):
        raise FileNotFoundError(f"Bundled {name} is missing. Restore the complete application folder.")
    if sys.platform == "darwin":
        raise FileNotFoundError(
            f"{name} was not found. Install ffmpeg-full via Homebrew (`brew install ffmpeg-full`) or run AutoClip Studio setup."
        )
    raise FileNotFoundError(
        f"{name} was not found. Open First-Time Setup or Settings -> Dependencies to install FFmpeg into runtime/tools."
    )

