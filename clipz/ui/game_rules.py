"""What Clipz clips by itself in each game: your games in a list, each opening in place with a tick for every play."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from PyQt6 import QtCore, QtGui, QtWidgets

from .. import catalog, games_live
from ..games import canonical_game
from ..games_live import LOUD_WORKS_HERE, Cue, GameProfile, GameSettings, PlayType, in_words, listed
from ..games_live.screen import cues_folder
from ..theme import PALETTE
from . import fonts, icons
from .gameart import GameArt
from .marks import paint_disc
from .widgets import Number, StatusDot, ToggleSwitch, separator, setting_row

Qt = QtCore.Qt

_SIDE = 22  # margin left and right of what is on the card
_TEXT = 82  # where the words begin, right of the game's icon
_FIELD = 150
_AIR = 10  # around a tick box, for its highlight
_LEFT = (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter).value
_NO_GAMES = {"", "desktop", "unknown"}  # where clips land that were saved outside of a game
_SYSTEMS = {"win32": "Windows", "darwin": "macOS", "linux": "Linux"}


# ------------------------------------------------------------------ one play


class PlayTick(QtWidgets.QAbstractButton):
    """A kind of play and whether it is clipped, with the medal that such a clip carries."""

    _BOX = 18
    _DISC = 17

    def __init__(self, play: PlayType, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.key = play.key
        self._kills = catalog.kills({"trigger_type": play.label})
        self.setText(play.name)
        self.setAccessibleName(play.name)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFixedHeight(38)

    def sizeHint(self) -> QtCore.QSize:  # noqa: N802
        words = QtGui.QFontMetrics(fonts.text(14, 500)).horizontalAdvance(self.text())
        return QtCore.QSize(_AIR + 28 + words + (self._DISC + 9 if self._kills else 0) + _AIR, 38)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = QtGui.QPainter(self)
        painter.setRenderHints(QtGui.QPainter.RenderHint.Antialiasing | QtGui.QPainter.RenderHint.TextAntialiasing)
        area = QtCore.QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self.isEnabled() and (self.underMouse() or self.hasFocus()):
            painter.setPen(QtGui.QPen(QtGui.QColor("#ffffff"), 2) if self.hasFocus() else Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor(PALETTE["bg_elevated"]))
            painter.drawRoundedRect(area, 9, 9)
        painter.setOpacity(1.0 if self.isEnabled() else 0.45)
        box = QtCore.QRectF(_AIR, (self.height() - self._BOX) / 2, self._BOX, self._BOX)
        if self.isChecked():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor("#ffffff"))
            painter.drawRoundedRect(box, 5, 5)
            painter.drawPixmap(box.topLeft() + QtCore.QPointF(2, 2), icons.pixmap("check", PALETTE["bg_base"], 14, 3.2))
        else:
            painter.setPen(QtGui.QPen(QtGui.QColor(PALETTE["border_strong"]), 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(box.adjusted(0.75, 0.75, -0.75, -0.75), 4.5, 4.5)
        font = fonts.text(14, 500)
        painter.setFont(font)
        painter.setPen(QtGui.QColor(PALETTE["text_primary" if self.isChecked() else "text_secondary"]))
        painter.drawText(QtCore.QRectF(38, 0, self.width() - 38, self.height()), _LEFT, self.text())
        if self._kills:
            tier = "gold" if self._kills >= 5 else {4: "silver", 3: "bronze"}.get(self._kills, "text_primary")
            x = 38 + QtGui.QFontMetrics(font).horizontalAdvance(self.text()) + 9 + self._DISC / 2
            painter.setOpacity(painter.opacity() * (1.0 if self.isChecked() else 0.5))
            paint_disc(painter, QtCore.QPointF(x, self.height() / 2), self._DISC, tier, self._kills)


class _Ticks(QtWidgets.QWidget):
    """The plays of a game in as many columns as fit."""

    toggled = QtCore.pyqtSignal(str, bool)

    def __init__(self, plays: Iterable[PlayType], settings: GameSettings, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self.ticks: dict[str, PlayTick] = {}
        for play in plays:
            tick = PlayTick(play, self)
            tick.setChecked(settings.plays.get(play.key, False))
            tick.toggled.connect(lambda on, key=play.key: self.toggled.emit(key, on))
            self.ticks[play.key] = tick
        self._widest = max((tick.sizeHint().width() for tick in self.ticks.values()), default=1)

    def _columns(self, width: int) -> int:
        return max(1, min(3, width // self._widest))

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        columns = self._columns(width)
        return -(-len(self.ticks) // columns) * 40

    def sizeHint(self) -> QtCore.QSize:  # noqa: N802
        return QtCore.QSize(self._widest * 2, self.heightForWidth(self._widest * 2))

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        columns = self._columns(self.width())
        across = self.width() // columns
        for index, tick in enumerate(self.ticks.values()):
            tick.setGeometry(index % columns * across, index // columns * 40, across - 4, 38)


# ------------------------------------------------------------------ something to look for on the screen


class _CueRow(QtWidgets.QWidget):
    changed = QtCore.pyqtSignal()
    change_requested = QtCore.pyqtSignal(object)
    removed = QtCore.pyqtSignal(object)

    def __init__(self, cue: Cue, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self.cue = cue
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(0, 6, 0, 6)
        row.setSpacing(12)
        picture = QtWidgets.QLabel()
        picture.setFixedSize(104, 40)
        picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        picture.setStyleSheet("background: #000000; border-radius: 6px;")
        image = QtGui.QPixmap(str(cues_folder() / cue.image))
        if not image.isNull():
            picture.setPixmap(image.scaled(96, 34, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        name = QtWidgets.QLabel(cue.name)
        name.setObjectName("settingTitle")
        change = QtWidgets.QPushButton("Change")
        change.setObjectName("textLink")
        change.setAccessibleName(f"Change {cue.name}")
        change.clicked.connect(lambda: self.change_requested.emit(self.cue))
        remove = QtWidgets.QPushButton("Remove")
        remove.setObjectName("textLink")
        remove.setAccessibleName(f"Remove {cue.name}")
        remove.clicked.connect(lambda: self.removed.emit(self.cue))
        switch = ToggleSwitch()
        switch.setAccessibleName(f"Look for {cue.name}")
        switch.setChecked(cue.on)
        switch.toggled.connect(self._switch)
        for button in (change, remove):
            button.setCursor(Qt.CursorShape.PointingHandCursor)
        row.addWidget(picture)
        row.addWidget(name, 1)
        row.addWidget(change)
        row.addWidget(remove)
        row.addWidget(switch)

    def _switch(self, on: bool) -> None:
        self.cue.on = on
        self.changed.emit()


# ------------------------------------------------------------------ one game


class _Head(QtWidgets.QAbstractButton):
    """The line of a game that is always there. Opens and closes the rest."""

    _ICON = 44

    def __init__(self, game: str, art: GameArt, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self._art = art
        self._summary, self._state, self._kind = "", "", "off"
        self.setText(game)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFixedHeight(72)
        self.switch = ToggleSwitch(self)
        self.switch.setAccessibleName(f"Auto-clipping in {game}")

    def set_face(self, summary: str, state: str, kind: str, *, switch: bool) -> None:
        self._summary, self._state, self._kind = summary, state, kind
        self.switch.setVisible(switch)
        self.setAccessibleName(f"{self.text()}. {state + '. ' if state else ''}{summary}")
        self.update()

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.switch.resize(self.switch.sizeHint())
        self.switch.move(self.width() - _SIDE - 34 - self.switch.width(), (self.height() - self.switch.height()) // 2)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = QtGui.QPainter(self)
        painter.setRenderHints(QtGui.QPainter.RenderHint.Antialiasing | QtGui.QPainter.RenderHint.TextAntialiasing)
        if self.underMouse() or self.hasFocus():
            painter.setPen(QtGui.QPen(QtGui.QColor("#ffffff"), 2) if self.hasFocus() else Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor(PALETTE["bg_elevated"]))
            painter.drawRoundedRect(QtCore.QRectF(self.rect()).adjusted(9, 4, -9, -4), 10, 10)
        painter.drawPixmap(_SIDE, (self.height() - self._ICON) // 2, self._art.icon(self.text(), self._ICON, self.devicePixelRatioF()))
        room = self.switch.x() - 16 - _TEXT
        bold, plain = fonts.text(16, 600), fonts.text(14, 400)
        state = 24 + QtGui.QFontMetrics(plain).horizontalAdvance(self._state) if self._state else 0
        name = QtGui.QFontMetrics(bold).elidedText(self.text(), Qt.TextElideMode.ElideRight, max(60, room - state))
        painter.setFont(bold)
        painter.setPen(QtGui.QColor(PALETTE["text_primary"]))
        painter.drawText(QtCore.QRect(_TEXT, 14, room, 22), _LEFT, name)
        painter.setFont(plain)
        if self._state:
            x = _TEXT + QtGui.QFontMetrics(bold).horizontalAdvance(name) + 16
            colour = QtGui.QColor(StatusDot.color(self._kind))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(colour)
            painter.drawEllipse(QtCore.QPointF(x, 26), 3.5, 3.5)
            painter.setPen(colour if self._kind != "off" else QtGui.QColor(PALETTE["text_muted"]))
            painter.drawText(QtCore.QRect(x + 9, 15, 260, 21), _LEFT, self._state)
        painter.setPen(QtGui.QColor(PALETTE["text_secondary"]))
        words = QtGui.QFontMetrics(plain).elidedText(self._summary, Qt.TextElideMode.ElideRight, room)
        painter.drawText(QtCore.QRect(_TEXT, 37, room, 20), _LEFT, words)
        arrow = icons.pixmap("chevron_up" if self.isChecked() else "chevron_down", PALETTE["text_muted"], 16, 2.2)
        painter.drawPixmap(self.width() - _SIDE - 17, (self.height() - 16) // 2, arrow)


class GameRow(QtWidgets.QWidget):
    """A game, and on demand everything that can be chosen for it."""

    edited = QtCore.pyqtSignal()
    opened = QtCore.pyqtSignal()
    teach_requested = QtCore.pyqtSignal(object)  # the Cue to change, or None for a new one
    set_up_requested = QtCore.pyqtSignal(object)  # its integration status

    def __init__(self, game: str, art: GameArt, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.game = game
        self.profile: GameProfile | None = games_live.profile_of(game)
        self.settings = games_live.settings_for({}, game)
        self.status: Any = None  # of the file that Clipz puts into the game's folder, for the games that need one
        self.playing = self.heard = False
        self.problem = ""
        self.body: QtWidgets.QWidget | None = None
        self.ticks: _Ticks | None = None
        self._column = QtWidgets.QVBoxLayout(self)
        self._column.setContentsMargins(0, 0, 0, 0)
        self._column.setSpacing(0)
        self.head = _Head(game, art, self)
        self.head.toggled.connect(self._open)
        self.head.switch.toggled.connect(self._switch)
        self._column.addWidget(self.head)
        self._refresh()

    # -------------------------------------------------------------- what is known about the game

    def load(self, settings: GameSettings) -> None:
        if settings != self.settings:
            self.settings = settings
            self._rebuild()
        self.head.switch.blockSignals(True)
        self.head.switch.setChecked(settings.enabled)
        self.head.switch.blockSignals(False)
        self._refresh()

    def set_status(self, status: Any) -> None:
        state = getattr(self.status, "state", "")
        self.status = status
        if getattr(status, "state", "") != state:
            self._rebuild()
        self._refresh()

    def set_live(self, playing: bool, heard: bool, problem: str) -> None:
        if (playing, heard, problem) != (self.playing, self.heard, self.problem):
            news = heard != self.heard or problem != self.problem
            self.playing, self.heard, self.problem = playing, heard, problem
            if news:
                self._rebuild()
            self._refresh()

    def _runs_here(self) -> bool:
        return self.profile is None or self.profile.here()

    def _needs_file(self) -> bool:
        return self.status is not None and self.status.state in {"missing", "outdated"}

    def _state(self) -> tuple[str, str]:
        if not self._runs_here():
            assert self.profile is not None
            return f"Only on {listed([_SYSTEMS[each] for each in self.profile.systems if each in _SYSTEMS])}", "off"
        if self.settings.catches_anything():
            if self.problem:
                return "Needs attention", "error"
            if self._needs_file():
                return "Not set up yet", "warn"
            if self.profile is not None and self.profile.needs_name and not self.settings.player_name:
                return "Needs your name", "warn"
        return ("Playing now", "ok") if self.playing else ("", "off")

    def _refresh(self) -> None:
        state, kind = self._state()
        useful = self._runs_here() and (self.profile is not None or self.settings.catches_anything() or not self.settings.enabled)
        self.head.set_face(in_words(self.settings), state, kind, switch=useful)
        if self.body is not None:
            self.body.setEnabled(self.settings.enabled)

    # -------------------------------------------------------------- opening and closing

    def _open(self, wanted: bool) -> None:
        if wanted:
            self.body = self._build()
            self._column.addWidget(self.body)
            self._refresh()
            self.opened.emit()
        elif self.body is not None:
            self._column.removeWidget(self.body)
            self.body.hide()
            self.body.deleteLater()
            self.body = self.ticks = None

    def _rebuild(self) -> None:
        if self.body is not None:
            self._open(False)
            self._open(True)

    # -------------------------------------------------------------- the inside

    def _build(self) -> QtWidgets.QWidget:
        body = QtWidgets.QWidget(self)
        column = QtWidgets.QVBoxLayout(body)
        column.setContentsMargins(_TEXT - _AIR, 0, _SIDE, 18)
        column.setSpacing(0)

        def add(widget: QtWidgets.QWidget) -> None:
            holder = QtWidgets.QHBoxLayout()
            holder.setContentsMargins(_AIR, 0, 0, 0)
            holder.addWidget(widget)
            column.addLayout(holder)

        profile = self.profile
        if self.problem:
            add(self._words(self.problem, "errorText"))
            column.addSpacing(8)
        if profile is not None:
            step = self._step(profile)
            if step is not None:
                add(step)
                column.addSpacing(10)
            if profile.needs_name:
                add(self._name_row())
            self.ticks = _Ticks(profile.plays, self.settings, body)
            self.ticks.toggled.connect(self._tick)
            column.addWidget(self.ticks)  # without the margin, so that the boxes line up with the words around them
            column.addSpacing(8)
        if self._runs_here():
            if profile is not None:
                add(separator())
            add(self._cue_head(known=profile is not None))
            for cue in self.settings.cues:
                row = _CueRow(cue, body)
                row.changed.connect(self._changed)
                row.change_requested.connect(self.teach_requested)
                row.removed.connect(self._forget)
                add(row)
            if self.settings.cues:
                column.addSpacing(6)
            if LOUD_WORKS_HERE:
                add(separator())
                loud = ToggleSwitch()
                loud.setChecked(self.settings.loud)
                loud.setAccessibleName(f"Clip loud moments in {self.game}")
                loud.toggled.connect(lambda on: self._set("loud", on))
                add(setting_row("Loud moments", "Also clip when your microphone suddenly gets loud in this game.", loud))
            for title, hint, key in (
                ("Start before the play", "How much of the game comes before the first play.", "before"),
                ("Keep recording after it", "So the clip also has what happens next.", "after"),
            ):
                add(separator())
                add(setting_row(title, hint, self._seconds(key, title), control_width=_FIELD))
        column.addSpacing(6)
        foot = self._foot(profile)
        foot.setContentsMargins(_AIR, 0, 0, 0)
        column.addLayout(foot)
        return body

    @staticmethod
    def _words(text: str, name: str = "settingHint") -> QtWidgets.QLabel:
        label = QtWidgets.QLabel(text)
        label.setObjectName(name)
        label.setWordWrap(True)
        return label

    def _step(self, profile: GameProfile) -> QtWidgets.QWidget | None:
        """The one thing that has to happen before the game reports anything."""
        if not profile.here() or self.heard or not (self._needs_file() or profile.setup):
            return None
        box = QtWidgets.QFrame()
        box.setObjectName("step")
        row = QtWidgets.QHBoxLayout(box)
        row.setContentsMargins(14, 11, 12, 11)
        row.setSpacing(16)
        words = QtWidgets.QVBoxLayout()
        words.setSpacing(3)
        title = QtWidgets.QLabel("To do once")
        title.setObjectName("settingTitle")
        words.addWidget(title)
        if self._needs_file():
            words.addWidget(self._words("Clipz puts a small file into the game's folder, and the game then reports your plays.", "mutedText"))
        if profile.setup:
            words.addWidget(self._words(profile.setup, "mutedText"))
        row.addLayout(words, 1)
        if self._needs_file():
            button = QtWidgets.QPushButton("Update" if self.status.state == "outdated" else "Set up")
            button.setProperty("play", "true")
            button.clicked.connect(lambda: self.set_up_requested.emit(self.status))
            row.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        return box

    def _name_row(self) -> QtWidgets.QWidget:
        line = QtWidgets.QLineEdit(self.settings.player_name)
        line.setAccessibleName(f"Your name in {self.game}")
        line.textChanged.connect(lambda text: self._set("player_name", text.strip()))
        return setting_row("Your name in the game", "So that Clipz can tell your plays from everybody else's.", line, control_width=210)

    def _cue_head(self, *, known: bool) -> QtWidgets.QWidget:
        button = QtWidgets.QPushButton("Show a play")
        if not known:
            button.setProperty("play", "true" if not self.settings.cues else "false")
        button.clicked.connect(lambda: self.teach_requested.emit(None))
        hint = "In one of your clips, draw a box around a kill line or a word. Clipz saves a clip whenever it appears."
        if known:
            hint = "For anything that isn't in the list above. " + hint
        else:
            hint = "This game doesn't tell other programs what happens in it. " + hint
        return setting_row("Plays you show Clipz", hint, button)

    def _seconds(self, key: str, title: str) -> Number:
        field = Number()
        field.setRange(0, 300)
        field.setSuffix(" seconds")
        field.setSpecialValueText("As usual")
        field.setValue(getattr(self.settings, key))
        field.setAccessibleName(title)
        field.valueChanged.connect(lambda value: self._set(key, value))
        return field

    def _foot(self, profile: GameProfile | None) -> QtWidgets.QHBoxLayout:
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(18)
        words = profile.how if profile else ""
        if profile is not None and profile.buffer_seconds:
            words += f" Your plays arrive only then, so Clipz keeps the last {round(profile.buffer_seconds / 60)} minutes ready in this game."
        row.addWidget(self._words(words), 1)
        reset = QtWidgets.QPushButton("Use the defaults")
        reset.setObjectName("textLink")
        reset.setCursor(Qt.CursorShape.PointingHandCursor)
        reset.clicked.connect(self._reset)
        row.addWidget(reset, 0, Qt.AlignmentFlag.AlignBottom)
        return row

    # -------------------------------------------------------------- changes

    def _changed(self) -> None:
        self._refresh()
        self.edited.emit()

    def _set(self, key: str, value: Any) -> None:
        if getattr(self.settings, key) != value:
            setattr(self.settings, key, value)
            self._changed()

    def _switch(self, on: bool) -> None:
        self._set("enabled", on)

    def _tick(self, key: str, on: bool) -> None:
        self.settings.plays[key] = on
        self._changed()

    def _reset(self) -> None:
        """Back to the defaults. What the player taught stays: it can't be brought back with a click."""
        fresh = games_live.settings_for({}, self.game)
        fresh.cues, fresh.player_name = self.settings.cues, self.settings.player_name
        if fresh != self.settings:
            self.load(fresh)
            self.edited.emit()

    def add_cue(self, cue: Cue, replaces: Cue | None = None) -> None:
        cues = [each for each in self.settings.cues if each is not replaces]
        cues.insert(self.settings.cues.index(replaces) if replaces in self.settings.cues else len(cues), cue)
        self.settings.cues = cues
        self._rebuild()
        self._changed()

    def _forget(self, cue: Cue) -> None:
        # Its picture stays until the settings are saved, because "Undo changes" has to bring it back.
        self.settings.cues = [each for each in self.settings.cues if each is not cue]
        QtCore.QTimer.singleShot(0, self._rebuild)  # the button that asked for this is in the part that goes away
        self._changed()


# ------------------------------------------------------------------ the list


class GameRules(QtWidgets.QWidget):
    """Your games, and below them the others that Clipz knows."""

    edited = QtCore.pyqtSignal()
    teach_requested = QtCore.pyqtSignal(str, object)  # game, and the Cue to change or None
    set_up_requested = QtCore.pyqtSignal(object)
    look_again_requested = QtCore.pyqtSignal()
    revealed = QtCore.pyqtSignal(object)  # a widget that the page should scroll to

    def __init__(self, art: GameArt, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._art = art
        self._cfg: dict[str, Any] = {}
        self._rows: dict[str, GameRow] = {}
        self._installed: list[str] = []
        self._played: list[str] = []  # games with clips
        self._statuses: dict[str, Any] = {}
        self._live = ""
        self._searched = False
        column = QtWidgets.QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(26)
        again = QtWidgets.QPushButton("Look again")
        again.setObjectName("textLink")
        again.setCursor(Qt.CursorShape.PointingHandCursor)
        again.clicked.connect(self.look_again_requested)
        self._yours, self._yours_rows, self._note = self._card(
            "Your games", "Clipz notices which one you play. Choose what counts as a play in each of them.", again
        )
        self.more = QtWidgets.QPushButton("Show them")
        self.more.setCheckable(True)
        self.more.toggled.connect(self._show_more)
        self._others, self._others_rows, _note = self._card(
            "More games Clipz knows", "Not found on this computer. You can choose their plays before you install them.", self.more
        )
        column.addWidget(self._yours)
        column.addWidget(self._others)
        art.changed.connect(lambda: [row.head.update() for row in self._rows.values()])
        self._arrange()

    @staticmethod
    def _card(title: str, words: str, button: QtWidgets.QPushButton) -> tuple[QtWidgets.QFrame, QtWidgets.QVBoxLayout, QtWidgets.QLabel]:
        card = QtWidgets.QFrame()
        card.setObjectName("card")
        column = QtWidgets.QVBoxLayout(card)
        column.setContentsMargins(0, 20, 0, 10)
        column.setSpacing(0)
        head = QtWidgets.QHBoxLayout()
        head.setContentsMargins(_SIDE, 0, _SIDE, 10)
        titles = QtWidgets.QVBoxLayout()
        titles.setSpacing(4)
        heading = QtWidgets.QLabel(title)
        heading.setObjectName("cardTitle")
        note = QtWidgets.QLabel(words)
        note.setObjectName("mutedText")
        note.setWordWrap(True)
        titles.addWidget(heading)
        titles.addWidget(note)
        head.addLayout(titles, 1)
        head.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        column.addLayout(head)
        rows = QtWidgets.QVBoxLayout()
        rows.setSpacing(0)
        column.addLayout(rows)
        empty = QtWidgets.QLabel()
        empty.setObjectName("settingHint")
        empty.setWordWrap(True)
        empty.setContentsMargins(_SIDE, 6, _SIDE, 12)
        column.addWidget(empty)
        empty.hide()
        return card, rows, empty

    # -------------------------------------------------------------- content

    def load(self, cfg: dict[str, Any]) -> None:
        self._cfg = cfg
        self._arrange()
        for game, row in self._rows.items():
            row.load(games_live.settings_for(cfg, game))

    def store(self, cfg: dict[str, Any]) -> None:
        for row in self._rows.values():
            games_live.store_settings(cfg, row.settings)

    def set_found(self, installed: Iterable[str], statuses: Iterable[Any]) -> None:
        """The games on this computer, and the state of the files that some of them need."""
        self._searched = True
        self._statuses = {canonical_game(status.name): status for status in statuses if status.found}
        self._installed = [canonical_game(name) for name in installed] + list(self._statuses)
        self._arrange()

    def set_played(self, games: Iterable[str]) -> None:
        played = [canonical_game(game) for game in games]
        if played != self._played:
            self._played = played
            self._arrange()

    def set_live(self, game: str, source: dict[str, Any] | None) -> None:
        """Which game is being played, and what its source says."""
        game = canonical_game(game) if game else ""
        if game != self._live:
            self._live = game
            self._arrange()
        about = source or {}
        mine = canonical_game(str(about.get("game") or "")) == game
        for name, row in self._rows.items():
            now = bool(game) and name == game
            row.set_live(now, now and mine and bool(about.get("heard_at")), str(about.get("problem") or "") if now and mine else "")

    def row(self, game: str) -> GameRow | None:
        return self._rows.get(canonical_game(game))

    def show_game(self, game: str) -> None:
        """Open one game, also one that Clipz hadn't heard of before."""
        game = canonical_game(game)
        if game.lower() in _NO_GAMES:
            return
        if game not in self._rows:
            self._played.append(game)
            self._arrange()
        row = self._rows[game]
        if not self._yours.isAncestorOf(row):
            self.more.setChecked(True)
        row.head.setChecked(True)
        QtCore.QTimer.singleShot(0, lambda: self.revealed.emit(row))

    # -------------------------------------------------------------- order

    def _arrange(self) -> None:
        named = {*self._installed, *self._played, *games_live.configured_games(self._cfg), self._live}
        yours = sorted((name for name in named if name.lower() not in _NO_GAMES), key=self._order)
        others = sorted((each.name for each in games_live.PROFILES if each.name not in named), key=self._order)
        for name in (*yours, *others):
            if name not in self._rows:
                self._rows[name] = self._new_row(name)
        for name in [name for name in self._rows if name not in named and name not in others]:
            self._rows.pop(name).deleteLater()
        for name, row in self._rows.items():
            row.set_status(self._statuses.get(name))
        for layout, names in ((self._yours_rows, yours), (self._others_rows, others)):
            if [layout.itemAt(index).widget() for index in range(layout.count())] != [self._rows[name] for name in names]:
                while layout.count():
                    layout.takeAt(0)
                for name in names:
                    layout.addWidget(self._rows[name])
        self._note.setText(
            "No games were found yet. A game appears here once you play it, or once you have a clip of it."
            if self._searched
            else "Looking for games"
        )
        self._note.setVisible(not yours)
        self._others.setVisible(bool(others))
        self._show_more(self.more.isChecked())

    def _order(self, name: str) -> tuple[bool, bool, str]:
        profile = games_live.profile_of(name)
        return name != self._live, profile is None or not profile.here(), name.lower()

    def _new_row(self, name: str) -> GameRow:
        row = GameRow(name, self._art, self)
        row.load(games_live.settings_for(self._cfg, name))
        row.edited.connect(self.edited)
        row.opened.connect(lambda: self.revealed.emit(row))
        row.teach_requested.connect(lambda cue: self.teach_requested.emit(name, cue))
        row.set_up_requested.connect(self.set_up_requested)
        return row

    def _show_more(self, wanted: bool) -> None:
        self.more.setText("Hide them" if wanted else "Show them")
        for index in range(self._others_rows.count()):
            self._others_rows.itemAt(index).widget().setVisible(wanted)
        for index in range(self._yours_rows.count()):
            self._yours_rows.itemAt(index).widget().setVisible(True)
