"""The overlay: Clipz over the running game, one hotkey away and gone again with the same key.

`GameOverlay` is what the rest of the app talks to. While it is closed it shows no window and runs no timer.
"""

from __future__ import annotations

import datetime as dt
import sys
import threading
import time
from typing import Any, Callable

from PyQt6 import QtCore, QtGui, QtWidgets

from .. import catalog, sysinfo
from ..games import canonical_game
from . import fonts, overlay_surface
from .art import ArtStore
from .gameart import GameArt
from .marks import key_text
from .overlay_dock import ACTIONS, Dock
from .overlay_messages import CornerMessages
from .overlay_player import ClipPlayer
from .overlay_reel import SessionReel, empty_text
from .overlay_session import Playing, Sitting, facts, game_in, look, recording_since, sitting
from .overlay_widgets import (
    ARROW_KEYS,
    NOTICE_MARKS,
    Key,
    Moves,
    Notice,
    TextButton,
    Tip,
    begin,
    clipz_mark,
    elided,
    nearest,
    paint_panel,
    paint_status,
    shade,
    status_width,
    text_width,
)
from .status import Status

Qt = QtCore.Qt
Clip = dict[str, Any]

_OFF: Status = ("Off", "", "off")
_DIM = 122  # of 255: the game stays visible, because in an online match it goes on
_HINT_AGAIN = 600.0  # a game that is started again within ten minutes doesn't need the hint twice
_WORTH_SAVING = 2.0  # seconds of the game that must be left in the replay buffer


class _Header(QtWidgets.QWidget):
    """The game and this session on the left; auto-clipping, the time and the way back on the right."""

    HEIGHT = 76
    PAD = 18

    def __init__(self, games: GameArt, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self._games = games
        self._game = ""
        self._facts: list[str] = []
        self._clock = ""
        self._autoclip: Status = _OFF
        self.back = TextButton("Back to game", "Esc", self)
        games.changed.connect(self.update)

    def set_game(self, game: str, words: list[str]) -> None:
        """`game` is '' when there is nothing to tell about any game."""
        if (game, words) != (self._game, self._facts):
            self._game, self._facts = game, words
            self.setAccessibleName(", ".join([self.title(), *words]))
            self.update()

    def title(self) -> str:
        return self._game or "No game is running"

    def facts(self) -> list[str]:
        return list(self._facts)

    def set_clock(self, text: str) -> None:
        if text != self._clock:
            self._clock = text
            self.update()

    def set_way_back(self, text: str) -> None:
        self.back.set_text(text, "Esc")
        self._arrange()

    def set_autoclip(self, status: Status) -> None:
        headline, detail, kind = status
        status = (f"Auto-clipping: {headline[:1].lower()}{headline[1:]}", detail, kind)
        if status != self._autoclip:
            self._autoclip = status
            self.update()

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._arrange()

    def _arrange(self) -> None:
        self.back.move(self.width() - self.PAD - self.back.width(), (self.height() - self.back.height()) // 2)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = begin(self)
        paint_panel(painter, QtCore.QRectF(self.rect()))
        middle = self.height() / 2
        font = fonts.text(20, 700, tabular=True)
        x = self.back.x() - 24 - text_width(font, self._clock)
        painter.setFont(font)
        painter.setPen(shade("text_primary"))
        painter.drawText(QtCore.QPointF(x, middle + 7), self._clock)

        headline, detail, kind = self._autoclip
        if self.width() < 1400 and kind in ("ok", "off"):  # no room for details, and nothing in them that matters now
            detail = ""
        room = min(self.width() * 0.3, status_width((headline, detail, kind)) + 1)
        x -= 30 + room
        paint_status(painter, x, middle, (headline, detail, kind), room)
        end = x - 28

        ratio = self.devicePixelRatioF()
        picture = self._games.icon(self._game, 44, ratio) if self._game else clipz_mark(44, ratio)
        painter.drawPixmap(16, (self.height() - 44) // 2, picture)
        x = 16 + 44 + 14
        font = fonts.title(30) if self._game else fonts.text(20, 700)
        painter.setFont(font)
        painter.setPen(shade("text_primary"))
        painter.drawText(QtCore.QPointF(x, middle + 1), elided(font, self.title(), end - x))
        for index, words in enumerate(self._facts):
            font = fonts.text(14, 500 if index == 0 else 400, tabular=True)
            if x + text_width(font, words) > end:
                break
            painter.setFont(font)
            painter.setPen(shade("text_primary" if index == 0 else "text_secondary"))
            painter.drawText(QtCore.QPointF(x, middle + 22), words)
            x += text_width(font, words) + 18


class _Stage(QtWidgets.QWidget):
    """The full-screen window: a dimmed game with the controls on top."""

    left = QtCore.pyqtSignal()  # Esc, the hotkey or a click on the game
    abandoned = QtCore.pyqtSignal()  # something else took the keyboard, or the desktop closed the window
    ticked = QtCore.pyqtSignal()
    key_pressed = QtCore.pyqtSignal(QtGui.QKeyEvent)  # one that means nothing here

    def __init__(self, art: ArtStore, games: GameArt) -> None:
        super().__init__(None)
        self.setWindowTitle("Clipz overlay")
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(320, 240)
        self._shade = 1.0
        self._pressed: QtCore.QPoint | None = None
        self._shown_at = 0.0
        self._sheet = QtCore.QRect()  # the panel behind the reel and the dock
        self._moves = Moves(self)
        self.header = _Header(games, self)
        self.reel = SessionReel(art, self)
        self.dock = Dock(self)
        self.player = ClipPlayer(art, self)
        self.notice = Notice(self)
        self.tip = Tip(self)
        self.tip.watch(*self.player.buttons(), *self.dock.places(), self.reel.left, self.reel.right)
        self.header.back.clicked.connect(self.left)
        self.reel.tiles_changed.connect(self._order_tabs)
        self._clock = QtCore.QTimer(self)
        self._clock.setInterval(1000)
        self._clock.timeout.connect(self.ticked)
        self._order_tabs()

    # -------------------------------------------------------------- opening and closing

    def wake(self, *, animated: bool) -> None:
        self._clock.start()
        self.setFocus()
        if animated:
            self._moves.run("shade", 0.0, 1.0, 130, self._set_shade)
            self.reel.draw_in()
        else:
            self._shade = 1.0

    def sleep(self) -> None:
        self._clock.stop()
        self._moves.stop_all()
        self.notice.dismiss()
        self.tip.hide()
        self.player.stop()
        self.reel.set_playing(-1)
        self.reel.rest()

    def _set_shade(self, value: float) -> None:
        self._shade = value
        self.update()

    def showEvent(self, event: QtGui.QShowEvent) -> None:  # noqa: N802
        self._shown_at = time.monotonic()
        super().showEvent(event)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:  # noqa: N802
        event.accept()  # refusing would also keep the whole app from quitting
        if self.isVisible():
            self.abandoned.emit()

    def changeEvent(self, event: QtCore.QEvent) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.Type.ActivationChange and self.isVisible() and not self.isActiveWindow():
            # Settling in can cost the focus for a moment, which doesn't mean the player went elsewhere.
            if time.monotonic() - self._shown_at > 0.5:
                self.abandoned.emit()

    # -------------------------------------------------------------- layout

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.arrange()

    def arrange(self) -> None:
        """A bar at the top, a panel with this session and the actions at the bottom, and a clip in between."""
        edge = 16 if self.width() >= 1180 else 8
        width = self.width() - 2 * edge
        self.header.setGeometry(edge, edge, width, _Header.HEIGHT)
        floor = self.height() - edge - Dock.HEIGHT
        self.dock.setGeometry(edge, floor, width, Dock.HEIGHT)

        playing = self.player.clip() is not None
        ceiling = self.header.geometry().bottom() + 1 + edge
        self.reel.set_folded(False)
        tall = self.reel.height_for(width)
        if playing and floor - tall - edge - ceiling < 440:  # the picture matters more than the other clips now
            self.reel.set_folded(True)
            tall = self.reel.height_for(width)
        self.reel.setGeometry(edge, floor - tall, width, tall)
        self._sheet = QtCore.QRect(edge, floor - tall, width, tall + Dock.HEIGHT)
        if playing:
            room = QtCore.QRect(edge, ceiling, width, self._sheet.top() - edge - ceiling)
            size = ClipPlayer.size_for(QtCore.QSize(min(room.width(), 1280), room.height()))
            self.player.resize(size)
            if not self.player.moved:
                self.player.move(edge + (width - size.width()) // 2, ceiling + (room.height() - size.height()) // 2)
        self.player.setVisible(playing)
        self.notice.top = ceiling
        if self.notice.isVisible():
            self.notice.place()
        self.update()

    # -------------------------------------------------------------- painting

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = begin(self)
        painter.setCompositionMode(QtGui.QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(event.rect(), shade("bg_base", round(_DIM * self._shade)))
        painter.setCompositionMode(QtGui.QPainter.CompositionMode.CompositionMode_SourceOver)
        if self._sheet.intersects(event.rect()):
            paint_panel(painter, QtCore.QRectF(self._sheet))
            line = QtCore.QRect(self._sheet.left() + Dock.PAD, self.dock.y(), self._sheet.width() - 2 * Dock.PAD, 1)
            painter.fillRect(line, shade("border"))

    # -------------------------------------------------------------- keyboard

    def controls(self) -> list[QtWidgets.QWidget]:
        """Everything the keyboard can reach, in the order of the Tab key."""
        player = [*self.player.buttons(), self.player.scrub]
        return [self.header.back, *player, *self.reel.tiles(), self.dock.replay, *self.dock.buttons()]

    def _order_tabs(self) -> None:
        controls = self.controls()
        for before, after in zip(controls, controls[1:]):
            QtWidgets.QWidget.setTabOrder(before, after)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:  # noqa: N802
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.left.emit()
        elif key == Qt.Key.Key_Space and self.player.clip() is not None:
            self.player.play_or_pause()
        elif key in ARROW_KEYS:
            self.move_focus(Qt.Key(key))
        else:
            self.key_pressed.emit(event)
            super().keyPressEvent(event)

    def move_focus(self, key: Qt.Key) -> None:
        def place(widget: QtWidgets.QWidget) -> QtCore.QRect:
            return QtCore.QRect(widget.mapTo(self, QtCore.QPoint(0, 0)), widget.size())

        controls = [each for each in self.controls() if each.isVisibleTo(self) and each.isEnabled()]
        now = next((each for each in controls if each.hasFocus()), None)
        goal: QtWidgets.QWidget | None
        if now is None:
            tiles = [tile for tile in self.reel.tiles() if tile in controls]
            goal = tiles[-1] if tiles and key != Qt.Key.Key_Down else next(iter(self.dock.buttons()), None)
            if goal is not None and goal not in controls:
                goal = next((each for each in self.dock.buttons() if each.isEnabled()), None)
        else:
            goal = nearest(place(now), [(place(each), each) for each in controls if each is not now], key)
        if goal is not None:
            goal.setFocus(Qt.FocusReason.TabFocusReason)

    # -------------------------------------------------------------- mouse

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        spot = event.position().toPoint()
        self._pressed = spot if event.button() == Qt.MouseButton.LeftButton and self._is_game(spot) else None

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        """The second click may land here because the first one closed something."""

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        pressed, self._pressed = self._pressed, None
        spot = event.position().toPoint()
        if pressed is not None and self._is_game(spot) and (spot - pressed).manhattanLength() < 12:
            self.left.emit()

    def _is_game(self, spot: QtCore.QPoint) -> bool:
        """A click here means the game: well away from everything of ours, so a near miss doesn't close the overlay."""
        near = QtCore.QMargins(24, 24, 24, 24)
        ours = [self.header.geometry(), self._sheet, self.player.geometry() if self.player.isVisible() else QtCore.QRect()]
        return not any(rect.isValid() and rect.marginsAdded(near).contains(spot) for rect in ours)


class GameOverlay(QtCore.QObject):
    """Opens and closes the overlay, keeps it up to date, and shows small messages while you play."""

    action_requested = QtCore.pyqtSignal(str)
    clip_requested = QtCore.pyqtSignal(dict)  # watch it in the main window
    clip_watched = QtCore.pyqtSignal(dict)  # it is playing in the overlay, so it isn't new any more
    list_toggled = QtCore.pyqtSignal(dict)  # add to Favorites or remove from there
    opened = QtCore.pyqtSignal()
    closed = QtCore.pyqtSignal()

    _found = QtCore.pyqtSignal(object)  # Playing, from the thread that looks for the game

    def __init__(self, art: ArtStore, games: GameArt, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._art = art
        self._games = games
        self.opened_at = 0.0
        self._cfg: dict[str, Any] = {}
        self._library: catalog.Library | None = None
        self._bookmarks: list[dict[str, Any]] = []
        self._status: dict[str, Any] | None = None
        self._replay: Status = _OFF
        self._autoclip: Status = _OFF
        self._running = self._busy = False
        self._playing = Playing()
        self._game_told = ""  # the running game according to the last status
        self._first_seen: dict[str, float] = {}
        self._hinted: dict[str, float] = {}
        self._had_status = False
        self._open = False
        self._away = False  # out of the picture for a screenshot, about to come back
        self._saved_lately = False
        self._said: tuple[str, str] | None = None  # what to say when it comes back from a screenshot
        self._slipped_at = 0.0  # when it closed because something else took the keyboard
        self._surface_: overlay_surface.Surface | None = None
        self._stage: _Stage | None = None
        self._messages: CornerMessages | None = None
        self._return = QtCore.QTimer(self)
        self._return.setSingleShot(True)
        self._return.timeout.connect(self._come_back)
        self._found.connect(self._on_found)

    # -------------------------------------------------------------- news from the app

    def set_config(self, cfg: dict[str, Any]) -> None:
        self._cfg = cfg
        if self._messages is not None:
            self._messages.set_corner(str(self._option("corner", "top-right")))
        if self._stage is not None:
            self._stage.dock.set_keys(cfg.get("shortcuts") or {})

    def set_status(
        self, status: dict[str, Any] | None, replay: Status, autoclip: Status, *, running: bool, busy: bool
    ) -> None:
        self._status, self._replay, self._autoclip = status, replay, autoclip
        self._running, self._busy = running, busy
        self._notice_game(game_in(status))
        self._had_status = True
        self._refresh()

    def set_library(self, library: catalog.Library) -> None:
        self._library = library
        self._refresh()

    def set_bookmarks(self, rows: list[dict[str, Any]]) -> None:
        self._bookmarks = rows
        self._refresh()

    # -------------------------------------------------------------- open, close, toggle

    def is_open(self) -> bool:
        return self._open

    def current_game(self) -> str:
        """The game that is running as far as the overlay knows, or ''. While it is open, no other window is in front."""
        return self._playing.game

    def open(self) -> None:
        if self._open:
            return
        self.opened_at = time.time()
        if self._messages is not None:
            self._messages.clear()
        self._find_game()
        stage = self._make_stage()
        self._open, self._away, self._saved_lately = True, False, False
        self._refresh()
        self._surface().show_full(stage)
        stage.wake(animated=True)
        self.opened.emit()

    def dismiss(self) -> None:
        """Back to the game."""
        self._close(give_back=True)

    def toggle(self) -> None:
        if self._open:
            self.dismiss()
        elif time.monotonic() - self._slipped_at > 0.4:  # else this very hotkey closed it by taking the keyboard
            self.open()

    def _close(self, *, give_back: bool) -> None:
        if not self._open:
            return
        was_away, self._open, self._away = self._away, False, False
        self._return.stop()
        self._said = None
        if self._stage is not None:
            if not was_away:
                self._surface().hide(self._stage, give_back=give_back)
            self._stage.sleep()
        self.closed.emit()

    def _abandoned(self) -> None:
        """Another window has the keyboard now. Leave it there and get out of the way."""
        if self._open and not self._away:
            self._slipped_at = time.monotonic()
            self._close(give_back=False)

    def shutdown(self) -> None:
        self._close(give_back=False)
        if self._messages is not None:
            self._messages.clear()
            self._messages.deleteLater()
            self._messages = None
        if self._stage is not None:
            self._stage.deleteLater()
            self._stage = None

    # -------------------------------------------------------------- messages

    def notify(self, message: str, kind: str = "info", action: str = "") -> bool:
        """Say how an action went, wherever the player is looking. False when it was not shown.

        `action` is the configuration name of the hotkey behind it, such as "save_clip": its key goes in front.
        """
        if self._away:
            self._said = (message, kind)
            if kind != "info":  # the screenshot has been taken
                self._come_back()
            return True
        if self._open and self._stage is not None:
            self._stage.notice.say(message, kind)
            if kind == "error" and self._saved_lately:
                self._allow_saving()
            return True
        if QtWidgets.QApplication.activeWindow() is not None:
            return False  # Clipz itself is in front and says it in its own window
        glyph, tone = NOTICE_MARKS.get(kind, ("info", "text_secondary"))
        key = key_text(self._shortcut(action)) if action and kind != "error" else ""
        return self._corner().show_message(
            message, key=key, glyph=glyph, tone=tone, passing=kind == "info", seconds=6.0 if kind == "error" else 3.6
        )

    def show_auto_clip_event(self, game: str, label: str) -> None:
        """"Triple kill clipped", in the corner while playing."""
        if not self._option("show_auto_clip_events", True):
            return
        title = catalog.event_title(label)
        if not title.endswith(("ed", "complete")):  # "Bomb defused" already says that something happened
            title = f"{title} clipped"
        if self._open and not self._away and self._stage is not None:
            self._stage.notice.say(title, "success")
        else:
            self._corner().show_message(
                title, canonical_game(game), clip={"trigger_type": label}, glyph="scissors", tone="success", seconds=4.5
            )

    def _notice_game(self, game: str) -> None:
        """Remember when a game was first seen, and introduce the overlay when one has just been started."""
        now = time.time()
        started = bool(game) and game != self._game_told
        self._game_told = game
        if not started:
            return
        self._first_seen[game] = now
        if self._had_status and now - self._hinted.get(game, 0.0) > _HINT_AGAIN:
            QtCore.QTimer.singleShot(2500, lambda: self._show_hint(game))

    def _show_hint(self, game: str) -> None:
        key = key_text(self._shortcut("toggle_overlay"))
        works = bool((self._cfg.get("shortcuts") or {}).get("global_enabled"))
        if not key or not works or not self._option("show_game_hint", True):
            return
        if self._open or self._game_told != game or QtWidgets.QApplication.activeWindow() is not None:
            return
        self._hinted[game] = time.time()
        save = key_text(self._shortcut("save_clip"))
        self._corner().show_message(
            ("Press ", Key(key), " to open the overlay"), (Key(save), " saves a clip") if save else "", seconds=6.0
        )

    # -------------------------------------------------------------- screenshots

    def prepare_screenshot(self, then: Callable[[], None]) -> None:
        """Get out of the picture, call `then`, and come back once `notify` has told how it went."""
        messages = self._messages is not None and self._messages.isVisible()
        if messages and self._messages is not None:
            self._messages.clear()
        if self._open and not self._away and self._stage is not None:
            self._away = True
            if self._stage.player.is_playing():
                self._stage.player.play_or_pause()
            self._stage.notice.dismiss()
            self._surface().hide(self._stage)
            QtCore.QTimer.singleShot(self._surface().settle, lambda: self._take(then))
        elif messages:
            QtCore.QTimer.singleShot(self._surface().settle, then)
        else:
            then()

    def _take(self, then: Callable[[], None]) -> None:
        if self._away:
            self._return.start(6000)  # come back in any case, even if nobody tells how it went
        then()

    def _come_back(self) -> None:
        self._return.stop()
        if not self._away or self._stage is None:
            return
        self._away = False
        self._refresh()
        self._surface().show_full(self._stage)
        self._stage.wake(animated=False)
        said, self._said = self._said, None
        if said is not None:
            self._stage.notice.say(*said)

    # -------------------------------------------------------------- building and filling the window

    def _surface(self) -> overlay_surface.Surface:
        if self._surface_ is None:
            self._surface_ = overlay_surface.pick()
        return self._surface_

    def _corner(self) -> CornerMessages:
        if self._messages is None:
            fonts.load_fonts()
            self._messages = CornerMessages(self._surface())
            self._messages.set_corner(str(self._option("corner", "top-right")))
        return self._messages

    def _make_stage(self) -> _Stage:
        if self._stage is None:
            fonts.load_fonts()
            stage = self._stage = _Stage(self._art, self._games)
            stage.left.connect(self.dismiss)
            stage.abandoned.connect(self._abandoned)
            stage.ticked.connect(self._refresh)
            stage.key_pressed.connect(self._on_key)
            stage.dock.triggered.connect(self._on_action)
            stage.reel.chosen.connect(self._watch)
            stage.player.list_toggled.connect(self.list_toggled)
            stage.player.open_requested.connect(self._watch_in_app)
            stage.player.closed.connect(self._stop_watching)
            stage.player.step_requested.connect(self._step)
            stage.player.progressed.connect(stage.reel.set_playing)
            self.set_config(self._cfg)
        return self._stage

    def _option(self, name: str, default: Any) -> Any:
        return (self._cfg.get("overlay") or {}).get(name, default)

    def _shortcut(self, name: str) -> str:
        return str((self._cfg.get("shortcuts") or {}).get(name) or "").strip()

    def _find_game(self) -> None:
        """Work out what is running. It rarely takes ten milliseconds, so the overlay nearly always opens with the answer."""
        known = game_in(self._status)
        self._playing = Playing(known, self._first_seen.get(known, 0.0)) if known else Playing()
        cfg = self._cfg
        front = (sysinfo.foreground_window() or (0, ""))[0] if sys.platform == "win32" else 0
        answer: list[Playing] = []

        def work() -> None:
            try:
                answer.append(look(cfg, front))
                self._found.emit(answer[0])
            except RuntimeError:  # the app is closing
                pass
            except Exception as exc:  # noqa: BLE001 (the overlay works without the game's name)
                print(f"[clipz] Could not tell which game is running: {exc}", file=sys.stderr, flush=True)

        thread = threading.Thread(target=work, name="clipz-look", daemon=True)
        thread.start()
        thread.join(0.08)
        if answer:
            self._merge(answer[0])

    def _merge(self, found: Playing) -> None:
        if not found.game:
            return
        game = self._playing.game or found.game  # what the recorder knows wins
        since = found.since if game == found.game else 0.0
        self._playing = Playing(game, since or self._playing.since or self._first_seen.setdefault(game, time.time()))

    def _on_found(self, found: Playing) -> None:
        before = self._playing
        self._merge(found)
        if self._playing != before:
            self._refresh()

    def _buffer_left(self, now: float) -> float:
        """How many seconds of the game could be saved."""
        if self._replay[2] != "ok":
            return 0.0
        recorder = (self._status or {}).get("recorder") or {}
        whole = float(recorder.get("replay_seconds") or (self._cfg.get("recorder") or {}).get("replay_seconds") or 60)
        started = float((self._status or {}).get("started_at") or 0.0)
        return max(0.0, min(whole, now - started)) if started else whole

    def _refresh(self) -> None:
        """Bring everything on the overlay up to date: once a second while it is open, and whenever there is news."""
        stage = self._stage
        if stage is None or not self._open or self._away:
            return
        now = time.time()
        found = sitting(self._library, self._bookmarks, self._playing, now)
        self._describe(stage.header, found, now)
        buffer = self._buffer_left(now)
        # Where recordings show the overlay, nothing since it was opened is worth keeping.
        cut = self.opened_at if self._surface().recorded else 0.0
        useful = buffer > 0 and buffer - (now - cut if cut else 0.0) >= _WORTH_SAVING
        replay = self._replay
        if buffer > 0 and not useful:
            replay = (replay[0], "Only this overlay is left in it.", "warn")
        stage.header.set_autoclip(self._autoclip)
        stage.dock.set_replay(replay, running=self._running, busy=self._busy)
        stage.dock.set_ready(clips=useful and not self._saved_lately, recording=buffer > 0)
        since = recording_since(self._status, now)
        stage.dock.set_recording(since, now)
        had_tiles = bool(stage.reel.tiles())
        stage.reel.set_empty_text(empty_text(buffer, key_text(self._shortcut("save_clip"))))
        stage.reel.set_sitting(found)
        stage.player.game = stage.reel.game
        stage.reel.set_now(now, buffer=buffer, cut=cut, recording=since)
        self._refresh_player(stage)
        if had_tiles != bool(stage.reel.tiles()):
            stage.arrange()

    def _describe(self, header: _Header, found: Sitting | None, now: float) -> None:
        header.set_clock(catalog.clock(dt.datetime.fromtimestamp(now)))
        header.set_way_back("Back to game" if self._playing.game else "Close")
        if found is None:
            header.set_game("", ["Your clips appear here while you play."])
        else:
            header.set_game(found.game, facts(found, now))

    def _refresh_player(self, stage: _Stage) -> None:
        clip = stage.player.clip()
        if clip is None or self._library is None:
            return
        fresh = next((each for each in self._library.clips if int(each["id"]) == int(clip["id"])), None)
        if fresh is None:
            self._stop_watching()
            return
        if fresh != clip:
            stage.player.refresh(fresh)
        self._sync_steps(stage)

    # -------------------------------------------------------------- what the player does

    def _on_key(self, event: QtGui.QKeyEvent) -> None:
        """Hotkeys that nobody caught before this window got them, because they are not registered with the system."""
        for action, _glyph, _label, name in (("toggle_overlay", "", "", "toggle_overlay"), *ACTIONS):
            wanted = QtGui.QKeySequence(self._shortcut(name), QtGui.QKeySequence.SequenceFormat.PortableText)
            if wanted.count() == 1 and wanted[0] == event.keyCombination() and not event.isAutoRepeat():
                if action == "toggle_overlay":
                    self.dismiss()
                elif self._stage is not None:
                    self._stage.dock.button(action).click()
                return

    def _on_action(self, action: str) -> None:
        if action in {"save", "save_30s"}:
            # Everything from before the overlay opened is in this clip, so a second click would only make a copy.
            self._saved_lately = True
            QtCore.QTimer.singleShot(4000, self._allow_saving)
            self._refresh()
            self.action_requested.emit(action)
        elif action == "toggle_recording" and recording_since(self._status) is None:
            self.dismiss()  # a recording of the game should start with the game
            QtCore.QTimer.singleShot(self._surface().settle, lambda: self.action_requested.emit(action))
        elif action in {"open_app", "open_clips", "open_settings"}:
            self._close(give_back=False)
            self.action_requested.emit(action)
        else:
            self.action_requested.emit(action)

    def _allow_saving(self) -> None:
        self._saved_lately = False
        self._refresh()

    def _watch(self, clip: Clip) -> None:
        stage = self._stage
        if stage is None:
            return
        stage.player.load(clip)
        stage.arrange()
        stage.player.start()
        stage.reel.set_playing(int(clip["id"]))
        self._sync_steps(stage)
        self.clip_watched.emit(clip)

    @staticmethod
    def _sync_steps(stage: _Stage) -> None:
        clip = stage.player.clip()
        if clip is not None:
            before, after = (stage.reel.neighbour(int(clip["id"]), step) is not None for step in (-1, 1))
            stage.player.set_steps(before, after)

    def _step(self, direction: int) -> None:
        clip = self._stage.player.clip() if self._stage is not None else None
        if self._stage is not None and clip is not None:
            other = self._stage.reel.neighbour(int(clip["id"]), direction)
            if other is not None:
                self._watch(other)

    def _stop_watching(self) -> None:
        if self._stage is not None:
            self._stage.player.stop()
            self._stage.reel.set_playing(-1)
            self._stage.arrange()
            self._stage.setFocus()

    def _watch_in_app(self, clip: Clip) -> None:
        self._close(give_back=False)
        self.clip_requested.emit(clip)


__all__ = ["GameOverlay"]
