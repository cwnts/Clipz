"""The preview of an edit: the clip's picture with its shape, zoom, texts and fades, just as it will be exported."""

from __future__ import annotations

from typing import Any

from PyQt6 import QtCore, QtGui, QtWidgets

from ..edit import Edit, canvas_size, view
from .captions import Block

Qt = QtCore.Qt

_MARGIN = 14  # around the picture while its frame matters
_GRIP = 13.0  # the corner that resizes a text


class Canvas(QtWidgets.QWidget):
    """Shows one frame at a time. In the frame tool the picture can be moved and zoomed, in the text tool the texts."""

    clicked = QtCore.pyqtSignal()
    double_clicked = QtCore.pyqtSignal()
    grabbed = QtCore.pyqtSignal()  # something is about to be dragged: a good moment for the undo history
    changed = QtCore.pyqtSignal()  # it was dragged a little further
    dropped = QtCore.pyqtSignal()
    caption_chosen = QtCore.pyqtSignal(int)
    zoomed = QtCore.pyqtSignal(float)  # the wheel turned over the picture: by which factor

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setMinimumSize(160, 90)
        self._edit: Edit | None = None
        self._image = QtGui.QImage()
        self._soft = QtGui.QImage()  # the blurred copy behind a picture that doesn't fill its frame
        self._at = 0.0
        self._tool = ""
        self._chosen = -1
        self._drag: tuple[str, QtCore.QPointF, tuple[float, float, float]] | None = None

    # ------------------------------------------------------------------ what to show

    def set_edit(self, edit: Edit | None) -> None:
        self._edit = edit
        self.update()

    def set_image(self, image: QtGui.QImage, at: float) -> None:
        self._image = image
        self._soft = QtGui.QImage()
        self._at = at
        self.update()

    def set_time(self, at: float) -> None:
        self._at = at
        self.update()

    def set_tool(self, tool: str) -> None:
        self._tool = tool
        self.unsetCursor()
        self.update()

    def choose_caption(self, index: int) -> None:
        self._chosen = index
        self.update()

    def clear(self) -> None:
        self._image = QtGui.QImage()
        self._soft = QtGui.QImage()
        self.update()

    # ------------------------------------------------------------------ geometry

    def frame_rect(self) -> QtCore.QRectF:
        """Where the finished picture is on this widget."""
        width, height = self._image.width() or 1920, self._image.height() or 1080
        across, down = canvas_size(self._edit.shape if self._edit else "", width, height)
        spare = _MARGIN if self._tool in ("frame", "text") else 0
        room = QtCore.QRectF(self.rect()).adjusted(spare, spare, -spare, -spare)
        scale = min(room.width() / across, room.height() / down)
        size = QtCore.QSizeF(across * scale, down * scale)
        return QtCore.QRectF(room.center().x() - size.width() / 2, room.center().y() - size.height() / 2, size.width(), size.height())

    def _visible(self, index: int) -> bool:
        if self._edit is None or not 0 <= index < len(self._edit.captions):
            return False
        caption = self._edit.captions[index]
        return bool(caption.text.strip()) and caption.start <= self._at < caption.end

    def _block(self, index: int, frame: QtCore.QRectF) -> tuple[Block, QtCore.QRectF]:
        assert self._edit is not None
        block = Block(self._edit.captions[index], frame.width(), frame.height())
        return block, block.rect.translated(frame.topLeft())

    # ------------------------------------------------------------------ painting

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), QtGui.QColor("#000000"))
        if self._image.isNull() or self._edit is None:
            return
        frame = self.frame_rect()
        if self._tool == "frame" and self._edit.fill:
            self._paint_outside(painter, frame)
        self._paint_picture(painter, frame)
        if self._tool == "text" and self._visible(self._chosen):
            self._paint_grips(painter, self._block(self._chosen, frame)[1])
        elif self._tool == "frame":
            painter.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 130), 1))
            painter.drawRect(frame)

    def _paint_outside(self, painter: QtGui.QPainter, frame: QtCore.QRectF) -> None:
        """While the frame is being chosen, a dark hint of what lies outside of it."""
        assert self._edit is not None
        part = self._edit.parts[self._edit.nearest(self._at)]
        seen, shown = view(self._image.width(), self._image.height(), (frame.width(), frame.height()), part, True)
        scale = shown[2] / seen[2]
        painter.save()
        painter.setOpacity(0.28)
        painter.drawImage(
            QtCore.QRectF(
                frame.left() + shown[0] - seen[0] * scale, frame.top() + shown[1] - seen[1] * scale,
                self._image.width() * scale, self._image.height() * scale,
            ),
            self._image,
        )  # fmt: skip
        painter.restore()

    def still(self) -> QtGui.QImage:
        """What is on the screen right now, in the size it will be exported."""
        if self._image.isNull() or self._edit is None:
            return QtGui.QImage()
        across, down = canvas_size(self._edit.shape, self._image.width(), self._image.height())
        picture = QtGui.QImage(across, down, QtGui.QImage.Format.Format_RGB32)
        picture.fill(QtGui.QColor("#000000"))
        painter = QtGui.QPainter(picture)
        self._paint_picture(painter, QtCore.QRectF(0, 0, across, down))
        painter.end()
        return picture

    def _paint_picture(self, painter: QtGui.QPainter, frame: QtCore.QRectF) -> None:
        edit = self._edit
        assert edit is not None
        painter.save()
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)
        painter.setClipRect(frame)
        part = edit.parts[edit.nearest(self._at)]
        size = (float(self._image.width()), float(self._image.height()))
        seen, shown = view(*size, (frame.width(), frame.height()), part, edit.fill)
        if shown[2] < frame.width() - 1 or shown[3] < frame.height() - 1:
            self._paint_backdrop(painter, frame)
        painter.drawImage(QtCore.QRectF(*shown).translated(frame.topLeft()), self._image, QtCore.QRectF(*seen))
        for index in range(len(edit.captions)):
            if self._visible(index):
                block, _rect = self._block(index, frame)
                painter.save()
                painter.translate(frame.topLeft())
                block.paint(painter)
                painter.restore()
        dark = self._fade()
        if dark > 0.0:
            painter.fillRect(frame, QtGui.QColor(0, 0, 0, round(255 * dark)))
        painter.restore()

    def _paint_backdrop(self, painter: QtGui.QPainter, frame: QtCore.QRectF) -> None:
        if self._soft.isNull():
            smooth = Qt.TransformationMode.SmoothTransformation
            tiny = self._image.scaled(max(2, self._image.width() // 60), max(2, self._image.height() // 60), Qt.AspectRatioMode.IgnoreAspectRatio, smooth)
            self._soft = tiny.scaled(tiny.size() * 6, Qt.AspectRatioMode.IgnoreAspectRatio, smooth)
        scale = max(frame.width() / self._soft.width(), frame.height() / self._soft.height())
        size = QtCore.QSizeF(self._soft.width() * scale, self._soft.height() * scale)
        spot = QtCore.QPointF(frame.center().x() - size.width() / 2, frame.center().y() - size.height() / 2)
        painter.drawImage(QtCore.QRectF(spot, size), self._soft)
        painter.fillRect(frame, QtGui.QColor(0, 0, 0, 107))

    def _fade(self) -> float:
        """How dark the picture is at this moment because it fades in or out."""
        edit = self._edit
        if edit is None or (not edit.fade_in and not edit.fade_out):
            return 0.0
        passed, length = edit.shown_until(self._at), edit.length()
        dark = 0.0
        if edit.fade_in and passed < edit.fade_in:
            dark = 1.0 - passed / edit.fade_in
        if edit.fade_out and length - passed < edit.fade_out:
            dark = max(dark, 1.0 - (length - passed) / edit.fade_out)
        return min(1.0, max(0.0, dark))

    @staticmethod
    def _paint_grips(painter: QtGui.QPainter, rect: QtCore.QRectF) -> None:
        box = rect.adjusted(-7, -7, 7, 7)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.setPen(QtGui.QPen(QtGui.QColor(0, 0, 0, 160), 3))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(box)
        painter.setPen(QtGui.QPen(QtGui.QColor("#ffffff"), 1.4))
        painter.drawRect(box)
        painter.setBrush(QtGui.QColor("#ffffff"))
        painter.setPen(QtGui.QPen(QtGui.QColor(0, 0, 0, 160), 1))
        painter.drawEllipse(box.bottomRight(), 5.5, 5.5)

    # ------------------------------------------------------------------ dragging

    def _hit(self, spot: QtCore.QPointF) -> tuple[str, int]:
        """What is under the pointer: ("size", n), ("text", n), ("picture", 0) or ("", -1)."""
        if self._edit is None:
            return "", -1
        frame = self.frame_rect()
        if self._tool == "text":
            if self._visible(self._chosen):
                corner = self._block(self._chosen, frame)[1].adjusted(-7, -7, 7, 7).bottomRight()
                if QtCore.QLineF(corner, spot).length() <= _GRIP:
                    return "size", self._chosen
            for index in reversed(range(len(self._edit.captions))):  # the one on top first
                if self._visible(index) and self._block(index, frame)[1].adjusted(-9, -9, 9, 9).contains(spot):
                    return "text", index
        elif self._tool == "frame" and frame.contains(spot):
            return "picture", 0
        return "", -1

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton or self._edit is None:
            return
        what, index = self._hit(event.position())
        if what in ("text", "size"):
            caption = self._edit.captions[index]
            self._drag = (what, event.position(), (caption.x, caption.y, caption.size))
            if index != self._chosen:
                self._chosen = index
                self.caption_chosen.emit(index)
        elif what == "picture":
            part = self._edit.parts[self._edit.nearest(self._at)]
            self._drag = (what, event.position(), (part.x, part.y, part.zoom))
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        if self._drag is not None:
            self.grabbed.emit()
            self.update()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if self._drag is None or self._edit is None:
            shape = {"text": Qt.CursorShape.SizeAllCursor, "size": Qt.CursorShape.SizeFDiagCursor, "picture": Qt.CursorShape.OpenHandCursor}
            self.setCursor(shape.get(self._hit(event.position())[0], Qt.CursorShape.ArrowCursor))
            event.ignore()  # full screen wants to know about the pointer too
            return
        what, start, before = self._drag
        moved, frame = event.position() - start, self.frame_rect()
        if what == "text":
            caption = self._edit.captions[self._chosen]
            caption.x = self._magnet(before[0] + moved.x() / frame.width(), frame.width())
            caption.y = min(1.0, max(0.0, before[1] + moved.y() / frame.height()))
        elif what == "size":
            caption = self._edit.captions[self._chosen]
            centre = self._block(self._chosen, frame)[1].center()
            grown = QtCore.QLineF(centre, event.position()).length() / max(8.0, QtCore.QLineF(centre, start).length())
            caption.size = min(0.4, max(0.025, before[2] * grown))
        else:
            part = self._edit.parts[self._edit.nearest(self._at)]
            width, height = float(self._image.width() or 1), float(self._image.height() or 1)
            _seen, shown = view(width, height, (frame.width(), frame.height()), part, self._edit.fill)
            scale = shown[2] / max(1.0, _seen[2])
            part.x, part.y = self._inside(before[0] - moved.x() / scale / width, _seen[2] / width), self._inside(before[1] - moved.y() / scale / height, _seen[3] / height)
        self.changed.emit()
        self.update()

    @staticmethod
    def _inside(centre: float, share: float) -> float:
        """Keep the middle where the view doesn't leave the picture, so that dragging back reacts at once."""
        half = min(0.5, share / 2)
        return min(1.0 - half, max(half, centre))

    @staticmethod
    def _magnet(x: float, width: float) -> float:
        """The middle of the picture attracts a text a little."""
        return 0.5 if abs(x - 0.5) * width < 7 else min(1.0, max(0.0, x))

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._drag is not None:
            still = QtCore.QLineF(self._drag[1], event.position()).length() < 4 and self._drag[0] == "picture"
            self._drag = None
            self.unsetCursor()
            self.dropped.emit()
            if still:
                self.clicked.emit()
        else:
            self.clicked.emit()

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit()

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:  # noqa: N802
        if self._tool != "frame" or self._edit is None:
            event.ignore()
            return
        self.zoomed.emit(1.0012 ** event.angleDelta().y())


def frame_image(frame: Any) -> QtGui.QImage:
    """The picture of a video frame, or an empty image if there is none."""
    if frame is None or not frame.isValid():
        return QtGui.QImage()
    return frame.toImage()
