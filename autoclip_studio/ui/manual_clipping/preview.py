"""Qt Multimedia adapter and playback controls for a single local source."""

from math import isfinite
from pathlib import Path

from PySide6.QtCore import QFileInfo, QSize, Qt, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaMetaData, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import QComboBox, QSlider, QStackedWidget, QVBoxLayout, QWidget

from ...manual_project import MediaSource, timestamp
from ..clips_workspace import _FullscreenPlayerWindow
from ..components import CONTROL_HEIGHT, make_button, sync_button_icon
from ..dropdown import configure_rich_combo
from ..local_preview import LocalVideoDropZone
from ..style import FlowLayout, protect_from_wheel
from ..theme import SPACING, theme_manager
from ..vector_text import VectorLabel


class _VideoSurface(QVideoWidget):
    def sizeHint(self) -> QSize:
        return QSize(384, 216)

    def minimumSizeHint(self) -> QSize:
        return QSize(0, 0)


class ManualPreview(QWidget):
    source_ready = Signal(object)
    source_failed = Signal(str)
    position_changed = Signal(int)
    browse_requested = Signal()
    file_dropped = Signal(str)
    availability_changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.player: QMediaPlayer | None = None
        self.source: MediaSource | None = None
        self._range_end: int | None = None
        self._pending_path: Path | None = None
        self.fullscreen_window: _FullscreenPlayerWindow | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING["sm"])
        self.surface = QStackedWidget()
        self.surface.setMinimumHeight(184)
        self.empty = LocalVideoDropZone()
        self.empty.setObjectName("manualImportSurface")
        self.empty.browse_btn.setText("Open Video")
        self.empty.row.removeWidget(self.empty.browse_btn)
        self.empty.row.setContentsMargins(*(SPACING["md"],) * 4)
        prompt = QVBoxLayout()
        prompt.setSpacing(SPACING["sm"])
        prompt.addStretch()
        for text, role in (("Import a video and select the moments you want to edit.", "cardTitle"),
                           ("Drop a local video here or browse for a file.", "muted")):
            label = VectorLabel(text, objectName=role, wordWrap=True)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            prompt.addWidget(label)
        prompt.addWidget(self.empty.browse_btn, alignment=Qt.AlignmentFlag.AlignHCenter)
        prompt.addStretch()
        self.empty.row.addLayout(prompt, 1)
        self.empty.browse_requested.connect(self.browse_requested)
        self.empty.file_dropped.connect(self.file_dropped)
        self.surface.addWidget(self.empty)
        self.video = _VideoSurface()
        self.video.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
        self.surface.addWidget(self.video)
        layout.addWidget(self.surface, 1)

        controls = QWidget()
        row = FlowLayout(controls, spacing=SPACING["xs"])
        row.setContentsMargins(0, 0, 0, 0)
        self.play = make_button("Play", icon_name="play", tooltip="Play or pause (Space)")
        self.seek_back = make_button("−5 s", accessible_name="Seek backward five seconds")
        self.seek_forward = make_button("+5 s", accessible_name="Seek forward five seconds")
        self.seek_back.clicked.connect(lambda: self.seek(self.position - 5000))
        self.seek_forward.clicked.connect(lambda: self.seek(self.position + 5000))
        self.play.clicked.connect(self.toggle)
        self.clock = VectorLabel("")
        self.clock.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.clock.setMinimumHeight(self.play.sizeHint().height())
        self.clock.setToolTip("Playback time in hours, minutes, seconds and milliseconds. Frame timecode is pending.")
        self.speed = configure_rich_combo(QComboBox())
        self.speed.setFixedWidth(108)
        self.speed.setAccessibleName("Playback speed")
        for rate in (0.25, 0.5, 1, 1.25, 1.5, 2):
            self.speed.addItem(f"{rate:g}×", rate)
        self.speed.setCurrentIndex(2)
        self.speed.currentIndexChanged.connect(self._set_speed)
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setFixedSize(56, CONTROL_HEIGHT)
        self.volume.setAccessibleName("Preview volume")
        self.volume.setRange(0, 100)
        self.volume.setValue(80)
        protect_from_wheel(self.volume)
        self.volume.valueChanged.connect(self._set_volume)
        self.mute = self._icon_button("Mute", "volume-2")
        self.mute.setCheckable(True)
        self.mute.toggled.connect(self._set_mute)
        self.fullscreen = self._icon_button("Fullscreen", "maximize")
        self.fullscreen.clicked.connect(self._enter_fullscreen)
        self.frame_back = self._icon_button("Previous frame", "skip-back")
        self.frame_next = self._icon_button("Next frame", "skip-forward")
        for button in (self.frame_back, self.frame_next):
            button.setToolTip(f"{button.accessibleName()} will be available in Phase 1.")
            button.setEnabled(False)
        for widget in (self.play, self.seek_back, self.seek_forward, self.frame_back, self.frame_next,
                       self.clock, self.speed, self.volume, self.mute, self.fullscreen):
            row.addWidget(widget)
        layout.addWidget(controls)
        theme_manager().theme_changed.connect(self._theme)
        self._theme()
        self._refresh_controls()
        self._position(0)

    @staticmethod
    def _icon_button(label: str, icon: str):
        button = make_button(icon_name=icon, accessible_name=label, tooltip=label)
        button.setObjectName("manualPreviewIcon")
        button.setStyleSheet("QPushButton#manualPreviewIcon { padding: 0; }")
        button.setFixedWidth(CONTROL_HEIGHT)
        return button

    def _theme(self, _theme: str = "") -> None:
        t = theme_manager().tokens
        self.empty.setStyleSheet(f"QFrame#manualImportSurface {{ background: {t['bg_surface']};"
                                 f" border: 1px dashed {t['border_strong']}; border-radius: 8px; }}")
        self.video.setStyleSheet(f"background: {t['bg_player']};")
        self._sync_play_button()
        self._set_mute(self.mute.isChecked())
        sync_button_icon(self.fullscreen, "maximize")
        sync_button_icon(self.frame_back, "skip-back")
        sync_button_icon(self.frame_next, "skip-forward")

    @property
    def position(self) -> int:
        return self.player.position() if self.player else 0

    @property
    def seekable(self) -> bool:
        return bool(self.source and self.player and self.player.isSeekable())

    def load(self, path: Path) -> None:
        self.release()
        if self.player is None:
            self.player = QMediaPlayer(self)
            self.audio = QAudioOutput(self)
            self.player.setAudioOutput(self.audio)
            self.player.setVideoOutput(self.video)
            self.player.mediaStatusChanged.connect(self._media_status)
            self.player.positionChanged.connect(self._position)
            self.player.seekableChanged.connect(self._refresh_controls)
            self.player.playbackStateChanged.connect(self._sync_play_button)
            self.player.errorOccurred.connect(self._error)
        self._pending_path = path
        self._set_volume(self.volume.value())
        self._set_mute(self.mute.isChecked())
        self.player.setSource(QUrl.fromLocalFile(str(path)))
        self._set_speed()

    def _media_status(self, status: QMediaPlayer.MediaStatus) -> None:
        if status == QMediaPlayer.MediaStatus.LoadedMedia and self._pending_path is not None:
            path = self._pending_path
            if not self.player.hasVideo() or self.player.duration() <= 0:
                self._fail("Choose a video with a readable video track and duration.")
                return
            self._pending_path = None
            metadata = self.player.metaData()
            key = QMediaMetaData.Key
            resolution = metadata.value(key.Resolution)
            rate = metadata.value(key.VideoFrameRate)
            fps = float(rate) if isinstance(rate, (int, float)) else 0.0
            self.source = MediaSource(path, self.player.duration(),
                                      max(0, resolution.width()) if resolution else 0,
                                      max(0, resolution.height()) if resolution else 0,
                                      fps if isfinite(fps) and fps > 0 else 0.0,
                                      max(0, QFileInfo(str(path)).size()))
            self.surface.setCurrentWidget(self.video)
            self._refresh_controls()
            self._position(self.position)
            self.source_ready.emit(self.source)
        elif status == QMediaPlayer.MediaStatus.InvalidMedia and self._pending_path:
            self._fail(self.player.errorString() or "Qt Multimedia could not open this video.")
        elif status == QMediaPlayer.MediaStatus.EndOfMedia:
            self._range_end = None

    def _error(self, _error: QMediaPlayer.Error, message: str) -> None:
        if self.source or self._pending_path:
            self._fail(message or "Qt Multimedia could not open this video.")

    def _fail(self, message: str) -> None:
        self.release()
        self.source_failed.emit(message)

    def _refresh_controls(self, *_args) -> None:
        for widget in (self.play, self.speed, self.volume, self.mute, self.fullscreen):
            widget.setEnabled(self.source is not None)
        for widget in (self.seek_back, self.seek_forward):
            widget.setEnabled(self.seekable)
        self.availability_changed.emit()

    def _sync_play_button(self, *_args) -> None:
        playing = self.player and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        self.play.setText("Pause" if playing else "Play")
        sync_button_icon(self.play, "pause" if playing else "play")
        if self.fullscreen_window:
            self.fullscreen_window.sync_icons()

    def _set_speed(self) -> None:
        if self.player:
            self.player.setPlaybackRate(self.speed.currentData())

    def _set_volume(self, volume: int) -> None:
        if self.player:
            self.audio.setVolume(volume / 100)
        if self.fullscreen_window:
            self.fullscreen_window.sync_volume(volume)

    def _set_mute(self, muted: bool) -> None:
        if self.player:
            self.audio.setMuted(muted)
        label = "Unmute" if muted else "Mute"
        self.mute.setAccessibleName(label)
        self.mute.setToolTip(label)
        sync_button_icon(self.mute, "volume-x" if muted else "volume-2")
        if self.fullscreen_window:
            self.fullscreen_window.sync_icons()

    def _position(self, ms: int) -> None:
        total = self.source.duration_ms if self.source else 0
        self.clock.setText(f"{timestamp(ms)} / {timestamp(total)}")
        if self._range_end is not None and ms >= self._range_end:
            self.pause()
        if self.fullscreen_window:
            self.fullscreen_window.sync_position(ms)
        self.position_changed.emit(ms)

    def _enter_fullscreen(self) -> None:
        if not self.source or not self.player or self.fullscreen_window:
            return
        window = _FullscreenPlayerWindow(self.player, self.audio, self.toggle, self.mute.toggle,
                                         self.volume.setValue, self.seek)
        self.fullscreen_window = window
        window.exited.connect(self._exit_fullscreen)
        self.player.setVideoOutput(window.video_widget)
        window.sync_position(self.position)
        window.showFullScreen()
        window.raise_()
        window.activateWindow()

    def _exit_fullscreen(self) -> None:
        window = self.fullscreen_window
        self.fullscreen_window = None
        if window is not None:
            self.player.setVideoOutput(self.video)
            window.deleteLater()

    def seek(self, ms: int) -> None:
        self._range_end = None
        if self.seekable:
            self.player.setPosition(max(0, min(ms, self.source.duration_ms)))

    def preview_range(self, start_ms: int, end_ms: int) -> None:
        if self.seekable:
            self.seek(start_ms)
            self._range_end = end_ms
            self.player.play()

    def pause(self) -> None:
        self._range_end = None
        if self.player:
            self.player.pause()

    def toggle(self) -> None:
        if self.source is None:
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.pause()
        else:
            self.player.play()

    def play_forward(self) -> None:
        if self.source:
            self._range_end = None
            self.player.play()

    def deactivate(self) -> None:
        self.pause()
        if self.fullscreen_window:
            self.fullscreen_window.close()

    def release(self) -> None:
        self.source = None
        self._pending_path = None
        self.deactivate()
        if self.player:
            self.player.setSource(QUrl())
        self.surface.setCurrentWidget(self.empty)
        self._refresh_controls()
        self._position(0)
