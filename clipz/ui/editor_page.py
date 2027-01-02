"""Watching and editing are one page: the video, its timeline below, and one tool at a time beside it."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from PyQt6 import QtCore, QtGui, QtWidgets

from .. import catalog, film
from .. import tools as clipz_tools
from ..edit import Edit
from ..theme import PALETTE
from . import editor_tools as tools
from . import fonts, icons
from .canvas import Canvas, frame_image
from .desk import Desk
from .marks import key_text
from .media import HAS_MULTIMEDIA, QVideoWidget
from .playback import Playback
from .shell import RailItem
from .status import format_duration
from .timeline import SeekBar, Timeline, nearest_moment
from .widgets import ElidedLabel, Slider

Qt = QtCore.Qt

_HEADER = 52
_CONTROLS = 54
_WATCH_SPEEDS = (0.25, 0.5, 1.0, 1.5, 2.0)


def _icon_button(name: str, tooltip: str, size: int = 38, icon_size: int = 22) -> QtWidgets.QPushButton:
    button = QtWidgets.QPushButton()
    button.setObjectName("iconLink")
    button.setIcon(icons.icon(name, PALETTE["text_primary"], icon_size))
    button.setIconSize(QtCore.QSize(icon_size, icon_size))
    button.setToolTip(tooltip)
    button.setAccessibleName(tooltip)
    button.setFixedSize(size, size)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
    return button


class _NextButton(QtWidgets.QPushButton):
    """Offers the next clip when one ends, and starts it when the white has filled the button."""

    ran_out = QtCore.pyqtSignal()

    def __init__(self) -> None:
        super().__init__()
        self._filled = 0.0
        self._run: QtCore.QVariantAnimation | None = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setFixedHeight(36)
        self.hide()

    def offer(self, title: str, seconds: float, automatic: bool) -> None:
        self.setText(f"Next: {title}")
        self.setAccessibleName(self.text())
        self.setFixedWidth(min(320, QtGui.QFontMetrics(fonts.text(14, 700)).horizontalAdvance(self.text()) + 54))
        self.stop()
        self._filled = 0.0 if automatic else 1.0
        self.show()
        if automatic:
            # Runs even with animations off: here the movement is the countdown itself.
            self._run = QtCore.QVariantAnimation(self)
            self._run.setStartValue(0.0)
            self._run.setEndValue(1.0)
            self._run.setDuration(int(seconds * 1000))
            self._run.valueChanged.connect(self._fill)
            self._run.finished.connect(self.ran_out)
            self._run.start()

    def stop(self) -> None:
        if self._run is not None:
            self._run.blockSignals(True)
            self._run.stop()
            self._run.deleteLater()
            self._run = None

    def withdraw(self) -> None:
        self.stop()
        self.hide()

    def _fill(self, value: float) -> None:
        self._filled = float(value)
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        shape = QtGui.QPainterPath()
        shape.addRoundedRect(QtCore.QRectF(self.rect()), 9, 9)
        painter.setClipPath(shape)
        painter.fillRect(self.rect(), QtGui.QColor("#8b909a"))
        painter.fillRect(QtCore.QRectF(0, 0, self.width() * self._filled, self.height()), QtGui.QColor("#f4f5f7"))
        painter.drawPixmap(14, (self.height() - 16) // 2, icons.pixmap("play", PALETTE["bg_base"], 16))
        painter.setFont(fonts.text(14, 700))
        painter.setPen(QtGui.QColor(PALETTE["bg_base"]))
        room = self.rect().adjusted(38, 0, -14, 0)
        words = painter.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, room.width())
        painter.drawText(room, (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter).value, words)
        if self.hasFocus():
            painter.setPen(QtGui.QPen(QtGui.QColor(PALETTE["accent"]), 3))
            painter.drawRoundedRect(QtCore.QRectF(self.rect()).adjusted(1, 1, -1, -1), 9, 9)


class _FilmWorker(QtCore.QThread):
    """Makes the pictures and the sound curve of the timeline."""

    strip = QtCore.pyqtSignal(str, str)
    waves = QtCore.pyqtSignal(str, object)

    def __init__(self, path: str, duration: float, tracks: int, parent: QtCore.QObject) -> None:
        super().__init__(parent)
        self._path, self._duration, self._tracks = path, duration, tracks
        self.stopping = threading.Event()

    def run(self) -> None:
        source = Path(self._path)
        try:  # a timeline without pictures is no reason to fail
            waves = film.sound_shape(source, self._duration, self._tracks, cancel=self.stopping) if self._tracks else []
            if waves and not self.stopping.is_set():
                self.waves.emit(self._path, waves)
            strip = film.picture_strip(source, self._duration, cancel=self.stopping)
            if strip and not self.stopping.is_set():
                self.strip.emit(self._path, str(strip))
        except Exception:  # noqa: BLE001
            return


def find_action(path: Path, duration: float, cancel: threading.Event | None = None) -> list[float]:
    """Where the action is in a clip that no game has marked, in seconds. Never empty."""
    found = clipz_tools.detect_action_moments(path, cancel=cancel)
    # Each moment comes with a label: (seconds, "ActionPeak").
    return [at for at, _label in found] or [clipz_tools.pick_still_time(path, duration, duration * 0.6, cancel)]


class _ActionWorker(QtCore.QThread):
    """Looks for the action in the background."""

    found = QtCore.pyqtSignal(str, object)

    def __init__(self, path: str, duration: float, parent: QtCore.QObject) -> None:
        super().__init__(parent)
        self._path, self._duration = path, duration
        self.stopping = threading.Event()

    def run(self) -> None:
        try:
            times = find_action(Path(self._path), self._duration, self.stopping)
        except Exception:  # noqa: BLE001 (an unreadable clip still gets its likeliest place)
            times = [self._duration * 0.6]
        if not self.stopping.is_set():
            self.found.emit(self._path, times)


class _ToolRail(QtWidgets.QWidget):
    """The tools, like the rail on the other side of the window. The open one closes with a second click."""

    chosen = QtCore.pyqtSignal(str)

    TOOLS = (
        ("session", "session", "Session"),
        ("cut", "scissors", "Cut"),
        ("frame", "crop", "Frame"),
        ("text", "text", "Text"),
        ("sound", "wave", "Sound"),
        ("export", "export", "Export"),
        ("details", "info", "Details"),
    )

    def __init__(self, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self.setFixedWidth(78)
        self._items: dict[str, RailItem] = {}
        column = QtWidgets.QVBoxLayout(self)
        column.setContentsMargins(6, 0, 6, 6)
        column.setSpacing(4)
        for key, glyph, label in self.TOOLS:
            item = RailItem(glyph, label, self)
            item.clicked.connect(lambda _on=False, name=key: self.chosen.emit(name))
            self._items[key] = item
            column.addWidget(item, 0, Qt.AlignmentFlag.AlignHCenter)
        column.addStretch()

    def set_tool(self, tool: str) -> None:
        for key, item in self._items.items():
            item.setChecked(key == tool)


class EditorPage(QtWidgets.QWidget):
    back_requested = QtCore.pyqtSignal()
    neighbour_requested = QtCore.pyqtSignal(int)  # -1 previous, 1 next clip of the game
    fullscreen_requested = QtCore.pyqtSignal(bool)
    external_play_requested = QtCore.pyqtSignal()
    favorite_requested = QtCore.pyqtSignal()
    folder_requested = QtCore.pyqtSignal()
    delete_requested = QtCore.pyqtSignal()
    tags_requested = QtCore.pyqtSignal(str)
    rename_requested = QtCore.pyqtSignal(str)
    clip_chosen = QtCore.pyqtSignal(dict)
    edit_changed = QtCore.pyqtSignal(int, str)  # clip id and the edit to remember
    export_requested = QtCore.pyqtSignal(object, object)  # Edit and Output
    export_stop_requested = QtCore.pyqtSignal()
    frame_requested = QtCore.pyqtSignal(float)
    picture_requested = QtCore.pyqtSignal(object, float)  # the edited picture, and when it is seen
    open_export_requested = QtCore.pyqtSignal(str)
    export_folder_requested = QtCore.pyqtSignal(str)
    copy_export_requested = QtCore.pyqtSignal(str)

    _NEXT_IN = 6.0  # seconds until the next clip starts by itself

    def __init__(self, art: Any, games: Any, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.autoplay_next = True
        self.desk = Desk(self)
        self._clip: dict[str, Any] | None = None
        self._next: dict[str, Any] | None = None
        self._moments: list[catalog.Moment] = []
        self._loaded_path = ""
        self._tool = "session"
        self._shown_part = -1
        self._fullscreen = False
        self._covered = False
        self._after_double_click = False
        self._workers: list[_FilmWorker | _ActionWorker] = []
        self._searched = ""  # the edit that the running search for action is for
        self._click_timer = QtCore.QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.timeout.connect(self.toggle_play)
        self._idle = QtCore.QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.setInterval(2600)
        self._idle.timeout.connect(self._hide_controls)
        self._remember = QtCore.QTimer(self)
        self._remember.setSingleShot(True)
        self._remember.setInterval(500)
        self._remember.timeout.connect(self._store_edit)
        self._film_soon = QtCore.QTimer(self)
        self._film_soon.setSingleShot(True)
        self._film_soon.setInterval(150)  # leafing through clips shouldn't start ffmpeg for each of them
        self._film_soon.timeout.connect(self._start_film)

        column = QtWidgets.QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self._build_header())
        middle = QtWidgets.QHBoxLayout()
        middle.setContentsMargins(0, 0, 0, 0)
        middle.setSpacing(0)
        stage = QtWidgets.QVBoxLayout()
        stage.setContentsMargins(0, 0, 0, 0)
        stage.setSpacing(0)
        stage.addWidget(self._build_video(), 1)
        stage.addWidget(self._build_controls())
        middle.addLayout(stage, 1)
        middle.addWidget(self._build_panels(art, games))
        self.rail = _ToolRail(self)
        self.rail.chosen.connect(self._on_tool)
        middle.addWidget(self.rail)
        column.addLayout(middle, 1)
        column.addWidget(self._build_timeline())

        self.playback = Playback(self.video, self)
        self.playback.moved.connect(self._on_moved)
        self.playback.state_changed.connect(self._on_state)
        self.playback.finished.connect(self._on_finished)
        self.playback.length_known.connect(self.desk.set_duration)
        self.playback.frame_shown.connect(self._on_frame)
        self.playback.failed.connect(self._on_failed)
        self.playback.set_volume(self.volume.value() / 100)
        self.desk.changed.connect(self._on_edit)
        self.desk.text_chosen.connect(self._on_text_chosen)
        self._install_shortcuts()
        self.open_tool("session")

    # ------------------------------------------------------------------ construction

    def _build_header(self) -> QtWidgets.QWidget:
        self.header = QtWidgets.QWidget()
        self.header.setFixedHeight(_HEADER)
        row = QtWidgets.QHBoxLayout(self.header)
        row.setContentsMargins(12, 0, 20, 0)
        row.setSpacing(4)
        back = _icon_button("back", "Back (Esc)", 38, 24)
        back.clicked.connect(self.back_requested)
        self.title = ElidedLabel("")
        self.title.setStyleSheet("font-size:18px;font-weight:700;")
        self.title.setFixedHeight(26)
        self.subtitle = ElidedLabel("")
        self.subtitle.setObjectName("mutedText")
        self.subtitle.setFixedHeight(24)
        self.undo_button = _icon_button("undo", f"Undo ({key_text('Ctrl+Z')})")
        self.undo_button.clicked.connect(self.desk.undo)
        self.redo_button = _icon_button("redo", f"Redo ({key_text('Ctrl+Shift+Z')})")
        self.redo_button.clicked.connect(self.desk.redo)
        self.favorite_button = _icon_button("star", "Add to favorites")
        self.favorite_button.clicked.connect(self.favorite_requested)
        folder = _icon_button("folder", "Show in folder")
        folder.clicked.connect(self.folder_requested)
        row.addWidget(back)
        row.addSpacing(4)
        row.addWidget(self.title)
        row.addSpacing(10)
        row.addWidget(self.subtitle, 1)
        for button in (self.undo_button, self.redo_button, self.favorite_button, folder):
            row.addWidget(button)
        return self.header

    def _build_video(self) -> QtWidgets.QWidget:
        self.screen = QtWidgets.QStackedWidget()
        self.screen.setObjectName("stage")
        self.screen.setMinimumSize(320, 180)
        self.video: Any = None
        if HAS_MULTIMEDIA:
            self.video = QVideoWidget()
            self.video.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
            self.video.setMouseTracking(True)
            self.video.installEventFilter(self)
            self.screen.addWidget(self.video)
        self.canvas = Canvas()
        self.canvas.clicked.connect(self._on_click)
        self.canvas.double_clicked.connect(self._on_double_click)
        self.canvas.grabbed.connect(self.desk.grab)
        self.canvas.changed.connect(self._on_dragged)
        self.canvas.dropped.connect(self.desk.drop)
        self.canvas.caption_chosen.connect(self.desk.choose_text)
        self.canvas.zoomed.connect(self._on_zoomed)
        self.screen.addWidget(self.canvas)
        self.notice = QtWidgets.QLabel("")
        self.notice.setObjectName("mutedText")
        self.notice.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.notice.setWordWrap(True)
        self.notice.setContentsMargins(60, 0, 60, 0)
        self.screen.addWidget(self.notice)
        return self.screen

    def _build_controls(self) -> QtWidgets.QWidget:
        self.controls = QtWidgets.QWidget()
        column = QtWidgets.QVBoxLayout(self.controls)
        column.setContentsMargins(12, 0, 12, 0)
        column.setSpacing(0)
        self.seek_bar = SeekBar()
        self.seek_bar.seek_requested.connect(self._on_seek)
        self.seek_bar.hide()
        column.addWidget(self.seek_bar)
        host = QtWidgets.QWidget()
        host.setFixedHeight(_CONTROLS)
        row = QtWidgets.QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        self.btn_play = _icon_button("play", "Play or pause (Space)", 44, 28)
        self.btn_play.clicked.connect(self.toggle_play)
        back, forward = _icon_button("back5", "Back 5 seconds (Left)", 40, 24), _icon_button("forward5", "Forward 5 seconds (Right)", 40, 24)
        back.clicked.connect(lambda: self.skip(-5.0))
        forward.clicked.connect(lambda: self.skip(5.0))
        before, after = _icon_button("chevron_left", "Previous picture (,)", 34), _icon_button("chevron_right", "Next picture (.)", 34)
        before.clicked.connect(lambda: self.step(-1))
        after.clicked.connect(lambda: self.step(1))
        self.btn_mute = _icon_button("volume", "Turn sound off (M)")
        self.btn_mute.clicked.connect(self._toggle_mute)
        self.volume = Slider()
        self.volume.setRange(0, 100)
        self.volume.setValue(80)
        self.volume.setFixedSize(84, 22)
        self.volume.setAccessibleName("Volume")
        self.volume.valueChanged.connect(self._on_volume)
        self.time_label = QtWidgets.QLabel("0:00 / 0:00")
        self.time_label.setFont(fonts.text(14, 500, tabular=True))
        self.time_label.setToolTip("Time in the finished clip")
        for widget in (self.btn_play, back, forward, before, after, self.btn_mute, self.volume):
            row.addWidget(widget)
        row.addSpacing(12)
        row.addWidget(self.time_label)
        row.addStretch(1)
        self.next_offer = _NextButton()
        self.next_offer.clicked.connect(lambda: self.neighbour_requested.emit(1))
        self.next_offer.ran_out.connect(lambda: self.neighbour_requested.emit(1))
        row.addWidget(self.next_offer)
        row.addSpacing(6)
        self.speed_combo = QtWidgets.QComboBox()
        for value in _WATCH_SPEEDS:
            self.speed_combo.addItem(f"{value:g}×", value)
        self.speed_combo.setCurrentIndex(_WATCH_SPEEDS.index(1.0))
        self.speed_combo.setFixedSize(78, 34)
        self.speed_combo.setToolTip("Playback speed, only for watching")
        self.speed_combo.setAccessibleName("Playback speed")
        self.speed_combo.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.speed_combo.activated.connect(lambda index: self.playback.set_speed(float(self.speed_combo.itemData(index))))
        self.btn_loop = _icon_button("loop", "Repeat (L)")
        self.btn_loop.setCheckable(True)
        self.btn_loop.toggled.connect(self._on_loop)
        self.btn_previous = _icon_button("previous", "Previous clip (P)")
        self.btn_previous.clicked.connect(lambda: self.neighbour_requested.emit(-1))
        self.btn_next = _icon_button("next", "Next clip (N)")
        self.btn_next.clicked.connect(lambda: self.neighbour_requested.emit(1))
        self.btn_fullscreen = _icon_button("fullscreen", "Full screen (F)")
        self.btn_fullscreen.clicked.connect(lambda: self.fullscreen_requested.emit(not self._fullscreen))
        for widget in (self.speed_combo, self.btn_loop, self.btn_previous, self.btn_next, self.btn_fullscreen):
            row.addWidget(widget)
        column.addWidget(host)
        return self.controls

    def _build_panels(self, art: Any, games: Any) -> QtWidgets.QWidget:
        self.session_panel = tools.SessionPanel(self.desk, art, games)
        self.session_panel.chosen.connect(self.clip_chosen)
        self.cut_panel = tools.CutPanel(self.desk)
        self.cut_panel.action_wanted.connect(self._find_action)
        self.frame_panel = tools.FramePanel(self.desk)
        self.text_panel = tools.TextPanel(self.desk)
        self.text_panel.place.connect(self._on_seek)
        self.sound_panel = tools.SoundPanel(self.desk)
        self.export_panel = tools.ExportPanel(self.desk)
        self.export_panel.export.connect(self._on_export)
        self.export_panel.stop.connect(self.export_stop_requested)
        self.export_panel.save_picture.connect(self._save_picture)
        self.export_panel.open_result.connect(self.open_export_requested)
        self.export_panel.show_result.connect(self.export_folder_requested)
        self.export_panel.copy_result.connect(self.copy_export_requested)
        self.details_panel = tools.DetailsPanel(self.desk)
        self.details_panel.rename.connect(self.rename_requested)
        self.details_panel.save_tags.connect(self.tags_requested)
        self.details_panel.open_elsewhere.connect(self.external_play_requested)
        self.details_panel.delete_clip.connect(self.delete_requested)
        self._panels: dict[str, tools.Panel] = {
            "session": self.session_panel, "cut": self.cut_panel, "frame": self.frame_panel, "text": self.text_panel,
            "sound": self.sound_panel, "export": self.export_panel, "details": self.details_panel,
        }  # fmt: skip
        self.panels = QtWidgets.QStackedWidget()
        self.panels.setFixedWidth(tools.WIDTH)
        for panel in self._panels.values():
            self.panels.addWidget(panel)
        host = self.panel_host = QtWidgets.QFrame()
        host.setObjectName("inspector")
        inside = QtWidgets.QVBoxLayout(host)
        inside.setContentsMargins(0, 0, 0, 0)
        inside.addWidget(self.panels)
        self.panel_side = QtWidgets.QWidget()
        side = QtWidgets.QHBoxLayout(self.panel_side)
        side.setContentsMargins(12, 0, 0, 8)
        side.addWidget(host)
        return self.panel_side

    def _build_timeline(self) -> QtWidgets.QWidget:
        self.under = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(self.under)
        row.setContentsMargins(6, 4, 0, 10)
        row.setSpacing(0)
        self.timeline = Timeline()
        self.timeline.seek_requested.connect(self._on_seek)
        self.timeline.grabbed.connect(self.desk.grab)
        self.timeline.changed.connect(self._on_dragged)
        self.timeline.dropped.connect(self.desk.drop)
        self.timeline.caption_chosen.connect(self._on_timeline_text)
        self.timeline.caption_opened.connect(self._write_text)
        self.timeline.restore_requested.connect(lambda at: self.desk.change(lambda edit: edit.restore(at)))
        self.timeline.zoomed.connect(self._sync_zoom)
        row.addWidget(self.timeline, 1)
        buttons = QtWidgets.QVBoxLayout()
        buttons.setContentsMargins(0, 30, 0, 0)
        buttons.setSpacing(4)
        self.zoom_in = _icon_button("plus", "Look closer (Ctrl and wheel)", 34, 18)
        self.zoom_out = _icon_button("minus", "See more (Ctrl and wheel)", 34, 18)
        self.zoom_in.clicked.connect(lambda: self.timeline.zoom(2.0))
        self.zoom_out.clicked.connect(lambda: self.timeline.zoom(0.5))
        buttons.addWidget(self.zoom_in)
        buttons.addWidget(self.zoom_out)
        buttons.addStretch()
        host = QtWidgets.QWidget()
        host.setFixedWidth(78)
        host.setLayout(buttons)
        buttons.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        row.addWidget(host)
        return self.under

    # ------------------------------------------------------------------ the tools

    def tool(self) -> str:
        return self._tool

    def _on_tool(self, name: str) -> None:
        self.open_tool("" if name == self._tool else name)

    def open_tool(self, name: str) -> None:
        """Show one tool, or none to leave the room to the picture."""
        self._tool = name
        self.rail.set_tool(name)
        self.timeline.set_cutting(name == "cut")
        panel = self._panels.get(name)
        self.panel_side.setVisible(panel is not None and not self._fullscreen)
        if panel is not None:
            panel.refresh()
            self.panels.setCurrentWidget(panel)
        if name and name != "session":
            self.next_offer.withdraw()
        self._sync_screen()

    def _write_text(self, index: int) -> None:
        self.desk.choose_text(index)
        self.open_tool("text")
        self.text_panel.focus_words()

    def _on_timeline_text(self, index: int) -> None:
        self.desk.choose_text(index)
        if self._tool != "text":
            self.open_tool("text")

    def _on_text_chosen(self) -> None:
        self.canvas.choose_caption(self.desk.text)
        self.timeline.choose_caption(self.desk.text)

    # ------------------------------------------------------------------ the edit changed

    def _on_edit(self) -> None:
        """Everybody who shows or plays the edit gets the new one."""
        edit = self.desk.edit
        self._shown_part = self.desk.part_index()
        self.timeline.set_edit(edit)
        self.timeline.choose_part(self._shown_part)
        self.timeline.choose_caption(self.desk.text)
        self.seek_bar.set_edit(edit)
        self.canvas.set_edit(edit)
        self.canvas.choose_caption(self.desk.text)
        self.playback.set_edit(edit)
        self.undo_button.setVisible(self.desk.can_undo() or self.desk.can_redo())
        self.redo_button.setVisible(self.undo_button.isVisibleTo(self))
        self.undo_button.setEnabled(self.desk.can_undo())
        self.redo_button.setEnabled(self.desk.can_redo())
        panel = self._panels.get(self._tool)
        if panel is not None:
            panel.refresh()
        self._sync_screen()
        self._write_time()
        if self._clip is not None:
            self._remember.start()

    def _on_dragged(self) -> None:
        """Something is being dragged. The desk hears of it when it is dropped, but everyone shows it now."""
        self.timeline.update()
        self.canvas.update()
        self.seek_bar.update()
        self._write_time()
        panel = self._panels.get(self._tool)
        if panel is not None:
            panel.refresh()

    def _on_zoomed(self, factor: float) -> None:
        part = self.desk.part()
        self.desk.change(lambda _edit: setattr(part, "zoom", min(tools.MAX_ZOOM, max(1.0, part.zoom * factor))), together="zoom")

    def _store_edit(self) -> None:
        """Remember the edit with the clip, so that it is still there tomorrow."""
        self._remember.stop()
        if self._clip is None:
            return
        text = self.desk.edit.to_json()
        if text != str(self._clip.get("edit") or ""):
            self._clip["edit"] = text
            self.edit_changed.emit(int(self._clip["id"]), text)

    # ------------------------------------------------------------------ the picture

    def _needs_canvas(self) -> bool:
        """Whether the picture differs from the recording. Until then the plain video is cheaper to show."""
        edit = self.desk.edit
        return (
            self._tool in ("frame", "text")
            or bool(edit.shape)
            or bool(edit.shown_captions())
            or edit.fade_in > 0
            or edit.fade_out > 0
            or any(part.zoom > 1.005 for part in edit.parts)
        )

    def set_covered(self, covered: bool) -> None:
        """Something lies over the page. The plain video has a surface of its own that would hide it."""
        self._covered = covered
        self._sync_screen()

    def _sync_screen(self) -> None:
        self.canvas.set_tool(self._tool if self._tool in ("frame", "text") else "")
        if self.screen.currentWidget() is self.notice or self.video is None:
            return
        wanted = self.canvas if self._covered or self._needs_canvas() else self.video
        if self.screen.currentWidget() is not wanted:
            if wanted is self.canvas:
                self.canvas.set_image(frame_image(self.playback.last_picture()), self.desk.at)
            self.screen.setCurrentWidget(wanted)

    def _on_frame(self, frame: Any) -> None:
        if self.screen.currentWidget() is self.canvas:
            self.canvas.set_image(frame_image(frame), self.playback.shown_frame())

    def _save_picture(self) -> None:
        """What is on the screen as a picture: the frame of the recording, or as the edit shows it."""
        at = self.playback.shown_frame()
        if not self._needs_canvas():
            self.frame_requested.emit(at)
            return
        self.canvas.set_image(frame_image(self.playback.last_picture()), at)
        self.picture_requested.emit(self.canvas.still(), at)

    # ------------------------------------------------------------------ playing

    def is_playing(self) -> bool:
        return self.playback.is_playing()

    def position_seconds(self) -> float:
        return self.playback.position()

    def play(self) -> None:
        if self._clip is not None:
            self.next_offer.withdraw()
            self.playback.play()

    def pause(self) -> None:
        self.playback.pause()

    def toggle_play(self) -> None:
        if self.is_playing():
            self.pause()
        else:
            self.play()

    def skip(self, delta: float) -> None:
        """Back or forward in what is left of the clip."""
        self._on_seek(self.playback.position() + delta)

    def step(self, frames: int) -> None:
        self.next_offer.withdraw()
        self.playback.step(frames)

    def _on_seek(self, seconds: float) -> None:
        self.next_offer.withdraw()
        self.playback.seek(seconds)

    def _to_play(self, direction: int) -> None:
        """Jump to the next or the previous kill."""
        moment = nearest_moment(self._moments, self.desk.at + (1.0 if direction > 0 else 0.9), direction)
        if moment is not None:
            self._on_seek(max(0.0, moment.at - 1.0))

    def _on_moved(self, seconds: float) -> None:
        self.desk.at = seconds
        self.timeline.set_position(seconds, follow=self.is_playing())
        if self._fullscreen:
            self.seek_bar.set_position(seconds)
        if self.screen.currentWidget() is self.canvas and not self.is_playing():
            self.canvas.set_time(seconds)
        self._write_time()
        part = self.desk.part_index()
        if part != self._shown_part and not self.desk.is_held():
            self._shown_part = part
            self.timeline.choose_part(part)
            panel = self._panels.get(self._tool)
            if panel is not None:
                panel.follow()

    def _write_time(self) -> None:
        edit = self.desk.edit
        self.time_label.setText(f"{format_duration(int(edit.shown_until(self.desk.at)))} / {format_duration(edit.length())}")

    def _on_state(self) -> None:
        playing = self.is_playing()
        glyph = "pause" if playing else "replay" if self.playback.has_ended() else "play"
        self.btn_play.setIcon(icons.icon(glyph, PALETTE["text_primary"], 28))
        if self._fullscreen:
            self._show_controls()

    def _on_finished(self) -> None:
        if self._fullscreen:
            self._show_controls()
        watching = self._tool in ("", "session") or self._fullscreen
        if watching and self._next is not None and self.isVisible() and self.desk.edit.untouched():
            self.next_offer.offer(catalog.title_of(self._next), self._NEXT_IN, self.autoplay_next)

    def _on_failed(self, message: str) -> None:
        self._say(f"This clip can't be played here. {message}\n\nUnder Details you can open it in another player. Exporting may still work.")

    def _say(self, words: str) -> None:
        self.notice.setText(words)
        self.screen.setCurrentWidget(self.notice)

    def _on_loop(self, on: bool) -> None:
        self.playback.repeat = on
        self.btn_loop.setIcon(icons.icon("loop", PALETTE["bg_base" if on else "text_primary"], 22))
        self.btn_loop.setStyleSheet("background-color:#f4f5f7;" if on else "")
        self.btn_loop.setToolTip("Stop repeating (L)" if on else "Repeat (L)")
        self.btn_loop.setAccessibleName(self.btn_loop.toolTip())

    def _on_volume(self, value: int) -> None:
        self.playback.set_volume(value / 100)
        if value and self.playback.is_muted():
            self.playback.set_muted(False)
        self._sync_mute(value == 0)

    def _toggle_mute(self) -> None:
        self.playback.set_muted(not self.playback.is_muted())
        self._sync_mute(self.playback.is_muted())

    def _sync_mute(self, muted: bool) -> None:
        self.btn_mute.setIcon(icons.icon("mute" if muted else "volume", PALETTE["text_primary"], 22))
        self.btn_mute.setToolTip("Turn sound on (M)" if muted else "Turn sound off (M)")
        self.btn_mute.setAccessibleName(self.btn_mute.toolTip())

    def _sync_zoom(self) -> None:
        self.zoom_out.setEnabled(self.timeline.is_zoomed())
        self.zoom_in.setEnabled(self.timeline.can_zoom_in())

    # ------------------------------------------------------------------ pointer, keys and full screen

    def _on_click(self) -> None:
        if self._after_double_click:
            self._after_double_click = False  # the release that ends a double click
        else:
            self._click_timer.start(260 if not self.playback.is_open() or self._tool not in ("frame", "text") else 1)

    def _on_double_click(self) -> None:
        """Full screen, or, on a text, writing it."""
        self._click_timer.stop()
        self._after_double_click = True
        if self._tool == "text":
            self.text_panel.focus_words()
        elif self._tool != "frame":
            self.fullscreen_requested.emit(not self._fullscreen)

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:  # noqa: N802
        if watched is self.video:
            kind = event.type()
            if kind == QtCore.QEvent.Type.MouseMove and self._fullscreen:
                self._show_controls()
            elif kind == QtCore.QEvent.Type.MouseButtonDblClick:
                self._on_double_click()
                return True
            elif kind == QtCore.QEvent.Type.MouseButtonRelease:
                self._on_click()
        return super().eventFilter(watched, event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if self._fullscreen:
            self._show_controls()
        super().mouseMoveEvent(event)

    def set_fullscreen(self, on: bool) -> None:
        """The window went full screen (or back): only the picture stays, the controls come with the pointer."""
        self._fullscreen = on
        self.btn_fullscreen.setIcon(icons.icon("windowed" if on else "fullscreen", PALETTE["text_primary"], 22))
        self.btn_fullscreen.setToolTip("Leave full screen (F)" if on else "Full screen (F)")
        for widget in (self.under, self.rail):
            widget.setVisible(not on)
        self.panel_side.setVisible(not on and bool(self._tool))
        self.seek_bar.setVisible(on)
        self.seek_bar.set_position(self.desk.at)
        self._show_controls()

    def _show_controls(self) -> None:
        self.header.setVisible(True)
        self.controls.setVisible(True)
        self.unsetCursor()
        self._idle.stop()
        if self._fullscreen and self.is_playing():
            self._idle.start()

    def _hide_controls(self) -> None:
        if self._fullscreen and self.is_playing() and not self.controls.underMouse():
            self.header.setVisible(False)
            self.controls.setVisible(False)
            self.setCursor(Qt.CursorShape.BlankCursor)
        elif self._fullscreen:
            self._idle.start()

    def _install_shortcuts(self) -> None:
        desk = self.desk
        bindings = [
            ("Space", self._on_space),
            ("Left", lambda: self.skip(-5.0)),
            ("Right", lambda: self.skip(5.0)),
            ("Shift+Left", lambda: self.skip(-1.0)),
            ("Shift+Right", lambda: self.skip(1.0)),
            ("Ctrl+Left", lambda: self._to_play(-1)),
            ("Ctrl+Right", lambda: self._to_play(1)),
            (",", lambda: self.step(-1)),
            (".", lambda: self.step(1)),
            ("M", self._toggle_mute),
            ("F", lambda: self.fullscreen_requested.emit(not self._fullscreen)),
            ("N", lambda: self.neighbour_requested.emit(1)),
            ("P", lambda: self.neighbour_requested.emit(-1)),
            ("L", self.btn_loop.toggle),
            ("I", lambda: desk.change(lambda edit: edit.start_at(self._cut_at()))),
            ("O", lambda: desk.change(lambda edit: edit.end_at(self._cut_at()))),
            ("S", lambda: desk.change(lambda edit: edit.split(self._cut_at()))),
            ("Del", self._delete_key),
            ("T", self._new_text),
            ("Ctrl+Z", desk.undo),
            ("Ctrl+Shift+Z", desk.redo),
            ("Ctrl+Y", desk.redo),
            ("Ctrl+S", self._export_key),
        ]
        for key, callback in bindings:
            shortcut = QtGui.QShortcut(QtGui.QKeySequence(key), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(callback)

    def _cut_at(self) -> float:
        """A cut goes to the beginning of the visible frame."""
        return self.playback.shown_frame()

    def _on_space(self) -> None:
        focus = QtWidgets.QApplication.focusWidget()
        if isinstance(focus, QtWidgets.QAbstractButton) and self.isAncestorOf(focus):
            focus.click()
        else:
            self.toggle_play()

    def _delete_key(self) -> None:
        if self._tool == "text" and self.desk.caption() is not None:
            self.text_panel.delete_chosen()
        else:
            self.desk.change(lambda edit: edit.remove(self.desk.part_index()))

    def _new_text(self) -> None:
        if self._clip is not None and not self._fullscreen:
            self.open_tool("text")
            self.text_panel.add_here()

    def _export_key(self) -> None:
        if self._clip is None or self._fullscreen:
            return
        if self._tool == "export":
            self.export_panel.start()
        else:
            self.open_tool("export")

    def _on_export(self, output: Any) -> None:
        if self._clip is not None:
            self._store_edit()
            self.export_requested.emit(self.desk.edit.copy(), output)

    def hideEvent(self, event: QtGui.QHideEvent) -> None:  # noqa: N802
        self.pause()
        self.next_offer.withdraw()
        self._store_edit()
        super().hideEvent(event)

    # ------------------------------------------------------------------ clip loading

    def set_neighbours(
        self, previous: dict[str, Any] | None, following: dict[str, Any] | None, *, continues: bool = True
    ) -> None:
        """`continues`: the following clip belongs to the same session, so it may start by itself."""
        self._next = following if continues else None
        for button, clip, name in ((self.btn_previous, previous, "Previous"), (self.btn_next, following, "Next")):
            button.setEnabled(clip is not None)
            button.setToolTip(f"{name}: {catalog.title_of(clip)} ({name[0]})" if clip else f"No {name.lower()} clip")

    def set_session(self, session: list[dict[str, Any]], older: list[dict[str, Any]]) -> None:
        """The clips from the same evening as the open one, and earlier ones of the same game."""
        if self._clip is not None:
            self.session_panel.show_session(session, older, int(self._clip["id"]))

    def current_clip(self) -> dict[str, Any] | None:
        return self._clip

    def load_clip(self, clip: dict[str, Any], *, autoplay: bool = False) -> None:
        """Show `clip`. Loading the same clip again only refreshes its details, so playback is not interrupted."""
        same = self._clip is not None and int(self._clip["id"]) == int(clip["id"]) and self._loaded_path == str(clip["filepath"])
        if not same:
            self._store_edit()
        self._clip = dict(clip)
        self.title.setText(catalog.title_of(clip))
        self.subtitle.setText(catalog.sentence(clip))
        self.set_favorite(bool(clip.get("favorite")))
        self.details_panel.show_clip(clip, same=same)
        if same:
            if autoplay:
                self.play()
            return

        path = Path(str(clip["filepath"]))
        duration = float(clip.get("duration_sec") or 0.0)
        tracks = int(clip.get("audio_tracks") or 0)
        self.next_offer.withdraw()
        self._remember.stop()
        self._film_soon.stop()
        self._moments = catalog.moments(clip)
        self.export_panel.set_result("")
        self.sound_panel.set_tracks(tracks)
        self.cut_panel.set_moments(self._moments)
        self.cut_panel.set_looking(False)
        self._searched = ""
        for worker in self._workers:
            if isinstance(worker, _ActionWorker):
                worker.stopping.set()
        self.canvas.clear()
        edit = Edit.from_json(str(clip.get("edit") or ""), duration)
        self.timeline.load(edit, self._moments)
        self.seek_bar.load(edit, self._moments)
        self.playback.close()
        self.screen.setCurrentWidget(self.video or self.notice)
        self._loaded_path = ""
        self.desk.open(edit)
        self._remember.stop()  # that was no change
        if not path.is_file():
            self._say("This file is no longer on the disk. It may have been moved or deleted.")
            return
        self._loaded_path = str(clip["filepath"])
        if not self.playback.open(path, edit, fps=float(clip.get("fps") or 60.0), tracks=tracks, autoplay=autoplay):
            self._say("Watching clips here needs the package qt6-multimedia. Under Details you can open this one in another player.")
        self._film_soon.start()

    def _start_film(self) -> None:
        if self._clip is None or not self._loaded_path or self.desk.edit.duration <= 0:
            return
        for worker in self._workers:
            if isinstance(worker, _FilmWorker):
                worker.stopping.set()
        worker = _FilmWorker(self._loaded_path, self.desk.edit.duration, int(self._clip.get("audio_tracks") or 0), self)
        worker.strip.connect(self._on_strip)
        worker.waves.connect(self._on_waves)
        self._start_worker(worker)

    def _start_worker(self, worker: _FilmWorker | _ActionWorker) -> None:
        # Keep a reference until the thread has really finished: destroying a running QThread aborts Qt.
        worker.finished.connect(lambda done=worker: self._workers.remove(done) if done in self._workers else None)
        self._workers.append(worker)
        worker.start(QtCore.QThread.Priority.LowPriority)

    def _find_action(self) -> None:
        if not self._loaded_path or self.desk.edit.duration <= 0:
            return
        self.cut_panel.set_looking(True)
        self._searched = self.desk.edit.to_json()
        worker = _ActionWorker(self._loaded_path, self.desk.edit.duration, self)
        worker.found.connect(self._on_action)
        self._start_worker(worker)

    def _on_action(self, path: str, times: list[float]) -> None:
        if path == self._loaded_path:
            self.cut_panel.set_looking(False)
            if self._searched == self.desk.edit.to_json():  # never undo what was cut by hand in the meantime
                self.desk.change(lambda edit: edit.keep_only(times, before=4.0, after=2.5))

    def _on_strip(self, path: str, strip: str) -> None:
        if path == self._loaded_path:
            pixmap = QtGui.QPixmap(strip)
            self.timeline.set_film(None if pixmap.isNull() else pixmap)

    def _on_waves(self, path: str, waves: Any) -> None:
        if path == self._loaded_path:
            self.timeline.set_waves(waves)

    def shutdown(self) -> None:
        """Stop playback and wait for background work so the app can exit without aborting."""
        self.release_file()  # also keeps a waiting timer from starting anything new

    def unload(self) -> None:
        """Release the file and forget the clip."""
        self.release_file()
        self._clip = None
        self._next = None

    def release_file(self) -> None:
        """Let go of the open file without forgetting the clip (before renaming or deleting it)."""
        self.next_offer.withdraw()
        self._film_soon.stop()
        self._store_edit()
        self.playback.close()
        self._loaded_path = ""
        for worker in list(self._workers):
            worker.stopping.set()  # kills ffmpeg, so the thread ends promptly
        for worker in list(self._workers):
            worker.wait(15000)  # Windows neither renames nor deletes a file that is still being read

    def set_favorite(self, favorite: bool) -> None:
        self.favorite_button.setIcon(icons.icon("star_filled" if favorite else "star", PALETTE["text_primary"], 22))
        self.favorite_button.setToolTip("Remove from favorites" if favorite else "Add to favorites")
        self.favorite_button.setAccessibleName(self.favorite_button.toolTip())

    # ------------------------------------------------------------------ what the window reports about an export

    def set_exporting(self, busy: bool) -> None:
        self.export_panel.set_busy(busy)

    def set_export_progress(self, share: float) -> None:
        self.export_panel.set_progress(share)

    def show_export(self, clip_id: int, path: str) -> None:
        """The file is there. It is only announced on the page of the clip it was made from."""
        if self._clip is not None and int(self._clip["id"]) == clip_id:
            self.export_panel.set_result(path)
