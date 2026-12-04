"""Single-flight cancellable task owned by the Manual Clipping workspace."""

from PySide6.QtCore import QObject, Signal

from ...process import ProcessManager
from ...worker import FunctionThread


class MediaTask(QObject):
    idle = Signal()

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.thread = None
        self.manager = None
        self.accept_result = False
        self._success = None
        self._failure = None

    @property
    def busy(self) -> bool:
        return self.thread is not None

    def start(self, label, operation, success, failure) -> bool:
        if self.busy:
            return False
        manager = ProcessManager()
        self.manager = manager
        self.accept_result = True
        self._success, self._failure = success, failure
        self.thread = FunctionThread(lambda: operation(manager), self, operation=label)
        self.thread.succeeded.connect(self._succeeded)
        self.thread.failed.connect(self._failed)
        self.thread.finished.connect(self._finished)
        self.thread.start()
        return True

    def cancel(self) -> None:
        self.accept_result = False
        if self.manager:
            self.manager.cancel()

    def _succeeded(self, value) -> None:
        if self.accept_result:
            self._success(value)

    def _failed(self, message) -> None:
        if self.accept_result:
            self._failure(message)

    def _finished(self) -> None:
        self.thread.deleteLater()
        self.thread = self.manager = self._success = self._failure = None
        self.idle.emit()
