"""Diagnostics page: live engine status, system checks and recent recorder output."""

from __future__ import annotations

from PyQt6 import QtCore, QtGui, QtWidgets

from . import icons

Qt = QtCore.Qt


class DiagnosticsPage(QtWidgets.QWidget):
    rerun_requested = QtCore.pyqtSignal()

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(34, 28, 34, 26)
        root.setSpacing(16)

        top = QtWidgets.QHBoxLayout()
        heading = QtWidgets.QVBoxLayout()
        heading.setSpacing(3)
        title = QtWidgets.QLabel("Diagnostics")
        title.setObjectName("pageTitle")
        subtitle = QtWidgets.QLabel("What the background engine is doing right now, and whether your system is ready.")
        subtitle.setObjectName("pageSubtitle")
        heading.addWidget(title)
        heading.addWidget(subtitle)
        top.addLayout(heading, 1)
        self.rerun = QtWidgets.QPushButton("  Re-run checks")
        self.rerun.setIcon(icons.icon("refresh", "#a3a3b0", 18))
        self.rerun.setIconSize(QtCore.QSize(18, 18))
        self.rerun.clicked.connect(self.rerun_requested)
        copy = QtWidgets.QPushButton("Copy report")
        copy.clicked.connect(self._copy)
        top.addWidget(self.rerun)
        top.addWidget(copy)
        root.addLayout(top)

        caption = QtWidgets.QLabel("STATUS REPORT")
        caption.setObjectName("cardCaption")
        root.addWidget(caption)
        self.report = QtWidgets.QPlainTextEdit()
        self.report.setObjectName("console")
        self.report.setReadOnly(True)
        self.report.setLineWrapMode(QtWidgets.QPlainTextEdit.LineWrapMode.NoWrap)
        root.addWidget(self.report, 3)

        log_caption = QtWidgets.QLabel("RECENT RECORDER OUTPUT")
        log_caption.setObjectName("cardCaption")
        root.addWidget(log_caption)
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setObjectName("console")
        self.log.setReadOnly(True)
        self.log.setLineWrapMode(QtWidgets.QPlainTextEdit.LineWrapMode.NoWrap)
        self.log.setPlaceholderText("Nothing yet. gpu-screen-recorder prints errors here.")
        root.addWidget(self.log, 1)

    def set_report(self, text: str) -> None:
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
        self.rerun.setText("  Checking…" if busy else "  Re-run checks")

    def _copy(self) -> None:
        QtGui.QGuiApplication.clipboard().setText(self.report.toPlainText() + "\n\n" + self.log.toPlainText())
