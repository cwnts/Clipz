"""This session on one line. Every clip hangs from the moment it shows, and bookmarks sit on the line itself."""

from __future__ import annotations

import datetime as dt
from typing import Any

from PyQt6 import QtCore, QtGui, QtWidgets

from .. import catalog
from . import fonts, icons
from .art import ArtStore
from .marks import paint_medal
from .overlay_session import Sitting, moment_of
from .overlay_widgets import (
    PANEL_RADIUS,
    Control,
    IconButton,
    Key,
    Moves,
    begin,
    elided,
    focus_ring,
    ink,
    paint_line,
    shade,
    text_width,
)
from .status import format_duration, format_span

Qt = QtCore.Qt
Clip = dict[str, Any]

GAP = 14
_STEPS = (60, 120, 300, 600, 900, 1800, 3600, 7200, 14400)  # seconds between two times written over the line
_SHORTEST = 480.0  # a session of two minutes still gets a line that covers eight


def spread(centres: list[float], size: float, gap: float, low: float, high: float) -> list[float]:
    """Left edges for equally wide tiles: each as near to its (ascending) centre as possible without overlapping."""
    if not centres:
        return []
    pitch = size + gap
    # With the spacing taken out, "no overlap" is the same as "ascending": neighbours that break it share their average.
    groups: list[tuple[float, int]] = []
    for index, centre in enumerate(centres):
        total, count = centre - size / 2 - index * pitch, 1
        while groups and groups[-1][0] / groups[-1][1] > total / count:
            before, many = groups.pop()
            total, count = total + before, count + many
        groups.append((total, count))
    highest = max(low, high - size - (len(centres) - 1) * pitch)
    edges: list[float] = []
    for total, count in groups:
        base = min(max(total / count, low), highest)
        first = len(edges)
        edges += [base + (first + offset) * pitch for offset in range(count)]
    return edges


def empty_text(buffer_seconds: float, key: str) -> tuple[str, ...]:
    """What is said under the line before anything was saved."""
    if buffer_seconds <= 0:
        return ("No clips yet. Turn on the replay buffer to catch what just happened.",)
    kept = f"the last {format_span(buffer_seconds)}."
    if not key:
        return (f"No clips yet. After a good play, Save clip keeps {kept}",)
    return "No clips yet. After a good play, press ", Key(key), f" to keep {kept}"


class Tile(Control):
    """One clip: its picture with the length in the corner, and the title and time underneath."""

    WORDS = 46

    def __init__(self, clip: Clip, reel: "SessionReel") -> None:
        super().__init__("", reel)
        self._reel = reel
        self.clip = clip
        self.spot = 0.0  # left edge, before scrolling
        self.shown = 1.0  # 0 while the line has not reached this clip yet
        self.set_clip(clip)
        self.clicked.connect(lambda: reel.chosen.emit(self.clip))

    def clip_id(self) -> int:
        return int(self.clip["id"])

    def set_clip(self, clip: Clip) -> None:
        self.clip = clip
        seconds = round(float(clip.get("duration_sec") or 0.0))
        parts = [catalog.title_of(clip), catalog.game_of(clip), catalog.when(clip), f"{seconds} seconds"]
        if clip.get("favorite"):
            parts.append("in Favorites")
        if not float(clip.get("viewed_at") or 0.0):
            parts.append("new")
        self.setAccessibleName("Watch " + ", ".join(dict.fromkeys(part for part in parts if part)))
        self.update()

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:  # noqa: N802
        self._reel.point_at(self)
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:  # noqa: N802
        self._reel.point_at(None)
        super().leaveEvent(event)

    def focusInEvent(self, event: QtGui.QFocusEvent) -> None:  # noqa: N802
        self._reel.bring_into_view(self)
        self._reel.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event: QtGui.QFocusEvent) -> None:  # noqa: N802
        self._reel.update()
        super().focusOutEvent(event)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self._reel.step(self, -1 if event.key() == Qt.Key.Key_Left else 1)
        else:
            super().keyPressEvent(event)

    # -------------------------------------------------------------- painting

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        if self.shown <= 0.0:
            return
        clip, art = self.clip, self._reel.art
        painter = begin(self)
        painter.setOpacity(self.shown)
        rect = QtCore.QRect(0, 0, self.width(), self.height() - self.WORDS)
        frame = QtCore.QRectF(rect)
        missing = art.is_missing(clip)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(shade("bg_elevated"))
        painter.drawRoundedRect(frame, PANEL_RADIUS, PANEL_RADIUS)
        picture = art.pixmap(clip, rect.width(), rect.height(), self.devicePixelRatioF(), radius=PANEL_RADIUS)
        if picture is not None:
            painter.setOpacity(self.shown * (0.35 if missing else 1.0))
            painter.drawPixmap(rect.topLeft(), picture)
            painter.setOpacity(self.shown)
        self._paint_marks(painter, frame)

        playing = self.clip_id() == self._reel.playing_id
        if playing:
            self._paint_progress(painter, frame)
        elif self.hot() and not missing:
            disc = QtCore.QRectF(0, 0, 44, 44)
            disc.moveCenter(frame.center())
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(shade("bg_base", 215))
            painter.drawEllipse(disc)
            painter.drawPixmap(QtCore.QPointF(disc.left() + 13, disc.top() + 12), icons.pixmap("play", ink("text_primary"), 20))
        if self.hasFocus():
            focus_ring(painter, frame, PANEL_RADIUS)
        elif playing or self._reel.is_lit(self):
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QtGui.QPen(shade("text_primary", 235 if playing else 150), 1.6))
            painter.drawRoundedRect(frame.adjusted(0.8, 0.8, -0.8, -0.8), PANEL_RADIUS - 0.8, PANEL_RADIUS - 0.8)
        self._paint_words(painter, rect.height(), missing)

    def _paint_marks(self, painter: QtGui.QPainter, frame: QtCore.QRectF) -> None:
        length = format_duration(float(self.clip.get("duration_sec") or 0.0))
        font = fonts.text(12, 700, tabular=True)
        badge = QtCore.QRectF(0, 0, text_width(font, length) + 12, 20)
        badge.moveBottomRight(QtCore.QPointF(frame.right() - 8, frame.bottom() - 8))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(shade("bg_base", 210))
        painter.drawRoundedRect(badge, 6, 6)
        painter.setFont(font)
        painter.setPen(shade("text_primary"))
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter.value, length)
        if self.clip.get("favorite"):
            disc = QtCore.QRectF(frame.right() - 32, 8, 24, 24)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(shade("bg_base", 210))
            painter.drawEllipse(disc)
            star = icons.pixmap("star_filled", ink("text_primary"), 14, 2.0)
            painter.drawPixmap(QtCore.QPointF(disc.left() + 5, disc.top() + 4.5), star)

    def _paint_progress(self, painter: QtGui.QPainter, frame: QtCore.QRectF) -> None:
        painter.save()
        shape = QtGui.QPainterPath()
        shape.addRoundedRect(frame, PANEL_RADIUS, PANEL_RADIUS)
        painter.setClipPath(shape)
        painter.fillRect(QtCore.QRectF(0, frame.height() - 4, frame.width(), 4), shade("text_primary", 80))
        painter.fillRect(QtCore.QRectF(0, frame.height() - 4, frame.width() * self._reel.playing_part, 4), shade("text_primary"))
        painter.restore()

    def _paint_words(self, painter: QtGui.QPainter, top: int, missing: bool) -> None:
        clip = self.clip
        x = 2.0
        if paint_medal(painter, QtCore.QPointF(x + 9, top + 17), 18, clip):
            x += 25
        font = fonts.text(14, 700)
        painter.setFont(font)
        painter.setPen(shade("text_primary"))
        name = catalog.title_of(clip, game_known=self._reel.game == catalog.game_of(clip))
        painter.drawText(QtCore.QPointF(x, top + 22), elided(font, name, self.width() - x))
        font = fonts.text(12.5, 400, tabular=True)
        painter.setFont(font)
        painter.setPen(shade("text_secondary"))
        when = "The file is missing" if missing else catalog.clock_of(clip)
        painter.drawText(QtCore.QPointF(2, top + 41), when)
        if not float(clip.get("viewed_at") or 0.0) and not missing:
            painter.setFont(fonts.text(12.5, 700))
            painter.setPen(shade("success"))
            painter.drawText(QtCore.QPointF(2 + text_width(font, when) + 9, top + 41), "New")


class SessionReel(QtWidgets.QWidget):
    chosen = QtCore.pyqtSignal(dict)
    tiles_changed = QtCore.pyqtSignal()

    PAD = 28
    _HEAD = 42  # the times over the line, and the line
    _CORD = 20  # the thread between the line and a picture

    def __init__(self, art: ArtStore, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.art = art
        self.game = ""
        self.playing_id = -1
        self.playing_part = 0.0
        self._empty: tuple[str, ...] = ()
        self._folded = False  # only the line, to leave room for the player on a small screen
        self._sitting: Sitting | None = None
        self._tiles: list[Tile] = []
        self._picture = QtCore.QSize(212, 119)
        self._hot: Tile | None = None
        self._note: tuple[str, float] | None = None  # what to say about the spot under the pointer, and its moment
        self._drawn = 1.0  # how much of the line has been drawn since the overlay opened
        self._scroll = 0.0
        self._most = 0.0  # the furthest scroll position
        self._buffer = 0.0
        self._cut = 0.0
        self._recording: float | None = None
        self._moves = Moves(self)
        self.setMouseTracking(True)
        self.left = IconButton("chevron_left", "Earlier clips", self, size=34, icon=20, filled=True)
        self.right = IconButton("chevron_right", "Later clips", self, size=34, icon=20, filled=True)
        for button, direction in ((self.left, -1), (self.right, 1)):
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # the arrow keys already walk through the clips
            button.clicked.connect(lambda _checked=False, d=direction: self._page(d))
            button.hide()
        art.ready.connect(self._on_art)

    # -------------------------------------------------------------- content

    def set_sitting(self, sitting: Sitting | None) -> None:
        """Show a session. Tiles that were there already stay, so a new clip slides in between them."""
        self._sitting = sitting
        self.game = sitting.game if sitting else ""
        self.setAccessibleName("Clips from this session" if sitting and sitting.live else "Clips from your last session")
        old = {tile.clip_id(): tile for tile in self._tiles}
        tiles: list[Tile] = []
        fresh: list[Tile] = []
        for clip in sitting.clips if sitting else []:
            tile = old.pop(int(clip["id"]), None)
            if tile is None:
                tile = Tile(clip, self)
                fresh.append(tile)
            elif tile.clip != clip:
                tile.set_clip(clip)
            tiles.append(tile)
        for tile in old.values():
            if tile is self._hot:
                self._hot = None
            tile.hide()
            tile.deleteLater()
        if tiles != self._tiles:
            was = {id(tile): tile.spot for tile in tiles if tile not in fresh}
            self._tiles = tiles
            self._place()
            for tile in tiles:
                tile.setVisible(not self._folded)
            if fresh and self.isVisible():
                self._welcome(fresh, was)
            self.left.raise_()
            self.right.raise_()
            self.tiles_changed.emit()
        self.update()

    def set_empty_text(self, text: tuple[str, ...]) -> None:
        if text != self._empty:
            self._empty = text
            self.update()

    def set_now(self, now: float, *, buffer: float, cut: float, recording: float | None) -> None:
        """Move the present along. `buffer` is how many seconds can be saved, 0 while nothing is being kept.

        `cut` is when the overlay opened, if recordings show it: what was recorded since then is of no use.
        """
        self._buffer, self._cut, self._recording = buffer, cut, recording
        if self._sitting is not None and self._sitting.live:
            self._sitting.end = now
            if "welcome" not in self._moves:
                self._place()
        self.update()

    def set_playing(self, clip_id: int, part: float = 0.0) -> None:
        """Which clip is on (-1 for none), and how far it is from 0 to 1."""
        changed = clip_id != self.playing_id
        touched = {clip_id, self.playing_id}
        self.playing_id, self.playing_part = clip_id, part
        for tile in self._tiles:
            if tile.clip_id() in touched:
                tile.update()
        if changed:
            self.update()

    def set_folded(self, folded: bool) -> None:
        if folded != self._folded:
            self._folded = folded
            for tile in self._tiles:
                tile.setVisible(not folded)
            self._arrange()

    def tiles(self) -> list[Tile]:
        return list(self._tiles)

    def neighbour(self, clip_id: int, direction: int) -> Clip | None:
        """The clip before (-1) or after (1) this one, or None at the ends."""
        row = next((i for i, tile in enumerate(self._tiles) if tile.clip_id() == clip_id), None)
        if row is None or not 0 <= row + direction < len(self._tiles):
            return None
        return self._tiles[row + direction].clip

    def is_lit(self, tile: Tile) -> bool:
        return tile is self._hot or tile.hasFocus() or tile.clip_id() == self.playing_id

    def _on_art(self, clip_id: int) -> None:
        if self.isVisible():
            for tile in self._tiles:
                if tile.clip_id() == clip_id:
                    tile.update()

    # -------------------------------------------------------------- size and place

    def height_for(self, width: int) -> int:
        """How tall the reel is in a window of this width. Also settles how large its pictures are."""
        across = max(176.0, min(width * 0.115, 300.0))
        self._picture = QtCore.QSize(round(across), round(across * 9 / 16))
        if self._folded:
            return self._HEAD + 20
        if self._sitting is None:
            return 62  # no line either, only a sentence
        if not self._tiles:
            return self._HEAD + 52
        return self._HEAD + self._CORD + self._picture.height() + Tile.WORDS + 6

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._place(to_the_end=event.size().width() != event.oldSize().width())

    def _line(self) -> tuple[float, float, float]:
        """(left end, right end, y) of the line."""
        return float(self.PAD), float(self.width() - self.PAD), float(self._HEAD)

    def _span(self) -> tuple[float, float]:
        if self._sitting is None:
            return 0.0, 1.0
        start, end = self._sitting.start, self._sitting.end
        return (min(start, end - _SHORTEST), end) if self._sitting.live else (start, max(end, start + 1.0))

    def _x(self, moment: float) -> float:
        left, right, _y = self._line()
        start, end = self._span()
        return left + (min(max(moment, start), end) - start) / (end - start) * (right - left)

    def _stretch(self, clip: Clip) -> tuple[float, float]:
        """Where a clip's piece of the line starts and ends: to scale, but never too small to see."""
        first, last = (self._x(moment) for moment in moment_of(clip))
        if last - first < 10:
            middle = (first + last) / 2
            first, last = middle - 5, middle + 5
        return first, last

    def _middle(self, tile: Tile) -> float:
        return sum(self._stretch(tile.clip)) / 2

    def _kept(self) -> tuple[float, float] | None:
        """The stretch of time that "Save clip" would keep."""
        if self._sitting is None or not self._sitting.live or self._buffer <= 0:
            return None
        first = max(self._sitting.end - self._buffer, self._sitting.start)
        last = min(self._cut or self._sitting.end, self._sitting.end)
        return (first, last) if last > first else None

    def _place(self, *, to_the_end: bool = False) -> None:
        """Hang the tiles. When they don't fit side by side the row scrolls, starting at its newest end."""
        count = len(self._tiles)
        if count:
            left, right, _y = self._line()
            room = right - left
            across = float(self._picture.width())
            if (across + GAP) * count - GAP > room:  # first make them a little smaller
                across = max(across * 0.82, (room + GAP) / count - GAP)
            size = QtCore.QSize(int(across), round(across * 9 / 16) + Tile.WORDS)
            was_at_end = self._scroll >= self._most - 1
            self._most = max(0.0, (size.width() + GAP) * count - GAP - room)
            if self._most > 0:
                edges = [left + index * (size.width() + GAP) for index in range(count)]
                self._scroll = self._most if to_the_end or was_at_end else min(self._scroll, self._most)
            else:
                self._scroll = 0.0
                edges = spread([self._middle(tile) for tile in self._tiles], size.width(), GAP, left, right)
            for tile, edge in zip(self._tiles, edges):
                tile.resize(size)
                tile.spot = edge
        self._arrange()

    def _arrange(self) -> None:
        top = self._HEAD + self._CORD
        for tile in self._tiles:
            tile.move(round(tile.spot - self._scroll), top + round((1.0 - tile.shown) * 8))
        middle = top + (self._picture.height() - self.left.height()) // 2
        self.left.move(8, middle)
        self.right.move(self.width() - self.right.width() - 8, middle)
        self.left.setVisible(not self._folded and bool(self._tiles) and self._scroll > 1)
        self.right.setVisible(not self._folded and bool(self._tiles) and self._scroll < self._most - 1)
        self.update()

    # -------------------------------------------------------------- movement

    def draw_in(self) -> None:
        """The line runs from the start of the session to now, and the clips appear as it passes them."""
        def step(value: float) -> None:
            left, right, _y = self._line()  # asked every time: the window may still be finding its size
            self._drawn = value
            front = left + (right - left + 90) * value
            for tile in self._tiles:
                shown = min(1.0, max(0.0, (front - self._middle(tile)) / 90))
                if shown != tile.shown:
                    tile.shown = shown
                    tile.update()
            self._arrange()

        self._moves.run("draw", 0.0, 1.0, 420, step)

    def _welcome(self, fresh: list[Tile], was: dict[int, float]) -> None:
        """A clip that was just saved: the others make room and it fades in."""
        goals = {id(tile): tile.spot for tile in self._tiles}

        def step(value: float) -> None:
            for tile in self._tiles:
                goal = goals.get(id(tile), tile.spot)
                start = was.get(id(tile), goal)
                tile.spot = start + (goal - start) * value
                if tile in fresh:
                    tile.shown = value
                    tile.update()
            self._arrange()

        self._moves.run("welcome", 0.0, 1.0, 300, step)

    def rest(self) -> None:
        """Stop everything that moves; the overlay has closed."""
        self._moves.stop_all()
        self._drawn = 1.0
        for tile in self._tiles:
            tile.shown = 1.0
        self._hot, self._note = None, None

    def _scroll_to(self, value: float, duration: int = 300) -> None:
        def step(position: float) -> None:
            self._scroll = position
            self._arrange()

        self._moves.run("scroll", self._scroll, max(0.0, min(value, self._most)), duration, step)

    def _page(self, direction: int) -> None:
        self._scroll_to(self._scroll + direction * (self.width() - 2 * self.PAD) * 0.85, 400)

    def bring_into_view(self, tile: Tile) -> None:
        left, right, _y = self._line()
        if tile.spot - self._scroll < left - 1:
            self._scroll_to(tile.spot - left)
        elif tile.spot + tile.width() - self._scroll > right + 1:
            self._scroll_to(tile.spot + tile.width() - right)

    def step(self, tile: Tile, direction: int) -> None:
        """Left and right walk from clip to clip."""
        row = self._tiles.index(tile) + direction
        if 0 <= row < len(self._tiles):
            self._tiles[row].setFocus(Qt.FocusReason.TabFocusReason)

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:  # noqa: N802
        if self._most <= 0 or self._folded:
            event.ignore()
            return
        self._moves.stop("scroll")
        pixels, angle = event.pixelDelta(), event.angleDelta()
        delta = (pixels.x() or pixels.y()) if not pixels.isNull() else (angle.x() or angle.y())
        self._scroll = max(0.0, min(self._scroll - delta, self._most))
        self._arrange()
        event.accept()

    # -------------------------------------------------------------- pointing at things

    def point_at(self, tile: Tile | None) -> None:
        if tile is self._hot:
            return
        previous, self._hot = self._hot, tile
        for each in (previous, tile):
            if each is not None:
                each.update()
        self.update()

    def _under(self, position: QtCore.QPointF) -> tuple[Tile | None, tuple[str, float] | None]:
        """What the pointer is on: a clip's piece of the line, or something worth a word."""
        _left, _right, y = self._line()
        sitting = self._sitting
        if sitting is None or abs(position.y() - y) > 13:
            return None, None
        for mark in sitting.bookmarks:
            moment = float(mark["created_at"])
            if abs(position.x() - self._x(moment)) <= 8:
                label = str(mark.get("label") or "")
                name = "Bookmark" if label in ("", "Highlight") else label
                return None, (f"{name} at {_clock(moment)}", moment)
        nearest: tuple[float, Tile] | None = None
        for tile in self._tiles:
            first, last = self._stretch(tile.clip)
            away = max(first - position.x(), position.x() - last, 0.0)
            if away <= 6 and (nearest is None or away < nearest[0]):
                nearest = (away, tile)
        if nearest is not None:
            tile = nearest[1]
            if not self._folded:
                return tile, None  # its own picture lights up
            title = catalog.title_of(tile.clip, game_known=True)
            return tile, (f"{title} at {catalog.clock_of(tile.clip)}", sum(moment_of(tile.clip)) / 2)
        kept = self._kept()
        if kept is not None and self._x(kept[0]) - 4 <= position.x() <= self._x(kept[1]) + 10:
            return None, ("Save clip keeps this part", sum(kept) / 2)
        return None, None

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        tile, note = self._under(event.position())
        self.setCursor(Qt.CursorShape.PointingHandCursor if tile is not None else Qt.CursorShape.ArrowCursor)
        if tile is not self._hot:
            self.point_at(tile)
            if tile is not None and not self._folded:
                self.bring_into_view(tile)
        if note != self._note:
            self._note = note
            self.update()

    def leaveEvent(self, event: QtCore.QEvent) -> None:  # noqa: N802
        self.point_at(None)
        if self._note is not None:
            self._note = None
            self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        tile, _note = self._under(event.position())
        if tile is not None and event.button() == Qt.MouseButton.LeftButton:
            self.chosen.emit(tile.clip)
        event.accept()

    # -------------------------------------------------------------- painting

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        sitting = self._sitting
        painter = begin(self)
        left, right, y = self._line()
        if not self._tiles and not self._folded and self._empty:
            middle = y + 29 if sitting else self.height() / 2 + 2
            paint_line(painter, left, middle, self._empty, fonts.text(15, 400), shade("text_primary", 225))
        if sitting is None:
            return
        painter.save()
        if self._drawn < 1.0:
            painter.setClipRect(QtCore.QRectF(0, 0, left + (right - left) * self._drawn, self.height()))
        if not self._folded:
            for tile in self._tiles:
                self._paint_cord(painter, tile, y)
        self._paint_line(painter, sitting, y)
        for mark in sitting.bookmarks:
            self._paint_bookmark(painter, self._x(float(mark["created_at"])), y)
        painter.restore()
        if self._note is None:
            self._paint_times(painter, sitting, y)
        else:
            self._paint_note(painter, self._note[0], self._x(self._note[1]), y)

    def _paint_line(self, painter: QtGui.QPainter, sitting: Sitting, y: float) -> None:
        painter.setPen(Qt.PenStyle.NoPen)

        def bar(first: float, last: float, thick: float, colour: QtGui.QColor) -> None:
            x1, x2 = self._x(first), self._x(last)
            painter.setBrush(colour)
            painter.drawRoundedRect(QtCore.QRectF(x1, y - thick / 2, max(3.0, x2 - x1), thick), thick / 2, thick / 2)

        bar(sitting.start, sitting.end, 4, shade("text_primary", 70))
        kept = self._kept()
        if kept is not None:
            bar(*kept, 4, shade("text_primary", 235))
        recording = sitting.live and self._recording is not None
        if recording:
            bar(max(float(self._recording or 0.0), sitting.start), sitting.end, 6, shade("accent"))
        for tile in self._tiles:
            first, last = self._stretch(tile.clip)
            thick = 14 if self.is_lit(tile) else 10
            painter.setBrush(shade("bg_surface"))  # a gap keeps neighbouring clips apart
            painter.drawRoundedRect(QtCore.QRectF(first - 1.5, y - thick / 2 - 1.5, last - first + 3, thick + 3), 5, 5)
            painter.setBrush(shade(catalog.medal(tile.clip) or "text_primary"))
            painter.drawRoundedRect(QtCore.QRectF(first, y - thick / 2, last - first, thick), 3.5, 3.5)
        if sitting.live:
            painter.setBrush(shade("accent" if recording else "text_primary"))
            painter.drawEllipse(QtCore.QPointF(self._x(sitting.end), y), 6, 6)

    def _paint_cord(self, painter: QtGui.QPainter, tile: Tile, y: float) -> None:
        left, right, _y = self._line()
        x2 = tile.x() + tile.width() / 2
        if tile.shown < 1.0 or x2 < left or x2 > right:
            return
        if self._most > 0 and not self.is_lit(tile):
            return  # with so many clips that they scroll, the cords would only be a tangle
        x1 = self._middle(tile)
        top, bottom = y + 5.0, float(self._HEAD + self._CORD)
        lit = self.is_lit(tile)
        path = QtGui.QPainterPath(QtCore.QPointF(x1, top))
        bend = (bottom - top) * 0.6
        path.cubicTo(QtCore.QPointF(x1, top + bend), QtCore.QPointF(x2, bottom - bend), QtCore.QPointF(x2, bottom))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QtGui.QPen(shade("text_primary", 240 if lit else 90), 1.8 if lit else 1.2))
        painter.drawPath(path)

    @staticmethod
    def _paint_bookmark(painter: QtGui.QPainter, x: float, y: float) -> None:
        w, h = 5.0, 8.0
        corners = [(-w, -h), (w, -h), (w, h), (0.0, h * 0.42), (-w, h)]
        painter.setPen(QtGui.QPen(shade("bg_surface"), 2.4))
        painter.setBrush(shade("text_primary"))
        painter.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(x + dx, y + dy) for dx, dy in corners]))

    def _paint_times(self, painter: QtGui.QPainter, sitting: Sitting, y: float) -> None:
        """Clock times over the line, as many as fit comfortably."""
        left, right, _y = self._line()
        start, end = self._span()

        def write(x: float, text: str, part: float) -> None:
            """`part` is how much of the text lies to the left of x."""
            width = text_width(painter.font(), text)
            painter.drawText(QtCore.QPointF(x - width * part, y - 14), text)

        painter.setFont(fonts.text(12.5, 400, tabular=True))
        painter.setPen(shade("text_secondary"))
        first = max(self._x(sitting.start), left)
        if right - first > 110:
            write(first, _clock(sitting.start), 0.0)
        per_pixel = (end - start) / max(1.0, right - left)
        step = next((each for each in _STEPS if each / per_pixel >= 170), _STEPS[-1])
        midnight = dt.datetime.fromtimestamp(start).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        moment = midnight + (int((start - midnight) // step) + 1) * step
        while moment < end:
            x = self._x(moment)
            if x - first > 110 and right - x > 100:
                write(x, _clock(moment), 0.5)
            moment += step
        painter.setFont(fonts.text(12.5, 700, tabular=True))
        painter.setPen(shade("text_primary"))
        write(right, "Now" if sitting.live else _clock(sitting.end), 1.0)

    def _paint_note(self, painter: QtGui.QPainter, text: str, x: float, y: float) -> None:
        font = fonts.text(13, 500)
        width = text_width(font, text) + 20
        box = QtCore.QRectF(min(max(x - width / 2, 6.0), self.width() - width - 6.0), y - 32, width, 22)
        painter.setPen(QtGui.QPen(shade("border_strong"), 1.0))
        painter.setBrush(shade("bg_elevated"))
        painter.drawRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)
        painter.setFont(font)
        painter.setPen(shade("text_primary"))
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter.value, text)


def _clock(moment: float) -> str:
    return catalog.clock(dt.datetime.fromtimestamp(moment))
