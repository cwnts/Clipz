"""Lists of clips: the model behind them, how a card is drawn, and the shelf, the list and the grid that hold cards."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from PyQt6 import QtCore, QtGui, QtWidgets

from .. import catalog
from ..theme import PALETTE
from . import fonts, icons, motion
from .art import ArtStore
from .gameart import GameArt
from .marks import paint_medal
from .preview import PreviewPlayer
from .status import format_duration

Qt = QtCore.Qt
Clip = dict[str, Any]

GAP = 18  # between cards
RADIUS = 10.0  # corners of a thumbnail
WORDS = 56  # room for the two lines under a thumbnail
CLIP_ROLE = Qt.ItemDataRole.UserRole + 1

_LEFT = (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter).value
_RIGHT = (Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter).value
_CENTER = Qt.AlignmentFlag.AlignCenter.value
_WHITE = QtGui.QColor("#ffffff")


def edge(width: int) -> int:
    """The margin inside the content panel, shared by every page so headings and cards line up."""
    return 32 if width >= 1000 else 22


def card_size(width: int, target: int = 276) -> QtCore.QSize:
    """A 16:9 thumbnail that lets a whole number of cards fill the page."""
    usable = width - 2 * edge(width)
    columns = max(2, round((usable + GAP) / (target + GAP)))
    card = (usable - (columns - 1) * GAP) // columns
    return QtCore.QSize(card, round(card * 9 / 16))


def is_new(clip: Clip) -> bool:
    return not float(clip.get("viewed_at") or 0.0)


def describe(clip: Clip) -> str:
    """What a screen reader says for a card."""
    parts = [
        catalog.title_of(clip, game_known=True),
        catalog.game_of(clip),
        catalog.when(clip),
        f"{round(float(clip.get('duration_sec') or 0))} seconds",
        "favorite" if clip.get("favorite") else "",
        "not watched yet" if is_new(clip) else "",
    ]
    return ", ".join(part for part in parts if part)


def crop_to_fill(source: QtCore.QSize, width: float, height: float, down: float = 0.5) -> QtCore.QRectF:
    """The part of a `source` picture that fills width x height. `down` moves the crop from top (0) to bottom (1)."""
    scale = max(width / max(1, source.width()), height / max(1, source.height()))
    w, h = width / scale, height / scale
    return QtCore.QRectF((source.width() - w) / 2, (source.height() - h) * down, w, h)


# ------------------------------------------------------------------ model


@dataclass(frozen=True)
class Heading:
    """A line between the cards of a grid, such as the day they were saved."""

    text: str
    count: int


class ClipModel(QtCore.QAbstractListModel):
    """Clips and, in a grid, the headings between them. None stands for the room the page's own header takes."""

    def __init__(self, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self.rows: list[Clip | Heading | None] = []

    @staticmethod
    def _identity(row: Clip | Heading | None) -> Any:
        return int(row["id"]) if isinstance(row, dict) else row

    def set_rows(self, rows: list[Any]) -> bool:
        """Show `rows`. Returns False when they are the same ones, which keeps scrolling and focus as they are."""
        if [self._identity(row) for row in rows] == [self._identity(row) for row in self.rows]:
            self.rows = list(rows)
            if rows:
                self.dataChanged.emit(self.index(0), self.index(len(rows) - 1))
            return False
        self.beginResetModel()
        self.rows = list(rows)
        self.endResetModel()
        return True

    def clip(self, row: int) -> Clip | None:
        entry = self.rows[row] if 0 <= row < len(self.rows) else None
        return entry if isinstance(entry, dict) else None

    def row_of(self, clip_id: int) -> int:
        return next((n for n, row in enumerate(self.rows) if isinstance(row, dict) and int(row["id"]) == clip_id), -1)

    def first(self) -> int:
        return next((n for n, row in enumerate(self.rows) if isinstance(row, dict)), -1)

    def rowCount(self, parent: QtCore.QModelIndex = QtCore.QModelIndex()) -> int:  # noqa: B008, N802
        return 0 if parent.isValid() else len(self.rows)

    def flags(self, index: QtCore.QModelIndex) -> Qt.ItemFlag:
        if self.clip(index.row()) is None:
            return Qt.ItemFlag.NoItemFlags  # the arrow keys step over headings
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    def data(self, index: QtCore.QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        entry = self.rows[index.row()]
        if role == CLIP_ROLE:
            return entry
        if entry is None:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return entry.text if isinstance(entry, Heading) else catalog.title_of(entry, game_known=True)
        if role == Qt.ItemDataRole.AccessibleTextRole:
            return entry.text if isinstance(entry, Heading) else describe(entry)
        return None


# ------------------------------------------------------------------ moving thumbnails


class HoverPreview(QtCore.QObject):
    """Plays a clip silently inside its own thumbnail while the pointer rests on it."""

    changed = QtCore.pyqtSignal(bool)  # True while a preview is running

    _DELAY = 280
    _LEAD = 7.0  # seconds before the action, so there is something to wait for

    def __init__(self, art: ArtStore, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self.art = art
        self.enabled = True
        self._view: ClipView | None = None
        self._clip: Clip | None = None
        self._frame: QtGui.QImage | None = None
        self._share = 0.0
        self.player = PreviewPlayer(self, max_size=(512, 288))
        self.player.frame.connect(self._on_frame)
        self.player.finished.connect(self.stop)
        self.player.position_changed.connect(self._on_position)
        self._delay = QtCore.QTimer(self)
        self._delay.setSingleShot(True)
        self._delay.setInterval(self._DELAY)
        self._delay.timeout.connect(self._start)

    def offer(self, view: "ClipView", clip: Clip) -> None:
        """The pointer is on `clip`: play it unless it leaves again right away."""
        if self._view is view and self._clip is not None and int(self._clip["id"]) == int(clip["id"]):
            return
        self.stop()
        if self.enabled:
            self._view, self._clip = view, clip
            self._delay.start()

    def toggle(self, view: "ClipView", clip: Clip) -> None:
        """The keyboard's way to the same preview."""
        playing = self._view is view and self._clip is not None and int(self._clip["id"]) == int(clip["id"])
        self.stop()
        if not playing:
            self._view, self._clip = view, clip
            self._start()

    def stop(self) -> None:
        """Back to the still picture, and let go of the video file."""
        self._delay.stop()
        view, clip = self._view, self._clip
        if clip is None:
            return
        running = self._frame is not None or self.player.is_playing()
        self._view = self._clip = self._frame = None
        self._share = 0.0
        self.player.stop()
        if view is not None:
            view.refresh_clip(int(clip["id"]))
        if running:
            self.changed.emit(False)

    def clip(self) -> Clip | None:
        return self._clip

    def moving(self, view: Any, clip_id: int) -> tuple[QtGui.QImage, float] | None:
        """(current picture, how far through the clip) when `clip_id` is playing in `view`."""
        if self._frame is None or self._view is not view or self._clip is None or int(self._clip["id"]) != clip_id:
            return None
        return self._frame, self._share

    def _start(self) -> None:
        clip = self._clip
        if clip is None or self.art.is_missing(clip):
            return
        self.player.play(str(clip["filepath"]), max(0.0, catalog.key_moment(clip) - self._LEAD))
        self.changed.emit(True)

    def _on_frame(self, image: QtGui.QImage) -> None:
        if self._clip is None or self._view is None:
            return
        self._frame = image
        self._view.refresh_clip(int(self._clip["id"]))

    def _on_position(self, seconds: float) -> None:
        if self._clip is not None:
            self._share = min(1.0, seconds / max(0.1, float(self._clip.get("duration_sec") or 0.0)))


# ------------------------------------------------------------------ drawing


def paint_thumbnail(
    painter: QtGui.QPainter, rect: QtCore.QRect, clip: Clip, art: ArtStore, ratio: float, *,
    moving: tuple[QtGui.QImage, float] | None = None, focused: bool = False, hovered: bool = False, medal: float = 24.0,
) -> None:  # fmt: skip
    """The picture, how long the clip is, and the medal it earned. Under the pointer also how good the recording is."""
    area = QtCore.QRectF(rect)
    shape = QtGui.QPainterPath()
    shape.addRoundedRect(area, RADIUS, RADIUS)
    missing = art.is_missing(clip)
    picture = art.pixmap(clip, rect.width(), rect.height(), ratio, radius=RADIUS)
    if picture is None or missing:
        painter.fillPath(shape, QtGui.QColor(PALETTE["bg_elevated"]))
    if picture is not None:
        painter.setOpacity(0.3 if missing else 1.0)
        painter.drawPixmap(rect.topLeft(), picture)
        painter.setOpacity(1.0)
    if moving is not None:
        frame, share = moving
        painter.save()
        painter.setClipPath(shape)
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(area, frame, crop_to_fill(frame.size(), area.width(), area.height()))
        line = QtCore.QRectF(area.left(), area.bottom() - 3, area.width(), 3)
        painter.fillRect(line, QtGui.QColor(255, 255, 255, 70))
        painter.fillRect(QtCore.QRectF(line.left(), line.top(), line.width() * share, 3), _WHITE)
        painter.restore()

    inset = 8 if rect.width() >= 180 else 6
    foot = rect.bottom() + 1 - inset
    font = fonts.text(12.5 if rect.width() >= 180 else 12, 500, tabular=True)
    text = "File is missing" if missing else format_duration(float(clip.get("duration_sec") or 0.0))
    quality = catalog.quality(clip) if hovered and not missing else ""
    metrics = QtGui.QFontMetrics(font)
    width = metrics.horizontalAdvance(text) + 12
    pills = [(QtCore.QRectF(rect.right() + 1 - inset - width, foot - 20, width, 20), text)]
    if quality:
        pills.append((QtCore.QRectF(rect.left() + inset, rect.top() + inset, metrics.horizontalAdvance(quality) + 12, 20), quality))
    painter.setFont(font)
    for pill, words in pills:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QColor(14, 15, 17, 205))
        painter.drawRoundedRect(pill, 6, 6)
        painter.setPen(_WHITE)
        painter.drawText(pill, _CENTER, words)

    if not missing and catalog.medal(clip):
        centre = QtCore.QPointF(rect.left() + inset + medal / 2, foot - medal / 2)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QColor(14, 15, 17, 150))  # keeps the disc readable over a bright scene
        painter.drawEllipse(centre, medal / 2 + 2, medal / 2 + 2)
        paint_medal(painter, centre, medal, clip)
    if focused:
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QtGui.QPen(_WHITE, 3))
        painter.drawRoundedRect(area.adjusted(1.5, 1.5, -1.5, -1.5), RADIUS - 1.5, RADIUS - 1.5)
    elif hovered:
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 90), 1))
        painter.drawRoundedRect(area.adjusted(0.5, 0.5, -0.5, -0.5), RADIUS - 0.5, RADIUS - 0.5)


def paint_title(painter: QtGui.QPainter, x: int, y: int, width: int, clip: Clip, size: float = 15) -> None:
    """The title on one line of 20 px, with a green dot while the clip hasn't been watched."""
    font = fonts.text(size, 500)
    if is_new(clip):
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QColor(PALETTE["success"]))
        painter.drawEllipse(QtCore.QPointF(x + 4, y + 10.5), 3.5, 3.5)
        x, width = x + 15, width - 15
    text = QtGui.QFontMetrics(font).elidedText(
        catalog.title_of(clip, game_known=True), Qt.TextElideMode.ElideRight, max(0, width)
    )
    painter.setFont(font)
    painter.setPen(QtGui.QColor(PALETTE["text_primary"]))
    painter.drawText(QtCore.QRect(x, y, width, 20), _LEFT, text)


def paint_tool(painter: QtGui.QPainter, rect: QtCore.QRect, glyph: str, colour: str, *, hot: bool, over_picture: bool) -> None:
    """One of the small buttons that appear on a card under the pointer."""
    if hot or over_picture:
        fill = QtGui.QColor(PALETTE["control_hover"] if hot else PALETTE["bg_chrome"])
        fill.setAlpha(245 if hot else 215)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(QtCore.QRectF(rect), 8, 8)
    side = 17
    spot = rect.center() - QtCore.QPoint(side // 2 - 1, side // 2 - 1)
    painter.drawPixmap(spot, icons.pixmap(glyph, colour, side))


# ------------------------------------------------------------------ delegates


class CardDelegate(QtWidgets.QStyledItemDelegate):
    """A card: the thumbnail with title, game and time always underneath."""

    def __init__(self, art: ArtStore, games: GameArt, preview: HoverPreview | None = None) -> None:
        super().__init__()
        self.art, self.games, self.preview = art, games, preview
        self.card = QtCore.QSize(276, 155)
        self.game_known = False  # the whole list is about one game, so the cards don't repeat its name
        self.when: Callable[[Clip], str] = catalog.when_short
        self.header_size: Callable[[], QtCore.QSize] = QtCore.QSize

    # -------------------------------------------------------------- geometry

    def cell(self) -> QtCore.QSize:
        return QtCore.QSize(self.card.width() + GAP, self.card.height() + WORDS)

    def sizeHint(self, _option: Any, index: QtCore.QModelIndex) -> QtCore.QSize:  # noqa: N802
        return self.cell()

    def art_rect(self, cell: QtCore.QRect) -> QtCore.QRect:
        return QtCore.QRect(cell.topLeft(), self.card)

    def body(self, cell: QtCore.QRect) -> QtCore.QRect:
        """What belongs to the clip and reacts to the pointer; the gaps between cards don't."""
        return QtCore.QRect(cell.left(), cell.top(), self.card.width(), self.card.height() + 48)

    def tools(self, cell: QtCore.QRect) -> dict[str, QtCore.QRect]:
        picture = self.art_rect(cell)
        more = QtCore.QRect(picture.right() - 35, picture.top() + 7, 29, 29)
        return {"trim": more.translated(-66, 0), "star": more.translated(-33, 0), "more": more}

    def zone(self, cell: QtCore.QRect, spot: QtCore.QPoint) -> str:
        """What is under the pointer: a button's name, "clip", or '' for the gap."""
        if not self.body(cell).contains(spot):
            return ""
        return next((name for name, rect in self.tools(cell).items() if rect.contains(spot)), "clip")

    # -------------------------------------------------------------- painting

    def _state(self, option: QtWidgets.QStyleOptionViewItem, index: QtCore.QModelIndex) -> tuple[bool, str, bool]:
        """(pointer on this card, hot button, keyboard focus on this card)."""
        view = option.widget
        if not isinstance(view, ClipView):
            return False, "", False
        focused = bool(view.property("keyboard")) and view.hasFocus() and view.currentIndex() == index
        inside = view.hover_row() == index.row()
        return inside, view.hot_zone() if inside else "", focused

    def paint(self, painter: QtGui.QPainter, option: QtWidgets.QStyleOptionViewItem, index: QtCore.QModelIndex) -> None:
        clip = index.data(CLIP_ROLE)
        if not isinstance(clip, dict):
            return
        painter.save()
        painter.setRenderHints(QtGui.QPainter.RenderHint.Antialiasing | QtGui.QPainter.RenderHint.TextAntialiasing)
        ratio = painter.device().devicePixelRatioF()
        inside, hot, focused = self._state(option, index)
        rect = self.art_rect(option.rect)
        moving = self.preview.moving(option.widget, int(clip["id"])) if self.preview else None
        paint_thumbnail(painter, rect, clip, self.art, ratio, moving=moving, focused=focused, hovered=inside)
        self._paint_tools(painter, option.rect, clip, inside, hot, over_picture=True)

        y = rect.bottom() + 10
        paint_title(painter, rect.left(), y, rect.width(), clip)
        self._paint_place(painter, rect.left(), y + 21, rect.width(), clip, ratio)
        painter.restore()

    def _paint_tools(
        self, painter: QtGui.QPainter, cell: QtCore.QRect, clip: Clip, inside: bool, hot: str, *, over_picture: bool
    ) -> None:
        kept = bool(clip.get("favorite"))
        tools = self.tools(cell)
        star = ("star_filled", PALETTE["gold"]) if kept else ("star", "#ffffff")
        if inside:
            if "trim" in tools:
                paint_tool(painter, tools["trim"], "scissors", "#ffffff", hot=hot == "trim", over_picture=over_picture)
            paint_tool(painter, tools["star"], *star, hot=hot == "star", over_picture=over_picture)
            paint_tool(painter, tools["more"], "more", "#ffffff", hot=hot == "more", over_picture=over_picture)
        elif kept:
            paint_tool(painter, tools["more"], *star, hot=False, over_picture=over_picture)

    def _paint_place(self, painter: QtGui.QPainter, x: int, y: int, width: int, clip: Clip, ratio: float) -> None:
        """Which game on the left, when on the right."""
        when = self.when(clip)
        font = fonts.text(13, 400, tabular=True)
        metrics = QtGui.QFontMetrics(font)
        painter.setFont(font)
        if self.game_known:
            painter.setPen(QtGui.QColor(PALETTE["text_secondary"]))
            painter.drawText(QtCore.QRect(x, y, width, 18), _LEFT, metrics.elidedText(when, Qt.TextElideMode.ElideRight, width))
            return
        game = catalog.game_of(clip)
        taken = metrics.horizontalAdvance(when)
        room = width - taken - 14 - 23
        painter.drawPixmap(x, y + 1, self.games.icon(game, 16, ratio))
        painter.setPen(QtGui.QColor(PALETTE["text_secondary"]))
        painter.drawText(QtCore.QRect(x + 23, y, room, 18), _LEFT, metrics.elidedText(game, Qt.TextElideMode.ElideRight, room))
        painter.setPen(QtGui.QColor(PALETTE["text_muted"]))
        painter.drawText(QtCore.QRect(x + width - taken - 2, y, taken + 2, 18), _RIGHT, when)

    # -------------------------------------------------------------- help

    def helpEvent(  # noqa: N802
        self, event: QtGui.QHelpEvent, view: QtWidgets.QAbstractItemView,
        option: QtWidgets.QStyleOptionViewItem, index: QtCore.QModelIndex,
    ) -> bool:  # fmt: skip
        clip = index.data(CLIP_ROLE)
        words = ""
        if event.type() == QtCore.QEvent.Type.ToolTip and isinstance(clip, dict):
            zone = self.zone(option.rect, event.pos())
            if zone == "star":
                words = "Remove from favorites (S)" if clip.get("favorite") else "Add to favorites (S)"
            else:
                words = {"trim": "Trim (T)", "more": "More actions"}.get(zone, "")
        QtWidgets.QToolTip.showText(event.globalPos(), words, view)
        return True


class GridDelegate(CardDelegate):
    """Cards plus the headings between them."""

    HEADING = 58
    line: Callable[[], int] = staticmethod(lambda: 600)  # how wide a full line is

    def sizeHint(self, _option: Any, index: QtCore.QModelIndex) -> QtCore.QSize:  # noqa: N802
        entry = index.data(CLIP_ROLE)
        if isinstance(entry, dict):
            cell = self.cell()
            return QtCore.QSize(cell.width(), cell.height() + 14)
        if entry is None:
            return self.header_size()
        return QtCore.QSize(self.line(), self.HEADING)

    def paint(self, painter: QtGui.QPainter, option: QtWidgets.QStyleOptionViewItem, index: QtCore.QModelIndex) -> None:
        entry = index.data(CLIP_ROLE)
        if not isinstance(entry, Heading):
            super().paint(painter, option, index)
            return
        painter.save()
        painter.setRenderHint(QtGui.QPainter.RenderHint.TextAntialiasing)
        big, small = fonts.text(19, 700), fonts.text(14, 400)
        base = option.rect.bottom() - 21
        painter.setFont(big)
        painter.setPen(QtGui.QColor(PALETTE["text_primary"]))
        painter.drawText(option.rect.left(), base, entry.text)
        painter.setFont(small)
        painter.setPen(QtGui.QColor(PALETTE["text_muted"]))
        x = option.rect.left() + QtGui.QFontMetrics(big).horizontalAdvance(entry.text) + 12
        painter.drawText(x, base, f"{entry.count} clip{'' if entry.count == 1 else 's'}")
        painter.restore()


class RowDelegate(CardDelegate):
    """A clip as one row of a list: small thumbnail, title and time beside it."""

    PAD = 7
    _ROOMY = 340  # narrower than this, a third button leaves nothing of the title

    def __init__(self, art: ArtStore, games: GameArt, preview: HoverPreview | None = None, picture: int = 128) -> None:
        super().__init__(art, games, preview)
        self.card = QtCore.QSize(picture, round(picture * 9 / 16))
        self.when = catalog.clock_of
        self.width = 300
        self.trims = True  # offers to trim, where there is room for it

    def cell(self) -> QtCore.QSize:
        return QtCore.QSize(self.width, self.card.height() + 2 * self.PAD)

    def art_rect(self, cell: QtCore.QRect) -> QtCore.QRect:
        return QtCore.QRect(cell.topLeft() + QtCore.QPoint(self.PAD, self.PAD), self.card)

    def body(self, cell: QtCore.QRect) -> QtCore.QRect:
        return cell

    def tools(self, cell: QtCore.QRect) -> dict[str, QtCore.QRect]:
        more = QtCore.QRect(cell.right() - 36, cell.center().y() - 14, 29, 29)
        trim = {"trim": more.translated(-62, 0)} if self.trims and cell.width() >= self._ROOMY else {}
        return {**trim, "star": more.translated(-31, 0), "more": more}

    def paint(self, painter: QtGui.QPainter, option: QtWidgets.QStyleOptionViewItem, index: QtCore.QModelIndex) -> None:
        clip = index.data(CLIP_ROLE)
        if not isinstance(clip, dict):
            return
        painter.save()
        painter.setRenderHints(QtGui.QPainter.RenderHint.Antialiasing | QtGui.QPainter.RenderHint.TextAntialiasing)
        inside, hot, focused = self._state(option, index)
        view = option.widget
        current = isinstance(view, ClipView) and view.playing_id == int(clip["id"])
        if inside or current:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor(PALETTE["bg_elevated" if current else "bg_surface"]))
            painter.drawRoundedRect(QtCore.QRectF(option.rect), 12, 12)
        rect = self.art_rect(option.rect)
        moving = self.preview.moving(view, int(clip["id"])) if self.preview else None
        small = rect.width() < 120
        paint_thumbnail(
            painter, rect, clip, self.art, painter.device().devicePixelRatioF(),
            moving=moving, focused=focused, hovered=inside, medal=18 if small else 20,
        )  # fmt: skip
        x = rect.right() + 14
        tools = self.tools(option.rect)
        kept = bool(clip.get("favorite"))
        right = min(rect.left() for rect in tools.values()) if inside else tools["more"].left() if kept else option.rect.right() - self.PAD
        middle = rect.center().y()
        paint_title(painter, x, middle - 20, right - x - 4, clip, 14 if small else 15)
        painter.setFont(fonts.text(13, 400, tabular=True))
        painter.setPen(QtGui.QColor(PALETTE["text_secondary"]))
        line = "Playing now" if current else self.when(clip)
        line = painter.fontMetrics().elidedText(line, Qt.TextElideMode.ElideRight, right - x - 4)
        painter.drawText(QtCore.QRect(x, middle + 1, right - x - 4, 18), _LEFT, line)
        self._paint_tools(painter, option.rect, clip, inside, hot, over_picture=False)
        painter.restore()


# ------------------------------------------------------------------ views


class ClipView(QtWidgets.QListView):
    """What the shelf, the list and the grid share: the pointer, the keyboard and the actions on a clip."""

    chosen = QtCore.pyqtSignal(dict)
    starred = QtCore.pyqtSignal(dict)
    trim_requested = QtCore.pyqtSignal(dict)
    delete_requested = QtCore.pyqtSignal(dict)
    context = QtCore.pyqtSignal(dict, QtCore.QPoint)
    hovered = QtCore.pyqtSignal(dict)
    unhovered = QtCore.pyqtSignal()
    peeked = QtCore.pyqtSignal(dict)  # Space: play it right here

    # Qt already calls back into the view while it is being built.
    _hover_row = -1
    _hot = ""
    playing_id = -1

    def __init__(self, art: ArtStore, delegate: CardDelegate, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.model_ = ClipModel(self)
        self.setModel(self.model_)
        self.delegate = delegate
        delegate.setParent(self)
        self.setItemDelegate(delegate)
        self.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.NoSelection)
        self.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollMode(QtWidgets.QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMouseTracking(True)
        self.setAutoScroll(False)
        self.setStyleSheet("QListView{background:transparent;border:none;}")
        self.viewport().setAutoFillBackground(False)
        self._pressed: tuple[int, str] | None = None
        art.ready.connect(self._on_art)

    # -------------------------------------------------------------- content

    def show_rows(self, rows: list[Any]) -> bool:
        """Replace the content but stay on the same clip if it is still there."""
        current = self.current_clip()
        changed = self.model_.set_rows(rows)
        if changed:
            self._hover_row, self._hot = -1, ""
            row = self.model_.row_of(int(current["id"])) if current else -1
            if row >= 0:
                self.selectionModel().setCurrentIndex(
                    self.model_.index(row), QtCore.QItemSelectionModel.SelectionFlag.NoUpdate
                )
        return changed

    def refresh_clip(self, clip_id: int) -> None:
        row = self.model_.row_of(clip_id)
        if row >= 0:
            self.update(self.model_.index(row))

    def _on_art(self, clip_id: int) -> None:
        if self.isVisible():
            self.refresh_clip(clip_id)

    def current_clip(self) -> Clip | None:
        index = self.currentIndex()
        return self.model_.clip(index.row()) if index.isValid() else None

    def hover_row(self) -> int:
        return self._hover_row

    def hot_zone(self) -> str:
        return self._hot

    # -------------------------------------------------------------- pointer

    def _at(self, spot: QtCore.QPoint) -> tuple[int, str]:
        index = self.indexAt(spot)
        if not index.isValid() or self.model_.clip(index.row()) is None:
            return -1, ""
        zone = self.delegate.zone(self.visualRect(index), spot)
        return (index.row(), zone) if zone else (-1, "")

    def _set_hover(self, row: int, zone: str = "") -> None:
        if (row, zone) == (self._hover_row, self._hot):
            return
        before, self._hover_row, self._hot = self._hover_row, row, zone
        for changed in {before, row} - {-1}:
            self.update(self.model_.index(changed))
        if row == before:
            return
        if row < 0:
            self.viewport().unsetCursor()
            self.unhovered.emit()
        else:
            self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
            clip = self.model_.clip(row)
            if clip is not None:
                self.hovered.emit(clip)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        self._set_hover(*self._at(event.position().toPoint()))

    def leaveEvent(self, event: QtCore.QEvent) -> None:  # noqa: N802
        self._set_hover(-1)
        super().leaveEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        self._use_keyboard(False)
        found = self._at(event.position().toPoint())
        self._pressed = found if event.button() == Qt.MouseButton.LeftButton and found[0] >= 0 else None

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        pressed, self._pressed = self._pressed, None
        row, zone = self._at(event.position().toPoint())
        clip = self.model_.clip(row)
        if event.button() != Qt.MouseButton.LeftButton or pressed != (row, zone) or clip is None:
            return
        if zone == "star":
            self.starred.emit(clip)
        elif zone == "trim":
            self.trim_requested.emit(clip)
        elif zone == "more":
            button = self.delegate.tools(self.visualRect(self.model_.index(row)))["more"]
            self.context.emit(clip, self.viewport().mapToGlobal(button.bottomLeft() + QtCore.QPoint(0, 5)))
        else:
            self.chosen.emit(clip)

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        self.mousePressEvent(event)  # two quick clicks on the star are two clicks

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:  # noqa: N802
        if event.reason() == QtGui.QContextMenuEvent.Reason.Keyboard:
            clip = self.current_clip()
            if clip is not None:
                rect = self.delegate.art_rect(self.visualRect(self.currentIndex()))
                self.context.emit(clip, self.viewport().mapToGlobal(rect.center()))
            return
        clip = self.model_.clip(self._at(event.pos())[0])
        if clip is not None:
            self.context.emit(clip, event.globalPos())

    # -------------------------------------------------------------- keyboard

    def _use_keyboard(self, on: bool) -> None:
        """The white focus frame appears only once the arrow keys or Tab are really in use."""
        if bool(self.property("keyboard")) != on:
            self.setProperty("keyboard", on)
            self.viewport().update()

    def focusInEvent(self, event: QtGui.QFocusEvent) -> None:  # noqa: N802
        super().focusInEvent(event)
        if event.reason() in {Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason, Qt.FocusReason.OtherFocusReason}:
            if self.current_clip() is None and self.model_.first() >= 0:
                self.setCurrentIndex(self.model_.index(self.model_.first()))
            self._use_keyboard(True)
            if self.currentIndex().isValid():
                self.scrollTo(self.currentIndex())

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:  # noqa: N802
        clip = self.current_clip()
        key = event.key()
        if clip is not None:
            self._use_keyboard(True)
            action = {
                Qt.Key.Key_Return: self.chosen, Qt.Key.Key_Enter: self.chosen, Qt.Key.Key_Space: self.peeked,
                Qt.Key.Key_S: self.starred, Qt.Key.Key_T: self.trim_requested, Qt.Key.Key_Delete: self.delete_requested,
            }.get(key)  # fmt: skip
            if action is not None:
                action.emit(clip)
                return
        super().keyPressEvent(event)


class Strip(ClipView):
    """One horizontally scrolling line of cards that runs off the right side of the page."""

    step_out = QtCore.pyqtSignal(int)  # -1 / +1: arrow up or down leaves this shelf
    scrolled = QtCore.pyqtSignal()

    margin = 32
    _slide: QtCore.QVariantAnimation | None = None
    _target = 0

    def __init__(self, art: ArtStore, delegate: CardDelegate, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(art, delegate, parent)
        self.setFlow(QtWidgets.QListView.Flow.LeftToRight)
        self.setWrapping(False)
        self.setUniformItemSizes(True)
        self.horizontalScrollBar().valueChanged.connect(lambda _value: self.scrolled.emit())

    def horizontalOffset(self) -> int:  # noqa: N802
        return super().horizontalOffset() - self.margin

    def updateGeometries(self) -> None:  # noqa: N802
        super().updateGeometries()
        bar = self.horizontalScrollBar()
        content = max(0, self.model_.rowCount() * self.delegate.cell().width() - GAP)
        bar.setRange(0, max(0, content + 2 * self.margin - self.viewport().width()))
        bar.setPageStep(self.viewport().width())

    def per_page(self) -> int:
        usable = self.viewport().width() - 2 * self.margin + GAP
        return max(1, usable // max(1, self.delegate.cell().width()))

    def _goal(self) -> int:
        running = self._slide is not None and self._slide.state() == QtCore.QAbstractAnimation.State.Running
        return self._target if running else self.horizontalScrollBar().value()

    def slide_to(self, value: int, duration: int = 420) -> None:
        bar = self.horizontalScrollBar()
        value = max(0, min(value, bar.maximum()))
        if self._slide is not None:
            self._slide.stop()
        self._target = value
        self._slide = motion.animate(self, bar.value(), value, duration, bar.setValue, self.scrolled.emit, motion.IN_OUT)

    def page(self, direction: int) -> None:
        cell = self.delegate.cell().width()
        goal = self._goal() + direction * self.per_page() * cell
        self.slide_to(round(goal / cell) * cell)

    def scrollTo(self, index: QtCore.QModelIndex, _hint: Any = None) -> None:  # noqa: N802
        """Keep the focused card fully on screen, moving no more than needed."""
        cell = self.delegate.cell().width()
        left = index.row() * cell
        goal = self._goal()
        room = self.viewport().width() - 2 * self.margin
        if left < goal:
            self.slide_to(left, 240)
        elif left + cell - GAP > goal + room:
            self.slide_to(left + cell - GAP - room, 240)

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:  # noqa: N802
        """Sideways wheels, touchpads and Shift + wheel move the shelf; a normal wheel scrolls the page."""
        pixels, angle = event.pixelDelta(), event.angleDelta()
        sideways = abs(angle.x()) > abs(angle.y()) or bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if not sideways:
            event.ignore()
            return
        delta = (pixels.x() or pixels.y()) if not pixels.isNull() else (angle.x() or angle.y())
        bar = self.horizontalScrollBar()
        if self._slide is not None:
            self._slide.stop()
        bar.setValue(bar.value() - delta)
        event.accept()

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            self.step_out.emit(-1 if event.key() == Qt.Key.Key_Up else 1)
            return
        super().keyPressEvent(event)


class ClipList(ClipView):
    """Clips below each other, each as one row."""

    step_out = QtCore.pyqtSignal(int)

    def __init__(self, art: ArtStore, delegate: RowDelegate, parent: QtWidgets.QWidget | None = None, *, scrolls: bool = True) -> None:
        super().__init__(art, delegate, parent)
        self._scrolls = scrolls
        self.setUniformItemSizes(True)
        self.glide = motion.Glide(self.verticalScrollBar())
        self._float = FloatingBar(self) if scrolls else None

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        self.delegate.width = self.viewport().width()  # type: ignore[attr-defined]
        super().resizeEvent(event)
        if self._float is not None:
            self._float.place()
        self.scheduleDelayedItemsLayout()

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:  # noqa: N802
        if self._scrolls and self.verticalScrollBar().maximum() > 0:
            self.glide.wheel(event, self.viewport().height())
        else:
            event.ignore()

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:  # noqa: N802
        row = self.currentIndex().row()
        if event.key() == Qt.Key.Key_Down and row == self.model_.rowCount() - 1:
            self.step_out.emit(1)
        elif event.key() == Qt.Key.Key_Up and row <= 0:
            self.step_out.emit(-1)
        else:
            super().keyPressEvent(event)


class FloatingBar(QtWidgets.QScrollBar):
    """A vertical scroll bar drawn over a view instead of beside it, so it never takes room from the clips."""

    def __init__(self, view: QtWidgets.QAbstractScrollArea) -> None:
        super().__init__(Qt.Orientation.Vertical, view)
        self._view = view
        self._bar = view.verticalScrollBar()
        self._bar.rangeChanged.connect(self._sync)
        self._bar.valueChanged.connect(self.setValue)
        self.valueChanged.connect(self._bar.setValue)
        self.setSingleStep(60)
        self._sync(0, 0)

    def _sync(self, low: int, high: int) -> None:
        self.setPageStep(self._view.viewport().height())
        self.setRange(low, high)
        self.setVisible(high > low)
        self.raise_()

    def place(self) -> None:
        self.setGeometry(self._view.width() - 12, 4, 12, max(0, self._view.height() - 8))
        self.raise_()


class ClipGrid(ClipView):
    """Wrapping cards under day headings. The page's own header scrolls away with them."""

    margin = 32
    _header: QtWidgets.QWidget | None = None

    def __init__(self, art: ArtStore, delegate: GridDelegate, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(art, delegate, parent)
        delegate.line = self._line
        delegate.header_size = self._header_size
        self.setFlow(QtWidgets.QListView.Flow.LeftToRight)
        self.setWrapping(True)
        self.setResizeMode(QtWidgets.QListView.ResizeMode.Adjust)
        self.glide = motion.Glide(self.verticalScrollBar())
        self._float = FloatingBar(self)
        self.verticalScrollBar().rangeChanged.connect(lambda _low, _high: self.place_header())

    def _line(self) -> int:
        return max(1, self.viewport().width() - 2 * self.margin)

    # -------------------------------------------------------------- the page's header

    def set_header(self, header: QtWidgets.QWidget) -> None:
        """`header` needs height_for(width). It lives in the viewport, above the first row."""
        header.setParent(self.viewport())
        self._header = header
        header.show()

    def _header_size(self) -> QtCore.QSize:
        height = self._header.height_for(self.viewport().width()) if self._header is not None else 0  # type: ignore[attr-defined]
        return QtCore.QSize(self._line(), height)

    def place_header(self) -> None:
        if self._header is not None:
            self._header.setGeometry(0, -self.verticalOffset(), self.viewport().width(), self._header_size().height())

    def header_changed(self) -> None:
        """The header wants another height."""
        self.scheduleDelayedItemsLayout()
        self.place_header()

    def scrollContentsBy(self, dx: int, dy: int) -> None:  # noqa: N802
        super().scrollContentsBy(dx, dy)
        self.place_header()

    # -------------------------------------------------------------- layout

    def horizontalOffset(self) -> int:  # noqa: N802
        return -self.margin

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        self.margin = edge(self.width())
        self.delegate.card = card_size(self.width())
        super().resizeEvent(event)
        self._float.place()
        self.scheduleDelayedItemsLayout()
        self.place_header()

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:  # noqa: N802
        self.glide.wheel(event, self.viewport().height())


class GlidingScrollArea(QtWidgets.QScrollArea):
    """A page that scrolls smoothly under a floating scroll bar."""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.glide = motion.Glide(self.verticalScrollBar())
        self._float = FloatingBar(self)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._float.place()

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:  # noqa: N802
        self.glide.wheel(event, self.viewport().height())

    def bring_into_view(self, widget: QtWidgets.QWidget, spare: int = 24) -> None:
        inside = self.widget()
        if inside is None:
            return
        top = widget.mapTo(inside, QtCore.QPoint(0, 0)).y()
        view = self.viewport().height()
        now = self.glide.goal()
        if top - spare < now:
            self.glide.to(top - spare)
        elif top + widget.height() + spare > now + view:
            self.glide.to(min(top - spare, top + widget.height() + spare - view))


# ------------------------------------------------------------------ a shelf


class _Arrow(QtWidgets.QPushButton):
    """Pages a shelf. It greys out at the end instead of disappearing, so nothing jumps."""

    def __init__(self, direction: int, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("iconLink")
        self.setIcon(icons.icon("chevron_left" if direction < 0 else "chevron_right", "#ffffff", 18))
        self.setIconSize(QtCore.QSize(18, 18))
        self.setFixedSize(34, 32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # the arrow keys already move through the shelf
        self.setAccessibleName("Previous clips" if direction < 0 else "More clips")


class ShelfRow(QtWidgets.QWidget):
    """A titled line of cards: heading, "See all", the strip and the two arrows that page it."""

    see_all = QtCore.pyqtSignal(str)

    _HEAD = 44

    def __init__(
        self, shelf: catalog.Shelf, art: ArtStore, games: GameArt, preview: HoverPreview,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:  # fmt: skip
        super().__init__(parent)
        self.key = shelf.key
        self.strip = Strip(art, CardDelegate(art, games, preview), self)
        self.heading = QtWidgets.QLabel(self)
        self.heading.setObjectName("sectionTitle")
        self.more = QtWidgets.QPushButton("See all", self)
        self.more.setObjectName("textLink")
        self.more.setCursor(Qt.CursorShape.PointingHandCursor)
        self.more.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.more.clicked.connect(lambda: self.see_all.emit(self.key))
        self.left, self.right = _Arrow(-1, self), _Arrow(1, self)
        self.left.clicked.connect(lambda: self.strip.page(-1))
        self.right.clicked.connect(lambda: self.strip.page(1))
        self.strip.scrolled.connect(self._sync)
        self.strip.horizontalScrollBar().rangeChanged.connect(lambda _low, _high: self._sync())
        self.set_shelf(shelf)

    def set_shelf(self, shelf: catalog.Shelf) -> None:
        self.key = shelf.key
        self.heading.setText(shelf.title)
        self.strip.setAccessibleName(shelf.title)
        one_game = shelf.key.startswith("session:")
        self.strip.delegate.game_known = one_game
        self.strip.delegate.when = catalog.clock_of if one_game else catalog.when_short
        self.strip.show_rows(shelf.clips)
        self._layout()

    def height_for(self, width: int) -> int:
        """Hidden widgets get no resize events, so the page asks for the height instead of waiting for one."""
        return self._HEAD + card_size(width).height() + WORDS + 18

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._layout()

    def _layout(self) -> None:
        width = self.width()
        margin = edge(width)
        self.strip.margin = margin
        self.strip.delegate.card = card_size(width)
        self.heading.adjustSize()
        self.heading.move(margin, 6)
        self.right.move(width - margin - self.right.width() + 6, 3)
        self.left.move(self.right.x() - self.left.width() - 2, 3)
        self.more.adjustSize()
        self.more.move(margin + self.heading.width() + 8, 6 + (self.heading.height() - self.more.height()) // 2)
        self.strip.setGeometry(0, self._HEAD, width, self.strip.delegate.cell().height())
        self.strip.scheduleDelayedItemsLayout()
        self._sync()

    def _sync(self) -> None:
        bar = self.strip.horizontalScrollBar()
        scrolls = bar.maximum() > 0
        self.left.setVisible(scrolls)
        self.right.setVisible(scrolls)
        self.left.setEnabled(bar.value() > 0)
        self.right.setEnabled(bar.value() < bar.maximum())
