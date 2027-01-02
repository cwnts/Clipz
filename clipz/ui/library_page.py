"""The library: a home page about the last time you played, and the grid behind every other list of clips."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any, Callable

from PyQt6 import QtCore, QtGui, QtWidgets

from .. import catalog
from ..theme import PALETTE
from . import fonts, icons, motion
from .art import ArtStore
from .cards import (
    GAP,
    ClipGrid,
    ClipList,
    ClipView,
    GlidingScrollArea,
    GridDelegate,
    Heading,
    HoverPreview,
    RowDelegate,
    ShelfRow,
    Strip,
    crop_to_fill,
    edge,
    is_new,
)
from .gameart import GameArt
from .marks import BigKeys, Tally, paint_medal
from .preview import PreviewPlayer
from .status import format_span
from .widgets import EmptyState

Qt = QtCore.Qt
Clip = dict[str, Any]


# ------------------------------------------------------------------ the best clip of the last session


class Feature(QtWidgets.QWidget):
    """One clip on a big stage. It plays silently once, then rests on its picture."""

    play_requested = QtCore.pyqtSignal(dict)
    trim_requested = QtCore.pyqtSignal(dict)
    starred = QtCore.pyqtSignal(dict)
    context = QtCore.pyqtSignal(dict, QtCore.QPoint)

    RADIUS = 14.0

    def __init__(self, art: ArtStore, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.art = art
        self.previews_enabled = True
        self._clip: Clip | None = None
        self._still = QtGui.QImage()
        self._still_path = ""
        self._scaled: QtGui.QPixmap | None = None
        self._frame: QtGui.QImage | None = None
        self._share = 0.0
        self._mix = 0.0  # 0 shows the picture, 1 the moving clip
        self._mixing: QtCore.QVariantAnimation | None = None
        self._live = False
        self._held = False
        self._played: int | None = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self.player = PreviewPlayer(self, max_size=(960, 540))
        self.player.frame.connect(self._on_frame)
        self.player.finished.connect(self._on_finished)
        self.player.position_changed.connect(self._on_position)
        self._wait = QtCore.QTimer(self)
        self._wait.setSingleShot(True)
        self._wait.setInterval(1200)
        self._wait.timeout.connect(self._start)
        self._rescale = QtCore.QTimer(self)
        self._rescale.setSingleShot(True)
        self._rescale.setInterval(110)
        self._rescale.timeout.connect(self._scale_now)

        self.play = QtWidgets.QPushButton("Play", self)
        self.play.setProperty("play", "true")
        self.play.setIcon(icons.icon("play", PALETTE["bg_base"], 18, gap=3))
        self.trim = QtWidgets.QPushButton("Trim", self)
        self.trim.setProperty("glass", "true")
        self.trim.setIcon(icons.icon("scissors", "#ffffff", 18, gap=3))
        self.star = QtWidgets.QPushButton(self)
        self.star.setProperty("glass", "true")
        self.sound = QtWidgets.QPushButton(self)
        self.sound.setProperty("round", "true")
        self.sound.setFixedSize(36, 36)
        for button in (self.play, self.trim, self.star, self.sound):
            button.setIconSize(QtCore.QSize(18, 18))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
        for button in (self.play, self.trim):
            button.setIconSize(QtCore.QSize(21, 18))
            button.setFixedHeight(40)
            button.adjustSize()
        self.star.setFixedSize(44, 40)
        self.play.clicked.connect(lambda: self._clip and self.play_requested.emit(self._clip))
        self.trim.clicked.connect(lambda: self._clip and self.trim_requested.emit(self._clip))
        self.star.clicked.connect(lambda: self._clip and self.starred.emit(self._clip))
        self.sound.clicked.connect(self._on_sound)
        self.sound.hide()
        art.wide_ready.connect(self._on_art)
        art.ready.connect(self._on_art)

    # -------------------------------------------------------------- content

    def clip(self) -> Clip | None:
        return self._clip

    def set_clip(self, clip: Clip | None) -> None:
        same = clip is not None and self._clip is not None and int(clip["id"]) == int(self._clip["id"])
        self._clip = clip
        if clip is None:
            self.reset()
            return
        if not same:
            self.reset()
            self._still, self._still_path, self._scaled = QtGui.QImage(), "", None
            self._load_still()
            self._arm()
        kept = bool(clip.get("favorite"))
        self.star.setIcon(icons.icon("star_filled" if kept else "star", PALETTE["gold"] if kept else "#ffffff", 18))
        self.star.setToolTip("Remove from favorites" if kept else "Add to favorites")
        self.star.setAccessibleName(self.star.toolTip())
        self.setAccessibleName(f"{catalog.title_of(clip, game_known=True)}. {catalog.sentence(clip)}")
        self.update()

    def _load_still(self) -> None:
        if self._clip is None:
            return
        path = self.art.wide_path(self._clip) or self.art.cached(self._clip)
        if not path or path == self._still_path:
            return
        image = QtGui.QImage(path)
        if not image.isNull():
            self._still, self._still_path = image, path
            self._scale_now()

    def _on_art(self, clip_id: int) -> None:
        if self._clip is not None and int(self._clip["id"]) == clip_id and self._still.width() < 1000:
            self._load_still()

    # -------------------------------------------------------------- moving picture

    def set_live(self, live: bool) -> None:
        """Play only while this is really being looked at."""
        if live == self._live:
            return
        self._live = live
        if not live:
            self._wait.stop()
            self.player.pause()
        elif self._frame is not None:
            if not self._held:
                self.player.resume()
        else:
            self._arm()

    def hold(self, held: bool) -> None:
        """Pause while another clip moves on the page: two at once are noise."""
        self._held = held
        if held:
            self._wait.stop()
            self.player.pause()
        elif self._live:
            if self._frame is not None:
                self.player.resume()
            else:
                self._arm()

    def _arm(self) -> None:
        wanted = self._clip is not None and self._played != int(self._clip["id"])
        if self._live and self.previews_enabled and wanted and not self._held:
            self._wait.start()

    def _start(self) -> None:
        clip = self._clip
        if clip is None or not self._live or self.art.is_missing(clip):
            return
        self._played = int(clip["id"])
        self.player.play(str(clip["filepath"]), sound=self.player.sound())

    def _on_frame(self, image: QtGui.QImage) -> None:
        first = self._frame is None
        self._frame = image
        if first:
            self._cross_fade(1.0)
            self._sync_sound(True)
        self.update()

    def _on_position(self, seconds: float) -> None:
        if self._clip is not None:
            self._share = min(1.0, seconds / max(0.1, float(self._clip.get("duration_sec") or 0.0)))

    def _on_finished(self) -> None:
        self._sync_sound(False)
        self._cross_fade(0.0, self._drop_frame)

    def _drop_frame(self) -> None:
        self._frame = None
        self.update()

    def _cross_fade(self, target: float, done: Any = None) -> None:
        if self._mixing is not None:
            self._mixing.stop()

        def step(value: float) -> None:
            self._mix = float(value)
            self.update()

        self._mixing = motion.animate(self, self._mix, target, 420, step, done, motion.IN_OUT)

    def reset(self) -> None:
        """Back to the still picture, and let go of the video file."""
        self._wait.stop()
        self.player.stop()
        if self._mixing is not None:
            self._mixing.stop()
        self._frame = None
        self._mix = self._share = 0.0
        self.sound.hide()
        self.update()

    def _sync_sound(self, playing: bool) -> None:
        on = self.player.sound()
        glyph, words = ("volume", "Turn sound off") if on else ("mute", "Turn sound on")
        if not playing:
            glyph, words = "replay", "Watch again"
        self.sound.setIcon(icons.icon(glyph, "#ffffff", 18))
        self.sound.setToolTip(words)
        self.sound.setAccessibleName(words)
        self.sound.setProperty("playing", playing)
        self.sound.show()

    def _on_sound(self) -> None:
        if self.sound.property("playing"):
            self.player.set_sound(not self.player.sound())
            self._sync_sound(True)
        else:
            self._start()

    # -------------------------------------------------------------- pointer

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        event.accept()  # so that the release comes here too

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        inside = self.rect().contains(event.position().toPoint())
        if event.button() == Qt.MouseButton.LeftButton and inside and self._clip is not None:
            self.play_requested.emit(self._clip)

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:  # noqa: N802
        if self._clip is not None:
            self.context.emit(self._clip, event.globalPos())

    # -------------------------------------------------------------- layout and painting

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._scaled = None
        self._rescale.start()
        y = self.height() - 20 - 40
        x = self.width() - 20
        for button in (self.star, self.trim, self.play):
            x -= button.width()
            button.move(x, y)
            x -= 8
        self.sound.move(self.width() - 14 - 36, 14)

    def _crop(self, image: QtGui.QImage) -> QtCore.QRectF:
        return crop_to_fill(image.size(), self.width(), self.height(), 0.45)

    def _scale_now(self) -> None:
        if self._still.isNull() or self.width() < 2:
            return
        ratio = self.devicePixelRatioF()
        target = QtCore.QSize(round(self.width() * ratio), round(self.height() * ratio))
        scaled = self._still.copy(self._crop(self._still).toRect()).scaled(
            target, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        self._scaled = QtGui.QPixmap.fromImage(scaled)
        self._scaled.setDevicePixelRatio(ratio)
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        clip = self._clip
        if clip is None:
            return
        painter = QtGui.QPainter(self)
        painter.setRenderHints(
            QtGui.QPainter.RenderHint.Antialiasing
            | QtGui.QPainter.RenderHint.TextAntialiasing
            | QtGui.QPainter.RenderHint.SmoothPixmapTransform
        )
        area = QtCore.QRectF(self.rect())
        shape = QtGui.QPainterPath()
        shape.addRoundedRect(area, self.RADIUS, self.RADIUS)
        painter.setClipPath(shape)
        painter.fillRect(area, QtGui.QColor(PALETTE["bg_elevated"]))
        frame = self._frame
        if self._mix < 1.0 or frame is None:
            if self._scaled is not None:
                painter.drawPixmap(0, 0, self._scaled)
            elif not self._still.isNull():
                painter.drawImage(area, self._still, self._crop(self._still))
        if frame is not None and self._mix > 0.0:
            painter.setOpacity(self._mix)
            painter.drawImage(area, frame, self._crop(frame))
            painter.setOpacity(1.0)
        foot = QtGui.QLinearGradient(0, self.height() - 170, 0, self.height())
        for stop, alpha in ((0.0, 0), (0.45, 120), (1.0, 225)):
            foot.setColorAt(stop, QtGui.QColor(8, 9, 10, alpha))
        painter.fillRect(QtCore.QRectF(0, self.height() - 170, self.width(), 170), foot)
        self._paint_words(painter, clip)
        if frame is not None:
            line = QtCore.QRectF(0, self.height() - 3, self.width(), 3)
            painter.fillRect(line, QtGui.QColor(255, 255, 255, round(60 * self._mix)))
            line.setWidth(self.width() * self._share)
            painter.fillRect(line, QtGui.QColor(255, 255, 255, round(255 * self._mix)))

    def _paint_words(self, painter: QtGui.QPainter, clip: Clip) -> None:
        x = 22
        middle = self.height() - 40
        if catalog.medal(clip):
            paint_medal(painter, QtCore.QPointF(x + 21, middle), 42, clip)
            x += 56
        room = self.play.x() - x - 16
        big = fonts.text(24, 700)
        painter.setFont(big)
        painter.setPen(QtGui.QColor("#ffffff"))
        title = catalog.title_of(clip, game_known=True)
        painter.drawText(x, middle - 3, QtGui.QFontMetrics(big).elidedText(title, Qt.TextElideMode.ElideRight, room))
        small = fonts.text(14, 400)
        painter.setFont(small)
        painter.setPen(QtGui.QColor(222, 225, 230))
        when = catalog.when(clip)
        line = f"{when[:1].upper()}{when[1:]}. {catalog.summary_of(clip)}"
        painter.drawText(x, middle + 19, QtGui.QFontMetrics(small).elidedText(line, Qt.TextElideMode.ElideRight, room))


class LastSession(QtWidgets.QWidget):
    """The last time you played: its best clip on the stage, the others listed beside it."""

    see_all = QtCore.pyqtSignal(str)  # game
    reel_requested = QtCore.pyqtSignal(list)  # the clips of this session

    _HEAD = 78

    def __init__(self, art: ArtStore, games: GameArt, preview: HoverPreview, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._session: catalog.Session | None = None
        self.title = QtWidgets.QLabel(self)
        self.title.setObjectName("pageTitle")
        self.tally = Tally(self)
        self.more = QtWidgets.QPushButton(self)
        self.more.setObjectName("textLink")
        self.more.setCursor(Qt.CursorShape.PointingHandCursor)
        self.more.clicked.connect(lambda: self._session and self.see_all.emit(catalog.game_of(self._session.clips[0])))
        self.reel = QtWidgets.QPushButton("Highlight reel", self)
        self.reel.setObjectName("textLink")
        self.reel.setIcon(icons.icon("film", PALETTE["text_secondary"], 16, gap=4))
        self.reel.setIconSize(QtCore.QSize(20, 16))
        self.reel.setToolTip("Join the best moments of this session into one video")
        self.reel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reel.clicked.connect(lambda: self._session and self.reel_requested.emit(list(self._session.clips)))
        self.feature = Feature(art, self)
        self.rows = RowDelegate(art, games, preview)
        self.list = ClipList(art, self.rows, self, scrolls=False)
        self.earlier = QtWidgets.QLabel("Before that", self)
        self.earlier.setObjectName("cardCaption")
        self.before = ClipList(art, RowDelegate(art, games, preview), self, scrolls=False)
        self.before.delegate.when = self._when_before
        self._others: list[Clip] = []
        self._older: list[Clip] = []

    def set_library(self, library: catalog.Library) -> None:
        self._session = library.latest()
        if self._session is None:
            self.feature.set_clip(None)
            return
        clips = self._session.clips
        best = self._session.best()
        own = library.of_game(catalog.game_of(best))
        known = {int(clip["id"]) for clip in clips}
        self._others = [clip for clip in clips[::-1] if clip is not best]
        # This game's clips first. Those of other games fill the room that is left beside the picture.
        game = catalog.game_of(best)
        rest = [clip for clip in library.clips if catalog.game_of(clip) != game]
        self._older = [clip for clip in (*own, *rest) if int(clip["id"]) not in known and not catalog.edit_label(clip)]
        self.tally.set_clips(clips)
        self.more.setText(f"See all {len(own)} clips")
        self.more.setVisible(len(own) > 1)
        self.reel.setVisible(sum(1 for clip in clips if not catalog.edit_label(clip)) > 1)
        self.list.setAccessibleName("More from this session")
        self.before.setAccessibleName("Before that")
        self.feature.set_clip(best)
        self.arrange()

    def _when_before(self, clip: Clip) -> str:
        game, when = catalog.game_of(clip), catalog.when_short(clip)
        here = self._session is not None and game == catalog.game_of(self._session.clips[0])
        return when if here else f"{game}, {when[:1].lower() + when[1:] if when.startswith(('Today', 'Yesterday')) else when}"

    def height_for(self, width: int, view: int) -> int:
        return self._HEAD + self._stage(width, view).height() + 34

    def _stage(self, width: int, view: int) -> QtCore.QSize:
        usable = width - 2 * edge(width)
        stage = round(usable * (0.66 if width >= 1000 else 0.6))
        height = min(round(stage * 9 / 16), max(300, view - self._HEAD - 120))
        return QtCore.QSize(stage, height)

    def arrange(self, view: int = 0) -> None:
        width = self.width()
        margin = edge(width)
        self.more.adjustSize()
        self.more.move(width - margin - self.more.width() + 7, 29)
        self.reel.adjustSize()
        self.reel.move((width - margin + 7 if self.more.isHidden() else self.more.x() - 4) - self.reel.width(), 29)
        self.tally.adjustSize()
        # The name of the game gives way to what stands beside it.
        links = sum(link.width() + 4 for link in (self.more, self.reel) if not link.isHidden())
        beside = 24 + links + (0 if self.tally.isHidden() else self.tally.width() + 18)
        words = self._session.title() if self._session is not None else ""
        self.title.ensurePolished()
        short = self.title.fontMetrics().elidedText(words, Qt.TextElideMode.ElideRight, max(120, width - 2 * margin - beside))
        self.title.setText(short)
        self.title.setToolTip(words if short != words else "")
        self.title.adjustSize()
        self.title.move(margin, 26)
        self.tally.move(margin + self.title.width() + 18, 30)
        height = self.height() - self._HEAD - 34
        stage = self._stage(width, view or 10_000).width()
        self.feature.setGeometry(margin, self._HEAD, stage, height)

        x = margin + stage + GAP - RowDelegate.PAD
        room = QtCore.QRect(x, self._HEAD - RowDelegate.PAD, width - margin + RowDelegate.PAD - x, height + 2 * RowDelegate.PAD)
        row = self.rows.cell().height()
        others = self._others[: room.height() // row]
        self.list.show_rows(others)
        self.list.setGeometry(room.left(), room.top(), room.width(), row * len(others))
        self.list.setVisible(bool(others))
        # A short session leaves room: fill it with what came before.
        y = room.top() + row * len(others) + (34 if others else 28)
        older = self._older[: max(0, (room.bottom() - y) // row)]
        self.earlier.setText("Before that" if others else "Earlier clips")
        self.earlier.setVisible(bool(older))
        self.earlier.setGeometry(room.left() + RowDelegate.PAD, y - 26, 200, 20)
        self.before.show_rows(older)
        self.before.setGeometry(room.left(), y, room.width(), row * len(older))
        self.before.setVisible(bool(older))


# ------------------------------------------------------------------ before the first clip


@dataclass
class Readiness:
    """What the welcome page needs to know to say the one useful next step."""

    running: bool = False
    save_key: str = ""
    keys_work_in_games: bool = False
    seconds: int = 60


class Welcome(QtWidgets.QWidget):
    """Teaches the one thing there is to know: which key saves what just happened."""

    save_requested = QtCore.pyqtSignal()
    start_requested = QtCore.pyqtSignal()
    hotkeys_requested = QtCore.pyqtSignal()

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._ready = Readiness()
        self.title = QtWidgets.QLabel(self)
        self.title.setStyleSheet("font-size:34px;font-weight:700;")
        self.keys = BigKeys(self)
        self.words = QtWidgets.QLabel(self)
        self.words.setWordWrap(True)
        self.words.setStyleSheet(f"font-size:17px;color:{PALETTE['text_secondary']};")
        self.main = QtWidgets.QPushButton(self)
        self.main.setProperty("play", "true")
        self.main.clicked.connect(self._on_main)
        self.second = QtWidgets.QPushButton("Use hotkeys in games", self)
        self.second.setIcon(icons.icon("keyboard", "#ffffff", 20, gap=4))
        self.second.clicked.connect(self.hotkeys_requested)
        for button in (self.main, self.second):
            button.setProperty("big", "true")
            button.setIconSize(QtCore.QSize(24, 20))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.note = QtWidgets.QLabel(
            "Multi-kills and aces in Counter-Strike 2 and Dota 2 are clipped without pressing anything.", self
        )
        self.note.setObjectName("mutedText")
        self.set_ready(self._ready)

    def set_ready(self, ready: Readiness) -> None:
        self._ready = ready
        span = format_span(ready.seconds)
        self.title.setText("Something good happened? Press this." if ready.save_key else "Your clips will show up here")
        self.keys.set_sequence(ready.save_key)
        self.keys.setVisible(bool(ready.save_key))
        if ready.running:
            self.words.setText(f"Clipz always has the last {span} ready, so the moment is already recorded when you press it.")
            self.main.setText("Save a clip now")
            self.main.setIcon(icons.icon("save", PALETTE["bg_base"], 20, gap=4))
        else:
            self.words.setText(f"First turn on the replay buffer. From then on Clipz always has the last {span} ready.")
            self.main.setText("Turn on the replay buffer")
            self.main.setIcon(icons.icon("power", PALETTE["bg_base"], 20, gap=4))
        self.second.setVisible(not ready.keys_work_in_games)
        self._place()

    def _on_main(self) -> None:
        (self.save_requested if self._ready.running else self.start_requested).emit()

    def _place(self) -> None:
        x = max(edge(self.width()), round(self.width() * 0.1))
        width = max(200, min(620, self.width() - 2 * x))
        self.title.adjustSize()
        self.words.setFixedWidth(width)
        self.words.setFixedHeight(max(24, self.words.heightForWidth(width)))
        self.note.adjustSize()
        keys = self.keys.sizeHint().height() + 36 if self._ready.save_key else 0
        total = self.title.height() + 32 + keys + self.words.height() + 28 + 46 + 44 + self.note.height()
        y = max(40, (self.height() - total) // 2 - 20)
        self.title.move(x, y)
        y += self.title.height() + 32
        self.keys.move(x, y)
        y += keys
        self.words.move(x, y)
        y += self.words.height() + 28
        for button in (self.main, self.second):
            button.setFixedHeight(46)
            button.adjustSize()
        self.main.move(x, y)
        self.second.move(x + self.main.width() + 12, y)
        self.note.move(x, y + 46 + 44)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._place()


class Notice(QtWidgets.QFrame):
    """A one-line offer above the clips, with an action and a way to decline."""

    accepted = QtCore.pyqtSignal()
    declined = QtCore.pyqtSignal()

    def __init__(self, text: str, action: str, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(18, 10, 10, 10)
        row.setSpacing(12)
        glyph = QtWidgets.QLabel()
        glyph.setPixmap(icons.pixmap("keyboard", PALETTE["text_primary"], 20))
        yes = QtWidgets.QPushButton(action)
        yes.setProperty("play", "true")
        yes.clicked.connect(self.accepted)
        no = QtWidgets.QPushButton("Not now")
        no.setProperty("ghost", "true")
        no.clicked.connect(self.declined)
        row.addWidget(glyph)
        row.addWidget(QtWidgets.QLabel(text), 1)
        row.addWidget(no)
        row.addWidget(yes)
        self.setFixedHeight(58)


# ------------------------------------------------------------------ home


class HomeView(GlidingScrollArea):
    def __init__(self, art: ArtStore, games: GameArt, preview: HoverPreview, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.host = QtWidgets.QWidget()
        self.setWidget(self.host)
        self.last = LastSession(art, games, preview, self.host)
        self.welcome = Welcome(self.host)
        self.notice: Notice | None = None
        self.rows: list[ShelfRow] = []
        self.empty = True

    def set_notice(self, notice: Notice | None) -> None:
        if self.notice is not None:
            self.notice.hide()
            self.notice.deleteLater()
        self.notice = notice
        if notice is not None:
            notice.setParent(self.host)
        self.arrange()

    def arrange(self) -> None:
        width, view = self.viewport().width(), self.viewport().height()
        if width < 2:
            return
        self.welcome.setVisible(self.empty)
        self.last.setVisible(not self.empty)
        if self.notice is not None:
            self.notice.setVisible(not self.empty)
        if self.empty:
            self.welcome.setGeometry(0, 0, width, max(view, 520))
            self.host.setMinimumHeight(self.welcome.height())
            return
        y = 0
        if self.notice is not None:
            margin = edge(width)
            self.notice.setGeometry(margin, 24, width - 2 * margin, self.notice.height())
            y = 24 + self.notice.height()
        self.last.setGeometry(0, y, width, self.last.height_for(width, view))
        self.last.arrange(view)
        y += self.last.height()
        for row in self.rows:
            height = row.height_for(width)
            row.setGeometry(0, y, width, height)
            row.show()
            y += height
        self.host.setMinimumHeight(y + 16)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.arrange()

    def lists(self) -> list[ClipView]:
        """Everything the arrow keys walk through, from top to bottom."""
        beside = [view for view in (self.last.list, self.last.before) if not view.isHidden() and view.model_.rows]
        return [*beside, *(row.strip for row in self.rows)]


# ------------------------------------------------------------------ every other list


_KINDS = (("all", "All"), ("auto", "Highlights"), ("manual", "Saved by me"), ("edits", "Edits"))
_NOTHING = {
    "auto": ("bolt", "No highlights here yet", "Plays that Clipz catches by itself show up here."),
    "manual": ("save", "Nothing saved by you here yet", "Clips you save with the hotkey show up here."),
    "edits": ("scissors", "No edits here yet", "Trim a clip and the new version shows up here."),
}


#: Words in a search that ask for a kind of clip, see catalog._matches(), and what they are called.
TOKENS = {"unwatched": "Unwatched", "gold": "Gold", "favorites": "Favorites"}


class PageHeader(QtWidgets.QWidget):
    """What a list is about, and the ways to narrow it down. A game brings its own cover and colours."""

    kind_chosen = QtCore.pyqtSignal(str)
    sort_chosen = QtCore.pyqtSignal(str)
    game_chosen = QtCore.pyqtSignal(str)
    token_clicked = QtCore.pyqtSignal(str)  # one of TOKENS
    rules_requested = QtCore.pyqtSignal(str)  # the game whose auto-clipping should be opened

    _COVER = QtCore.QSize(92, 138)
    _TOP = 28

    def __init__(self, games: GameArt, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.games = games
        self._game = ""
        self._title = ""
        self._note = ""
        self._bare = False  # neither chips nor a game's cover
        self.headed = True  # the clips below start with a heading, which brings its own distance
        self._haze: QtGui.QImage | None = None
        self.tally = Tally(self)
        self.chips = {key: self._chip(key, label, self.kind_chosen) for key, label in _KINDS}
        self.tokens = {key: self._chip(key, label, self.token_clicked) for key, label in TOKENS.items()}
        self.sort = QtWidgets.QComboBox(self)
        self.sort.setAccessibleName("Order")
        for key, label in catalog.SORTS.items():
            self.sort.addItem(label, key)
        self.sort.activated.connect(lambda _index: self.sort_chosen.emit(str(self.sort.currentData())))
        self.game = QtWidgets.QComboBox(self)
        self.game.setAccessibleName("Game")
        self.game.setIconSize(QtCore.QSize(16, 16))
        self.game.activated.connect(lambda _index: self.game_chosen.emit(str(self.game.currentData())))
        self.setTabOrder(self.game, self.sort)
        for box in (self.sort, self.game):
            box.setProperty("quiet", "true")
            box.setFixedHeight(36)
            box.setMaximumWidth(230)
            box.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.rules = QtWidgets.QPushButton("Auto-clipping", self)
        self.rules.setIcon(icons.icon("bolt", PALETTE["text_primary"], 16, gap=4))
        self.rules.setIconSize(QtCore.QSize(20, 16))
        self.rules.setToolTip("Choose which plays Clipz saves by itself in this game")
        self.rules.setCursor(Qt.CursorShape.PointingHandCursor)
        self.rules.setFixedHeight(36)
        self.rules.clicked.connect(lambda: self.rules_requested.emit(self._game))
        self.rules.hide()

    def _chip(self, key: str, label: str, clicked: Any) -> QtWidgets.QPushButton:
        chip = QtWidgets.QPushButton(label, self)
        chip.setObjectName("chip")
        chip.setCheckable(True)
        chip.setCursor(Qt.CursorShape.PointingHandCursor)
        chip.setFixedHeight(34)
        chip.clicked.connect(lambda _checked=False: clicked.emit(key))
        return chip

    # -------------------------------------------------------------- content

    def set_place(self, title: str, note: str, *, game: str = "", filters: bool = True, query: str | None = None) -> None:
        """`game` turns the header into that game's page. `filters` shows the chips, and `query` those of a search."""
        if game != self._game:
            self._haze = self.games.haze(game) if game else None
        self._game, self._title, self._note = game, title, note
        self._bare = not game and not filters and query is None
        self.rules.setVisible(bool(game) and game != "Desktop")
        for chip in self.chips.values():
            chip.setVisible(filters)
        for word, chip in self.tokens.items():
            chip.setVisible(query is not None)
            chip.setChecked(word in (query or "").lower().split())
        self._place()
        self.update()

    def reload_art(self) -> None:
        self._haze = self.games.haze(self._game) if self._game else None
        self.update()

    def set_choice(self, kind: str, sort: str) -> None:
        for key, chip in self.chips.items():
            chip.setChecked(key == kind)
        self.sort.setCurrentIndex(max(0, self.sort.findData(sort)))

    def set_games(self, games: list[tuple[str, int]], chosen: str) -> None:
        self.game.clear()
        self.game.addItem("All games", "")
        for name, _count in games:
            self.game.addItem(QtGui.QIcon(self.games.icon(name, 16, self.devicePixelRatioF())), name, name)
        self.game.setCurrentIndex(max(0, self.game.findData(chosen)))
        self.game.setVisible(len(games) > 1)
        self._place()

    # -------------------------------------------------------------- layout and painting

    def _bar_top(self) -> int:
        if self._game:
            return self._TOP + self._COVER.height() + 22
        return 27 if self._bare else 82  # with nothing but the two lists, those stand beside the title

    def height_for(self, _width: int) -> int:
        return self._bar_top() + 34 + (22 if self._game else 10) + (0 if self.headed else 14)

    def _place(self) -> None:
        margin = edge(self.width())
        y = self._bar_top()
        for chips in (self.chips, self.tokens):  # only one of them is shown
            x = margin
            for chip in chips.values():
                chip.adjustSize()
                chip.move(x, y)
                x += chip.width() + 8
        x = self.width() - margin
        for box in (self.sort, self.game):
            box.adjustSize()
            x -= box.width()
            box.move(x, y - 1)
            x -= 8
        if self._game:
            self.tally.move(margin + self._COVER.width() + 24, self._TOP + 92)
            self.rules.adjustSize()
            self.rules.move(self.width() - margin - self.rules.width(), self._TOP + 12)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._place()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = QtGui.QPainter(self)
        painter.setRenderHints(
            QtGui.QPainter.RenderHint.Antialiasing
            | QtGui.QPainter.RenderHint.TextAntialiasing
            | QtGui.QPainter.RenderHint.SmoothPixmapTransform
        )
        if self._game:
            self._paint_game(painter)
        else:
            self._paint_plain(painter)

    def _paint_game(self, painter: QtGui.QPainter) -> None:
        if self._haze is not None:
            area = QtCore.QRectF(self.rect())
            painter.setOpacity(0.5)
            painter.drawImage(area, self._haze, crop_to_fill(self._haze.size(), area.width(), area.height()))
            painter.setOpacity(1.0)
            fade = QtGui.QLinearGradient(0, 0, 0, self.height())
            base = QtGui.QColor(PALETTE["bg_base"])
            for stop, alpha in ((0.0, 0.25), (0.6, 0.72), (1.0, 1.0)):
                base.setAlphaF(alpha)
                fade.setColorAt(stop, base)
            painter.fillRect(self.rect(), fade)
        margin = edge(self.width())
        ratio = self.devicePixelRatioF()
        spot = QtCore.QPoint(margin, self._TOP)
        cover = self.games.poster(self._game, self._COVER.width(), self._COVER.height(), ratio)
        if cover is not None:
            painter.drawPixmap(spot, cover)
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor(PALETTE["bg_elevated"]))
            painter.drawRoundedRect(QtCore.QRectF(QtCore.QPointF(spot), QtCore.QSizeF(self._COVER)), 12, 12)
            painter.drawPixmap(spot + QtCore.QPoint(20, 43), self.games.icon(self._game, 52, ratio))
        x = margin + self._COVER.width() + 24
        room = (self.width() - margin if self.rules.isHidden() else self.rules.x() - 20) - x
        font = fonts.title(46)
        painter.setFont(font)
        painter.setPen(QtGui.QColor("#ffffff"))
        name = QtGui.QFontMetrics(font).elidedText(self._title, Qt.TextElideMode.ElideRight, room)
        painter.drawText(x - 1, self._TOP + 46, name)
        painter.setFont(fonts.text(15, 400))
        painter.setPen(QtGui.QColor(PALETTE["text_secondary"]))
        painter.drawText(x, self._TOP + 76, self._note)

    def _paint_plain(self, painter: QtGui.QPainter) -> None:
        margin = edge(self.width())
        font, small = fonts.text(26, 700), fonts.text(15, 400)
        metrics = QtGui.QFontMetrics(font)
        note = QtGui.QFontMetrics(small).horizontalAdvance(self._note)
        lists = sum(box.width() + 8 for box in (self.sort, self.game) if not box.isHidden()) if self._bare else 0
        title = metrics.elidedText(self._title, Qt.TextElideMode.ElideRight, self.width() - 2 * margin - note - 20 - lists)
        painter.setFont(font)
        painter.setPen(QtGui.QColor(PALETTE["text_primary"]))
        painter.drawText(margin, 53, title)
        painter.setFont(small)
        painter.setPen(QtGui.QColor(PALETTE["text_muted"]))
        painter.drawText(margin + metrics.horizontalAdvance(title) + 13, 53, self._note)


class BrowseView(QtWidgets.QWidget):
    """The grid for all clips, favorites, one game or a search."""

    reset_requested = QtCore.pyqtSignal()  # leave the search
    search_requested = QtCore.pyqtSignal(str)  # another search instead of this one

    def __init__(self, art: ArtStore, games: GameArt, preview: HoverPreview, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.library = catalog.Library([])
        self.place = "clips"
        self.query = ""
        self.game = ""
        self.kind = "all"
        self.sort = "newest"
        self.header = PageHeader(games)
        self.grid = ClipGrid(art, GridDelegate(art, games, preview), self)
        self.grid.set_header(self.header)
        self._empty: EmptyState | None = None
        self.header.kind_chosen.connect(lambda kind: self._choose(kind=kind))
        self.header.sort_chosen.connect(lambda sort: self._choose(sort=sort))
        self.header.game_chosen.connect(lambda game: self._choose(game=game))
        self.header.token_clicked.connect(self._toggle_token)

    # -------------------------------------------------------------- what is shown

    def open(self, place: str, *, query: str = "", kind: str = "all", sort: str = "newest") -> None:
        """clips, favorites, search or game:<name>."""
        self.place, self.query, self.kind, self.sort, self.game = place, query, kind, sort, ""
        self.grid.verticalScrollBar().setValue(0)
        self.refresh()

    def set_library(self, library: catalog.Library) -> None:
        self.library = library
        if self.isVisible():
            self.refresh()

    def _choose(self, *, kind: str | None = None, sort: str | None = None, game: str | None = None) -> None:
        self.kind = self.kind if kind is None else kind
        self.sort = self.sort if sort is None else sort
        self.game = self.game if game is None else game
        self.grid.verticalScrollBar().setValue(0)
        self.refresh()

    def _toggle_token(self, token: str) -> None:
        words = self.query.split()
        others = [word for word in words if word.lower() != token]
        self.search_requested.emit(" ".join(others if len(others) < len(words) else [*words, token]))

    def refresh(self) -> None:
        page = self.place[5:] if self.place.startswith("game:") else ""
        view = "favorites" if self.place == "favorites" else self.kind
        clips = self.library.browse(query=self.query, game=page or self.game, view=view, sort=self.sort)
        self._show_header(page, len(clips))
        delegate = self.grid.delegate
        delegate.game_known = bool(page or self.game)
        rows: list[Any] = [None]  # the first row is the room for the header
        # Favorites and search results are few and far apart: a heading for each day would leave most rows empty.
        self.header.headed = self.sort in {"newest", "oldest"} and self.place not in {"favorites", "search"}
        if self.header.headed:
            for label, members in catalog.grouped(clips):
                rows += [Heading(label, len(members)), *members]
            delegate.when = self._under_heading
        else:
            rows += clips
            delegate.when = catalog.when_short
        self.grid.show_rows(rows)
        self.grid.header_changed()
        self._show_empty(not clips)

    @staticmethod
    def _under_heading(clip: Clip) -> str:
        """Below a day's heading the time is enough; below a month's it takes the date."""
        saved = dt.datetime.fromtimestamp(float(clip.get("created_at") or 0.0))
        return catalog.clock(saved) if (dt.date.today() - saved.date()).days < 7 else catalog.when_short(clip)

    def _show_header(self, page: str, count: int) -> None:
        amount = f"{count} clip{'' if count == 1 else 's'}"
        header = self.header
        if page:
            own = self.library.of_game(page)
            last = catalog.when(own[0]) if own and self.kind == "all" else ""
            header.set_place(page, f"{amount}, the last one from {last}" if last else amount, game=page)
            header.set_games([], "")
            header.tally.set_clips(own)
        else:
            title = {"clips": "Clips", "favorites": "Favorites"}.get(self.place, f"Results for “{self.query}”")
            header.set_place(title, amount if count else "", filters=self.place == "clips", query=self.query if self.place == "search" else None)
            header.set_games(self.library.games(), self.game)
            header.tally.hide()
        header.set_choice(self.kind, self.sort)
        header.sort.setVisible(count > 1)

    # -------------------------------------------------------------- nothing to show

    def _show_empty(self, empty: bool) -> None:
        if self._empty is not None:
            self._empty.hide()
            self._empty.deleteLater()
            self._empty = None
        if not empty:
            return
        reset = "Show all clips"
        if self.place == "search":
            hint = "Try a game, a play such as “ace”, a day such as “yesterday”, one of your tags, or “unwatched”, “gold” and “favorites”."
            words = ("search", f"No clips match “{self.query}”", hint)
            reset = "Clear search"
        elif self.kind in _NOTHING:
            words = _NOTHING[self.kind]
        elif self.game:
            words = ("clips", f"Nothing from {self.game} here", "Clips from your other games are still there.")
        else:
            reset = ""
            if self.place == "favorites":
                hint = "Press the star on a clip to keep it here. Favorites are never removed by the storage limit."
                words = ("star", "No favorites yet", hint)
            else:
                words = ("clips", "No clips yet", "Save a clip while you play and it shows up here.")
        self._empty = EmptyState(*words, parent=self)
        if reset:
            button = QtWidgets.QPushButton(reset)
            button.clicked.connect(self._reset)
            self._empty.add_button(button)
        self._place_empty()
        self._empty.show()

    def _reset(self) -> None:
        if self.place == "search":
            self.reset_requested.emit()
        else:
            self._choose(kind="all", game="")

    def _place_empty(self) -> None:
        if self._empty is not None:
            top = self.header.height_for(self.width())
            self._empty.setGeometry(0, top, self.width(), max(self._empty.minimumHeight(), min(420, self.height() - top)))

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.grid.setGeometry(self.rect())
        self._place_empty()


# ------------------------------------------------------------------ the page


class LibraryPage(QtWidgets.QWidget):
    play_requested = QtCore.pyqtSignal(dict)
    trim_requested = QtCore.pyqtSignal(dict)
    favorite_toggled = QtCore.pyqtSignal(dict)
    delete_requested = QtCore.pyqtSignal(dict)
    clip_context = QtCore.pyqtSignal(dict, QtCore.QPoint)
    save_requested = QtCore.pyqtSignal()
    start_requested = QtCore.pyqtSignal()
    hotkeys_requested = QtCore.pyqtSignal()
    hotkeys_declined = QtCore.pyqtSignal()
    reel_requested = QtCore.pyqtSignal(list)
    search_requested = QtCore.pyqtSignal(str)
    rules_requested = QtCore.pyqtSignal(str)  # game
    place_changed = QtCore.pyqtSignal(str)  # home, clips, favorites, search or game:<name>
    search_cleared = QtCore.pyqtSignal()

    def __init__(self, art: ArtStore, games: GameArt, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.art, self.games = art, games
        self.library = catalog.Library([])
        self.place = "home"
        self._live = False
        self._before_search = "home"
        self.preview = HoverPreview(art, self)
        self.stack = QtWidgets.QStackedWidget(self)
        self.home = HomeView(art, games, self.preview)
        self.browse = BrowseView(art, games, self.preview)
        self.stack.addWidget(self.home)
        self.stack.addWidget(self.browse)

        last = self.home.last
        last.feature.play_requested.connect(self._play)
        last.feature.trim_requested.connect(self._trim)
        last.feature.starred.connect(self.favorite_toggled)
        last.feature.context.connect(self._context)
        last.reel_requested.connect(self.reel_requested)
        last.see_all.connect(lambda game: self.show_place(f"game:{game}"))
        self.preview.changed.connect(last.feature.hold)
        for view in (self.browse.grid, last.list, last.before):
            self._wire(view)
        for view in (last.list, last.before):
            view.step_out.connect(lambda step, v=view: self._step(v, step))
        self.browse.header.rules_requested.connect(self.rules_requested)
        welcome = self.home.welcome
        welcome.save_requested.connect(self.save_requested)
        welcome.start_requested.connect(self.start_requested)
        welcome.hotkeys_requested.connect(self.hotkeys_requested)
        self.browse.reset_requested.connect(self.search_cleared)
        self.browse.search_requested.connect(self.search_requested)
        for bar in (self.home.verticalScrollBar(), self.browse.grid.verticalScrollBar()):
            bar.valueChanged.connect(lambda _value: self._on_scrolled())
        games.changed.connect(self._on_game_art)

    # -------------------------------------------------------------- wiring

    def _wire(self, view: ClipView) -> None:
        view.chosen.connect(self._play)
        view.starred.connect(self.favorite_toggled)
        view.trim_requested.connect(self._trim)
        view.delete_requested.connect(self.delete_requested)
        view.context.connect(self._context)
        view.hovered.connect(lambda clip, v=view: self.preview.offer(v, clip))
        view.unhovered.connect(self.preview.stop)
        view.peeked.connect(lambda clip, v=view: self.preview.toggle(v, clip))

    def _play(self, clip: Clip) -> None:
        self.preview.stop()
        self.play_requested.emit(clip)

    def _trim(self, clip: Clip) -> None:
        self.preview.stop()
        self.trim_requested.emit(clip)

    def _context(self, clip: Clip, spot: QtCore.QPoint) -> None:
        self.preview.stop()
        self.clip_context.emit(clip, spot)

    def _on_game_art(self) -> None:
        self.browse.header.reload_art()
        for view in (self.browse.grid, *self.home.lists()):
            view.viewport().update()

    # -------------------------------------------------------------- content

    def set_clips(self, clips: list[Clip]) -> None:
        self.library = catalog.Library(clips)
        playing = self.preview.clip()
        if playing is not None and self.find(int(playing["id"])) is None:
            self.preview.stop()
        known = {row.key: row for row in self.home.rows}
        rows: list[ShelfRow] = []
        for shelf in self.library.shelves():
            row = known.pop(shelf.key, None)
            if row is None:
                row = ShelfRow(shelf, self.art, self.games, self.preview, self.home.host)
                row.see_all.connect(self._see_all)
                row.strip.step_out.connect(lambda step, v=row.strip: self._step(v, step))
                self._wire(row.strip)
            else:
                row.set_shelf(shelf)
            rows.append(row)
        for row in known.values():
            row.hide()
            row.deleteLater()
        self.home.rows = rows
        self.home.empty = not self.library.clips
        self.home.last.set_library(self.library)
        self.home.arrange()
        self.browse.set_library(self.library)
        self._sync_live()

    def find(self, clip_id: int) -> Clip | None:
        return next((clip for clip in self.library.clips if int(clip["id"]) == clip_id), None)

    def set_ready(self, ready: Readiness) -> None:
        self.home.welcome.set_ready(ready)

    def set_previews(self, enabled: bool) -> None:
        self.preview.enabled = enabled
        self.home.last.feature.previews_enabled = enabled
        if not enabled:
            self.preview.stop()
            self.home.last.feature.reset()

    def offer_hotkeys(self, offer: bool) -> None:
        if offer == (self.home.notice is not None):
            return
        notice = None
        if offer:
            notice = Notice("Your hotkeys only work while Clipz is in front.", "Use hotkeys in games")
            notice.accepted.connect(self.hotkeys_requested)
            notice.declined.connect(self.hotkeys_declined)
        self.home.set_notice(notice)

    # -------------------------------------------------------------- places

    def show_place(self, place: str, *, kind: str = "all", sort: str = "newest", query: str = "") -> None:
        """home, clips, favorites, search or game:<name>."""
        self.preview.stop()
        if place == "search" and self.place != "search":
            self._before_search = self.place
        self.place = place
        if place == "home":
            self.stack.setCurrentWidget(self.home)
        else:
            self.stack.setCurrentWidget(self.browse)
            self.browse.open(place, query=query, kind=kind, sort=sort)
        self.place_changed.emit(place)
        self._sync_live()

    def scroll_to_top(self) -> None:
        (self.home if self.place == "home" else self.browse.grid).glide.to(0)

    def end_search(self) -> None:
        if self.place == "search":
            self.show_place(self._before_search)

    def _see_all(self, key: str) -> None:
        if key.startswith("session:"):
            self.show_place(f"game:{key[8:].rpartition(':')[0]}")
        elif key == "favorites":
            self.show_place("favorites")
        elif key == "best":
            self.show_place("clips", kind="auto", sort="best")
        else:
            self.show_place("clips", kind="edits")

    # -------------------------------------------------------------- keyboard

    def _step(self, view: ClipView, direction: int) -> None:
        """Arrow up / down moves from list to list and keeps the column in shelves."""
        lists = self.home.lists()
        target = lists.index(view) + direction if view in lists else 0
        if target < 0:
            self.home.glide.to(0)
            self.home.last.feature.play.setFocus(Qt.FocusReason.TabFocusReason)
            return
        if target >= len(lists):
            return
        there = lists[target]
        if isinstance(view, Strip) and isinstance(there, Strip):
            spot = view.visualRect(view.currentIndex()).center().x()
            row = (spot + there.horizontalOffset()) // max(1, there.delegate.cell().width())
            there.setCurrentIndex(there.model_.index(max(0, min(row, there.model_.rowCount() - 1))))
        there.setFocus(Qt.FocusReason.TabFocusReason)
        self.home.bring_into_view(there.parentWidget() if isinstance(there, Strip) else there)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Down:
            lists = self.home.lists() if self.place == "home" else [self.browse.grid]
            if lists:
                lists[0].setFocus(Qt.FocusReason.TabFocusReason)
                return
        super().keyPressEvent(event)

    # -------------------------------------------------------------- what is being looked at

    def set_live(self, live: bool) -> None:
        """False while the window is in the background, hidden or covered."""
        self._live = live
        if not live:
            self.preview.stop()
        self._sync_live()

    def rest(self) -> None:
        """Somebody is playing: stop every moving picture and give back the memory of the graphics card it used."""
        self.set_live(False)
        self.preview.stop()
        self.home.last.feature.reset()

    def _on_scrolled(self) -> None:
        self.preview.stop()
        self._sync_live()

    def _sync_live(self) -> None:
        last = self.home.last
        looking = self.home.verticalScrollBar().value() < last.y() + last.height() * 0.55
        last.feature.set_live(self._live and self.place == "home" and self.isVisible() and looking)

    def showEvent(self, event: QtGui.QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        if self.place != "home":
            self.browse.refresh()
        self._sync_live()

    def hideEvent(self, event: QtGui.QHideEvent) -> None:  # noqa: N802
        self.preview.stop()
        self.home.last.feature.set_live(False)
        super().hideEvent(event)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.preview.stop()
        self.stack.setGeometry(self.rect())

    def release(self, clip_id: int | None = None) -> None:
        """Let go of any previewed video file so it can be moved or deleted."""
        self.preview.stop()
        shown = self.home.last.feature.clip()
        if clip_id is None or (shown is not None and int(shown["id"]) == clip_id):
            self.home.last.feature.reset()
