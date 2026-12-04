from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal, Slot

from .diagnostics import log_error, redact
from .media import DownloadError
from .models import ProjectOptions
from .manual_export import export_manual
from .manual_files import project_from_record
from .pipeline import Pipeline
from .process import CancelledError, PausedError
from .providers import ProviderError
from .youtube_metadata import YouTubeMetadataError


def _format_exception_message(error: Exception) -> str:
    import subprocess
    if isinstance(error, subprocess.CalledProcessError):
        tail = redact((error.output or error.stderr or "").strip())
        if tail:
            first_err = next((ln.strip() for ln in reversed(tail.splitlines()) if ln.strip()), "")
            return f"Subprocess failed (exit code {error.returncode}): {first_err}\n\nTechnical details:\n{tail}"
    return redact(str(error))


class FunctionThread(QThread):
    succeeded = Signal(object)
    failed = Signal(str)
    warning = Signal(str)

    def __init__(self, function: Callable[[], object], parent: QObject, *,
                 operation: str = "Provider operation") -> None:
        super().__init__(parent)
        self.function = function
        self.operation = operation

    def run(self) -> None:
        try:
            self.succeeded.emit(self.function())
        except CancelledError:
            return
        except (ProviderError, YouTubeMetadataError, DownloadError, RuntimeError, ValueError) as error:
            log_error(f"{self.operation} failed", error)
            self.failed.emit(redact(str(error)))
        except Exception as error:
            log_error(f"{self.operation} failed", error)
            self.failed.emit(f"{self.operation} failed ({type(error).__name__}).")


class PipelineWorker(QObject):
    progress = Signal(int, str)
    download_progress = Signal(object)
    download_log = Signal(str)
    speech_progress = Signal(object)
    speech_log = Signal(str)
    initialization_changed = Signal(str)
    warning = Signal(str)
    completed = Signal(str, int)
    paused = Signal(str, str)
    failed = Signal(str, str)
    finished = Signal()

    def __init__(self, pipeline: Pipeline, project_id: str, options: ProjectOptions, *,
                 resume_analysis: bool = False, explicit_retry: bool = False) -> None:
        super().__init__()
        self.pipeline = pipeline
        self.project_id = project_id
        self.options = options
        self.resume_analysis = resume_analysis
        self.explicit_retry = explicit_retry

    @Slot()
    def run(self) -> None:
        manager = self.pipeline.manager
        manager.initialization_changed = self.initialization_changed.emit
        try:
            if self.options.manual_export is not None:
                self._manual_export()
                return
            clips = self.pipeline.run(self.project_id, self.options, self.progress.emit,
                                      resume_analysis=self.resume_analysis, explicit_retry=self.explicit_retry,
                                      warning=self.warning.emit,
                                      download_progress=self.download_progress.emit, download_log=self.download_log.emit,
                                      speech_progress=self.speech_progress.emit, speech_log=self.speech_log.emit)
            self.completed.emit(self.project_id, len(clips))
        except PausedError:
            self.paused.emit(self.project_id, "Download paused (partial files preserved)")
        except CancelledError:
            manager.wait_for_cancellation()
            if self.options.manual_export is not None:
                self.pipeline.database.update_project(self.project_id, status="cancelled", stage="Cancelled",
                                                      error="Processing cancelled")
            self.failed.emit(self.project_id, "Processing cancelled")
        except Exception as error:
            message = _format_exception_message(error)
            if self.options.manual_export is not None:
                self.pipeline.database.update_project(self.project_id, status="failed", stage="Export failed",
                                                      error=message)
            self.failed.emit(self.project_id, message)
        finally:
            manager.initialization_changed = None
            manager.wait_for_cancellation()
            self.finished.emit()

    def _manual_export(self) -> None:
        database = self.pipeline.database
        database.update_project(self.project_id, status="processing", progress=0, error="", stage="Preparing export")
        project = project_from_record(self.options.manual_export)
        last_stage = None

        def progress(percent: int, stage: str) -> None:
            nonlocal last_stage
            database.update_project(self.project_id, progress=percent, stage=stage)
            self.progress.emit(percent, stage)
            if stage != last_stage and "CPU encoding" in stage:
                self.warning.emit(stage)
            last_stage = stage

        speech_settings = None
        if hasattr(self.pipeline, "settings") and self.pipeline.settings is not None:
            try:
                speech_settings = self.pipeline.settings.speech()
            except Exception:
                speech_settings = None
        outputs = export_manual(
            project,
            Path(self.options.output_dir),
            self.pipeline.manager,
            progress,
            speech_settings=speech_settings,
            default_model=self.options.whisper_model,
            device_preference=self.options.whisper_device,
            cache_enabled=self.options.cache_enabled,
            settings=getattr(self.pipeline, "settings", None),
        )
        database.complete_manual_export(self.project_id, outputs)
        self.completed.emit(self.project_id, len(outputs))

    @Slot()
    def pause(self) -> None:
        self.pipeline.manager.pause()

    def cancel(self) -> bool:
        return self.pipeline.manager.cancel(background=True)

