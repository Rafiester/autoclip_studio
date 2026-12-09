"""YouTube browser preferences and on-demand session verification."""
from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt, Signal, Slot
from PySide6.QtWidgets import QComboBox, QFormLayout, QHBoxLayout, QLabel

from ..media import verify_youtube_session
from ..process import ProcessManager
from ..worker import FunctionThread
from ..youtube_auth import BROWSERS, BrowserPreference, SessionStatus, browser_profiles
from .components import make_button
from .dropdown import apply_dropdown_system
from .style import SectionCard, configure_form_layout, configure_input
from .theme import SPACING


class YouTubeAuthCard(SectionCard):
    changed = Signal()
    idle = Signal()

    def __init__(self, preference: BrowserPreference) -> None:
        super().__init__("YouTube Authentication")
        self._thread: FunctionThread | None = None
        self._manager: ProcessManager | None = None
        self._checking: BrowserPreference | None = None

        form = configure_form_layout(QFormLayout())
        self.body_layout().addLayout(form)
        self.browser = apply_dropdown_system(configure_input(QComboBox()))
        self.browser.addItem("Automatic", "auto")
        for key, label in BROWSERS.items():
            self.browser.addItem(label, key)
        self.browser.addItem("Disabled", "disabled")
        self.profile = apply_dropdown_system(configure_input(QComboBox()))
        self.browser.setAccessibleName("YouTube authentication browser")
        self.profile.setAccessibleName("YouTube browser profile")
        form.addRow("Browser", self.browser)
        form.addRow("Profile", self.profile)

        self.status = QLabel(objectName="muted", wordWrap=True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.verify_button = make_button("Verify Session", variant="subtle", parent=self)
        row = QHBoxLayout()
        row.setSpacing(SPACING["sm"])
        row.addWidget(self.status, 1)
        row.addWidget(self.verify_button, 0, Qt.AlignmentFlag.AlignTop)
        form.addRow(row)
        self.body_layout().addWidget(QLabel(
            "AutoClip uses this browser session only when YouTube asks for sign-in or you verify it.",
            objectName="muted", wordWrap=True,
        ))

        self.load(preference)
        self.browser.currentIndexChanged.connect(self._browser_changed)
        self.profile.currentIndexChanged.connect(self._selection_changed)
        self.verify_button.clicked.connect(self._verify)

    @property
    def busy(self) -> bool:
        return self._thread is not None

    def cancel(self) -> None:
        if self._manager is not None:
            self._manager.cancel(background=True)

    def preference(self) -> BrowserPreference:
        return BrowserPreference(self.browser.currentData(), self.profile.currentData() or "")

    def load(self, preference: BrowserPreference) -> None:
        with QSignalBlocker(self.browser):
            self.browser.setCurrentIndex(self.browser.findData(preference.browser))
        self._load_profiles(preference.profile)
        self._set_unverified()

    def _load_profiles(self, selected: str = "") -> None:
        browser = self.browser.currentData()
        with QSignalBlocker(self.profile):
            self.profile.clear()
            self.profile.addItem("Browser default", "")
            for profile in browser_profiles(browser):
                self.profile.addItem(profile, profile)
            if selected and self.profile.findData(selected) < 0:
                self.profile.addItem(f"{selected} (unavailable)", selected)
            self.profile.setCurrentIndex(self.profile.findData(selected))
        self._update_controls()

    def _update_controls(self) -> None:
        browser = self.browser.currentData()
        self.browser.setEnabled(not self.busy)
        self.profile.setEnabled(not self.busy and browser in BROWSERS)
        self.verify_button.setEnabled(not self.busy and browser != "disabled")

    def _set_unverified(self) -> None:
        self.status.setText("Checking session…" if self.busy else "Not configured")

    def _browser_changed(self) -> None:
        self._load_profiles()
        self._selection_changed()

    def _selection_changed(self) -> None:
        self._set_unverified()
        self.changed.emit()

    def _verify(self) -> None:
        preference = self.preference()
        manager = ProcessManager()
        self._manager = manager
        self._checking = preference
        self._thread = FunctionThread(lambda: verify_youtube_session(preference, manager), self,
                                      operation="YouTube session check")
        self._thread.succeeded.connect(self._checked)
        self._thread.failed.connect(self._check_failed)
        self._thread.finished.connect(self._check_finished)
        self._set_unverified()
        self._update_controls()
        self._thread.start()

    @Slot(object)
    def _checked(self, result: SessionStatus) -> None:
        if self.preference() == self._checking:
            self.status.setText(f"{result.status}\n{result.message}")

    @Slot(str)
    def _check_failed(self, _message: str) -> None:
        self._checked(SessionStatus("Not configured", "Could not verify the YouTube session. Try again."))

    @Slot()
    def _check_finished(self) -> None:
        self._thread.deleteLater()
        self._thread = None
        self._manager = None
        if self.preference() != self._checking or self.status.text() == "Checking session…":
            self._set_unverified()
        self._checking = None
        self._update_controls()
        self.idle.emit()
