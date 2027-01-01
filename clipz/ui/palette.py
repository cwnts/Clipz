"""The command palette: everything Clipz can do or show, a few letters away (Ctrl+K)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable

from PyQt6 import QtCore, QtGui, QtWidgets

from ..theme import PALETTE
from . import fonts, icons
from .marks import key_text, key_width, paint_key

Qt = QtCore.Qt

_WIDTH = 620
_ROW = 42
_HEADING = 30  # extra room above the first row of a group
_SEARCH = 58
_MOST = 400  # height of the list before it scrolls
_LEFT = (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter).value
_RIGHT = (Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter).value
_COMMAND = Qt.ItemDataRole.UserRole
_STARTS = Qt.ItemDataRole.UserRole + 1  # the heading above the row, if it has one
_LOOSE = 4  # ranks from here on only share letters with the query


@dataclass(frozen=True)
class Command:
    group: str
    title: str
    glyph: str
    run: Callable[[], object]
    key: str = ""  # the hotkey that does the same
    note: str = ""  # shown at the end of the row
    words: str = ""  # also found by these


def _in_order(letters: str, text: str) -> bool:
    """Whether `text` has a word that starts with the first letter and goes on with the others, such as "scn" in screenshot."""
    for start, letter in enumerate(text):
        if letter == letters[0] and (start == 0 or not text[start - 1].isalnum()):
            rest = iter(text[start:])
            if all(wanted in rest for wanted in letters):
                return True
    return False


def rank(query: str, command: Command) -> tuple[int, int] | None:
    """How well a command answers the query, the lowest first. None if it doesn't."""
    title = command.title.casefold()
    ranks = []
    for word in query.casefold().split():
        if title.startswith(word):
            ranks.append(0)
        elif f" {word}" in title:
            ranks.append(1)
        elif word in title:
            ranks.append(2)
        elif word in f"{command.group} {command.words}".casefold():
            ranks.append(3)
        elif len(word) > 2 and _in_order(word, title):
            ranks.append(_LOOSE)
        else:
            return None
    return max(ranks, default=0), sum(ranks)


def matching(query: str, commands: Iterable[Command]) -> list[Command]:
    """The commands that answer the query, the best first. Loose matches only when there is nothing better."""
    ranked = [(found, command) for command in commands if (found := rank(query, command)) is not None]
    ranked.sort(key=lambda pair: pair[0])  # keeps the order among equals
    close = [command for found, command in ranked if found[0] < _LOOSE]
    return close or [command for _found, command in ranked]


class _Rows(QtWidgets.QStyledItemDelegate):
    def sizeHint(self, _option: QtWidgets.QStyleOptionViewItem, index: QtCore.QModelIndex) -> QtCore.QSize:  # noqa: N802
        return QtCore.QSize(100, _ROW + (_HEADING if index.data(_STARTS) else 0))

    def paint(self, painter: QtGui.QPainter, option: QtWidgets.QStyleOptionViewItem, index: QtCore.QModelIndex) -> None:
        command: Command = index.data(_COMMAND)
        rect = QtCore.QRect(option.rect)
        painter.save()
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        if index.data(_STARTS):
            painter.setFont(fonts.text(12, 600))
            painter.setPen(QtGui.QColor(PALETTE["text_muted"]))
            painter.drawText(QtCore.QRect(rect.x() + 12, rect.y() + 4, rect.width() - 24, _HEADING - 4), _LEFT, str(index.data(_STARTS)))
            rect.setTop(rect.top() + _HEADING)
        chosen = bool(option.state & QtWidgets.QStyle.StateFlag.State_Selected)
        if chosen:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor(PALETTE["control_hover"]))
            painter.drawRoundedRect(QtCore.QRectF(rect).adjusted(0, 1, 0, -1), 8, 8)
        ink = PALETTE["text_primary" if chosen else "text_secondary"]
        painter.drawPixmap(rect.x() + 12, rect.center().y() - 8, icons.pixmap(command.glyph, ink, 18))

        end = rect.right() - 12
        key = key_text(command.key)
        if key:
            end -= key_width(key)
            paint_key(painter, end, rect.center().y() + 1, key)
        elif command.note:
            painter.setFont(fonts.text(13))
            painter.setPen(QtGui.QColor(PALETTE["text_secondary" if chosen else "text_muted"]))
            room = min(rect.width() // 2, painter.fontMetrics().horizontalAdvance(command.note) + 2)
            note = painter.fontMetrics().elidedText(command.note, Qt.TextElideMode.ElideRight, room)
            painter.drawText(QtCore.QRect(end - room, rect.y(), room, rect.height()), _RIGHT, note)
            end -= room
        painter.setFont(fonts.text(14, 500))
        painter.setPen(QtGui.QColor(PALETTE["text_primary"]))
        room = QtCore.QRect(rect.x() + 42, rect.y(), end - rect.x() - 42 - 14, rect.height())
        painter.drawText(room, _LEFT, painter.fontMetrics().elidedText(command.title, Qt.TextElideMode.ElideRight, room.width()))
        painter.restore()


class CommandPalette(QtWidgets.QWidget):
    """Covers its parent while it is open. A click next to it, Esc or running something closes it."""

    closed = QtCore.pyqtSignal()

    def __init__(self, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("paletteShade")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._commands: list[Command] = []
        self._find_clips: Callable[[str], list[Command]] = lambda _query: []
        self._before: QtWidgets.QWidget | None = None
        self.box = QtWidgets.QFrame(self)
        self.box.setObjectName("popover")
        column = QtWidgets.QVBoxLayout(self.box)
        column.setContentsMargins(8, 0, 8, 8)
        column.setSpacing(0)
        top = QtWidgets.QHBoxLayout()
        top.setContentsMargins(12, 0, 8, 0)
        top.setSpacing(10)
        glyph = QtWidgets.QLabel()
        glyph.setPixmap(icons.pixmap("search", PALETTE["text_muted"], 18))
        self.search = QtWidgets.QLineEdit()
        self.search.setObjectName("paletteSearch")
        self.search.setPlaceholderText("Find a clip, a game or something to do")
        self.search.setAccessibleName("Find a clip, a game or something to do")
        self.search.setFixedHeight(_SEARCH)
        top.addWidget(glyph)
        top.addWidget(self.search, 1)
        column.addLayout(top)
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("paletteList")
        self.list.setItemDelegate(_Rows(self.list))
        self.list.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # the keyboard stays in the search field
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list.setMouseTracking(True)
        column.addWidget(self.list)
        self.nothing = QtWidgets.QLabel("Nothing found. Try the name of a game, a play or a setting.")
        self.nothing.setObjectName("mutedText")
        self.nothing.setContentsMargins(12, 6, 12, 16)
        column.addWidget(self.nothing)

        self.search.installEventFilter(self)
        self.search.textChanged.connect(self._refresh)
        self.list.itemEntered.connect(self.list.setCurrentItem)
        self.list.itemClicked.connect(self._run)
        self.hide()

    def open(self, commands: list[Command], find_clips: Callable[[str], list[Command]]) -> None:
        """`find_clips` is asked with every letter. Without a query it names the newest clips."""
        self._commands, self._find_clips = commands, find_clips
        self._before = QtWidgets.QApplication.focusWidget()
        self.search.clear()
        self._refresh()
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()
        self.search.setFocus(Qt.FocusReason.PopupFocusReason)

    def dismiss(self) -> None:
        if self.isHidden():
            return
        before, self._before = self._before, None
        self.hide()
        if before is not None and before.isVisible():
            before.setFocus(Qt.FocusReason.PopupFocusReason)
        self._commands, self._find_clips = [], lambda _query: []
        self.closed.emit()

    def shown(self) -> list[Command]:
        return [self.list.item(row).data(_COMMAND) for row in range(self.list.count())]

    # -------------------------------------------------------------- finding and running

    def _refresh(self) -> None:
        query = self.search.text().strip()
        self.list.clear()
        group = ""
        for command in matching(query, self._commands) + self._find_clips(query):
            item = QtWidgets.QListWidgetItem(command.title)
            item.setData(_COMMAND, command)
            if not query and command.group != group:  # the best matches come from any group
                group = command.group
                item.setData(_STARTS, group)
            self.list.addItem(item)
        self.list.setCurrentRow(0)
        self.list.setVisible(self.list.count() > 0)
        self.nothing.setVisible(self.list.count() == 0)
        self._arrange()

    def _run(self, item: QtWidgets.QListWidgetItem | None) -> None:
        if item is not None:
            command: Command = item.data(_COMMAND)
            self.dismiss()
            command.run()

    def _move(self, steps: int) -> None:
        count = self.list.count()
        if not count:
            return
        row = self.list.currentRow() + steps
        if abs(steps) == 1:
            row %= count  # one step further than the last is the first
        self.list.setCurrentRow(max(0, min(count - 1, row)))

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:  # noqa: N802
        kind = event.type()
        if kind == QtCore.QEvent.Type.ShortcutOverride and event.key() == Qt.Key.Key_Escape:  # type: ignore[attr-defined]
            event.accept()  # keep the window's own Esc shortcut out of it
            return True
        if kind == QtCore.QEvent.Type.KeyPress:
            key = event.key()  # type: ignore[attr-defined]
            steps = {
                Qt.Key.Key_Down: 1, Qt.Key.Key_Up: -1, Qt.Key.Key_Tab: 1, Qt.Key.Key_Backtab: -1,
                Qt.Key.Key_PageDown: 8, Qt.Key.Key_PageUp: -8,
            }.get(key)  # fmt: skip
            if steps is not None:
                self._move(steps)
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._run(self.list.currentItem())
                return True
            if key == Qt.Key.Key_Escape:
                self.dismiss()
                return True
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if not self.box.geometry().contains(event.position().toPoint()):
            self.dismiss()

    # -------------------------------------------------------------- layout

    def _arrange(self) -> None:
        rows = sum(self.list.sizeHintForRow(row) for row in range(self.list.count()))
        top = min(96, self.height() // 9)
        self.list.setFixedHeight(min(rows + 2, _MOST, max(_ROW, self.height() - 2 * top - _SEARCH - 10)))
        width = min(_WIDTH, self.width() - 32)
        self.box.setFixedWidth(max(200, width))
        self.box.adjustSize()
        self.box.move((self.width() - self.box.width()) // 2, top)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._arrange()
