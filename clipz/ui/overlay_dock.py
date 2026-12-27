"""The bar at the bottom of the overlay: what you may want to do quickly, each with the key that does it in the game."""

from __future__ import annotations

from typing import Any

from PyQt6 import QtCore, QtGui, QtWidgets

from . import fonts, icons
from .marks import key_text, key_width, paint_key
from .overlay_widgets import (
    ARROW_KEYS,
    CONTROL_RADIUS,
    Control,
    IconButton,
    begin,
    focus_ring,
    ink,
    paint_light_button,
    paint_status,
    shade,
    text_width,
)
from .status import Status, format_duration
from .widgets import ToggleSwitch

Qt = QtCore.Qt
_LEFT = (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter).value

# action, icon, label, name of its shortcut in the configuration
ACTIONS = (
    ("save", "scissors", "Save clip", "save_clip"),
    ("save_30s", "clock30", "Last 30 s", "save_30s"),
    ("screenshot", "camera", "Screenshot", "screenshot"),
    ("toggle_recording", "record", "Record", "toggle_recording"),
    ("bookmark", "bookmark", "Bookmark", "bookmark"),
)
PLACES = (
    ("open_clips", "library", "All clips"),
    ("open_app", "external", "Open Clipz"),
    ("open_settings", "gear", "Settings"),
)


class DockButton(Control):
    """An icon, the action's name and, underneath, its hotkey."""

    HEIGHT = 62
    _WORDS = 51  # where they start

    def __init__(self, glyph: str, label: str, parent: QtWidgets.QWidget, *, main: bool = False) -> None:
        super().__init__(label, parent)
        self._glyph, self._label, self._key = glyph, label, ""
        self._main = main  # the one light button
        self._live = False  # a recording is running

    def set_face(self, glyph: str, label: str, *, live: bool = False) -> None:
        if (glyph, label, live) != (self._glyph, self._label, self._live):
            self._glyph, self._label, self._live = glyph, label, live
            self._name()

    def set_key(self, key: str) -> None:
        if key != self._key:
            self._key = key
            self._name()

    def _name(self) -> None:
        self.setAccessibleName(f"{self._label}, {self._key}" if self._key else self._label)
        self.update()

    def wanted_width(self) -> int:
        label = "Stop 00:00" if self._live and len(self._label) <= 10 else self._label  # a running clock moves nothing
        return self._WORDS + max(text_width(fonts.text(14, 700, tabular=True), label), key_width(self._key)) + 16

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = begin(self)
        rect = QtCore.QRectF(self.rect())
        enabled = self.isEnabled()
        on = ""  # the colour of the words where the button is filled
        if self._main and enabled:
            on = "bg_base"
            paint_light_button(painter, rect, pressed=self.isDown(), hot=self.hot(), focused=self.hasFocus())
        elif self._main or self._live:
            fill = "accent_pressed" if self.isDown() else "accent_hover" if self.hot() else "accent"
            on = "text_primary" if self._live else ""
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(shade(fill if self._live else "control"))
            painter.drawRoundedRect(rect, CONTROL_RADIUS, CONTROL_RADIUS)
        else:
            self.paint_glow(painter)
        painter.setOpacity(1.0 if enabled else 0.4)
        colour = on or "text_primary"
        painter.drawPixmap(QtCore.QPointF(16, (self.height() - 24) / 2), icons.pixmap(self._glyph, ink(colour), 24, 1.9))
        painter.setFont(fonts.text(14, 700 if self._main or self._live else 500, tabular=True))
        painter.setPen(shade(colour))
        words = QtCore.QRect(self._WORDS, 0, self.width() - self._WORDS, self.height())
        if self._key:
            painter.drawText(QtCore.QRect(words.left(), 9, words.width(), 20), _LEFT, self._label)
            paint_key(painter, words.left(), 42, self._key, on=on)
        else:
            painter.drawText(words, _LEFT, self._label)
        painter.setOpacity(1.0)
        if self.hasFocus() and not (self._main and enabled):
            focus_ring(painter, rect, CONTROL_RADIUS)


class _Switch(ToggleSwitch):
    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:  # noqa: N802
        if event.key() in ARROW_KEYS:
            event.ignore()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
        else:
            super().keyPressEvent(event)


class Dock(QtWidgets.QWidget):
    """The replay buffer on the left, the actions in the middle, the ways into Clipz on the right."""

    triggered = QtCore.pyqtSignal(str)

    HEIGHT = DockButton.HEIGHT + 20
    PAD = 20
    _GAP = 4

    def __init__(self, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self._replay: Status = ("Off", "", "off")
        self.replay = _Switch(self)
        self.replay.clicked.connect(lambda: self.triggered.emit("toggle_replay"))
        self._actions: dict[str, DockButton] = {}
        self._places: dict[str, IconButton] = {}
        for action, glyph, label, _shortcut in ACTIONS:
            self._actions[action] = DockButton(glyph, label, self, main=action == "save")
        for action, glyph, label in PLACES:
            self._places[action] = IconButton(glyph, label, self, size=46, icon=22)
        for action, button in {**self._actions, **self._places}.items():
            button.clicked.connect(lambda _checked=False, a=action: self.triggered.emit(a))

    def button(self, action: str) -> Control:
        return self._actions[action] if action in self._actions else self._places[action]

    def buttons(self) -> list[Control]:
        return [*self._actions.values(), *self._places.values()]

    def places(self) -> list[IconButton]:
        return list(self._places.values())

    # -------------------------------------------------------------- content

    def set_keys(self, shortcuts: dict[str, Any]) -> None:
        for action, _glyph, _label, shortcut in ACTIONS:
            self._actions[action].set_key(key_text(str(shortcuts.get(shortcut) or "")))
        self._places["open_settings"].key = key_text(str(shortcuts.get("open_settings") or ""))
        self._arrange()

    def set_replay(self, replay: Status, *, running: bool, busy: bool) -> None:
        if replay != self._replay:
            self._replay = replay
            self._arrange()  # the actions keep clear of the headline
        self.replay.setEnabled(not busy)
        if not busy and self.replay.isChecked() != running:  # while it is changing, the switch shows what was asked for
            self.replay.setChecked(running)
        self.replay.setAccessibleName("Turn off the replay buffer" if running else "Turn on the replay buffer")

    def set_ready(self, *, clips: bool, recording: bool) -> None:
        """Whether there is anything to save, and whether a recording can be started or stopped."""
        self._actions["save"].setEnabled(clips)
        self._actions["save_30s"].setEnabled(clips)
        self._actions["toggle_recording"].setEnabled(recording)

    def set_recording(self, since: float | None, now: float) -> None:
        button = self._actions["toggle_recording"]
        was = button.wanted_width()
        if since is None:
            button.set_face("record", "Record")
        else:
            button.set_face("stop", f"Stop {format_duration(now - since)}", live=True)
        if button.wanted_width() != was:
            self._arrange()

    # -------------------------------------------------------------- layout and painting

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._arrange()

    def _arrange(self) -> None:
        self.replay.resize(self.replay.sizeHint())
        self.replay.move(self.PAD, (self.height() - self.replay.height()) // 2)
        x = self.width() - self.PAD + 11  # the icons, not their hover areas, end where the panel's content ends
        for place in reversed(list(self._places.values())):
            x -= place.width()
            place.move(x, (self.height() - place.height()) // 2)
            x -= self._GAP
        widths = [button.wanted_width() for button in self._actions.values()]
        gaps = self._GAP * (len(widths) - 1)
        first = self.replay.geometry().right() + 14 + self._status_width(short=True) + 16
        last = x - 12
        if sum(widths) + gaps > last - first:  # a very narrow screen: the actions share what there is
            widths = [int(width * (last - first - gaps) / sum(widths)) for width in widths]
        whole = sum(widths) + gaps
        x = max(first, min((self.width() - whole) // 2, last - whole))
        for button, width in zip(self._actions.values(), widths):
            button.setGeometry(x, (self.height() - DockButton.HEIGHT) // 2, width, DockButton.HEIGHT)
            x += width + self._GAP
        self.update()

    def _status_width(self, *, short: bool) -> int:
        headline = self._replay[0] if short else f"Replay buffer: {self._replay[0].lower()}"
        return 14 + text_width(fonts.text(14, 500), headline)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = begin(self)
        x = self.replay.geometry().right() + 14
        room = self._actions["save"].x() - 20 - x
        headline, detail, kind = self._replay
        if self._status_width(short=False) <= room:
            headline = f"Replay buffer: {headline[:1].lower()}{headline[1:]}"
        else:
            detail = ""
        if detail and text_width(fonts.text(12.5, 400), detail) > room - 14 and kind in ("ok", "off"):
            detail = detail.partition(",")[0].rstrip(".") + "." if "," in detail else detail
        paint_status(painter, x, self.height() / 2, (headline, detail, kind), room)
