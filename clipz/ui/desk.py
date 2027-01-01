"""The edit that is being made: what it is now, what it was before, and which part or text is being worked on."""

from __future__ import annotations

import time
from typing import Any, Callable

from PyQt6 import QtCore

from ..catalog import Moment
from ..edit import MIN_PART, Caption, Edit, Part

_IN_A_ROW = 1.0  # seconds within which moving the same slider counts as one step
_STEPS = 200


class Desk(QtCore.QObject):
    """Every tool changes the edit through here, so each change can be undone and everybody hears of it."""

    changed = QtCore.pyqtSignal()
    text_chosen = QtCore.pyqtSignal()

    def __init__(self, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self.edit = Edit(0.0)
        self.moments: list[Moment] = []  # the plays in the recording
        self.at = 0.0  # where the playhead is
        self.text = -1  # the text that is being worked on
        self._past: list[str] = []
        self._future: list[str] = []
        self._held: str | None = None  # the edit before something was picked up with the mouse
        self._last = ("", 0.0)

    def open(self, edit: Edit) -> None:
        """Another clip, with a history of its own."""
        self.edit, self.at, self.text = edit, edit.parts[0].start, -1
        self._past.clear()
        self._future.clear()
        self._held, self._last = None, ("", 0.0)
        self.changed.emit()

    # ------------------------------------------------------------------ what the tools work on

    def part_index(self) -> int:
        """The part under the playhead. That is always the one a tool changes, so there is nothing to select."""
        return self.edit.nearest(self.at)

    def part(self) -> Part:
        return self.edit.parts[self.part_index()]

    def caption(self) -> Caption | None:
        return self.edit.captions[self.text] if 0 <= self.text < len(self.edit.captions) else None

    def choose_text(self, index: int) -> None:
        if index != self.text:
            self.text = index
            self.text_chosen.emit()

    # ------------------------------------------------------------------ changing it

    def change(self, work: Callable[[Edit], Any], together: str = "") -> bool:
        """Change the edit in one step. Quick changes with the same `together` are undone as one."""
        before = self.edit.to_json()
        work(self.edit)
        return self._remember(before, together)

    def grab(self) -> None:
        """Something was picked up with the mouse. Until it is dropped, all of it is one step."""
        self._held = self.edit.to_json()

    def drop(self) -> None:
        before, self._held = self._held, None
        if before is not None:
            self._remember(before)

    def is_held(self) -> bool:
        return self._held is not None

    def _remember(self, before: str, together: str = "") -> bool:
        if self.edit.to_json() == before:
            return False
        now = time.monotonic()
        if not together or together != self._last[0] or now - self._last[1] > _IN_A_ROW:
            self._past.append(before)
            del self._past[:-_STEPS]
        self._last = (together, now)
        self._future.clear()
        self.text = min(self.text, len(self.edit.captions) - 1)
        self.changed.emit()
        return True

    def set_duration(self, seconds: float) -> None:
        """The player found out how long the clip really is."""
        edit = self.edit
        if seconds <= 0 or abs(seconds - edit.duration) < 0.05:
            return
        to_the_end = edit.parts[-1].end >= edit.duration - 0.05
        edit.duration = seconds
        for part in edit.parts:
            part.end = min(part.end, seconds)
        edit.parts = [part for part in edit.parts if part.end - part.start >= MIN_PART] or [Part(0.0, seconds)]
        if to_the_end:
            edit.parts[-1].end = seconds
        self.changed.emit()

    # ------------------------------------------------------------------ history

    def can_undo(self) -> bool:
        return bool(self._past)

    def can_redo(self) -> bool:
        return bool(self._future)

    def undo(self) -> None:
        self._travel(self._past, self._future)

    def redo(self) -> None:
        self._travel(self._future, self._past)

    def _travel(self, source: list[str], other: list[str]) -> None:
        if not source or self._held is not None:
            return
        other.append(self.edit.to_json())
        self.edit = Edit.from_json(source.pop(), self.edit.duration)
        self.text = min(self.text, len(self.edit.captions) - 1)
        self._last = ("", 0.0)
        self.changed.emit()
