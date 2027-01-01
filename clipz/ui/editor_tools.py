"""The panels beside the video, one per tool. They change the edit on the desk; the page does the playing."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from PyQt6 import QtCore, QtGui, QtWidgets

from .. import catalog
from ..catalog import Moment
from ..edit import GIF_SECONDS, MAX_ZOOM, SHAPES, SPEEDS, Caption, Music, Output, copies
from ..theme import PALETTE
from . import fonts, icons
from .captions import COLOURS, STYLES
from .cards import ClipList, GlidingScrollArea, RowDelegate
from .desk import Desk
from .marks import key_text, key_width, paint_key
from .status import format_bytes, format_duration
from .timeline import clock, paint_moment
from .widgets import ElidedLabel, SegmentBar, Slider, ToggleSwitch, separator

Qt = QtCore.Qt

WIDTH = 324
_INSIDE = 18  # margin left and right of what is on a panel
_LEFT = (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter).value
_CENTER = Qt.AlignmentFlag.AlignCenter.value

_SHAPE_WORDS = {
    "": "The picture as it was recorded.",
    "16:9": "Wide, for YouTube and most screens.",
    "9:16": "Vertical, for TikTok, Shorts and Reels.",
    "1:1": "Square, for feeds.",
    "4:5": "Portrait, for Instagram posts.",
}
_SPEED_WORDS = {0.25: "¼×", 0.5: "½×", 1.0: "1×", 1.5: "1½×", 2.0: "2×", 4.0: "4×"}
_MUSIC_FILES = "Music (*.mp3 *.m4a *.aac *.ogg *.opus *.flac *.wav);;All files (*)"


# ------------------------------------------------------------------ what the panels are made of


class _Painted(QtWidgets.QAbstractButton):
    """A button that draws itself."""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def _begin(self) -> QtGui.QPainter:
        painter = QtGui.QPainter(self)
        painter.setRenderHints(QtGui.QPainter.RenderHint.Antialiasing | QtGui.QPainter.RenderHint.TextAntialiasing)
        return painter

    def _body(self, painter: QtGui.QPainter, *, on: bool = False, radius: float = 9.0) -> None:
        if not self.isEnabled():
            colour = "#1c1e22"
        elif on or self.isDown():
            colour = PALETTE["bg_hover"]
        else:
            colour = PALETTE["control_hover" if self.underMouse() else "control"]
        painter.setPen(QtGui.QPen(QtGui.QColor("#ffffff"), 2) if self.hasFocus() else Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QColor(colour))
        painter.drawRoundedRect(QtCore.QRectF(self.rect()).adjusted(1, 1, -1, -1), radius, radius)

    def _ink(self) -> QtGui.QColor:
        return QtGui.QColor(PALETTE["text_primary"] if self.isEnabled() else "#5d616a")


class KeyButton(_Painted):
    """An action over the whole width, with the key that does the same drawn at its end."""

    def __init__(self, glyph: str, label: str, key: str = "", parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._glyph, self._key = glyph, key_text(key)
        self._moment: Moment | None = None
        self.setText(label)
        self.setAccessibleName(f"{label} ({self._key})" if key else label)
        self.setFixedHeight(40)

    def sizeHint(self) -> QtCore.QSize:  # noqa: N802
        return QtCore.QSize(120, 40)

    def set_moment(self, moment: Moment) -> None:
        """Draw a play's medal instead of the icon."""
        self._moment = moment
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = self._begin()
        self._body(painter)
        ink = self._ink()
        if self._moment is not None:
            paint_moment(painter, QtCore.QPointF(20, self.height() / 2), 19, self._moment)
        else:
            painter.drawPixmap(11, 11, icons.pixmap(self._glyph, ink.name(), 18))
        painter.setFont(fonts.text(14, 500))
        painter.setPen(ink)
        taken = key_width(self._key) + 14 if self._key else 12
        room = QtCore.QRect(37, 0, self.width() - 37 - taken, self.height())
        painter.drawText(room, _LEFT, painter.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, room.width()))
        if self._key:
            painter.setOpacity(1.0 if self.isEnabled() else 0.4)
            paint_key(painter, self.width() - key_width(self._key) - 9, self.height() / 2, self._key)


class _ShapeTile(_Painted):
    """A shape for the picture, drawn in its real proportions."""

    def __init__(self, shape: str) -> None:
        super().__init__()
        self.shape = shape
        self.setCheckable(True)
        self.setAccessibleName(_SHAPE_WORDS[shape])
        self.setToolTip(_SHAPE_WORDS[shape])
        self.setFixedHeight(70)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = self._begin()
        on = self.isChecked()
        self._body(painter, on=on)
        across, down = SHAPES[self.shape] or (16, 9)
        scale = min(30 / across, 28 / down)
        frame = QtCore.QRectF(0, 0, across * scale, down * scale)
        frame.moveCenter(QtCore.QPointF(self.width() / 2, 27))
        ink = QtGui.QColor(PALETTE["text_primary" if on or self.underMouse() else "text_secondary"])
        line = QtGui.QPen(ink, 2)
        if not self.shape:
            line.setDashPattern([2, 1.6])
        painter.setPen(line)
        painter.setBrush(QtGui.QColor(255, 255, 255, 46) if on else Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(frame, 3, 3)
        painter.setPen(ink)
        painter.setFont(fonts.text(12, 500))
        painter.drawText(QtCore.QRect(0, 48, self.width(), 16), _CENTER, self.shape or "Original")


class _Swatch(_Painted):
    """A colour for a text."""

    def __init__(self, name: str, colour: str) -> None:
        super().__init__()
        self.colour = colour
        self.setCheckable(True)
        self.setAccessibleName(name)
        self.setToolTip(name)
        self.setFixedSize(32, 32)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = self._begin()
        area = QtCore.QRectF(self.rect())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QColor(self.colour))
        painter.drawEllipse(area.adjusted(6, 6, -6, -6))
        if self.isChecked() or self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QtGui.QPen(QtGui.QColor("#ffffff"), 2))
            painter.drawEllipse(area.adjusted(2, 2, -2, -2))


class _TextRow(_Painted):
    """One of the texts, with the time it appears."""

    def __init__(self) -> None:
        super().__init__()
        self._words, self._when = "", ""
        self.setCheckable(True)
        self.setFixedHeight(38)

    def set_caption(self, caption: Caption, chosen: bool) -> None:
        self._words = " ".join(caption.text.split())
        self._when = clock(caption.start)
        self.setChecked(chosen)
        self.setAccessibleName(f"{self._words or 'Empty text'} at {self._when}")
        self.update()

    def nextCheckState(self) -> None:  # noqa: N802
        """Which one is chosen is for the desk to say."""

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = self._begin()
        self._body(painter, on=self.isChecked())
        painter.setFont(fonts.text(13, 400, tabular=True))
        painter.setPen(QtGui.QColor(PALETTE["text_secondary"]))
        wide = painter.fontMetrics().horizontalAdvance(self._when)
        painter.drawText(self.rect().adjusted(0, 0, -12, 0), (Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter).value, self._when)
        painter.setFont(fonts.text(14, 500))
        painter.setPen(QtGui.QColor(PALETTE["text_primary" if self._words else "text_muted"]))
        room = self.rect().adjusted(12, 0, -wide - 22, 0)
        words = painter.fontMetrics().elidedText(self._words or "Empty text", Qt.TextElideMode.ElideRight, room.width())
        painter.drawText(room, _LEFT, words)


class Fader(QtWidgets.QWidget):
    """A slider with its name and its value. A click on the picture in front of it turns it off and on again."""

    moved = QtCore.pyqtSignal(float)

    def __init__(
        self, name: str, low: float, high: float, normal: float, show: Callable[[float], str], *, glyph: str = "", step: float = 0.05
    ) -> None:  # fmt: skip
        super().__init__()
        self._low, self._high, self._normal, self._show = low, high, normal, show
        self._before = normal
        self._glyph = glyph
        grid = QtWidgets.QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(5)
        self.name = QtWidgets.QLabel(name)
        self.value_label = QtWidgets.QLabel()
        self.value_label.setFont(fonts.text(14, 400, tabular=True))
        self.value_label.setStyleSheet(f"color:{PALETTE['text_secondary']};")
        self.slider = Slider()
        self.slider.setAccessibleName(name)
        self.slider.setRange(0, 1000)
        self.slider.setSingleStep(max(1, round(1000 * step / (high - low))))
        self.slider.setPageStep(4 * self.slider.singleStep())
        self.slider.setFixedHeight(22)
        self.slider.valueChanged.connect(self._on_slider)
        column = 0
        if glyph:
            self.switch = QtWidgets.QPushButton()
            self.switch.setObjectName("iconLink")
            self.switch.setFixedSize(30, 30)
            self.switch.setIconSize(QtCore.QSize(19, 19))
            self.switch.setCursor(Qt.CursorShape.PointingHandCursor)
            self.switch.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            self.switch.clicked.connect(self._on_switch)
            grid.addWidget(self.switch, 0, 0, 2, 1, Qt.AlignmentFlag.AlignVCenter)
            column = 1
        grid.addWidget(self.name, 0, column)
        grid.addWidget(self.value_label, 0, column + 1, Qt.AlignmentFlag.AlignRight)
        grid.addWidget(self.slider, 1, column, 1, 2)
        grid.setColumnStretch(column, 1)
        self.set_value(normal)

    def set_range(self, low: float, high: float) -> None:
        self._low, self._high = low, max(low + 0.001, high)

    def value(self) -> float:
        value = self._low + self.slider.value() / 1000 * (self._high - self._low)
        near = abs(value - self._normal) < 0.012 * (self._high - self._low)
        return self._normal if near else value

    def set_value(self, value: float) -> None:
        self.slider.blockSignals(True)
        self.slider.setValue(round((value - self._low) / (self._high - self._low) * 1000))
        self.slider.blockSignals(False)
        self._write(value)

    def _write(self, value: float) -> None:
        self.value_label.setText(self._show(value))
        if self._glyph:
            silent = value < 0.005
            self.switch.setIcon(icons.icon("mute" if silent else self._glyph, PALETTE["text_muted" if silent else "text_primary"], 19))
            self.switch.setToolTip(f"Turn on {self.name.text().lower()}" if silent else f"Turn off {self.name.text().lower()}")
            self.switch.setAccessibleName(self.switch.toolTip())

    def _on_slider(self, _step: int) -> None:
        value = self.value()
        self._write(value)
        self.moved.emit(value)

    def _on_switch(self) -> None:
        if self.value() > 0.005:
            self._before = self.value()
            self.set_value(0.0)
        else:
            self.set_value(self._before)
        self.moved.emit(self.value())


def percent(value: float) -> str:
    return f"{round(value * 100)} %"


def _title(words: str = "") -> QtWidgets.QLabel:
    label = QtWidgets.QLabel(words)
    label.setObjectName("cardTitle")
    label.setWordWrap(True)
    return label


def _heading(words: str) -> QtWidgets.QLabel:
    label = QtWidgets.QLabel(words)
    label.setObjectName("settingTitle")
    label.setWordWrap(True)
    return label


def _hint(words: str = "") -> QtWidgets.QLabel:
    label = QtWidgets.QLabel(words)
    label.setStyleSheet(f"color:{PALETTE['text_secondary']};font-size:13px;")
    label.setWordWrap(True)
    return label


def _button(words: str, *, main: bool = False, danger: bool = False, link: bool = False) -> QtWidgets.QPushButton:
    button = QtWidgets.QPushButton(words)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
    if main:
        button.setProperty("play", "true")
    if danger:
        button.setProperty("danger", "true")
    if link:
        button.setObjectName("textLink")
    return button


class Panel(GlidingScrollArea):
    """The controls of one tool."""

    def __init__(self, desk: Desk) -> None:
        super().__init__()
        self.desk = desk
        self.setObjectName("toolPanel")
        host = QtWidgets.QWidget()
        self.column = QtWidgets.QVBoxLayout(host)
        self.column.setContentsMargins(_INSIDE, 18, _INSIDE, 24)
        self.column.setSpacing(10)
        self.setWidget(host)

    def refresh(self) -> None:
        """Show what the edit says now. Called after every change, whoever made it."""

    def follow(self) -> None:
        """The playhead moved to another part."""
        self.refresh()

    def _add(self, *widgets: QtWidgets.QWidget) -> None:
        for widget in widgets:
            self.column.addWidget(widget)

    def _pair(self, *widgets: QtWidgets.QWidget) -> QtWidgets.QWidget:
        host = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        for widget in widgets:
            row.addWidget(widget, 1)
        self.column.addWidget(host)
        return host


# ------------------------------------------------------------------ the session


class SessionPanel(Panel):
    """The other clips from the same evening, and what came before."""

    chosen = QtCore.pyqtSignal(dict)

    _OLDER = 24

    def __init__(self, desk: Desk, art: Any, games: Any) -> None:
        super().__init__(desk)
        self.column.setContentsMargins(_INSIDE - RowDelegate.PAD, 18, _INSIDE - RowDelegate.PAD, 24)
        self.title, self.earlier = _title(), _title("Earlier")
        self.now = ClipList(art, RowDelegate(art, games, picture=104), scrolls=False)
        self.now.setAccessibleName("Clips of this session")
        self.before = ClipList(art, RowDelegate(art, games, picture=104), scrolls=False)
        self.before.setAccessibleName("Earlier clips")
        self.before.delegate.when = catalog.when_short
        for label, rows in ((self.title, self.now), (self.earlier, self.before)):
            label.setContentsMargins(RowDelegate.PAD, 0, 0, 0)
            rows.chosen.connect(self.chosen)
            rows.delegate.trims = False  # the clip you click opens right here, next to its tools
            self._add(label, rows)
        self.column.insertSpacing(2, 12)
        self.column.addStretch()

    def show_session(self, session: list[dict[str, Any]], older: list[dict[str, Any]], clip_id: int) -> None:
        count = len(session)
        self.title.setText("The only clip of this session" if count == 1 else f"{count} clips from this session")
        older = older[: self._OLDER]
        for rows, clips in ((self.now, session), (self.before, older)):
            rows.playing_id = clip_id
            rows.show_rows(clips)
            rows.setFixedHeight(rows.delegate.cell().height() * len(clips))
            rows.setVisible(bool(clips))
            rows.viewport().update()
        self.earlier.setVisible(bool(older))
        if older:
            self.earlier.setText(f"Earlier in {catalog.game_of(older[0])}")


# ------------------------------------------------------------------ cutting


def _plays(moments: list[Moment]) -> tuple[str, str]:
    """How to speak of the plays in a clip: ("the 4 kills", "the last kill")."""
    kills = sum(1 for moment in moments if moment.count)
    if kills:
        return ("the kill", "the kill") if kills == 1 else (f"the {kills} kills", "the last kill")
    names = {moment.title.lower() for moment in moments}
    name = names.pop() if len(names) == 1 else "play"
    if len(moments) == 1:
        return f"the {name}", f"the {name}"
    return f"the {len(moments)} {name}s", f"the last {name}"


class CutPanel(Panel):
    action_wanted = QtCore.pyqtSignal()  # nobody knows yet where the action is in this clip

    def __init__(self, desk: Desk) -> None:
        super().__init__(desk)
        self.title = _title()
        self.split = KeyButton("split", "Split here", "S")
        self.split.setToolTip("Cut the clip in two at the white line")
        self.remove = KeyButton("trash", "Remove this part", "Del")
        self.remove.setToolTip("Leave out the part under the white line")
        self.begin = KeyButton("from_here", "Start here", "I")
        self.begin.setToolTip("Leave out everything before the white line")
        self.finish = KeyButton("until_here", "End here", "O")
        self.finish.setToolTip("Leave out everything after the white line")
        self.smart = KeyButton("bolt", "Smart trim action")
        self.smart.setToolTip("Keep only the action, also in clips you saved yourself")
        self.whole = _button("Bring everything back", link=True)
        self._add(self.title, _hint("Drag the white handles, or cut at the white line."))
        self._add(self.split, self.remove, self._pair(self.begin, self.finish), self.smart)
        self.column.addSpacing(8)
        self._add(_heading("Speed of this part"))
        self.speed = SegmentBar([_SPEED_WORDS[speed] for speed in SPEEDS])
        self._add(self.speed)
        self.plays_space = QtWidgets.QWidget()
        self.plays_space.setFixedHeight(4)
        self.plays_heading = _heading("Your plays")
        self.only_plays = KeyButton("star", "")
        self.slow_play = KeyButton("slow", "")
        self._add(self.plays_space, self.plays_heading, self.only_plays, self.slow_play)
        self.column.addSpacing(4)
        self.column.addWidget(self.whole, 0, Qt.AlignmentFlag.AlignLeft)
        self.column.addStretch()

        self.split.clicked.connect(lambda: desk.change(lambda edit: edit.split(desk.at)))
        self.remove.clicked.connect(lambda: desk.change(lambda edit: edit.remove(desk.part_index())))
        self.begin.clicked.connect(lambda: desk.change(lambda edit: edit.start_at(desk.at)))
        self.finish.clicked.connect(lambda: desk.change(lambda edit: edit.end_at(desk.at)))
        self.whole.clicked.connect(lambda: desk.change(lambda edit: edit.restore_all()))
        self.speed.changed.connect(lambda index: desk.change(lambda _edit: setattr(desk.part(), "speed", SPEEDS[index])))
        self.smart.clicked.connect(lambda: self._keep_plays() if desk.moments else self.action_wanted.emit())
        self.only_plays.clicked.connect(self._keep_plays)
        self.slow_play.clicked.connect(self._slow_play)

    def set_looking(self, looking: bool) -> None:
        """Finding the action takes a few seconds."""
        self.smart.setEnabled(not looking)
        self.smart.setText("Looking for the action" if looking else "Smart trim action")
        self.smart.setAccessibleName(self.smart.text())

    def set_moments(self, moments: list[Moment]) -> None:
        self.desk.moments = moments
        for widget in (self.plays_space, self.plays_heading, self.only_plays, self.slow_play):
            widget.setVisible(bool(moments))
        if moments:
            every, last = _plays(moments)
            self.only_plays.setText(f"Keep only {every}")
            self.slow_play.setText(f"Slow motion at {last}")
            for button in (self.only_plays, self.slow_play):
                button.setAccessibleName(button.text())
            self.only_plays.set_moment(self._wanted()[-1])

    def _wanted(self) -> list[Moment]:
        """The kills, or every play when there are no kills."""
        return [moment for moment in self.desk.moments if moment.count] or self.desk.moments

    def _keep_plays(self) -> None:
        self.desk.change(lambda edit: edit.keep_only(moment.at for moment in self._wanted()))

    def _slow_play(self) -> None:
        self.desk.change(lambda edit: edit.slow_down(self._wanted()[-1].at))

    def refresh(self) -> None:
        edit, part = self.desk.edit, self.desk.part()
        cut = len(edit.parts) > 1 or bool(edit.gaps())
        kept = sum(each.end - each.start for each in edit.parts)
        self.title.setText(f"{format_duration(kept)} of {format_duration(edit.duration)} kept" if edit.gaps() else "Cut")
        self.remove.setEnabled(len(edit.parts) > 1)
        self.whole.setVisible(cut)
        self.speed.set_index(min(range(len(SPEEDS)), key=lambda index: abs(SPEEDS[index] - part.speed)))


# ------------------------------------------------------------------ the frame


class FramePanel(Panel):
    def __init__(self, desk: Desk) -> None:
        super().__init__(desk)
        self._add(_title("Shape of the picture"))
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(6)
        self.tiles = [_ShapeTile(shape) for shape in SHAPES]
        self._group = QtWidgets.QButtonGroup(self)
        for index, tile in enumerate(self.tiles):
            self._group.addButton(tile, index)
            row.addWidget(tile, 1)
        self.column.addLayout(row)
        self.words = _hint()
        self.fill = SegmentBar(["Fill the frame", "Show everything"])
        self._add(self.words, self.fill)
        self.column.addSpacing(8)
        self.zoom = Fader("Zoom of this part", 1.0, MAX_ZOOM, 1.0, lambda value: f"{value:.1f}×", step=0.1)
        self._add(self.zoom, _hint("Drag the picture to choose what is seen. Turn the wheel over it to zoom."))
        self.everywhere = _button("Use for all parts")
        self.reset = _button("Reset")
        self.reset.setToolTip("Show the picture as it was recorded")
        self._pair(self.everywhere, self.reset)
        self.column.addStretch()

        self._group.idClicked.connect(lambda index: desk.change(lambda edit: setattr(edit, "shape", self.tiles[index].shape)))
        self.fill.changed.connect(lambda index: desk.change(lambda edit: setattr(edit, "fill", index == 0)))
        self.zoom.moved.connect(lambda value: desk.change(lambda _edit: setattr(desk.part(), "zoom", value), together="zoom"))
        self.everywhere.clicked.connect(self._spread)
        self.reset.clicked.connect(self._reset)

    def _spread(self) -> None:
        part = self.desk.part()

        def work(edit: Any) -> None:
            for each in edit.parts:
                each.zoom, each.x, each.y = part.zoom, part.x, part.y

        self.desk.change(work)

    def _reset(self) -> None:
        def work(edit: Any) -> None:
            edit.shape, edit.fill = "", True
            for part in edit.parts:
                part.zoom, part.x, part.y = 1.0, 0.5, 0.5

        self.desk.change(work)

    def refresh(self) -> None:
        edit, part = self.desk.edit, self.desk.part()
        for tile in self.tiles:
            tile.setChecked(tile.shape == edit.shape)
        self.words.setText(_SHAPE_WORDS[edit.shape])
        self.fill.setVisible(bool(edit.shape))
        self.fill.set_index(0 if edit.fill else 1)
        self.zoom.set_value(part.zoom)
        moved = any(each.zoom > 1.005 or each.x != 0.5 or each.y != 0.5 for each in edit.parts)
        same = all((each.zoom, each.x, each.y) == (part.zoom, part.x, part.y) for each in edit.parts)
        self.everywhere.setEnabled(not same)
        self.reset.setEnabled(moved or bool(edit.shape))


# ------------------------------------------------------------------ texts


class TextPanel(Panel):
    place = QtCore.pyqtSignal(float)  # jump to where the chosen text is seen

    def __init__(self, desk: Desk) -> None:
        super().__init__(desk)
        self._rows: list[_TextRow] = []
        self.title = _title("Text on the picture")
        self.add = KeyButton("plus", "Add a text here", "T")
        self._add(self.title, self.add)
        self.list = QtWidgets.QVBoxLayout()
        self.list.setSpacing(6)
        self.column.addLayout(self.list)
        self.empty = _hint("It appears at the white line for three seconds. Move it on the picture with the mouse.")
        self._add(self.empty)
        self.editor = QtWidgets.QWidget()
        inside = QtWidgets.QVBoxLayout(self.editor)
        inside.setContentsMargins(0, 10, 0, 0)
        inside.setSpacing(10)
        self.words = QtWidgets.QPlainTextEdit()
        self.words.setAccessibleName("Text")
        self.words.setPlaceholderText("Write something")
        self.words.setFixedHeight(76)
        self.words.setTabChangesFocus(True)
        self.words.textChanged.connect(self._on_words)
        self.style = SegmentBar([label for _key, label in STYLES])
        self.style.changed.connect(lambda index: self._set("style", STYLES[index][0]))
        swatches = QtWidgets.QHBoxLayout()
        swatches.setSpacing(4)
        self.swatches = [_Swatch(name, colour) for colour, name in COLOURS]
        self._colours = QtWidgets.QButtonGroup(self)
        for index, swatch in enumerate(self.swatches):
            self._colours.addButton(swatch, index)
            swatches.addWidget(swatch)
        swatches.addStretch()
        self._colours.idClicked.connect(lambda index: self._set("color", self.swatches[index].colour))
        self.size = Fader("Size", 0.03, 0.25, 0.075, lambda value: percent(value / 0.075), step=0.005)
        self.size.moved.connect(lambda value: self._set("size", value, together="size"))
        self.delete = _button("Delete text", danger=True)
        self.delete.clicked.connect(self.delete_chosen)
        inside.addWidget(self.words)
        inside.addWidget(self.style)
        inside.addLayout(swatches)
        inside.addWidget(self.size)
        inside.addWidget(_hint("Drag it on the picture to move it, or by its corner to resize it. When it is seen is set on the timeline."))
        inside.addWidget(self.delete, 0, Qt.AlignmentFlag.AlignLeft)
        self._add(self.editor)
        self.column.addStretch()
        self.add.clicked.connect(self.add_here)
        desk.text_chosen.connect(self.refresh)

    def add_here(self) -> None:
        """A new text at the playhead, ready to be written."""
        desk = self.desk
        start = max(0.0, min(desk.at, desk.edit.duration - 0.5))
        new = Caption("", start, min(desk.edit.duration, start + 3.0))
        desk.change(lambda edit: edit.captions.append(new))
        desk.choose_text(len(desk.edit.captions) - 1)
        self.place.emit(start)
        self.focus_words()

    def focus_words(self) -> None:
        if self.desk.caption() is not None:
            self.words.setFocus()
            self.words.selectAll()

    def delete_chosen(self) -> None:
        index = self.desk.text
        if self.desk.caption() is not None:
            self.desk.change(lambda edit: edit.captions.pop(index))

    def _set(self, name: str, value: Any, together: str = "") -> None:
        caption = self.desk.caption()
        if caption is not None:
            self.desk.change(lambda _edit: setattr(caption, name, value), together=together)

    def _on_words(self) -> None:
        self._set("text", self.words.toPlainText()[:400], together=f"words{self.desk.text}")

    def _on_row(self, index: int) -> None:
        self.desk.choose_text(index)
        caption = self.desk.caption()
        if caption is not None and not caption.start <= self.desk.at < caption.end:
            self.place.emit(caption.start)

    def refresh(self) -> None:
        captions = self.desk.edit.captions
        while len(self._rows) < len(captions):
            row = _TextRow()
            row.clicked.connect(lambda _on=False, index=len(self._rows): self._on_row(index))
            self._rows.append(row)
            self.list.addWidget(row)
        for index, row in enumerate(self._rows):
            row.setVisible(index < len(captions))
            if index < len(captions):
                row.set_caption(captions[index], index == self.desk.text)
        self.empty.setVisible(not captions)
        caption = self.desk.caption()
        self.editor.setVisible(caption is not None)
        if caption is None:
            return
        if self.words.toPlainText() != caption.text:
            self.words.blockSignals(True)
            self.words.setPlainText(caption.text)
            self.words.blockSignals(False)
        self.style.set_index(next((index for index, (key, _label) in enumerate(STYLES) if key == caption.style), 0))
        for swatch in self.swatches:
            swatch.setChecked(swatch.colour == caption.color)
        self.size.set_value(caption.size)


# ------------------------------------------------------------------ sound


class SoundPanel(Panel):
    def __init__(self, desk: Desk) -> None:
        super().__init__(desk)
        self._tracks = 0
        self.title = _title("Sound")
        self.none = _hint("This clip was recorded without sound. You can still add music.")
        self.game = Fader("Game", 0.0, 2.0, 1.0, percent, glyph="volume")
        self.voice = Fader("Microphone", 0.0, 2.0, 1.0, percent, glyph="mic")
        self._add(self.title, self.none, self.game, self.voice)
        self.column.addSpacing(10)
        self.pick = KeyButton("music", "Add music")
        self.song = QtWidgets.QWidget()
        inside = QtWidgets.QVBoxLayout(self.song)
        inside.setContentsMargins(0, 0, 0, 0)
        inside.setSpacing(10)
        head = QtWidgets.QHBoxLayout()
        head.setSpacing(8)
        self.song_name = ElidedLabel("")
        self.song_name.setStyleSheet("font-weight:500;")
        self.song_name.setFixedHeight(28)
        self.other = _button("Change", link=True)
        self.no_song = _button("Remove", link=True)
        head.addWidget(self.song_name, 1)
        head.addWidget(self.other)
        head.addWidget(self.no_song)
        self.loud = Fader("Music", 0.0, 1.0, 0.35, percent, glyph="music")
        self.begins = Fader("Starts in the song at", 0.0, 180.0, 0.0, format_duration, step=1.0)
        inside.addLayout(head)
        inside.addWidget(self.loud)
        inside.addWidget(self.begins)
        self._add(_heading("Music"), self.pick, self.song)
        self.column.addSpacing(10)
        self._add(_heading("Beginning and end"))
        self.fade_in, self.fade_out = ToggleSwitch(), ToggleSwitch()
        for words, toggle in (("Fade in", self.fade_in), ("Fade out", self.fade_out)):
            line = QtWidgets.QHBoxLayout()
            label = QtWidgets.QLabel(words)
            label.setBuddy(toggle)
            toggle.setAccessibleName(words)
            line.addWidget(label, 1)
            line.addWidget(toggle)
            self.column.addLayout(line)
        self.column.addStretch()

        self.game.moved.connect(lambda value: desk.change(lambda edit: edit.set_volume(0, value), together="game"))
        self.voice.moved.connect(lambda value: desk.change(lambda edit: edit.set_volume(1, value), together="voice"))
        self.pick.clicked.connect(self._choose_song)
        self.other.clicked.connect(self._choose_song)
        self.no_song.clicked.connect(lambda: desk.change(lambda edit: setattr(edit, "music", None)))
        self.loud.moved.connect(lambda value: self._set_song("volume", value))
        self.begins.moved.connect(lambda value: self._set_song("start", round(value, 1)))
        self.fade_in.clicked.connect(lambda on: desk.change(lambda edit: setattr(edit, "fade_in", 0.5 if on else 0.0)))
        self.fade_out.clicked.connect(lambda on: desk.change(lambda edit: setattr(edit, "fade_out", 0.5 if on else 0.0)))

    def set_tracks(self, tracks: int) -> None:
        self._tracks = tracks
        self.none.setVisible(tracks == 0)
        self.game.setVisible(tracks > 0)
        self.voice.setVisible(tracks > 1)
        self.game.name.setText("Game" if tracks > 1 else "Sound of the clip")

    def _choose_song(self) -> None:
        now = self.desk.edit.music
        folder = str(Path(now.path).parent) if now else QtCore.QStandardPaths.writableLocation(QtCore.QStandardPaths.StandardLocation.MusicLocation)
        path, _filter = QtWidgets.QFileDialog.getOpenFileName(self.window(), "Choose music", folder, _MUSIC_FILES)
        if path:
            self.set_song(path)

    def set_song(self, path: str) -> None:
        now = self.desk.edit.music
        music = Music(path, now.volume if now else 0.35)
        self.desk.change(lambda edit: setattr(edit, "music", music))

    def _set_song(self, name: str, value: float) -> None:
        def work(edit: Any) -> None:
            if edit.music is not None:
                setattr(edit.music, name, value)

        self.desk.change(work, together=f"song {name}")

    def refresh(self) -> None:
        edit = self.desk.edit
        self.game.set_value(edit.volume(0))
        self.voice.set_value(edit.volume(1))
        self.pick.setVisible(edit.music is None)
        self.song.setVisible(edit.music is not None)
        if edit.music is not None:
            path = Path(edit.music.path)
            missing = not path.is_file()
            self.song_name.setText(f"{path.name} is missing" if missing else path.stem)
            self.song_name.setToolTip(str(path))
            self.loud.set_value(edit.music.volume)
            self.begins.set_value(edit.music.start)
        for toggle, on in ((self.fade_in, edit.fade_in > 0), (self.fade_out, edit.fade_out > 0)):
            if toggle.isChecked() != on:
                toggle.setChecked(on)

    def follow(self) -> None:
        """Nothing here belongs to a single part."""


# ------------------------------------------------------------------ exporting


class ExportPanel(Panel):
    export = QtCore.pyqtSignal(object)  # Output
    stop = QtCore.pyqtSignal()
    save_picture = QtCore.pyqtSignal()
    open_result = QtCore.pyqtSignal(str)
    show_result = QtCore.pyqtSignal(str)
    copy_result = QtCore.pyqtSignal(str)

    _SIZES = (("Any", 0), ("10 MB", 10), ("25 MB", 25), ("50 MB", 50))
    _LINES = (("Same", 0), ("1080p", 1080), ("720p", 720), ("480p", 480))
    _WIDTHS = (320, 480, 640, 800)
    _RATES = (10, 15, 20, 30)

    def __init__(self, desk: Desk) -> None:
        super().__init__(desk)
        self._result = ""
        self.title = _title("Export")
        self.kind = SegmentBar(["Video", "GIF", "MP3"])
        self._add(self.title, self.kind)
        self.column.addSpacing(4)

        self.video = QtWidgets.QWidget()
        video = QtWidgets.QVBoxLayout(self.video)
        video.setContentsMargins(0, 0, 0, 0)
        video.setSpacing(10)
        self.size = SegmentBar([label for label, _mb in self._SIZES])
        self.size_words = _hint()
        self.lines = SegmentBar([label for label, _lines in self._LINES])
        self.exact_row = QtWidgets.QWidget()
        exact = QtWidgets.QGridLayout(self.exact_row)
        exact.setContentsMargins(0, 4, 0, 0)
        exact.setHorizontalSpacing(12)
        self.exact = ToggleSwitch()
        self.exact.setAccessibleName("Exact to the frame")
        self.exact_words = _hint()
        exact.addWidget(QtWidgets.QLabel("Exact to the frame"), 0, 0)
        exact.addWidget(self.exact, 0, 1)
        exact.addWidget(self.exact_words, 1, 0, 1, 2)
        exact.setColumnStretch(0, 1)
        for widget in (_heading("File size"), self.size, self.size_words, _heading("Picture"), self.lines, self.exact_row):
            video.addWidget(widget)

        self.gif = QtWidgets.QWidget()
        gif = QtWidgets.QVBoxLayout(self.gif)
        gif.setContentsMargins(0, 0, 0, 0)
        gif.setSpacing(10)
        self.gif_width = SegmentBar([str(width) for width in self._WIDTHS])
        self.gif_width.set_index(1)
        self.gif_rate = SegmentBar([str(rate) for rate in self._RATES])
        self.gif_rate.set_index(1)
        self.gif_words = _hint()
        for widget in (_heading("Width in pixels"), self.gif_width, _heading("Pictures per second"), self.gif_rate, self.gif_words):
            gif.addWidget(widget)
        self.sound_words = _hint("Only the sound, with the volumes you set.")
        self._add(self.video, self.gif, self.sound_words)
        self.column.addSpacing(4)

        self.go = _button("Export", main=True)
        self.go.setFixedHeight(42)
        self.go.setToolTip(f"Export ({key_text('Ctrl+S')})")
        self._add(self.go)
        self.busy = QtWidgets.QWidget()
        busy = QtWidgets.QHBoxLayout(self.busy)
        busy.setContentsMargins(0, 2, 0, 2)
        busy.setSpacing(12)
        self.bar = QtWidgets.QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setAccessibleName("Export progress")
        self.bar_words = QtWidgets.QLabel()
        self.bar_words.setFont(fonts.text(14, 500, tabular=True))
        self.halt = _button("Stop", link=True)
        busy.addWidget(self.bar, 1)
        busy.addWidget(self.bar_words)
        busy.addWidget(self.halt)
        self._add(self.busy)

        self.result = QtWidgets.QWidget()
        result = QtWidgets.QVBoxLayout(self.result)
        result.setContentsMargins(0, 8, 0, 4)
        result.setSpacing(10)
        self.result_title = _heading("")
        self.result_name = ElidedLabel("")
        self.result_name.setFixedHeight(20)
        self.result_name.setStyleSheet(f"color:{PALETTE['text_secondary']};")
        opener, shower, copier = _button("Open"), _button("Show in folder"), _button("Copy")
        copier.setToolTip("Copy the file, to paste it into a chat")
        buttons = QtWidgets.QHBoxLayout()
        buttons.setSpacing(6)
        for button, signal in ((opener, self.open_result), (copier, self.copy_result), (shower, self.show_result)):
            button.setStyleSheet("padding:7px 10px;")
            button.clicked.connect(lambda _on=False, tell=signal: tell.emit(self._result))
            buttons.addWidget(button, 1 if button is not shower else 2)
        result.addWidget(self.result_title)
        result.addWidget(self.result_name)
        result.addLayout(buttons)
        self._add(self.result)

        self._add(_hint("Your recording is never changed. An export is always a new file."))
        self.column.addSpacing(6)
        self._add(separator())
        self.column.addSpacing(6)
        self.picture = KeyButton("camera", "Save this picture")
        self.picture.setToolTip("Saves what you see right now as a PNG")
        self.discard = _button("Undo all changes to this clip", link=True)
        self._add(self.picture)
        self.column.addWidget(self.discard, 0, Qt.AlignmentFlag.AlignLeft)
        self.column.addStretch()

        for bar in (self.kind, self.size, self.lines, self.gif_width, self.gif_rate):
            bar.changed.connect(lambda _index: self.refresh())
        self.exact.clicked.connect(lambda _on: self.refresh())
        self.go.clicked.connect(self.start)
        self.halt.clicked.connect(self.stop)
        self.picture.clicked.connect(self.save_picture)
        self.discard.clicked.connect(self._discard)
        self.set_busy(False)
        self.result.setVisible(False)

    def output(self) -> Output:
        return Output(
            kind=("video", "gif", "mp3")[self.kind.index()],
            max_mb=self._SIZES[self.size.index()][1],
            lines=self._LINES[self.lines.index()][1],
            exact=self.exact.isChecked(),
            gif_fps=self._RATES[self.gif_rate.index()],
            gif_width=self._WIDTHS[self.gif_width.index()],
        )

    def start(self) -> None:
        if self.go.isEnabled() and self.go.isVisibleTo(self):
            self.export.emit(self.output())

    def _discard(self) -> None:
        def work(edit: Any) -> None:
            edit.restore_all()
            edit.captions.clear()
            edit.volumes.clear()
            edit.shape, edit.fill, edit.music, edit.fade_in, edit.fade_out = "", True, None, 0.0, 0.0

        self.desk.change(work)

    def refresh(self) -> None:
        edit, output = self.desk.edit, self.output()
        self.video.setVisible(output.kind == "video")
        self.gif.setVisible(output.kind == "gif")
        self.sound_words.setVisible(output.kind == "mp3")
        length = edit.length()
        plain = edit.untouched()
        self.title.setText("Export" if plain else f"Export {format_duration(length)}")
        nothing = plain and output.kind == "video" and not output.max_mb and not output.lines
        self.go.setEnabled(not nothing)
        if output.max_mb:
            words = "For Discord without Nitro." if output.max_mb == 10 else f"Stays just under {output.max_mb} MB."
        else:
            words = "This is the recording itself. Change something first, or choose a size." if nothing else "In full quality."
        self.size_words.setText(words)
        trim = edit.is_trim() and not plain and not output.max_mb and not output.lines
        self.exact_row.setVisible(trim)
        self.exact_words.setText(
            "Copied without any loss in a moment, but it may begin up to a second early."
            if copies(edit, output) else "Begins and ends on the very picture you chose."
        )  # fmt: skip
        self.gif_words.setText(
            f"Only the first {GIF_SECONDS:.0f} seconds. Cut it shorter for a smaller file." if length > GIF_SECONDS
            else "The shorter it is, the smaller the file."
        )  # fmt: skip
        self.discard.setVisible(not plain)

    def follow(self) -> None:
        """Nothing here depends on the playhead."""

    def set_busy(self, busy: bool) -> None:
        self.busy.setVisible(busy)
        self.go.setVisible(not busy)
        for widget in (self.kind, self.video, self.gif, self.picture):
            widget.setEnabled(not busy)
        if busy:
            self.result.setVisible(False)
            self.set_progress(0.0)

    def set_progress(self, share: float) -> None:
        self.bar.setValue(round(1000 * share))
        self.bar_words.setText(f"{int(share * 100)} %")

    def set_result(self, path: str) -> None:
        self._result = path
        self.result.setVisible(bool(path))
        if not path:
            return
        file = Path(path)
        try:
            size = f", {format_bytes(file.stat().st_size)}"
        except OSError:
            size = ""
        self.result_title.setText(f"Exported{size}")
        self.result_name.setText(file.name)
        self.result_name.setToolTip(path)


# ------------------------------------------------------------------ details


class DetailsPanel(Panel):
    rename = QtCore.pyqtSignal(str)
    save_tags = QtCore.pyqtSignal(str)
    open_elsewhere = QtCore.pyqtSignal()
    delete_clip = QtCore.pyqtSignal()

    _FACTS = ("Length", "Picture", "Size", "Sound", "Saved")

    def __init__(self, desk: Desk) -> None:
        super().__init__(desk)
        self._add(_title("Details"))
        self.name = QtWidgets.QLineEdit()
        self.name.setAccessibleName("Name")
        self.tags = QtWidgets.QLineEdit()
        self.tags.setAccessibleName("Tags")
        self.tags.setPlaceholderText("clutch, funny")
        for words, field, action, signal in (("Name", self.name, "Rename", self.rename), ("Tags", self.tags, "Save tags", self.save_tags)):
            button = _button(action)
            button.clicked.connect(lambda _on=False, tell=signal, box=field: tell.emit(box.text().strip()))
            field.returnPressed.connect(button.click)
            self._add(_heading(words))
            line = QtWidgets.QHBoxLayout()
            line.setSpacing(8)
            line.addWidget(field, 1)
            line.addWidget(button)
            self.column.addLayout(line)
        self.column.addSpacing(8)
        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(8)
        self.facts: dict[str, QtWidgets.QLabel] = {}
        for index, words in enumerate(self._FACTS):
            label = QtWidgets.QLabel(words)
            label.setStyleSheet(f"color:{PALETTE['text_secondary']};")
            self.facts[words] = QtWidgets.QLabel("")
            grid.addWidget(label, index, 0)
            grid.addWidget(self.facts[words], index, 1)
        grid.setColumnStretch(1, 1)
        self.column.addLayout(grid)
        self.path = _hint()
        self.path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._add(self.path)
        self.column.addSpacing(8)
        elsewhere, delete = _button("Open in another player"), _button("Delete clip", danger=True)
        elsewhere.clicked.connect(self.open_elsewhere)
        delete.clicked.connect(self.delete_clip)
        self._add(elsewhere, delete)
        self.column.addStretch()

    def show_clip(self, clip: dict[str, Any], *, same: bool) -> None:
        width, height, fps = int(clip.get("width") or 0), int(clip.get("height") or 0), float(clip.get("fps") or 0.0)
        tracks = int(clip.get("audio_tracks") or 0)
        when = catalog.when(clip)
        for words, value in (
            ("Length", format_duration(float(clip.get("duration_sec") or 0.0))),
            ("Picture", f"{width}×{height}" + (f" at {fps:.0f} fps" if fps else "") if width and height else "Unknown"),
            ("Size", format_bytes(int(clip.get("size_bytes") or 0))),
            ("Sound", {0: "None", 1: "One track", 2: "Game and microphone"}.get(tracks, f"{tracks} tracks")),
            ("Saved", when[:1].upper() + when[1:]),
        ):
            self.facts[words].setText(value)
        path = str(clip["filepath"])
        # A line may break inside the path, so a long one never makes the panel wider.
        self.path.setText("".join(f"{letter}\u200b" if letter in "/\\_-" else letter for letter in path))
        if not same:
            self.tags.setText(str(clip.get("tags") or ""))
            self.name.setText(Path(path).stem)
