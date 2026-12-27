"""Shows Clipz a play: in one of their own clips the player draws a box around what the game shows for it."""

from __future__ import annotations

import itertools
import math
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, NamedTuple

from PyQt6 import QtCore, QtGui, QtWidgets

from .. import catalog
from ..catalog import Moment
from ..edit import Edit
from ..games_live import Cue
from ..theme import PALETTE
from . import fonts, icons
from .canvas import frame_image
from .cards import GlidingScrollArea
from .media import QVideoSink
from .playback import Playback
from .status import format_duration
from .timeline import SeekBar, clock
from .widgets import Slider, quiet_focus, repolish

Qt = QtCore.Qt

_COLUMN = 300  # what stands beside the stage
_INSIDE = 20  # margin left and right of it
_CLOSEST = 8.0  # how far the stage zooms in
_LEAST = 4  # pixels of the clip; a smaller box could hardly be caught again
_REACH = 13.0  # how far outside of the box its grips can be caught
_MANY = 12  # with more finds than this it is not only the player's own plays
_SETTLE = 0.15  # seconds until something that has just appeared can really be seen
_ARROWS = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0), Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1)}
_CURSORS = {
    "move": Qt.CursorShape.SizeAllCursor,
    "left": Qt.CursorShape.SizeHorCursor, "right": Qt.CursorShape.SizeHorCursor,
    "top": Qt.CursorShape.SizeVerCursor, "bottom": Qt.CursorShape.SizeVerCursor,
    "top left": Qt.CursorShape.SizeFDiagCursor, "bottom right": Qt.CursorShape.SizeFDiagCursor,
    "top right": Qt.CursorShape.SizeBDiagCursor, "bottom left": Qt.CursorShape.SizeBDiagCursor,
}  # fmt: skip
_CENTER = Qt.AlignmentFlag.AlignCenter.value

Area = tuple[float, float, float, float]


# ------------------------------------------------------------------ the picture and the box


class Box(NamedTuple):
    """In whole pixels of the clip. Right and bottom are the first ones outside."""

    left: int
    top: int
    right: int
    bottom: int


def _span(anchor: int, end: float, whole: int) -> tuple[int, int]:
    """From the edge that stays to the one that is dragged, whichever comes first."""
    reached = min(whole, max(0, round(end)))
    if abs(reached - anchor) < _LEAST:
        forward = anchor < _LEAST or (reached >= anchor and anchor + _LEAST <= whole)
        reached = anchor + (_LEAST if forward else -_LEAST)
    return min(anchor, reached), max(anchor, reached)


class Stage(QtWidgets.QWidget):
    """The clip's picture, on which the player draws the box. Kill icons are small, so it can be zoomed."""

    grabbed = QtCore.pyqtSignal()  # the box is about to change, so the picture has to stand still
    box_changed = QtCore.pyqtSignal()

    # Qt may already ask for these while the widget is being made.
    _frame: Any = None  # the latest one, until its picture is needed
    _image = QtGui.QImage()
    _blank = True  # there is no picture to show, but maybe a reason
    _reason = ""
    _box: Box | None = None
    _zoom = 1.0
    _centre = QtCore.QPointF(0.5, 0.5)  # the middle of the view, in shares of the picture
    # While a button is down: what it holds, where it was pressed on the widget and in the clip, and the box before.
    _held: tuple[str, QtCore.QPointF, QtCore.QPointF, Box | None] | None = None
    _panned: tuple[QtCore.QPointF, QtCore.QPointF] | None = None  # the same for moving the view: where, and the centre before
    _ring = False

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)  # the right button moves the picture
        self.setMinimumSize(320, 180)
        self.setAccessibleName("Picture of the clip")
        self.setAccessibleDescription(
            "Draw a box with the mouse, or press an arrow key to get one. The arrow keys move it, with Shift they change its size, "
            "with Control they take larger steps. Plus and minus zoom."
        )

    # -------------------------------------------------------------- what to show

    def set_frame(self, frame: Any) -> None:
        self._frame = type(frame)(frame)  # a copy, because PyQt only lends the frame to whoever hears the signal
        self._blank = False
        self.update()

    def clear(self, reason: str = "") -> None:
        self._frame, self._blank, self._reason, self._held = None, True, reason, None
        self.unsetCursor()
        self.update()

    def picture(self) -> QtGui.QImage:
        """Frames are only turned into pictures here, so that a slow computer skips some instead of falling behind."""
        if self._frame is not None:
            image, self._frame = frame_image(self._frame), None
            if not image.isNull():
                area = self.area() if image.size() != self._image.size() else None
                self._image = image
                if area is not None:  # another clip with another size: the box stays at the same place of the screen
                    across, down = image.width(), image.height()
                    left, right = _span(round(area[0] * across), (area[0] + area[2]) * across, across)
                    top, bottom = _span(round(area[1] * down), (area[1] + area[3]) * down, down)
                    self._box = Box(left, top, right, bottom)
        return self._image

    def _ready(self) -> bool:
        return not self._blank and not self.picture().isNull()

    def is_changing(self) -> bool:
        """The box is being drawn or adjusted. A click alone changes nothing."""
        return self._held is not None and self._held[3] != self._box

    def box(self) -> Box | None:
        return self._box

    def area(self) -> Area | None:
        """The box as x, y, width and height, in shares of the picture."""
        image = self.picture()
        if self._box is None or image.isNull():
            return None
        left, top, right, bottom = self._box
        across, down = image.width(), image.height()
        return left / across, top / down, (right - left) / across, (bottom - top) / down

    def cut_out(self) -> QtGui.QImage:
        if self._box is None or not self._ready():
            return QtGui.QImage()
        left, top, right, bottom = self._box
        return self.picture().copy(left, top, right - left, bottom - top)

    def show_ring(self) -> None:
        self._ring = True
        self.update()

    def set_box(self, box: Box | None) -> None:
        if box != self._box:
            self._box = box
            self.box_changed.emit()
            self.update()

    # -------------------------------------------------------------- geometry

    def _size(self) -> QtCore.QSizeF:
        image = self.picture()
        width, height = image.width() or 16, image.height() or 9
        scale = min(self.width() / width, self.height() / height) * self._zoom
        return QtCore.QSizeF(width * scale, height * scale)

    def frame_rect(self) -> QtCore.QRectF:
        """Where the picture lies on this widget, in whole pixels to keep it sharp. Zoomed in, much of it is outside."""
        size = self._size()
        x, y = self.width() / 2 - self._centre.x() * size.width(), self.height() / 2 - self._centre.y() * size.height()
        return QtCore.QRectF(round(x), round(y), round(size.width()), round(size.height()))

    def zoom(self, factor: float, around: QtCore.QPointF | None = None) -> None:
        """Come closer or step back, while the place under `around` stays where it is."""
        middle = QtCore.QRectF(self.rect()).center()
        away, before = (around if around is not None else middle) - middle, self._size()
        self._zoom = min(_CLOSEST, max(1.0, self._zoom * factor))
        after = self._size()
        self._look_at(
            self._centre.x() + away.x() / before.width() - away.x() / after.width(),
            self._centre.y() + away.y() / before.height() - away.y() / after.height(),
        )

    def _look_at(self, x: float, y: float) -> None:
        # As much black may show beside the picture as when it is fitted, but not more. With less, something at its edge
        # could not stay under the pointer, and that is where games show their kills.
        least = 0.5 / self._zoom
        self._centre = QtCore.QPointF(min(1.0 - least, max(least, x)), min(1.0 - least, max(least, y)))
        self.update()

    def pixel(self, spot: QtCore.QPointF) -> QtCore.QPointF:
        """The same place in pixels of the clip."""
        frame, image = self.frame_rect(), self.picture()
        return QtCore.QPointF(
            (spot.x() - frame.x()) * image.width() / frame.width(), (spot.y() - frame.y()) * image.height() / frame.height()
        )

    def on_screen(self, box: Box) -> QtCore.QRect:
        """The same box in pixels of this widget."""
        frame, image = self.frame_rect(), self.picture()
        across, down = frame.width() / image.width(), frame.height() / image.height()
        left, right = (round(frame.x() + x * across) for x in (box.left, box.right))
        top, bottom = (round(frame.y() + y * down) for y in (box.top, box.bottom))
        return QtCore.QRect(left, top, max(1, right - left), max(1, bottom - top))

    # -------------------------------------------------------------- painting

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), QtGui.QColor(PALETTE["bg_stage"]))
        if not self._ready():
            painter.setFont(fonts.text(15, 500))
            painter.setPen(QtGui.QColor(PALETTE["text_secondary"]))
            painter.drawText(self.rect().adjusted(40, 40, -40, -40), _CENTER | Qt.TextFlag.TextWordWrap.value, self._reason)
        else:
            self._paint_picture(painter)
            if self._box is not None:
                self._paint_box(painter, self.on_screen(self._box))
        if self._ring and self.hasFocus():
            painter.setPen(QtGui.QPen(QtGui.QColor("#ffffff"), 2))
            painter.drawRect(self.rect().adjusted(1, 1, -1, -1))

    def _paint_picture(self, painter: QtGui.QPainter) -> None:
        image, frame, ratio = self.picture(), self.frame_rect(), self.devicePixelRatioF()
        size = QtCore.QSizeF(frame.width() * ratio, frame.height() * ratio).toSize()
        if size.width() < 0.75 * image.width():
            # A painter leaves pixels out when it makes a picture this much smaller, and then small letters fall apart.
            small = image.scaled(size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            small.setDevicePixelRatio(ratio)
            painter.drawImage(frame.topLeft(), small)
            return
        # From twice the size on the pixels are shown as they are, because the box is drawn along them.
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, size.width() < 2 * image.width())
        painter.drawImage(frame, image)

    def _paint_box(self, painter: QtGui.QPainter, box: QtCore.QRect) -> None:
        painter.save()
        painter.setClipRegion(QtGui.QRegion(self.rect()).subtracted(QtGui.QRegion(box)))
        painter.fillRect(self.rect(), QtGui.QColor(0, 0, 0, 90))
        painter.restore()
        line = box.adjusted(-2, -2, 1, 1)  # with its halo it lies around the pixels of the box, not on them
        for colour, thick in ((QtGui.QColor(0, 0, 0, 140), 3), (QtGui.QColor("#ffffff"), 1)):
            painter.setPen(QtGui.QPen(colour, thick, Qt.PenStyle.SolidLine, Qt.PenCapStyle.SquareCap, Qt.PenJoinStyle.MiterJoin))
            painter.drawRect(line)
        if self._held is None:
            self._paint_grips(painter, QtCore.QRectF(box).adjusted(-4.5, -4.5, 4.5, 4.5))

    @staticmethod
    def _paint_grips(painter: QtGui.QPainter, around: QtCore.QRectF) -> None:
        """Four corners and four bars, outside of the box, so that they never cover what is in it."""
        wide, high = min(12.0, around.width() / 4), min(12.0, around.height() / 4)
        grips = QtGui.QPainterPath()
        for x, inwards in ((around.left(), wide), (around.right(), -wide)):
            for y, down in ((around.top(), high), (around.bottom(), -high)):
                grips.moveTo(x + inwards, y)
                grips.lineTo(x, y)
                grips.lineTo(x, y + down)
            grips.moveTo(x, around.center().y() - high / 2)
            grips.lineTo(x, around.center().y() + high / 2)
        for y in (around.top(), around.bottom()):
            grips.moveTo(around.center().x() - wide / 2, y)
            grips.lineTo(around.center().x() + wide / 2, y)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        for colour, thick in ((QtGui.QColor(0, 0, 0, 140), 5), (QtGui.QColor("#ffffff"), 3)):
            painter.strokePath(grips, QtGui.QPen(colour, thick, Qt.PenStyle.SolidLine, Qt.PenCapStyle.SquareCap, Qt.PenJoinStyle.MiterJoin))

    # -------------------------------------------------------------- the mouse

    def _hit(self, spot: QtCore.QPointF) -> str:
        """What a click there would take hold of: "top left" and so on, "move", or "" for a new box."""
        if self._box is None:
            return ""
        box = QtCore.QRectF(self.on_screen(self._box))
        if not box.adjusted(-_REACH, -_REACH, _REACH, _REACH).contains(spot):
            return ""

        def side(at: float, low: float, high: float, deep: float, names: tuple[str, str]) -> str:
            deep = min(deep, (high - low) / 4)  # the middle of a small box still moves it
            return names[0] if at < low + deep else names[1] if at > high - deep else ""

        across, along = ("left", "right"), ("top", "bottom")
        beside = side(spot.x(), box.left(), box.right(), 4, across)
        above = side(spot.y(), box.top(), box.bottom(), 12 if beside else 4, along)
        if above:
            beside = side(spot.x(), box.left(), box.right(), 12, across)  # the corners reach as far as they are drawn
        return f"{above} {beside}".strip() or "move"

    def _show_cursor(self, spot: QtCore.QPointF) -> None:
        self.setCursor(_CURSORS.get(self._hit(spot), Qt.CursorShape.CrossCursor))

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if not self._ready() or self._held is not None or self._panned is not None:
            return
        self._ring = False
        spot = event.position()
        if event.button() == Qt.MouseButton.LeftButton:
            self._held = (self._hit(spot), spot, self.pixel(spot), self._box)
            self.grabbed.emit()
            self.update()
        elif event.button() in (Qt.MouseButton.MiddleButton, Qt.MouseButton.RightButton) and self._zoom > 1.0:
            self._panned = (spot, QtCore.QPointF(self._centre))
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        spot = event.position()
        if self._panned is not None:
            start, centre = self._panned
            size = self._size()
            self._look_at(centre.x() - (spot.x() - start.x()) / size.width(), centre.y() - (spot.y() - start.y()) / size.height())
        elif self._held is not None:
            self._drag(spot)
        elif self._ready():
            self._show_cursor(spot)

    def _drag(self, spot: QtCore.QPointF) -> None:
        assert self._held is not None
        what, pressed, start, before = self._held
        now, image = self.pixel(spot), self.picture()
        across, down = image.width(), image.height()
        if not what or before is None:
            if self._box is before and QtCore.QLineF(pressed, spot).length() < 4:
                return  # a click that shook a little must not replace the box
            corner = (min(across, max(0, round(start.x()))), min(down, max(0, round(start.y()))))
            left, right = _span(corner[0], now.x(), across)
            top, bottom = _span(corner[1], now.y(), down)
            self.set_box(Box(left, top, right, bottom))
            return
        dx, dy = now.x() - start.x(), now.y() - start.y()
        if what == "move":
            self.set_box(self._moved(before, round(dx), round(dy)))
            return
        left, top, right, bottom = before
        if "left" in what:
            left, right = _span(right, left + dx, across)
        elif "right" in what:
            left, right = _span(left, right + dx, across)
        if "top" in what:
            top, bottom = _span(bottom, top + dy, down)
        elif "bottom" in what:
            top, bottom = _span(top, bottom + dy, down)
        self.set_box(Box(left, top, right, bottom))

    def _moved(self, box: Box, dx: int, dy: int) -> Box:
        image = self.picture()
        dx = min(image.width() - box.right, max(-box.left, dx))
        dy = min(image.height() - box.bottom, max(-box.top, dy))
        return Box(box.left + dx, box.top + dy, box.right + dx, box.bottom + dy)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._held = None
        else:
            self._panned = None
        if self._ready() and self._held is None and self._panned is None:
            self._show_cursor(event.position())
        self.update()

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:  # noqa: N802
        if self._ready():
            self.zoom(1.0018 ** event.angleDelta().y(), event.position())
        event.accept()

    # -------------------------------------------------------------- the keyboard

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:  # noqa: N802
        key = event.key()
        if not self._ready():
            super().keyPressEvent(event)
        elif key == Qt.Key.Key_Escape and self._held is not None:  # leave the box as it was, not the whole dialog
            before, self._held = self._held[3], None
            self.set_box(before)
        elif key in _ARROWS:
            many = 10 if event.modifiers() & Qt.KeyboardModifier.ControlModifier else 1
            self._nudge(_ARROWS[key][0] * many, _ARROWS[key][1] * many, size=bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
        elif key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal, Qt.Key.Key_Minus):
            spot = QtCore.QRectF(self.on_screen(self._box)).center() if self._box is not None else None
            self.zoom(0.8 if key == Qt.Key.Key_Minus else 1.25, spot)
        elif key == Qt.Key.Key_0:
            self.zoom(0.0)
        else:
            super().keyPressEvent(event)

    def _nudge(self, dx: int, dy: int, *, size: bool) -> None:
        image, box = self.picture(), self._box
        self.grabbed.emit()
        if box is None:  # without a mouse this is how a box begins: in the middle of what is visible
            seen = QtCore.QRectF(self.rect()).intersected(self.frame_rect())
            away = QtCore.QPointF(seen.width() / 8, seen.height() / 8)
            first, last = self.pixel(seen.center() - away), self.pixel(seen.center() + away)
            left, right = _span(round(first.x()), last.x(), image.width())
            top, bottom = _span(round(first.y()), last.y(), image.height())
            self.set_box(Box(left, top, right, bottom))
        elif size:
            right = min(image.width(), max(box.left + _LEAST, box.right + dx))
            self.set_box(box._replace(right=right, bottom=min(image.height(), max(box.top + _LEAST, box.bottom + dy))))
        else:
            self.set_box(self._moved(box, dx, dy))
        area = self.area()
        if area is not None and self._box is not None and not self.rect().contains(self.on_screen(self._box).center()):
            self._look_at(area[0] + area[2] / 2, area[1] + area[3] / 2)

    def focusInEvent(self, event: QtGui.QFocusEvent) -> None:  # noqa: N802
        # A dialog that opens says that this is because of the Tab key, but then the focus is not really here yet.
        self._ring |= self.hasFocus() and event.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason)
        super().focusInEvent(event)

    def focusOutEvent(self, event: QtGui.QFocusEvent) -> None:  # noqa: N802
        self._ring &= event.reason() in (Qt.FocusReason.ActiveWindowFocusReason, Qt.FocusReason.PopupFocusReason)  # it comes back
        super().focusOutEvent(event)


class _Eye(QVideoSink or QtCore.QObject):  # type: ignore[misc]
    """Takes the pictures from a Playback, which asks whatever shows its video for a sink."""

    def videoSink(self) -> Any:  # noqa: N802
        return self


# ------------------------------------------------------------------ what is around it


class _SeekLine(SeekBar):
    """In full screen the page has the keys for seeking. In a dialog the bar has to be reached and moved by itself."""

    skipped = QtCore.pyqtSignal(float)

    def __init__(self) -> None:
        super().__init__()
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAccessibleDescription("The left and right keys jump 5 seconds, with Shift 1 second")

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            step = 1.0 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 5.0
            self.skipped.emit(step if event.key() == Qt.Key.Key_Right else -step)
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:  # noqa: N802
        super().paintEvent(event)
        if self.hasFocus():
            painter = QtGui.QPainter(self)
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            painter.setPen(QtGui.QPen(QtGui.QColor("#ffffff"), 2))
            painter.drawRoundedRect(QtCore.QRectF(self.rect()).adjusted(1, 1, -1, -1), 9, 9)


class _ClipChoice(QtWidgets.QComboBox):
    def __init__(self, clips: list[dict[str, Any]]) -> None:
        super().__init__()
        self.setAccessibleName("Clip")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)  # names can be long
        for clip in clips:
            self.addItem(", ".join(part for part in (catalog.title_of(clip, game_known=True), catalog.when(clip)) if part))

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:  # noqa: N802
        event.ignore()  # scrolling the column must not open another clip


class _CutOut(QtWidgets.QWidget):
    """What Clipz will look for, so large that its pixels can be counted."""

    _image = QtGui.QImage()

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(108)
        self.setAccessibleName("Cut-out")
        self.setToolTip("The arrow keys move the box by one pixel, and with Shift they change its size.")
        self.set_image(QtGui.QImage())

    def set_image(self, image: QtGui.QImage) -> None:
        self._image = image
        self.setAccessibleDescription("Empty" if image.isNull() else f"{image.width()} by {image.height()} pixels")
        self.update()

    def image(self) -> QtGui.QImage:
        return self._image

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QColor(PALETTE["bg_base"]))
        painter.drawRoundedRect(QtCore.QRectF(self.rect()), 9, 9)
        if self._image.isNull():
            painter.setFont(fonts.text(14))
            painter.setPen(QtGui.QColor(PALETTE["text_secondary"]))
            painter.drawText(self.rect(), _CENTER, "Draw a box on the picture")
            return
        ratio = self.devicePixelRatioF()
        scale = min((self.width() - 20) / self._image.width(), (self.height() - 20) / self._image.height()) * ratio
        if scale >= 1.0:
            scale = math.floor(scale)  # in whole steps, or some pixels would come out larger than others
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, scale < 1.0)
        width, height = self._image.width() * scale / ratio, self._image.height() * scale / ratio
        x, y = round((self.width() - width) / 2), round((self.height() - height) / 2)
        painter.drawImage(QtCore.QRectF(x, y, width, height), self._image)


class _Finds(QtWidgets.QWidget):
    """A sentence such as "Found 3 times: 0:12, 0:19 and 0:31.", in which every moment is a button that jumps there."""

    chosen = QtCore.pyqtSignal(float)

    _LINE = 25
    _RIM = 3  # around the text of a button, for its focus ring; it may overlap its neighbours
    _words: list[tuple[QtWidgets.QWidget, ...]] = []  # each with the comma that has to stay with it

    def __init__(self) -> None:
        super().__init__()
        policy = QtWidgets.QSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def tell(self, moments: list[float]) -> None:
        for piece in (piece for word in self._words for piece in word):
            piece.hide()
            piece.deleteLater()
        self._words = [(self._text(f"Found {'once' if len(moments) == 1 else f'{len(moments)} times'}:"),)]
        for number, at in enumerate(moments, 1):
            if number > 1 and number == len(moments):
                self._words.append((self._text("and"),))
            mark = "." if number == len(moments) else "," if number < len(moments) - 1 else ""
            self._words.append((self._button(at), *([self._text(mark)] if mark else [])))
        self._arrange(self.width())
        self.updateGeometry()

    def buttons(self) -> list[QtWidgets.QPushButton]:
        return [piece for word in self._words for piece in word if isinstance(piece, QtWidgets.QPushButton)]

    def _text(self, words: str) -> QtWidgets.QLabel:
        label = QtWidgets.QLabel(words, self)
        label.show()
        return label

    def _button(self, at: float) -> QtWidgets.QPushButton:
        button = QtWidgets.QPushButton(format_duration(int(at)), self)
        button.setObjectName("textLink")
        button.setStyleSheet(f"padding:0 1px;color:{PALETTE['text_primary']};text-decoration:underline;")
        button.setFont(fonts.text(14, 500, tabular=True))
        button.setAccessibleName(f"Jump to {button.text()}")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        button.clicked.connect(lambda _on=False, seconds=at: self.chosen.emit(seconds))
        button.show()
        return button

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._arrange(width, move=False)

    def sizeHint(self) -> QtCore.QSize:  # noqa: N802
        return QtCore.QSize(_COLUMN, self._arrange(_COLUMN, move=False))

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._arrange(self.width())

    def _arrange(self, width: int, *, move: bool = True) -> int:
        """Set the words like a line of text, and return how high that is."""
        x = y = 0
        for word in self._words:
            rims = [self._RIM if isinstance(piece, QtWidgets.QPushButton) else 0 for piece in word]
            sizes = [piece.sizeHint().width() for piece in word]
            if x and x + sum(sizes) - 2 * sum(rims) > width:
                x, y = 0, y + self._LINE
            for piece, size, rim in zip(word, sizes, rims):
                if move:
                    piece.setGeometry(x - rim, y, size, self._LINE)
                x += size - 2 * rim
            x += 4
        return y + self._LINE


# ------------------------------------------------------------------ trying


@dataclass(frozen=True)
class _Take:
    """Where the cut-out comes from: the box when it was last changed, and the picture that was on the stage then."""

    clip: Path
    seconds: float
    area: Area


class _Search(QtCore.QThread):
    """Cuts out what to look for, unless that has happened already, and looks for it in a clip."""

    progressed = QtCore.pyqtSignal(float)

    def __init__(
        self, take: _Take | None, cue: Cue | None, name: str, strictness: float, clip: Path | None, parent: QtCore.QObject
    ) -> None:  # fmt: skip
        super().__init__(parent)
        self.take, self.clip = take, clip
        self.made: Cue | None = None  # only if it was made here
        self.moments: list[float] = []
        self.problem = ""
        self.stopping = threading.Event()
        self._cue, self._name, self._strictness, self._told = cue, name, strictness, 0.0

    def run(self) -> None:
        try:
            from ..games_live import screen

            cue = self._cue
            if cue is None and self.take is not None:
                cue = self.made = screen.make_cue(self.take.clip, self.take.seconds, self.take.area, self._name)
            if cue is not None and self.clip is not None and not self.stopping.is_set():
                self.moments = screen.test_cue(replace(cue, strictness=self._strictness), self.clip, self._tell, self.stopping.is_set)
        except ValueError as exc:  # a sentence for the player
            self.problem = str(exc)
        except Exception as exc:  # noqa: BLE001 (whatever went wrong, the dialog has to hear of it)
            self.problem = f"That didn't work. {exc or exc.__class__.__name__}"

    def _tell(self, share: float) -> None:
        if share - self._told >= 0.005 or share >= 1.0:  # what can't be seen would only keep the dialog busy
            self._told = share
            self.progressed.emit(share)


# ------------------------------------------------------------------ the dialog


def _icon_button(glyph: str, tooltip: str, size: int = 34, glyph_size: int = 20) -> QtWidgets.QPushButton:
    button = QtWidgets.QPushButton()
    button.setObjectName("iconLink")
    button.setIcon(icons.icon(glyph, PALETTE["text_primary"], glyph_size))
    button.setIconSize(QtCore.QSize(glyph_size, glyph_size))
    button.setToolTip(tooltip)
    button.setAccessibleName(tooltip)
    button.setFixedSize(size, size)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


def _label(words: str, name: str = "") -> QtWidgets.QLabel:
    label = QtWidgets.QLabel(words)
    label.setObjectName(name)
    label.setWordWrap(True)
    return label


class TeachDialog(QtWidgets.QDialog):
    """`clips` are library rows of `game`, newest first. After exec() returned Accepted, `cue` is the finished cue."""

    def __init__(
        self, game: str, clips: list[dict[str, Any]], parent: QtWidgets.QWidget | None = None, *, cue: Cue | None = None
    ) -> None:  # fmt: skip
        super().__init__(parent)
        self.cue: Cue | None = None
        self._given = cue
        self._clips = clips
        self._path = Path()
        self._there = False  # whether that file exists
        self._fps = 60.0
        self._edit = Edit(0.0)
        self._begins = 0.0  # when the picture on the stage begins
        self._take: _Take | None = None  # what the box contained when it was last changed; None is the picture of `_given`
        self._made: Cue | None = None  # the cue made of `_take`, for trying
        self._outdated: list[Cue] = []  # cues made for trying that nobody needs any more
        self._searches: list[_Search] = []  # all threads that may still run, also stopped ones
        self._search: _Search | None = None  # the one the player is waiting for
        self._soon = QtCore.QTimer(self)
        self._soon.setSingleShot(True)
        self._soon.timeout.connect(lambda: self.scroll.bring_into_view(self.answer, 12))

        self.setWindowTitle(f"Change what Clipz looks for in {game}" if cue else f"Show Clipz a play in {game}")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint)  # the larger the picture, the easier the box
        self.setMinimumSize(900, 600)
        room = self.screen().availableSize() - QtCore.QSize(20, 50)  # the title bar needs its place, too
        self.resize(QtCore.QSize(1080, 700).boundedTo(room).expandedTo(self.minimumSize()))

        self.playback = Playback(_Eye(self), self)
        self.playback.set_muted(True)
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addLayout(self._build_stage(), 1)
        row.addWidget(self._build_column())
        quiet_focus(self)
        self._connect()

        if cue is not None:
            self.name.setText(cue.name)
            self.strictness.setValue(round(cue.strictness * 100))
            self.cut_out.set_image(self._given_picture())
        self._refresh()
        self._open(0)
        if isinstance(QtWidgets.QApplication.focusWidget(), QtWidgets.QAbstractButton):
            self.stage.show_ring()  # buttons only get the focus from the Tab key, so this was opened with the keyboard
        self.stage.setFocus()

    # -------------------------------------------------------------- building

    def _build_stage(self) -> QtWidgets.QLayout:
        self.stage = Stage()
        self.play_button = _icon_button("play", "Play (Space)", 40, 25)
        self.back_button = _icon_button("chevron_left", "Previous picture (,)")
        self.next_button = _icon_button("chevron_right", "Next picture (.)")
        for button in (self.back_button, self.next_button):
            button.setAutoRepeat(True)
        self.seek_line = _SeekLine()
        self.time_label = QtWidgets.QLabel()
        self.time_label.setFont(fonts.text(14, 500, tabular=True))
        self.time_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        controls = QtWidgets.QHBoxLayout()
        controls.setContentsMargins(10, 8, 16, 12)
        controls.setSpacing(2)
        for widget in (self.play_button, self.back_button, self.next_button):
            controls.addWidget(widget)
        controls.addSpacing(6)
        controls.addWidget(self.seek_line, 1)
        controls.addSpacing(8)
        controls.addWidget(self.time_label)
        column = QtWidgets.QVBoxLayout()
        column.setSpacing(0)
        column.addWidget(self.stage, 1)
        column.addLayout(controls)
        return column

    def _build_column(self) -> QtWidgets.QWidget:
        self.clip_choice = _ClipChoice(self._clips)
        self.cut_out = _CutOut()
        self.restore = QtWidgets.QPushButton("Use the old picture again")
        self.restore.setObjectName("textLink")
        self.name = QtWidgets.QLineEdit()
        self.name.setPlaceholderText("Kill")
        self.name.setMaxLength(40)
        question = _label("What is it?", "settingTitle")
        question.setBuddy(self.name)
        self.strictness = Slider()
        self.strictness.setAccessibleName("How similar it has to be")
        self.strictness.setRange(0, 100)
        self.strictness.setSingleStep(5)
        self.strictness.setValue(50)
        self.strictness.setFixedHeight(22)
        ends = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(ends)
        row.setContentsMargins(0, 0, 0, 0)
        for words, side in (("Similar is enough", Qt.AlignmentFlag.AlignLeft), ("Exactly the same", Qt.AlignmentFlag.AlignRight)):
            end = QtWidgets.QLabel(words)
            end.setStyleSheet(f"color:{PALETTE['text_secondary']};font-size:13px;")
            row.addWidget(end, 0, side)

        self.try_button = QtWidgets.QPushButton("Try it on this clip")
        self.busy = QtWidgets.QWidget()
        for widget in (self.try_button, self.busy):
            widget.setFixedHeight(38)  # the same for both, because they take turns
        busy = QtWidgets.QHBoxLayout(self.busy)
        busy.setContentsMargins(0, 0, 0, 0)
        busy.setSpacing(12)
        self.bar = QtWidgets.QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setAccessibleName("Progress")
        self.bar_words = QtWidgets.QLabel()
        self.bar_words.setFont(fonts.text(14, 500, tabular=True))
        self.halt = QtWidgets.QPushButton("Stop")
        self.halt.setObjectName("textLink")
        busy.addWidget(self.bar, 1)
        busy.addWidget(self.bar_words)
        busy.addWidget(self.halt)
        self.answer = QtWidgets.QWidget()
        self.finds = _Finds()
        self.words = _label("")
        answer = QtWidgets.QVBoxLayout(self.answer)
        answer.setContentsMargins(0, 8, 0, 0)
        answer.addWidget(self.finds)
        answer.addWidget(self.words)

        host = QtWidgets.QWidget()
        column = QtWidgets.QVBoxLayout(host)
        column.setContentsMargins(_INSIDE, 16, _INSIDE, 6)
        column.setSpacing(0)
        heading = _label(self.windowTitle().replace("-", "\N{NON-BREAKING HYPHEN}"), "sectionTitle")  # Counter-Strike stays in one line
        how = _label(
            "Clipz looks for this picture. Draw a box to choose another one, or move the slider and try it again."
            if self._given else
            "Go to a moment where the game shows your play, such as a kill line with your name. Then draw a box around it.",
            "mutedText",
        )  # fmt: skip
        tight = _label("Draw the box tight, with as little of the game world in it as possible. The mouse wheel zooms in.", "settingHint")
        own = _label(
            "Choose something that only shows up for your own plays, such as the kill line with your name, not the weapon icon alone.",
            "settingHint",
        )
        for space, widget in (
            (0, heading), (6, how), (12, self.clip_choice), (8, self.cut_out), (0, self.restore), (12, question), (6, self.name),
            (12, self.strictness), (0, ends), (12, self.try_button), (0, self.busy), (0, self.answer), (12, tight), (6, own),
        ):  # fmt: skip
            column.addSpacing(space)
            column.addWidget(widget)
        column.setAlignment(self.restore, Qt.AlignmentFlag.AlignLeft)
        column.addStretch(1)

        self.missing = QtWidgets.QLabel()
        self.missing.setObjectName("mutedText")
        self.cancel = QtWidgets.QPushButton("Cancel")
        self.save = QtWidgets.QPushButton("Save")
        self.save.setProperty("primary", "true")
        self.save.setDefault(True)
        buttons = QtWidgets.QHBoxLayout()
        buttons.setContentsMargins(_INSIDE, 10, _INSIDE, 14)
        buttons.setSpacing(8)
        buttons.addWidget(self.missing, 1)
        buttons.addWidget(self.cancel)
        buttons.addWidget(self.save)

        side = QtWidgets.QWidget()
        side.setFixedWidth(_COLUMN + 2 * _INSIDE)
        self.scroll = GlidingScrollArea()
        self.scroll.setWidget(host)
        whole = QtWidgets.QVBoxLayout(side)
        whole.setContentsMargins(0, 0, 0, 0)
        whole.setSpacing(0)
        whole.addWidget(self.scroll, 1)
        whole.addLayout(buttons)
        return side

    def _connect(self) -> None:
        self.stage.grabbed.connect(self.playback.pause)
        self.stage.box_changed.connect(self._on_box)
        self.playback.frame_shown.connect(self._on_frame)
        self.playback.moved.connect(self._on_moved)
        self.playback.state_changed.connect(self._on_state)
        self.playback.length_known.connect(self._on_length)
        self.playback.failed.connect(lambda message: self.stage.clear(f"This clip can't be played here. {message}"))
        self.play_button.clicked.connect(self.playback.toggle)
        self.back_button.clicked.connect(lambda: self.playback.step(-1))
        self.next_button.clicked.connect(lambda: self.playback.step(1))
        self.seek_line.seek_requested.connect(self.playback.seek)
        self.seek_line.skipped.connect(lambda seconds: self.playback.seek(self.playback.position() + seconds))
        self.clip_choice.currentIndexChanged.connect(self._open)
        self.restore.clicked.connect(lambda: self.stage.set_box(None))
        self.name.textChanged.connect(lambda _text: self._refresh())
        self.strictness.valueChanged.connect(lambda _step: self._reconsider())
        self.try_button.clicked.connect(self._try)
        self.halt.clicked.connect(self._reconsider)
        self.finds.chosen.connect(self._jump)
        self.cancel.clicked.connect(self.reject)
        self.save.clicked.connect(self._save)

    # -------------------------------------------------------------- the clip

    def _open(self, index: int) -> None:
        """Show a clip. A box stays where it is, so that a cue from one clip can be tried on the others."""
        clip = self._clips[index]
        self._path = Path(str(clip.get("filepath") or ""))
        self._there = self._path.is_file()
        self._fps = float(clip.get("fps") or 60.0)
        self._edit = Edit(float(clip.get("duration_sec") or 0.0))
        self._reconsider()
        self.stage.clear()
        if not self._there:
            self.playback.close()
            self.stage.clear("This file is no longer on the disk. It may have been moved or deleted.")
        elif not self.playback.open(self._path, self._edit, fps=self._fps, tracks=1, autoplay=False):
            self.stage.clear("Watching clips here needs the package qt6-multimedia.")
        self._on_moved(0.0)
        self._refresh()

    def _on_frame(self, frame: Any) -> None:
        self._begins = frame.startTime() / 1_000_000 if frame.startTime() >= 0 else self.playback.position()
        self.stage.set_frame(frame)
        if self.stage.is_changing():
            self._on_box()  # the picture has changed under the box while it was being drawn

    def _on_moved(self, seconds: float) -> None:
        self.seek_line.set_position(seconds)
        self.time_label.setText(f"{clock(seconds)} / {clock(self._edit.duration)}")

    def _on_length(self, seconds: float) -> None:
        """The file itself knows better than the library how long it is."""
        if abs(seconds - self._edit.duration) > 0.001:
            self._edit = Edit(seconds)
            self.playback.set_edit(self._edit)
            self.seek_line.set_edit(self._edit)
            self._on_moved(self.playback.position())

    def _on_state(self) -> None:
        playing = self.playback.is_playing()
        self.play_button.setIcon(icons.icon("pause" if playing else "play", PALETTE["text_primary"], 25))
        self.play_button.setToolTip("Pause (Space)" if playing else "Play (Space)")
        self.play_button.setAccessibleName(self.play_button.toolTip())

    def _jump(self, seconds: float) -> None:
        self.playback.pause()
        self.playback.seek(seconds + _SETTLE)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:  # noqa: N802
        """These keys only arrive here if whatever has the focus has no use for them."""
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self.playback.toggle()
        elif event.key() in (Qt.Key.Key_Comma, Qt.Key.Key_Period):
            self.playback.step(1 if event.key() == Qt.Key.Key_Period else -1)
        else:
            super().keyPressEvent(event)

    def focusNextPrevChild(self, forward: bool) -> bool:  # noqa: N802
        moved, now, host = super().focusNextPrevChild(forward), self.focusWidget(), self.scroll.widget()
        if now is not None and host is not None and host.isAncestorOf(now):
            self.scroll.bring_into_view(now, 12)
        return moved

    # -------------------------------------------------------------- what to look for

    def _given_picture(self) -> QtGui.QImage:
        from ..games_live import screen

        return QtGui.QImage(str(screen.cues_folder() / self._given.image)) if self._given is not None else QtGui.QImage()

    def _on_box(self) -> None:
        """The box was drawn, changed or taken away. From now on this is what Clipz looks for."""
        area = self.stage.area()
        if area is None:
            self._take = None
            self.cut_out.set_image(self._given_picture())
        else:
            # Whoever looks for this picture takes the first one from here on. A third of a picture earlier is always the
            # right one, while its exact beginning would be the next one as soon as somebody rounds it up.
            self._take = _Take(self._path, max(0.0, self._begins - 0.3 / self._fps), area)
            self.cut_out.set_image(self.stage.cut_out())
        self._drop()
        self._reconsider()

    def _drop(self) -> None:
        if self._made is not None:
            self._outdated.append(self._made)
            self._made = None

    def _sweep(self) -> None:
        """Forget the cues that were only made for trying, but not while a thread may be reading one of them."""
        if self._outdated and not self._searches:
            from ..games_live import screen

            for cue in self._outdated:
                try:
                    screen.forget_cue(cue)
                except OSError:
                    pass  # a small picture that stays behind does no harm
            self._outdated.clear()

    def _refresh(self) -> None:
        """Show what can be done right now."""
        known, named = self._take is not None or self._given is not None, bool(self.name.text().strip())
        saving = self._search is not None and self._search.clip is None
        trying = self._search is not None and not saving
        in_turn = self.try_button.hasFocus() or self.halt.hasFocus()
        self.busy.setVisible(trying)
        self.try_button.setVisible(not trying)
        self.try_button.setEnabled(known and not saving and self._there)
        if in_turn:  # they share one place, and the keyboard should not lose it
            (self.halt if trying else self.try_button).setFocus()
        self.restore.setVisible(self._take is not None and self._given is not None)
        self.save.setEnabled(known and named and not saving)
        self.missing.setText("It needs a name" if known and not named else "")

    # -------------------------------------------------------------- trying

    def _reconsider(self) -> None:
        """The question is another one now, or nobody wants to know any more: stop looking and take back the answer."""
        if self._search is not None:
            self._search.stopping.set()
            self._search = None
        self.seek_line.load(self._edit, [])
        self.answer.hide()
        self._sweep()
        self._refresh()

    def _start(self, clip: Path | None) -> None:
        """Look for the cue in `clip`, or only make it if there is none."""
        self._reconsider()
        cue = self._given if self._take is None else self._made
        search = _Search(self._take, cue, self.name.text().strip() or "Cue", self.strictness.value() / 100, clip, self)
        search.progressed.connect(lambda share, one=search: self._on_progress(share) if one is self._search else None)
        search.finished.connect(lambda one=search: self._on_finished(one))
        self._searches.append(search)
        self._search = search
        self._on_progress(0.0)
        self._refresh()
        search.start()

    def _try(self) -> None:
        self._start(self._path)

    def _on_progress(self, share: float) -> None:
        self.bar.setValue(round(share * 1000))
        self.bar_words.setText(f"{round(share * 100)} %")

    def _collect(self, search: _Search) -> None:
        """Take over the cue that a thread has made, if it is still what the player wants."""
        search.wait()  # it says that it has finished shortly before it really has
        self._searches.remove(search)
        search.deleteLater()
        if search.made is not None:
            if search.take is self._take and self._made is None:
                self._made = search.made
            else:
                self._outdated.append(search.made)
        self._sweep()

    def _on_finished(self, search: _Search) -> None:
        if search not in self._searches:
            return  # the dialog has been closed meanwhile
        self._collect(search)
        if search is not self._search:
            return
        self._search = None
        if search.problem:
            self._say(search.problem, problem=True)
        elif search.clip is None:
            self._save()
        else:
            self._show_moments(search.moments)
        self._refresh()

    def _show_moments(self, moments: list[float]) -> None:
        self.seek_line.load(self._edit, [Moment(at, self.name.text().strip()) for at in moments])
        if not moments:
            self._say("Not found. Draw the box tighter around the shape, or move the slider to the left.")
        elif len(moments) > _MANY:
            hint = "Choose something that only appears for your own plays, or move the slider to the right."
            self._say(f"Found {len(moments)} times. {hint}")
        else:
            self.finds.tell(moments)
            for before, after in itertools.pairwise([self.halt, *self.finds.buttons()]):
                self.setTabOrder(before, after)
            self._answer(self.finds)

    def _say(self, words: str, *, problem: bool = False) -> None:
        self.words.setText(words)
        self.words.setObjectName("warnText" if problem else "")
        repolish(self.words)
        self._answer(self.words)

    def _answer(self, widget: QtWidgets.QWidget) -> None:
        for each in (self.finds, self.words):
            each.setVisible(each is widget)
        self.answer.show()
        self._soon.start(0)  # it only gets its place with the next layout

    # -------------------------------------------------------------- leaving

    def _save(self) -> None:
        name, cue = self.name.text().strip(), self._given if self._take is None else self._made
        if not name:
            return  # it was deleted while the picture was cut out
        if cue is None:
            self._start(None)  # comes back here with the cue
            return
        on = self._given.on if self._given is not None else True
        self.cue = replace(cue, name=name, strictness=self.strictness.value() / 100, on=on)
        self.accept()

    def done(self, result: int) -> None:
        """Every way out leads through here. No thread may outlive the dialog, and no picture that was only made for trying.

        The picture of a cue that was replaced stays: the settings are not saved yet, and undoing has to bring it back.
        """
        for search in self._searches:
            search.stopping.set()
        for search in list(self._searches):
            self._collect(search)
        self._search = None
        if result != QtWidgets.QDialog.DialogCode.Accepted:
            self.cue = None
            self._drop()
        self._sweep()
        self.playback.close()  # lets go of the file, so that it can be renamed or deleted
        super().done(result)
