"""Diagnostics: what the background engine is doing, system checks and recent recorder output."""

from __future__ import annotations

from PyQt6 import QtCore, QtGui, QtWidgets

from . import icons
from .cards import edge

Qt = QtCore.Qt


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
        self.rerun.setIcon(icons.icon("refresh", "#ffffff", 16))
        self.rerun.setIconSize(QtCore.QSize(16, 16))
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
        return box

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        margin = edge(self.width())
        self._root.setContentsMargins(margin, 26, margin, 30)
        super().resizeEvent(event)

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
        QtCore.QTimer.singleShot(1800, self.copy, lambda: self.copy.setText("Copy report"))
