"""Silent moving previews: decodes a clip and hands frames to whoever paints them."""

from __future__ import annotations

import time
from typing import Any

from PyQt6 import QtCore, QtGui

from .media import HAS_MULTIMEDIA, QAudioOutput, QMediaPlayer, QVideoSink


class PreviewPlayer(QtCore.QObject):
    """Plays one clip at a time into `frame` signals, at most 30 pictures a second to stay light."""

    frame = QtCore.pyqtSignal(QtGui.QImage)
    finished = QtCore.pyqtSignal()
    position_changed = QtCore.pyqtSignal(float)
    playing_changed = QtCore.pyqtSignal(bool)

    _MIN_INTERVAL = 1 / 32

    def __init__(self, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._player: Any = None
        self._sink: Any = None
        self._audio: Any = None
        self._sound = False
        self._volume = 0.8
        self._last_frame = 0.0
        self._start_ms = 0
        self._wanted = False

    def _ensure(self) -> bool:
        if not HAS_MULTIMEDIA:
            return False
        if self._player is None:
            self._sink = QVideoSink(self)
            self._sink.videoFrameChanged.connect(self._on_frame)
            self._player = QMediaPlayer(self)
            self._player.setVideoSink(self._sink)
            self._player.mediaStatusChanged.connect(self._on_status)
            self._player.positionChanged.connect(lambda value: self.position_changed.emit(value / 1000.0))
            self._player.playbackStateChanged.connect(lambda _state: self.playing_changed.emit(self.is_playing()))
        return True

    # ------------------------------------------------------------------ control

    def play(self, path: str, start: float = 0.0, *, sound: bool = False) -> bool:
        if not self._ensure():
            return False
        self._start_ms = int(max(0.0, start) * 1000)
        self._wanted = True
        self._last_frame = 0.0
        self.set_sound(sound)
        self._player.setSource(QtCore.QUrl.fromLocalFile(path))
        self._player.play()
        return True

    def stop(self) -> None:
        """Stop and let go of the file, so it can be renamed or deleted."""
        self._wanted = False
        if self._player is not None:
            self._player.stop()
            self._player.setSource(QtCore.QUrl())

    def pause(self) -> None:
        if self._player is not None:
            self._player.pause()

    def resume(self) -> None:
        if self._player is not None and self._wanted:
            self._player.play()

    def seek(self, seconds: float) -> None:
        if self._player is not None:
            self._last_frame = 0.0
            self._player.setPosition(int(max(0.0, seconds) * 1000))

    def is_playing(self) -> bool:
        return bool(
            self._player is not None and self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        )

    def position(self) -> float:
        return self._player.position() / 1000.0 if self._player is not None else 0.0

    def set_sound(self, on: bool) -> None:
        """Sound is attached only when asked for, so a silent preview never opens an audio device."""
        self._sound = on
        if self._player is None:
            return
        if on and self._audio is None:
            self._audio = QAudioOutput(self)
            self._audio.setVolume(self._volume)
        self._player.setAudioOutput(self._audio if on else None)

    def sound(self) -> bool:
        return self._sound

    # ------------------------------------------------------------------ frames

    def _on_status(self, status: Any) -> None:
        if status == QMediaPlayer.MediaStatus.LoadedMedia and self._start_ms > 0:
            start, self._start_ms = self._start_ms, 0
            if start < self._player.duration() - 500:
                self._player.setPosition(start)
        elif status == QMediaPlayer.MediaStatus.EndOfMedia and self._wanted:
            self._wanted = False
            self.finished.emit()

    def _on_frame(self, frame: Any) -> None:
        if not self._wanted or not frame.isValid():
            return
        now = time.monotonic()
        if now - self._last_frame < self._MIN_INTERVAL:
            return
        image = frame.toImage()
        if not image.isNull():
            self._last_frame = now
            self.frame.emit(image)
