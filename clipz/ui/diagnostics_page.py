"""Diagnostics: what the background engine is doing, system checks and recent recorder output."""

from __future__ import annotations

from PyQt6 import QtCore, QtGui, QtWidgets

from . import icons
from .cards import edge
from .status import Status
from .widgets import ElidedLabel, StatusDot

Qt = QtCore.Qt


class SummaryCard(QtWidgets.QFrame):
    """One part of Clipz at a glance: a light, its name and a line about how it is doing."""

    def __init__(self, title: str) -> None:
        super().__init__()
        self.setObjectName("card")
        self._title = title
        column = QtWidgets.QVBoxLayout(self)
        column.setContentsMargins(16, 13, 16, 14)
        column.setSpacing(5)
        top = QtWidgets.QHBoxLayout()
        top.setSpacing(9)
        self.dot = StatusDot(9)
        name = ElidedLabel(title)
        name.setObjectName("settingTitle")
        top.addWidget(self.dot)
        top.addWidget(name, 1)
        column.addLayout(top)
        self.line = QtWidgets.QLabel("Checking")
        self.line.setWordWrap(True)
        self.line.setObjectName("settingHint")
        column.addWidget(self.line)
        column.addStretch()

    def set_status(self, status: Status) -> None:
        headline, detail, kind = status
        self.dot.set_kind(kind)
        self.line.setText(f"{headline}. {detail}")
        self.setAccessibleName(f"{self._title}: {headline}. {detail}")


class DiagnosticsPage(QtWidgets.QWidget):
    rerun_requested = QtCore.pyqtSignal()

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._root = QtWidgets.QVBoxLayout(self)
        self._root.setSpacing(10)

        top = QtWidgets.QHBoxLayout()
        top.setSpacing(10)
        title = QtWidgets.QLabel("Diagnostics")
        title.setObjectName("pageTitle")
        self.rerun = QtWidgets.QPushButton("Check again")
        self.rerun.setIcon(icons.icon("refresh", "#ffffff", 16, gap=4))
        self.rerun.setIconSize(QtCore.QSize(20, 16))
        self.rerun.clicked.connect(self.rerun_requested)
        self.copy = QtWidgets.QPushButton("Copy report")
        self.copy.clicked.connect(self._copy)
        top.addWidget(title, 1)
        top.addWidget(self.rerun)
        top.addWidget(self.copy)
        self._root.addLayout(top)
        intro = QtWidgets.QLabel("If something doesn't work, copy this into your bug report. Read it first: it can contain folder names from this computer.")
        intro.setObjectName("mutedText")
        self._root.addWidget(intro)
        self._root.addSpacing(10)

        self.cards = {
            "replay": SummaryCard("Replay and GPU"),
            "sound": SummaryCard("Sound and microphone"),
            "hotkeys": SummaryCard("Hotkeys in games"),
            "engine": SummaryCard("Recorder and editor"),
        }
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(12)
        for card in self.cards.values():
            row.addWidget(card, 1)
        self._root.addLayout(row)
        self._root.addSpacing(14)

        self.report = self._console("")
        self._root.addWidget(self._heading("What Clipz is doing"))
        self._root.addWidget(self.report, 3)
        self._root.addSpacing(10)
        self.log = self._console("Nothing yet. Messages from the recorder appear here.")
        self._root.addWidget(self._heading("Messages from the recorder"))
        self._root.addWidget(self.log, 1)

    @staticmethod
    def _heading(text: str) -> QtWidgets.QLabel:
        label = QtWidgets.QLabel(text)
        label.setObjectName("cardTitle")
        return label

    @staticmethod
    def _console(placeholder: str) -> QtWidgets.QPlainTextEdit:
        box = QtWidgets.QPlainTextEdit()
        box.setObjectName("console")
        box.setReadOnly(True)
        box.setLineWrapMode(QtWidgets.QPlainTextEdit.LineWrapMode.NoWrap)
        box.setPlaceholderText(placeholder)
        box.setMinimumHeight(80)  # in a low window the summary cards need the room more
        return box

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        margin = edge(self.width())
        self._root.setContentsMargins(margin, 26, margin, 30)
        super().resizeEvent(event)

    def set_summary(self, **states: Status) -> None:
        for key, status in states.items():
            self.cards[key].set_status(status)

    def set_report(self, text: str) -> None:
        if text == self.report.toPlainText():
            return  # keep a selection the user is about to copy
        bar = self.report.verticalScrollBar()
        position = bar.value()
        self.report.setPlainText(text)
        bar.setValue(position)

    def set_log(self, text: str) -> None:
        if text == self.log.toPlainText():
            return
        self.log.setPlainText(text)
        self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    def set_busy(self, busy: bool) -> None:
        self.rerun.setEnabled(not busy)
        self.rerun.setText("Checking" if busy else "Check again")

    def _copy(self) -> None:
        QtGui.QGuiApplication.clipboard().setText(self.report.toPlainText() + "\n\n" + self.log.toPlainText())
        self.copy.setText("Copied")
        QtCore.QTimer.singleShot(1800, lambda: self.copy.setText("Copy report"))
