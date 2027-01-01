"""Exports run in a thread of their own, so the app stays usable, says how far it is, and can stop them."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable

from PyQt6 import QtCore

from .. import catalog
from ..edit import Cancelled, Edit, Output, export, joined
from . import captions


def reel_of(clips: list[catalog.Clip]) -> Edit:
    """The plays of several clips in one video, in the order they happened. Clips saved by hand only count without plays."""
    usable = [
        clip for clip in clips
        if not catalog.edit_label(clip) and float(clip.get("duration_sec") or 0.0) > 0 and Path(str(clip["filepath"])).is_file()
    ]  # fmt: skip
    plays = [clip for clip in usable if catalog.rank(clip) > 0]
    pieces: list[tuple[Path, float, float]] = []
    for clip in sorted(plays if len(plays) > 1 else usable, key=lambda clip: float(clip.get("created_at") or 0.0)):
        cut = Edit(float(clip["duration_sec"]))
        cut.keep_only([moment.at for moment in catalog.moments(clip)] or [catalog.key_moment(clip)])
        pieces += [(Path(str(clip["filepath"])), part.start, part.end) for part in cut.parts]
    return joined(pieces)


class ExportJob(QtCore.QThread):
    """Makes one file. `keep` runs in the same thread once it is there, to add it to the library."""

    progressed = QtCore.pyqtSignal(float)
    saved = QtCore.pyqtSignal(str)
    failed = QtCore.pyqtSignal(str)
    stopped = QtCore.pyqtSignal()

    def __init__(
        self,
        source: Path,
        edit: Edit,
        target: Path,
        output: Output,
        keep: Callable[[Path], Any] | None = None,
        parent: QtCore.QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._source, self._edit, self._target, self._output, self._keep = source, edit.copy(), target, output, keep
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        try:
            made = export(
                self._source, self._edit, self._target, self._output,
                paint=captions.render, progress=self.progressed.emit, cancel=self._cancel,
            )  # fmt: skip
            if self._keep is not None:
                self._keep(made)
        except Cancelled:
            self.stopped.emit()
        except Exception as exc:  # noqa: BLE001 (whatever went wrong, the page has to hear of it)
            self.failed.emit(str(exc) or exc.__class__.__name__)
        else:
            self.saved.emit(str(made))
