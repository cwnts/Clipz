"""Editor timeline: thumbnail strip, draggable trim handles, playhead and a time ruler."""

from __future__ import annotations

from PyQt6 import QtCore, QtGui, QtWidgets

from ..theme import PALETTE
from .status import format_duration

Qt = QtCore.Qt

_LEFT = 16.0
_RIGHT = 16.0
_RULER = 24.0
_HANDLE = 12.0
_GRAB = 10.0
_MIN_SPAN = 0.3


class TimelineSlider(QtWidgets.QWidget):
    """Shows a clip's whole length. Drag the red handles to choose a range; click or drag elsewhere to seek."""

    seek_requested = QtCore.pyqtSignal(float)  # seconds
    range_changed = QtCore.pyqtSignal(float, float)  # start, end in seconds

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(104)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self._duration = 0.0
        self._start = 0.0
        self._end = 0.0
        self._position = 0.0
        self._strip: QtGui.QPixmap | None = None
        self._drag: str | None = None

    # ------------------------------------------------------------------ state

    def set_duration(self, seconds: float) -> None:
        self._duration = max(0.0, float(seconds))
        self._start = min(self._start, self._duration)
        self._end = self._duration if self._end <= 0 or self._end > self._duration else self._end
        self.update()

    def set_range(self, start: float, end: float) -> None:
        start = max(0.0, min(start, self._duration))
        end = max(start, min(end, self._duration))
        self._start, self._end = start, end
        self.update()

    def set_position(self, seconds: float) -> None:
        self._position = max(0.0, min(float(seconds), self._duration))
        self.update()

    def set_strip(self, pixmap: QtGui.QPixmap | None) -> None:
        self._strip = pixmap
        self.update()

    def duration(self) -> float:
        return self._duration

    def selection(self) -> tuple[float, float]:
        return self._start, self._end

    # ------------------------------------------------------------------ geometry

    def _track(self) -> QtCore.QRectF:
        return QtCore.QRectF(_LEFT, _RULER + 6, max(1.0, self.width() - _LEFT - _RIGHT), self.height() - _RULER - 18)

    def _x(self, seconds: float) -> float:
        track = self._track()
        if self._duration <= 0:
            return track.left()
        return track.left() + seconds / self._duration * track.width()

    def _time(self, x: float) -> float:
        track = self._track()
        if self._duration <= 0:
            return 0.0
        return max(0.0, min(self._duration, (x - track.left()) / track.width() * self._duration))

    # ------------------------------------------------------------------ painting

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = QtGui.QPainter(self)
        painter.setRenderHints(QtGui.QPainter.RenderHint.Antialiasing | QtGui.QPainter.RenderHint.SmoothPixmapTransform)
        track = self._track()
        self._paint_ruler(painter, track)

        path = QtGui.QPainterPath()
        path.addRoundedRect(track, 9, 9)
        painter.save()
        painter.setClipPath(path)
        painter.fillRect(track, QtGui.QColor("#101015"))
        if self._strip is not None and not self._strip.isNull():
            painter.drawPixmap(track, self._strip, QtCore.QRectF(self._strip.rect()))
        xs, xe = self._x(self._start), self._x(self._end)
        shade = QtGui.QColor(0, 0, 0, 165)
        painter.fillRect(QtCore.QRectF(track.left(), track.top(), max(0.0, xs - track.left()), track.height()), shade)
        painter.fillRect(QtCore.QRectF(xe, track.top(), max(0.0, track.right() - xe), track.height()), shade)
        painter.restore()

        accent = QtGui.QColor(PALETTE["accent_hover"])
        painter.setPen(QtGui.QPen(accent, 2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(QtCore.QRectF(xs, track.top() + 1, max(1.0, xe - xs), track.height() - 2))
        for x in (xs, xe):
            handle = QtCore.QRectF(x - _HANDLE / 2, track.top() - 4, _HANDLE, track.height() + 8)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent)
            painter.drawRoundedRect(handle, 4, 4)
            painter.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 190), 1.4))
            mid = handle.center().x()
            painter.drawLine(QtCore.QPointF(mid, handle.center().y() - 7), QtCore.QPointF(mid, handle.center().y() + 7))

        px = self._x(self._position)
        painter.setPen(QtGui.QPen(QtGui.QColor("#ffffff"), 2))
        painter.drawLine(QtCore.QPointF(px, _RULER - 2), QtCore.QPointF(px, track.bottom() + 5))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QColor("#ffffff"))
        painter.drawPolygon(
            QtGui.QPolygonF(
                [QtCore.QPointF(px - 6, _RULER - 10), QtCore.QPointF(px + 6, _RULER - 10), QtCore.QPointF(px, _RULER - 1)]
            )
        )

    def _paint_ruler(self, painter: QtGui.QPainter, track: QtCore.QRectF) -> None:
        if self._duration <= 0:
            return
        font = painter.font()
        font.setPixelSize(10)
        painter.setFont(font)
        step = next((s for s in (1, 2, 5, 10, 15, 30, 60, 120, 300, 600) if s / self._duration * track.width() >= 64), 600)
        painter.setPen(QtGui.QColor(PALETTE["text_muted"]))
        t = 0.0
        while t <= self._duration + 1e-6:
            x = self._x(t)
            painter.drawLine(QtCore.QPointF(x, _RULER - 3), QtCore.QPointF(x, _RULER + 2))
            painter.drawText(
                QtCore.QRectF(x - 30, 0, 60, _RULER - 8), Qt.AlignmentFlag.AlignCenter.value, format_duration(t)
            )
            t += step

    # ------------------------------------------------------------------ interaction

    def _hit(self, x: float) -> str:
        if abs(x - self._x(self._start)) <= _GRAB and abs(x - self._x(self._start)) <= abs(x - self._x(self._end)):
            return "start"
        if abs(x - self._x(self._end)) <= _GRAB:
            return "end"
        return "seek"

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton or self._duration <= 0:
            return
        self._drag = self._hit(event.position().x())
        self._apply_drag(event.position().x())

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if self._drag:
            self._apply_drag(event.position().x())
            return
        near = self._hit(event.position().x()) != "seek"
        self.setCursor(Qt.CursorShape.SizeHorCursor if near else Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, _event: QtGui.QMouseEvent) -> None:  # noqa: N802
        self._drag = None

    def _apply_drag(self, x: float) -> None:
        t = self._time(x)
        if self._drag == "start":
            self._start = max(0.0, min(t, self._end - _MIN_SPAN))
            self.range_changed.emit(self._start, self._end)
            self.seek_requested.emit(self._start)
        elif self._drag == "end":
            self._end = min(self._duration, max(t, self._start + _MIN_SPAN))
            self.range_changed.emit(self._start, self._end)
            self.seek_requested.emit(self._end)
        else:
            self.seek_requested.emit(t)
        self.update()
