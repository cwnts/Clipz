"""Small messages in a corner of the screen while you play. They never take the keyboard, and clicks go through them."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Union

from PyQt6 import QtCore, QtGui, QtWidgets

from .. import catalog
from . import fonts, icons
from .marks import KEY_HEIGHT, key_width, paint_key, paint_medal
from .overlay_surface import CORNERS, Surface
from .overlay_widgets import Moves, begin, clipz_mark, ink, line_width, paint_line, paint_panel, shade

Qt = QtCore.Qt
_WRAP = Qt.TextFlag.TextWordWrap.value
_FLAGS = Qt.AlignmentFlag.AlignLeft.value | Qt.AlignmentFlag.AlignTop.value | _WRAP


Words = Union[str, "tuple[str, ...]"]  # plain words may wrap; a tuple is one line that can hold keys


@dataclass(eq=False)
class _Card:
    title: Words
    detail: Words
    key: str  # the hotkey behind it, shown in front
    clip: dict[str, Any]  # its medal is shown in front when it has one
    glyph: str  # else this icon, or the Clipz mark when it is empty
    tone: str
    passing: bool  # only says that something has begun; the result takes this card over
    timer: QtCore.QTimer
    width: float = 0.0
    height: float = 0.0
    slide: float = 0.0  # 0 outside the screen, 1 in place
    y: float = -1.0
    leaving: bool = False


class CornerMessages(QtWidgets.QWidget):
    MOST_WIDE = 440
    EDGE = 24  # distance from the edges of the screen
    GAP = 10
    MOST = 3

    def __init__(self, surface: Surface) -> None:
        super().__init__(None)
        self._surface = surface
        self._corner = "top-right"
        self._cards: list[_Card] = []  # the newest first
        self._moves = Moves(self)
        self.setWindowTitle("Clipz message")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.resize(self.MOST_WIDE + 2 * self.EDGE, 400)

    def set_corner(self, corner: str) -> None:
        corner = corner if corner in CORNERS else "top-right"
        if corner != self._corner:
            self._corner = corner
            self.clear()

    def titles(self) -> list[str]:
        """What is on screen right now, the newest first."""
        return ["".join(card.title) for card in self._cards if not card.leaving]

    # -------------------------------------------------------------- showing

    def show_message(
        self, title: Words, detail: Words = "", *, key: str = "", clip: dict[str, Any] | None = None,
        glyph: str = "", tone: str = "text_primary", passing: bool = False, seconds: float = 4.0,
    ) -> bool:  # fmt: skip
        if not self._surface.corners:
            return False
        newest = next((card for card in self._cards if not card.leaving), None)
        if newest is not None and newest.passing:  # "Saving your clip" becomes "Clip saved" instead of piling up
            card = newest
            card.title, card.detail, card.clip, card.glyph, card.tone, card.passing = title, detail, clip or {}, glyph, tone, passing
            card.key = key or card.key
        else:
            timer = QtCore.QTimer(self)
            timer.setSingleShot(True)
            card = _Card(title, detail, key, clip or {}, glyph, tone, passing, timer)
            timer.timeout.connect(lambda c=card: self._leave(c))
            self._cards.insert(0, card)
            for extra in [each for each in self._cards if not each.leaving][self.MOST :]:
                self._leave(extra)
        self._measure(card)
        card.timer.start(int(seconds * 1000))
        self._settle()
        self.setAccessibleName(". ".join(text for text in ("".join(title), "".join(detail)) if text))
        if not self.isVisible():
            self._surface.show_corner(self, self._corner)
        self._move(card, "slide", 1.0, 240)
        self.update()
        return True

    def clear(self) -> None:
        """Take everything away at once."""
        self._moves.stop_all()
        for card in self._cards:
            card.timer.deleteLater()
        self._cards.clear()
        if self.isVisible():
            self._surface.hide(self, give_back=False)

    def _leave(self, card: _Card) -> None:
        if card.leaving or card not in self._cards:
            return
        card.leaving = True
        card.timer.stop()
        self._move(card, "slide", 0.0, 200, lambda: self._gone(card))

    def _gone(self, card: _Card) -> None:
        if card in self._cards:
            self._cards.remove(card)
            card.timer.deleteLater()
        if self._cards:
            self._settle()
        elif self.isVisible():
            self._surface.hide(self, give_back=False)

    def _settle(self) -> None:
        """Give every card its place, the newest one closest to the corner."""
        offset = float(self.EDGE)
        for card in self._cards:
            goal = offset if self._corner.startswith("top") else self.height() - offset - card.height
            if card.y < 0:
                card.y = goal
            elif abs(card.y - goal) > 0.5:
                self._move(card, "y", goal, 200)
            offset += card.height + self.GAP

    def _move(self, card: _Card, what: str, goal: float, duration: int, done: Any = None) -> None:
        def step(value: float) -> None:
            setattr(card, what, value)
            self.update()

        self._moves.run(f"{what} {id(card)}", getattr(card, what), goal, duration, step, done)

    # -------------------------------------------------------------- size

    @staticmethod
    def _fonts(card: _Card) -> tuple[QtGui.QFont, QtGui.QFont]:
        return fonts.text(15, 700 if card.detail else 500), fonts.text(13, 400)

    @staticmethod
    def _front(card: _Card) -> int:
        """How wide the sign in front of the words is."""
        if card.key:
            return key_width(card.key)
        return 32 if catalog.medal(card.clip) or not card.glyph else 24

    @staticmethod
    def _size(words: Words, font: QtGui.QFont, room: float) -> QtCore.QSizeF:
        if not words:
            return QtCore.QSizeF(0, 0)
        metrics = QtGui.QFontMetricsF(font)
        if isinstance(words, str):
            box = metrics.boundingRect(QtCore.QRectF(0, 0, room, 400), _WRAP, words)
            return QtCore.QSizeF(box.width() + 1, box.height())
        return QtCore.QSizeF(line_width(font, words), max(float(KEY_HEIGHT), metrics.height()))

    def _measure(self, card: _Card) -> None:
        front = 16 + self._front(card) + 12
        room = self.MOST_WIDE - front - 18
        title, detail = (self._size(words, font, room) for words, font in zip((card.title, card.detail), self._fonts(card)))
        card.width = min(float(self.MOST_WIDE), front + max(title.width(), detail.width()) + 18)
        card.height = max(52.0, title.height() + detail.height() + (4 if card.detail else 0) + 26)

    # -------------------------------------------------------------- painting

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = begin(self)
        painter.setCompositionMode(QtGui.QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(event.rect(), Qt.GlobalColor.transparent)
        painter.setCompositionMode(QtGui.QPainter.CompositionMode.CompositionMode_SourceOver)
        for card in reversed(self._cards):
            self._paint_card(painter, card)

    def _paint_card(self, painter: QtGui.QPainter, card: _Card) -> None:
        away = (1.0 - card.slide) * (card.width + self.EDGE)
        x = self.width() - self.EDGE - card.width + away if self._corner.endswith("right") else self.EDGE - away
        body = QtCore.QRectF(x, card.y, card.width, card.height)
        paint_panel(painter, body, alpha=250)
        middle = body.center().y()
        front = self._front(card)
        x += 16
        if card.key:
            paint_key(painter, x, middle, card.key)
        elif paint_medal(painter, QtCore.QPointF(x + 16, middle), 32, card.clip):
            pass
        elif card.glyph:
            painter.drawPixmap(QtCore.QPointF(x, middle - 12), icons.pixmap(card.glyph, ink(card.tone), 24, 2.1))
        else:
            painter.drawPixmap(QtCore.QPointF(x, middle - 16), clipz_mark(32, self.devicePixelRatioF()))

        x += front + 12
        room = body.right() - 18 - x + 2
        big, small = self._fonts(card)
        title, detail = self._size(card.title, big, room), self._size(card.detail, small, room)
        y = middle - (title.height() + detail.height() + (4 if card.detail else 0)) / 2
        self._paint_words(painter, QtCore.QRectF(x, y, room, title.height()), card.title, big, shade("text_primary"))
        if card.detail:
            below = QtCore.QRectF(x, y + title.height() + 4, room, detail.height())
            self._paint_words(painter, below, card.detail, small, shade("text_secondary"))

    @staticmethod
    def _paint_words(
        painter: QtGui.QPainter, box: QtCore.QRectF, words: Words, font: QtGui.QFont, colour: QtGui.QColor
    ) -> None:
        if isinstance(words, str):
            painter.setFont(font)
            painter.setPen(colour)
            painter.drawText(box.adjusted(0, 0, 0, 4), _FLAGS, words)
        else:
            paint_line(painter, box.x(), box.center().y(), words, font, colour)
