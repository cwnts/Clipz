"""The two marks that recur all over Clipz: a hotkey drawn as a key, and the medal a play earned."""

from __future__ import annotations

from typing import Any

from PyQt6 import QtCore, QtGui, QtWidgets

from .. import catalog
from ..sysinfo import IS_MACOS
from ..theme import PALETTE
from . import fonts

Qt = QtCore.Qt

KEY_HEIGHT = 22
KEY_RADIUS = 6.0

_CENTER = Qt.AlignmentFlag.AlignCenter.value
_PORTABLE = QtGui.QKeySequence.SequenceFormat.PortableText
_NATIVE = QtGui.QKeySequence.SequenceFormat.NativeText
_MAC_NAMES = {"Ctrl": "⌘", "Alt": "⌥", "Shift": "⇧", "Meta": "⌃", "Backspace": "⌫", "Return": "↩", "Del": "⌦"}


# ------------------------------------------------------------------ keys


def key_text(sequence: str) -> str:
    """A hotkey the way this system writes it: "Alt+F6", or "⌥F6" on a Mac. '' when none is set."""
    return QtGui.QKeySequence(str(sequence or "").strip(), _PORTABLE).toString(_NATIVE)


def key_parts(sequence: str) -> list[str]:
    """The single keys of a hotkey, in the order they are held down: ["Alt", "Backspace"]."""
    text = QtGui.QKeySequence(str(sequence or "").strip(), _PORTABLE).toString(_PORTABLE)
    if not text:
        return []
    head, plus, last = text[:-1].rpartition("+")
    last += text[-1]  # the last key may itself be a plus sign
    parts = [*head.split("+"), last] if plus else [last]
    return [_MAC_NAMES.get(part, part) for part in parts] if IS_MACOS else parts


def _key_font() -> QtGui.QFont:
    return fonts.text(12.5, 500)


def key_width(key: str) -> int:
    return max(KEY_HEIGHT, QtGui.QFontMetrics(_key_font()).horizontalAdvance(key) + 14) if key else 0


def paint_key(painter: QtGui.QPainter, x: float, middle: float, key: str, *, on: str = "") -> None:
    """A key cap whose left edge is at `x`, centred on `middle`.

    On a filled button `on` names the palette colour of the button's own text, and the cap is drawn in that.
    """
    box = QtCore.QRectF(round(x) + 0.5, round(middle - KEY_HEIGHT / 2) + 0.5, key_width(key) - 1, KEY_HEIGHT - 1)
    ink = QtGui.QColor(PALETTE[on or "text_primary"])
    if on:
        line, fill = QtGui.QColor(ink), QtGui.QColor(ink)
        line.setAlpha(100)
        fill.setAlpha(20)
    else:
        line, fill = QtGui.QColor(PALETTE["border_strong"]), QtGui.QColor(PALETTE["bg_elevated"])
    painter.setPen(QtGui.QPen(line, 1.0))
    painter.setBrush(fill)
    painter.drawRoundedRect(box, KEY_RADIUS, KEY_RADIUS)
    painter.setFont(_key_font())
    painter.setPen(ink)
    painter.drawText(box, _CENTER, key)


class BigKeys(QtWidgets.QWidget):
    """A hotkey at the size of a real keyboard, for the page that teaches it."""

    _HEIGHT = 74
    _GAP = 12

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._keys: list[str] = []
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def set_sequence(self, sequence: str) -> None:
        keys = key_parts(sequence)
        if keys != self._keys:
            self._keys = keys
            self.setAccessibleName(key_text(sequence))
            self.resize(self.sizeHint())
            self.update()

    def _widths(self) -> list[int]:
        metrics = QtGui.QFontMetrics(fonts.text(25, 500))
        return [max(self._HEIGHT, metrics.horizontalAdvance(key) + 48) for key in self._keys]

    def sizeHint(self) -> QtCore.QSize:  # noqa: N802
        widths = self._widths()
        return QtCore.QSize(sum(widths) + self._GAP * max(0, len(widths) - 1), self._HEIGHT + 6)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = QtGui.QPainter(self)
        painter.setRenderHints(QtGui.QPainter.RenderHint.Antialiasing | QtGui.QPainter.RenderHint.TextAntialiasing)
        x = 0
        for key, width in zip(self._keys, self._widths()):
            body = QtCore.QRectF(x + 0.75, 0.75, width - 1.5, self._HEIGHT - 1.5)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor(PALETTE["border_strong"]))
            painter.drawRoundedRect(body.translated(0, 5), 14, 14)  # the side of the key, seen from slightly above
            painter.setPen(QtGui.QPen(QtGui.QColor(PALETTE["border_strong"]), 1.5))
            painter.setBrush(QtGui.QColor(PALETTE["bg_elevated"]))
            painter.drawRoundedRect(body, 14, 14)
            painter.setFont(fonts.text(25, 500))
            painter.setPen(QtGui.QColor(PALETTE["text_primary"]))
            painter.drawText(body, _CENTER, key)
            x += width + self._GAP


# ------------------------------------------------------------------ medals


def paint_disc(painter: QtGui.QPainter, centre: QtCore.QPointF, diameter: float, tier: str, number: int | str) -> None:
    disc = QtCore.QRectF(0, 0, diameter, diameter)
    disc.moveCenter(centre)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QtGui.QColor(PALETTE[tier]))
    painter.drawEllipse(disc)
    text = str(number)
    painter.setFont(fonts.text(diameter * (0.64 if len(text) == 1 else 0.54), 700, tabular=True))
    painter.setPen(QtGui.QColor(PALETTE["bg_base"]))
    painter.drawText(disc, _CENTER, text)


def paint_medal(painter: QtGui.QPainter, centre: QtCore.QPointF, diameter: float, clip: dict[str, Any]) -> bool:
    """The disc with the number of kills in it: gold, silver or bronze. False when this clip has none."""
    tier = catalog.medal(clip)
    if tier:
        paint_disc(painter, centre, diameter, tier, catalog.kills(clip))
    return bool(tier)


_TALLY = (("gold", 5, "with five kills or more"), ("silver", 4, "with four kills"), ("bronze", 3, "with three kills"))


class Tally(QtWidgets.QWidget):
    """How many of each medal a session or a game has earned."""

    _DISC = 20

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._won: list[tuple[str, int, str]] = []

    def set_clips(self, clips: list[dict[str, Any]]) -> None:
        tally = catalog.medals(clips)
        self._won = [(tier, number, str(tally[tier])) for tier, number, _words in _TALLY if tally[tier]]
        words = [f"{tally[tier]} {'play' if tally[tier] == 1 else 'plays'} {how}" for tier, _n, how in _TALLY if tally[tier]]
        self.setToolTip("\n".join(words))
        self.setAccessibleName(", ".join(words))
        self.setVisible(bool(self._won))
        self.resize(self.sizeHint())
        self.update()

    def _advance(self, count: str) -> int:
        return self._DISC + 7 + QtGui.QFontMetrics(fonts.text(15, 500)).horizontalAdvance(count) + 16

    def sizeHint(self) -> QtCore.QSize:  # noqa: N802
        return QtCore.QSize(sum(self._advance(count) for _tier, _number, count in self._won), 26)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = QtGui.QPainter(self)
        painter.setRenderHints(QtGui.QPainter.RenderHint.Antialiasing | QtGui.QPainter.RenderHint.TextAntialiasing)
        x = 0
        middle = self.height() / 2
        for tier, number, count in self._won:
            paint_disc(painter, QtCore.QPointF(x + self._DISC / 2, middle), self._DISC, tier, number)
            painter.setFont(fonts.text(15, 500, tabular=True))
            painter.setPen(QtGui.QColor(PALETTE["text_secondary"]))
            painter.drawText(
                QtCore.QRectF(x + self._DISC + 7, 0, 60, self.height()),
                (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter).value,
                count,
            )
            x += self._advance(count)
