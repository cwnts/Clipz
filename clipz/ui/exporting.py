"""Exports run in a thread of their own, so the app stays usable, says how far it is, and can stop them."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable

from PyQt6 import QtCore

from ..edit import Cancelled, Edit, Output, export
from . import captions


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
