"""Floating game bar: replay status, auto-clip detections and quick save/screenshot buttons."""

from __future__ import annotations

from PyQt6 import QtCore, QtGui, QtWidgets

from .widgets import StatusDot, repolish

Qt = QtCore.Qt


class GameOverlay(QtWidgets.QWidget):
    action_requested = QtCore.pyqtSignal(str)

    CORNERS = {"top-left", "top-right", "bottom-left", "bottom-right"}

    def __init__(self) -> None:
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus  # a pop-up must never pull focus out of a game
        )
        super().__init__(None, flags)
        self.corner = "top-right"
        self._pinned = False
        self.setObjectName("gameOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setWindowOpacity(0.97)
        self.setWindowTitle("Clipz Game Bar")
        self.setFixedWidth(392)

        panel = QtWidgets.QFrame()
        panel.setObjectName("overlayPanel")
        layout = QtWidgets.QVBoxLayout(panel)
        layout.setContentsMargins(16, 13, 16, 14)
        layout.setSpacing(9)

        header = QtWidgets.QHBoxLayout()
        header.setSpacing(6)
        self.dot = StatusDot(8)
        brand = QtWidgets.QLabel("CLIPZ  ·  GAME BAR")
        brand.setObjectName("overlayAccent")
        self.replay_status = QtWidgets.QLabel("REPLAY IDLE")
        self.replay_status.setObjectName("overlayStatus")
        header.addWidget(self.dot)
        header.addWidget(brand)
        header.addStretch()
        header.addWidget(self.replay_status)
        layout.addLayout(header)

        self.auto_status = QtWidgets.QLabel("Auto-clipping ready")
        self.auto_status.setObjectName("overlayTitle")
        self.event_status = QtWidgets.QLabel("Waiting for a highlight")
        self.event_status.setObjectName("overlayDetail")
        self.event_status.setWordWrap(True)
        layout.addWidget(self.auto_status)
        layout.addWidget(self.event_status)

        actions = QtWidgets.QHBoxLayout()
        actions.setSpacing(7)
        save_button = QtWidgets.QPushButton("Save replay")
        save_button.setProperty("primary", "true")
        save_button.clicked.connect(lambda: self.action_requested.emit("save"))
        screenshot_button = QtWidgets.QPushButton("Screenshot")
        screenshot_button.clicked.connect(lambda: self.action_requested.emit("screenshot"))
        hide_button = QtWidgets.QPushButton("Hide")
        hide_button.setProperty("ghost", "true")
        hide_button.clicked.connect(self._dismiss)
        for button in (save_button, screenshot_button, hide_button):
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        actions.addWidget(save_button, 1)
        actions.addWidget(screenshot_button)
        actions.addWidget(hide_button)
        layout.addLayout(actions)

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(panel)
        self.adjustSize()

        self._hide_timer = QtCore.QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._hide_if_unpinned)

    def set_corner(self, corner: str) -> None:
        if corner in self.CORNERS:
            self.corner = corner
        self._position()

    def set_replay_state(self, running: bool, auto_clipping: bool) -> None:
        self.replay_status.setText("REPLAY ON" if running else "REPLAY IDLE")
        self.replay_status.setProperty("running", "true" if running else "false")
        repolish(self.replay_status)
        self.dot.set_kind("ok" if running else "off")
        self.auto_status.setText("Auto-clipping enabled" if auto_clipping else "Auto-clipping off")

    def toggle(self) -> None:
        if self.isVisible():
            self._pinned = False
            self._hide_timer.stop()
            self.hide()
        else:
            self._pinned = True
            self.event_status.setText("Quick controls · your hotkeys work while a game has focus")
            self._position()
            self.show()

    def show_on_start(self) -> None:
        self._pinned = True
        self._position()
        self.show()

    def show_auto_clip_event(self, game: str, label: str) -> None:
        self.event_status.setText(f"{game or 'Game'}  ·  {label} detected")
        self._position()
        self.show()
        if not self._pinned:
            self._hide_timer.start(8000)

    def _position(self) -> None:
        self.adjustSize()
        screen = QtGui.QGuiApplication.screenAt(QtGui.QCursor.pos())
        if screen is None:
            screen = QtWidgets.QApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        margin = 20
        x = area.left() + margin if self.corner.endswith("left") else area.right() - self.width() - margin
        y = area.top() + margin if self.corner.startswith("top") else area.bottom() - self.height() - margin
        self.move(x, y)

    def _hide_if_unpinned(self) -> None:
        if not self._pinned:
            self.hide()

    def _dismiss(self) -> None:
        self._pinned = False
        self._hide_timer.stop()
        self.hide()
