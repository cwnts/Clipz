"""Plays a clip the way its edit says: removed areas are skipped, parts have their speed, and every sound is mixed.

Qt plays one sound track per player. So the microphone and the music get players of their own that follow the main
one, and what you hear is what an export will sound like.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from PyQt6 import QtCore

from ..edit import Edit
from .media import HAS_MULTIMEDIA, QAudioOutput, QMediaPlayer

_LATE = 0.35  # seconds after which a frame that never came is not waited for any longer
_LAG = 0.09  # how far a second sound may be off before it is put right
_PATIENCE = 1.0  # seconds between two corrections, because each one is a tiny gap in the sound


class _Follower(QtCore.QObject):
    """A second sound that follows the main player: the microphone track, or the music."""

    def __init__(self, parent: QtCore.QObject, track: int = 0) -> None:
        super().__init__(parent)
        self._track = track
        self.output = QAudioOutput(self)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.output)
        self.player.tracksChanged.connect(self._pick_track)
        self._path = ""
        self._corrected = 0.0

    def _pick_track(self) -> None:
        if self.player.videoTracks():
            self.player.setActiveVideoTrack(-1)
        if self._track and len(self.player.audioTracks()) > self._track:
            self.player.setActiveAudioTrack(self._track)

    def open(self, path: str) -> None:
        if path != self._path:
            self._path = path
            self.player.setSource(QtCore.QUrl.fromLocalFile(path) if path else QtCore.QUrl())

    def go(self, seconds: float, rate: float, playing: bool) -> None:
        """Be at `seconds` from now on."""
        if not self._path:
            return
        if abs(self.player.playbackRate() - rate) > 0.001:
            self.player.setPlaybackRate(rate)
        self.player.setPosition(max(0, round(seconds * 1000)))
        self._corrected = time.monotonic()
        if playing:
            self.player.play()
        else:
            self.player.pause()

    def keep_up(self, at: float, wanted: float, tolerance: float) -> bool:
        """Whether it drifted so far that it has to be put right."""
        return abs(at - wanted) > tolerance and time.monotonic() - self._corrected > _PATIENCE

    def close(self) -> None:
        self.player.stop()
        self._path = ""
        self.player.setSource(QtCore.QUrl())


class Playback(QtCore.QObject):
    """One open clip. All times are seconds in the original file."""

    moved = QtCore.pyqtSignal(float)
    state_changed = QtCore.pyqtSignal()
    finished = QtCore.pyqtSignal()
    length_known = QtCore.pyqtSignal(float)
    frame_shown = QtCore.pyqtSignal(object)
    failed = QtCore.pyqtSignal(str)

    def __init__(self, video: Any, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._video = video
        self._main: Any = None
        self._output: Any = None
        self._voice: _Follower | None = None
        self._song: _Follower | None = None
        self._edit: Edit | None = None
        self._path = ""
        self._fps = 60.0
        self._tracks = 0
        self._speed = 1.0  # chosen for watching, on top of the speed of each part
        self._volume = 0.8
        self._muted = False
        self._playing = False
        self._ended = False
        self.repeat = False
        self._at = 0.0
        self._at_clock = 0.0
        self._frame_at: float | None = None
        self._waiting: float | None = None  # a jump whose picture hasn't arrived yet
        self._wanted: float | None = None  # where to jump after that
        self._watchdog = QtCore.QTimer(self)
        self._watchdog.setSingleShot(True)
        self._watchdog.timeout.connect(self._arrived)

    # ------------------------------------------------------------------ opening and closing

    def _ensure(self) -> bool:
        if not HAS_MULTIMEDIA or self._video is None:
            return False
        if self._main is None:
            self._main = QMediaPlayer(self)
            self._output = QAudioOutput(self)
            self._main.setAudioOutput(self._output)
            self._main.setVideoOutput(self._video)
            self._main.durationChanged.connect(self._on_duration)
            self._main.playbackStateChanged.connect(self._on_state)
            self._main.positionChanged.connect(self._on_position)
            self._main.mediaStatusChanged.connect(self._on_status)
            self._main.errorOccurred.connect(lambda _error, message: self.failed.emit(message))
            self._video.videoSink().videoFrameChanged.connect(self._on_frame)
            self._keep_pitch(self._main)
        return True

    @staticmethod
    def _keep_pitch(player: Any) -> None:
        """Slow motion shouldn't sound like a monster, where Qt can prevent that."""
        if hasattr(player, "setPitchCompensation"):
            player.setPitchCompensation(True)

    def open(self, path: Path, edit: Edit, *, fps: float, tracks: int, autoplay: bool) -> bool:
        """Load a clip. False when this Qt can't play videos."""
        if not self._ensure():
            return False
        self._path = str(path)
        self._edit, self._fps, self._tracks = edit, max(1.0, fps), tracks
        self._ended = self._playing = False
        self._waiting = self._wanted = self._frame_at = None
        self._watchdog.stop()
        for follower in (self._voice, self._song):
            if follower is not None:
                follower.close()
        self._at = edit.parts[0].start
        self._at_clock = time.monotonic()
        self._main.setSource(QtCore.QUrl.fromLocalFile(self._path))
        self._apply_sound()
        if self._at > 0.01:
            self._go(self._at)
        if autoplay:
            self.play()
        else:
            self._main.pause()  # shows the first picture
        self.moved.emit(self._at)
        return True

    def close(self) -> None:
        """Let go of the file, so that it can be renamed or deleted."""
        self._playing = False
        self._path = ""
        self._waiting = self._wanted = self._frame_at = None
        self._watchdog.stop()
        for follower in (self._voice, self._song):
            if follower is not None:
                follower.close()
        if self._main is not None:
            self._main.stop()
            self._main.setSource(QtCore.QUrl())

    def is_open(self) -> bool:
        return bool(self._path)

    # ------------------------------------------------------------------ what the page asks for

    def is_playing(self) -> bool:
        return self._playing

    def has_ended(self) -> bool:
        return self._ended

    def position(self) -> float:
        """The moment that is on the screen, to the frame while it stands still."""
        if not self._playing or self._waiting is not None:
            return self._at
        ahead = min(0.12, time.monotonic() - self._at_clock) * self._rate()
        return self._at + ahead

    def shown_frame(self) -> float:
        """When the visible frame begins. This is the exact place for a cut."""
        if self._waiting is not None or self._frame_at is None:
            return self._at
        return self._frame_at

    def last_picture(self) -> Any:
        return self._video.videoSink().videoFrame() if self._video is not None and self._main is not None else None

    def play(self) -> None:
        if not self._path or self._edit is None:
            return
        start = self._edit.next_kept(self._at)
        if self._ended or start is None or start >= self._last_moment() - 0.02:
            self.seek(self._edit.parts[0].start)
        elif start - self._at > 0.02:
            self.seek(start)
        self._ended = False
        self._playing = True
        self._at_clock = time.monotonic()
        self._main.play()
        self._follow_rate()
        if self._waiting is None:
            self._place_followers()
        self.state_changed.emit()

    def pause(self) -> None:
        if not self._playing:
            return
        self._at = self.shown_frame()
        self._playing = False
        self._main.pause()
        self._place_followers()
        self.state_changed.emit()

    def toggle(self) -> None:
        if self._playing:
            self.pause()
        else:
            self.play()

    def seek(self, seconds: float) -> None:
        """Jump. While a jump is still on its way only the last wish counts, so dragging stays smooth."""
        if not self._path or self._edit is None:
            return
        seconds = max(0.0, min(seconds, self._edit.duration - 0.5 / self._fps))
        self._ended = False
        self._at = seconds
        self.moved.emit(seconds)
        if self._waiting is not None:
            self._wanted = seconds
        else:
            self._go(seconds)

    def step(self, frames: int) -> None:
        """One frame back or forth. Aims at the middle of a frame, so rounding can't miss it."""
        self.pause()
        self.seek(self.shown_frame() + (frames + 0.5) / self._fps)

    def set_edit(self, edit: Edit) -> None:
        """The edit changed: use its speeds and volumes from now on."""
        self._edit = edit
        self._apply_sound()
        if self._playing:
            self._follow_rate()
            if self._waiting is None:
                self._place_followers()

    def set_speed(self, speed: float) -> None:
        self._speed = speed
        self._follow_rate()
        self._place_followers()

    def set_volume(self, volume: float) -> None:
        self._volume = max(0.0, min(1.0, volume))
        self._apply_sound()

    def set_muted(self, muted: bool) -> None:
        self._muted = muted
        self._apply_sound()

    def is_muted(self) -> bool:
        return self._muted

    # ------------------------------------------------------------------ following the picture

    def _last_moment(self) -> float:
        """Where playback stops: a hair before the end, because Qt jumps to the start once a file is over."""
        assert self._edit is not None
        return min(self._edit.parts[-1].end, self._edit.duration - 1.6 / self._fps)

    def _rate(self) -> float:
        if self._edit is None:
            return self._speed
        return self._edit.parts[self._edit.nearest(self._at)].speed * self._speed

    def _follow_rate(self) -> None:
        if self._main is not None and abs(self._main.playbackRate() - self._rate()) > 0.001:
            self._main.setPlaybackRate(self._rate())

    def _go(self, seconds: float) -> None:
        self._waiting = seconds
        self._watchdog.start(round(_LATE * 1000))
        self._main.setPosition(round((seconds + 0.3 / self._fps) * 1000))  # inside that frame, not on the edge before it

    def _arrived(self) -> None:
        """The picture of the last jump is there, or it takes too long to wait for."""
        self._waiting = None
        self._watchdog.stop()
        if self._wanted is not None:
            wanted, self._wanted = self._wanted, None
            self._go(wanted)
            return
        self._follow_rate()
        self._place_followers()

    def _on_frame(self, frame: Any) -> None:
        if not self._path or not frame.isValid():
            return
        begins = frame.startTime() / 1_000_000 if frame.startTime() >= 0 else self._main.position() / 1000
        if self._waiting is not None:
            if abs(begins - self._waiting) > 0.25:
                return  # a leftover from before the jump
            self._at_clock = time.monotonic()
            self._frame_at = begins
            if self._playing or self._wanted is None:
                self._at = begins if self._playing else self._waiting
            self.frame_shown.emit(frame)
            self._arrived()
            return
        self._frame_at = begins
        self.frame_shown.emit(frame)
        if self._playing:
            self._advance(begins)

    def _on_position(self, milliseconds: int) -> None:
        """Only for files without a usable picture; otherwise the frames say it more exactly."""
        if self._playing and self._frame_at is None and self._waiting is None:
            self._advance(milliseconds / 1000)

    def _advance(self, at: float) -> None:
        """Playback has reached `at`: go on, skip what is left out, or stop."""
        edit = self._edit
        if edit is None:
            return
        self._at, self._at_clock = at, time.monotonic()
        half = 0.5 / self._fps
        if at >= self._last_moment() - half:
            self._finish()
            return
        kept = edit.next_kept(at + half)
        if kept is None:
            self._finish()
            return
        if kept - at > 0.04 + half:
            self._at = kept
            self.moved.emit(kept)
            self._go(kept)
            return
        self._follow_rate()
        if edit.fade_in or edit.fade_out:
            self._apply_sound()
        self._check_followers()
        self.moved.emit(at)

    def _finish(self) -> None:
        if self.repeat and self._edit is not None:
            self.seek(self._edit.parts[0].start)
            return
        self._at = self.shown_frame()
        self._playing = False
        self._ended = True
        self._main.pause()
        self._place_followers()
        self.state_changed.emit()
        self.finished.emit()

    def _on_duration(self, milliseconds: int) -> None:
        if milliseconds > 0 and self._path:
            self.length_known.emit(milliseconds / 1000)

    def _on_state(self, state: Any) -> None:
        """Qt stopped on its own, for example because the file can't be read any further."""
        if self._playing and state == QMediaPlayer.PlaybackState.StoppedState:
            self._playing = False
            self.state_changed.emit()

    def _on_status(self, status: Any) -> None:
        if status == QMediaPlayer.MediaStatus.EndOfMedia and self._path:
            self._waiting = self._wanted = None
            was_playing = self._playing or not self._ended
            self._playing, self._ended = False, True
            if self.repeat and was_playing:
                self.play()
                return
            self.state_changed.emit()
            if was_playing:
                self.finished.emit()

    # ------------------------------------------------------------------ sound

    def _levels(self) -> tuple[float, float, float]:
        """Loudness of game, microphone and music, each from 0 to 1. More than 100 % turns the others down instead."""
        edit = self._edit
        if edit is None or self._muted:
            return 0.0, 0.0, 0.0
        game, voice = edit.volume(0), edit.volume(1) if self._tracks > 1 else 0.0
        song = edit.music.volume if edit.music is not None else 0.0
        passed, length, shade = edit.shown_until(self._at), edit.length(), 1.0
        if edit.fade_in and passed < edit.fade_in:
            shade = passed / edit.fade_in
        if edit.fade_out and length - passed < edit.fade_out:
            shade = min(shade, max(0.0, (length - passed) / edit.fade_out))
        scale = self._volume * shade / max(1.0, game, voice, song)
        return game * scale, voice * scale, song * scale

    def _apply_sound(self) -> None:
        if self._main is None:
            return
        game, voice, song = self._levels()
        self._output.setVolume(game)
        edit = self._edit
        wants_voice = bool(self._path) and self._tracks > 1 and edit is not None and edit.volume(1) > 0.004
        if wants_voice and self._voice is None:
            self._voice = _Follower(self, track=1)
            self._keep_pitch(self._voice.player)
            self._voice.player.positionChanged.connect(self._on_voice_position)
        if self._voice is not None:
            self._voice.open(self._path if wants_voice else "")
            self._voice.output.setVolume(voice)
        music = edit.music if edit is not None and self._path else None
        if music is not None and self._song is None:
            self._song = _Follower(self)
            self._song.player.positionChanged.connect(self._on_song_position)
        if self._song is not None:
            self._song.open(music.path if music is not None else "")
            self._song.output.setVolume(song)

    def _song_at(self) -> float:
        edit = self._edit
        if edit is None or edit.music is None:
            return 0.0
        return edit.music.start + edit.shown_until(self.position())

    def _place_followers(self) -> None:
        """Put the other sounds where the picture is."""
        if self._voice is not None:
            self._voice.go(self.position(), self._rate(), self._playing)
        if self._song is not None:
            self._song.go(self._song_at(), self._speed, self._playing)

    def _check_followers(self) -> None:
        for follower in (self._voice, self._song):
            if follower is None or follower.player.source().isEmpty():
                continue
            rate = self._rate() if follower is self._voice else self._speed
            if abs(follower.player.playbackRate() - rate) > 0.001:
                follower.player.setPlaybackRate(rate)

    def _on_voice_position(self, milliseconds: int) -> None:
        if self._playing and self._waiting is None and self._voice is not None:
            if self._voice.keep_up(milliseconds / 1000, self.position(), _LAG * max(1.0, self._rate())):
                self._voice.go(self.position() + 0.02, self._rate(), True)

    def _on_song_position(self, milliseconds: int) -> None:
        if self._playing and self._waiting is None and self._song is not None:
            if self._song.keep_up(milliseconds / 1000, self._song_at(), 0.25):
                self._song.go(self._song_at() + 0.02, self._speed, True)
