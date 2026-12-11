"""Qt Multimedia adapter and playback controls for a single local source."""

from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QImage, QPixmap, QTransform
from PySide6.QtMultimedia import QAudioOutput, QMediaMetaData, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import QComboBox, QLabel, QSizePolicy, QSlider, QStackedWidget, QVBoxLayout, QWidget

from ...manual_media import TS_PREVIEW_COPY_LIMIT, VIDEO_EXTENSIONS, decode_frame, remux_transport_stream
from ...manual_project import MediaSource, timestamp
from ..clips_workspace import _FullscreenPlayerWindow
from ..components import CONTROL_HEIGHT, make_button, sync_button_icon
from ..dropdown import configure_rich_combo
from ..local_preview import LocalVideoDropZone
from ..style import protect_from_wheel
from ..theme import SPACING, theme_manager
from ..vector_text import VectorLabel
from .controls import ManualControlRow
from .tasks import MediaTask


class _VideoSurface(QVideoWidget):
    def sizeHint(self) -> QSize:
        return QSize(384, 184)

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
        self._pending_source: MediaSource | None = None
        self._queued_transport: MediaSource | None = None
        self.load_task = MediaTask(self)
        self.load_task.idle.connect(self._start_transport_preview)
        self.frame_task = MediaTask(self)
        self.frame_task.idle.connect(self._refresh_controls)
        self.frame = None
        self._frame_pixmap = None
        self.fullscreen_window: _FullscreenPlayerWindow | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING["sm"])
        self.surface = QStackedWidget()
        self.surface.setMinimumHeight(128)
        self.empty = LocalVideoDropZone(extensions=VIDEO_EXTENSIONS)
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
        self.still = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.still.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.surface.addWidget(self.still)
        layout.addWidget(self.surface, 1)

        controls = ManualControlRow(alignment=Qt.AlignmentFlag.AlignHCenter)
        row = controls.flow
        self.play = make_button("Play", icon_name="play", tooltip="Play or pause (Space)")
        self.seek_back = make_button("−5 s", accessible_name="Seek backward five seconds")
        self.seek_forward = make_button("+5 s", accessible_name="Seek forward five seconds")
        self.seek_back.clicked.connect(lambda: self.seek(self.position - 5000))
        self.seek_forward.clicked.connect(lambda: self.seek(self.position + 5000))
        self.play.clicked.connect(self.toggle)
        self.clock = VectorLabel("")
        self.clock.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.clock.setMinimumHeight(CONTROL_HEIGHT)
        self._size_clock(0)
        self.clock.setToolTip("Playback time in hours, minutes, seconds and milliseconds.")
        self.speed = configure_rich_combo(QComboBox())
        self.speed.setFixedSize(108, CONTROL_HEIGHT)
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
        self.frame_back.clicked.connect(lambda: self.step(-1))
        self.frame_next.clicked.connect(lambda: self.step(1))
        self.track = configure_rich_combo(QComboBox())
        self.track.setAccessibleName("Preview audio track")
        self.track.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.track.setMinimumContentsLength(8)
        self.track.setFixedHeight(CONTROL_HEIGHT)
        self.track.currentIndexChanged.connect(self._select_audio_track)
        for widget in (self.play, self.seek_back, self.seek_forward, self.frame_back, self.frame_next,
                       self.clock, self.speed, self.track, self.volume, self.mute, self.fullscreen):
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
        self.still.setStyleSheet(self.video.styleSheet())
        self._sync_play_button()
        self._set_mute(self.mute.isChecked())
        sync_button_icon(self.fullscreen, "maximize")
        sync_button_icon(self.frame_back, "skip-back")
        sync_button_icon(self.frame_next, "skip-forward")

    @property
    def position(self) -> int:
        if self.frame:
            return self.frame.selection_ms
        return self.player.position() if self.player else 0

    @property
    def seekable(self) -> bool:
        return bool(self.source and self.player and self.player.isSeekable())

    def load(self, source: MediaSource) -> None:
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
        self._set_volume(self.volume.value())
        self._set_mute(self.mute.isChecked())
        if source.uses_raw_transport_stream and source.size_bytes <= TS_PREVIEW_COPY_LIMIT:
            # Qt can report TS as seekable while landing on a later GOP. Give the player an index.
            self._queued_transport = source
            self._start_transport_preview()
        else:
            self._load_media(source, source.media_path)

    def _start_transport_preview(self) -> None:
        source = self._queued_transport
        if source is None or self.load_task.busy:
            return
        self._queued_transport = None
        self.load_task.start("Preparing MPEG-TS preview", lambda manager: remux_transport_stream(source, manager),
                             lambda path: self._load_media(source, path), self._fail)

    def _load_media(self, source: MediaSource, path: Path) -> None:
        self._pending_source = source
        self.player.setSource(QUrl.fromLocalFile(str(path)))
        self._set_speed()

    def _media_status(self, status: QMediaPlayer.MediaStatus) -> None:
        if status == QMediaPlayer.MediaStatus.LoadedMedia and self._pending_source is not None:
            if not self.player.hasVideo():
                self._fail("Choose a video with a readable video track.")
                return
            self.source, self._pending_source = self._pending_source, None
            self._size_clock(self.source.duration_ms)
            with QSignalBlocker(self.track):
                self.track.clear()
                for index, metadata in enumerate(self.player.audioTracks()):
                    title = metadata.stringValue(QMediaMetaData.Key.Title)
                    self.track.addItem(title or f"Audio Track {index + 1}", index)
                self.track.setCurrentIndex(self.player.activeAudioTrack())
            self.surface.setCurrentWidget(self.video)
            self._refresh_controls()
            self._position(self.position)
            self.source_ready.emit(self.source)
        elif status == QMediaPlayer.MediaStatus.InvalidMedia and self._pending_source:
            self._fail(self.player.errorString() or "Qt Multimedia could not open this video.")
        elif status == QMediaPlayer.MediaStatus.EndOfMedia:
            self._range_end = None

    def _error(self, _error: QMediaPlayer.Error, message: str) -> None:
        if self.source or self._pending_source:
            self._fail(message or "Qt Multimedia could not open this video.")

    def _fail(self, message: str) -> None:
        self.release()
        self.source_failed.emit(message)

    def _refresh_controls(self, *_args) -> None:
        for widget in (self.play, self.speed, self.volume, self.mute, self.fullscreen):
            widget.setEnabled(self.source is not None)
        for widget in (self.seek_back, self.seek_forward):
            widget.setEnabled(self.seekable)
        self.track.setVisible(self.track.count() > 1)
        for widget in (self.frame_back, self.frame_next):
            widget.setEnabled(self.seekable and not self.frame_task.busy)
        self.availability_changed.emit()

    def _select_audio_track(self, index: int) -> None:
        if self.player and index >= 0:
            self.player.setActiveAudioTrack(index)

    def _sync_play_button(self, *_args) -> None:
        playing = self.player and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        self.play.setText("Pause" if playing else "Play")
        sync_button_icon(self.play, "pause" if playing else "play")
        if self.fullscreen_window:
            self.fullscreen_window.sync_icons()

    def _set_speed(self) -> None:
        requested = self.speed.currentData()
        if self.player and requested is not None:
            self.player.setPlaybackRate(requested)
            applied = self.player.playbackRate()
            if applied != requested:
                self.speed.setToolTip(f"The playback backend applied {applied:g}? for this source.")
                with QSignalBlocker(self.speed):
                    self.speed.setCurrentIndex(self.speed.findData(applied))
            else:
                self.speed.setToolTip("")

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

    def _size_clock(self, duration_ms: int) -> None:
        # Reserve room for the extra microsecond digits shown during frame stepping.
        sample = "".join("8" if char.isdecimal() else char for char in timestamp(duration_ms))
        self.clock.setFixedWidth(self.clock.fontMetrics().horizontalAdvance(f"{sample}888 / {sample}") + SPACING["xs"])

    def _position(self, ms: int) -> None:
        if self.frame:
            ms = self.frame.selection_ms
        total = self.source.duration_ms if self.source else 0
        elapsed = timestamp(ms)
        if self.frame:
            elapsed += f"{self.frame.pts_us % 1000:03d}"
        self.clock.setText(f"{elapsed} / {timestamp(total)}")
        if self._range_end is not None and ms >= self._range_end:
            self.pause()
        if self.fullscreen_window:
            self.fullscreen_window.sync_position(ms)
        self.position_changed.emit(ms)

    def _enter_fullscreen(self) -> None:
        if not self.source or not self.player or self.fullscreen_window:
            return
        self._leave_still()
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
        self._leave_still()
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
            self.play_forward()

    def play_forward(self) -> None:
        if self.source:
            self._leave_still()
            self._range_end = None
            self.player.play()

    def deactivate(self) -> None:
        self.frame_task.cancel()
        self.pause()
        if self.fullscreen_window:
            self.fullscreen_window.close()

    def release(self) -> None:
        self._queued_transport = None
        self.load_task.cancel()
        self._leave_still()
        self.track.clear()
        self.source = None
        self._pending_source = None
        self.deactivate()
        if self.player:
            self.player.setSource(QUrl())
        self.surface.setCurrentWidget(self.empty)
        self._refresh_controls()
        self._position(0)

    def step(self, direction: int) -> None:
        if not self.seekable or self.frame_task.busy:
            return
        self.pause()
        source = self.source
        anchor = self.frame.pts_us if self.frame else self.position * 1000
        self.frame_task.start("Manual frame preview", lambda manager: decode_frame(source, anchor, direction, manager),
                              self._show_frame, self._frame_error)
        self._refresh_controls()

    def _frame_error(self, message: str) -> None:
        self.clock.setToolTip(message)
        self.clock.setText("Frame unavailable")

    def _show_frame(self, frame) -> None:
        if frame is None or not self.source:
            return
        self.frame = frame
        rgb = frame.rgb
        height, width = rgb.shape[:2]
        image = QImage(rgb.data, width, height, rgb.strides[0], QImage.Format.Format_RGB888).copy()
        if self.source.rotation:
            image = image.transformed(QTransform().rotate(-self.source.rotation))
        self._frame_pixmap = QPixmap.fromImage(image)
        self.surface.setCurrentWidget(self.still)
        self._scale_still()
        self.player.setPosition(frame.selection_ms)
        self.clock.setToolTip(frame.label)
        self._position(frame.selection_ms)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._scale_still()

    def _scale_still(self) -> None:
        if self._frame_pixmap is not None:
            self.still.setPixmap(self._frame_pixmap.scaled(
                self.surface.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))

    def _leave_still(self) -> None:
        self.frame_task.cancel()
        if self.frame:
            self.frame = self._frame_pixmap = None
            self.still.clear()
            self.surface.setCurrentWidget(self.video)
