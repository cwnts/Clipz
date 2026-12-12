"""Editor page: built-in video player, timeline trimming and clip tools."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from PyQt6 import QtCore, QtGui, QtWidgets

from ..theme import PALETTE
from . import icons
from .status import format_ago, format_bytes, format_duration
from .timeline import TimelineSlider
from .widgets import ElidedLabel, EmptyState, SegmentBar, repolish

try:  # The player is optional: without Qt multimedia the editor still edits and falls back to your system player.
    from PyQt6.QtMultimedia import QAudioOutput, QMediaMetaData, QMediaPlayer
    from PyQt6.QtMultimediaWidgets import QVideoWidget

    HAS_MULTIMEDIA = True
except ImportError:  # pragma: no cover - depends on the installed Qt modules
    HAS_MULTIMEDIA = False

Qt = QtCore.Qt


def fmt_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    minutes, secs = divmod(seconds, 60)
    return f"{int(minutes)}:{secs:04.1f}"


def _caption(text: str) -> QtWidgets.QLabel:
    label = QtWidgets.QLabel(text)
    label.setObjectName("cardCaption")
    return label


def _icon_button(name: str, tooltip: str, size: int = 38, icon_size: int = 18) -> QtWidgets.QPushButton:
    button = QtWidgets.QPushButton()
    button.setIcon(icons.icon(name, "#e4e4ea", icon_size))
    button.setIconSize(QtCore.QSize(icon_size, icon_size))
    button.setToolTip(tooltip)
    button.setFixedSize(size, size)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


class _StripWorker(QtCore.QThread):
    done = QtCore.pyqtSignal(str, str)  # clip path, strip image path ("" on failure)

    def __init__(self, path: str, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._path = path
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        from ..tools import generate_timeline_strip

        try:
            strip = generate_timeline_strip(Path(self._path), cancel=self._cancel)
        except Exception:  # noqa: BLE001 (a missing preview strip must never break the editor)
            strip = None
        self.done.emit(self._path, str(strip) if strip else "")


class EditorPage(QtWidgets.QWidget):
    back_requested = QtCore.pyqtSignal()
    clip_chosen = QtCore.pyqtSignal(int)
    external_play_requested = QtCore.pyqtSignal()
    favorite_requested = QtCore.pyqtSignal()
    folder_requested = QtCore.pyqtSignal()
    delete_requested = QtCore.pyqtSignal()
    trim_requested = QtCore.pyqtSignal(float, float, bool)
    cut_requested = QtCore.pyqtSignal(float, float)
    compress_requested = QtCore.pyqtSignal(int)
    gif_requested = QtCore.pyqtSignal(float, float, int, int)
    frame_requested = QtCore.pyqtSignal(float)
    audio_requested = QtCore.pyqtSignal(str)
    tags_requested = QtCore.pyqtSignal(str)
    rename_requested = QtCore.pyqtSignal(str)
    open_export_requested = QtCore.pyqtSignal(str)
    export_folder_requested = QtCore.pyqtSignal(str)

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._clip: dict[str, Any] | None = None
        self._loaded_path = ""
        self._export_path = ""
        self._fps = 30.0
        self._player: Any = None
        self._audio: Any = None
        self._stop_at: float | None = None
        self._strip_workers: list[_StripWorker] = []
        self._updating = False
        self._after_double_click = False
        self._click_timer = QtCore.QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.timeout.connect(self.toggle_play)

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self._stack = QtWidgets.QStackedWidget()
        root.addWidget(self._stack)

        empty_host = QtWidgets.QWidget()
        empty_layout = QtWidgets.QVBoxLayout(empty_host)
        empty_layout.setContentsMargins(34, 28, 34, 34)
        empty = EmptyState("film", "No clip open", "Pick a clip in the Library to watch it here and edit it.")
        go = QtWidgets.QPushButton("  Open the Library")
        go.setProperty("primary", "true")
        go.setIcon(icons.icon("library", "#ffffff", 16))
        go.clicked.connect(self.back_requested)
        empty.add_button(go)
        empty_layout.addStretch()
        empty_layout.addWidget(empty)
        empty_layout.addStretch()
        self._stack.addWidget(empty_host)
        self._stack.addWidget(self._build_editor())
        self._install_shortcuts()

    # ------------------------------------------------------------------ construction

    def _build_editor(self) -> QtWidgets.QWidget:
        host = QtWidgets.QWidget()
        outer = QtWidgets.QHBoxLayout(host)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        left = QtWidgets.QWidget()
        column = QtWidgets.QVBoxLayout(left)
        column.setContentsMargins(34, 26, 24, 22)
        column.setSpacing(12)

        head = QtWidgets.QHBoxLayout()
        head.setSpacing(12)
        back = QtWidgets.QPushButton("  Library")
        back.setProperty("ghost", "true")
        back.setIcon(icons.icon("library", "#a3a3b0", 16))
        back.setIconSize(QtCore.QSize(16, 16))
        back.setToolTip("Back to the library (Esc)")
        back.clicked.connect(self.back_requested)
        titles = QtWidgets.QVBoxLayout()
        titles.setSpacing(1)
        self.title = ElidedLabel("")
        self.title.setObjectName("pageTitle")
        self.title.setStyleSheet("font-size: 20px;")
        self.title.setFixedHeight(30)
        self.subtitle = QtWidgets.QLabel("")
        self.subtitle.setObjectName("pageSubtitle")
        titles.addWidget(self.title)
        titles.addWidget(self.subtitle)
        self.chooser = QtWidgets.QComboBox()
        self.chooser.setMinimumWidth(240)
        self.chooser.setMaximumWidth(340)
        self.chooser.setToolTip("Switch to another clip")
        self.chooser.activated.connect(self._on_chooser)
        head.addWidget(back)
        head.addLayout(titles, 1)
        head.addWidget(self.chooser)
        column.addLayout(head)

        self.video_frame = QtWidgets.QFrame()
        self.video_frame.setObjectName("videoFrame")
        video_layout = QtWidgets.QVBoxLayout(self.video_frame)
        video_layout.setContentsMargins(2, 2, 2, 2)
        self.video_stack = QtWidgets.QStackedWidget()
        video_layout.addWidget(self.video_stack)
        self.video: Any = None
        if HAS_MULTIMEDIA:
            self.video = QVideoWidget()
            self.video.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
            self.video.setMinimumHeight(260)
            self.video.installEventFilter(self)
            self.video_stack.addWidget(self.video)
        self.notice = QtWidgets.QLabel("")
        self.notice.setObjectName("mutedText")
        self.notice.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.notice.setWordWrap(True)
        self.video_stack.addWidget(self.notice)
        column.addWidget(self.video_frame, 1)

        self.timeline = TimelineSlider()
        self.timeline.seek_requested.connect(self._on_seek)
        self.timeline.range_changed.connect(self._on_timeline_range)
        column.addWidget(self.timeline)
        column.addLayout(self._build_transport())
        column.addLayout(self._build_marks())
        outer.addWidget(left, 1)

        panel = QtWidgets.QFrame()
        panel.setObjectName("inspector")
        panel.setFixedWidth(372)
        panel_outer = QtWidgets.QVBoxLayout(panel)
        panel_outer.setContentsMargins(0, 0, 0, 0)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        panel_host = QtWidgets.QWidget()
        body = QtWidgets.QVBoxLayout(panel_host)
        body.setContentsMargins(20, 24, 20, 20)
        body.setSpacing(14)
        scroll.setWidget(panel_host)
        panel_outer.addWidget(scroll)
        self._build_panel(body)
        outer.addWidget(panel)
        return host

    def _build_transport(self) -> QtWidgets.QHBoxLayout:
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(8)
        self.btn_back_frame = _icon_button("step_back", "Previous frame (,)")
        self.btn_play = _icon_button("play", "Play / pause (Space)", 44, 20)
        self.btn_play.setProperty("primary", "true")
        self.btn_fwd_frame = _icon_button("step_forward", "Next frame (.)")
        self.btn_back_frame.clicked.connect(lambda: self._step_frame(-1))
        self.btn_fwd_frame.clicked.connect(lambda: self._step_frame(1))
        self.btn_play.clicked.connect(self.toggle_play)
        self.time_label = QtWidgets.QLabel("0:00.0 / 0:00.0")
        self.time_label.setObjectName("settingTitle")
        self.time_label.setMinimumWidth(128)
        row.addWidget(self.btn_back_frame)
        row.addWidget(self.btn_play)
        row.addWidget(self.btn_fwd_frame)
        row.addSpacing(6)
        row.addWidget(self.time_label)
        row.addStretch()

        self.audio_combo = QtWidgets.QComboBox()
        self.audio_combo.setToolTip("Audio track")
        self.audio_combo.setMinimumWidth(120)
        self.audio_combo.activated.connect(self._on_audio_track)
        self.audio_combo.setVisible(False)
        self.speed_combo = QtWidgets.QComboBox()
        for label, value in (("0.25×", 0.25), ("0.5×", 0.5), ("1×", 1.0), ("1.5×", 1.5), ("2×", 2.0)):
            self.speed_combo.addItem(label, value)
        self.speed_combo.setCurrentIndex(2)
        self.speed_combo.setToolTip("Playback speed")
        self.speed_combo.activated.connect(self._on_speed)
        self.btn_mute = _icon_button("volume", "Mute", 34, 17)
        self.btn_mute.clicked.connect(self._toggle_mute)
        self.volume = QtWidgets.QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(80)
        self.volume.setFixedWidth(90)
        self.volume.valueChanged.connect(self._on_volume)
        row.addWidget(self.audio_combo)
        row.addWidget(self.speed_combo)
        row.addWidget(self.btn_mute)
        row.addWidget(self.volume)
        return row

    def _build_marks(self) -> QtWidgets.QHBoxLayout:
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(8)
        self.btn_set_start = QtWidgets.QPushButton("Set start")
        self.btn_set_start.setToolTip("Start the selection at the playhead (I)")
        self.btn_set_start.clicked.connect(self.mark_start)
        self.spin_start = QtWidgets.QDoubleSpinBox()
        self.spin_end = QtWidgets.QDoubleSpinBox()
        for spin in (self.spin_start, self.spin_end):
            spin.setRange(0.0, 86400.0)
            spin.setDecimals(2)
            spin.setSingleStep(0.1)
            spin.setSuffix(" s")
            spin.setMinimumWidth(96)
            spin.setKeyboardTracking(False)
            spin.valueChanged.connect(self._on_spins)
        self.btn_set_end = QtWidgets.QPushButton("Set end")
        self.btn_set_end.setToolTip("End the selection at the playhead (O)")
        self.btn_set_end.clicked.connect(self.mark_end)
        self.sel_label = QtWidgets.QLabel("")
        self.sel_label.setObjectName("mutedText")
        self.btn_play_sel = QtWidgets.QPushButton("  Play selection")
        self.btn_play_sel.setIcon(icons.icon("play", "#e4e4ea", 14))
        self.btn_play_sel.setIconSize(QtCore.QSize(14, 14))
        self.btn_play_sel.clicked.connect(self.play_selection)
        self.loop_box = QtWidgets.QCheckBox("Loop")
        self.loop_box.setToolTip("Keep repeating the selection (L)")
        for widget in (
            self.btn_set_start, self.spin_start, self.btn_set_end, self.spin_end, self.sel_label,
        ):
            row.addWidget(widget)
        row.addStretch()
        row.addWidget(self.loop_box)
        row.addWidget(self.btn_play_sel)
        return row

    def _build_panel(self, body: QtWidgets.QVBoxLayout) -> None:
        body.addWidget(_caption("CLIP"))
        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(10)
        self._meta: dict[str, QtWidgets.QLabel] = {}
        for index, name in enumerate(("Duration", "Resolution", "Size", "Frame rate", "Audio", "Saved")):
            cell = QtWidgets.QVBoxLayout()
            cell.setSpacing(1)
            cell.addWidget(_caption(name.upper()))
            value = QtWidgets.QLabel("—")
            value.setObjectName("settingTitle")
            cell.addWidget(value)
            grid.addLayout(cell, index // 2, index % 2)
            self._meta[name] = value
        body.addLayout(grid)

        actions = QtWidgets.QHBoxLayout()
        actions.setSpacing(8)
        self.favorite_button = QtWidgets.QPushButton("  Favorite")
        self.favorite_button.setIcon(icons.icon("star", "#a3a3b0", 16))
        self.favorite_button.setIconSize(QtCore.QSize(16, 16))
        self.favorite_button.clicked.connect(self.favorite_requested)
        folder = QtWidgets.QPushButton("  Folder")
        folder.setIcon(icons.icon("folder", "#a3a3b0", 16))
        folder.setIconSize(QtCore.QSize(16, 16))
        folder.setToolTip("Show in the file manager")
        folder.clicked.connect(self.folder_requested)
        self.external_button = QtWidgets.QPushButton("External")
        self.external_button.setToolTip("Open in your system video player")
        self.external_button.clicked.connect(self.external_play_requested)
        actions.addWidget(self.favorite_button, 1)
        actions.addWidget(folder, 1)
        actions.addWidget(self.external_button)
        body.addLayout(actions)

        self.tabs = SegmentBar(["Trim", "Export", "Audio", "Details"])
        body.addWidget(self.tabs)
        self.busy = QtWidgets.QProgressBar()
        self.busy.setRange(0, 0)
        self.busy.setTextVisible(False)
        self.busy.setVisible(False)
        body.addWidget(self.busy)
        self.pages = QtWidgets.QStackedWidget()
        for page in (self._trim_tab(), self._export_tab(), self._audio_tab(), self._details_tab()):
            self.pages.addWidget(page)
        self.tabs.changed.connect(self.pages.setCurrentIndex)
        body.addWidget(self.pages)
        self._tool_buttons: list[QtWidgets.QPushButton] = self.pages.findChildren(QtWidgets.QPushButton)

        self.export_row = QtWidgets.QFrame()
        self.export_row.setObjectName("toolPanel")
        export_layout = QtWidgets.QVBoxLayout(self.export_row)
        export_layout.setContentsMargins(14, 12, 14, 12)
        export_layout.setSpacing(8)
        export_layout.addWidget(_caption("LAST EXPORT"))
        self.export_label = ElidedLabel("")
        self.export_label.setObjectName("settingTitle")
        self.export_label.setFixedHeight(20)
        export_layout.addWidget(self.export_label)
        buttons = QtWidgets.QHBoxLayout()
        buttons.setSpacing(8)
        open_button = QtWidgets.QPushButton("Open")
        open_button.clicked.connect(lambda: self.open_export_requested.emit(self._export_path))
        show_button = QtWidgets.QPushButton("Show in folder")
        show_button.clicked.connect(lambda: self.export_folder_requested.emit(self._export_path))
        buttons.addWidget(open_button, 1)
        buttons.addWidget(show_button, 1)
        export_layout.addLayout(buttons)
        self.export_row.setVisible(False)
        body.addWidget(self.export_row)
        body.addStretch()

    @staticmethod
    def _panel() -> tuple[QtWidgets.QFrame, QtWidgets.QVBoxLayout]:
        frame = QtWidgets.QFrame()
        frame.setObjectName("toolPanel")
        layout = QtWidgets.QVBoxLayout(frame)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)
        return frame, layout

    @staticmethod
    def _hint(text: str) -> QtWidgets.QLabel:
        label = QtWidgets.QLabel(text)
        label.setObjectName("settingHint")
        label.setWordWrap(True)
        return label

    def _trim_tab(self) -> QtWidgets.QWidget:
        frame, layout = self._panel()
        layout.addWidget(_caption("USE THE SELECTION ON THE TIMELINE"))
        fast = QtWidgets.QPushButton("  Keep selection · fast")
        fast.setIcon(icons.icon("scissors", "#e4e4ea", 16))
        fast.setToolTip("Instant and lossless. The cut snaps to the nearest keyframe.")
        fast.clicked.connect(lambda: self.trim_requested.emit(*self.timeline.selection(), False))
        exact = QtWidgets.QPushButton("  Keep selection · frame-exact")
        exact.setIcon(icons.icon("scissors", "#e4e4ea", 16))
        exact.setToolTip("Re-encodes for a frame-accurate cut. Slower.")
        exact.clicked.connect(lambda: self.trim_requested.emit(*self.timeline.selection(), True))
        cut = QtWidgets.QPushButton("  Cut out selection")
        cut.setIcon(icons.icon("trash", "#e4e4ea", 16))
        cut.setToolTip("Remove the selected part and join what is left")
        cut.clicked.connect(lambda: self.cut_requested.emit(*self.timeline.selection()))
        for button in (fast, exact, cut):
            button.setIconSize(QtCore.QSize(16, 16))
            layout.addWidget(button)
        layout.addWidget(
            self._hint("Every action saves a new clip next to the original, so nothing is ever overwritten.")
        )
        return frame

    def _export_tab(self) -> QtWidgets.QWidget:
        frame, layout = self._panel()
        layout.addWidget(_caption("SHRINK FOR DISCORD & CHAT"))
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(8)
        for megabytes in (10, 25, 50):
            button = QtWidgets.QPushButton(f"{megabytes} MB")
            button.clicked.connect(lambda _c=False, mb=megabytes: self.compress_requested.emit(mb))
            row.addWidget(button, 1)
        layout.addLayout(row)
        layout.addWidget(_caption("ANIMATED GIF · FROM THE SELECTION"))
        options = QtWidgets.QHBoxLayout()
        options.setSpacing(8)
        self.gif_fps = QtWidgets.QComboBox()
        for fps in (10, 15, 20, 24):
            self.gif_fps.addItem(f"{fps} fps", fps)
        self.gif_fps.setCurrentIndex(1)
        self.gif_width = QtWidgets.QComboBox()
        for width in (480, 640, 800, 1280):
            self.gif_width.addItem(f"{width} px wide", width)
        self.gif_width.setCurrentIndex(1)
        options.addWidget(self.gif_fps, 1)
        options.addWidget(self.gif_width, 1)
        layout.addLayout(options)
        gif = QtWidgets.QPushButton("Export GIF")
        gif.clicked.connect(
            lambda: self.gif_requested.emit(
                *self.timeline.selection(), int(self.gif_fps.currentData()), int(self.gif_width.currentData())
            )
        )
        layout.addWidget(gif)
        layout.addWidget(self._hint("GIFs are capped at 30 seconds. Select a shorter part for a smaller file."))
        layout.addWidget(_caption("STILL IMAGE"))
        frame_button = QtWidgets.QPushButton("  Save current frame (PNG)")
        frame_button.setIcon(icons.icon("camera", "#e4e4ea", 16))
        frame_button.setIconSize(QtCore.QSize(16, 16))
        frame_button.clicked.connect(lambda: self.frame_requested.emit(self.position_seconds()))
        layout.addWidget(frame_button)
        return frame

    def _audio_tab(self) -> QtWidgets.QWidget:
        frame, layout = self._panel()
        layout.addWidget(_caption("AUDIO TRACKS"))
        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        for index, (label, mode) in enumerate(
            (("Mute mic", "mute-mic"), ("Mix tracks", "mix"), ("Mute all", "mute-all"), ("Extract MP3", "extract-mp3"))
        ):
            button = QtWidgets.QPushButton(label)
            button.clicked.connect(lambda _c=False, m=mode: self.audio_requested.emit(m))
            grid.addWidget(button, index // 2, index % 2)
        layout.addLayout(grid)
        layout.addWidget(
            self._hint(
                "Clips record game audio and your microphone as separate tracks. Pick a track in the player bar "
                "to listen to each one on its own."
            )
        )
        return frame

    def _details_tab(self) -> QtWidgets.QWidget:
        frame, layout = self._panel()
        layout.addWidget(_caption("FILE NAME"))
        name_row = QtWidgets.QHBoxLayout()
        name_row.setSpacing(8)
        self.name_input = QtWidgets.QLineEdit()
        rename = QtWidgets.QPushButton("Rename")
        rename.clicked.connect(lambda: self.rename_requested.emit(self.name_input.text().strip()))
        self.name_input.returnPressed.connect(rename.click)
        name_row.addWidget(self.name_input, 1)
        name_row.addWidget(rename)
        layout.addLayout(name_row)
        layout.addWidget(_caption("TAGS"))
        tag_row = QtWidgets.QHBoxLayout()
        tag_row.setSpacing(8)
        self.tags_input = QtWidgets.QLineEdit()
        self.tags_input.setPlaceholderText("clutch, funny, ace…")
        save = QtWidgets.QPushButton("Save")
        save.clicked.connect(lambda: self.tags_requested.emit(self.tags_input.text().strip()))
        self.tags_input.returnPressed.connect(save.click)
        tag_row.addWidget(self.tags_input, 1)
        tag_row.addWidget(save)
        layout.addLayout(tag_row)
        layout.addWidget(_caption("LOCATION"))
        self.path_label = QtWidgets.QLabel("")
        self.path_label.setObjectName("settingHint")
        self.path_label.setWordWrap(True)
        self.path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.path_label)
        delete = QtWidgets.QPushButton("  Delete clip")
        delete.setProperty("danger", "true")
        delete.setIcon(icons.icon("trash", PALETTE["accent_text"], 16))
        delete.setIconSize(QtCore.QSize(16, 16))
        delete.clicked.connect(self.delete_requested)
        layout.addWidget(delete)
        return frame

    def _install_shortcuts(self) -> None:
        context = Qt.ShortcutContext.WidgetWithChildrenShortcut
        bindings = [
            ("Space", self.toggle_play),
            ("Left", lambda: self.skip(-1.0)),
            ("Right", lambda: self.skip(1.0)),
            ("Shift+Left", lambda: self.skip(-5.0)),
            ("Shift+Right", lambda: self.skip(5.0)),
            (",", lambda: self._step_frame(-1)),
            (".", lambda: self._step_frame(1)),
            ("I", self.mark_start),
            ("O", self.mark_end),
            ("L", lambda: self.loop_box.toggle()),
        ]
        for key, callback in bindings:
            shortcut = QtGui.QShortcut(QtGui.QKeySequence(key), self)
            shortcut.setContext(context)
            shortcut.activated.connect(callback)

    # ------------------------------------------------------------------ player plumbing

    def _ensure_player(self) -> bool:
        if not HAS_MULTIMEDIA:
            return False
        if self._player is None:
            self._player = QMediaPlayer(self)
            self._audio = QAudioOutput(self)
            self._audio.setVolume(self.volume.value() / 100.0)
            self._player.setAudioOutput(self._audio)
            self._player.setVideoOutput(self.video)
            self._player.positionChanged.connect(self._on_position)
            self._player.durationChanged.connect(self._on_duration)
            self._player.playbackStateChanged.connect(self._on_state)
            self._player.tracksChanged.connect(self._on_tracks)
            self._player.errorOccurred.connect(self._on_error)
            self._player.mediaStatusChanged.connect(self._on_media_status)
        return True

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:  # noqa: N802
        if watched is self.video and event.type() == QtCore.QEvent.Type.MouseButtonDblClick:
            self._click_timer.stop()  # a double click means fullscreen, not play/pause
            self._after_double_click = True
            self.video.setFullScreen(not self.video.isFullScreen())
            return True
        if watched is self.video and event.type() == QtCore.QEvent.Type.MouseButtonRelease:
            if self._after_double_click:
                self._after_double_click = False  # the release that ends a double click
            else:
                self._click_timer.start(260)
        return super().eventFilter(watched, event)

    def hideEvent(self, event: QtGui.QHideEvent) -> None:  # noqa: N802
        self.pause()
        super().hideEvent(event)

    def is_playing(self) -> bool:
        return bool(self._player is not None and self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState)

    def pause(self) -> None:
        if self._player is not None:
            self._player.pause()

    def play(self) -> None:
        if self._ensure_player() and self._clip is not None:
            self._player.play()

    def toggle_play(self) -> None:
        if self._clip is None:
            return
        if self.is_playing():
            self.pause()
        else:
            if self._player is not None and self._stop_at is None and self.timeline.duration() > 0:
                end = self.timeline.selection()[1]
                if self.position_seconds() >= self.timeline.duration() - 0.05 or (
                    self.loop_box.isChecked() and self.position_seconds() >= end - 0.05
                ):
                    self._seek(self.timeline.selection()[0] if self.loop_box.isChecked() else 0.0)
            self.play()

    def position_seconds(self) -> float:
        return self._player.position() / 1000.0 if self._player is not None else 0.0

    def _seek(self, seconds: float) -> None:
        seconds = max(0.0, min(seconds, self.timeline.duration()))
        if self._player is not None:
            self._player.setPosition(int(seconds * 1000))
        self.timeline.set_position(seconds)
        self._update_time(seconds)

    def skip(self, delta: float) -> None:
        self._stop_at = None
        self._seek(self.position_seconds() + delta)

    def _step_frame(self, direction: int) -> None:
        self.pause()
        self._stop_at = None
        self._seek(self.position_seconds() + direction / max(1.0, self._fps))

    def play_selection(self) -> None:
        start, end = self.timeline.selection()
        self._seek(start)
        self._stop_at = end
        self.play()

    def _on_seek(self, seconds: float) -> None:
        self._stop_at = None
        self._seek(seconds)

    def _on_position(self, milliseconds: int) -> None:
        seconds = milliseconds / 1000.0
        self.timeline.set_position(seconds)
        self._update_time(seconds)
        start, end = self.timeline.selection()
        if self._stop_at is not None and seconds >= self._stop_at - 0.02:
            if self.loop_box.isChecked():
                self._seek(start)
            else:
                self._stop_at = None
                self.pause()
        elif self.loop_box.isChecked() and self.is_playing() and 0 < end - start < self.timeline.duration() - 0.05:
            if seconds >= end - 0.02:
                self._seek(start)

    def _on_duration(self, milliseconds: int) -> None:
        seconds = milliseconds / 1000.0
        if seconds > 0 and abs(seconds - self.timeline.duration()) > 0.5:
            start, end = self.timeline.selection()
            whole = end >= self.timeline.duration() - 0.05
            self.timeline.set_duration(seconds)
            self.timeline.set_range(start, seconds if whole else end)
            self._sync_spins()
        self._update_time(self.position_seconds())

    def _on_media_status(self, status: Any) -> None:
        # Looping over the whole clip: the player reaches the end of the media instead of a position check.
        if status == QMediaPlayer.MediaStatus.EndOfMedia and self.loop_box.isChecked():
            self._seek(self.timeline.selection()[0])
            self.play()

    def _on_state(self, _state: Any) -> None:
        playing = self.is_playing()
        self.btn_play.setIcon(icons.icon("pause" if playing else "play", "#ffffff", 20))

    def _on_tracks(self) -> None:
        if self._player is None:
            return
        tracks = self._player.audioTracks()
        self.audio_combo.blockSignals(True)
        self.audio_combo.clear()
        names = ["Game audio", "Microphone"]
        for index, track in enumerate(tracks):
            title = ""
            try:
                title = str(track.stringValue(QMediaMetaData.Key.Title) or "")
            except Exception:  # noqa: BLE001
                title = ""
            self.audio_combo.addItem(title or (names[index] if index < len(names) else f"Track {index + 1}"))
        active = self._player.activeAudioTrack()
        if 0 <= active < self.audio_combo.count():
            self.audio_combo.setCurrentIndex(active)
        self.audio_combo.blockSignals(False)
        self.audio_combo.setVisible(len(tracks) > 1)

    def _on_audio_track(self, index: int) -> None:
        if self._player is not None:
            self._player.setActiveAudioTrack(index)

    def _on_speed(self, index: int) -> None:
        if self._player is not None:
            self._player.setPlaybackRate(float(self.speed_combo.itemData(index)))

    def _on_volume(self, value: int) -> None:
        if self._audio is not None:
            self._audio.setVolume(value / 100.0)
            self._audio.setMuted(value == 0)
        self.btn_mute.setIcon(icons.icon("mute" if value == 0 else "volume", "#e4e4ea", 17))

    def _toggle_mute(self) -> None:
        if self._audio is None:
            return
        muted = not self._audio.isMuted()
        self._audio.setMuted(muted)
        self.btn_mute.setIcon(icons.icon("mute" if muted else "volume", "#e4e4ea", 17))

    def _on_error(self, _error: Any, message: str) -> None:
        self.notice.setText(
            f"The built-in player can't play this clip.\n{message}\n\nUse External to open it in your system player. "
            "Trimming and exporting still work."
        )
        self.video_stack.setCurrentWidget(self.notice)

    def _update_time(self, seconds: float) -> None:
        self.time_label.setText(f"{fmt_time(seconds)} / {fmt_time(self.timeline.duration())}")

    # ------------------------------------------------------------------ selection

    def mark_start(self) -> None:
        start, end = self.timeline.selection()
        position = self.position_seconds()
        self.timeline.set_range(min(position, end - 0.3), end)
        self._sync_spins()

    def mark_end(self) -> None:
        start, end = self.timeline.selection()
        position = self.position_seconds()
        self.timeline.set_range(start, max(position, start + 0.3))
        self._sync_spins()

    def _on_timeline_range(self, _start: float, _end: float) -> None:
        self._sync_spins()

    def _on_spins(self, _value: float) -> None:
        if self._updating:
            return
        start, end = self.spin_start.value(), self.spin_end.value()
        if end < start + 0.3:
            end = min(self.timeline.duration(), start + 0.3)
            start = min(start, end - 0.3)
        self.timeline.set_range(start, end)
        self._sync_spins()

    def _sync_spins(self) -> None:
        start, end = self.timeline.selection()
        self._updating = True
        try:
            for spin in (self.spin_start, self.spin_end):
                spin.setMaximum(max(0.5, self.timeline.duration()))
            self.spin_start.setValue(start)
            self.spin_end.setValue(end)
        finally:
            self._updating = False
        self.sel_label.setText(f"Selection {fmt_time(end - start)}")
        if self._stop_at is not None:
            self._stop_at = end  # "Play selection" follows the edited end point

    # ------------------------------------------------------------------ clip loading

    def set_clip_choices(self, choices: list[tuple[int, str]], current: int | None) -> None:
        self.chooser.blockSignals(True)
        self.chooser.clear()
        for clip_id, label in choices:
            self.chooser.addItem(label, clip_id)
        index = self.chooser.findData(current) if current is not None else -1
        if index >= 0:
            self.chooser.setCurrentIndex(index)
        self.chooser.blockSignals(False)

    def _on_chooser(self, index: int) -> None:
        clip_id = self.chooser.itemData(index)
        if clip_id is not None:
            self.clip_chosen.emit(int(clip_id))

    def current_clip(self) -> dict[str, Any] | None:
        return self._clip

    def load_clip(self, clip: dict[str, Any], *, autoplay: bool = False) -> None:
        """Show `clip`. Reloading the same clip only refreshes its details so playback is not interrupted."""
        same = self._clip is not None and int(self._clip["id"]) == int(clip["id"]) and self._loaded_path == str(clip["filepath"])
        self._clip = clip
        self._stack.setCurrentIndex(1)
        path = Path(str(clip["filepath"]))
        duration = float(clip.get("duration_sec") or 0.0)
        self._fps = float(clip.get("fps") or 30.0) or 30.0

        self.title.setText(str(clip.get("filename", "")))
        self.title.setToolTip(str(clip.get("filename", "")))
        self.subtitle.setText(f"{clip.get('game', '')}  ·  {clip.get('trigger_type', '')}")
        width, height = int(clip.get("width") or 0), int(clip.get("height") or 0)
        self._meta["Duration"].setText(format_duration(duration))
        self._meta["Resolution"].setText(f"{width}×{height}" if width and height else "—")
        self._meta["Size"].setText(format_bytes(int(clip.get("size_bytes") or 0)))
        self._meta["Frame rate"].setText(f"{self._fps:g} fps" if clip.get("fps") else "—")
        tracks = int(clip.get("audio_tracks") or 0)
        self._meta["Audio"].setText(f"{tracks} track{'s' if tracks != 1 else ''}" if tracks else "—")
        created = float(clip.get("created_at") or 0.0)
        self._meta["Saved"].setText(format_ago(created) if created else "—")
        self.set_favorite(bool(clip.get("favorite")))
        self.path_label.setText(str(path))
        if not same:
            self.tags_input.setText(str(clip.get("tags") or ""))
            self.name_input.setText(path.stem)
        if same:
            if autoplay:
                self.play()
            return

        self._stop_at = None
        self.timeline.set_duration(duration)
        self.timeline.set_range(0.0, duration)
        self.timeline.set_position(0.0)
        self.timeline.set_strip(None)
        self._sync_spins()
        self._update_time(0.0)
        self.audio_combo.setVisible(False)

        if not path.is_file():
            self.notice.setText("This file is no longer on disk. It may have been moved or deleted.")
            self.video_stack.setCurrentWidget(self.notice)
            if self._player is not None:  # never keep playing the previous clip under this one
                self._player.stop()
                self._player.setSource(QtCore.QUrl())
            self._loaded_path = ""
            return
        self._loaded_path = str(clip["filepath"])
        if self._ensure_player():
            self.video_stack.setCurrentWidget(self.video)
            self._player.setSource(QtCore.QUrl.fromLocalFile(str(path)))
            self._player.setPlaybackRate(float(self.speed_combo.currentData()))
            if autoplay:
                self._player.play()
            else:
                self._player.pause()
        else:
            self.notice.setText("The built-in player needs qt6-multimedia. Use External to watch this clip.")
            self.video_stack.setCurrentWidget(self.notice)
        self._start_strip(str(path))

    def _start_strip(self, path: str) -> None:
        worker = _StripWorker(path, self)
        worker.done.connect(self._on_strip)
        # Keep a reference until the thread has really finished: destroying a running QThread aborts Qt.
        worker.finished.connect(lambda w=worker: self._strip_workers.remove(w) if w in self._strip_workers else None)
        self._strip_workers.append(worker)
        worker.start()

    def _on_strip(self, path: str, strip: str) -> None:
        if not strip or self._clip is None or str(self._clip["filepath"]) != path:
            return
        pixmap = QtGui.QPixmap(strip)
        self.timeline.set_strip(pixmap if not pixmap.isNull() else None)

    def shutdown(self) -> None:
        """Stop playback and wait for background work so the app can exit without aborting."""
        if self._player is not None:
            self._player.stop()
            self._player.setSource(QtCore.QUrl())
        for worker in list(self._strip_workers):
            worker.cancel()  # kills ffmpeg, so the thread ends promptly
            worker.wait(15000)

    def unload(self) -> None:
        """Release the file (needed before renaming or deleting it) and show the empty state."""
        if self._player is not None:
            self._player.stop()
            self._player.setSource(QtCore.QUrl())
        self._clip = None
        self._loaded_path = ""
        self._stack.setCurrentIndex(0)

    def release_file(self) -> None:
        """Let go of the open file without forgetting the clip (for rename)."""
        if self._player is not None:
            self._player.stop()
            self._player.setSource(QtCore.QUrl())
        self._loaded_path = ""

    def set_favorite(self, favorite: bool) -> None:
        self.favorite_button.setText("  Favorited" if favorite else "  Favorite")
        self.favorite_button.setIcon(
            icons.icon("star_filled" if favorite else "star", PALETTE["warning"] if favorite else "#a3a3b0", 16)
        )

    def set_busy(self, busy: bool) -> None:
        self.busy.setVisible(busy)
        for button in self._tool_buttons:
            button.setEnabled(not busy)

    def show_export(self, path: str) -> None:
        self._export_path = path
        self.export_label.setText(Path(path).name)
        self.export_label.setToolTip(path)
        self.export_row.setVisible(True)
