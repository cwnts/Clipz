"""The frame around every page: the rail with your games, the recorder strip with its hotkeys, and the status panel."""

from __future__ import annotations

from typing import Any

from PyQt6 import QtCore, QtGui, QtWidgets

from ..theme import PALETTE
from . import fonts, icons, motion
from .gameart import GameArt
from .marks import key_text, key_width, paint_key
from .status import Status, describe_eco, format_bytes, format_duration
from .widgets import StatusDot, ToggleSwitch, repolish, separator

Qt = QtCore.Qt

RAIL = 78  # width of the rail
STRIP = 54  # height of the recorder strip

_LEFT = (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter).value
_CENTER = Qt.AlignmentFlag.AlignCenter.value


def _begin(widget: QtWidgets.QWidget) -> QtGui.QPainter:
    painter = QtGui.QPainter(widget)
    painter.setRenderHints(QtGui.QPainter.RenderHint.Antialiasing | QtGui.QPainter.RenderHint.TextAntialiasing)
    return painter


def _ring(painter: QtGui.QPainter, rect: QtCore.QRectF, radius: float) -> None:
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QtGui.QPen(QtGui.QColor("#ffffff"), 2))
    painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), radius, radius)


# ------------------------------------------------------------------ the rail


class _Quiet(QtWidgets.QAbstractButton):
    """A self-painted button that repaints when the pointer comes and goes."""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)  # repaints on enter and leave


class _RailButton(_Quiet):
    """A place on a rail. The pointer fades its background in, and a pill on the left edge marks where you are."""

    def __init__(self, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self._over = 0.0  # 0 the pointer is elsewhere, 1 it is here
        self._fading: QtCore.QVariantAnimation | None = None

    def _fade(self, target: float) -> None:
        if self._fading is not None:
            self._fading.stop()
            self._fading.deleteLater()

        def step(value: float) -> None:
            self._over = float(value)
            self.update()

        self._fading = motion.animate(self, self._over, target, 130, step)

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:  # noqa: N802
        super().enterEvent(event)
        self._fade(1.0)

    def leaveEvent(self, event: QtCore.QEvent) -> None:  # noqa: N802
        super().leaveEvent(event)
        self._fade(0.0)

    def _paint_ground(self, painter: QtGui.QPainter) -> None:
        painter.setPen(Qt.PenStyle.NoPen)
        on = self.isChecked()
        ground = QtGui.QColor(PALETTE["bg_elevated"])
        ground.setAlphaF(1.0 if on else 0.6 * self._over)
        painter.setBrush(ground)
        painter.drawRoundedRect(QtCore.QRectF(self.rect()).adjusted(5, 0, 0, 0), 11, 11)
        if on:
            painter.setBrush(QtGui.QColor(PALETTE["text_primary"]))
            painter.drawRoundedRect(QtCore.QRectF(0, self.height() / 2 - 13, 3, 26), 1.5, 1.5)
        if self.hasFocus():
            _ring(painter, QtCore.QRectF(self.rect()).adjusted(5, 0, 0, 0), 10)


class RailItem(_RailButton):
    """A place in Clipz: an icon with its name below."""

    def __init__(self, glyph: str, label: str, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self._glyph = glyph
        self.setText(label)
        self.setAccessibleName(label)
        self.setFixedSize(RAIL - 12, 56)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = _begin(self)
        self._paint_ground(painter)
        colour = PALETTE["text_primary" if self.isChecked() or self.underMouse() else "text_secondary"]
        painter.drawPixmap((self.width() + 5 - 22) // 2, 9, icons.pixmap(self._glyph, colour, 22))
        painter.setFont(fonts.text(12, 500))
        painter.setPen(QtGui.QColor(colour))
        painter.drawText(QtCore.QRect(5, 33, self.width() - 5, 17), _CENTER, self.text())


class GameTile(_RailButton):
    """One of your games, by its icon."""

    _ICON = 42

    def __init__(self, name: str, games: GameArt, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self.name = name
        self._games = games
        self.setAccessibleName(name)
        self.setFixedSize(RAIL - 12, 52)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = _begin(self)
        self._paint_ground(painter)
        spot = QtCore.QPoint((self.width() + 5 - self._ICON) // 2, (self.height() - self._ICON) // 2)
        painter.setOpacity(1.0 if self.isChecked() or self.hasFocus() else 0.78 + 0.22 * self._over)
        painter.drawPixmap(spot, self._games.icon(self.name, self._ICON, self.devicePixelRatioF()))


class _Mark(_Quiet):
    """The Clipz mark at the top of the rail."""

    def __init__(self, icon: QtGui.QIcon, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self._icon = icon
        self.setAccessibleName("Clipz, home")
        self.setFixedSize(RAIL, STRIP)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = _begin(self)
        self._icon.paint(painter, (self.width() - 34) // 2, (self.height() - 34) // 2 + 1, 34, 34)
        if self.hasFocus():
            _ring(painter, QtCore.QRectF(self.rect()).adjusted(18, 6, -18, -5), 11)


class Rail(QtWidgets.QWidget):
    """Where you can go. Your games sit in the middle, most clips first."""

    place_requested = QtCore.pyqtSignal(str)  # home, clips, favorites or game:<name>
    settings_requested = QtCore.pyqtSignal()

    def __init__(self, icon: QtGui.QIcon, games: GameArt, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self._games = games
        self._tiles: list[GameTile] = []
        self._place = "home"
        self.setFixedWidth(RAIL)
        self.mark = _Mark(icon, self)
        self.mark.clicked.connect(lambda: self.place_requested.emit("home"))
        self.items: dict[str, RailItem] = {}
        for key, glyph, label in (("home", "home", "Home"), ("clips", "clips", "Clips"), ("favorites", "star", "Favorites")):
            item = RailItem(glyph, label, self)
            item.setToolTip(label)
            item.clicked.connect(lambda _checked=False, k=key: self.place_requested.emit(k))
            self.items[key] = item
        self.settings = RailItem("gear", "Settings", self)
        self.settings.clicked.connect(self.settings_requested)
        games.changed.connect(lambda: [tile.update() for tile in self._tiles])

    def set_settings_key(self, sequence: str) -> None:
        key = key_text(sequence)
        self.settings.setToolTip(f"Settings ({key})" if key else "Settings")

    def set_games(self, games: list[tuple[str, int]]) -> None:
        if [name for name, _count in games] != [tile.name for tile in self._tiles]:
            for tile in self._tiles:
                tile.hide()
                tile.deleteLater()
            self._tiles = []
            for name, _count in games:
                tile = GameTile(name, self._games, self)
                tile.clicked.connect(lambda _checked=False, n=name: self.place_requested.emit(f"game:{n}"))
                self._tiles.append(tile)
        for tile, (name, count) in zip(self._tiles, games):
            tile.setToolTip(f"{name}, {count} clip{'' if count == 1 else 's'}")
        self._arrange()
        self.set_place(self._place)

    def set_place(self, place: str) -> None:
        """Mark where you are. "settings" and "" (nowhere) are places too."""
        self._place = place
        for key, item in self.items.items():
            item.setChecked(key == place)
        self.settings.setChecked(place == "settings")
        for tile in self._tiles:
            tile.setChecked(place == f"game:{tile.name}")

    def _arrange(self) -> None:
        y = STRIP + 6
        for item in self.items.values():
            item.move(6, y)
            y += item.height() + 4
        self._line = y + 8
        bottom = self.height() - self.settings.height() - 10
        self.settings.move(6, bottom)
        y = self._line + 13
        for tile in self._tiles:  # what doesn't fit is still a filter on the Clips page
            fits = y + tile.height() <= bottom - 8
            tile.setVisible(fits)
            tile.move((RAIL - tile.width()) // 2, y)
            y += tile.height() + 6

    _line = 0

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._arrange()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        if self._tiles:
            QtGui.QPainter(self).fillRect(26, self._line, RAIL - 52, 1, QtGui.QColor(PALETTE["border"]))


# ------------------------------------------------------------------ the recorder strip


class StateButton(_Quiet):
    """The recorder's light and what it is doing. Opens the status panel."""

    def __init__(self, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("stateButton")
        self._headline, self._note, self._kind = "Off", "", "off"
        self.setToolTip("Replay buffer, auto-clipping, hotkeys and storage")
        self.setFixedHeight(36)

    def set_state(self, headline: str, note: str, kind: str) -> None:
        if (headline, note, kind) != (self._headline, self._note, self._kind):
            self._headline, self._note, self._kind = headline, note, kind
            self.setAccessibleName(f"Replay buffer: {headline}")
            self.setFixedWidth(self._width())
            self.update()

    def _width(self) -> int:
        width = 32 + QtGui.QFontMetrics(fonts.text(15, 700)).horizontalAdvance(self._headline) + 30
        if self._note:
            width += QtGui.QFontMetrics(fonts.text(14, 400)).horizontalAdvance(self._note) + 9
        return width

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = _begin(self)
        area = QtCore.QRectF(self.rect())
        if self.underMouse():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor(PALETTE["bg_elevated"]))
            painter.drawRoundedRect(area, 9, 9)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QColor(StatusDot.color(self._kind)))
        painter.drawEllipse(QtCore.QPointF(17, self.height() / 2), 4.5, 4.5)
        x = 32
        for text, font, colour in (
            (self._headline, fonts.text(15, 700), "text_primary"),
            (self._note, fonts.text(14, 400), "text_secondary"),
        ):
            if text:
                painter.setFont(font)
                painter.setPen(QtGui.QColor(PALETTE[colour]))
                painter.drawText(QtCore.QRect(x, 0, self.width(), self.height()), _LEFT, text)
                x += QtGui.QFontMetrics(font).horizontalAdvance(text) + 9
        painter.drawPixmap(self.width() - 22, (self.height() - 13) // 2 + 1, icons.pixmap("chevron_down", PALETTE["text_muted"], 13, 2.4))
        if self.hasFocus():
            _ring(painter, area, 8)


class StripAction(_Quiet):
    """Something you can do at any time, with the hotkey that does the same."""

    def __init__(self, label: str, parent: QtWidgets.QWidget, *, main: bool = False) -> None:
        super().__init__(parent)
        self._main = main
        self._key = ""
        self._red = False
        self.setText(label)
        self.setFixedHeight(36)
        self._fit()

    def set_face(self, label: str, *, red: bool = False) -> None:
        if (label, red) != (self.text(), self._red):
            self._red = red
            self.setText(label)
            self._fit()

    def set_key(self, sequence: str) -> None:
        key = key_text(sequence)
        if key != self._key:
            self._key = key
            self._fit()

    def _fit(self) -> None:
        self.setAccessibleName(f"{self.text()}, {self._key}" if self._key else self.text())
        lead = key_width(self._key) + 9 if self._key else 0
        words = QtGui.QFontMetrics(fonts.text(14, 500, tabular=True)).horizontalAdvance(self.text())
        self.setFixedWidth(11 + lead + words + 13 + (15 if self._red else 0))
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = _begin(self)
        area = QtCore.QRectF(self.rect())
        if self.isEnabled() and (self._main or self.underMouse()):
            painter.setPen(Qt.PenStyle.NoPen)
            rest, over = ("control", "control_hover") if self._main else ("bg_elevated", "bg_elevated")
            painter.setBrush(QtGui.QColor(PALETTE[over if self.underMouse() else rest]))
            painter.drawRoundedRect(area, 9, 9)
        painter.setOpacity(1.0 if self.isEnabled() else 0.4)
        x = 11.0
        if self._key:
            paint_key(painter, x, self.height() / 2, self._key)
            x += key_width(self._key) + 9
        if self._red:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor(PALETTE["accent"]))
            painter.drawEllipse(QtCore.QPointF(x + 5, self.height() / 2), 4.5, 4.5)
            x += 15
        painter.setFont(fonts.text(14, 500, tabular=True))
        painter.setPen(QtGui.QColor(PALETTE["text_primary"]))
        painter.drawText(QtCore.QRectF(x, 0, self.width(), self.height()), _LEFT, self.text())
        painter.setOpacity(1.0)
        if self.hasFocus():
            _ring(painter, area, 8)


class SearchBox(QtWidgets.QLineEdit):
    """Finds clips by play, game, day or tag."""

    left = QtCore.pyqtSignal()  # Esc

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("search", "true")
        self.setPlaceholderText("Search clips")
        self.setAccessibleName("Search clips")
        self.setToolTip(f"Plays, games, days and tags, or unwatched, gold and favorites. {key_text('Ctrl+K')} finds everything else.")
        self.addAction(icons.icon("search", PALETTE["text_secondary"], 16), QtWidgets.QLineEdit.ActionPosition.LeadingPosition)
        self.setClearButtonEnabled(True)
        self.setFixedHeight(36)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:  # noqa: N802
        super().paintEvent(event)
        key = key_text("Ctrl+F")
        if not self.text() and not self.hasFocus() and self.width() > 190:
            painter = _begin(self)
            paint_key(painter, self.width() - key_width(key) - 7, self.height() / 2, key)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.left.emit()
            return
        super().keyPressEvent(event)


class RecorderStrip(QtWidgets.QWidget):
    """What is being recorded and everything you can do with it right now."""

    action_requested = QtCore.pyqtSignal(str)  # a hotkey's name: save_clip, save_30s, …
    start_requested = QtCore.pyqtSignal()
    quality_requested = QtCore.pyqtSignal()
    search_changed = QtCore.pyqtSignal(str)

    _ACTIONS = (
        ("save_clip", "Save clip"),
        ("save_30s", "Last 30 s"),
        ("toggle_recording", "Record"),
        ("bookmark", "Bookmark"),
        ("toggle_overlay", "Overlay"),
    )
    _LEAVES_FIRST = ("bookmark", "save_30s", "toggle_overlay", "toggle_recording")  # when the window is narrow

    def __init__(self, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self.setFixedHeight(STRIP)
        self._running = False
        self.state = StateButton(self)
        self.start = QtWidgets.QPushButton("Turn on", self)
        self.start.setProperty("play", "true")
        self.start.setFixedHeight(36)
        self.start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start.clicked.connect(self.start_requested)
        self.actions: dict[str, StripAction] = {}
        for name, label in self._ACTIONS:
            action = StripAction(label, self, main=name == "save_clip")
            action.clicked.connect(lambda _checked=False, n=name: self.action_requested.emit(n))
            self.actions[name] = action
        self.quality = QtWidgets.QPushButton(self)
        self.quality.setObjectName("textLink")
        self.quality.setToolTip("Change the recording quality")
        self.quality.setCursor(Qt.CursorShape.PointingHandCursor)
        self.quality.clicked.connect(self.quality_requested)
        self.search = SearchBox(self)
        self.search.left.connect(self.close_search)
        self._typing = QtCore.QTimer(self)
        self._typing.setSingleShot(True)
        self._typing.setInterval(160)
        self._typing.timeout.connect(lambda: self.search_changed.emit(self.search.text().strip()))
        self.search.textChanged.connect(lambda _text: self._typing.start())
        self.set_state("Off", "", "off", running=False, busy=False)

    # -------------------------------------------------------------- content

    def set_state(self, headline: str, note: str, kind: str, *, running: bool, busy: bool) -> None:
        self._running = running
        self.state.set_state(headline, note, kind)
        self.start.setEnabled(not busy)
        for name, action in self.actions.items():
            if name in {"save_clip", "save_30s", "toggle_recording"}:
                action.setEnabled(running and kind != "error")
        self._arrange()

    def set_recording(self, seconds: float | None) -> None:
        action = self.actions["toggle_recording"]
        if seconds is None:
            action.set_face("Record")
        else:
            action.set_face(f"Stop {format_duration(seconds)}", red=True)
        self._arrange()

    def set_keys(self, shortcuts: dict[str, Any]) -> None:
        for name, action in self.actions.items():
            action.set_key(str(shortcuts.get(name, "")))
        self._arrange()

    def set_quality(self, text: str) -> None:
        self.quality.setText(text)
        self._arrange()

    # -------------------------------------------------------------- search

    def open_search(self) -> None:
        self.search.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search.selectAll()

    def search_for(self, text: str) -> None:
        """Search for something that was chosen instead of typed."""
        self.search.setText(text)
        self._typing.stop()
        self.search_changed.emit(text.strip())

    def close_search(self) -> None:
        """Empty the field and give the keyboard back to the page."""
        had_text = bool(self.search.text())
        self.search.clear()
        self._typing.stop()
        self.search.clearFocus()
        self.search.update()
        if had_text:
            self.search_changed.emit("")

    # -------------------------------------------------------------- layout

    def _arrange(self) -> None:
        width = self.width()
        top = (STRIP - 36) // 2 + 1
        right = width - 14
        self.search.setGeometry(right - self._search_width(), top, self._search_width(), 36)
        right -= self._search_width() + 12
        x = 4
        self.state.move(x, top)
        x += self.state.width() + 8
        self.start.setVisible(not self._running)
        if not self._running:
            self.start.adjustSize()
            self.start.setFixedHeight(36)
            self.start.move(x, top)
            x += self.start.width() + 12

        shown = dict(self.actions)
        self.quality.adjustSize()
        wanted = self.quality.width() + 8

        def needed() -> int:
            return x + sum(action.width() + 4 for action in shown.values()) + wanted

        if needed() > right:
            wanted = 0
        for name in self._LEAVES_FIRST:
            if needed() > right:
                shown.pop(name)
        for name, action in self.actions.items():
            action.setVisible(name in shown)
            if name in shown:
                action.move(x, top)
                x += action.width() + 4
        self.quality.setVisible(bool(wanted) and bool(self.quality.text()))
        self.quality.move(right - self.quality.width(), top + (36 - self.quality.height()) // 2)

    def _search_width(self) -> int:
        return 250 if self.width() >= 1180 else 190 if self.width() >= 960 else 160

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._arrange()


# ------------------------------------------------------------------ the status panel


class _StatusRow(QtWidgets.QWidget):
    """One line of the status panel: a light, what it is, what it is doing, and maybe a button."""

    def __init__(self, title: str, action: str = "", parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._title = title
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(0, 13, 0, 13)
        row.setSpacing(12)
        self.dot = StatusDot(9)
        row.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignTop)
        words = QtWidgets.QVBoxLayout()
        words.setSpacing(3)
        self.headline = QtWidgets.QLabel(title)
        self.headline.setObjectName("settingTitle")
        self.detail = QtWidgets.QLabel("")
        self.detail.setObjectName("settingHint")
        self.detail.setWordWrap(True)
        self.detail.setFixedWidth(250)
        words.addWidget(self.headline)
        words.addWidget(self.detail)
        row.addLayout(words)
        row.addStretch(1)  # the words have a fixed width, so the spare room goes behind them
        self.button = QtWidgets.QPushButton(action)
        self.button.setVisible(bool(action))
        row.addWidget(self.button, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_status(self, status: Status) -> None:
        headline, detail, kind = status
        self.dot.set_kind(kind)
        self.headline.setText(f"{self._title}: {headline[:1].lower()}{headline[1:]}")
        self.detail.setText(detail)
        self.detail.setMinimumHeight(self.detail.heightForWidth(250))


class StatusPanel(QtWidgets.QFrame):
    """Everything about the recorder in one place, on demand."""

    replay_toggled = QtCore.pyqtSignal()
    eco_toggled = QtCore.pyqtSignal(bool)  # record only while a game runs
    hotkeys_requested = QtCore.pyqtSignal()
    settings_requested = QtCore.pyqtSignal(str)  # section
    screenshot_requested = QtCore.pyqtSignal()
    folder_requested = QtCore.pyqtSignal()
    diagnostics_requested = QtCore.pyqtSignal()
    closed = QtCore.pyqtSignal()

    def __init__(self, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("popover")
        self.setFixedWidth(430)
        column = QtWidgets.QVBoxLayout(self)
        column.setContentsMargins(20, 8, 20, 14)
        column.setSpacing(0)
        self.replay = _StatusRow("Replay buffer", "Turn on")
        self.eco = _StatusRow("Game-only Eco")
        self.eco_switch = ToggleSwitch()
        self.eco_switch.setAccessibleName("Game-only Eco")
        self.eco_switch.clicked.connect(self.eco_toggled)
        self.eco.layout().addWidget(self.eco_switch, 0, Qt.AlignmentFlag.AlignVCenter)
        self.autoclip = _StatusRow("Auto-clipping", "Settings")
        self.hotkeys = _StatusRow("Hotkeys", "Turn on")
        self.replay.button.clicked.connect(self.replay_toggled)
        self.autoclip.button.clicked.connect(lambda: self._leave(lambda: self.settings_requested.emit("autoclip")))
        self.hotkeys.button.clicked.connect(self.hotkeys_requested)
        for row in (self.replay, self.eco, self.autoclip, self.hotkeys):
            column.addWidget(row)
            column.addWidget(separator())

        storage = QtWidgets.QVBoxLayout()
        storage.setContentsMargins(25, 15, 0, 17)
        storage.setSpacing(9)
        self.storage = QtWidgets.QLabel("")
        self.storage.setObjectName("settingTitle")
        self.bar = QtWidgets.QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)
        storage.addWidget(self.storage)
        storage.addWidget(self.bar)
        column.addLayout(storage)
        column.addWidget(separator())
        column.addSpacing(10)

        links = QtWidgets.QHBoxLayout()
        links.setContentsMargins(16, 0, 0, 0)
        links.setSpacing(0)
        for label, signal in (
            ("Take a screenshot", self.screenshot_requested),
            ("Open clips folder", self.folder_requested),
            ("Diagnostics", self.diagnostics_requested),
        ):
            link = QtWidgets.QPushButton(label)
            link.setObjectName("textLink")
            link.setCursor(Qt.CursorShape.PointingHandCursor)
            link.clicked.connect(lambda _checked=False, go=signal: self._leave(go.emit))
            links.addWidget(link)
        links.addStretch()
        column.addLayout(links)
        self.hide()

    def _leave(self, then: Any) -> None:
        self.dismiss()
        then()

    def set_status(
        self, replay: Status, autoclip: Status, hotkeys: Status, *, running: bool, busy: bool, global_on: bool, eco: bool = False
    ) -> None:
        self.replay.set_status(replay)
        self.eco.set_status(describe_eco(eco))
        if self.eco_switch.isChecked() != eco:  # setting it again would cut its animation short
            self.eco_switch.setChecked(eco)
        self.eco_switch.setEnabled(not busy)
        self.autoclip.set_status(autoclip)
        self.hotkeys.set_status(hotkeys)
        self.replay.button.setText("Turn off" if running else "Turn on")
        self.replay.button.setProperty("play", "false" if running else "true")
        repolish(self.replay.button)
        self.replay.button.setEnabled(not busy)
        self.hotkeys.button.setText("Settings" if global_on else "Turn on")
        self.hotkeys.button.setProperty("play", "false" if global_on else "true")
        repolish(self.hotkeys.button)
        if self.isVisible():
            self.adjustSize()

    def set_storage(self, used: int, limit_gb: float) -> None:
        percent = min(100, int(used / max(1.0, limit_gb * 1024**3) * 100))
        self.storage.setText(f"{format_bytes(used)} of {limit_gb:g} GB used")
        self.bar.setValue(percent)
        self.bar.setProperty("warn", "true" if percent >= 90 else "false")
        repolish(self.bar)

    def open_under(self, anchor: QtWidgets.QWidget) -> None:
        parent = self.parentWidget()
        self.adjustSize()
        corner = anchor.mapTo(parent, QtCore.QPoint(0, anchor.height()))
        self.move(max(12, min(corner.x(), parent.width() - self.width() - 12)), corner.y() + 7)
        self.show()
        self.raise_()
        QtWidgets.QApplication.instance().installEventFilter(self)

    def dismiss(self) -> None:
        if self.isHidden():
            return
        QtWidgets.QApplication.instance().removeEventFilter(self)
        self.hide()
        self.closed.emit()

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:  # noqa: N802
        """Installed only while the panel is open: a click anywhere else, or Esc, closes it."""
        kind = event.type()
        if kind == QtCore.QEvent.Type.MouseButtonPress and isinstance(watched, QtWidgets.QWidget):
            if watched is not self and not self.isAncestorOf(watched) and not isinstance(watched, StateButton):
                self.dismiss()
        elif kind == QtCore.QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:  # type: ignore[attr-defined]
            self.dismiss()
            return True
        elif kind == QtCore.QEvent.Type.ShortcutOverride and event.key() == Qt.Key.Key_Escape:  # type: ignore[attr-defined]
            event.accept()  # keep the window's own Esc shortcut out of it
            return True
        return False


# ------------------------------------------------------------------ the frame


class _Corner(QtWidgets.QWidget):
    """Rounds the panel's top left corner over whatever the page paints there."""

    RADIUS = 14

    def __init__(self, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFixedSize(self.RADIUS, self.RADIUS)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = _begin(self)
        outside = QtGui.QPainterPath()
        outside.addRect(QtCore.QRectF(self.rect()))
        round_ = QtGui.QPainterPath()
        round_.addEllipse(QtCore.QRectF(0, 0, 2 * self.RADIUS, 2 * self.RADIUS))
        painter.fillPath(outside.subtracted(round_).intersected(outside), QtGui.QColor(PALETTE["bg_chrome"]))


class Shell(QtWidgets.QWidget):
    """Puts the rail, the strip and the pages together, and gets out of the way for full screen."""

    resized = QtCore.pyqtSignal()

    def __init__(self, icon: QtGui.QIcon, games: GameArt, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("root")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.content = QtWidgets.QFrame(self)
        self.content.setObjectName("content")
        self.stack = QtWidgets.QStackedWidget(self.content)
        self.stack.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.corner = _Corner(self.content)
        self.rail = Rail(icon, games, self)
        self.strip = RecorderStrip(self)
        self.status_panel = StatusPanel(self)
        self._bare = False

    def set_bare(self, bare: bool) -> None:
        """Only the page, edge to edge: a clip in full screen."""
        self._bare = bare
        self.rail.setVisible(not bare)
        self.strip.setVisible(not bare)
        self.corner.setVisible(not bare)
        self._arrange()

    def _arrange(self) -> None:
        left, top = (0, 0) if self._bare else (RAIL, STRIP)
        self.rail.setGeometry(0, 0, RAIL, self.height())
        self.strip.setGeometry(RAIL, 0, self.width() - RAIL, STRIP)
        self.content.setGeometry(left, top, self.width() - left, self.height() - top)
        self.stack.setGeometry(self.content.rect())
        self.corner.move(0, 0)
        self.corner.raise_()

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.status_panel.dismiss()
        self._arrange()
        self.resized.emit()


def fade_in(widget: QtWidgets.QWidget, duration: int = 140) -> None:
    """Bring a page in gently, so a change of place reads as one movement."""
    if motion.ms(duration) <= 0:
        return
    effect = QtWidgets.QGraphicsOpacityEffect(widget)
    widget.setGraphicsEffect(effect)
    animation = motion.animate(widget, 0.0, 1.0, duration, effect.setOpacity, lambda: widget.setGraphicsEffect(None))
    if animation is not None:  # the next fade deletes this effect, and then nothing may move it any more
        effect.destroyed.connect(animation.stop)
