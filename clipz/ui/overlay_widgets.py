"""The overlay's own controls. They paint themselves from the palette, so they need no stylesheet to look right."""

from __future__ import annotations

from typing import Callable

from PyQt6 import QtCore, QtGui, QtSvg, QtWidgets

from .. import theme
from . import fonts, icons, motion
from .marks import key_width, paint_key
from .status import Status
from .widgets import StatusDot

Qt = QtCore.Qt

PANEL_RADIUS = 12.0  # panels and pictures
CONTROL_RADIUS = 9.0

ARROW_KEYS = {Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down}
_CENTER = Qt.AlignmentFlag.AlignCenter.value
_LEFT = (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter).value


def shade(name: str, alpha: int = 255) -> QtGui.QColor:
    """A palette colour, looked up when it is needed so a new theme reaches the overlay by itself."""
    colour = QtGui.QColor(theme.PALETTE[name])
    colour.setAlpha(alpha)
    return colour


def ink(name: str) -> str:
    """The same as text, for icons."""
    return shade(name).name()


def text_width(font: QtGui.QFont, text: str) -> int:
    return QtGui.QFontMetrics(font).horizontalAdvance(text)


class Key(str):
    """A part of a line that is drawn as a key cap."""


def line_width(font: QtGui.QFont, parts: tuple[str, ...]) -> int:
    return sum(key_width(part) if isinstance(part, Key) else text_width(font, part) for part in parts)


def paint_line(
    painter: QtGui.QPainter, x: float, middle: float, parts: tuple[str, ...], font: QtGui.QFont, colour: QtGui.QColor
) -> None:
    """One line of words and key caps, centred on `middle`."""
    baseline = middle + QtGui.QFontMetricsF(font).capHeight() / 2
    for part in parts:
        if isinstance(part, Key):
            paint_key(painter, x, middle, part)
            x += key_width(part)
        else:
            painter.setFont(font)
            painter.setPen(colour)
            painter.drawText(QtCore.QPointF(x, baseline), part)
            x += text_width(font, part)


def elided(font: QtGui.QFont, text: str, width: float) -> str:
    return QtGui.QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, max(0, int(width)))


def begin(widget: QtWidgets.QWidget) -> QtGui.QPainter:
    painter = QtGui.QPainter(widget)
    painter.setRenderHints(
        QtGui.QPainter.RenderHint.Antialiasing
        | QtGui.QPainter.RenderHint.TextAntialiasing
        | QtGui.QPainter.RenderHint.SmoothPixmapTransform
    )
    return painter


def focus_ring(painter: QtGui.QPainter, rect: QtCore.QRectF, radius: float) -> None:
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QtGui.QPen(shade("text_primary"), 2.0))
    painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), radius - 1, radius - 1)


def paint_panel(painter: QtGui.QPainter, rect: QtCore.QRectF, fill: str = "bg_surface", alpha: int = 246) -> None:
    """A charcoal panel with a hairline that keeps its edge visible over a dark game."""
    painter.setPen(QtGui.QPen(shade("border_strong", 110), 1.0))
    painter.setBrush(shade(fill, alpha))
    painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), PANEL_RADIUS, PANEL_RADIUS)


def status_width(status: Status) -> int:
    headline, detail, _kind = status
    return 14 + max(text_width(fonts.text(14, 500), headline), text_width(fonts.text(12.5, 400), detail))


def paint_status(painter: QtGui.QPainter, x: float, middle: float, status: Status, room: float) -> None:
    """A coloured dot with a headline, and the detail underneath when there is one."""
    headline, detail, kind = status
    line = middle - 10 if detail else middle
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QtGui.QColor(StatusDot.color(kind)))
    painter.drawEllipse(QtCore.QPointF(x + 4, line), 4, 4)
    font = fonts.text(14, 500)
    painter.setFont(font)
    painter.setPen(shade("text_primary"))
    painter.drawText(QtCore.QPointF(x + 14, line + 5), elided(font, headline, room - 14))
    if detail:
        font = fonts.text(12.5, 400)
        painter.setFont(font)
        painter.setPen(shade("text_secondary"))
        painter.drawText(QtCore.QPointF(x + 14, line + 24), elided(font, detail, room - 14))


_marks: dict[tuple[int, float], QtGui.QPixmap] = {}


def clipz_mark(size: int, ratio: float) -> QtGui.QPixmap:
    """The app's own icon."""
    if (size, ratio) not in _marks:
        image = QtGui.QImage(round(size * ratio), round(size * ratio), QtGui.QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(image)
        QtSvg.QSvgRenderer(theme.CLIPZ_ICON_SVG.encode("utf-8")).render(painter)
        painter.end()
        mark = QtGui.QPixmap.fromImage(image)
        mark.setDevicePixelRatio(ratio)
        _marks[size, ratio] = mark
    return _marks[size, ratio]


# ------------------------------------------------------------------ movement


class Moves:
    """The running animations of one object, by name. Starting one again replaces it, and finished ones are let go."""

    def __init__(self, owner: QtCore.QObject) -> None:
        self._owner = owner
        self._running: dict[str, QtCore.QVariantAnimation] = {}

    def __contains__(self, name: str) -> bool:
        return name in self._running

    def run(
        self, name: str, start: float, end: float, duration: int, step: Callable[[float], None],
        done: Callable[[], None] | None = None,
    ) -> None:  # fmt: skip
        def finished() -> None:
            self.stop(name)
            if done is not None:
                done()

        self.stop(name)
        animation = motion.animate(self._owner, float(start), float(end), duration, step, finished)
        if animation is not None:
            self._running[name] = animation

    def stop(self, name: str) -> None:
        animation = self._running.pop(name, None)
        if animation is not None:
            animation.stop()
            animation.deleteLater()

    def stop_all(self) -> None:
        for name in list(self._running):
            self.stop(name)


# ------------------------------------------------------------------ controls


class Control(QtWidgets.QAbstractButton):
    """A button that repaints for hover and focus, and leaves the arrow keys to the overlay."""

    def __init__(self, name: str, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAccessibleName(name)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)  # a mouse click leaves no focus ring behind
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:  # noqa: N802
        if event.key() in ARROW_KEYS:
            event.ignore()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
        else:
            super().keyPressEvent(event)

    def hot(self) -> bool:
        return self.isEnabled() and self.underMouse()

    def paint_glow(self, painter: QtGui.QPainter) -> None:
        """The soft fill under the pointer."""
        if self.hot():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(shade("text_primary", 40 if self.isDown() else 24))
            painter.drawRoundedRect(QtCore.QRectF(self.rect()), CONTROL_RADIUS, CONTROL_RADIUS)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        raise NotImplementedError


class IconButton(Control):
    """A bare icon. Its name shows as a small tip, because an icon alone is easy to misread."""

    def __init__(
        self, glyph: str, name: str, parent: QtWidgets.QWidget | None = None,
        *, key: str = "", size: int = 36, icon: int = 19, filled: bool = False,
    ) -> None:  # fmt: skip
        super().__init__(name, parent)
        self._glyph, self._icon = glyph, icon
        self._filled = filled  # for a button that lies on top of a picture
        self.key = key  # shown in the tip
        self.setFixedSize(size, size)

    def set_face(self, glyph: str, name: str) -> None:
        if (glyph, name) != (self._glyph, self.accessibleName()):
            self._glyph = glyph
            self.setAccessibleName(name)
            self.update()
            QtCore.QCoreApplication.sendEvent(self, QtCore.QEvent(QtCore.QEvent.Type.ToolTipChange))  # the tip has to follow

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = begin(self)
        if self._filled:
            painter.setPen(QtGui.QPen(shade("border_strong"), 1.0))
            painter.setBrush(shade("bg_elevated"))
            painter.drawRoundedRect(QtCore.QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), CONTROL_RADIUS, CONTROL_RADIUS)
        self.paint_glow(painter)
        painter.setOpacity(1.0 if self.isEnabled() else 0.35)
        corner = (self.width() - self._icon) / 2
        painter.drawPixmap(QtCore.QPointF(corner, corner), icons.pixmap(self._glyph, ink("text_primary"), self._icon, 2.0))
        painter.setOpacity(1.0)
        if self.hasFocus():
            focus_ring(painter, QtCore.QRectF(self.rect()), CONTROL_RADIUS)


class TextButton(Control):
    """The one light button with words on it, and the key that does the same."""

    HEIGHT = 40

    def __init__(self, text: str, key: str = "", parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._text, self._key = "", ""
        self.set_text(text, key)

    def set_text(self, text: str, key: str = "") -> None:
        if (text, key) == (self._text, self._key):
            return
        self._text, self._key = text, key
        self.setAccessibleName(f"{text}, {key}" if key else text)
        width = 32 + text_width(fonts.text(14, 700), text) + (key_width(key) + 4 if key else 0)
        self.resize(width, self.HEIGHT)
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = begin(self)
        rect = QtCore.QRectF(self.rect())
        paint_light_button(painter, rect, pressed=self.isDown(), hot=self.hot(), focused=self.hasFocus())
        font = fonts.text(14, 700)
        painter.setFont(font)
        painter.setPen(shade("bg_base"))
        painter.drawText(self.rect().adjusted(16, 0, 0, 0), _LEFT, self._text)
        if self._key:
            paint_key(painter, 26 + text_width(font, self._text), self.height() / 2, self._key, on="bg_base")


def paint_light_button(painter: QtGui.QPainter, rect: QtCore.QRectF, *, pressed: bool, hot: bool, focused: bool) -> None:
    fill = shade("text_primary")
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(fill.darker(136 if pressed else 114 if hot else 100))
    painter.drawRoundedRect(rect, CONTROL_RADIUS, CONTROL_RADIUS)
    if focused:  # a light ring would vanish on a light button
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QtGui.QPen(shade("bg_base"), 2.0))
        painter.drawRoundedRect(rect.adjusted(3, 3, -3, -3), CONTROL_RADIUS - 3, CONTROL_RADIUS - 3)


class Tip(QtWidgets.QWidget):
    """Names the icon under the pointer. A real tooltip would be a window of its own, which not every surface allows."""

    def __init__(self, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self._text, self._key = "", ""
        self._button: IconButton | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hide()

    def watch(self, *buttons: IconButton) -> None:
        for button in buttons:
            button.installEventFilter(self)

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:  # noqa: N802
        kind = event.type()
        if kind in (QtCore.QEvent.Type.Enter, QtCore.QEvent.Type.FocusIn) and isinstance(watched, IconButton):
            self._show_over(watched)
        elif kind == QtCore.QEvent.Type.ToolTipChange and watched is self._button and self.isVisible():
            self._show_over(watched)
        elif kind in (QtCore.QEvent.Type.Leave, QtCore.QEvent.Type.FocusOut, QtCore.QEvent.Type.Hide):
            self.hide()
        return False

    def _show_over(self, button: IconButton) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self._button = button
        self._text, self._key = button.accessibleName(), button.key
        width = text_width(fonts.text(13, 500), self._text) + 20 + (key_width(self._key) + 4 if self._key else 0)
        self.resize(width, 32)
        above = button.mapTo(parent, QtCore.QPoint(button.width() // 2, 0))
        y = above.y() - self.height() - 6
        if y < 4:
            y = above.y() + button.height() + 6
        self.move(max(6, min(above.x() - width // 2, parent.width() - width - 6)), y)
        self.show()
        self.raise_()
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = begin(self)
        painter.setPen(QtGui.QPen(shade("border_strong"), 1.0))
        painter.setBrush(shade("bg_elevated"))
        painter.drawRoundedRect(QtCore.QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), CONTROL_RADIUS, CONTROL_RADIUS)
        font = fonts.text(13, 500)
        painter.setFont(font)
        painter.setPen(shade("text_primary"))
        painter.drawText(self.rect().adjusted(10, 0, 0, 0), _LEFT, self._text)
        if self._key:
            paint_key(painter, 19 + text_width(font, self._text), self.height() / 2, self._key)


NOTICE_MARKS = {"success": ("check", "success"), "error": ("alert", "warning")}  # kind: icon and its colour


class Notice(QtWidgets.QWidget):
    """What just happened, said inside the open overlay. It fades away by itself."""

    def __init__(self, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self._text, self._kind = "", "info"
        self._strength = 0.0
        self._moves = Moves(self)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(lambda: self._fade_to(0.0))
        self.top = 96
        self.hide()

    def text(self) -> str:
        """What it says right now."""
        return self._text if self.isVisible() else ""

    def say(self, text: str, kind: str = "info") -> None:
        self._text, self._kind = text, kind
        self.setAccessibleName(text)
        self.place()
        self.show()
        self.raise_()
        self._fade_to(1.0)
        self._timer.start(6000 if kind == "error" else 3600)

    def dismiss(self) -> None:
        self._timer.stop()
        self._moves.stop_all()
        self._strength = 0.0
        self.hide()

    def place(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        most = min(640, parent.width() - 48) - 64
        metrics = QtGui.QFontMetrics(fonts.text(15, 500))
        box = metrics.boundingRect(0, 0, most, 400, Qt.TextFlag.TextWordWrap.value, self._text)
        self.resize(box.width() + 66, box.height() + 26)
        self.move((parent.width() - self.width()) // 2, self.top)

    def _fade_to(self, goal: float) -> None:
        def step(value: float) -> None:
            self._strength = value
            self.update()

        self._moves.run("fade", self._strength, goal, 160, step, None if goal else self.hide)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = begin(self)
        painter.setOpacity(self._strength)
        paint_panel(painter, QtCore.QRectF(self.rect()), "bg_elevated", 252)
        glyph, tone = NOTICE_MARKS.get(self._kind, ("info", "text_secondary"))
        painter.drawPixmap(16, (self.height() - 22) // 2, icons.pixmap(glyph, ink(tone), 22, 2.1))
        painter.setFont(fonts.text(15, 500))
        painter.setPen(shade("text_primary"))
        flags = Qt.AlignmentFlag.AlignVCenter.value | Qt.TextFlag.TextWordWrap.value
        painter.drawText(QtCore.QRect(48, 0, self.width() - 60, self.height()), flags, self._text)


# ------------------------------------------------------------------ keyboard


def nearest(
    current: QtCore.QRect, others: list[tuple[QtCore.QRect, QtWidgets.QWidget]], key: Qt.Key
) -> QtWidgets.QWidget | None:
    """Where an arrow key leads: the closest control on that side, preferring one straight ahead."""
    sideways = key in (Qt.Key.Key_Left, Qt.Key.Key_Right)
    best: tuple[float, QtWidgets.QWidget] | None = None
    for rect, widget in others:
        if sideways:
            ahead = rect.center().x() - current.center().x()
            ahead = ahead if key == Qt.Key.Key_Right else -ahead
            aside = _gap(rect.top(), rect.bottom(), current.top(), current.bottom())
        else:
            ahead = rect.top() - current.bottom() if key == Qt.Key.Key_Down else current.top() - rect.bottom()
            aside = _gap(rect.left(), rect.right(), current.left(), current.right())
        if ahead < (1 if sideways else -4) or (sideways and aside > 0):
            continue
        score = ahead + 2.0 * aside
        if best is None or score < best[0]:
            best = (score, widget)
    return best[1] if best else None


def _gap(a1: int, a2: int, b1: int, b2: int) -> int:
    """The distance between two stretches, 0 where they overlap."""
    return max(0, a1 - b2, b1 - a2)
