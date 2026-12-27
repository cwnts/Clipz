"""The editor's timeline, and the slim progress line that replaces it in full screen."""

from __future__ import annotations

from bisect import bisect_left
from typing import Any

from PyQt6 import QtCore, QtGui, QtWidgets

from ..catalog import Moment
from ..edit import MIN_PART, Edit
from ..film import STRIP_FRAMES
from ..theme import PALETTE
from . import fonts, icons
from .marks import paint_disc
from .status import format_duration

Qt = QtCore.Qt

_SIDE = 14.0  # room left and right, so that the first and the last handle can be grabbed
_RULER = 26.0
_FILM_TOP = 34.0
_FILM = 54.0
_WAVE = 34.0
_LANE_TOP = _FILM_TOP + _FILM + _WAVE + 8
_LANE = 24.0
_GRAB = 8.0
_SNAP = 7.0
_CLOSEST = 1.5  # seconds across the whole width at the strongest zoom
_CENTER = Qt.AlignmentFlag.AlignCenter.value
_LEFT = (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter).value


def clock(seconds: float) -> str:
    """"1:07.3": with tenths, because cuts are made to the frame."""
    minutes, rest = divmod(max(0.0, seconds), 60)
    return f"{int(minutes)}:{int(rest):02d}.{int(rest * 10) % 10}"


def paint_moment(painter: QtGui.QPainter, centre: QtCore.QPointF, diameter: float, moment: Moment) -> None:
    """A kill is a disc with its number, in the medal's colour from the third on. Any other play is a dot."""
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QtGui.QColor(PALETTE["bg_base"]))
    size = diameter if moment.count else diameter * 0.6
    painter.drawEllipse(centre, size / 2 + 2, size / 2 + 2)
    if moment.count:
        paint_disc(painter, centre, size, moment.tier or "text_primary", moment.count)
    else:
        painter.setBrush(QtGui.QColor(PALETTE["text_primary"]))
        painter.drawEllipse(centre, size / 2, size / 2)


class Timeline(QtWidgets.QWidget):
    """The whole clip from left to right. What is left out stays visible, only dark, and can be brought back."""

    seek_requested = QtCore.pyqtSignal(float)
    part_chosen = QtCore.pyqtSignal(int)
    caption_chosen = QtCore.pyqtSignal(int)
    caption_opened = QtCore.pyqtSignal(int)  # double-clicked, to change the text
    restore_requested = QtCore.pyqtSignal(float)
    grabbed = QtCore.pyqtSignal()  # something is about to be dragged: a good moment for the undo history
    changed = QtCore.pyqtSignal()  # it was dragged a little further
    dropped = QtCore.pyqtSignal()
    zoomed = QtCore.pyqtSignal()

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setAccessibleName("Timeline")
        self._edit: Edit | None = None
        self._film: QtGui.QPixmap | None = None
        self._waves: list[list[float]] = []
        self._moments: list[Moment] = []
        self._position = 0.0
        self._begin, self._span = 0.0, 0.0  # the stretch that is visible while zoomed in
        self._part = 0
        self._caption = -1
        self._pointer: QtCore.QPointF | None = None
        self._drag: tuple[str, int, float] | None = None  # what, which one, and how far from its edge it was grabbed
        self._pressed_at = QtCore.QPointF()
        self._cutting = False
        self._still = QtGui.QPixmap()  # everything except the playhead
        self._stale = True
        self._fit_height()

    # ------------------------------------------------------------------ what to show

    def load(self, edit: Edit, moments: list[Moment]) -> None:
        """Another clip."""
        self._edit, self._moments = edit, moments
        self._film, self._waves = None, []
        self._begin, self._span = 0.0, edit.duration
        self._part, self._caption, self._position = 0, -1, edit.parts[0].start
        self._drag = None
        self._fit_height()
        self._refresh()
        self.zoomed.emit()

    def set_edit(self, edit: Edit) -> None:
        """The same clip with another edit, for example after undoing a step."""
        if self._edit is None or abs(edit.duration - self._edit.duration) > 0.01:
            self._begin, self._span = 0.0, edit.duration
        self._edit = edit
        self._part = min(self._part, len(edit.parts) - 1)
        self._caption = min(self._caption, len(edit.captions) - 1)
        self._fit_height()
        self._refresh()

    def set_film(self, film: QtGui.QPixmap | None) -> None:
        self._film = film
        self._refresh()

    def set_waves(self, waves: list[list[float]]) -> None:
        self._waves = waves
        self._refresh()

    def set_cutting(self, on: bool) -> None:
        """While the clip is being cut, even an untouched one shows its handles."""
        if on != self._cutting:
            self._cutting = on
            self._refresh()

    def choose_part(self, index: int) -> None:
        self._part = index
        self._refresh()

    def choose_caption(self, index: int) -> None:
        self._caption = index
        self._refresh()

    def chosen_part(self) -> int:
        return self._part

    def set_position(self, seconds: float, *, follow: bool = False) -> None:
        if follow and self.is_zoomed() and not self._drag:
            if not self._begin <= seconds <= self._begin + self._span * 0.92:
                self._scroll_to(seconds - self._span * 0.08)
        before = self._x(self._position)
        self._position = seconds
        after = self._x(seconds)
        if abs(after - before) >= 0.4 or int(before) != int(after):
            for x in (before, after):
                self.update(QtCore.QRectF(x - 34, 0, 68, self.height()).toAlignedRect())

    def _refresh(self) -> None:
        self._stale = True
        self.update()

    def _fit_height(self) -> None:
        lane = _LANE + 8 if self._edit is not None and self._edit.captions else 0
        self.setFixedHeight(round(_LANE_TOP + lane))

    # ------------------------------------------------------------------ zooming

    def is_zoomed(self) -> bool:
        return self._edit is not None and self._span < self._edit.duration - 0.01

    def can_zoom_in(self) -> bool:
        return self._edit is not None and self._span > _CLOSEST + 0.01

    def zoom(self, factor: float, around: float | None = None) -> None:
        """Look closer (factor above 1) or see more, without moving the moment `around`."""
        if self._edit is None or self._edit.duration <= 0:
            return
        if around is None:
            inside = self._begin <= self._position <= self._begin + self._span
            around = self._position if inside else self._begin + self._span / 2
        share = (around - self._begin) / self._span if self._span else 0.0
        self._span = min(self._edit.duration, max(min(_CLOSEST, self._edit.duration), self._span / factor))
        self._scroll_to(around - share * self._span)
        self.zoomed.emit()

    def _scroll_to(self, begin: float) -> None:
        if self._edit is not None:
            self._begin = max(0.0, min(begin, self._edit.duration - self._span))
            self._refresh()

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:  # noqa: N802
        turn = event.angleDelta().y() or event.angleDelta().x()
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoom(1.0015**turn, self._time(event.position().x()))
        elif self.is_zoomed():
            pixels = event.pixelDelta().x() or event.pixelDelta().y() or turn / 2
            self._scroll_to(self._begin - pixels / max(1.0, self._track().width()) * self._span)
        else:
            event.ignore()

    def event(self, event: QtCore.QEvent) -> bool:
        if event.type() == QtCore.QEvent.Type.NativeGesture and isinstance(event, QtGui.QNativeGestureEvent):
            if event.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
                self.zoom(1.0 + event.value(), self._time(event.position().x()))
                return True
        return super().event(event)

    # ------------------------------------------------------------------ geometry

    def _track(self) -> QtCore.QRectF:
        return QtCore.QRectF(_SIDE, _FILM_TOP, max(1.0, self.width() - 2 * _SIDE), _FILM + _WAVE)

    def _x(self, seconds: float) -> float:
        track = self._track()
        return track.left() + (seconds - self._begin) / self._span * track.width() if self._span > 0 else track.left()

    def _time(self, x: float) -> float:
        track = self._track()
        duration = self._edit.duration if self._edit else 0.0
        return max(0.0, min(duration, self._begin + (x - track.left()) / track.width() * self._span))

    def _part_rect(self, index: int) -> QtCore.QRectF:
        assert self._edit is not None
        part, track = self._edit.parts[index], self._track()
        left, right = self._x(part.start), self._x(part.end)
        return QtCore.QRectF(left, track.top(), max(2.0, right - left), track.height())

    def _caption_rect(self, index: int) -> QtCore.QRectF:
        assert self._edit is not None
        caption = self._edit.captions[index]
        left, right = self._x(caption.start), self._x(caption.end)
        return QtCore.QRectF(left, _LANE_TOP, max(6.0, right - left), _LANE)

    # ------------------------------------------------------------------ painting

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = QtGui.QPainter(self)
        if self._edit is None or self._edit.duration <= 0:
            return
        ratio = self.devicePixelRatioF()
        wanted = self.size() * ratio
        if self._stale or self._still.size() != wanted:
            self._still = QtGui.QPixmap(wanted)
            self._still.setDevicePixelRatio(ratio)
            self._still.fill(Qt.GlobalColor.transparent)
            still = QtGui.QPainter(self._still)
            self._paint_still(still)
            still.end()
            self._stale = False
        painter.drawPixmap(0, 0, self._still)
        self._paint_playhead(painter)

    def _paint_still(self, painter: QtGui.QPainter) -> None:
        edit = self._edit
        assert edit is not None
        painter.setRenderHints(
            QtGui.QPainter.RenderHint.Antialiasing
            | QtGui.QPainter.RenderHint.SmoothPixmapTransform
            | QtGui.QPainter.RenderHint.TextAntialiasing
        )
        track = self._track()
        self._paint_ruler(painter)
        whole = QtCore.QRectF(self._x(0.0), track.top(), self._x(edit.duration) - self._x(0.0), track.height())
        painter.save()
        painter.setClipRect(track.adjusted(-_SIDE, 0, _SIDE, 0))

        painter.save()  # what is left out, as a dark memory of itself
        shape = QtGui.QPainterPath()
        shape.addRoundedRect(whole, 5, 5)
        painter.setClipPath(shape, Qt.ClipOperation.IntersectClip)
        painter.fillRect(whole, QtGui.QColor(PALETTE["bg_surface"]))
        painter.setOpacity(0.22)
        self._paint_footage(painter, whole, 0.0, edit.duration)
        painter.restore()

        for index, part in enumerate(edit.parts):
            rect = self._part_rect(index)
            if rect.right() < 0 or rect.left() > self.width():
                continue
            painter.save()
            shape = QtGui.QPainterPath()
            # A hairline between two parts that touch shows that there is a cut.
            shape.addRoundedRect(rect.adjusted(0.75, 0, -0.75, 0), 5, 5)
            painter.setClipPath(shape, Qt.ClipOperation.IntersectClip)
            painter.fillRect(rect, QtGui.QColor(PALETTE["bg_elevated"]))
            self._paint_footage(painter, rect, part.start, part.end)
            self._paint_tags(painter, rect, part)
            painter.restore()
        if self._cutting or len(edit.parts) > 1 or edit.gaps():
            self._paint_handles(painter, self._part_rect(min(self._part, len(edit.parts) - 1)))
        painter.restore()

        for moment in self._moments:
            x = self._x(moment.at)
            if -10 < x < self.width() + 10:
                left_out = edit.part_at(moment.at) is None
                painter.setOpacity(0.35 if left_out else 1.0)
                painter.fillRect(QtCore.QRectF(x - 0.5, track.top(), 1, track.height()), QtGui.QColor(255, 255, 255, 110))
                paint_moment(painter, QtCore.QPointF(x, track.top()), 17, moment)
        painter.setOpacity(1.0)
        self._paint_captions(painter)

    def _paint_ruler(self, painter: QtGui.QPainter) -> None:
        assert self._edit is not None
        width = self._track().width()
        steps = (0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800, 3600)
        step = next((each for each in steps if each / self._span * width >= 74), 3600)
        painter.setFont(fonts.text(12, 400, tabular=True))
        number = int(self._begin / step)
        while (at := number * step) <= min(self._edit.duration, self._begin + self._span) + 1e-6:
            x = self._x(at)
            if x >= _SIDE - 1:
                painter.setPen(QtGui.QColor(PALETTE["text_muted"]))
                text = clock(at) if step < 1 else format_duration(at)
                painter.drawText(QtCore.QRectF(x - 40, 2, 80, 16), _CENTER, text)
                painter.fillRect(QtCore.QRectF(x - 0.5, 20, 1, 4), QtGui.QColor(PALETTE["border_strong"]))
            number += 1

    def _paint_footage(self, painter: QtGui.QPainter, rect: QtCore.QRectF, start: float, end: float) -> None:
        """Pictures and sound between two moments. `rect` is where they are on the widget."""
        edit = self._edit
        assert edit is not None
        film_area = QtCore.QRectF(rect.left(), _FILM_TOP, rect.width(), _FILM)
        if self._film is not None and not self._film.isNull():
            tile_w = self._film.width() / STRIP_FRAMES
            shown_w = tile_w * _FILM / self._film.height()
            origin = self._x(0.0)
            number = int(max(0.0, max(rect.left(), 0.0) - origin) / shown_w)
            while (left := origin + number * shown_w) < min(rect.right(), self.width()):
                at = self._time_unbounded(left + shown_w / 2)
                frame = min(STRIP_FRAMES - 1, max(0, int(at / edit.duration * STRIP_FRAMES)))
                painter.drawPixmap(
                    QtCore.QRectF(left, film_area.top(), shown_w + 0.6, _FILM), self._film,
                    QtCore.QRectF(frame * tile_w, 0, tile_w, self._film.height()),
                )  # fmt: skip
                number += 1
        self._paint_waves(painter, QtCore.QRectF(rect.left(), _FILM_TOP + _FILM, rect.width(), _WAVE), start, end)

    def _time_unbounded(self, x: float) -> float:
        track = self._track()
        return self._begin + (x - track.left()) / track.width() * self._span

    def _paint_waves(self, painter: QtGui.QPainter, area: QtCore.QRectF, start: float, end: float) -> None:
        """The game's sound above the line and your voice below it, at the volume they will have."""
        edit = self._edit
        assert edit is not None
        painter.fillRect(area, QtGui.QColor(0, 0, 0, 90))
        if not self._waves:
            return
        two = len(self._waves) > 1
        line = area.top() + (20 if two else area.height() / 2)
        first, last = max(0, int(area.left())), min(self.width(), int(area.right()) + 1)
        for track, wave in enumerate(self._waves[:2]):
            room = (line - area.top() - 2) if track == 0 else (area.bottom() - line - 2)
            loud = min(1.6, edit.volume(track))
            shape = QtGui.QPolygonF([QtCore.QPointF(first, line)])
            per_second = len(wave) / edit.duration
            for x in range(first, last, 2):
                low = int(self._time_unbounded(x) * per_second)
                high = max(low + 1, int(self._time_unbounded(x + 2) * per_second))
                if low >= len(wave) or high <= 0:
                    continue
                peak = min(1.0, max(wave[max(0, low) : high], default=0.0) ** 0.75 * loud)
                shape.append(QtCore.QPointF(x, line - peak * room if track == 0 else line + peak * room))
            shape.append(QtCore.QPointF(last, line))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor(PALETTE["text_muted"] if track == 0 else PALETTE["text_primary"]))
            painter.drawPolygon(shape)
            if not two:
                mirrored = QtGui.QTransform(1, 0, 0, -1, 0, 2 * line).map(shape)
                painter.drawPolygon(mirrored)

    def _paint_tags(self, painter: QtGui.QPainter, rect: QtCore.QRectF, part: Any) -> None:
        """What is special about a part: its speed and whether it is zoomed in."""
        words = []
        if part.speed != 1.0:
            words.append(f"{part.speed:g}×")
        if part.zoom > 1.005:
            words.append(f"zoom {part.zoom:.1f}")
        text = ", ".join(words)
        if not text:
            return
        font = fonts.text(12, 700)
        wide = QtGui.QFontMetrics(font).horizontalAdvance(text) + 12
        if rect.width() < wide + 26:
            return
        label = QtCore.QRectF(rect.left() + 15, rect.top() + _FILM - 23, wide, 18)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QColor(0, 0, 0, 190))
        painter.drawRoundedRect(label, 4, 4)
        painter.setPen(QtGui.QColor("#ffffff"))
        painter.setFont(font)
        painter.drawText(label, _CENTER, text)

    def _paint_handles(self, painter: QtGui.QPainter, rect: QtCore.QRectF) -> None:
        white = QtGui.QColor("#ffffff")
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QtGui.QPen(white, 2))
        painter.drawRoundedRect(rect.adjusted(0.5, 1, -0.5, -1), 5, 5)
        for left in (rect.left() - 0.5, rect.right() - 9.5):
            handle = QtCore.QRectF(left, rect.top(), 10, rect.height())
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(white)
            painter.drawRoundedRect(handle, 4, 4)
            painter.fillRect(QtCore.QRectF(handle.center().x() - 1, handle.center().y() - 9, 2, 18), QtGui.QColor("#8b909a"))

    def _paint_captions(self, painter: QtGui.QPainter) -> None:
        assert self._edit is not None
        painter.setFont(fonts.text(12.5, 500))
        for index, caption in enumerate(self._edit.captions):
            rect = self._caption_rect(index)
            chosen = index == self._caption
            painter.setPen(QtGui.QPen(QtGui.QColor("#ffffff"), 2) if chosen else Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor(PALETTE["control_hover" if chosen else "control"]))
            painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 5, 5)
            if rect.width() > 34:
                painter.drawPixmap(QtCore.QPointF(rect.left() + 8, rect.top() + 5), icons.pixmap("text", PALETTE["text_secondary"], 14))
                painter.setPen(QtGui.QColor(PALETTE["text_primary" if caption.text.strip() else "text_muted"]))
                room = rect.adjusted(27, 0, -8, 0)
                words = " ".join(caption.text.split()) or "Empty text"
                painter.drawText(room, _LEFT, painter.fontMetrics().elidedText(words, Qt.TextElideMode.ElideRight, int(room.width())))

    def _paint_playhead(self, painter: QtGui.QPainter) -> None:
        if self._pointer is not None and self._drag is None and self._pointer.y() < _LANE_TOP:
            x = self._pointer.x()
            if _SIDE <= x <= self.width() - _SIDE:
                painter.fillRect(QtCore.QRectF(x - 0.5, _FILM_TOP, 1, _FILM + _WAVE), QtGui.QColor(255, 255, 255, 90))
        x = self._x(self._position)
        if not _SIDE - 2 <= x <= self.width() - _SIDE + 2:
            return
        painter.setRenderHints(QtGui.QPainter.RenderHint.Antialiasing | QtGui.QPainter.RenderHint.TextAntialiasing)
        painter.fillRect(QtCore.QRectF(x - 2, 20, 4, _LANE_TOP - 24), QtGui.QColor(0, 0, 0, 150))
        painter.fillRect(QtCore.QRectF(x - 1, 20, 2, _LANE_TOP - 24), QtGui.QColor("#ffffff"))
        head = QtCore.QRectF(0, 1, 54, 19)
        head.moveCenter(QtCore.QPointF(min(max(x, 27.0), self.width() - 27.0), head.center().y()))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QColor("#ffffff"))
        painter.drawRoundedRect(head, 5, 5)
        painter.setPen(QtGui.QColor(PALETTE["bg_base"]))
        painter.setFont(fonts.text(12.5, 700, tabular=True))
        painter.drawText(head, _CENTER, clock(self._position))

    # ------------------------------------------------------------------ pointing and dragging

    def _hit(self, spot: QtCore.QPointF) -> tuple[str, int]:
        """What is under the pointer: ("start"|"end"|"part"|"moment"|"text"|"text_start"|"text_end", n) or ("", -1)."""
        edit = self._edit
        if edit is None:
            return "", -1
        x, y = spot.x(), spot.y()
        if y >= _LANE_TOP - 2:
            for index in reversed(range(len(edit.captions))):
                rect = self._caption_rect(index)
                if rect.left() - 4 <= x <= rect.right() + 4:
                    if abs(x - rect.left()) <= _GRAB and rect.width() > 24:
                        return "text_start", index
                    if abs(x - rect.right()) <= _GRAB:
                        return "text_end", index
                    return "text", index
            return "", -1
        for index, moment in enumerate(self._moments):
            if abs(x - self._x(moment.at)) <= 9 and abs(y - _FILM_TOP) <= 10:
                return "moment", index
        if y >= _FILM_TOP - 2:
            near: list[tuple[float, str, int]] = []
            for index in range(len(edit.parts)):
                rect = self._part_rect(index)
                # Reach further into the part than out of it, so that two parts that touch can be told apart.
                if -_GRAB <= x - rect.left() <= _GRAB + 3:
                    near.append((abs(x - rect.left() - 3), "start", index))
                if -_GRAB <= rect.right() - x <= _GRAB + 3:
                    near.append((abs(rect.right() - x - 3), "end", index))
            if near:
                _far, what, index = min(near, key=lambda each: (each[2] != self._part, each[0]))
                return what, index
            here = edit.part_at(self._time(x))
            if here is not None:
                return "part", here
        return "", -1

    def _snap(self, at: float, *, to_parts: bool = False) -> float:
        """The playhead, the plays and the ends of the clip attract what is being dragged."""
        edit = self._edit
        assert edit is not None
        spots = [self._position, 0.0, edit.duration, *(moment.at for moment in self._moments)]
        if to_parts:
            spots += [edge for part in edit.parts for edge in (part.start, part.end)]
        near = min(spots, key=lambda each: abs(self._x(each) - self._x(at)))
        return near if abs(self._x(near) - self._x(at)) <= _SNAP else at

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton or self._edit is None:
            return
        what, index = self._hit(event.position())
        self._pressed_at = event.position()
        at = self._time(event.position().x())
        if what in ("start", "end"):
            part = self._edit.parts[index]
            self._part = index
            self._drag = (what, index, at - (part.start if what == "start" else part.end))
            self.part_chosen.emit(index)
            self.grabbed.emit()
        elif what.startswith("text"):
            caption = self._edit.captions[index]
            self._caption = index
            self._drag = (what, index, at - (caption.end if what == "text_end" else caption.start))
            self.caption_chosen.emit(index)
            self.grabbed.emit()
        elif what == "moment":
            self._drag = ("moment", index, 0.0)
            self.seek_requested.emit(max(0.0, self._moments[index].at - 1.0))  # early enough to see it happen
        else:
            self._drag = ("seek", index, 0.0)
            self.seek_requested.emit(at)
        self._refresh()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        self._pointer = event.position()
        if self._drag is None or self._edit is None:
            self._show_hint(event.position())
            self.update()
            return
        what, index, offset = self._drag
        at = self._time(event.position().x()) - offset
        if what == "seek":
            self.seek_requested.emit(self._time(event.position().x()))
            return
        if what == "moment":
            return
        edit = self._edit
        if what in ("start", "end"):
            moved = edit.move_edge(index, what, self._snap(at))
            self.seek_requested.emit(moved if what == "start" else moved - 0.02)  # show the last picture that stays
        else:
            caption = edit.captions[index]
            if what == "text_start":
                caption.start = min(self._snap(at, to_parts=True), caption.end - MIN_PART * 2)
            elif what == "text_end":
                caption.end = max(self._snap(at, to_parts=True), caption.start + MIN_PART * 2)
            else:
                length = caption.end - caption.start
                begin, finish = self._snap(at, to_parts=True), self._snap(at + length, to_parts=True)
                if begin == at and finish != at + length:
                    begin = finish - length
                caption.start = max(0.0, min(begin, edit.duration - length))
                caption.end = caption.start + length
        self.changed.emit()
        self._refresh()

    def _show_hint(self, spot: QtCore.QPointF) -> None:
        what, index = self._hit(spot)
        shapes = {"start": Qt.CursorShape.SizeHorCursor, "end": Qt.CursorShape.SizeHorCursor, "text_start": Qt.CursorShape.SizeHorCursor,
                  "text_end": Qt.CursorShape.SizeHorCursor, "text": Qt.CursorShape.OpenHandCursor}  # fmt: skip
        self.setCursor(shapes.get(what, Qt.CursorShape.PointingHandCursor))
        hint = ""
        if what == "moment":
            hint = f"{self._moments[index].title} at {clock(self._moments[index].at)}"
        elif not what and self._edit is not None and _FILM_TOP <= spot.y() < _LANE_TOP - 2:
            hint = "Left out. Double-click to bring it back."
        self.setToolTip(hint)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton or self._drag is None:
            return
        what, index, _offset = self._drag
        self._drag = None
        clicked = QtCore.QLineF(self._pressed_at, event.position()).length() < 4
        if what == "seek" and clicked and index >= 0:
            self._part = index
            self.part_chosen.emit(index)
        elif what not in ("seek", "moment"):
            self.dropped.emit()
        self._refresh()

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton or self._edit is None:
            return
        what, index = self._hit(event.position())
        if what.startswith("text"):
            self.caption_opened.emit(index)
        elif not what and _FILM_TOP <= event.position().y() < _LANE_TOP - 2:
            self.restore_requested.emit(self._time(event.position().x()))
        elif event.position().y() < _FILM_TOP - 10 and self.is_zoomed():
            self.zoom(0.0001)
        else:
            self.mousePressEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:  # noqa: N802
        self._pointer = None
        self.update()
        super().leaveEvent(event)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._stale = True


class SeekBar(QtWidgets.QWidget):
    """The progress line in full screen. Click or drag anywhere on it to seek."""

    seek_requested = QtCore.pyqtSignal(float)

    _SIDE = 8.0

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(26)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("Progress")
        self._edit: Edit | None = None
        self._moments: list[Moment] = []
        self._position = 0.0
        self._pointer = -1.0
        self._drag = False

    def load(self, edit: Edit, moments: list[Moment]) -> None:
        self._edit, self._moments = edit, moments
        self.update()

    def set_edit(self, edit: Edit) -> None:
        self._edit = edit
        self.update()

    def set_position(self, seconds: float) -> None:
        if not self._drag:
            self._position = seconds
            self.update()

    def _x(self, seconds: float) -> float:
        duration = self._edit.duration if self._edit else 0.0
        return self._SIDE + (seconds / duration if duration > 0 else 0.0) * (self.width() - 2 * self._SIDE)

    def _time(self, x: float) -> float:
        duration = self._edit.duration if self._edit else 0.0
        return max(0.0, min(1.0, (x - self._SIDE) / max(1.0, self.width() - 2 * self._SIDE))) * duration

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        if self._edit is None:
            return
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        lively = self.underMouse() or self._drag
        thick = 6.0 if lively else 4.0
        middle = self.height() / 2
        painter.fillRect(QtCore.QRectF(self._x(0), middle - 1, self._x(self._edit.duration) - self._x(0), 2), QtGui.QColor("#4a4d55"))
        for part in self._edit.parts:
            left, right = self._x(part.start), self._x(part.end)
            painter.setBrush(QtGui.QColor("#6a6e78"))
            painter.drawRoundedRect(QtCore.QRectF(left, middle - thick / 2, right - left, thick), 2, 2)
            done = min(right, self._x(self._position))
            if done > left:
                painter.setBrush(QtGui.QColor("#ffffff"))
                painter.drawRoundedRect(QtCore.QRectF(left, middle - thick / 2, done - left, thick), 2, 2)
        for moment in self._moments:
            painter.setBrush(QtGui.QColor(PALETTE["bg_base"]))
            painter.drawEllipse(QtCore.QPointF(self._x(moment.at), middle), 5, 5)
            painter.setBrush(QtGui.QColor(PALETTE[moment.tier or "text_primary"]))
            painter.drawEllipse(QtCore.QPointF(self._x(moment.at), middle), 3.2, 3.2)
        painter.setBrush(QtGui.QColor("#ffffff"))
        painter.drawEllipse(QtCore.QPointF(self._x(self._position), middle), 8.0 if lively else 6.0, 8.0 if lively else 6.0)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._edit is not None:
            self._drag = True
            self._move(event.position().x())

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        self._pointer = event.position().x()
        self.setToolTip(format_duration(self._time(self._pointer)))
        if self._drag:
            self._move(self._pointer)
        self.update()

    def mouseReleaseEvent(self, _event: QtGui.QMouseEvent) -> None:  # noqa: N802
        self._drag = False
        self.update()

    def _move(self, x: float) -> None:
        self._position = self._time(x)
        self.seek_requested.emit(self._position)
        self.update()


def nearest_moment(moments: list[Moment], at: float, direction: int) -> Moment | None:
    """The next play after `at`, or the one before it."""
    times = [moment.at for moment in moments]
    index = bisect_left(times, at + 0.05) if direction > 0 else bisect_left(times, at - 0.05) - 1
    return moments[index] if 0 <= index < len(moments) else None
