"""The panel that plays a clip over the game, with sound."""

from __future__ import annotations

from typing import Any

from PyQt6 import QtCore, QtGui, QtWidgets

from .. import catalog
from . import fonts, icons
from .art import ArtStore
from .marks import paint_medal
from .overlay_widgets import CONTROL_RADIUS, IconButton, begin, elided, focus_ring, ink, paint_panel, shade, text_width
from .preview import PreviewPlayer
from .status import format_duration

Qt = QtCore.Qt
Clip = dict[str, Any]

_JUMP = 5.0  # seconds per arrow key


class _Video(PreviewPlayer):
    _MIN_INTERVAL = 1 / 75  # every picture of a 60 frames per second clip: this one is meant to be watched


class _Screen(QtWidgets.QWidget):
    """The picture: a still until the first frame arrives. A click pauses and resumes."""

    clicked = QtCore.pyqtSignal()

    def __init__(self, art: ArtStore, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self._art = art
        self._clip: Clip | None = None
        self._frame: QtGui.QImage | None = None
        self.sign = ""  # an icon in the middle: "play" while paused, "replay" at the end
        self.words = ""  # shown instead of the picture when it can't be played
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        art.ready.connect(self._on_art)

    def show_clip(self, clip: Clip | None) -> None:
        self._clip, self._frame, self.sign, self.words = clip, None, "", ""
        self.update()

    def show_frame(self, image: QtGui.QImage) -> None:
        self._frame = image
        self.update()

    def set_sign(self, sign: str) -> None:
        if sign != self.sign:
            self.sign = sign
            self.update()

    def _on_art(self, clip_id: int) -> None:
        if self._frame is None and self._clip is not None and int(self._clip["id"]) == clip_id and self.isVisible():
            self.update()

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = begin(self)
        painter.fillRect(self.rect(), shade("bg_stage"))
        area = QtCore.QRectF(self.rect())
        if self._frame is not None:
            size = QtCore.QSizeF(self._frame.size()).scaled(area.size(), Qt.AspectRatioMode.KeepAspectRatio)
            spot = QtCore.QRectF(QtCore.QPointF(0, 0), size)
            spot.moveCenter(area.center())
            painter.drawImage(spot, self._frame)
        elif self._clip is not None:
            still = self._art.pixmap(self._clip, self.width(), self.height(), self.devicePixelRatioF(), radius=0)
            if still is not None:
                painter.setOpacity(0.35 if self.words else 1.0)
                painter.drawPixmap(0, 0, still)
                painter.setOpacity(1.0)
        if self.words:
            painter.setFont(fonts.text(15, 500))
            painter.setPen(shade("text_primary"))
            flags = Qt.AlignmentFlag.AlignCenter.value | Qt.TextFlag.TextWordWrap.value
            painter.drawText(self.rect().adjusted(32, 0, -32, 0), flags, self.words)
        elif self.sign:
            disc = QtCore.QRectF(0, 0, 68, 68)
            disc.moveCenter(area.center())
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(shade("bg_base", 215))
            painter.drawEllipse(disc)
            painter.drawPixmap(QtCore.QPointF(disc.left() + 18, disc.top() + 18), icons.pixmap(self.sign, ink("text_primary"), 32, 2.0))


class _Scrub(QtWidgets.QWidget):
    """Where in the clip we are. Drag it, or use the left and right arrow keys."""

    sought = QtCore.pyqtSignal(float)  # seconds

    def __init__(self, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self._at = 0.0
        self._length = 1.0
        self._dragging = False
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setAccessibleName("Position in the clip")

    def set_length(self, seconds: float) -> None:
        self._length = max(0.1, seconds)
        self._at = 0.0
        self.update()

    def set_position(self, seconds: float) -> None:
        if not self._dragging and abs(seconds - self._at) > 0.01:
            self._at = max(0.0, min(seconds, self._length))
            self.update()

    def position(self) -> float:
        return self._at

    def _seek(self, seconds: float) -> None:
        self._at = max(0.0, min(seconds, self._length))
        self.update()
        self.sought.emit(self._at)

    def _seconds_at(self, x: float) -> float:
        return (x - 7) / max(1.0, self.width() - 14.0) * self._length

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._seek(self._seconds_at(event.position().x()))

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if self._dragging:
            self._seek(self._seconds_at(event.position().x()))

    def mouseReleaseEvent(self, _event: QtGui.QMouseEvent) -> None:  # noqa: N802
        self._dragging = False

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:  # noqa: N802
        steps = {Qt.Key.Key_Left: -_JUMP, Qt.Key.Key_Right: _JUMP}
        if event.key() in steps:
            self._seek(self._at + steps[Qt.Key(event.key())])
        else:
            event.ignore()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = begin(self)
        lively = self.underMouse() or self._dragging or self.hasFocus()
        y, thick = self.height() / 2, 6.0 if lively else 4.0
        left, whole = 7.0, self.width() - 14.0
        done = whole * self._at / self._length
        painter.setPen(Qt.PenStyle.NoPen)
        for length, colour in ((whole, shade("text_primary", 60)), (done, shade("text_primary"))):
            painter.setBrush(colour)
            painter.drawRoundedRect(QtCore.QRectF(left, y - thick / 2, length, thick), thick / 2, thick / 2)
        knob = 7.0 if lively else 5.5
        painter.drawEllipse(QtCore.QPointF(left + done, y), knob, knob)
        if self.hasFocus():
            focus_ring(painter, QtCore.QRectF(self.rect()), CONTROL_RADIUS)


class ClipPlayer(QtWidgets.QWidget):
    closed = QtCore.pyqtSignal()
    open_requested = QtCore.pyqtSignal(dict)  # watch it in the main window
    list_toggled = QtCore.pyqtSignal(dict)
    step_requested = QtCore.pyqtSignal(int)  # -1 the clip before, +1 the one after
    progressed = QtCore.pyqtSignal(int, float)  # clip id, 0 to 1

    HEAD, FOOT = 48, 52

    def __init__(self, art: ArtStore, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self._clip: Clip | None = None
        self._video: _Video | None = None
        self._sound = True
        self._ended = False
        self._grip: QtCore.QPoint | None = None
        self.moved = False  # the player dragged it somewhere: leave it there
        self.game = ""  # the one in the overlay's title, which a clip's name doesn't have to repeat
        self.screen_ = _Screen(art, self)
        self.scrub = _Scrub(self)
        self.star = IconButton("star", "Add to Favorites", self)
        self.external = IconButton("external", "Open in Clipz", self)
        self.close_ = IconButton("x", "Close this clip", self)
        self.before = IconButton("previous", "Previous clip", self)
        self.toggle = IconButton("pause", "Pause", self, key="Space")
        self.after = IconButton("next", "Next clip", self)
        self.volume = IconButton("volume", "Mute", self)
        self.star.clicked.connect(lambda: self._clip is not None and self.list_toggled.emit(self._clip))
        self.external.clicked.connect(lambda: self._clip is not None and self.open_requested.emit(self._clip))
        self.close_.clicked.connect(self.closed)
        self.before.clicked.connect(lambda: self.step_requested.emit(-1))
        self.after.clicked.connect(lambda: self.step_requested.emit(1))
        self.toggle.clicked.connect(self.play_or_pause)
        self.volume.clicked.connect(self._toggle_sound)
        self.screen_.clicked.connect(self.play_or_pause)
        self.scrub.sought.connect(self._seek)
        self.hide()

    def buttons(self) -> list[IconButton]:
        return [self.before, self.toggle, self.after, self.volume, self.star, self.external, self.close_]

    # -------------------------------------------------------------- playing

    def clip(self) -> Clip | None:
        return self._clip

    def is_playing(self) -> bool:
        return self._video is not None and self._video.is_playing()

    def load(self, clip: Clip) -> None:
        """Get ready for a clip. `start` plays it, once the panel has its place."""
        self._clip = clip
        self._ended = False
        self.setAccessibleName(f"Playing {self._title(clip)}")
        self.screen_.show_clip(clip)
        self.scrub.set_length(float(clip.get("duration_sec") or 0.0))
        self.refresh(clip)

    def _title(self, clip: Clip) -> str:
        return catalog.title_of(clip, game_known=self.game == catalog.game_of(clip))

    def refresh(self, clip: Clip) -> None:
        """The library changed; the clip may be a favorite now."""
        self._clip = clip
        loved = bool(clip.get("favorite"))
        self.star.set_face("star_filled" if loved else "star", "Remove from Favorites" if loved else "Add to Favorites")
        self.update()

    def set_steps(self, before: bool, after: bool) -> None:
        self.before.setEnabled(before)
        self.after.setEnabled(after)

    def start(self, at: float = 0.0) -> None:
        if self._clip is None:
            return
        if self._video is None:
            self._video = _Video(self, max_size=None)
            self._video.frame.connect(self._on_frame)
            self._video.finished.connect(self._on_finished)
            self._video.position_changed.connect(self._on_position)
            self._video.playing_changed.connect(self._on_playing)
        path = str(self._clip.get("filepath") or "")
        if not QtCore.QFileInfo.exists(path):
            self.screen_.words = "This clip's file is no longer on your disk."
        elif not self._video.play(path, at, sound=self._sound):
            self.screen_.words = "Clips can't play here because Qt's multimedia part is missing. Open it in Clipz instead."
        self._ended = False
        self.screen_.set_sign("")
        self._sync_toggle(not self.screen_.words)
        self.screen_.update()

    def stop(self) -> None:
        """Close the file and forget the clip."""
        if self._video is not None:
            self._video.stop()
        self._clip = None
        self._ended = False
        self.moved = False
        self.screen_.show_clip(None)
        self.hide()

    def play_or_pause(self) -> None:
        if self._video is None or self._clip is None or self.screen_.words:
            return
        if self._ended:
            self.start()
        elif self._video.is_playing():
            self._video.pause()
        else:
            self._video.resume()

    def _seek(self, seconds: float) -> None:
        if self._video is None or self.screen_.words:
            return
        if self._ended:
            self.start(seconds)
        else:
            self._video.seek(seconds)
        self._tell(seconds)

    def _toggle_sound(self) -> None:
        self._sound = not self._sound
        if self._video is not None:
            self._video.set_sound(self._sound)
        self.volume.set_face("volume" if self._sound else "mute", "Mute" if self._sound else "Turn the sound on")

    def _on_frame(self, image: QtGui.QImage) -> None:
        if self._clip is not None:
            self.screen_.show_frame(image)

    def _on_position(self, seconds: float) -> None:
        if self._clip is not None and not self._ended:
            self.scrub.set_position(seconds)
            self._tell(seconds)

    def _on_playing(self, playing: bool) -> None:
        if self._clip is not None and not self._ended:
            self.screen_.set_sign("" if playing else "play")
            self._sync_toggle(playing)

    def _on_finished(self) -> None:
        if self._clip is None:
            return
        self._ended = True
        self.scrub.set_position(float(self._clip.get("duration_sec") or 0.0))
        self.screen_.set_sign("replay")
        self.toggle.set_face("replay", "Play again")
        self._tell(float(self._clip.get("duration_sec") or 0.0))

    def _sync_toggle(self, playing: bool) -> None:
        self.toggle.set_face("pause" if playing else "play", "Pause" if playing else "Play")

    def _tell(self, seconds: float) -> None:
        self.update(self._times_rect())
        if self._clip is not None:
            length = max(0.1, float(self._clip.get("duration_sec") or 0.1))
            self.progressed.emit(int(self._clip["id"]), max(0.0, min(seconds / length, 1.0)))

    # -------------------------------------------------------------- layout and painting

    @classmethod
    def size_for(cls, room: QtCore.QSize) -> QtCore.QSize:
        """The largest panel with a 16:9 picture that fits."""
        width = min(room.width(), (room.height() - cls.HEAD - cls.FOOT) * 16 / 9)
        width = max(360, int(width))
        return QtCore.QSize(width, round(width * 9 / 16) + cls.HEAD + cls.FOOT)

    def _times(self) -> str:
        length = float(self._clip.get("duration_sec") or 0.0) if self._clip else 0.0
        return f"{format_duration(int(self.scrub.position()))} / {format_duration(length)}"

    def _times_rect(self) -> QtCore.QRect:
        return QtCore.QRect(self.volume.x() - 106, self.height() - self.FOOT, 98, self.FOOT)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        width, height = self.width(), self.height()
        self.screen_.setGeometry(0, self.HEAD, width, height - self.HEAD - self.FOOT)
        top = (self.HEAD - self.close_.height()) // 2
        for place, button in enumerate((self.close_, self.external, self.star)):
            button.move(width - 8 - (place + 1) * 38 + 2, top)
        foot = height - self.FOOT + (self.FOOT - self.toggle.height()) // 2
        for place, button in enumerate((self.before, self.toggle, self.after)):
            button.move(8 + place * 38, foot)
        self.volume.move(width - 44, foot)
        left = 8 + 3 * 38 + 4
        self.scrub.setGeometry(left, height - self.FOOT + 14, max(40, self._times_rect().left() - left - 4), 24)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = begin(self)
        paint_panel(painter, QtCore.QRectF(self.rect()), alpha=252)
        clip = self._clip
        if clip is None:
            return
        x, middle = 18.0, self.HEAD / 2
        if paint_medal(painter, QtCore.QPointF(x + 11, middle), 22, clip):
            x += 31
        when = catalog.when(clip)
        when = when[:1].upper() + when[1:]
        small = fonts.text(13, 400, tabular=True)
        big = fonts.text(16, 700)
        room = self.star.x() - x - 24 - text_width(small, when)
        name = elided(big, self._title(clip), max(80.0, room))
        painter.setFont(big)
        painter.setPen(shade("text_primary"))
        painter.drawText(QtCore.QPointF(x, middle + 5.5), name)
        x += text_width(big, name) + 12
        painter.setFont(small)
        painter.setPen(shade("text_secondary"))
        painter.drawText(QtCore.QPointF(x, middle + 5), elided(small, when, self.star.x() - x - 10))
        flags = Qt.AlignmentFlag.AlignRight.value | Qt.AlignmentFlag.AlignVCenter.value
        painter.drawText(self._times_rect(), flags, self._times())

    # -------------------------------------------------------------- moving it out of the way

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() < self.HEAD:
            self._grip = event.position().toPoint()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        parent = self.parentWidget()
        if self._grip is None or parent is None:
            return
        goal = self.mapToParent(event.position().toPoint()) - self._grip
        x = max(0, min(goal.x(), parent.width() - self.width()))
        y = max(0, min(goal.y(), parent.height() - self.HEAD))
        self.moved = True
        self.move(x, y)

    def mouseReleaseEvent(self, _event: QtGui.QMouseEvent) -> None:  # noqa: N802
        self._grip = None
        self.unsetCursor()
